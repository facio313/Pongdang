"""Worker-published condition sets. Product reads never calculate a score."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import batched
from time import monotonic, sleep
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg import errors, sql
from psycopg.types.json import Jsonb

from app.water_index.activity_score import ActivityScore
from app.water_index.condition_result import (
    RESULT_COLUMNS,
    content_digest,
    detail_fields,
    result_payload,
    summary_fields,
)
from app.water_index.condition_retention import RetainedPublication
from app.water_index.conditions import (
    ACTIVITIES,
    ConditionProjection,
    ConditionsEnvelope,
    ConditionSummary,
    activity_score_metrics,
    summarize_conditions,
)

MODEL_VERSION = "1.3.0"
REFRESH_SECONDS = 600
KST = ZoneInfo("Asia/Seoul")
RESULT_LOCK = "pongdang-condition-results"
# These payloads contain substantial Korean descriptions and source evidence.
# Send their UTF-8 JSON directly instead of expanding every character to \\uXXXX.
_payload_json = partial(json.dumps, ensure_ascii=False, separators=(",", ":"))


class ConditionInputsChanged(RuntimeError):
    """A newer source commit requires rebuilding before publication."""

    def __init__(self):
        super().__init__("CONDITION_INPUT_CHANGED")


def migrate_conditions(connection):
    """Add result storage and transactional invalidation; preserve all evidence."""
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pongdang_data.condition_source_revision ("
        "id integer PRIMARY KEY CHECK(id=1), revision bigint NOT NULL DEFAULT 0)"
    )
    connection.execute(
        "INSERT INTO pongdang_data.condition_source_revision(id) VALUES(1) "
        "ON CONFLICT DO NOTHING"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pongdang_data.condition_generation ("
        "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
        "source_revision bigint NOT NULL, model_version text NOT NULL, "
        "computed_at timestamptz NOT NULL, published_at timestamptz NOT NULL "
        "DEFAULT clock_timestamp(), record_count integer NOT NULL, "
        "reused_count integer NOT NULL DEFAULT 0, "
        "result_published boolean NOT NULL DEFAULT false, "
        "UNIQUE(source_revision,model_version,computed_at))"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS condition_generation_revision_idx ON "
        "pongdang_data.condition_generation(source_revision,model_version,id DESC)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pongdang_data.condition_snapshot ("
        "generation_id bigint NOT NULL REFERENCES "
        "pongdang_data.condition_generation(id), "
        "spot_id bigint NOT NULL REFERENCES pongdang_data.spots_waterspot(id), "
        "activity text NOT NULL, mode text NOT NULL "
        "CHECK(mode IN ('observation','forecast')), "
        "target_start timestamptz NOT NULL,target_end timestamptz NOT NULL, "
        "payload jsonb NOT NULL,CHECK(target_end>target_start), "
        "PRIMARY KEY(generation_id,spot_id,activity,mode,target_start))"
    )
    connection.execute(
        "CREATE OR REPLACE FUNCTION pongdang_data.invalidate_condition_projection() "
        "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "UPDATE pongdang_data.condition_source_revision SET revision=revision+1 "
        "WHERE id=1; RETURN NULL; END $$"
    )
    for table in (
        "conditions_observationsnapshot",
        "conditions_observationmetric",
        "collection_station",
        "spots_waterspot",
        "water_index_station_mapping",
        "water_index_authority_evidence",
    ):
        connection.execute(
            sql.SQL(
                "CREATE OR REPLACE TRIGGER condition_projection_changed "
                "AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {} "
                "FOR EACH STATEMENT EXECUTE FUNCTION "
                "pongdang_data.invalidate_condition_projection()"
            ).format(sql.Identifier("pongdang_data", table))
        )


def _lock_result_migration(connection, *, results_only=False):
    """Wait for legacy publishers without blocking readers behind a DDL wait."""
    # Start the outer transaction so each failed attempt rolls back a savepoint,
    # releasing even the table locks acquired before a later table was busy.
    tables = (
        "pongdang_data.condition_result"
        if results_only
        else "pongdang_data.condition_generation, "
        "pongdang_data.condition_source_revision, pongdang_data.condition_snapshot"
    )
    connection.execute("SELECT 1")
    deadline = monotonic() + 600
    while True:
        try:
            with connection.transaction():
                connection.execute(
                    f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE NOWAIT"
                )
            return
        except errors.LockNotAvailable:
            if monotonic() >= deadline:
                raise
            sleep(0.5)


def migrate_condition_results(connection):
    """Add the directly readable result table without changing collected evidence."""
    _lock_result_migration(connection)
    connection.execute(
        "ALTER TABLE pongdang_data.condition_generation "
        "ADD COLUMN IF NOT EXISTS reused_count integer NOT NULL DEFAULT 0, "
        "ADD COLUMN IF NOT EXISTS result_published boolean NOT NULL DEFAULT false"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS condition_generation_published_idx ON "
        "pongdang_data.condition_generation(model_version,id DESC) "
        "WHERE result_published"
    )
    connection.execute(
        "ALTER TABLE pongdang_data.condition_source_revision "
        "ADD COLUMN IF NOT EXISTS invalidated_at timestamptz"
    )
    # Earlier revisions did not record the revocation clock. Treat them as
    # revoked from the beginning rather than inventing a historical boundary.
    connection.execute(
        "UPDATE pongdang_data.condition_source_revision "
        "SET invalidated_at='-infinity'::timestamptz "
        "WHERE invalidated_revision>0 AND invalidated_at IS NULL"
    )
    connection.execute("""
        CREATE OR REPLACE FUNCTION pongdang_data.stamp_condition_invalidation()
        RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.invalidated_revision > OLD.invalidated_revision THEN
                IF OLD.invalidated_revision=0 OR OLD.invalidated_at IS NULL
                   OR EXISTS (
                       SELECT 1 FROM pongdang_data.condition_generation g
                       WHERE g.result_published
                       AND g.source_revision >= OLD.invalidated_revision
                   ) THEN
                    NEW.invalidated_at := statement_timestamp();
                ELSE
                    NEW.invalidated_at := OLD.invalidated_at;
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    connection.execute(
        "CREATE OR REPLACE TRIGGER condition_invalidation_clock "
        "BEFORE UPDATE OF invalidated_revision ON "
        "pongdang_data.condition_source_revision FOR EACH ROW "
        "EXECUTE FUNCTION pongdang_data.stamp_condition_invalidation()"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pongdang_data.condition_result ("
        "generation_id bigint NOT NULL REFERENCES "
        "pongdang_data.condition_generation(id), "
        "spot_id bigint NOT NULL REFERENCES pongdang_data.spots_waterspot(id), "
        "activity text NOT NULL, mode text NOT NULL "
        "CHECK(mode IN ('observation','forecast')), "
        "target_start timestamptz NOT NULL, target_end timestamptz NOT NULL, "
        "content_digest bytea NOT NULL, "
        "place_name text, evidence_at timestamptz NOT NULL, "
        "evidence_as_of timestamptz NOT NULL, support_status text NOT NULL, "
        "safety_status text NOT NULL, condition_score jsonb, "
        "retained boolean NOT NULL, retained_at timestamptz, "
        "water_temperature jsonb, expires_at timestamptz, detail jsonb NOT NULL, "
        "CHECK(target_end>target_start), "
        "PRIMARY KEY(spot_id,activity,mode,target_start))"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS condition_result_end_idx ON "
        "pongdang_data.condition_result(target_end)"
    )
    _backfill_latest_result(connection)


def projection_revision(connection):
    row = connection.execute(
        "SELECT revision FROM pongdang_data.condition_source_revision WHERE id=1"
    ).fetchone()
    return row["revision"] if isinstance(row, dict) else row[0]


def projection_is_current(connection, source_revision, day_start):
    row = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM pongdang_data.condition_generation "
        "WHERE result_published AND source_revision=%s AND model_version=%s "
        "AND computed_at>=%s) AS ready",
        [source_revision, MODEL_VERSION, day_start],
    ).fetchone()
    return row["ready"] if isinstance(row, dict) else row[0]


