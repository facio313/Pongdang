"""Explicit, additive initialization of Pongdang's own collection schema."""

import argparse
from contextlib import contextmanager

import psycopg
from psycopg import sql

from app.attachments.migrations import migrate_attachments
from app.config import Settings
from app.data_reader import CATALOG
from app.place_details.migrations import migrate_place_details
from app.place_identity import migrate_place_identity
from app.place_translations.migrations import migrate_place_translations
from app.travel.migrations import migrate_travel
from app.water_index.condition_invalidation import migrate_condition_invalidation
from app.water_index.migrations import migrate_water_index

SCHEMA = "pongdang_data"
VERSION = 24
TYPES = {
    "text": "text",
    "number": "double precision",
    "boolean": "boolean",
    "json": "jsonb",
    "datetime": "timestamptz",
    "date": "date",
}


@contextmanager
def connect(settings: Settings):
    if settings.postgres_host.lower() == "cksdb":
        raise ValueError("The shared legacy database is not a Pongdang write target")
    if settings.postgres_db not in {"pongdang", "pongdang_test"}:
        raise ValueError("Unexpected Pongdang database")
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        connect_timeout=3,
        options="-c statement_timeout=10000 -c lock_timeout=3000",
    ) as connection:
        if connection.info.server_version < 180000:
            raise ValueError("Pongdang writes require its PostgreSQL 18 database")
        yield connection


def initialize(settings: Settings) -> bool:
    with connect(settings) as connection:
        # Deployment DDL can wait for an in-flight collector transaction. Keep
        # ordinary application connections on their short read/write limits.
        connection.execute("SET LOCAL lock_timeout = 60000")
        connection.execute("SET LOCAL statement_timeout = 300000")
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('pongdang-schema'))")
        if connection.execute("SELECT to_regnamespace('pongdang_data')").fetchone()[0]:
            # Never adopt an unknown schema or overwrite existing tables/data.
            row = connection.execute(
                "SELECT version FROM pongdang_data.schema_version WHERE id=1"
            ).fetchone()
            if row in {(1,), (2,)}:
                migrate_collection(connection)
                migrate_water_index(connection)
                migrate_features(connection)
                migrate_place_provenance(connection)
                migrate_ai_concierge(connection)
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (3,):
                migrate_water_index(connection)
                migrate_features(connection)
                migrate_place_provenance(connection)
                migrate_ai_concierge(connection)
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (4,):
                migrate_features(connection)
                migrate_place_provenance(connection)
                migrate_ai_concierge(connection)
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (5,):
                migrate_place_provenance(connection)
                migrate_ai_concierge(connection)
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (6,):
                migrate_ai_concierge(connection)
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (7,):
                migrate_travel(connection)
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (8,):
                migrate_attachments(connection)
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (9,):
                migrate_regional_collection(connection)
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (10,):
                migrate_place_details(connection)
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (11,):
                migrate_persistent_catalog(connection)
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (12,):
                migrate_score_refresh(connection)
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (13,):
                migrate_place_identity(connection)
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row == (14,):
                migrate_windy_thumbnails(connection)
                migrate_condition_continuity(connection)
                return True
            if row in {(15,), (16,), (17,), (18,)}:
                migrate_condition_continuity(connection)
                return True
            if row == (19,):
                migrate_condition_result_storage(connection)
                return True
            if row == (20,):
                migrate_bounded_storage(connection)
                return True
            if row == (21,):
                migrate_place_translations(connection)
            if row in {(21,), (22,)}:
                migrate_place_revocations(connection)
                return True
            if row == (23,):
                migrate_condition_references(connection)
                return True
            if row != (VERSION,):
                raise ValueError("Unrecognized Pongdang schema version")
            return False
        connection.execute("CREATE SCHEMA pongdang_data")
        connection.execute("REVOKE ALL ON SCHEMA pongdang_data FROM PUBLIC")
        for dataset in CATALOG:
            if dataset["table"] in {"place_detail", "place_detail_collection"}:
                # These have domain constraints and are created explicitly in v11.
                continue
            columns = []
            for column in dataset["columns"]:
                name = column["key"]
                kind = (
                    "bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
                    if name == "id"
                    else "bigint"
                    if name.endswith("_id") and column["type"] == "number"
                    else TYPES[column["type"]]
                )
                columns.append(
                    sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
                )
            connection.execute(
                sql.SQL("CREATE TABLE {} ({})").format(
                    sql.Identifier(SCHEMA, dataset["table"]), sql.SQL(",").join(columns)
                )
            )
        connection.execute(
            "ALTER TABLE pongdang_data.conditions_observationsnapshot "
            "ADD FOREIGN KEY (spot_id) REFERENCES pongdang_data.spots_waterspot(id), "
            "ADD UNIQUE (provider,provider_record_id,spot_id)"
        )
        connection.execute(
            "ALTER TABLE pongdang_data.conditions_observationmetric "
            "ADD FOREIGN KEY (snapshot_id) "
            "REFERENCES pongdang_data.conditions_observationsnapshot(id), "
            "ADD UNIQUE (snapshot_id,name)"
        )
        connection.execute(
            "CREATE TABLE pongdang_data.ingestion_batches ("
            "provider text NOT NULL, batch_key text NOT NULL, digest text NOT NULL, "
            "created_at timestamptz NOT NULL DEFAULT now(), "
            "PRIMARY KEY(provider,batch_key))"
        )
        connection.execute(
            "CREATE TABLE pongdang_data.schema_version "
            "(id integer PRIMARY KEY CHECK(id=1), version integer NOT NULL)"
        )
        connection.execute(
            "INSERT INTO pongdang_data.schema_version VALUES (1,%s)", [VERSION]
        )
        migrate_collection(connection)
        migrate_water_index(connection)
        migrate_features(connection)
        migrate_place_provenance(connection)
        migrate_ai_concierge(connection)
        migrate_travel(connection)
        migrate_attachments(connection)
        migrate_regional_collection(connection)
        migrate_place_details(connection)
        migrate_persistent_catalog(connection)
        migrate_score_refresh(connection)
        migrate_place_identity(connection)
        migrate_windy_thumbnails(connection)
        migrate_condition_continuity(connection)
    return True


