import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest


def test_verify_claim_without_sources_is_uncertain_and_low_confidence():
    """RAGPipeline.verify_claim (the current API; the old module-level
    verify_claim() these tests used was removed) must not call the LLM or
    claim confidence when nothing was retrieved."""
    from app.services.rag_pipeline import rag_pipeline

    result = rag_pipeline.verify_claim("High glucose may indicate diabetes risk.", {}, [])

    assert result["verdict"] == "uncertain"
    assert 0.0 <= result["confidence_score"] <= 0.3
    assert "NOT" in result["disclaimer"].upper() and "DIAGNOSIS" in result["disclaimer"].upper()


def test_claim_pipeline_without_llm_is_flagged_insufficient(monkeypatch):
    """End to end through the pipeline with retrieval returning evidence but
    the reasoning step unavailable: the result must be flagged, not given a
    confident score."""
    import app.pipeline as pipeline
    from app.services.rag_pipeline import rag_pipeline

    monkeypatch.setattr(rag_pipeline, "retrieve_evidence",
                        lambda *a, **k: [{"id": "1", "text": "x", "score": 0.8}, {"id": "2", "text": "y", "score": 0.6}])
    monkeypatch.setattr(pipeline, "_rag_service", lambda: rag_pipeline)
    monkeypatch.setattr("app.services.rag_pipeline._get_groq",
                        lambda: (_ for _ in ()).throw(RuntimeError("GROQ_API_KEY is not set")))

    result = pipeline.run_claim_pipeline("Metformin is a first-line therapy for type 2 diabetes.")

    assert result.status == "completed"
    assert result.uncertainty_flag is True
    assert result.confidence_score <= 30
    assert result.explanation.startswith("Insufficient evidence")


def test_verify_claim_task_exists():
    from app.workers.tasks_rag import verify_claim_task

    assert verify_claim_task is not None
    assert verify_claim_task.name == "rag.verify_claim"


def test_anonymous_claim_submission_is_401():
    """S11: every analysis route needs a bearer token. This was the old integration test's failure: the product was
    right (401), the test was stale. No worker, broker or database is needed to refuse an anonymous caller."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:     # a lifespan of its own: no event loop (and pool) is left behind for later tests
        response = client.post("/api/v1/verify/claim", json={"claim_text": "Low hemoglobin may suggest anemia."})
    assert response.status_code == 401


def _assert_claim_contract(result: dict) -> None:
    assert result["status"] == "completed", result.get("status")
    assert "NOT A MEDICAL DIAGNOSIS" in str(result["disclaimer"]).upper()
    assert 0 <= float(result["confidence_score"]) <= 100
    if not os.getenv("GROQ_API_KEY"):
        # no reasoning model: the result must say so instead of sounding confident (the unit-level contract above)
        assert result["uncertainty_flag"] is True
        assert str(result["explanation"]).startswith("Insufficient evidence")


@pytest.mark.integration
def test_full_claim_pipeline_roundtrip():
    """The live claim path: the task ``/api/v1/verify/claim`` dispatches, run by the worker."""
    from app.workers.pipeline_tasks import verify_claim_task

    job = verify_claim_task.apply_async(args=["High glucose may indicate diabetes risk.", None], queue="claims")

    deadline = time.time() + 90
    while not job.ready():
        assert time.time() < deadline, "Task timed out"
        time.sleep(2)

    assert job.successful(), "the claim task failed on the worker"
    _assert_claim_contract(job.get())


@pytest.mark.integration
def test_http_claim_submit_and_poll():
    """An authenticated clinician submits a claim over HTTP and polls the job to a terminal state."""
    from fastapi.testclient import TestClient
    from jose import jwt
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.core.config import settings
    from app.main import app
    from app.models.user import User

    uid = uuid.uuid4()
    engine = create_engine(settings.SYNC_DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1))
    with Session(engine) as s:
        s.add(User(id=uid, username=f"rag_{uid.hex[:12]}", hashed_password="x", role="clinician"))
        s.commit()
    engine.dispose()
    token = jwt.encode({"sub": str(uid), "role": "clinician", "type": "access",
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=10)}, settings.SECRET_KEY, algorithm="HS256")
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        resp = client.post("/api/v1/verify/claim", headers=headers,
                           json={"claim_text": "Low hemoglobin may suggest anemia.", "top_k": 3, "prompt_version": "v2"})
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]
        assert job_id

        deadline = time.time() + 90
        while True:
            poll = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
            assert poll.status_code == 200, poll.text
            data = poll.json()
            if data["status"] in {"completed", "failed"}:
                break
            assert time.time() < deadline, "Poll timed out"
            time.sleep(2)

    assert data["status"] == "completed", data
    assert "NOT A MEDICAL DIAGNOSIS" in data["medical_disclaimer"].upper()
    _assert_claim_contract(data["result"])
