"""P2 independent review F4 (reviews/P2.md): cancelling a report job moves it to ``failed`` through the store's
compare-and-set (plans/P2.md section 3.5), from every state before a result exists; nothing of a cancelled job can be scored, reopened or read as a
    result; and a bounded-time sweep fails jobs a lost worker left in ``extracting`` or ``scoring``.

Needs the PostgreSQL stack (fails under REQUIRE_DB_TESTS=1, skips otherwise), like tests/test_extraction_review.py,
whose ``Flow`` driver and fixtures it reuses. All data is fictional.
"""
from __future__ import annotations

import uuid

import pytest

from tests import test_extraction_review as base
from tests.test_extraction_review import N1_CERTAIN, Flow

pg, api, offline, flow = base.pg, base.api, base.offline, base.flow          # the driver's fixtures


# ── F4: cancel ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def revoked(monkeypatch):
    from app.api.v1.routes import jobs

    seen: list[str] = []
    monkeypatch.setattr(jobs, "revoke_task", lambda task_id, terminate=False: seen.append(task_id) or True)
    return seen


def _in_state(flow: Flow, owner: str, state: str) -> str:
    """A fresh job of the owner moved (through the product's own functions) to ``state``."""
    from app.services.review import store

    job = flow.new_job(owner, N1_CERTAIN)
    if state == "queued":
        return job
    if state == "extracting":
        store.begin_extraction(job)
        return job
    flow.extract(job)
    if state == "awaiting_review":
        return job
    assert state == "scoring"
    flow.confirm(job, owner)
    return job


def _cancel(flow: Flow, job: str, uid: str):
    return flow.api.delete(f"/api/v1/jobs/{job}", headers=flow.h(uid))


@pytest.mark.parametrize("state", ["queued", "extracting", "awaiting_review", "scoring"])
def test_f4_cancel_moves_every_pre_result_state_to_failed_and_the_job_is_dead(flow, revoked, state):
    from app.services.review import store

    a = flow.user()
    job = _in_state(flow, a, state)
    assert flow.status(job) == state

    r = _cancel(flow, job, a)
    assert r.status_code == 200 and r.json()["cancelled"] is True
    assert flow.status(job) == "failed"
    assert job in revoked                                              # the Celery task is revoked as well
    assert (f"{job}:score:{flow.revision(job)}" in revoked) == (state == "scoring")
    audit = flow.sql("SELECT details, user_id FROM audit_logs WHERE resource_id = :j AND action = 'report.job.cancel'",
                     j=job)
    assert len(audit) == 1 and audit[0]["details"] == {"from": state} and str(audit[0]["user_id"]) == a
    stamp = flow.sql("SELECT confirmed_at, confirmed_by FROM report_extractions WHERE job_id = :j", j=job)[0]
    assert stamp["confirmed_at"] is None and stamp["confirmed_by"] is None

    # nothing of it can be scored, confirmed, reopened, edited or read as a result (S1)
    with pytest.raises(store.InvalidTransition):
        store.load_scoring_input(job)
    with pytest.raises(store.InvalidTransition):
        store.begin_extraction(job)
    assert flow.reports(job) == []
    assert flow.reopen_api(job, a).status_code == 409
    assert flow.reopen_api(job, a).json()["error"]["code"] == "REOPEN_NOT_ALLOWED"
    assert flow.confirm_api(job, a, revision=flow.revision(job)).json()["error"]["code"] == "JOB_NOT_AWAITING_REVIEW"
    h = flow.h(a)
    assert flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h).status_code == 409
    assert flow.api.get(f"/api/v1/report/{job}/pdf", headers=h).status_code == 409
    assert flow.sign(job, a).status_code == 409
    status = flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()
    assert status["status"] == "failed" and status["result"] is None


def test_f4_a_second_cancel_is_harmless_and_a_finished_job_is_never_touched(flow, revoked):
    a = flow.user()
    job = _in_state(flow, a, "queued")
    assert _cancel(flow, job, a).json()["cancelled"] is True
    revoked.clear()
    again = _cancel(flow, job, a)                                      # already failed: nothing changes
    assert again.status_code == 200 and again.json()["cancelled"] is False and revoked == []
    assert flow.status(job) == "failed"
    assert len(flow.sql("SELECT 1 FROM audit_logs WHERE resource_id = :j AND action = 'report.job.cancel'", j=job)) == 1

    done = flow.completed(a)
    signed = flow.completed(a)
    assert flow.sign(signed, a).status_code in (200, 201)
    for j in (done, signed):
        r = _cancel(flow, j, a)
        assert r.status_code == 200 and r.json()["cancelled"] is False
        assert flow.status(j) == "completed"
        assert flow.result(j, a)["lab_values"]                          # the confirmed result is still readable
    assert revoked == []


