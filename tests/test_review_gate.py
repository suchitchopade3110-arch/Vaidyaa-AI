"""The S1 read choke point (app/services/review/gate.py): behaviour of each refusal and of the unauthenticated
(QR) variant, beyond the route-level AC-1.1 tests. Needs the PostgreSQL stack like tests/test_extraction_review.py
(whose ``Flow`` driver it reuses). All data is fictional."""
from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models.async_job import AsyncJobRecord
from app.services.review import gate
from tests import test_extraction_review as base

pg, api, offline, flow = base.pg, base.api, base.offline, base.flow          # the driver's fixtures


# ── _as_dict: the stored analysis_result may be a dict, a JSON string, or garbage ────────────────────────────

@pytest.mark.parametrize("stored,expected", [
    ({"a": 1}, {"a": 1}),
    ('{"a": 1}', {"a": 1}),
    ("not json", None),                  # unparsable text is no result
    ("[1, 2]", None),                    # valid JSON that is not an object is no result
    (None, None), (42, None), ([1], None),
])
def test_stored_result_is_accepted_only_as_a_json_object(stored, expected):
    assert gate._as_dict(stored) == expected


# ── refusals by state, with the fixed messages ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status,code", [
    ("queued", "EXTRACTION_NOT_CONFIRMED"), ("extracting", "EXTRACTION_NOT_CONFIRMED"),
    ("awaiting_review", "EXTRACTION_NOT_CONFIRMED"), ("scoring", "EXTRACTION_NOT_CONFIRMED"),
    ("failed", "JOB_NOT_COMPLETE"), ("low_quality", "JOB_NOT_COMPLETE"), ("something_else", "JOB_NOT_COMPLETE"),
])
def test_a_job_that_is_not_completed_has_no_result_and_the_refusal_names_why(status, code):
    with pytest.raises(gate.GateRefusal) as exc:
        gate._check_state(status)
    assert exc.value.code == code and exc.value.status_code == 409
    assert exc.value.detail == {"code": code, "message": gate.MESSAGES[code]}


def test_a_missing_status_is_queued_never_completed():
    with pytest.raises(gate.GateRefusal) as exc:
        gate._check_state(None)
    assert exc.value.code == "EXTRACTION_NOT_CONFIRMED"


def test_a_job_of_another_pipeline_is_not_a_report_job_and_is_refused_before_any_query():
    job = SimpleNamespace(id="x", pipeline="image", status="completed")
    with pytest.raises(gate.NotAReportJob):
        asyncio.run(gate.require_confirmed_result(None, job))            # db=None: it must not be touched


# ── gate steps against the database ──────────────────────────────────────────────────────────────────────────

def _gate(flow, job_id):
    async def go(db):
        job = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job_id))).scalar_one()
        return await gate.require_confirmed_result(db, job)

    return flow.run(go)


def _refusal(flow, fn, *args):
    with pytest.raises(gate.GateRefusal) as exc:
        fn(flow, *args)
    return exc.value


def test_a_completed_job_without_a_confirmation_stamp_is_a_legacy_result_and_unreadable(flow):
    a = flow.user()
    job, _ = flow.legacy_job(a)
    assert _refusal(flow, _gate, job).code == "LEGACY_UNCONFIRMED"
    done = flow.completed(a)
    assert _gate(flow, done)["status"] == "completed"
    flow.sql("UPDATE report_extractions SET confirmed_at = NULL, confirmed_by = NULL WHERE job_id = :j", j=done)
    assert _refusal(flow, _gate, done).code == "LEGACY_UNCONFIRMED"      # the stamp, not the status, is what counts


def test_a_confirmed_job_whose_stored_result_is_missing_unparsable_or_superseded_is_result_unavailable(flow):
    a = flow.user()
    done = flow.completed(a)
    flow.sql("UPDATE reports SET status = 'SUPERSEDED' WHERE celery_task_id = :j", j=done)
    assert _refusal(flow, _gate, done).code == "RESULT_UNAVAILABLE"
    flow.sql("UPDATE reports SET status = 'COMPLETED', analysis_result = CAST(:r AS json) WHERE celery_task_id = :j",
             j=done, r=json.dumps([1, 2, 3]))                               # a COMPLETED row holding no object
    assert _refusal(flow, _gate, done).code == "RESULT_UNAVAILABLE"
    flow.sql("DELETE FROM reports WHERE celery_task_id = :j", j=done)
    assert _refusal(flow, _gate, done).code == "RESULT_UNAVAILABLE"


def test_the_newest_completed_report_row_is_the_result(flow):
    a = flow.user()
    done = flow.completed(a)
    first = _gate(flow, done)
    flow.sql("INSERT INTO reports (id, report_type, status, analysis_result, celery_task_id, created_at, "
             "completed_at) VALUES (:id, 'lab', 'COMPLETED', CAST(:r AS json), :j, now(), now() + interval '1 hour')",
             id=str(uuid.uuid4()), r=json.dumps({"status": "completed", "marker": "newer"}), j=done)
    assert _gate(flow, done)["marker"] == "newer" and "marker" not in first


# ── require_shareable: the unauthenticated QR variant has one generic refusal ────────────────────────────────

def _shareable(flow, job_id):
    return flow.run(lambda db: gate.require_shareable(db, job_id))


def test_a_qr_holder_gets_the_same_403_for_every_refusal_and_the_result_only_when_signed(flow):
    a = flow.user()
    unsigned = flow.completed(a)
    signed = flow.completed(a)
    assert flow.sign(signed, a).status_code in (200, 201)
    awaiting = flow.new_job(a, base.N1_CERTAIN)
    legacy, _ = flow.legacy_job(a)
    image = str(uuid.uuid4())
    flow.sql("INSERT INTO async_jobs (id, user_id, org_id, pipeline, status, created_at) "
             "VALUES (:j, :u, :u, 'image', 'completed', now())", j=image, u=a)

    for job in (unsigned, awaiting, legacy, image, str(uuid.uuid4())):      # unsigned, not confirmed, legacy, other
        refusal = _refusal(flow, _shareable, job)                           # pipeline, and an unknown id
        assert refusal.status_code == 403 and refusal.code == "NOT_AVAILABLE", job
        assert refusal.detail == {"code": "NOT_AVAILABLE", "message": gate.MESSAGES["NOT_AVAILABLE"]}
    assert _shareable(flow, signed)["status"] == "completed"
