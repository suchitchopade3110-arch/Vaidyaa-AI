"""
VaidyaAI — Report Analysis Route
POST /analyze/report/{report_type}
"""

import logging
import uuid
from typing import Optional
from pathlib import Path

import aiofiles
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, status
from celery.result import AsyncResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.ownership import require_job_owner
from app.db.session import get_db
from app.models.async_job import AsyncJobRecord
from app.schemas.report import ReportAsyncResponse, ReportTypeEnum
from app.schemas.job import JobStatus
from app.services.review import states as review_states
from app.services.review.gate import REPORT_PIPELINE, GateRefusal, require_confirmed_result
from app.services.review import store
from app.workers import dispatch
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
router = APIRouter()

VALID_REPORT_TYPES = {t.value for t in ReportTypeEnum}
# .txt used to be accepted here but rejected by the pipeline's validator,
# so every .txt upload became a "successful" job with status=failed.
REPORT_EXTENSIONS = {".pdf", ".csv"}
REPORT_MAX_BYTES = {
    ".pdf": 20 * 1024 * 1024,
    ".csv": 10 * 1024 * 1024,
}
UPLOAD_ROOT = Path("uploads").resolve()


async def _save_report_upload(file: UploadFile, job_id: str) -> tuple[str, str]:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in REPORT_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={
                "code": "FILE_FORMAT_UNSUPPORTED",
                "message": f"Extension '{ext}' not allowed. Allowed: {sorted(REPORT_EXTENSIONS)}",
            },
        )

    content = await file.read()
    max_bytes = REPORT_MAX_BYTES[ext]
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={
                "code": "FILE_TOO_LARGE",
                "message": f"File exceeds {max_bytes // 1024 // 1024}MB limit",
            },
        )

    save_dir = UPLOAD_ROOT / "reports"
    save_dir.mkdir(parents=True, exist_ok=True)
    save_path = save_dir / f"{job_id}{ext}"
    async with aiofiles.open(save_path, "wb") as handle:
        await handle.write(content)
    return str(save_path), ext.lstrip(".")


