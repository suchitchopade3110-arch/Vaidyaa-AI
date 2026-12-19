"""P2 independent review F3 (reviews/P2.md): the image and claim routes answer 404 (the same body as an unknown
job) for a job whose pipeline is not theirs, so a report job's Celery result (possibly an unconfirmed, pre-P2 one)
is never readable through them (S1). Reuses the ``Flow`` driver of tests/test_extraction_review.py (PostgreSQL)."""
from __future__ import annotations

import uuid

import pytest

from tests import test_extraction_review as base
from tests.test_extraction_review import N1_CERTAIN, _text

pg, api, offline, flow = base.pg, base.api, base.offline, base.flow          # the driver's fixtures


# ── F3: image/claim routes refuse other pipelines' jobs ─────────────────────────────────────────────────────

LEAKY_RESULT = {"status": "completed", "risk_label": "critical",
                "lab_values": [{"test": "Serum Potassium", "result": 6.9, "flag": "CRITICAL_HIGH"}]}


class _SuccessfulResult:
    """A Celery AsyncResult that holds a finished, unconfirmed (pre-P2) report result."""

    def __init__(self, *a, **kw):
        self.state = "SUCCESS"
        self.result = dict(LEAKY_RESULT)
        self.info = dict(LEAKY_RESULT)


def _routes(job_id: str) -> list[str]:
    return [
        f"/api/v1/analyze/image/{job_id}", f"/api/v1/analyze/image/status/{job_id}",
        f"/api/v1/verify/claim/{job_id}", f"/api/v1/verify/claim/status/{job_id}",
        f"/api/v1/verify/claim/result/{job_id}",
    ]


@pytest.fixture
def celery_success(monkeypatch):
    from app.api.v1.routes import claims, images

    monkeypatch.setattr(images, "AsyncResult", _SuccessfulResult)
    monkeypatch.setattr(claims, "AsyncResult", _SuccessfulResult)


def test_f3_a_report_job_id_is_404_on_every_image_and_claim_route_with_the_unknown_job_body(flow, celery_success):
    a = flow.user()
    legacy, _ = flow.legacy_job(a)                       # a pre-P2 completed report job (owner: a)
    fresh = flow.new_job(a, N1_CERTAIN)                  # a P2 report job
    unknown = str(uuid.uuid4())
    for job in (legacy, fresh):
        for url_job, url_unknown in zip(_routes(job), _routes(unknown)):
            got = flow.api.get(url_job, headers=flow.h(a))
            ref = flow.api.get(url_unknown, headers=flow.h(a))
            assert got.status_code == 404 == ref.status_code, url_job
            assert _text(got) == _text(ref), url_job                       # same body as an unknown job
            assert "6.9" not in got.text and "CRITICAL_HIGH" not in got.text and "critical" not in got.text.lower()


def test_f3_each_pipeline_still_reads_its_own_jobs_and_never_the_other_ones(flow, celery_success):
    a = flow.user()
    ids = {"image": str(uuid.uuid4()), "claim": str(uuid.uuid4())}
    for pipeline, job_id in ids.items():
        flow.sql("INSERT INTO async_jobs (id, user_id, org_id, pipeline, status, created_at) "
                 "VALUES (:j, :u, :u, :p, 'queued', now())", j=job_id, u=a, p=pipeline)
    # own pipeline: readable (the stub's SUCCESS result comes back through the combined routes)
    assert flow.api.get(f"/api/v1/analyze/image/{ids['image']}", headers=flow.h(a)).status_code == 200
    assert flow.api.get(f"/api/v1/analyze/image/status/{ids['image']}", headers=flow.h(a)).status_code == 200
    assert flow.api.get(f"/api/v1/verify/claim/{ids['claim']}", headers=flow.h(a)).status_code == 200
    assert flow.api.get(f"/api/v1/verify/claim/status/{ids['claim']}", headers=flow.h(a)).status_code == 200
    assert flow.api.get(f"/api/v1/verify/claim/result/{ids['claim']}", headers=flow.h(a)).status_code == 200
    # the other pipeline's id: 404 both ways
    assert flow.api.get(f"/api/v1/verify/claim/{ids['image']}", headers=flow.h(a)).status_code == 404
    assert flow.api.get(f"/api/v1/analyze/image/{ids['claim']}", headers=flow.h(a)).status_code == 404


def test_f3_another_users_job_stays_404_and_no_token_stays_401(flow, celery_success):
    a, b = flow.user(), flow.user()
    job = str(uuid.uuid4())
    flow.sql("INSERT INTO async_jobs (id, user_id, org_id, pipeline, status, created_at) "
             "VALUES (:j, :u, :u, 'image', 'queued', now())", j=job, u=a)
    assert flow.api.get(f"/api/v1/analyze/image/{job}", headers=flow.h(b)).status_code == 404
    assert flow.api.get(f"/api/v1/analyze/image/{job}").status_code == 401