def test_f4_cancel_by_another_user_or_without_a_token_changes_nothing(flow, revoked):
    a, b = flow.user(), flow.user()
    job = _in_state(flow, a, "awaiting_review")
    assert _cancel(flow, job, b).status_code == 404
    assert flow.api.delete(f"/api/v1/jobs/{job}").status_code == 401
    assert flow.status(job) == "awaiting_review" and revoked == []


def test_f4_a_late_extraction_task_after_cancel_stores_no_rows_and_does_not_revive_the_job(flow, revoked):
    from app.services.review import store
    from app.services.review.extract import extract_report

    a = flow.user()
    job = _in_state(flow, a, "extracting")
    started = store.begin_extraction(job)
    output = extract_report(started.file_path, started.report_type, started.sex, started.age)  # worker is mid-read
    assert _cancel(flow, job, a).json()["cancelled"] is True
    out = store.persist_extraction(job, output)                         # the worker finishes after the cancel
    assert out["status"] == "failed" and out["rows"] == 0
    assert flow.status(job) == "failed" and flow.rows(job) == []


def test_f4_cancel_after_confirm_stops_the_scoring_task_and_nothing_is_written(flow, revoked):
    from app.services.review import store

    a = flow.user()
    job = _in_state(flow, a, "scoring")
    revision = flow.revision(job)
    assert _cancel(flow, job, a).json()["cancelled"] is True
    with pytest.raises(store.InvalidTransition):                        # the scoring task, delivered anyway
        store.load_scoring_input(job, expected_revision=revision)
    with pytest.raises(store.InvalidTransition):
        store.complete_scoring(job, {"status": "completed", "confirmed": True}, expected_revision=revision)
    assert flow.reports(job) == [] and flow.status(job) == "failed"


def test_f4_cancel_then_confirm_is_refused_and_confirm_then_cancel_leaves_nothing_scored(flow, revoked):
    a = flow.user()
    first = _in_state(flow, a, "awaiting_review")                       # cancel wins
    assert _cancel(flow, first, a).json()["cancelled"] is True
    assert flow.confirm_api(first, a, revision=flow.revision(first)).status_code == 409
    assert flow.status(first) == "failed" and flow.reports(first) == []

    second = _in_state(flow, a, "awaiting_review")                      # confirm wins, then cancel
    flow.confirm(second, a)
    assert _cancel(flow, second, a).json()["cancelled"] is True
    assert flow.status(second) == "failed" and flow.reports(second) == []


def test_f4_concurrent_cancel_and_confirm_always_end_consistent(flow, revoked):
    """Cancel and confirm race on the job row lock, each in its own session and transaction. Whichever wins, the
    end is the same: ``failed``, no result, no confirmation stamp. If confirm won, cancel left ``scoring``; if
    cancel won, confirm was refused as not awaiting review."""
    import asyncio

    from app.db.session import AsyncSessionLocal
    from app.services.review import store

    a = flow.user()
    outcomes = set()
    for _ in range(6):
        job = _in_state(flow, a, "awaiting_review")
        rev = flow.revision(job)

        async def confirm():
            async with AsyncSessionLocal() as db:
                try:
                    await store.confirm_extraction(db, job, a, rev)
                    await db.commit()
                    return "confirmed"
                except store.ReviewError as exc:
                    await db.rollback()
                    return exc.code

        async def cancel():
            async with AsyncSessionLocal() as db:
                previous = await store.cancel_report_job(db, job, a)
                await db.commit()
                return previous

        async def race():
            return await asyncio.gather(confirm(), cancel())

        confirmed, previous = flow.api.portal.call(race)
        outcomes.add((confirmed, previous))
        assert (confirmed, previous) in {("confirmed", "scoring"), ("JOB_NOT_AWAITING_REVIEW", "awaiting_review")}
        assert flow.status(job) == "failed" and flow.reports(job) == []
        stamp = flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]
        assert stamp["confirmed_at"] is None
        assert flow.reopen_api(job, a).status_code == 409                 # a cancelled job is never reopened


