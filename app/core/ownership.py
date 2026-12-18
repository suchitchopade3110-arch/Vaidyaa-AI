"""SEC-01 — per-user job ownership.

`require_job_owner` looks up the AsyncJobRecord for a task_id and 404s
(not 403 — see rationale below) on a missing record or an owner mismatch.
`record_job_ownership` persists who owns a task at submission time.

Wired in on both sides:
  - Every submission route (reports.py, images.py, claims.py) calls
    `record_job_ownership` right after dispatching its Celery task.
  - Every status/result/pdf/websocket route that takes a job id
    (jobs.py, reports.py, images.py, claims.py, pdf_reports.py,
    websocket_routes.py) depends on `require_job_owner` (or, for the
    websocket route, the same check done manually — see its docstring).

Known gap: `app/api/v1/routes/images.py`'s `/image/{analysis_id}` route is
keyed by a different identifier (an ImageAnalysis row PK, not a Celery
task_id) and isn't covered by this — see the TODO on that route.
"""
import uuid

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.db.session import get_db
from app.models.async_job import AsyncJobRecord


async def require_job_owner(
    task_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AsyncJobRecord:
    """Resolve `task_id` to its AsyncJobRecord and enforce ownership.

    Raises 404 — not 403 — on both "no such job" and "not your job". A 403
    confirms the job ID exists for someone else, which is itself a leak;
    404 makes the two cases indistinguishable from the caller's side.

    TODO(SEC-01): admin/org-auditor bypass (PLT-01 roles) once those roles
    exist — an org admin should be able to read jobs submitted by their own
    org's clinicians, not just the submitting user.
    """
    result = await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == task_id))
    record = result.scalar_one_or_none()

    if record is None or str(record.user_id) != user.get("sub"):
        raise HTTPException(status_code=404, detail="Job not found")

    return record


def require_job_owner_for(pipeline: str):
    """`require_job_owner` that also requires the job to belong to `pipeline` ("report" | "image" | "claim").

    The one shared check for the image and claim routes (P2 review F3): a job of another pipeline (notably a
    report job, whose unconfirmed pre-P2 Celery result must stay unreadable, S1) answers the same 404 "Job not
    found" as an unknown or foreign id, so the pipeline of someone's job id is not revealed either."""

    async def dependency(record: AsyncJobRecord = Depends(require_job_owner)) -> AsyncJobRecord:
        if record.pipeline != pipeline:
            raise HTTPException(status_code=404, detail="Job not found")
        return record

    return dependency


def is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


async def get_owned_job(db: AsyncSession, task_id: str, user: dict, *, allow_admin: bool = False) -> AsyncJobRecord | None:
    """Return the AsyncJobRecord for `task_id` if `user` owns it (or is an
    admin and `allow_admin` is set); otherwise None. Non-raising variant of
    `require_job_owner` for routes whose id isn't a path param named
    task_id (QR minting, sign-off)."""
    if not task_id:
        return None
    result = await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == str(task_id)))
    record = result.scalar_one_or_none()
    if record is None:
        return None
    if str(record.user_id) == str(user.get("sub")) or (allow_admin and is_admin(user)):
        return record
    return None


async def record_job_ownership(
    db: AsyncSession,
    task_id: str,
    user: dict,
    pipeline: str,
) -> AsyncJobRecord:
    """Persist ownership for a newly-submitted job. Call this once, right
    after dispatching the Celery task, from each submission route.

    TODO(SEC-01): `org_id` currently falls back to the user's own id when
    they have no org yet (see User.org_id nullability in PLT-01) so this
    doesn't NULL-violate the column before org onboarding exists. Replace
    with `user["org_id"]` once JWTs carry a real claim for it.
    """
    record = AsyncJobRecord(
        id=task_id,
        user_id=uuid.UUID(user["sub"]),
        org_id=uuid.UUID(user.get("org_id", user["sub"])),
        pipeline=pipeline,
        status="queued",
    )
    db.add(record)
    await db.flush()
    return record
