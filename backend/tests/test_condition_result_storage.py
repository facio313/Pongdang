"""Bounded published result history on the disposable Pongdang database."""

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from test_condition_score_integration import database as database
from test_condition_score_integration import source, station

from app.data_reader import DataReader
from app.ingestion.storage import store_batch
from app.schema import connect
from app.water_index.condition_api import ConditionQuery
from app.water_index.condition_producer import produce_conditions
from app.water_index.condition_result import (
    DETAIL_FIELDS,
    content_digest,
    result_payload,
)
from app.water_index.condition_storage import (
    RESULT_LOCK,
    _prune_result_history,
    _unavailable,
    projection_revision,
    prune_condition_results,
    publish_conditions,
    read_condition_set,
    read_condition_summaries,
)

KST = ZoneInfo("Asia/Seoul")


def test_retention_skips_an_active_publisher(database):
    for lock in (RESULT_LOCK, "pongdang-job/condition_projection"):
        with connect(database) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [lock])
            assert prune_condition_results(database) is None


def test_retention_runs_without_a_new_publication(database):
    store_batch(database, source())
    _, spot = station(database)
    published_at = datetime.now(UTC) - timedelta(seconds=1)
    with connect(database) as connection:
        revision = projection_revision(connection)
    activities = ("swim", "surf", "relax", "mudflat", "onsen", "rafting")
    records = []
    for activity in activities:
        payload = _unavailable(
            ConditionQuery(spot_id=spot, activity=activity, mode="observation"),
            published_at,
            published_at,
            {"latest_generation_id": None, "name": "Disposable place"},
        ).model_dump(mode="json")
        records.append(
            dict(
                spot_id=spot,
                activity=activity,
                mode="observation",
                target_start=published_at,
                target_end=published_at + timedelta(hours=1),
                payload=payload,
            )
        )
    assert publish_conditions(
        database,
        records=records,
        computed_at=published_at,
        source_revision=revision,
    ) == len(records)
    with connect(database) as connection:
        today = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        today = today.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = today
        future_end = today + timedelta(days=8)
        bounds = {
            "swim": (cutoff - timedelta(hours=2), cutoff - timedelta(hours=1)),
            "surf": (cutoff - timedelta(hours=1), cutoff + timedelta(hours=1)),
            "relax": (future_end - timedelta(hours=1), future_end + timedelta(hours=1)),
            "mudflat": (
                future_end + timedelta(hours=1),
                future_end + timedelta(hours=2),
            ),
            "onsen": (cutoff - timedelta(hours=1), cutoff),
            "rafting": (future_end - timedelta(hours=1), future_end),
        }
        for activity, (begin, end) in bounds.items():
            connection.execute(
                "UPDATE pongdang_data.condition_result "
                "SET target_start=%s,target_end=%s "
                "WHERE spot_id=%s AND activity=%s",
                [begin, end, spot, activity],
            )
        generation_count = connection.execute(
            "SELECT count(*) FROM pongdang_data.condition_generation"
        ).fetchone()[0]
        evidence_count = connection.execute(
            "SELECT count(*) FROM pongdang_data.conditions_observationsnapshot"
        ).fetchone()[0]
    # Every phase shares the catch-up budget, including future deletion and
    # clipping. Old rows left to a later pass must never become empty ranges.
    with connect(database) as connection:
        assert _prune_result_history(connection, batch_size=1) == 1
        assert connection.execute(
            "SELECT count(*) FROM pongdang_data.condition_result WHERE target_end<=%s",
            [cutoff],
        ).fetchone() == (1,)
    changes = []
    for _ in range(5):
        with connect(database) as connection:
            changes.append(_prune_result_history(connection, batch_size=1))
    assert changes == [1, 1, 1, 1, 0]
    assert prune_condition_results(database) == 0
    with connect(database) as connection:
        rows = connection.execute(
            "SELECT activity,target_start,target_end "
            "FROM pongdang_data.condition_result ORDER BY activity"
        ).fetchall()
        assert rows == [
            ("rafting", future_end - timedelta(hours=1), future_end),
            ("relax", future_end - timedelta(hours=1), future_end),
            ("surf", cutoff, cutoff + timedelta(hours=1)),
        ]
        assert (
            connection.execute(
                "SELECT count(*) FROM pongdang_data.condition_generation"
            ).fetchone()[0]
            == generation_count
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM pongdang_data.conditions_observationsnapshot"
            ).fetchone()[0]
            == evidence_count
        )


