"""Regressions for the MCP defects of the 2026-12-04 QA round.

Offline and synthetic: the Meta search transport is replaced with invented
rows, and a worker crash is modelled the way the store sees it (an owner that
stopped renewing its lease).

* A cancelled job whose worker died cannot stay ``RUNNING``: a surviving
  process records ``CANCELLED``, keeps the committed rows, and the documented
  resume and delete work.
* At the request budget only requests that were sent are counted, and the
  budget stop is not reported as an error.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest
from meta_ads_collector_mcp.schemas import Cancelled, MCPError, Search
from meta_ads_collector_mcp.service import Service

from meta_ads_collector import Ad
from meta_ads_collector.client import MetaAdsClient
from meta_ads_collector.exceptions import RateLimitError

CRASHED = "crashed-worker"


def synthetic_row(number: int) -> dict:
    """An invented Ad Library row; no real advertiser, ad or media."""
    return {
        "ad_archive_id": str(9100 + number),
        "page_id": "8100",
        "page_name": "QA Advertiser",
        "body": {"text": f"Synthetic ad {number}"},
        "start_date": int(datetime(2024, 5, 9 + number, 12, tzinfo=timezone.utc).timestamp()),
        "publisher_platform": ["facebook"],
        "is_active": True,
    }


PAGES = [[synthetic_row(1), synthetic_row(2)], [synthetic_row(2), synthetic_row(3)], [synthetic_row(4)]]
ALL_IDS = ["9101", "9102", "9103", "9104"]


def record(number: int) -> dict:
    return Ad.from_graphql_response(synthetic_row(number)).to_dict()


def synthetic_transport(monkeypatch, pages=PAGES):
    """Replace the Meta search transport; returns the list of requests that reached it."""
    calls = []

    def search(self, **kwargs):
        calls.append(kwargs.copy())
        index = int(kwargs["cursor"] or 0)
        return {"ads": pages[index]}, str(index + 1) if index + 1 < len(pages) else None

    monkeypatch.setattr(MetaAdsClient, "search_ads", search)
    return calls


def spec(**changes) -> Search:
    return Search(**{"query": "qa", "rate_limit_delay": 0, "jitter": 0, **changes})


def stored_ids(service, job_id) -> list[str]:
    return [row["id"] for row in service.store.records(job_id)]


def kinds(service, job_id) -> list[str]:
    return [event["kind"] for event in service.store.events(job_id)]


# ---------------------------------------------------------------------------
# Cancelled jobs after a worker crash
# ---------------------------------------------------------------------------

CHECKPOINT = {"cursor": "1", "session_id": "synthetic-session", "collation_token": "synthetic-collation"}


def running_elsewhere(service) -> str:
    """A job another process is running: two committed rows and a checkpoint on the second page."""
    job_id = service.store.create_job(service.freeze(spec()))
    assert service.store.claim(job_id, CRASHED)
    assert service.store.save_ad(job_id, CRASHED, record(1))
    assert service.store.save_ad(job_id, CRASHED, record(2))
    service.store.update(job_id, CRASHED, checkpoint=CHECKPOINT)
    return job_id


def lease_expires(service, job_id) -> None:
    """The owner died: nothing renews its lease any more."""
    with service.store.db() as db:
        db.execute("UPDATE jobs SET lease=? WHERE id=?", (time.time() - 1, job_id))


@pytest.fixture
def orphan(service) -> str:
    """Cancellation acknowledged while the worker was alive; then the worker died."""
    job_id = running_elsewhere(service)
    service.jobs("cancel", [job_id])
    job = service.public_job(job_id)
    assert job["state"] == "RUNNING" and job["cancel_requested"] and job["count"] == 2
    lease_expires(service, job_id)
    return job_id


def test_surviving_process_settles_cancelled_job_of_dead_worker(service, orphan):
    service.tick()
    job = service.store.job(orphan)
    assert job["state"] == "CANCELLED"
    assert job["owner"] is None and job["lease"] == 0
    assert job["cancel"] == 1
    assert stored_ids(service, orphan) == ["9101", "9102"]
    assert job["checkpoint"] == CHECKPOINT
    assert service.futures == {}, "A cancelled job must not be picked up again by itself"
    status = service.jobs("status", [orphan])["jobs"][0]
    assert (status["state"], status["count"], status["cancel_requested"]) == ("CANCELLED", 2, True)


@pytest.mark.parametrize("ticked", [False, True])
def test_settled_job_resumes_from_its_checkpoint_without_duplicates(service, orphan, monkeypatch, ticked):
    calls = synthetic_transport(monkeypatch)
    if ticked:
        service.tick()
    service.jobs("resume", [orphan])
    service.futures[orphan].result(timeout=20)
    job = service.store.job(orphan)
    assert job["state"] == "COMPLETED"
    assert job["cancel"] == 0
    assert job["recovery"] == "checkpoint_replay_with_dedup"
    assert stored_ids(service, orphan) == ALL_IDS
    assert [call["cursor"] for call in calls] == ["1", "2"], "Resume replays the last requested page"
    assert {call["session_id"] for call in calls} == {"synthetic-session"}


@pytest.mark.parametrize("ticked", [False, True])
def test_settled_job_can_be_deleted(service, orphan, ticked):
    if ticked:
        service.tick()
    service.jobs("delete", [orphan])
    with pytest.raises(MCPError, match="Unknown"):
        service.store.job(orphan)


def test_repeating_the_cancel_after_the_crash_settles_the_job(service, orphan):
    service.jobs("cancel", [orphan])
    assert service.store.job(orphan)["state"] == "CANCELLED"
    assert stored_ids(service, orphan) == ["9101", "9102"]


def test_cancel_requested_after_the_worker_died_is_final_at_once(service):
    job_id = running_elsewhere(service)
    lease_expires(service, job_id)
    service.jobs("cancel", [job_id])
    job = service.store.job(job_id)
    assert job["state"] == "CANCELLED" and job["owner"] is None
    assert stored_ids(service, job_id) == ["9101", "9102"]
    assert service.store.pending(8) == []


def test_another_server_or_worker_settles_the_job(service, orphan):
    other = Service(service.store.directory)
    try:
        other.tick()
        assert other.public_job(orphan)["state"] == "CANCELLED"
    finally:
        other.close()
    assert service.public_job(orphan)["state"] == "CANCELLED"


def test_dead_owner_cannot_write_after_the_job_was_settled(service, orphan):
    service.tick()
    with pytest.raises(MCPError, match="lease"):
        service.store.save_ad(orphan, CRASHED, record(3))
    with pytest.raises(MCPError, match="lease"):
        service.store.update(orphan, CRASHED, stats={"requests_made": 9})
    service.store.release(orphan, CRASHED, "FAILED")
    assert service.store.job(orphan)["state"] == "CANCELLED"
    assert stored_ids(service, orphan) == ["9101", "9102"]


def test_live_owner_keeps_a_cancelled_job_until_it_stops(service):
    """Control: with a live lease nothing changes; the owner stops at its next safe boundary."""
    job_id = running_elsewhere(service)
    service.jobs("cancel", [job_id])
    service.tick()
    service.jobs("cancel", [job_id])
    assert service.store.job(job_id)["state"] == "RUNNING"
    assert service.store.job(job_id)["owner"] == CRASHED
    with pytest.raises(MCPError, match="Cancel the job"):
        service.jobs("delete", [job_id])
    with pytest.raises(MCPError, match="Only paused, cancelled or failed"):
        service.jobs("resume", [job_id])
    with pytest.raises(Cancelled):
        service.store.save_ad(job_id, CRASHED, record(3))
    service.store.release(job_id, CRASHED, "CANCELLED")
    assert service.store.job(job_id)["state"] == "CANCELLED"
    assert stored_ids(service, job_id) == ["9101", "9102"]


def test_crashed_job_that_was_not_cancelled_is_still_reclaimed(service, monkeypatch):
    """Control: without a cancellation an expired lease still means recovery, not CANCELLED."""
    calls = synthetic_transport(monkeypatch)
    job_id = running_elsewhere(service)
    lease_expires(service, job_id)
    assert service.store.pending(8) == [job_id]
    service.tick()
    assert service.store.job(job_id)["state"] in ("RUNNING", "COMPLETED")
    service.futures[job_id].result(timeout=20)
    assert service.store.job(job_id)["state"] == "COMPLETED"
    assert stored_ids(service, job_id) == ALL_IDS
    assert [call["cursor"] for call in calls] == ["1", "2"]


# ---------------------------------------------------------------------------
# Request budget accounting
# ---------------------------------------------------------------------------


def assert_one_request_and_no_error(service, job_id, calls, count):
    job = service.public_job(job_id)
    assert len(calls) == 1
    assert job["state"] == "LIMIT_REACHED"
    assert job["count"] == count
    assert job["stats"]["requests_made"] == 1
    assert job["stats"]["errors"] == 0
    assert job["error"] is None
    events = kinds(service, job_id)
    assert events.count("budget_reached") == 1
    assert "error_occurred" not in events
    assert service.jobs("report", [job_id])["reports"][0]["report"]["errors"] == 0


@pytest.mark.parametrize("expired_cursor", [False, True])
def test_recovery_keeps_request_budget_before_first_ad_commit(service, tmp_path, monkeypatch, expired_cursor):
    # Save exactly the database another worker would see after a crash at the first insert.
    recovered = Service(tmp_path / "recovered")
    save = service.store.save_ad

    def snapshot_then_save(*args):
        with service.store.db() as source, recovered.store.db() as target:
            source.backup(target)
        return save(*args)

    monkeypatch.setattr(service.store, "save_ad", snapshot_then_save)
    calls = []

    def page(self, **kwargs):
        calls.append(kwargs["cursor"])
        if kwargs["cursor"]:
            return {"error": "Expired cursor"}, None
        return {"ads": [synthetic_row(1)]}, None

    monkeypatch.setattr(MetaAdsClient, "search_ads", page)
    # A saved cursor costs one earlier request, one replay and one restart.
    cap = 3 if expired_cursor else 1
    job_id = service.store.create_job(service.freeze(spec(max_requests=cap)))
    if expired_cursor:
        assert service.store.claim(job_id, CRASHED)
        service.store.update(job_id, CRASHED, checkpoint=CHECKPOINT, stats={"requests_made": 1})
        service.store.release(job_id, CRASHED, "QUEUED")
    try:
        service.execute(job_id, 8)
        assert stored_ids(service, job_id) == ["9101"]
        assert stored_ids(recovered, job_id) == []
        lease_expires(recovered, job_id)
        recovered.tick()
        recovered.futures[job_id].result(timeout=10)
        job = recovered.public_job(job_id)
        assert calls == (["1", None] if expired_cursor else [None])
        assert job["state"] == "LIMIT_REACHED"
        assert job["stats"]["requests_made"] == cap
        assert job["stats"]["errors"] == 0
        assert job["count"] == 0
        assert kinds(recovered, job_id).count("budget_reached") == 1
        assert "error_occurred" not in kinds(recovered, job_id)
    finally:
        recovered.close()


def test_request_budget_counts_only_the_request_that_was_sent(service, monkeypatch):
    calls = synthetic_transport(monkeypatch)
    result = service.search(spec(max_requests=1), batch_size=8)
    assert [ad["id"] for ad in result["ads"]] == ["9101", "9102"]
    assert_one_request_and_no_error(service, result["result_set_id"], calls, 2)


def test_continuation_at_the_request_budget_gives_one_request_and_no_error(service, monkeypatch):
    calls = synthetic_transport(monkeypatch)
    first = service.search(spec(max_requests=1), batch_size=1)
    job_id = first["result_set_id"]
    assert first["continuation"] == job_id and [ad["id"] for ad in first["ads"]] == ["9101"]
    second = service.continue_search(job_id, 8)
    assert [ad["id"] for ad in second["ads"]] == ["9102"]
    assert_one_request_and_no_error(service, job_id, calls, 2)


def test_continuation_after_restart_does_not_count_the_unsent_replay(service, monkeypatch):
    calls = synthetic_transport(monkeypatch)
    job_id = service.search(spec(max_requests=1), batch_size=1)["result_set_id"]
    service.close()
    reopened = Service(service.store.directory)
    try:
        result = reopened.continue_search(job_id, 8)
        assert result["ads"] == []
        assert_one_request_and_no_error(reopened, job_id, calls, 1)
    finally:
        reopened.close()


def test_budget_stop_after_cursor_fallback_counts_sent_requests_without_an_error(service, monkeypatch):
    calls = synthetic_transport(monkeypatch)
    job_id = service.search(spec(max_requests=3), batch_size=3)["result_set_id"]
    assert len(calls) == 2
    service.close()

    def expired(self, **kwargs):
        calls.append(kwargs.copy())
        return {"error": "Invalid expired cursor"}, None

    monkeypatch.setattr(MetaAdsClient, "search_ads", expired)
    reopened = Service(service.store.directory)
    try:
        reopened.continue_search(job_id, 3)
        job = reopened.public_job(job_id)
        assert len(calls) == 3
        assert job["state"] == "LIMIT_REACHED"
        assert job["stats"]["requests_made"] == 3
        assert job["stats"]["errors"] == 0
        assert "error_occurred" not in kinds(reopened, job_id)
        assert kinds(reopened, job_id).count("budget_reached") == 1
    finally:
        reopened.close()


def test_upstream_error_is_still_counted_and_reported(service, monkeypatch):
    """Control: a real transport error keeps its count, its event and its FAILED state."""
    calls = synthetic_transport(monkeypatch)
    transport = MetaAdsClient.search_ads

    def throttled(self, **kwargs):
        if kwargs["cursor"]:
            calls.append(kwargs.copy())
            raise RateLimitError("Synthetic rate limit", retry_after=2)
        return transport(self, **kwargs)

    monkeypatch.setattr(MetaAdsClient, "search_ads", throttled)
    result = service.search(spec(max_requests=5), batch_size=8)
    job = result["job"]
    assert job["state"] == "FAILED"
    assert job["error"]["code"] == "rate_limited"
    assert len(calls) == 2
    assert job["stats"]["requests_made"] == 2
    assert job["stats"]["errors"] == 1
    assert kinds(service, job["id"]).count("error_occurred") == 1
    assert "budget_reached" not in kinds(service, job["id"])
