"""The S1 read choke point (plans/P2.md section 5.1; PRD S1, FR-1.5, AC-1.1).

Every read path that returns a report job's score, flag, alert, summary, PDF, sign-off or QR goes through here.
The answer is 409 (403 on the unauthenticated QR paths) unless the job is ``completed`` from a confirmed
extraction, and the data returned is always ``reports.analysis_result`` from the database: Celery is never
consulted for a report job (P2 decision 1).

Order of checks (``require_confirmed_result``):
  1. ``job.pipeline != "report"``                         -> ``NotAReportJob`` (the caller keeps its legacy path)
  2. status in queued|extracting|awaiting_review|scoring  -> 409 EXTRACTION_NOT_CONFIRMED
  3. status != completed                                  -> 409 JOB_NOT_COMPLETE
  4. no ``report_extractions`` row, or not confirmed      -> 409 LEGACY_UNCONFIRMED (pre-P2 jobs; section 5.4)
  5. no ``reports`` row for the job with status COMPLETED -> 409 RESULT_UNAVAILABLE (e.g. SUPERSEDED)
  6. ``reports.analysis_result``

``confirmed_report_clause`` / ``CONFIRMED_REPORT_SQL`` state the same predicate (steps 2-5 passing) for list
queries (patient history, trends, the scorer's history reader); ``tests/test_extraction_review.py`` proves the
three forms agree. Messages are fixed strings (S10).
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.async_job import AsyncJobRecord
from app.models.extraction import ReportExtraction
from app.models.report import Report
from app.models.sign_off import SignOff
from app.services.review import states

REPORT_PIPELINE = "report"
REPORT_COMPLETED = "COMPLETED"
REPORT_SUPERSEDED = "SUPERSEDED"

MESSAGES = {
    "EXTRACTION_NOT_CONFIRMED": "This report has not been reviewed and confirmed yet, so it has no result. "
                                "Review the extracted values and confirm them first.",
    "JOB_NOT_COMPLETE": "This analysis did not complete, so it has no result.",
    "LEGACY_UNCONFIRMED": "This report was analysed before review was available, so it has no confirmed "
                          "result. Upload it again to review it.",
    "RESULT_UNAVAILABLE": "The confirmed result for this report is not available.",
    "NOT_AVAILABLE": "This report is not available.",
}


class NotAReportJob(Exception):
    """The job is not a report job; the caller serves it through its own (non-review) path."""


class GateRefusal(HTTPException):
    """A refused result read. Raised as an HTTPException so routes can let it propagate unchanged."""

    def __init__(self, code: str, status_code: int = 409):
        self.code = code
        self.message = MESSAGES[code]
        super().__init__(status_code=status_code, detail={"code": code, "message": self.message})


def _check_state(status: Optional[str]) -> None:
    s = states.normalize(status)
    if s in states.PRE_CONFIRM_STATES:
        raise GateRefusal("EXTRACTION_NOT_CONFIRMED")
    if s != states.COMPLETED:
        raise GateRefusal("JOB_NOT_COMPLETE")


def _as_dict(value: Any) -> Optional[dict]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        import json

        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


# ── async (routes) ───────────────────────────────────────────────────────────

async def require_confirmed_result(db: AsyncSession, job: AsyncJobRecord) -> dict:
    """The confirmed result of a report job, or a 409 ``GateRefusal``. ``job`` should be freshly loaded (the
    routes get it from ``require_job_owner`` or a row lock in the same request)."""
    if job.pipeline != REPORT_PIPELINE:
        raise NotAReportJob(job.id)
    _check_state(job.status)
    confirmed_at = (await db.execute(
        select(ReportExtraction.confirmed_at).where(ReportExtraction.job_id == job.id)
    )).first()
    if confirmed_at is None or confirmed_at[0] is None:
        raise GateRefusal("LEGACY_UNCONFIRMED")
    report = (await db.execute(
        select(Report)
        .where(Report.celery_task_id == job.id, Report.status == REPORT_COMPLETED)
        .order_by(Report.completed_at.desc().nulls_last())
        .limit(1)
    )).scalars().first()
    data = _as_dict(report.analysis_result) if report is not None else None
    if data is None:
        raise GateRefusal("RESULT_UNAVAILABLE")
    return data


async def is_signed_off(db: AsyncSession, job_id: str) -> bool:
    return (await db.execute(select(SignOff.id).where(SignOff.job_id == job_id).limit(1))).first() is not None


async def require_shareable(db: AsyncSession, job_id: str) -> dict:
    """``require_confirmed_result`` plus a sign-off, for the unauthenticated QR paths: every failure (including an
    unknown or non-report job) is the same generic 403 NOT_AVAILABLE, so a token holder learns nothing."""
    job = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == str(job_id)))).scalar_one_or_none()
    if job is None or job.pipeline != REPORT_PIPELINE:
        raise GateRefusal("NOT_AVAILABLE", status_code=403)
    try:
        data = await require_confirmed_result(db, job)
    except GateRefusal:
        raise GateRefusal("NOT_AVAILABLE", status_code=403) from None
    if not await is_signed_off(db, job.id):
        raise GateRefusal("NOT_AVAILABLE", status_code=403)
    return data


def confirmed_report_clause():
    """SQLAlchemy filter on ``Report``: the row is a readable confirmed result (gate steps 2-5 pass)."""
    return and_(
        Report.status == REPORT_COMPLETED,
        exists(
            select(AsyncJobRecord.id)
            .join(ReportExtraction, ReportExtraction.job_id == AsyncJobRecord.id)
            .where(
                AsyncJobRecord.id == Report.celery_task_id,
                AsyncJobRecord.pipeline == REPORT_PIPELINE,
                AsyncJobRecord.status == states.COMPLETED,
                ReportExtraction.confirmed_at.isnot(None),
            )
        ),
    )


# ── sync (worker) ────────────────────────────────────────────────────────────

# The same predicate in SQL, for psycopg2 queries over ``reports r``.
CONFIRMED_REPORT_SQL = (
    "r.status = 'COMPLETED' AND EXISTS ("
    "SELECT 1 FROM async_jobs gj JOIN report_extractions ge ON ge.job_id = gj.id "
    "WHERE gj.id = r.celery_task_id AND gj.pipeline = 'report' AND gj.status = 'completed' "
    "AND ge.confirmed_at IS NOT NULL)"
)


def require_confirmed_result_sync(cur, job_id: str) -> dict:
    """psycopg2 twin of ``require_confirmed_result`` (``cur`` is any DB-API cursor)."""
    cur.execute("SELECT pipeline, status FROM async_jobs WHERE id = %s", (str(job_id),))
    row = cur.fetchone()
    if row is None:
        raise GateRefusal("RESULT_UNAVAILABLE")
    pipeline, status = (row["pipeline"], row["status"]) if isinstance(row, dict) else (row[0], row[1])
    if pipeline != REPORT_PIPELINE:
        raise NotAReportJob(job_id)
    _check_state(status)
    cur.execute("SELECT confirmed_at FROM report_extractions WHERE job_id = %s", (str(job_id),))
    ext = cur.fetchone()
    confirmed_at = (ext["confirmed_at"] if isinstance(ext, dict) else ext[0]) if ext is not None else None
    if confirmed_at is None:
        raise GateRefusal("LEGACY_UNCONFIRMED")
    cur.execute(
        "SELECT analysis_result FROM reports WHERE celery_task_id = %s AND status = 'COMPLETED' "
        "ORDER BY completed_at DESC NULLS LAST LIMIT 1",
        (str(job_id),),
    )
    rep = cur.fetchone()
    data = _as_dict((rep["analysis_result"] if isinstance(rep, dict) else rep[0]) if rep is not None else None)
    if data is None:
        raise GateRefusal("RESULT_UNAVAILABLE")
    return data