def projection_due(connection):
    row = connection.execute(
        "SELECT NOT EXISTS(SELECT 1 FROM pongdang_data.condition_generation g "
        "JOIN pongdang_data.condition_source_revision r "
        "ON r.id=1 AND g.source_revision=r.revision "
        "WHERE g.result_published AND g.model_version=%s "
        "AND g.computed_at >= date_trunc('day',now() AT TIME ZONE 'Asia/Seoul') "
        "AT TIME ZONE 'Asia/Seoul') AS due",
        [MODEL_VERSION],
    ).fetchone()
    return row["due"] if isinstance(row, dict) else row[0]


def projection_urgent(connection):
    """Bypass the durable schedule only when no safe result can be served."""
    row = connection.execute(
        "SELECT latest.source_revision IS NULL OR "
        "r.invalidated_revision>latest.source_revision OR EXISTS ("
        "SELECT 1 FROM pongdang_data.condition_place_revocation p "
        "WHERE p.revision>latest.source_revision) AS urgent FROM "
        "pongdang_data.condition_source_revision r LEFT JOIN LATERAL ("
        "SELECT g.source_revision FROM pongdang_data.condition_generation g "
        "WHERE g.result_published AND g.model_version=%s "
        "ORDER BY g.id DESC LIMIT 1) latest ON true WHERE r.id=1",
        [MODEL_VERSION],
    ).fetchone()
    return row["urgent"] if isinstance(row, dict) else row[0]


def _create_result_stage(connection):
    connection.execute(
        "CREATE TEMP TABLE IF NOT EXISTS condition_result_unchanged "
        "(spot_id bigint,activity text,mode text,target_start timestamptz) "
        "ON COMMIT DROP"
    )
    connection.execute(
        "CREATE TEMP TABLE IF NOT EXISTS condition_result_detail_patch ("
        "spot_id bigint, activity text, mode text, target_start timestamptz, "
        "target_end timestamptz, prior_digest bytea, generation_id bigint, "
        "content_digest bytea, evidence_at timestamptz, evidence_as_of timestamptz, "
        "changes jsonb) ON COMMIT DROP"
    )
    connection.execute(
        "CREATE TEMP TABLE condition_result_stage "
        "(LIKE pongdang_data.condition_result) ON COMMIT DROP"
    )


def _detail_changes(previous, payload, detail, water, expires_at):
    """Only patch supplementary evidence when every stored summary field agrees."""
    retained_at = payload["retained_at"]
    if isinstance(retained_at, str):
        retained_at = datetime.fromisoformat(retained_at)
    if (
        previous["retained_at"] != retained_at
        or previous["expires_at"] != expires_at
        or previous["water_temperature"] != water
        or any(
            previous[key] != payload[key]
            for key in (
                "place_name",
                "support_status",
                "safety_status",
                "retained",
                "condition_score",
            )
        )
        or previous["detail"].keys() != detail.keys()
    ):
        return None
    return {k: v for k, v in detail.items() if previous["detail"][k] != v}


