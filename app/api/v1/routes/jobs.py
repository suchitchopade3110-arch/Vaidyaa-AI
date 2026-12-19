from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime, timezone
from uuid import UUID
from celery.result import AsyncResult
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.ownership import require_job_owner
from app.db.session import get_db
from app.models.async_job import AsyncJobRecord
from app.services.review import states as review_states, store
from app.services.review.gate import REPORT_PIPELINE, GateRefusal, require_confirmed_result
from app.workers import dispatch
from app.workers.job_status import revoke_task
from app.workers.celery_app import celery_app

router = APIRouter()

_STATUS_MAP = {
    "PENDING": "queued",
    "STARTED": "running",
    "PROGRESS": "running",
    "PROCESSING": "running",
    "RETRY": "running",
    "SUCCESS": "completed",
    "FAILURE": "failed",
    "REVOKED": "failed",
}


GENERIC_FAILURE = "The analysis failed. See server logs for details."


class ResultUnavailable(BaseModel):
    """Why a finished report job has no readable result (e.g. LEGACY_UNCONFIRMED); a gate code and message."""
    code: str
    message: str


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    progress: float = 0.0
    result: Optional[dict] = None
    error: Optional[str] = None
    completed_at: Optional[str] = None
    result_unavailable: Optional[ResultUnavailable] = None


class RecentJobItem(BaseModel):
    job_id: str
    pipeline: str          # "report" | "image" | "claim"
    celery_task_id: Optional[str]
    status: str
    created_at: Optional[datetime]

    model_config = {"from_attributes": True}


class RecentJobsResponse(BaseModel):
    jobs: List[RecentJobItem]
    total: int
    # FR-1.7: the caller's report jobs waiting for review (newest first, at most REVIEW_QUEUE_LIMIT) and their count.
    review_queue: List[RecentJobItem] = []
    review_queue_total: int = 0


REVIEW_QUEUE_LIMIT = 100


async def report_job_status(db: AsyncSession, job: AsyncJobRecord) -> JobStatusResponse:
    """A report job's status from the database (never Celery; P2 decision 1). The result is attached only through
    the S1 gate, i.e. when the job completed from a confirmed extraction (plans/P2.md section 4.8)."""
    status = review_states.normalize(job.status)
    response = JobStatusResponse(job_id=job.id, status=status, progress=review_states.progress(status))
    if status == review_states.COMPLETED:
        try:
            response.result = await require_confirmed_result(db, job)
            response.completed_at = response.result.get("completed_at")
        except GateRefusal as refusal:
            response.result_unavailable = ResultUnavailable(code=refusal.code, message=refusal.message)
    elif status in (review_states.FAILED, review_states.LOW_QUALITY):
        response.error = GENERIC_FAILURE
    return response


@router.get(
    "/{task_id}",
    response_model=JobStatusResponse,
    summary="Poll live Celery task status",
)
async def job_status(
    task_id: str,
    _owner: AsyncJobRecord = Depends(require_job_owner),
    db: AsyncSession = Depends(get_db),
):
    """
    Report jobs: the stored state (queued → extracting → awaiting_review → scoring → completed | failed), with
    the result only once it was scored from a confirmed extraction (S1).

    Image and claim jobs: real-time task state from the Redis backend
    (PENDING → STARTED → SUCCESS | FAILURE | RETRY).

    Use this for polling after submitting any /verify or /analyze request.
    """
    if _owner.pipeline == REPORT_PIPELINE:
        return await report_job_status(db, _owner)

    from app.workers.pipeline_tasks import pipeline_outcome

    result = await run_in_threadpool(AsyncResult, task_id, app=celery_app)
    state = await run_in_threadpool(lambda: result.state)
    if state == "SUCCESS":
        payload = await run_in_threadpool(lambda: result.result)
        # Pipelines report their own failures inside the result.
        api_status = pipeline_outcome(payload)
    elif state == "PENDING" and _owner.status not in (None, "", "queued"):
        payload = None
        api_status = _owner.status  # result expired from the backend; stored outcome
    else:
        payload = None
        api_status = _STATUS_MAP.get(state, "queued")

    finished = api_status not in ("queued", "running")
    progress = 1.0 if finished else 0.5 if api_status == "running" else 0.0
    response = JobStatusResponse(job_id=task_id, status=api_status, progress=progress)
    if payload is not None:
        response.result = payload
        response.completed_at = datetime.now(timezone.utc).isoformat()
    if api_status in ("failed", "low_quality"):
        message = (payload or {}).get("error") if isinstance(payload, dict) else None
        # Pipeline errors are user-facing messages; raw worker exceptions are not.
        response.error = message or GENERIC_FAILURE
    return response