def test_identical_republication_reuses_detail_json(database):
    first_at = datetime.now(UTC) - timedelta(minutes=2)
    store_batch(database, source(fetched_at=first_at - timedelta(minutes=1)))
    _, spot = station(database)
    assert produce_conditions(database, now=first_at) > 0
    with connect(database) as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            previous = cursor.execute(
                "SELECT *,ctid AS heap_id FROM pongdang_data.condition_result "
                "WHERE spot_id=%s AND activity='swim' AND mode='observation' "
                "ORDER BY target_start",
                [spot],
            ).fetchall()
        columns = {
            row[0]
            for row in connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='pongdang_data' "
                "AND table_name='condition_result'"
            ).fetchall()
        }
        assert "detail" in columns
        assert set(DETAIL_FIELDS).isdisjoint(columns)
        assert set(previous[0]["detail"]) == set(DETAIL_FIELDS) | {"place_kind"}
        assert previous[0]["detail"]["place_kind"] is None
        revision = projection_revision(connection)
        # This ordinary input revision does not revoke the earlier publication.
        connection.execute(
            "UPDATE pongdang_data.conditions_observationmetric "
            "SET numeric_value=numeric_value+1"
        )
        revision = projection_revision(connection)
    records = [
        dict(
            spot_id=row["spot_id"],
            activity=row["activity"],
            mode=row["mode"],
            target_start=row["target_start"],
            target_end=row["target_end"],
            payload=result_payload(row),
        )
        for row in previous
    ]
    assert all(
        content_digest(record["payload"]) == row["content_digest"]
        for record, row in zip(records, previous, strict=True)
    )
    second_at = first_at + timedelta(minutes=1)
    assert publish_conditions(
        database,
        records=records,
        computed_at=second_at,
        source_revision=revision,
    ) == len(records)
    with connect(database) as connection:
        latest = connection.execute(
            "SELECT id,reused_count FROM pongdang_data.condition_generation "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        with connection.cursor(row_factory=dict_row) as cursor:
            current = cursor.execute(
                "SELECT *,ctid AS heap_id FROM pongdang_data.condition_result "
                "WHERE spot_id=%s AND activity='swim' AND mode='observation' "
                "ORDER BY target_start",
                [spot],
            ).fetchall()
    assert latest[1] == len(previous)
    assert [row["generation_id"] for row in current] == [
        row["generation_id"] for row in previous
    ]
    assert [row["heap_id"] for row in current] == [row["heap_id"] for row in previous]
    assert [row["content_digest"] for row in current] == [
        row["content_digest"] for row in previous
    ]
    shown = asyncio.run(
        read_condition_set(
            DataReader(database),
            [ConditionQuery(spot_id=spot, activity="swim", mode="observation")],
        )
    )[0]
    assert shown.projection.generation_id == latest[0]
    assert shown.projection.status == "ready"


def test_kst_d8_results_are_deleted_and_crossing_interval_is_clipped(database):
    store_batch(database, source())
    _, spot = station(database)
    today = (
        datetime.now(UTC)
        .astimezone(KST)
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )
    cutoff = today
    # The second publication must see a completed historical interval, even
    # when the test runs during the first hour of the KST day.
    history_end = min(
        cutoff + timedelta(hours=1), cutoff + (datetime.now(UTC) - cutoff) / 2
    )
    old_at = cutoff - timedelta(hours=4)
    with connect(database) as connection:
        revision = projection_revision(connection)

    def record(activity, start, end, computed_at):
        query = ConditionQuery(spot_id=spot, activity=activity, mode="observation")
        payload = _unavailable(
            query,
            computed_at,
            computed_at,
            {"latest_generation_id": None, "name": "Disposable place"},
        ).model_dump(mode="json")
        return dict(
            spot_id=spot,
            activity=activity,
            mode="observation",
            target_start=start,
            target_end=end,
            payload=payload,
        )

    assert (
        publish_conditions(
            database,
            records=[
                record(
                    "swim",
                    cutoff - timedelta(hours=3),
                    cutoff - timedelta(hours=2),
                    old_at,
                ),
                record(
                    "swim",
                    cutoff - timedelta(hours=1),
                    history_end,
                    old_at,
                ),
            ],
            computed_at=old_at,
            source_revision=revision,
        )
        == 2
    )
    with connect(database) as connection:
        assert connection.execute(
            "SELECT target_start,target_end FROM pongdang_data.condition_result "
            "WHERE spot_id=%s AND activity='swim' ORDER BY target_start",
            [spot],
        ).fetchall() == [(cutoff, history_end)]
    current_at = datetime.now(UTC)
    assert (
        publish_conditions(
            database,
            records=[
                record("surf", current_at, current_at + timedelta(hours=1), current_at)
            ],
            computed_at=current_at,
            source_revision=revision,
        )
        == 1
    )
    with connect(database) as connection:
        rows = connection.execute(
            "SELECT target_start,target_end FROM pongdang_data.condition_result "
            "WHERE spot_id=%s AND activity='swim' ORDER BY target_start",
            [spot],
        ).fetchall()
        assert rows == [(cutoff, history_end)]
        assert connection.execute(
            "SELECT count(*) FROM pongdang_data.condition_result "
            "WHERE target_start<%s OR target_end<=%s",
            [cutoff, cutoff],
        ).fetchone() == (0,)


def test_only_changed_future_interval_rewrites_detail(database, monkeypatch):
    from app.water_index import condition_storage

    staged = []
    original_merge = condition_storage._merge_result_stage

    def observe_stage(connection, computed_at):
        staged.append(
            connection.execute(
                "SELECT (SELECT count(*) FROM condition_result_stage),"
                "(SELECT count(*) FROM condition_result_unchanged)"
            ).fetchone()
        )
        return original_merge(connection, computed_at)

    monkeypatch.setattr(condition_storage, "_merge_result_stage", observe_stage)
    store_batch(database, source())
    _, spot = station(database)
    start = datetime.now(UTC) + timedelta(hours=1)
    first_at = datetime.now(UTC) - timedelta(minutes=2)
    with connect(database) as connection:
        revision = projection_revision(connection)

    def rows(names):
        for index, name in enumerate(names):
            payload = _unavailable(
                ConditionQuery(spot_id=spot, activity="swim", mode="forecast"),
                first_at,
                first_at,
                {"latest_generation_id": None, "name": name},
            ).model_dump(mode="json")
            yield dict(
                spot_id=spot,
                activity="swim",
                mode="forecast",
                target_start=start + timedelta(hours=index),
                target_end=start + timedelta(hours=index + 1),
                payload=payload,
            )

    assert (
        publish_conditions(
            database,
            records=rows(("첫째", "둘째", "셋째")),
            computed_at=first_at,
            source_revision=revision,
        )
        == 3
    )
    with connect(database) as connection:
        original = connection.execute(
            "SELECT generation_id,content_digest FROM "
            "pongdang_data.condition_result ORDER BY target_start"
        ).fetchall()
    assert (
        publish_conditions(
            database,
            records=rows(("첫째", "변경", "셋째")),
            computed_at=first_at + timedelta(minutes=1),
            source_revision=revision,
        )
        == 3
    )
    with connect(database) as connection:
        latest = connection.execute(
            "SELECT id,reused_count FROM pongdang_data.condition_generation "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        result = connection.execute(
            "SELECT generation_id,content_digest "
            "FROM pongdang_data.condition_result ORDER BY target_start"
        ).fetchall()
    assert staged == [(3, 0), (1, 2)]
    assert latest[1] == 2
    assert [row[0] for row in result] == [original[0][0], latest[0], original[2][0]]
    assert result[0][1] == original[0][1]
    assert result[2][1] == original[2][1]
    broad = next(rows(("첫째",)))
    broad["target_end"] = start + timedelta(hours=3)
    assert (
        publish_conditions(
            database,
            records=[broad],
            computed_at=first_at + timedelta(seconds=90),
            source_revision=revision,
        )
        == 1
    )
    with connect(database) as connection:
        latest = connection.execute(
            "SELECT id,reused_count FROM pongdang_data.condition_generation "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        result = connection.execute(
            "SELECT generation_id,place_name "
            "FROM pongdang_data.condition_result ORDER BY target_start"
        ).fetchall()
    assert latest[1] == 1
    assert result == [
        (original[0][0], "첫째"),
        (latest[0], "첫째"),
        (latest[0], "첫째"),
    ]


def test_expired_context_refresh_keeps_forecast_score_and_updates_evidence(
    database, monkeypatch
):
    from test_condition_producer_integration import inputs

    from app.water_index import condition_storage

    first = datetime.now(UTC) - timedelta(minutes=5)
    target = first + timedelta(days=2)
    store_batch(
        database,
        source(
            mode="forecast",
            observed_at=target,
            issued_at=first - timedelta(hours=1),
            fetched_at=first - timedelta(minutes=1),
            valid_until=target + timedelta(hours=1),
        ),
    )
    _, spot = station(database)
    q = ConditionQuery(spot_id=spot, activity="swim", mode="forecast", at=target)
    loaded, _, _ = inputs(database, first)
    place = next(p for p in loaded.places if p["id"] == spot)
    base = loaded.envelope(place, q, target, first).model_dump(mode="json")
    assert base["condition_score"]["score"] is not None
    with connect(database) as c:
        revision = projection_revision(c)
    writes = []
    merge = condition_storage._merge_result_stage

    def observe(c, at):
        reused = merge(c, at)
        writes.append(
            c.execute(
                "SELECT n_tup_ins,n_tup_upd,n_tup_del FROM pg_stat_xact_user_tables "
                "WHERE relid='pongdang_data.condition_result'::regclass"
            ).fetchone()
        )
        return reused

    monkeypatch.setattr(condition_storage, "_merge_result_stage", observe)
    for step, snapshot in enumerate((101, 102, 102)):
        now = first + timedelta(minutes=step)
        metric = base["metrics"][0]
        evidence = {
            **metric["evidence"][0],
            "provider": "kma_ultra_forecast",
            "snapshot_id": snapshot,
            "observed_at": first.isoformat(),
            "valid_from": first.isoformat(),
            "valid_until": (first + timedelta(hours=2)).isoformat(),
        }
        context = {
            **metric,
            "relation": "containing_forecast_grid",
            "station_id": 991,
            "status": "stale",
            "value": None,
            "reason_codes": ["measurement_expired"],
            "evidence": [evidence],
        }
        record = dict(
            spot_id=spot,
            activity="swim",
            mode="forecast",
            target_start=target,
            target_end=target + timedelta(hours=1),
            payload={**base, "as_of": now.isoformat(), "context_metrics": [context]},
        )
        assert (
            publish_conditions(
                database, records=[record], computed_at=now, source_revision=revision
            )
            == 1
        )
        shown = asyncio.run(read_condition_set(DataReader(database), [q]))[0]
        summary = asyncio.run(read_condition_summaries(DataReader(database), [q]))[0]
        assert shown.context_metrics[0].evidence[0].snapshot_id == snapshot
        assert shown.context_metrics[0].status == "stale"
        assert shown.condition_score.model_dump(mode="json") == base["condition_score"]
        assert summary.condition_score == shown.condition_score
        with connect(database) as c:
            assert (
                snapshot
                in c.execute(
                    "SELECT source_snapshot_ids FROM pongdang_data.condition_result"
                ).fetchone()[0]
            )
    assert writes == [(1, 0, 0), (0, 1, 0), (0, 0, 0)]


def test_hard_invalidation_gap_and_two_publications_never_revive_old_score(database):
    store_batch(database, source())
    _, spot = station(database)
    assert produce_conditions(database) > 0
    with connect(database) as connection:
        original = connection.execute(
            "SELECT condition_score FROM pongdang_data.condition_result "
            "WHERE spot_id=%s AND activity='swim' AND mode='observation' "
            "ORDER BY target_start DESC LIMIT 1",
            [spot],
        ).fetchone()[0]
        assert original["score"] is not None
        connection.execute(
            "UPDATE pongdang_data.spots_waterspot SET name=name || ' corrected' "
            "WHERE id=%s",
            [spot],
        )
        revision = projection_revision(connection)
        invalidated_at = connection.execute(
            "SELECT invalidated_at FROM pongdang_data.condition_source_revision "
            "WHERE id=1"
        ).fetchone()[0]
        connection.execute(
            "UPDATE pongdang_data.spots_waterspot SET name=name || ' again' "
            "WHERE id=%s",
            [spot],
        )
        revision = projection_revision(connection)
        assert (
            connection.execute(
                "SELECT invalidated_at FROM pongdang_data.condition_source_revision "
                "WHERE id=1"
            ).fetchone()[0]
            == invalidated_at
        )

    pending = asyncio.run(
        read_condition_set(
            DataReader(database),
            [ConditionQuery(spot_id=spot, activity="swim", mode="observation")],
        )
    )[0]
    assert pending.condition_score.score is None
    assert pending.projection.status == "pending"

    def unknown_record(at):
        payload = _unavailable(
            ConditionQuery(spot_id=spot, activity="swim", mode="observation"),
            at,
            at,
            {"latest_generation_id": None, "name": "Corrected place"},
        ).model_dump(mode="json")
        return dict(
            spot_id=spot,
            activity="swim",
            mode="observation",
            target_start=at,
            target_end=at + timedelta(hours=1),
            payload=payload,
        )

    first_at = datetime.now(UTC)
    assert first_at > invalidated_at
    assert (
        publish_conditions(
            database,
            records=[unknown_record(first_at)],
            computed_at=first_at,
            source_revision=revision,
        )
        == 1
    )
    gap_at = invalidated_at + (first_at - invalidated_at) / 2
    first_gap = asyncio.run(
        read_condition_set(
            DataReader(database),
            [
                ConditionQuery(
                    spot_id=spot,
                    activity="swim",
                    mode="observation",
                    at=gap_at,
                )
            ],
        )
    )[0]
    assert first_gap.condition_score.score is None
    second_at = datetime.now(UTC)
    assert (
        publish_conditions(
            database,
            records=[unknown_record(second_at)],
            computed_at=second_at,
            source_revision=revision,
        )
        == 1
    )
    shown = asyncio.run(
        read_condition_set(
            DataReader(database),
            [
                ConditionQuery(
                    spot_id=spot,
                    activity="swim",
                    mode="observation",
                    at=gap_at,
                ),
                ConditionQuery(spot_id=spot, activity="swim", mode="observation"),
            ],
        )
    )
    assert shown[0].condition_score.score is None
    assert shown[1].condition_score.score is None
    assert shown[1].projection.status == "ready"


def test_missing_key_after_hard_invalidation_does_not_revive_old_score(database):
    store_batch(database, source())
    _, spot = station(database)
    assert produce_conditions(database) > 0
    with connect(database) as connection:
        old_score = connection.execute(
            "SELECT condition_score FROM pongdang_data.condition_result "
            "WHERE spot_id=%s AND activity='swim' AND mode='observation' "
            "ORDER BY target_start DESC LIMIT 1",
            [spot],
        ).fetchone()[0]["score"]
        assert old_score is not None
        connection.execute(
            "UPDATE pongdang_data.spots_waterspot SET name=name || ' corrected' "
            "WHERE id=%s",
            [spot],
        )
        revision = projection_revision(connection)
        invalidated_at = connection.execute(
            "SELECT invalidated_at FROM pongdang_data.condition_source_revision "
            "WHERE id=1"
        ).fetchone()[0]

    published_at = datetime.now(UTC)
    payload = _unavailable(
        ConditionQuery(spot_id=spot, activity="surf", mode="observation"),
        published_at,
        published_at,
        {"latest_generation_id": None, "name": "Corrected place"},
    ).model_dump(mode="json")
    assert (
        publish_conditions(
            database,
            records=[
                dict(
                    spot_id=spot,
                    activity="surf",
                    mode="observation",
                    target_start=published_at,
                    target_end=published_at + timedelta(hours=1),
                    payload=payload,
                )
            ],
            computed_at=published_at,
            source_revision=revision,
        )
        == 1
    )
    with connect(database) as connection:
        assert connection.execute(
            "SELECT target_end FROM pongdang_data.condition_result "
            "WHERE spot_id=%s AND activity='swim' AND mode='observation' "
            "ORDER BY target_start DESC LIMIT 1",
            [spot],
        ).fetchone() == (invalidated_at,)

    query = ConditionQuery(spot_id=spot, activity="swim", mode="observation")
    detail = asyncio.run(read_condition_set(DataReader(database), [query]))[0]
    summary = asyncio.run(read_condition_summaries(DataReader(database), [query]))[0]
    assert detail.condition_score.status == "unavailable"
    assert detail.condition_score.score is None
    assert detail.projection.status == "pending"
    assert detail.projection.retention_allowed is False
    assert summary.condition_score.status == "unavailable"
    assert summary.condition_score.score is None
    assert summary.retention_allowed is False


def test_observation_replaces_midnight_copies_but_keeps_reusable_island(
    database, monkeypatch
):
    from test_condition_producer_integration import inputs

    from app.water_index import condition_storage
    from app.water_index.conditions import summarize_conditions

    now = datetime.now(UTC)
    today = now.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    first = now - min(timedelta(minutes=2), (now - today) / 2)
    second = first + (now - first) / 2
    store_batch(
        database,
        source(
            fetched_at=first - timedelta(minutes=1),
            valid_until=today + timedelta(days=6),
        ),
    )
    _, spot = station(database)
    query = ConditionQuery(spot_id=spot, activity="swim", mode="observation")
    loaded, _, _ = inputs(database, first)
    place = next(p for p in loaded.places if p["id"] == spot)
    original = loaded.envelope(place, query, first, first)
    assert original.condition_score.score is not None
    payload = original.model_dump(mode="json")
    with connect(database) as connection:
        revision = projection_revision(connection)

    def record(start, end, name):
        return dict(
            spot_id=spot,
            activity="swim",
            mode="observation",
            target_start=start,
            target_end=end,
            payload={**payload, "place_name": name},
        )

    def publish(at, records):
        assert publish_conditions(
            database, records=records, computed_at=at, source_revision=revision
        ) == len(records)

    def rows():
        with connect(database) as connection:
            return connection.execute(
                "SELECT target_start,target_end,place_name,ctid,generation_id "
                "FROM pongdang_data.condition_result ORDER BY target_start"
            ).fetchall()

    boundaries = [first, *(today + timedelta(days=d) for d in range(1, 6))]
    publish(
        first,
        [
            record(begin, end, "same" if n == 2 else "old")
            for n, (begin, end) in enumerate(
                zip(boundaries, boundaries[1:], strict=False)
            )
        ],
    )
    prior = rows()
    publish(second, [record(second, boundaries[-1], "same")])
    saved = rows()
    assert [r[:3] for r in saved] == [
        (first, second, "old"),
        (second, boundaries[2], "same"),
        (boundaries[2], boundaries[3], "same"),
        (boundaries[3], boundaries[5], "same"),
    ]
    assert saved[2] == prior[2]
    # A repeated observation spanning the publication clock needs only its
    # original key. No new temporary evidence or permanent row is necessary.
    stages = []
    merge = condition_storage._merge_result_stage

    def inspect(connection, computed_at):
        stages.append(
            connection.execute(
                "SELECT count(*) FROM condition_result_stage"
            ).fetchone()[0]
        )
        return merge(connection, computed_at)

    monkeypatch.setattr(condition_storage, "_merge_result_stage", inspect)
    publish(
        now, [record(max(now, start), end, name) for start, end, name, *_ in saved[1:]]
    )
    assert stages == [0]
    assert rows() == saved
    # Simulate reads on both sides of midnight without future observations.
    for at, name in [
        (first, "old"),
        (second, "same"),
        (now, "same"),
        *((at, "same") for at in boundaries[1:-1]),
    ]:
        reader = DataReader(database)
        target = query.model_copy(update={"at": at})
        clock = max(now, at)
        result = asyncio.run(read_condition_set(reader, [target], now=clock))[0]
        summary = asyncio.run(read_condition_summaries(reader, [target], now=clock))[0]
        assert result.place_name == name
        assert result.condition_score == original.condition_score
        assert result.metrics == original.metrics
        assert result.at == at
        assert summary == summarize_conditions(result)