def _copy_result_batch(
    connection, records, generation_id, *, intervals=None, computed_at=None
):
    unchanged = []
    patches = []
    with (
        connection.cursor() as cursor,
        cursor.copy(
            f"COPY condition_result_stage ({RESULT_COLUMNS}) FROM STDIN"
        ) as copy,
    ):
        for record in records:
            payload = record["payload"]
            if payload.get("contract_version") != "water-conditions.v1":
                raise ValueError("A published result requires a condition envelope")
            digest = content_digest(payload)
            # Only skip an exact match for the entire remaining interval.
            # Keep the original start for a row that also carries past history.
            previous = None
            if intervals and record["target_start"] >= computed_at:
                key = (record["spot_id"], record["activity"], record["mode"])
                previous = intervals.get(
                    (*key, record["target_start"], record["target_end"])
                )
                if previous and previous["content_digest"] == digest:
                    unchanged.append((*key, previous["target_start"]))
                    continue
            water, expires_at = summary_fields(payload)
            detail = detail_fields(payload)
            # A new short-range forecast can change the stale context of many
            # later slots. Preserve the new evidence without copying the score
            # or replacing its row. Never patch a row that also covers history.
            if (
                previous
                and record["mode"] == "forecast"
                and previous["target_start"] == record["target_start"]
                and (
                    changes := _detail_changes(
                        previous, payload, detail, water, expires_at
                    )
                )
            ):
                patches.append(
                    (
                        *key,
                        record["target_start"],
                        record["target_end"],
                        previous["content_digest"],
                        generation_id,
                        digest,
                        payload["at"],
                        payload["as_of"],
                        Jsonb(changes, dumps=_payload_json),
                    )
                )
                continue
            copy.write_row(
                (
                    generation_id,
                    record["spot_id"],
                    record["activity"],
                    record["mode"],
                    record["target_start"],
                    record["target_end"],
                    digest,
                    payload["place_name"],
                    payload["at"],
                    payload["as_of"],
                    payload["support_status"],
                    payload["safety_status"],
                    Jsonb(payload["condition_score"], dumps=_payload_json),
                    payload["retained"],
                    payload["retained_at"],
                    Jsonb(water, dumps=_payload_json),
                    expires_at,
                    Jsonb(detail, dumps=_payload_json),
                )
            )

    if unchanged:
        with (
            connection.cursor() as cursor,
            cursor.copy("COPY condition_result_unchanged FROM STDIN") as copy,
        ):
            for key in unchanged:
                copy.write_row(key)
    if patches:
        with (
            connection.cursor() as cursor,
            cursor.copy("COPY condition_result_detail_patch FROM STDIN") as copy,
        ):
            for patch in patches:
                copy.write_row(patch)


def _create_result_old_compare(connection, computed_at):
    """Include live intervals and just the history this stage could backfill."""
    # A late-day publication can have over a million elapsed observations.
    # Forecasts can start at midnight even when observations start at now.
    observation, forecast = connection.execute(
        "SELECT least(%s,min(target_start) FILTER (WHERE mode='observation')),"
        "least(%s,min(target_start) FILTER (WHERE mode='forecast')) "
        "FROM condition_result_stage",
        [computed_at, computed_at],
    ).fetchone()
    connection.execute(
        "CREATE TEMP TABLE condition_result_old_compare ON COMMIT DROP AS "
        "SELECT cr.spot_id,cr.activity,cr.mode,cr.target_start,"
        "CASE WHEN origin.source_revision<revision.invalidated_revision "
        "THEN least(cr.target_end,revision.invalidated_at) "
        "ELSE cr.target_end END AS target_end,cr.content_digest "
        "FROM pongdang_data.condition_result cr JOIN "
        "pongdang_data.condition_generation origin "
        "ON origin.id=cr.generation_id AND origin.result_published "
        "CROSS JOIN pongdang_data.condition_source_revision revision "
        "WHERE revision.id=1 AND cr.target_end>greatest("
        "date_trunc('day',now() AT TIME ZONE 'Asia/Seoul') AT TIME ZONE 'Asia/Seoul',"
        "CASE WHEN cr.mode='observation' THEN %s ELSE %s END) AND ("
        "origin.source_revision>=revision.invalidated_revision "
        "OR cr.target_start<revision.invalidated_at)",
        [observation, forecast],
    )
    connection.execute(
        "CREATE INDEX condition_result_old_compare_key ON "
        "condition_result_old_compare(spot_id,activity,mode,target_start)"
    )
    connection.execute("ANALYZE condition_result_old_compare")


def _project_result_spans(connection, computed_at):
    """Keep one staged payload. Only its narrow time ranges may be split."""
    connection.execute(
        "CREATE INDEX IF NOT EXISTS condition_result_stage_key_idx ON "
        "condition_result_stage(spot_id,activity,mode,target_start)"
    )
    connection.execute("ANALYZE condition_result_stage")
    # History needs exact gaps and forecasts retain per-target boundaries.
    # Do not propagate obsolete midnight cuts into a new live observation.
    connection.execute(
        "CREATE TEMP TABLE condition_result_stage_compare ON COMMIT DROP AS "
        "SELECT s.spot_id,s.activity,s.mode,s.target_start AS source_start,"
        "span.begin AS target_start,span.finish AS target_end,s.content_digest "
        "FROM condition_result_stage s "
        "CROSS JOIN LATERAL (SELECT boundary AS begin, "
        "lead(boundary) OVER (ORDER BY boundary) AS finish FROM ("
        "SELECT s.target_start AS boundary UNION SELECT s.target_end "
        "UNION SELECT cut.at FROM condition_result_old_compare r "
        "CROSS JOIN LATERAL (VALUES (r.target_start),(r.target_end)) cut(at) "
        "WHERE r.spot_id=s.spot_id AND r.activity=s.activity AND r.mode=s.mode "
        "AND r.target_start<s.target_end AND r.target_end>s.target_start "
        "AND cut.at>s.target_start AND cut.at<s.target_end "
        "AND (s.mode='forecast' OR cut.at<%s)) boundaries) span "
        "WHERE span.finish IS NOT NULL",
        [computed_at],
    )
    connection.execute("ANALYZE condition_result_stage_compare")


def _result_values(start, end):
    bounds = {"target_start": start, "target_end": end}
    return ",".join(bounds.get(name, f"s.{name}") for name in RESULT_COLUMNS.split(","))


def _insert_missing_result_history(connection, computed_at):
    """Fill only absent intervals today, clipped at hard invalidation boundaries."""
    now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    cutoff = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    history_values = _result_values("candidate.begin", "candidate.finish")
    return connection.execute(
        "INSERT INTO pongdang_data.condition_result (" + RESULT_COLUMNS + ") "
        "SELECT " + history_values + " FROM condition_result_stage_compare part "
        "JOIN condition_result_stage s ON s.spot_id=part.spot_id "
        "AND s.activity=part.activity AND s.mode=part.mode "
        "AND s.target_start=part.source_start "
        "JOIN pongdang_data.condition_generation origin ON origin.id=s.generation_id "
        "CROSS JOIN pongdang_data.condition_source_revision revision "
        "CROSS JOIN LATERAL (SELECT greatest(part.target_start,%s) AS begin,"
        "least(part.target_end,%s,CASE WHEN origin.source_revision<"
        "revision.invalidated_revision THEN revision.invalidated_at "
        "ELSE 'infinity'::timestamptz END) AS finish) candidate "
        "WHERE revision.id=1 AND candidate.begin<candidate.finish "
        "AND NOT EXISTS (SELECT 1 FROM condition_result_old_compare r "
        "WHERE r.spot_id=s.spot_id AND r.activity=s.activity "
        "AND r.mode=s.mode AND r.target_start<candidate.finish "
        "AND r.target_end>candidate.begin)",
        [cutoff, computed_at],
    ).rowcount