@router.post("/{report_type}", status_code=202)
async def submit_report_analysis(
    report_type: str,
    file: UploadFile = File(..., description="Lab report / clinical note: PDF or CSV"),
    patient_id: str = Form(None),
    gender: Optional[str] = Form(None),
    age: Optional[int] = Form(None),
    explanation_mode: str = Form("brief"),
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Submit lab report / clinical note for analysis.
    
    Supported report types: lab | clinical | discharge
    Supported formats: .pdf, .csv
    
    Pipeline (async):
    OCR → ClinicalBERT NER → XGBoost → SHAP → Anomaly Detection → LLM Explain
    
    Returns immediately. Poll /api/v1/analyze/report/status/{task_id} for result (~10–20s).
    """
    if report_type not in VALID_REPORT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid report_type '{report_type}'. Valid: {VALID_REPORT_TYPES}",
        )

    job_id = str(uuid.uuid4())
    file_path, file_kind = await _save_report_upload(file, job_id)

    # TODO(DPD-01): call require_valid_consent(db, patient_id, purpose=...)
    # before dispatch and reject if it 403s. See app/core/consent.py.
    # P2 section 2.2: insert the job and its extraction row, COMMIT, and only then dispatch. The worker reads the
    # committed row; dispatching first races the transaction (a task that starts before the commit finds nothing).
    await store.create_report_job(
        db, job_id=job_id, user=user, file_path=file_path, file_kind=file_kind, patient_id=patient_id,
        sex=gender, age=age, explanation_mode=explanation_mode,
    )
    await db.commit()
    try:
        dispatch.dispatch_extraction(job_id, report_type)
    except Exception:
        logger.error("[%s] could not enqueue the extraction task", job_id)
        await store.mark_dispatch_failed(db, job_id)
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "DISPATCH_FAILED", "message": "The analysis service is busy. Please try again."},
        )

    return {
        "job_id": job_id,
        "task_id": job_id,
        "status": "queued",
        "poll_url": f"/api/v1/jobs/{job_id}",
        "estimated_seconds": 15,
    }


GENERIC_FAILURE = "The analysis failed. See server logs for details."


@router.get("/status/{task_id}", response_model=JobStatus)
@router.get("/report/status/{task_id}", response_model=JobStatus)
async def get_report_status(
    task_id: str,
    _owner: AsyncJobRecord = Depends(require_job_owner),
    db: AsyncSession = Depends(get_db),
):
    """Poll report analysis job status. Report jobs: the stored P2 state (queued, extracting, awaiting_review,
    scoring, completed, failed); never a result. ``result_url`` is set only once a confirmed result exists."""
    request_id = str(uuid.uuid4())
    if _owner.pipeline == REPORT_PIPELINE:
        status_ = review_states.normalize(_owner.status)
        response = JobStatus(request_id=request_id, task_id=task_id, status=status_,
                             progress_pct=int(round(review_states.progress(status_) * 100)))
        if status_ == review_states.COMPLETED:
            try:
                await require_confirmed_result(db, _owner)
                response.result_url = f"/api/v1/analyze/report/report/result/{task_id}"
            except GateRefusal as refusal:
                response.error = refusal.message
        elif status_ in (review_states.FAILED, review_states.LOW_QUALITY):
            response.error = GENERIC_FAILURE
        return response

    result = AsyncResult(task_id, app=celery_app)
    state = result.state
    meta = result.info or {}

    if state == "PENDING":
        return JobStatus(request_id=request_id, task_id=task_id, status="pending")
    elif state == "PROGRESS":
        return JobStatus(
            request_id=request_id, task_id=task_id,
            status="processing", progress_pct=meta.get("pct", 0),
        )
    elif state == "SUCCESS":
        return JobStatus(
            request_id=request_id, task_id=task_id,
            status="complete", progress_pct=100,
            result_url=f"/api/v1/analyze/report/result/{task_id}",
        )
    elif state == "FAILURE":
        # Raw worker exceptions can carry SQL, paths or PHI (S10).
        return JobStatus(request_id=request_id, task_id=task_id, status="failed", error=GENERIC_FAILURE)
    return JobStatus(request_id=request_id, task_id=task_id, status=state.lower())


@router.get("/{task_id}")
async def get_report_combined(
    task_id: str,
    _owner: AsyncJobRecord = Depends(require_job_owner),
    db: AsyncSession = Depends(get_db),
):
    """Combined status and result endpoint for the frontend. Report jobs: ``{status, task_id, id}`` until the job
    completed from a confirmed extraction; then the confirmed result (S1 gate)."""
    if _owner.pipeline == REPORT_PIPELINE:
        status_ = review_states.normalize(_owner.status)
        if status_ == review_states.COMPLETED:
            return await require_confirmed_result(db, _owner)
        body = {"status": status_, "task_id": task_id, "id": task_id}
        if status_ in (review_states.FAILED, review_states.LOW_QUALITY):
            body["error"] = GENERIC_FAILURE
        return body

    result = AsyncResult(task_id, app=celery_app)
    state = result.state

    if state == "SUCCESS":
        return result.result

    return {
        "status": state.lower(),
        "task_id": task_id,
        "id": task_id
    }


@router.get("/report/result/{task_id}")
async def get_report_result(
    task_id: str,
    _owner: AsyncJobRecord = Depends(require_job_owner),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve a completed report analysis result. Report jobs: 409 until the job completed from a confirmed
    extraction (EXTRACTION_NOT_CONFIRMED, JOB_NOT_COMPLETE, LEGACY_UNCONFIRMED, RESULT_UNAVAILABLE; AC-1.1)."""
    if _owner.pipeline == REPORT_PIPELINE:
        data = dict(await require_confirmed_result(db, _owner))
        data["request_id"] = str(uuid.uuid4())
        return data

    result = AsyncResult(task_id, app=celery_app)
    if result.state != "SUCCESS":
        raise HTTPException(
            status_code=status.HTTP_425_TOO_EARLY,
            detail=f"Task not complete. Status: {result.state}",
        )
    data = result.result
    data["request_id"] = str(uuid.uuid4())
    return data