@router.delete(
    "/{task_id}",
    summary="Cancel a queued or running task",
)
async def cancel_job(
    task_id: str,
    terminate: bool = False,
    _owner: AsyncJobRecord = Depends(require_job_owner),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Revoke a Celery task. Set terminate=true to SIGTERM a running worker.
    Use with caution on GPU image tasks.

    Report jobs: the stored state is the source of truth, so the job is first moved to ``failed`` (compare-and-set
    under its row lock; its rows can then never be scored or read as a result) and only then is the task revoked.
    A report job that is already ``completed`` or ``failed`` is left alone (``cancelled: false``).
    """
    if _owner.pipeline == REPORT_PIPELINE:
        previous = await store.cancel_report_job(db, task_id, user.get("sub"))
        await db.commit()
        if previous is None:
            return {"task_id": task_id, "cancelled": False}
        if previous == review_states.SCORING:           # the scoring task has its own id (one per revision)
            ext = await store.load_extraction(db, task_id)
            revoke_task(dispatch.scoring_task_id(task_id, int(ext.revision)), terminate=terminate)
    revoke_task(task_id, terminate=terminate)
    return {"task_id": task_id, "cancelled": True}


@router.get(
    "/",
    response_model=RecentJobsResponse,
    summary="List the caller's recent jobs across all pipelines",
)
@router.get(
    "",
    response_model=RecentJobsResponse,
    summary="List the caller's recent jobs across all pipelines",
)
async def list_recent_jobs(
    limit: int = 20,
    offset: int = 0,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """SEC-03 — the caller's own jobs, newest first (from async_jobs).

    Report jobs show their stored state (the database is their source of
    truth). Image and claim jobs show the live Celery state where the
    result backend still has it, falling back to the stored status once
    the result has expired. `review_queue` lists the caller's report jobs
    in `awaiting_review` (FR-1.7).
    """
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=400, detail={"code": "INVALID_LIMIT", "message": "limit must be 1-100"})
    if offset < 0:
        raise HTTPException(status_code=400, detail={"code": "INVALID_OFFSET", "message": "offset must be >= 0"})

    owner = AsyncJobRecord.user_id == UUID(str(user["sub"]))
    total = (await db.execute(select(func.count()).select_from(AsyncJobRecord).where(owner))).scalar_one()
    rows = (
        await db.execute(
            select(AsyncJobRecord).where(owner)
            .order_by(AsyncJobRecord.created_at.desc())
            .limit(limit).offset(offset)
        )
    ).scalars().all()

    # Finished image/claim jobs carry their outcome on async_jobs.status
    # (written by the worker); only their still-queued rows need a live
    # Celery lookup, and those blocking Redis calls run off the event loop.
    # Report jobs never consult Celery.
    pending_ids = [row.id for row in rows
                   if row.pipeline != REPORT_PIPELINE and row.status in (None, "", "queued")]
    live = await run_in_threadpool(_live_states, pending_ids) if pending_ids else {}

    def item(row: AsyncJobRecord) -> RecentJobItem:
        status = (review_states.normalize(row.status) if row.pipeline == REPORT_PIPELINE
                  else live.get(row.id) or row.status)
        return RecentJobItem(job_id=row.id, pipeline=row.pipeline, celery_task_id=row.id, status=status,
                             created_at=row.created_at)

    awaiting = (AsyncJobRecord.pipeline == REPORT_PIPELINE) & (AsyncJobRecord.status == review_states.AWAITING_REVIEW)
    queue_total = (await db.execute(
        select(func.count()).select_from(AsyncJobRecord).where(owner, awaiting)
    )).scalar_one()
    queue = (await db.execute(
        select(AsyncJobRecord).where(owner, awaiting)
        .order_by(AsyncJobRecord.created_at.desc()).limit(REVIEW_QUEUE_LIMIT)
    )).scalars().all()
    return RecentJobsResponse(jobs=[item(row) for row in rows], total=total,
                              review_queue=[item(row) for row in queue], review_queue_total=queue_total)


def _live_states(task_ids: list[str]) -> dict[str, str]:
    states = {}
    for task_id in task_ids:
        state = AsyncResult(task_id, app=celery_app).state
        if state == "SUCCESS":
            from app.workers.pipeline_tasks import pipeline_outcome

            states[task_id] = pipeline_outcome(AsyncResult(task_id, app=celery_app).result)
        elif state != "PENDING":
            states[task_id] = _STATUS_MAP.get(state, "queued")
    return states