def _plan_result_changes(connection, computed_at):
    """Compute coverage once per key, even when the staged delta is tiny."""
    connection.execute("ANALYZE condition_result_stage_compare")
    # A correlated aggregate can rescan a nearly empty stage for every old
    # row. Group before joining so the cost is bounded by the two input sets.
    connection.execute(
        "CREATE TEMP TABLE condition_result_reuse ON COMMIT DROP AS "
        "SELECT r.spot_id,r.activity,r.mode,r.target_start,r.target_end,"
        "r.content_digest FROM condition_result_old_compare r JOIN ("
        "SELECT spot_id,activity,mode,content_digest,"
        "range_agg(tstzrange(target_start,target_end,'[)')) AS spans "
        "FROM condition_result_stage_compare "
        "GROUP BY spot_id,activity,mode,content_digest) staged "
        "USING (spot_id,activity,mode,content_digest) "
        "WHERE r.target_end>%s AND staged.spans @> "
        "tstzrange(greatest(r.target_start,%s),r.target_end,'[)')",
        [computed_at, computed_at],
    )
    connection.execute(
        "CREATE UNIQUE INDEX ON condition_result_reuse"
        "(spot_id,activity,mode,target_start)"
    )
    connection.execute("ANALYZE condition_result_reuse")
    # Subtract all reusable ranges of the same content, preserving gaps and
    # keeping each contiguous replacement tied to its original staged payload.
    connection.execute(
        "CREATE TEMP TABLE condition_result_insert ON COMMIT DROP AS "
        "SELECT s.spot_id,s.activity,s.mode,s.source_start,"
        "lower(gap) AS target_start,upper(gap) AS target_end "
        "FROM condition_result_stage_compare s LEFT JOIN ("
        "SELECT spot_id,activity,mode,content_digest,"
        "range_agg(tstzrange(target_start,target_end,'[)')) AS spans "
        "FROM condition_result_reuse "
        "GROUP BY spot_id,activity,mode,content_digest) kept "
        "USING (spot_id,activity,mode,content_digest) "
        "CROSS JOIN LATERAL unnest("
        "tstzmultirange(tstzrange(s.target_start,s.target_end,'[)')) - "
        "coalesce(kept.spans,'{}'::tstzmultirange)) AS gaps(gap)"
    )
    connection.execute(
        "CREATE UNIQUE INDEX ON condition_result_insert"
        "(spot_id,activity,mode,target_start)"
    )
    connection.execute("ANALYZE condition_result_insert")
    connection.execute(
        "INSERT INTO condition_result_reuse (spot_id,activity,mode,target_start) "
        "SELECT spot_id,activity,mode,target_start FROM condition_result_unchanged"
    )
    connection.execute("ANALYZE condition_result_reuse")


def _apply_place_revocations(connection, published_revision):
    if not connection.execute(
        "SELECT 1 FROM pongdang_data.condition_place_revocation "
        "WHERE revision>%s LIMIT 1",
        [published_revision],
    ).fetchone():
        return
    # Close history at the first unprocessed correction even when a second
    # edit arrived before this publication.
    connection.execute(
        "UPDATE pongdang_data.condition_result r SET target_end=p.invalidated_at "
        "FROM pongdang_data.condition_place_revocation p, "
        "pongdang_data.condition_generation g WHERE p.revision>%s "
        "AND r.spot_id=p.spot_id AND g.id=r.generation_id "
        "AND g.source_revision<p.revision AND r.target_start<p.invalidated_at "
        "AND r.target_end>p.invalidated_at",
        [published_revision],
    )
    connection.execute(
        "DELETE FROM pongdang_data.condition_result r "
        "USING pongdang_data.condition_place_revocation p, "
        "pongdang_data.condition_generation g WHERE p.revision>%s "
        "AND r.spot_id=p.spot_id AND g.id=r.generation_id "
        "AND g.source_revision<p.revision AND r.target_start>=p.invalidated_at",
        [published_revision],
    )


def _apply_detail_changes(connection):
    """Protect patched intervals from the subsequent replacement pass."""
    count = connection.execute(
        "SELECT count(*) FROM condition_result_detail_patch"
    ).fetchone()[0]
    if not count:
        return
    connection.execute("ANALYZE condition_result_detail_patch")
    changed = connection.execute(
        "WITH patched AS (UPDATE pongdang_data.condition_result r "
        "SET generation_id=p.generation_id,content_digest=p.content_digest,"
        "evidence_at=p.evidence_at,evidence_as_of=p.evidence_as_of,"
        "detail=r.detail || p.changes FROM condition_result_detail_patch p "
        "WHERE r.spot_id=p.spot_id AND r.activity=p.activity AND r.mode=p.mode "
        "AND r.target_start=p.target_start AND r.target_end=p.target_end "
        "AND r.content_digest=p.prior_digest "
        "RETURNING r.spot_id,r.activity,r.mode,r.target_start) "
        "INSERT INTO condition_result_reuse(spot_id,activity,mode,target_start) "
        "SELECT * FROM patched"
    ).rowcount
    if changed != count:
        raise ConditionInputsChanged
    connection.execute("ANALYZE condition_result_reuse")