def migrate_condition_continuity(connection):
    """Adopt main's durable publication triggers, including local v18 upgrades."""
    from app.water_index.condition_invalidation import INPUT_TABLES

    previous = connection.execute(
        "SELECT version FROM pongdang_data.schema_version WHERE id=1"
    ).fetchone()[0]
    migrate_condition_invalidation(connection)
    # Earlier local versions installed a separate TRUNCATE trigger. The main
    # migration already replaces the row trigger with statement triggers.
    for table, _ in INPUT_TABLES:
        connection.execute(
            sql.SQL(
                "DROP TRIGGER IF EXISTS condition_projection_truncated ON {}"
            ).format(sql.Identifier("pongdang_data", table))
        )
    if previous == 18:
        connection.execute(
            "UPDATE pongdang_data.condition_source_revision "
            "SET revision=revision+1 WHERE id=1"
        )
    connection.execute("UPDATE pongdang_data.schema_version SET version=19 WHERE id=1")
    migrate_condition_result_storage(connection)


def migrate_condition_result_storage(connection):
    """Explicit v19 -> v20: direct display results and bounded history."""
    from app.water_index.condition_storage import migrate_condition_results

    migrate_condition_results(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=20 WHERE id=1")
    migrate_bounded_storage(connection)


def migrate_bounded_storage(connection):
    """Install bounded retention; the scheduled jobs perform the actual cleanup."""
    from app.ingestion.retention import migrate_source_retention
    from app.water_index.retention import migrate_bounded_retention

    migrate_bounded_retention(connection)
    migrate_source_retention(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=21 WHERE id=1")
    migrate_place_translations(connection)
    migrate_place_revocations(connection)


def migrate_place_revocations(connection):
    """Track catalogue corrections separately from shared evidence changes."""
    from app.water_index.condition_invalidation import install_condition_invalidation

    connection.execute(
        "CREATE TABLE IF NOT EXISTS pongdang_data.condition_place_revocation ("
        "spot_id bigint PRIMARY KEY, revision bigint NOT NULL, "
        "invalidated_at timestamptz NOT NULL)"
    )
    install_condition_invalidation(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=23 WHERE id=1")
    migrate_condition_references(connection)


def migrate_condition_references(connection):
    """Add source reference caches without rewriting existing results."""
    from app.ingestion.retention import migrate_result_references

    migrate_result_references(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=24 WHERE id=1")


def migrate_windy_thumbnails(connection):
    """Explicit v14 -> v15: image attempt metadata; never download in migration."""
    from app.livecams.thumbnails import migrate_thumbnails

    migrate_thumbnails(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=15 WHERE id=1")


def migrate_score_refresh(connection):
    """Explicit v12 -> v13: published condition sets and manual collection queue."""
    from app.refresh.migrations import migrate_refresh
    from app.water_index.condition_storage import migrate_conditions

    migrate_conditions(connection)
    migrate_refresh(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=13 WHERE id=1")


def migrate_persistent_catalog(connection):
    """Explicit v11 -> v12: persist Windy metadata without fetching images/media."""
    from app.livecams.catalog import migrate_windy_catalog

    migrate_windy_catalog(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=12 WHERE id=1")


def migrate_regional_collection(connection):
    """Explicit v9 -> v10: source-confirmed regions and resumable catalog scopes."""
    from app.ingestion.administrative import migrate_place_regions
    from app.ingestion.gangwon import migrate_tourism_scopes

    migrate_place_regions(connection)
    migrate_tourism_scopes(connection)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS collection_place_spot_idx "
        "ON pongdang_data.collection_place(spot_id)"
    )
    connection.execute("UPDATE pongdang_data.schema_version SET version=10 WHERE id=1")


def migrate_ai_concierge(connection):
    """Explicit v6 -> v7: retain old budget totals, add admission/usage records."""
    from app.ai.budget import migrate_ai

    migrate_ai(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=7 WHERE id=1")


def migrate_place_provenance(connection):
    """Explicit v5 -> v6: preserve nullable provider catalogue timestamps."""
    connection.execute(
        "ALTER TABLE pongdang_data.collection_place "
        "ADD COLUMN IF NOT EXISTS source_created_at timestamptz, "
        "ADD COLUMN IF NOT EXISTS source_modified_at timestamptz"
    )
    connection.execute(
        "ALTER TABLE pongdang_data.collection_station "
        "ADD COLUMN IF NOT EXISTS source_valid_from timestamptz, "
        "ADD COLUMN IF NOT EXISTS source_valid_until timestamptz"
    )
    connection.execute("UPDATE pongdang_data.schema_version SET version=6 WHERE id=1")


def migrate_features(connection):
    """Explicit v4 -> v5 additive feature tables; never run during HTTP/startup."""
    from app.ai.service import migrate_ai
    from app.forecast.migrations import migrate_forecast
    from app.livecams.service import migrate_livecams
    from app.notifications.migrations import migrate as migrate_notifications
    from app.quality.migrations import migrate as migrate_quality
    from app.tides.storage import migrate_tides
    from app.water_index.producer import migrate_assessment_producer
    from app.water_index.sources import migrate_assessment_sources

    migrate_assessment_sources(connection)
    migrate_assessment_producer(connection)
    migrate_forecast(connection)
    migrate_tides(connection)
    migrate_livecams(connection)
    migrate_notifications(connection)
    migrate_quality(connection)
    migrate_ai(connection)
    connection.execute("UPDATE pongdang_data.schema_version SET version=5 WHERE id=1")


def migrate_collection(connection):
    """Upgrade v1 additively; existing source evidence remains intact."""
    for dataset in CATALOG:
        if not dataset["table"].startswith("collection_"):
            continue
        columns = [sql.SQL("id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")]
        for column in dataset["columns"]:
            if column["key"] == "id":
                continue
            kind = "bigint" if column["key"] == "spot_id" else TYPES[column["type"]]
            columns.append(
                sql.SQL("{} {}").format(sql.Identifier(column["key"]), sql.SQL(kind))
            )
        connection.execute(
            sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
                sql.Identifier(SCHEMA, dataset["table"]), sql.SQL(",").join(columns)
            )
        )
    connection.execute(
        "ALTER TABLE pongdang_data.conditions_observationsnapshot "
        "ADD COLUMN IF NOT EXISTS source_record_id text, "
        "ADD COLUMN IF NOT EXISTS station_id bigint, "
        "ADD COLUMN IF NOT EXISTS issued_at timestamptz"
    )
    connection.execute(
        "ALTER TABLE pongdang_data.conditions_observationmetric "
        "ADD COLUMN IF NOT EXISTS is_missing boolean NOT NULL DEFAULT false"
    )
    connection.execute(
        "UPDATE pongdang_data.conditions_observationmetric SET is_missing=true "
        "WHERE state='missing' OR (numeric_value IS NULL AND text_value IS NULL)"
    )
    for table, columns in (
        ("collection_station", "provider,source_id"),
        ("collection_place", "provider,source_id"),
        ("collection_job", "task_name"),
        ("conditions_pipelineheartbeat", "key"),
    ):
        connection.execute(
            sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS {} ON {} ({})").format(
                sql.Identifier(table + "_source_unique"),
                sql.Identifier(SCHEMA, table),
                sql.SQL(columns),
            )
        )
    connection.execute(
        "ALTER TABLE pongdang_data.collection_warning "
        "ADD COLUMN IF NOT EXISTS evidence_digest text"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS collection_warning_source_unique ON "
        "pongdang_data.collection_warning (provider,source_id,evidence_digest)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS snapshots_observed_idx ON "
        "pongdang_data.conditions_observationsnapshot (observed_at DESC)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS metrics_snapshot_idx ON "
        "pongdang_data.conditions_observationmetric (snapshot_id)"
    )
    connection.execute("UPDATE pongdang_data.schema_version SET version=3 WHERE id=1")


def remove_demo(settings: Settings) -> bool:
    """Explicit removal requested by the operator; collection schema is untouched."""
    with connect(settings) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('pongdang-schema'))")
        present = bool(
            connection.execute("SELECT to_regnamespace('pongdang_demo')").fetchone()[0]
        )
        connection.execute("DROP SCHEMA IF EXISTS pongdang_demo CASCADE")
        return present


def retire_condition_snapshots(settings: Settings) -> int:
    """Explicitly release legacy result storage after a verified v20 publish."""
    from app.water_index.condition_storage import RESULT_LOCK

    with connect(settings) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('pongdang-schema'))")
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [RESULT_LOCK])
        version_table = connection.execute(
            "SELECT to_regclass('pongdang_data.schema_version')"
        ).fetchone()[0]
        if version_table is None:
            raise ValueError("Condition snapshot retirement requires schema v20")
        version = connection.execute(
            "SELECT version FROM pongdang_data.schema_version WHERE id=1"
        ).fetchone()
        if version != (20,):
            raise ValueError("Condition snapshot retirement requires schema v20")
        # Freeze legacy writers before checking the handover generation. New
        # result publishers share the advisory lock above.
        connection.execute(
            "LOCK TABLE pongdang_data.condition_snapshot IN ACCESS EXCLUSIVE MODE"
        )
        legacy_count, legacy_generation = connection.execute(
            "SELECT count(*),max(generation_id) FROM pongdang_data.condition_snapshot"
        ).fetchone()
        if legacy_count == 0:
            return 0
        latest = connection.execute(
            "SELECT id,record_count FROM pongdang_data.condition_generation "
            "WHERE result_published ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latest is None or latest[0] <= legacy_generation:
            raise ValueError(
                "Condition snapshot retirement requires a newer result generation"
            )
        if latest[1] <= 0:
            raise ValueError(
                "Condition snapshot retirement requires a nonempty result generation"
            )
        result_exists = connection.execute(
            "SELECT EXISTS(SELECT 1 FROM pongdang_data.condition_result)"
        ).fetchone()[0]
        if not result_exists:
            raise ValueError("Condition snapshot retirement requires stored results")
        connection.execute("TRUNCATE pongdang_data.condition_snapshot")
        return legacy_count


def reconcile_places(settings: Settings) -> int:
    """Apply only catalogue identity metadata, preserving unrelated migrations."""
    from app.place_identity import initialize_place_identity

    with connect(settings) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('pongdang-schema'))")
        row = connection.execute(
            "SELECT version FROM pongdang_data.schema_version WHERE id=1"
        ).fetchone()
        if row is None or not 10 <= row[0] <= VERSION:
            raise ValueError("Place reconciliation requires an initialized v10+ schema")
        return initialize_place_identity(connection)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--remove-demo", action="store_true")
    parser.add_argument("--reconcile-places", action="store_true")
    parser.add_argument("--retire-condition-snapshots", action="store_true")
    args = parser.parse_args()
    if not (
        args.initialize
        or args.remove_demo
        or args.reconcile_places
        or args.retire_condition_snapshots
    ):
        parser.error(
            "Specify --initialize, --remove-demo, --reconcile-places "
            "or --retire-condition-snapshots"
        )
    try:
        settings = Settings()
        created = initialize(settings) if args.initialize else False
        if args.remove_demo:
            remove_demo(settings)
        aliases = reconcile_places(settings) if args.reconcile_places else None
        retired = (
            retire_condition_snapshots(settings)
            if args.retire_condition_snapshots
            else None
        )
    except Exception as error:
        # Provider payloads and SQL parameters may contain private data. Report
        # only the error category and SQLSTATE, never the exception message.
        sqlstate = getattr(error, "sqlstate", None) or "unknown"
        raise SystemExit(
            "Pongdang schema initialization failed "
            f"({type(error).__name__}, SQLSTATE {sqlstate}); "
            "no partial changes committed"
        ) from None
    if aliases is not None:
        print(f"Pongdang place aliases reconciled: {aliases}")
    elif args.initialize or args.remove_demo:
        print(
            "Pongdang schema initialized"
            if created
            else "Pongdang schema already initialized"
        )
    if retired is not None:
        print(f"Pongdang condition snapshots retired: {retired}")


if __name__ == "__main__":
    main()
