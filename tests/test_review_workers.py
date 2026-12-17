# ruff: noqa: F811  (pytest fixtures imported by name are re-bound as test arguments)
"""Worker and dispatch tests WK-01..WK-08 (plans/P2.md sections 2.2, 3.5, 5.2, 7.5, 12.3).

The tasks run inline (``Task.apply``, no broker) through the ``app.workers.dispatch`` seam, against real PostgreSQL
(the ``pg`` fixture: skipped without a database, failed when REQUIRE_DB_TESTS=1). The job flow helpers are the ones
``tests/test_extraction_review.py`` drives the store with.

Clinical expectations (hand-derived; adult male 45): the five rows of N1_CERTAIN are Hb 14.2 g/dL (13.0-17.0),
Na 139 mmol/L (135-145), K 4.2 mmol/L (3.5-5.1), creatinine 0.9 mg/dL (0.7-1.3) and fasting glucose 92 mg/dL
(70-100): every one inside its printed range, so every flag is NORMAL. N1 adds platelets 12000 /cumm (critical,
below the 20-50 x10^3/uL guard band) and a TLC without a unit; those two need review, so N1 has 7 rows and 2
review rows. K 6.9 mmol/L (above the 6.0-6.5 guard band) is critical.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from app.services.review.extract import extract_report
from app.workers import dispatch
from app.workers.celery_app import celery_app
from app.workers.pipeline_tasks import analyze_report_task, score_report_task
from tests.test_extraction_review import (  # noqa: F401  (fixtures are resolved by name)
    N1,
    N1_CERTAIN,
    N1_VALUES,
    Flow,
    api,
    flow,
    offline,
    patch_value,
    pg,
)

ROOT = Path(__file__).resolve().parents[1]
CLINICAL_TEXT = ("Haemoglobin", "Potassium", "Sodium", "Creatinine", "Glucose", "Platelet", "Leucocyte",
                 "NORMAL", "CRITICAL", "mmol", "mg/dL")


def _extract_inline(job: str) -> None:
    with dispatch.inline():
        dispatch.dispatch_extraction(job)


def _confirmed(flow: Flow, owner: str, lines=None, **kw) -> tuple[str, int]:
    job = flow.new_job(owner, lines or N1_CERTAIN, **kw)
    _extract_inline(job)
    rev = flow.revision(job)
    flow.confirm(job, owner, rev)
    return job, rev


def _score_inline(job: str, rev: int) -> None:
    with dispatch.inline():
        dispatch.dispatch_scoring(job, rev)


def _reports(flow: Flow, job: str):
    return flow.sql("SELECT status, analysis_result FROM reports WHERE celery_task_id = :j", j=job)


# ── WK-01 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk01_extraction_persists_rows_and_awaiting_review_together(flow):
    a = flow.user()
    job = flow.new_job(a, N1)
    assert flow.status(job) == "queued" and flow.rows(job) == []
    _extract_inline(job)
    rows = flow.rows(job)
    assert flow.status(job) == "awaiting_review"
    assert len(rows) == 7 and [r["row_index"] for r in rows] == list(range(7))
    assert {r["status"] for r in rows} == {"pending"}
    assert sum(1 for r in rows if r["needs_review"]) == 2
    assert _reports(flow, job) == []                                    # extraction never writes a result (5.2)


def test_wk01_an_invalid_file_fails_the_job_and_stores_no_rows(flow):
    a = flow.user()
    job = flow.new_job(a, csv="x")
    path = flow.sql("SELECT file_path FROM report_extractions WHERE job_id = :j", j=job)[0]["file_path"]
    Path(path).write_bytes(b"%PDF-1.4 not really a pdf")                # a corrupt file under a .csv name
    Path(path).rename(path[:-4] + ".bin")                               # and the stored path no longer exists
    result = analyze_report_task.apply(args=[job, "lab"], task_id=job, throw=False).get()
    assert flow.status(job) == "failed" and flow.rows(job) == []
    assert result["status"] == "failed"


# ── WK-02 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk02_a_crash_before_commit_rolls_back_and_the_retry_leaves_one_set_of_rows(flow, monkeypatch):
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, N1)
    calls = []
    real = store._summary_sync

    def crash_once(cur, job_id, status):                # runs after the rows were inserted, before the commit
        calls.append(status)
        if len(calls) == 1:
            raise ConnectionError("database went away")
        return real(cur, job_id, status)

    monkeypatch.setattr(store, "_summary_sync", crash_once)
    task = analyze_report_task.apply(args=[job, "lab"], task_id=job, throw=False)   # eager: the retry runs at once
    assert len(calls) == 2                                              # first attempt crashed, the retry ran
    assert task.get()["status"] == "awaiting_review"
    assert len(flow.rows(job)) == 7 and flow.status(job) == "awaiting_review"      # one set, not 14


def test_wk02_the_crashed_attempt_itself_changes_nothing(flow, monkeypatch):
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, N1)
    ext = store.begin_extraction(job)
    out = extract_report(ext.file_path, "lab", "male", 45)
    monkeypatch.setattr(store, "_summary_sync", lambda *args: (_ for _ in ()).throw(ConnectionError("x")))
    with pytest.raises(ConnectionError):
        store.persist_extraction(job, out)
    assert flow.rows(job) == [] and flow.status(job) == "extracting"


# ── WK-03 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk03_a_duplicate_extraction_never_overwrites_rows_a_clinician_may_have_seen(flow):
    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    _extract_inline(job)
    edited_id = patch_value(flow, job, "Serum Potassium", "6.9", a)     # through the T13 PATCH route
    before = [(str(r["id"]), r["value_raw"], r["status"], r["version"]) for r in flow.rows(job)]
    assert ("6.9" in [b[1] for b in before]) and len(before) == 5

    for _ in range(2):                                                  # a redelivered message, twice
        result = analyze_report_task.apply(args=[job, "lab"], task_id=job, throw=False).get()
        assert result["status"] == "awaiting_review"
    after = [(str(r["id"]), r["value_raw"], r["status"], r["version"]) for r in flow.rows(job)]
    assert after == before
    assert flow.sql("SELECT count(*) AS n FROM extraction_edits WHERE job_id = :j", j=job)[0]["n"] == 1
    assert edited_id in [b[0] for b in after]


def test_wk03_a_late_extraction_failure_does_not_clobber_a_later_state(flow):
    a = flow.user()
    job, _ = _confirmed(flow, a)
    assert flow.status(job) == "scoring"
    analyze_report_task.on_failure(RuntimeError("late"), job, (job, "lab"), {}, None)
    assert flow.status(job) == "scoring"                                # fail_extraction is a CAS from queued/extracting


# ── WK-04 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk04_on_success_of_a_report_task_writes_no_status_and_no_result(flow):
    a = flow.user()
    job, rev = _confirmed(flow, a)
    assert flow.status(job) == "scoring"
    payload = {"job_id": job, "status": "completed", "lab_values": [{"test": "Serum Potassium", "result": 4.2}]}
    analyze_report_task.on_success(payload, job, (job, "lab"), {})      # a late or duplicated success hook
    score_report_task.on_success(payload, dispatch.scoring_task_id(job, rev), (job, rev), {})
    analyze_report_task.on_success({"status": "failed"}, job, (job, "lab"), {})
    assert flow.status(job) == "scoring"                                # not clobbered to completed or failed
    assert _reports(flow, job) == []                                    # and no result written outside the store


def test_wk04_on_success_after_a_real_completion_changes_nothing_either(flow):
    a = flow.user()
    job, rev = _confirmed(flow, a)
    _score_inline(job, rev)
    assert flow.status(job) == "completed"
    before = _reports(flow, job)
    score_report_task.on_success({"status": "failed"}, dispatch.scoring_task_id(job, rev), (job, rev), {})
    assert flow.status(job) == "completed" and _reports(flow, job) == before


def test_wk04_no_legacy_writer_is_left_in_the_report_tasks():
    source = (ROOT / "app" / "workers" / "pipeline_tasks.py").read_text()
    assert "upsert_report_result" not in source                         # the pre-P2 report writer is not reachable
    assert "run_report_pipeline" not in source                          # the task no longer scores


def test_wk04_final_failures_are_compare_and_set(flow):
    a = flow.user()
    queued = flow.new_job(a, N1_CERTAIN)
    analyze_report_task.on_failure(RuntimeError("x"), queued, (queued, "lab"), {}, None)
    assert flow.status(queued) == "failed"                              # queued -> failed
    awaiting = flow.new_job(a, N1_CERTAIN)
    _extract_inline(awaiting)
    analyze_report_task.on_failure(RuntimeError("x"), awaiting, (awaiting, "lab"), {}, None)
    assert flow.status(awaiting) == "awaiting_review"                   # a failure hook cannot undo extraction
    done, rev = _confirmed(flow, a)
    _score_inline(done, rev)
    score_report_task.on_failure(RuntimeError("x"), dispatch.scoring_task_id(done, rev), (done, rev), {}, None)
    assert flow.status(done) == "completed"                             # a late scoring failure keeps a result


# ── WK-05 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk05_scoring_writes_reports_and_completed_in_one_transaction(flow, monkeypatch):
    from app.services.review import store

    a = flow.user()
    job, rev = _confirmed(flow, a)
    seen = []
    real = store._cas_sync

    def spy(cur, job_id, from_states, to):
        if to == "completed":                           # the reports upsert already ran, uncommitted
            seen.append((len(_reports(flow, job)), flow.status(job)))
            if len(seen) == 1:
                raise ConnectionError("crash between the upsert and the commit")
        return real(cur, job_id, from_states, to)

    monkeypatch.setattr(store, "_cas_sync", spy)
    task = score_report_task.apply(args=[job, rev], task_id=dispatch.scoring_task_id(job, rev), throw=False)
    # Another connection sees neither half while the transaction is open, and the crash left neither behind.
    assert seen == [(0, "scoring"), (0, "scoring")]
    assert task.get() == {"job_id": job, "status": "completed"}
    reports = _reports(flow, job)
    assert flow.status(job) == "completed" and len(reports) == 1 and reports[0]["status"] == "COMPLETED"
    result = reports[0]["analysis_result"]
    assert result["confirmed"] is True
    assert len(result["lab_values"]) == 5
    assert {v["flag"] for v in result["lab_values"]} == {"NORMAL"}


def test_wk05_a_stale_scoring_task_changes_nothing(flow):
    a = flow.user()
    job, rev = _confirmed(flow, a)
    out = score_report_task.apply(args=[job, rev + 1], task_id=f"{job}:score:{rev + 1}", throw=False).get()
    assert out == {"job_id": job, "status": "scoring"}                  # the revision does not match the confirmation
    assert flow.status(job) == "scoring" and _reports(flow, job) == []


def test_wk05_a_task_for_an_unconfirmed_job_scores_nothing(flow):
    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    _extract_inline(job)
    out = score_report_task.apply(args=[job, 0], task_id=f"{job}:score:0", throw=False).get()
    assert out["status"] == "awaiting_review"
    assert flow.status(job) == "awaiting_review" and _reports(flow, job) == []


# ── WK-06 ────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("mode", ["raises", "failed_response"])
def test_wk06_final_scoring_failure_marks_failed_and_keeps_rows(flow, monkeypatch, mode):
    from app.services.review import scoring

    a = flow.user()
    job, rev = _confirmed(flow, a)
    calls = []

    def broken(rows, **kw):
        calls.append(len(rows))
        if mode == "raises":
            raise RuntimeError("engine down")
        from app import pipeline

        return scoring.ScoringOutput(response=pipeline.PipelineResponse(
            job_id=job, pipeline_type="report", status="failed", error="The analysis failed."), row_flags=[])

    monkeypatch.setattr(scoring, "score_confirmed_rows", broken)
    _score_inline(job, rev)
    assert len(calls) == 4                                              # first attempt plus max_retries=3
    assert flow.status(job) == "failed"
    assert _reports(flow, job) == []
    kept = flow.rows(job)
    assert len(kept) == 5 and {r["status"] for r in kept} == {"accepted"}
    stamp = flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]["confirmed_at"]
    assert stamp is not None                                            # the confirmation is kept: reopen is allowed
    assert flow.reopen(job, a)["status"] == "awaiting_review"


# ── WK-07 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk07_task_return_payloads_and_broker_args_carry_no_clinical_values(flow, monkeypatch):
    a = flow.user()
    sent = []
    monkeypatch.setattr(dispatch, "_send", lambda task, args, task_id: sent.append((task.name, list(args), task_id)))
    job = flow.new_job(a, N1_CERTAIN, patient_id="MRN-WK07-ZZ")
    path = flow.sql("SELECT file_path FROM report_extractions WHERE job_id = :j", j=job)[0]["file_path"]
    dispatch.dispatch_extraction(job)                                   # recorded, not run: what the broker gets
    extraction = analyze_report_task.apply(args=[job, "lab"], task_id=job, throw=False).get()
    rev = flow.revision(job)
    flow.confirm(job, a, rev)
    dispatch.dispatch_scoring(job, rev)
    scoring = score_report_task.apply(args=[job, rev], task_id=dispatch.scoring_task_id(job, rev), throw=False).get()
    assert flow.status(job) == "completed"

    assert set(extraction) == {"job_id", "status", "rows", "needs_review"}
    assert extraction["rows"] == 5 and extraction["needs_review"] == 0
    assert scoring == {"job_id": job, "status": "completed"}
    for payload in (extraction, scoring, [s[1] for s in sent]):
        text = json.dumps(payload)
        for v in N1_VALUES:
            assert v not in text.replace(job, "")                        # ids are uuids: strip before digit checks
        assert not any(word in text for word in CLINICAL_TEXT)
        assert path not in text and "MRN-WK07-ZZ" not in text
    assert sent == [(dispatch.EXTRACTION_TASK, [job, "lab"], job),
                    (dispatch.SCORING_TASK, [job, rev], f"{job}:score:{rev}")]


# ── WK-08 ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_wk08_the_seam_sends_ids_to_the_reports_queue(monkeypatch):
    seen = []

    class Spy:
        name = "t"

        def apply_async(self, args, task_id, queue):
            seen.append((args, task_id, queue))
            return type("R", (), {"id": task_id})()

    import app.workers.pipeline_tasks as tasks

    monkeypatch.setattr(tasks, "analyze_report_task", Spy())
    monkeypatch.setattr(tasks, "score_report_task", Spy())
    job = str(uuid.uuid4())
    assert dispatch.dispatch_extraction(job) == job
    assert dispatch.dispatch_scoring(job, 3) == f"{job}:score:3"
    assert seen == [([job, "lab"], job, "reports"), ([job, 3], f"{job}:score:3", "reports")]
    assert not dispatch.is_inline()


def test_wk08_upload_commits_the_job_row_before_it_dispatches(flow, monkeypatch):
    a = flow.user()
    seen = []

    def spy(job_id, report_type="lab"):
        row = flow.sql("SELECT status FROM async_jobs WHERE id = :j", j=job_id)          # another connection
        ext = flow.sql("SELECT file_kind FROM report_extractions WHERE job_id = :j", j=job_id)
        seen.append((row[0]["status"] if row else None, bool(ext)))
        return job_id

    monkeypatch.setattr(dispatch, "dispatch_extraction", spy)
    r = flow.api.post("/api/v1/analyze/report/lab", headers=flow.h(a),
                      files={"file": ("r.csv", b"Test,Result,Unit,Reference\nHaemoglobin,14.2,g/dL,13.0-17.0\n",
                                      "text/csv")})
    assert r.status_code == 202
    assert seen == [("queued", True)]


# ── routing ──────────────────────────────────────────────────────────────────────────────────────────────────
def test_report_tasks_are_registered_and_routed_to_the_reports_queue():
    routes = celery_app.conf.task_routes
    for name in (dispatch.EXTRACTION_TASK, dispatch.SCORING_TASK):
        assert routes[name] == {"queue": "reports"}
    assert "app.workers.pipeline_tasks" in celery_app.conf.include   # the module that holds both tasks
    assert analyze_report_task.name == dispatch.EXTRACTION_TASK and score_report_task.name == dispatch.SCORING_TASK
    assert dispatch.SCORING_TASK in celery_app.tasks and dispatch.EXTRACTION_TASK in celery_app.tasks


def test_scoring_task_id_is_unique_per_confirmation():
    assert dispatch.scoring_task_id("J", 1) != dispatch.scoring_task_id("J", 2)


def test_wk08_a_dispatch_failure_marks_the_job_failed_and_answers_503(flow, monkeypatch):
    a = flow.user()

    def broker_down(job_id, report_type="lab"):
        raise ConnectionError("broker unreachable: redis://secret-host")

    monkeypatch.setattr(dispatch, "dispatch_extraction", broker_down)
    r = flow.api.post("/api/v1/analyze/report/lab", headers=flow.h(a),
                      files={"file": ("r.csv", b"Test,Result,Unit,Reference\nHaemoglobin,14.2,g/dL,13.0-17.0\n",
                                      "text/csv")})
    assert r.status_code == 503 and "secret-host" not in r.text and "redis" not in r.text
    jobs = flow.sql("SELECT status FROM async_jobs WHERE user_id = :u", u=a)
    assert [j["status"] for j in jobs] == ["failed"]                    # queued -> failed, never left queued