def _merge_result_stage(connection, computed_at):
    """Freeze elapsed intervals and only replace changed live result segments."""
    # A 100k-row future window is larger than the ordinary 10-second SQL limit.
    # This bounded allowance covers only result reconciliation, not source locks.
    connection.execute("SET LOCAL statement_timeout = 120000")
    # Legacy migrations use PostgreSQL -infinity for an unknown revocation
    # boundary. Keep it in SQL timestamp syntax: Python datetime cannot decode
    # infinity, and the value is only passed back to SQL comparisons below.
    invalidation = connection.execute(
        "SELECT invalidated_revision,invalidated_at::text FROM "
        "pongdang_data.condition_source_revision r WHERE id=1 "
        "AND invalidated_revision>0 AND NOT EXISTS (SELECT 1 FROM "
        "pongdang_data.condition_generation g WHERE g.result_published "
        "AND g.model_version=%s AND g.source_revision>=r.invalidated_revision)",
        [MODEL_VERSION],
    ).fetchone()
    if invalidation and invalidation[1] is not None:
        # A hard correction only preserves intervals before the correction.
        # In particular, the time between correction and this publication is
        # unavailable, including for historical observation requests.
        connection.execute(
            "UPDATE pongdang_data.condition_result r "
            "SET target_end=%s FROM pongdang_data.condition_generation cg "
            "WHERE cg.id=r.generation_id AND cg.result_published "
            "AND cg.source_revision<%s AND r.target_start<%s "
            "AND r.target_end>%s",
            [invalidation[1], invalidation[0], invalidation[1], invalidation[1]],
        )
        connection.execute(
            "DELETE FROM pongdang_data.condition_result r "
            "USING pongdang_data.condition_generation cg "
            "WHERE cg.id=r.generation_id AND cg.result_published "
            "AND cg.source_revision<%s AND r.target_start>=%s",
            [invalidation[0], invalidation[1]],
        )
    _create_result_old_compare(connection, computed_at)
    _project_result_spans(connection, computed_at)
    _insert_missing_result_history(connection, computed_at)
    connection.execute(
        "DELETE FROM condition_result_stage_compare WHERE target_end<=%s", [computed_at]
    )
    connection.execute(
        "UPDATE condition_result_stage_compare SET target_start=%s "
        "WHERE target_start<%s",
        [computed_at, computed_at],
    )
    _plan_result_changes(connection, computed_at)
    # The complete generation itself confirms every unchanged live interval.
    # Updating each result tuple just to repeat that fact creates large heap
    # and WAL churn even when all display JSON stays untouched.
    reused = connection.execute(
        "SELECT count(*) FROM condition_result_reuse"
    ).fetchone()[0]
    _apply_detail_changes(connection)
    connection.execute(
        "UPDATE pongdang_data.condition_result r SET target_end=%s "
        "WHERE r.target_start<%s AND r.target_end>%s "
        "AND NOT EXISTS (SELECT 1 FROM condition_result_reuse u "
        "WHERE u.spot_id=r.spot_id AND u.activity=r.activity "
        "AND u.mode=r.mode AND u.target_start=r.target_start)",
        [computed_at] * 3,
    )
    connection.execute(
        "DELETE FROM pongdang_data.condition_result r "
        "WHERE r.target_start>=%s AND NOT EXISTS "
        "(SELECT 1 FROM condition_result_reuse u "
        "WHERE u.spot_id=r.spot_id AND u.activity=r.activity "
        "AND u.mode=r.mode AND u.target_start=r.target_start)",
        [computed_at],
    )
    connection.execute(
        "INSERT INTO pongdang_data.condition_result (" + RESULT_COLUMNS + ") "
        "SELECT " + _result_values("i.target_start", "i.target_end") + " "
        "FROM condition_result_stage s JOIN condition_result_insert i "
        "ON i.spot_id=s.spot_id AND i.activity=s.activity "
        "AND i.mode=s.mode AND i.source_start=s.target_start"
    )
    connection.execute("DROP TABLE condition_result_insert")
    connection.execute("DROP TABLE condition_result_reuse")
    connection.execute("DROP TABLE condition_result_stage_compare")
    connection.execute("DROP TABLE condition_result_old_compare")
    connection.execute("SET LOCAL statement_timeout = 10000")
    return reused


def _lock_condition_results(connection):
    connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [RESULT_LOCK])


def _prune_result_history(connection, *, batch_size=10000):
    """Retain KST today through D+7 without a large catch-up transaction."""
    now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    today = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff = today
    future_end = today + timedelta(days=8)
    changed_count = 0
    for predicate, boundary in (
        ("target_end<=%s", cutoff),
        ("target_start>=%s", future_end),
    ):
        while changed_count < batch_size:
            limit = min(2000, batch_size - changed_count)
            deleted = connection.execute(
                "WITH obsolete AS MATERIALIZED ("
                "SELECT ctid FROM pongdang_data.condition_result WHERE "
                + predicate
                + " LIMIT %s) DELETE FROM pongdang_data.condition_result "
                "WHERE ctid=ANY(ARRAY(SELECT ctid FROM obsolete))",
                [boundary, limit],
            ).rowcount
            changed_count += deleted
            if deleted < limit:
                break
    # Share the delete budget, and keep the two boundary lookups separate so
    # the existing start/end indexes can find sparse rows after a large purge.
    for predicate, boundary in (
        ("target_start<%s AND target_end>%s", cutoff),
        ("target_end>%s AND target_start<%s", future_end),
    ):
        while changed_count < batch_size:
            limit = min(2000, batch_size - changed_count)
            clipped = connection.execute(
                "WITH overlapping AS MATERIALIZED ("
                "SELECT ctid FROM pongdang_data.condition_result WHERE "
                + predicate
                + " LIMIT %s) UPDATE pongdang_data.condition_result "
                "SET target_start=greatest(target_start,%s), "
                "target_end=least(target_end,%s) "
                "WHERE ctid=ANY(ARRAY(SELECT ctid FROM overlapping))",
                [boundary, boundary, limit, cutoff, future_end],
            ).rowcount
            changed_count += clipped
            if clipped < limit:
                break
    return changed_count


def prune_condition_results(settings):
    """Trim expired published results even when no new score is published."""
    from app.schema import connect

    with connect(settings) as connection:
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
            ["pongdang-job/condition_projection"],
        ).fetchone()[0]:
            return None
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext(%s))", [RESULT_LOCK]
        ).fetchone()[0]:
            return None
        return _prune_result_history(connection)


