"""Atomic MCP job deletion, using only synthetic local data."""

import sqlite3

import pytest
from meta_ads_collector_mcp.schemas import MCPError, Search
from meta_ads_collector_mcp.storage import Store

from meta_ads_collector.client import MetaAdsClient


def completed(store):
    job_id = store.create_job({"search": {"query": "fixture"}})
    assert store.claim(job_id, "fixture")
    assert store.save_ad(job_id, "fixture", {"id": "1"})
    store.event(job_id, "saved", {"id": "1"})
    store.release(job_id, "fixture", "COMPLETED")
    return job_id


def snapshot(store):
    with store.db() as db:
        return {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("jobs", "ads", "events")
        }


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("missing", "not_found"),
        ("duplicate", "invalid_input"),
        ("queued", "job_active"),
        ("running", "job_active"),
        ("remote_paused", "job_active"),
        ("busy", "job_active"),
    ],
)
def test_rejected_batch_keeps_all_records_and_releases_locks(service, case, code):
    store = service.store
    first = completed(store)
    other = store.create_job({}) if case in ("queued", "running", "remote_paused") else completed(store)
    if case in ("running", "remote_paused"):
        assert store.claim(other, "another-worker")
        if case == "remote_paused":
            store.update(other, "another-worker", state="PAUSED")
    second = {"missing": "absent", "duplicate": first}.get(case, other)
    before = snapshot(store)
    if case == "busy":
        service.job_lock(second).acquire()
    try:
        with pytest.raises(MCPError) as error:
            service.jobs("delete", [first, second])
        assert error.value.code == code
        assert snapshot(Store(store.directory)) == before
        assert not service.job_lock(first).locked()
    finally:
        if case == "busy":
            service.job_lock(second).release()


def test_database_failure_rolls_back_deletions_and_cascades(service):
    store = service.store
    batch = [completed(store), completed(store)]
    with store.db() as db:
        db.execute("""
            CREATE TRIGGER stop_second BEFORE DELETE ON jobs
            WHEN (SELECT count(*) FROM jobs) = 1
            BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END
        """)
    before = snapshot(store)
    with pytest.raises(sqlite3.IntegrityError, match="fixture interruption"):
        service.jobs("delete", batch)
    assert snapshot(Store(store.directory)) == before
    assert all(not service.job_lock(job_id).locked() for job_id in batch)


def test_delete_batch_preserves_unrelated_records_and_response(service):
    store = service.store
    completed(store)
    before = snapshot(store)
    batch = [completed(store) for _ in range(20)]
    assert service.jobs("delete", batch) == {"action": "delete", "job_ids": batch}
    assert snapshot(Store(store.directory)) == before


def test_paused_run_is_disposed_only_after_commit(service, monkeypatch):
    rows = [{"ad_archive_id": str(i), "page_id": "1", "page_name": "Fixture"} for i in range(1, 4)]
    monkeypatch.setattr(MetaAdsClient, "search_ads", lambda self, **kwargs: ({"ads": rows}, None))
    job_id = service.search(Search(query="fixture"), batch_size=1)["result_set_id"]
    run = service.runs[job_id]
    with pytest.raises(MCPError, match="Unknown"):
        service.jobs("delete", [job_id, "absent"])
    assert service.runs[job_id] is run and not run.finished
    assert service.continue_search(job_id, batch_size=1)["job"]["count"] == 2

    service.jobs("delete", [job_id, completed(service.store)])
    assert job_id not in service.runs
    assert run.finished and not run.thread.is_alive()
    assert snapshot(service.store) == {"jobs": [], "ads": [], "events": []}