# ── F4: bounded-time sweep ──────────────────────────────────────────────────────────────────────────────────

def _backdate(flow: Flow, job: str, seconds: int, *, confirmed: bool = False):
    flow.sql("UPDATE async_jobs SET created_at = now() - make_interval(secs => :s) WHERE id = :j", s=seconds, j=job)
    if confirmed:
        flow.sql("UPDATE report_extractions SET confirmed_at = now() - make_interval(secs => :s) WHERE job_id = :j",
                 s=seconds, j=job)


def test_f4_sweep_fails_only_extracting_and_scoring_jobs_older_than_the_limit(flow):
    from app.services.review import store

    a = flow.user()
    limit = 600
    stale_ext = _in_state(flow, a, "extracting")
    _backdate(flow, stale_ext, limit + 120)                             # extracting for 12 min: worker lost
    fresh_ext = _in_state(flow, a, "extracting")
    _backdate(flow, fresh_ext, limit - 120)                             # 8 min: still inside the limit
    stale_score = _in_state(flow, a, "scoring")
    _backdate(flow, stale_score, limit + 120, confirmed=True)           # scoring since a 12-min-old confirm
    fresh_score = _in_state(flow, a, "scoring")                         # confirmed just now (old upload is not it)
    flow.sql("UPDATE async_jobs SET created_at = now() - interval '3 hours' WHERE id = :j", j=fresh_score)
    old_queued = _in_state(flow, a, "queued")
    _backdate(flow, old_queued, 5 * limit)
    old_review = _in_state(flow, a, "awaiting_review")
    _backdate(flow, old_review, 5 * limit)                              # a clinician may be working on it
    old_done = flow.completed(a)
    _backdate(flow, old_done, 5 * limit)

    failed = store.fail_stale_jobs(max_age_seconds=limit)

    assert {stale_ext, stale_score} <= set(failed)
    assert not ({fresh_ext, fresh_score, old_queued, old_review, old_done} & set(failed))
    assert flow.status(stale_ext) == "failed" and flow.status(stale_score) == "failed"
    assert flow.status(fresh_ext) == "extracting" and flow.status(fresh_score) == "scoring"
    assert flow.status(old_queued) == "queued" and flow.status(old_review) == "awaiting_review"
    assert flow.status(old_done) == "completed" and len(flow.reports(old_done)) == 1
    # a failed scoring job keeps its rows, edits and stamp: the clinician can reopen it (as after fail_scoring)
    assert flow.reopen_api(stale_score, a).status_code == 200
    # a failed extraction has no rows: a re-upload is the way out, never a result
    assert flow.rows(stale_ext) == [] and flow.reports(stale_ext) == []
    # idempotent: a second sweep finds nothing of these
    assert not ({stale_ext, stale_score} & set(store.fail_stale_jobs(max_age_seconds=limit)))


def test_f4_sweep_default_limit_covers_every_task_attempt_and_retry():
    from app.core.config import settings
    from app.services.review import store

    # 3 retries + the first attempt = 4 attempts of at most the hard limit plus its retry delay: the default must
    # be longer than all of them, or the sweep would fail a job a live worker is still processing.
    assert store.default_stale_seconds() >= 4 * settings.TASK_HARD_TIME_LIMIT
    assert store.default_stale_seconds() < 24 * 3600                    # and still bounded: stuck for hours at most


def test_f4_sweep_skips_a_job_that_moved_on_before_its_lock(flow, monkeypatch):
    """The age is re-read under the row lock: a candidate that left ``extracting`` meanwhile is not failed."""
    from app.services.review import store

    a = flow.user()
    job = _in_state(flow, a, "extracting")
    _backdate(flow, job, 5000)
    real = store._lock_job_sync

    def finished_meanwhile(cur, job_id):
        if str(job_id) == job:
            cur.execute("UPDATE async_jobs SET status = 'awaiting_review' WHERE id = %s", (job,))
        return real(cur, job_id)

    monkeypatch.setattr(store, "_lock_job_sync", finished_meanwhile)
    assert job not in store.fail_stale_jobs(max_age_seconds=600)
    assert flow.status(job) == "awaiting_review"