def _copy_legacy_result_stage(connection, generation_id, *, before=None):
    last = None
    count = 0
    while True:
        after = (
            ""
            if last is None
            else "AND (spot_id,activity,mode,target_start)>(%s,%s,%s,%s) "
        )
        params = [generation_id]
        if before is not None:
            params.append(before)
        if last is not None:
            params.extend(last)
        rows = connection.execute(
            "SELECT spot_id,activity,mode,target_start,target_end,payload "
            "FROM pongdang_data.condition_snapshot WHERE generation_id=%s "
            + ("AND target_start<%s " if before is not None else "")
            + after
            + "ORDER BY spot_id,activity,mode,target_start LIMIT 500",
            params,
        ).fetchall()
        if not rows:
            return count
        _copy_result_batch(
            connection,
            [
                dict(
                    spot_id=row[0],
                    activity=row[1],
                    mode=row[2],
                    target_start=row[3],
                    target_end=row[4],
                    payload=row[5],
                )
                for row in rows
            ],
            generation_id,
        )
        count += len(rows)
        last = rows[-1][:4]


def _backfill_result_stage_history(connection, computed_at):
    """Insert only missing retained history; never alter current or future rows."""
    connection.execute("SET LOCAL statement_timeout = 120000")
    _create_result_old_compare(connection, computed_at)
    _project_result_spans(connection, computed_at)
    inserted = _insert_missing_result_history(connection, computed_at)
    connection.execute("DROP TABLE condition_result_stage_compare")
    connection.execute("DROP TABLE condition_result_old_compare")
    connection.execute("SET LOCAL statement_timeout = 10000")
    return inserted


def _backfill_latest_result(connection):
    """Make the last two legacy publications readable before workers run again."""
    generations = connection.execute(
        "SELECT id,computed_at FROM pongdang_data.condition_generation "
        "WHERE id IN (SELECT DISTINCT generation_id FROM "
        "pongdang_data.condition_snapshot) ORDER BY id DESC LIMIT 2"
    ).fetchall()
    if not generations:
        return
    _create_result_stage(connection)
    # The newest complete legacy generation is what users saw before the
    # migration. Publish it first; older generations may fill historical gaps
    # but must never replace its history or live projection.
    for index, (generation_id, computed_at) in enumerate(generations):
        if index == 0:
            _copy_legacy_result_stage(connection, generation_id)
            _merge_result_stage(connection, computed_at)
        else:
            # Older generations can only fill completed historical gaps.
            # Avoid copying their large future payloads into the repair stage.
            _copy_legacy_result_stage(connection, generation_id, before=computed_at)
            _backfill_result_stage_history(connection, computed_at)
        connection.execute(
            "UPDATE pongdang_data.condition_generation "
            "SET result_published=true WHERE id=%s",
            [generation_id],
        )
        connection.execute("TRUNCATE condition_result_stage")
    _prune_result_history(connection)
    connection.execute("DROP TABLE condition_result_stage")


def repair_condition_result_history(settings):
    """Fill missing legacy intervals today without touching published live results."""
    from app.schema import connect

    with connect(settings) as connection:
        _lock_condition_results(connection)
        version = connection.execute(
            "SELECT version FROM pongdang_data.schema_version WHERE id=1"
        ).fetchone()[0]
        if version not in {20, 21}:
            raise ValueError("Condition history repair requires schema v20 or v21")
        generations = connection.execute(
            "SELECT id,computed_at FROM pongdang_data.condition_generation "
            "WHERE result_published AND id IN (SELECT DISTINCT generation_id "
            "FROM pongdang_data.condition_snapshot) ORDER BY id DESC LIMIT 2"
        ).fetchall()
        if not generations:
            return 0
        _create_result_stage(connection)
        inserted = 0
        for generation_id, computed_at in generations:
            _copy_legacy_result_stage(connection, generation_id, before=computed_at)
            inserted += _backfill_result_stage_history(connection, computed_at)
            connection.execute("TRUNCATE condition_result_stage")
        connection.execute("DROP TABLE condition_result_stage")
        return inserted


def publish_conditions(settings, *, records, computed_at, source_revision):
    """Publish a complete generation atomically, only for the inputs we read."""
    from app.schema import connect

    if computed_at > datetime.now(UTC):
        raise ValueError("Condition calculation cannot use future knowledge")
    with connect(settings) as c:
        _lock_condition_results(c)
        current = c.execute(
            "SELECT revision FROM pongdang_data.condition_source_revision WHERE id=1"
        ).fetchone()[0]
        if current != source_revision:
            raise ConditionInputsChanged
        previous = c.execute(
            "SELECT g.id,g.source_revision,g.computed_at FROM "
            "pongdang_data.condition_generation g CROSS JOIN "
            "pongdang_data.condition_source_revision r WHERE r.id=1 "
            "AND g.result_published "
            "AND g.source_revision>=r.invalidated_revision "
            "AND g.model_version=%s ORDER BY g.id DESC LIMIT 1",
            [MODEL_VERSION],
        ).fetchone()
        generation = c.execute(
            "INSERT INTO pongdang_data.condition_generation "
            "(source_revision,model_version,computed_at,record_count) "
            "VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
            [source_revision, MODEL_VERSION, computed_at, 0],
        ).fetchone()
        if generation is None:
            return 0

        def origin(identifier, revision, timestamp):
            return dict(
                generation_id=identifier,
                source_revision=revision,
                computed_at=timestamp.isoformat(),
                refresh_after=(
                    timestamp + timedelta(seconds=REFRESH_SECONDS)
                ).isoformat(),
                status="ready",
                retention_allowed=True,
            )

        retention = RetainedPublication(
            c,
            origin(*previous) if previous else None,
            origin(generation[0], source_revision, computed_at),
        )
        _create_result_stage(c)
        count = 0
        # Materialize only one small batch before opening COPY: Python scoring
        # must not consume the database statement timeout while COPY is open.
        for batch in batched(records, 500, strict=False):
            retained = list(retention.records(batch, computed_at=computed_at))
            _copy_result_batch(
                c,
                retained,
                generation[0],
                intervals=retention.intervals,
                computed_at=computed_at,
            )
            count += len(retained)
        # A completed publication applied its revocations atomically. Preserve
        # the revocation records for historical reads, but only revisit newer
        # corrections. A hard invalidation can leave no usable predecessor.
        _apply_place_revocations(c, previous[1] if previous else -1)
        reused = _merge_result_stage(c, computed_at)
        _prune_result_history(c)
        c.execute(
            "UPDATE pongdang_data.condition_generation "
            "SET record_count=%s,reused_count=%s,result_published=true,"
            "published_at=clock_timestamp() WHERE id=%s",
            [count, reused, generation[0]],
        )
        # Computing and copying must not block source commits. Lock only for
        # the final publication check; changed input rolls back the publication.
        current = c.execute(
            "SELECT revision FROM pongdang_data.condition_source_revision "
            "WHERE id=1 FOR SHARE"
        ).fetchone()[0]
        if current != source_revision:
            raise ConditionInputsChanged
    return count


def _unavailable(q, at, as_of, row):
    reason = (
        "condition_projection_pending"
        if row["latest_generation_id"] is None
        or row["published_source_revision"] < row["invalidated_revision"]
        else "condition_projection_unavailable_for_target"
    )
    definition = ACTIVITIES[q.activity]
    return ConditionsEnvelope(
        spot_id=q.spot_id,
        place_name=row["name"],
        activity=q.activity,
        mode=q.mode,
        at=at,
        as_of=as_of,
        support_status="unknown",
        safety_status="unknown",
        restriction_refs=(),
        metrics=(),
        context_metrics=(),
        missing_metrics=tuple(m.name for m in definition.metrics),
        required_evidence=definition.required_evidence,
        reason_codes=(reason,),
        condition_score=ActivityScore(
            status="unavailable",
            score=None,
            coverage=0.0,
            available_components=0,
            total_components=len(activity_score_metrics(q.activity)),
            components=(),
            reason_codes=(reason, "not_a_safety_score"),
            sources=(),
        ),
    )


# A catalogue correction applies only to the requested place. Shared source
# revocations still apply to every place, including during a local correction.
_PLACE_REVISION = (
    "CROSS JOIN revision shared "
    "LEFT JOIN pongdang_data.condition_place_revocation local_change "
    "ON local_change.spot_id=q.spot_id "
    "CROSS JOIN LATERAL (SELECT shared.revision,"
    "greatest(shared.invalidated_revision,local_change.revision) "
    "AS invalidated_revision,"
    "shared.invalidated_revision AS shared_revision, shared.invalidated_at,"
    "local_change.revision AS place_revision,"
    "local_change.invalidated_at AS place_invalidated_at) r "
)


async def read_condition_set(reader, queries, *, now=None, connection=None):
    """One SELECT for bounded places/activities/targets in one consistent set.

    Read the last complete publication even through collection/expiry gaps.
    Restrictions and mapping changes still revoke affected evidence. No
    calculation or write happens on a cache miss.
    """
    if not queries or len(queries) > 200:
        raise ValueError("A condition set must contain 1 to 200 queries")
    now = now or datetime.now(UTC)
    wanted = []
    for index, q in enumerate(queries):
        at, as_of = q.times(now)
        wanted.append(
            dict(
                ordinal=index,
                spot_id=q.spot_id,
                activity=q.activity,
                mode=q.mode,
                at=at.isoformat(),
                as_of=as_of.isoformat(),
            )
        )
    async with (
        nullcontext(connection) if connection is not None else reader.connection()
    ) as c:
        rows = await (
            await c.execute(
                "WITH wanted AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) AS q("
                "ordinal int,spot_id bigint,activity text,mode text,at timestamptz,"
                "as_of timestamptz)), revision AS (SELECT revision,"
                "invalidated_revision,invalidated_at FROM "
                "pongdang_data.condition_source_revision WHERE id=1), "
                "latest AS (SELECT id,source_revision,computed_at FROM "
                "pongdang_data.condition_generation WHERE result_published "
                "AND model_version=%s "
                "ORDER BY id DESC LIMIT 1) "
                "SELECT q.ordinal,p.id AS place_id,p.name,r.revision,"
                "r.invalidated_revision,latest.id AS latest_generation_id,"
                "latest.source_revision AS published_source_revision,"
                "g.id AS projection_generation_id,g.source_revision,"
                "g.computed_at,s.* "
                "FROM wanted q " + _PLACE_REVISION + "LEFT JOIN latest ON true "
                "LEFT JOIN pongdang_data.spots_waterspot p "
                "ON p.id=q.spot_id LEFT JOIN LATERAL (SELECT cr.* FROM "
                "pongdang_data.condition_result cr JOIN "
                "pongdang_data.condition_generation origin "
                "ON origin.id=cr.generation_id AND origin.result_published "
                "WHERE cr.spot_id=q.spot_id AND cr.activity=q.activity "
                "AND cr.mode=q.mode AND cr.target_start<=q.at "
                "AND (cr.target_end>q.at OR "
                "(q.mode='observation' AND q.at>=%s "
                "AND origin.source_revision>=r.invalidated_revision)) "
                "AND ((q.at<%s AND (origin.source_revision>=r.shared_revision "
                "OR q.at<r.invalidated_at) AND (r.place_revision IS NULL "
                "OR origin.source_revision>=r.place_revision "
                "OR q.at<r.place_invalidated_at)) OR "
                "(q.at>=%s AND latest.source_revision>=r.invalidated_revision)) "
                "AND origin.model_version=%s AND origin.computed_at<=q.as_of "
                "AND (q.at<%s OR latest.computed_at<=q.as_of) "
                "ORDER BY cr.target_start DESC LIMIT 1) s ON true "
                "LEFT JOIN pongdang_data.condition_generation g "
                "ON g.id=CASE WHEN s.generation_id IS NULL THEN NULL "
                "WHEN q.at<%s THEN s.generation_id "
                "ELSE latest.id END AND g.result_published ORDER BY q.ordinal",
                [Jsonb(wanted), MODEL_VERSION, now, now, now, MODEL_VERSION, now, now],
            )
        ).fetchall()
    result = []
    for row, q in zip(rows, queries, strict=True):
        if row["place_id"] is None:
            result.append(HTTPException(404, "place_not_found"))
            continue
        at, as_of = q.times(now)
        if row["generation_id"] is None:
            envelope = _unavailable(q, at, as_of, row)
        else:
            payload = result_payload(row)
            retained_at = payload.get("retained_at")
            envelope = ConditionsEnvelope.model_validate(
                {**payload, "at": at, "as_of": as_of, "retained_at": retained_at}
            )
        computed_at = row["computed_at"]
        if envelope.retained and envelope.projection:
            computed_at = envelope.projection.computed_at
        result.append(
            envelope.model_copy(
                update={
                    "projection": ConditionProjection(
                        generation_id=row["projection_generation_id"]
                        if row["generation_id"] is not None
                        else row["latest_generation_id"]
                        if row["invalidated_revision"] == 0
                        else None,
                        source_revision=row["source_revision"]
                        if row["generation_id"] is not None
                        else row["revision"],
                        latest_source_revision=row["revision"],
                        computed_at=computed_at,
                        # A completed display is ready even while the worker is
                        # fetching or publishing its replacement. Do not turn a
                        # source revision or an old calculation clock into fast
                        # frontend polling; ordinary reads use their 30m cadence.
                        refresh_after=None,
                        status="ready"
                        if row["generation_id"] is not None
                        else "pending",
                        retention_allowed=(
                            row["generation_id"] is not None
                            or row["invalidated_revision"] == 0
                        ),
                    ),
                }
            )
        )
    return result


async def read_condition_summaries(reader, queries, *, now=None, connection=None):
    """Read list fields directly from durable results, without evidence JSON."""
    if not queries or len(queries) > 200:
        raise ValueError("A condition set must contain 1 to 200 queries")
    now = now or datetime.now(UTC)
    wanted = []
    for index, q in enumerate(queries):
        at, as_of = q.times(now)
        wanted.append(
            dict(
                ordinal=index,
                spot_id=q.spot_id,
                activity=q.activity,
                mode=q.mode,
                at=at.isoformat(),
                as_of=as_of.isoformat(),
            )
        )
    async with (
        nullcontext(connection) if connection is not None else reader.connection()
    ) as c:
        # Keep generation validation dependent on each ordered result candidate.
        # A flattened hash join sorts all matching history before LIMIT 1; the
        # OFFSET 0 fence lets the primary-key scan stop at its first valid row.
        rows = await (
            await c.execute(
                "WITH wanted AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) AS q("
                "ordinal int,spot_id bigint,activity text,mode text,at timestamptz,"
                "as_of timestamptz)), revision AS (SELECT revision,"
                "invalidated_revision,invalidated_at FROM "
                "pongdang_data.condition_source_revision WHERE id=1), "
                "latest AS (SELECT id,source_revision,computed_at FROM "
                "pongdang_data.condition_generation WHERE result_published "
                "AND model_version=%s "
                "ORDER BY id DESC LIMIT 1) "
                "SELECT q.ordinal,p.id AS place_id,p.name,r.revision,"
                "r.invalidated_revision,latest.id AS latest_generation_id,"
                "latest.source_revision AS published_source_revision,"
                "s.generation_id,g.source_revision,s.place_name,s.support_status,"
                "s.safety_status,s.condition_score,s.water_temperature,"
                "s.expires_at,s.retained FROM wanted q "
                + _PLACE_REVISION
                + "LEFT JOIN latest ON true "
                "LEFT JOIN pongdang_data.spots_waterspot p ON p.id=q.spot_id "
                "LEFT JOIN LATERAL (SELECT cr.generation_id,"
                "cr.place_name,"
                "cr.support_status,"
                "cr.safety_status,cr.condition_score,cr.water_temperature,"
                "cr.expires_at,cr.retained FROM pongdang_data.condition_result cr "
                "JOIN LATERAL (SELECT source_revision,model_version,computed_at "
                "FROM pongdang_data.condition_generation "
                "WHERE id=cr.generation_id AND result_published OFFSET 0) "
                "origin ON true "
                "WHERE cr.spot_id=q.spot_id "
                "AND cr.activity=q.activity AND cr.mode=q.mode "
                "AND cr.target_start<=q.at "
                "AND (cr.target_end>q.at OR "
                "(q.mode='observation' AND q.at>=%s "
                "AND origin.source_revision>=r.invalidated_revision)) "
                "AND ((q.at<%s AND (origin.source_revision>=r.shared_revision "
                "OR q.at<r.invalidated_at) AND (r.place_revision IS NULL "
                "OR origin.source_revision>=r.place_revision "
                "OR q.at<r.place_invalidated_at)) OR "
                "(q.at>=%s AND latest.source_revision>=r.invalidated_revision)) "
                "AND origin.model_version=%s AND origin.computed_at<=q.as_of "
                "AND (q.at<%s OR latest.computed_at<=q.as_of) "
                "ORDER BY cr.target_start DESC LIMIT 1) s ON true "
                "LEFT JOIN pongdang_data.condition_generation g "
                "ON g.id=CASE WHEN s.generation_id IS NULL THEN NULL "
                "WHEN q.at<%s THEN s.generation_id "
                "ELSE latest.id END AND g.result_published ORDER BY q.ordinal",
                [Jsonb(wanted), MODEL_VERSION, now, now, now, MODEL_VERSION, now, now],
            )
        ).fetchall()
    result = []
    for row, q in zip(rows, queries, strict=True):
        if row["place_id"] is None:
            result.append(HTTPException(404, "place_not_found"))
            continue
        at, as_of = q.times(now)
        if row["generation_id"] is None:
            result.append(
                summarize_conditions(_unavailable(q, at, as_of, row)).model_copy(
                    update={"retention_allowed": row["invalidated_revision"] == 0}
                )
            )
            continue
        result.append(
            ConditionSummary.model_validate(
                dict(
                    spot_id=q.spot_id,
                    place_name=row["place_name"],
                    support_status=row["support_status"],
                    safety_status=row["safety_status"],
                    condition_score=row["condition_score"],
                    retained=row["retained"],
                    retention_allowed=True,
                    water_temperature=row["water_temperature"],
                    expires_at=row["expires_at"],
                )
            )
        )
    return result


async def read_projected_conditions(reader, q, *, now=None, connection=None):
    result = (await read_condition_set(reader, [q], now=now, connection=connection))[0]
    if isinstance(result, HTTPException):
        raise result
    return result
