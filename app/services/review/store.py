"""Database helpers for the review flow (plans/P2.md sections 2.2, 3.5, 4.6, 4.7, 7.5, 7.6).

Two flavours over the same tables:
- **sync** (psycopg2; the Celery worker): ``begin_extraction``, ``persist_extraction``, ``fail_extraction``,
  ``load_scoring_input``, ``complete_scoring``, ``fail_scoring`` and the confirmed-only ``history_reader``;
- **async** (SQLAlchemy ``AsyncSession``; the routes): ``create_report_job``, ``mark_dispatch_failed``,
  ``lock_job``, ``load_extraction``, ``load_rows``, ``load_edits``, ``edit_row``, ``add_manual_row``,
  ``confirm_extraction``, ``revert_confirmation``, ``reopen_extraction``, plus the pure ``extraction_counts`` /
  ``review_state``.

Rules every function keeps:
- each state change is a compare-and-set on ``async_jobs.status`` taken under ``SELECT ... FOR UPDATE`` of the
  job row, validated against ``states.ALLOWED_TRANSITIONS`` (P2 decision 1); a lost race raises
  ``InvalidTransition`` and changes nothing;
- the state change and the data it stands for commit together (rows + ``awaiting_review``; ``reports`` +
  ``completed``; implicit accepts + stamp + ``scoring``);
- ``reports`` is written for report jobs only by ``complete_scoring`` (section 5.2), always from a confirmed
  extraction, with ``status = 'COMPLETED'``;
- the only rows ever scored are ``kind = 'row' AND status IN ('accepted', 'edited', 'added')`` (section 7.6);
- the audit trail (``extraction_edits``) is only ever inserted into (S9);
- nothing here logs a value, a name or exception text (S10): job ids and counts only.

Async functions flush but never commit: the route commits (and, for confirm, commits before it dispatches).
"""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.models.async_job import AsyncJobRecord
from app.models.audit_log import AuditLog
from app.models.extraction import EXTRACTOR_VERSION, ExtractedRowRecord, ExtractionEdit, ReportExtraction
from app.models.report import Report
from app.services.review import states
from app.services.review.gate import REPORT_COMPLETED, REPORT_PIPELINE, REPORT_SUPERSEDED, is_signed_off
from app.services.review.rows import (
    CONFIRMABLE_STATUSES,
    SCORED_STATUSES,
    STATUS_REQUESTS,
    UNSET,
    RowData,
    RowInputError,
    acceptance_errors,
    apply_row_edit,
    build_manual_row,
    deserialize_parsed,
    next_status,
    parse_value_input,
    serialize_parsed,
)

logger = logging.getLogger(__name__)

InvalidTransition = states.InvalidTransition

# The single definition of "a row the scorer may see" (section 7.6). Deleted and pending rows and unread lines
# never reach ``score_confirmed_rows``.
SCORED_ROWS_SQL = "kind = 'row' AND status IN ('accepted', 'edited', 'added')"
assert set(SCORED_STATUSES) == {"accepted", "edited", "added"}

ROW_COLUMNS = (
    "row_index", "kind", "name_raw", "analyte_key", "value_raw", "value_num", "qualifier", "text_value", "unit_raw",
    "ref_low", "ref_high", "ref_text", "printed_flag", "specimen", "confidence", "needs_review", "review_reason",
    "review_codes", "prelim_flag", "source_page", "source_bbox", "source_text", "origin", "status",
    "parsed_payload",
)

CANCELLABLE_STATES = (states.QUEUED, states.EXTRACTING, states.AWAITING_REVIEW, states.SCORING)

MESSAGES = {
    "JOB_NOT_FOUND": "Job not found.",
    "NO_EXTRACTION": "This report was analysed before review was available; upload it again to review it.",
    "EXTRACTION_NOT_READY": "The report is still being read. Try again in a moment.",
    "EXTRACTION_LOCKED": "This review is closed: the extraction was already confirmed.",
    "JOB_NOT_AWAITING_REVIEW": "This report is not waiting for review.",
    "REVIEW_CHANGED": "The extraction changed since you loaded it. Reload it and check it again before confirming.",
    "REVIEW_INCOMPLETE": "Some rows still need your review before you can confirm.",
    "NOTHING_TO_CONFIRM": "There is nothing to confirm: add or restore at least one result first.",
    "ALREADY_SIGNED_OFF": "This report has been signed off and can no longer be changed.",
    "REOPEN_NOT_ALLOWED": "This report cannot be reopened in its current state.",
    "INVALID_TRANSITION": "This report changed state while you were working on it. Reload it and try again.",
    "ROW_NOT_FOUND": "Row not found.",
    "ROW_VERSION_CONFLICT": "This row changed since you loaded it. Reload it and check it again.",
    "ROW_DELETED": "This row is deleted. Restore it before editing it.",
    "ROW_INVALID": "This change cannot be saved.",
    "SCORING_UNAVAILABLE": "The scoring service is busy. Your review is kept; confirm again in a moment.",
}


class ReviewError(HTTPException):
    """A refused review-flow write. An HTTPException, so routes may let it propagate with the API error shape.

    ``message`` overrides the fixed text for codes whose text comes from ``rows.RowInputError`` (also fixed
    strings; never exception text or client input)."""

    def __init__(self, code: str, status_code: int = 409, message: Optional[str] = None, **extra: Any):
        self.code = code
        self.extra = extra
        text = message or MESSAGES.get(code) or MESSAGES["ROW_INVALID"]
        super().__init__(status_code=status_code, detail={"code": code, "message": text, **extra})


def encode_edit_value(value: Any) -> Optional[str]:
    """``extraction_edits.old_value/new_value``: a JSON-encoded scalar; ``None`` is SQL NULL (section 3.3)."""
    return None if value is None else json.dumps(value)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm_sex(sex: Any) -> Optional[str]:
    from app.services.lab_engine import normalize_sex

    return {"M": "male", "F": "female"}.get(normalize_sex(sex) or "")


def _norm_age(age: Any) -> Optional[int]:
    from app.services.lab_engine import normalize_age

    return normalize_age(age)


def row_data(rec: Any) -> RowData:
    """A ``RowData`` from an ``ExtractedRowRecord`` or a psycopg2 dict row (``row_id`` = the database id)."""
    get = rec.get if isinstance(rec, dict) else (lambda k, d=None: getattr(rec, k, d))
    values = {c: get(c) for c in ROW_COLUMNS}
    values["review_codes"] = list(values.get("review_codes") or [])
    bbox = values.get("source_bbox")
    values["source_bbox"] = list(bbox) if bbox else None
    values["specimen"] = values.get("specimen") or "unknown"
    rid = get("id")
    return RowData(**values, version=int(get("version") or 1), row_id=str(rid) if rid is not None else None)


def confirmable(rows: Sequence[Any]) -> list[Any]:
    return [r for r in rows if r.kind == "row" and r.status in CONFIRMABLE_STATUSES]


def _blocked_pending(rows: Sequence[Any]) -> list[Any]:
    """Pending non-review rows that would fail acceptance at confirm (defensive; the rules make it unreachable)."""
    return [r for r in rows if r.kind == "row" and r.status == "pending" and not r.needs_review
            and acceptance_errors(row_data(r))]


def extraction_counts(rows: Sequence[Any]) -> dict[str, int]:
    """Review counts (section 4.2). ``pending_review`` counts needs_review rows still pending, unread lines included."""
    counts = {
        "rows": sum(1 for r in rows if r.kind == "row"),
        "unread_lines": sum(1 for r in rows if r.kind == "unread_line"),
        "needs_review": sum(1 for r in rows if r.needs_review),
        "pending_review": sum(1 for r in rows if r.needs_review and r.status == "pending"),
    }
    for status in ("accepted", "edited", "added", "deleted"):
        counts[status] = sum(1 for r in rows if r.status == status)
    return counts


def review_state(status: Optional[str], confirmed_at: Optional[datetime], rows: Sequence[Any]) -> str:
    """``confirmed`` | ``ready_to_confirm`` | ``needs_review`` | ``not_ready`` (section 4.2)."""
    if confirmed_at is not None:
        return "confirmed"
    if states.normalize(status) != states.AWAITING_REVIEW:
        return "not_ready"
    counts = extraction_counts(rows)
    if counts["pending_review"] == 0 and confirmable(rows) and not _blocked_pending(rows):
        return "ready_to_confirm"
    return "needs_review"


# ═════════════════════════════════════════════════════════════════════════════
# sync (worker)
# ═════════════════════════════════════════════════════════════════════════════

@contextmanager
def _tx() -> Iterator[Any]:
    """One psycopg2 transaction (commit on success, rollback on any exception) with a dict cursor."""
    import psycopg2
    import psycopg2.extras

    from app.core.config import settings

    conn = psycopg2.connect(settings.SYNC_DATABASE_URL)
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                yield cur
    finally:
        conn.close()


def _json(value: Any) -> Any:
    import psycopg2.extras

    return None if value is None else psycopg2.extras.Json(value)


def _lock_job_sync(cur: Any, job_id: str) -> dict:
    cur.execute("SELECT id, user_id, pipeline, status FROM async_jobs WHERE id = %s FOR UPDATE", (str(job_id),))
    job = cur.fetchone()
    if job is None or job["pipeline"] != REPORT_PIPELINE:
        raise LookupError("not a report job")
    return job


def _cas_sync(cur: Any, job_id: str, from_states: Sequence[str], to: str) -> None:
    for s in from_states:
        states.check_transition(s, to)
    cur.execute(
        "UPDATE async_jobs SET status = %s WHERE id = %s AND pipeline = 'report' AND status = ANY(%s) RETURNING id",
        (to, str(job_id), list(from_states)),
    )
    if cur.fetchone() is None:
        cur.execute("SELECT status FROM async_jobs WHERE id = %s", (str(job_id),))
        row = cur.fetchone()
        raise InvalidTransition(row["status"] if row else None, to)


def _extraction_sync(cur: Any, job_id: str) -> dict:
    cur.execute("SELECT * FROM report_extractions WHERE job_id = %s", (str(job_id),))
    ext = cur.fetchone()
    if ext is None:
        raise LookupError("no extraction")
    return ext


@dataclass
class ExtractionJob:
    """What the extraction task needs to call ``extract_report`` (``file_path`` stays server-side)."""

    job_id: str
    file_path: str
    file_kind: str
    report_type: str
    patient_id: Optional[str]
    sex: Optional[str]
    age: Optional[int]
    explanation_mode: str


def begin_extraction(job_id: str, report_type: str = "lab") -> ExtractionJob:
    """CAS ``queued|extracting -> extracting`` (idempotent, so a Celery retry restarts cleanly).

    Raises ``InvalidTransition`` when the job is already past extraction (the task must then leave it alone)."""
    with _tx() as cur:
        job = _lock_job_sync(cur, job_id)
        if states.normalize(job["status"]) not in (states.QUEUED, states.EXTRACTING):
            raise InvalidTransition(job["status"], states.EXTRACTING)
        _cas_sync(cur, job_id, (states.QUEUED, states.EXTRACTING), states.EXTRACTING)
        ext = _extraction_sync(cur, job_id)
    logger.info("[%s] extraction started", job_id)
    return ExtractionJob(job_id=str(job_id), file_path=ext["file_path"], file_kind=ext["file_kind"],
                         report_type=report_type, patient_id=ext["patient_id"], sex=ext["sex"], age=ext["age"],
                         explanation_mode=ext["explanation_mode"])


def _summary_sync(cur: Any, job_id: str, status: str) -> dict:
    """The status-only payload a report task may hand to the Celery result backend: counts, never values."""
    cur.execute(
        "SELECT count(*) FILTER (WHERE kind = 'row') AS rows, count(*) FILTER (WHERE needs_review) AS needs_review "
        "FROM extracted_rows WHERE job_id = %s",
        (str(job_id),),
    )
    c = cur.fetchone() or {"rows": 0, "needs_review": 0}
    return {"job_id": str(job_id), "status": states.normalize(status), "rows": int(c["rows"] or 0),
            "needs_review": int(c["needs_review"] or 0)}


def persist_extraction(job_id: str, output: Any) -> dict:
    """Store an ``ExtractionOutput`` in one transaction and CAS ``extracting -> awaiting_review``.

    A failed extraction (``output.status != "ok"``) CASes ``extracting -> failed`` instead and stores no rows.
    A job already past extraction (a retry after a successful commit) is left untouched: rows are never
    overwritten once a clinician may have seen them (WK-03). Returns the status-only summary."""
    with _tx() as cur:
        job = _lock_job_sync(cur, job_id)
        current = states.normalize(job["status"])
        if current != states.EXTRACTING:
            if current in (states.AWAITING_REVIEW, states.SCORING, states.COMPLETED, states.FAILED):
                logger.info("[%s] extraction already persisted (status %s); not overwritten", job_id, current)
                return _summary_sync(cur, job_id, current)
            raise InvalidTransition(current, states.AWAITING_REVIEW)
        _extraction_sync(cur, job_id)
        warnings = list(getattr(output, "warnings", None) or [])
        if getattr(output, "status", "ok") != "ok":
            cur.execute("UPDATE report_extractions SET warnings = %s, updated_at = now() WHERE job_id = %s",
                        (_json(warnings), str(job_id)))
            _cas_sync(cur, job_id, (states.EXTRACTING,), states.FAILED)
            logger.info("[%s] extraction failed (%s)", job_id, getattr(output, "error_code", None) or "error")
            return _summary_sync(cur, job_id, states.FAILED)

        # Rows and edits are written together with awaiting_review, so a job still in `extracting` cannot have
        # edits; refuse rather than ever cascade-delete an audit trail (S9).
        cur.execute("SELECT 1 FROM extraction_edits WHERE job_id = %s LIMIT 1", (str(job_id),))
        if cur.fetchone() is not None:
            raise RuntimeError("extraction has an audit trail; refusing to replace its rows")
        cur.execute("DELETE FROM extracted_rows WHERE job_id = %s", (str(job_id),))
        rows = list(getattr(output, "rows", None) or [])
        for i, r in enumerate(rows):
            values = {c: getattr(r, c, None) for c in ROW_COLUMNS}
            values.update(
                row_index=i,                                # document order, unique per job
                status="pending",                           # nothing is reviewed before a clinician sees it
                specimen=values["specimen"] or "unknown",
                review_codes=_json(list(values["review_codes"] or [])),
                source_bbox=_json(list(values["source_bbox"])) if values["source_bbox"] else None,
                parsed_payload=_json(values["parsed_payload"]),
            )
            cur.execute(
                f"INSERT INTO extracted_rows (id, job_id, {', '.join(ROW_COLUMNS)}, version) "
                f"VALUES (%s, %s, {', '.join(['%s'] * len(ROW_COLUMNS))}, 1)",
                [str(uuid.uuid4()), str(job_id), *(values[c] for c in ROW_COLUMNS)],
            )
        pages = list(getattr(output, "pages", None) or [])
        cur.execute(
            "UPDATE report_extractions SET page_count = %s, pages = %s, warnings = %s, notes = %s, "
            "ocr_confidence = %s, extractor_version = %s, updated_at = now() WHERE job_id = %s",
            (len(pages), _json(pages), _json(warnings), _json(list(getattr(output, "notes", None) or [])),
             getattr(output, "ocr_confidence", None),
             str(getattr(output, "extractor_version", None) or EXTRACTOR_VERSION), str(job_id)),
        )
        _cas_sync(cur, job_id, (states.EXTRACTING,), states.AWAITING_REVIEW)
        summary = _summary_sync(cur, job_id, states.AWAITING_REVIEW)
    logger.info("[%s] extraction persisted: %d rows, %d need review", job_id, summary["rows"],
                summary["needs_review"])
    return summary


def fail_extraction(job_id: str) -> bool:
    """CAS ``queued|extracting -> failed`` (invalid file, or retries exhausted). False when the job is already
    past extraction: a late failure never clobbers ``awaiting_review`` or later."""
    with _tx() as cur:
        job = _lock_job_sync(cur, job_id)
        if states.normalize(job["status"]) not in (states.QUEUED, states.EXTRACTING):
            return False
        _cas_sync(cur, job_id, (states.QUEUED, states.EXTRACTING), states.FAILED)
    logger.info("[%s] extraction marked failed", job_id)
    return True


@dataclass
class ScoringInput:
    """Everything the scoring task passes to ``score_confirmed_rows``; ``rows`` are the confirmed rows only."""

    job_id: str
    revision: int
    patient_id: Optional[str]
    sex: Optional[str]
    age: Optional[int]
    explanation_mode: str
    ocr_confidence: Optional[float]
    file_kind: str
    rows: list[RowData] = field(default_factory=list)


def _confirmed_rows_sync(cur: Any, job_id: str) -> list[RowData]:
    cur.execute(f"SELECT * FROM extracted_rows WHERE job_id = %s AND {SCORED_ROWS_SQL} ORDER BY row_index",
                (str(job_id),))
    return [row_data(r) for r in cur.fetchall()]


def _require_scoring(cur: Any, job_id: str, expected_revision: Optional[int]) -> tuple[dict, dict]:
    job = _lock_job_sync(cur, job_id)
    if states.normalize(job["status"]) != states.SCORING:
        raise InvalidTransition(job["status"], states.COMPLETED)
    ext = _extraction_sync(cur, job_id)
    if ext["confirmed_at"] is None:                  # S1: never score or complete an unconfirmed extraction
        raise InvalidTransition(job["status"], states.COMPLETED)
    if expected_revision is not None and int(ext["revision"]) != int(expected_revision):
        raise InvalidTransition(job["status"], states.COMPLETED)   # a stale scoring task for an older confirm
    return job, ext


def load_scoring_input(job_id: str, expected_revision: Optional[int] = None) -> ScoringInput:
    """The confirmed rows (``kind = row``, status accepted/edited/added, document order) and the demographics, for
    a job in ``scoring`` with its confirmation stamp set. Raises ``InvalidTransition`` otherwise."""
    with _tx() as cur:
        _job, ext = _require_scoring(cur, job_id, expected_revision)
        rows = _confirmed_rows_sync(cur, job_id)
    return ScoringInput(job_id=str(job_id), revision=int(ext["revision"]), patient_id=ext["patient_id"],
                        sex=ext["sex"], age=ext["age"], explanation_mode=ext["explanation_mode"],
                        ocr_confidence=ext["ocr_confidence"], file_kind=ext["file_kind"], rows=rows)


def _upsert_report_sync(cur: Any, job_id: str, result: dict) -> None:
    """Upsert ``reports`` keyed by ``celery_task_id = job_id`` (one row per job; re-confirm replaces it)."""
    patient_uuid = None
    try:
        if result.get("patient_id"):
            patient_uuid = str(uuid.UUID(str(result["patient_id"])))
    except (ValueError, TypeError):
        patient_uuid = None                          # free-text patient refs are not patient rows
    values = {
        "patient_id": patient_uuid,
        "report_type": "lab" if result.get("panel_type") or result.get("lab_values") else "report",
        "status": REPORT_COMPLETED,
        "parsed_data": json.dumps({"lab_values": result.get("lab_values") or [],
                                   "panel_type": result.get("panel_type")}, default=str),
        "risk_score": result.get("risk_score"),
        "anomalies": json.dumps(result.get("anomalies") or [], default=str),
        "explanation": result.get("explanation"),
        "confidence_score": result.get("confidence_score"),
        "uncertainty_flag": bool(result.get("uncertainty_flag", False)),
        "analysis_result": json.dumps(result, default=str),
        "source_citations": json.dumps(result.get("sources") or [], default=str),
        "task_id": str(job_id),
    }
    if patient_uuid:
        cur.execute("INSERT INTO patients (id, patient_code) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (patient_uuid, "P-" + patient_uuid.replace("-", "")))
    cur.execute(
        """
        UPDATE reports SET patient_id=%(patient_id)s, report_type=%(report_type)s, status=%(status)s,
               parsed_data=%(parsed_data)s, risk_score=%(risk_score)s, anomalies=%(anomalies)s,
               explanation=%(explanation)s, confidence_score=%(confidence_score)s,
               uncertainty_flag=%(uncertainty_flag)s, analysis_result=%(analysis_result)s,
               source_citations=%(source_citations)s, completed_at=NOW()
         WHERE celery_task_id=%(task_id)s
        """,
        values,
    )
    if cur.rowcount == 0:
        cur.execute(
            """
            INSERT INTO reports (id, patient_id, report_type, status, parsed_data, risk_score, anomalies,
                                 explanation, confidence_score, uncertainty_flag, analysis_result,
                                 source_citations, celery_task_id, created_at, completed_at)
            VALUES (%(id)s, %(patient_id)s, %(report_type)s, %(status)s, %(parsed_data)s, %(risk_score)s,
                    %(anomalies)s, %(explanation)s, %(confidence_score)s, %(uncertainty_flag)s,
                    %(analysis_result)s, %(source_citations)s, %(task_id)s, NOW(), NOW())
            """,
            {**values, "id": str(uuid.uuid4())},
        )


def complete_scoring(job_id: str, result: dict, expected_revision: Optional[int] = None) -> None:
    """One transaction: upsert ``reports`` (status COMPLETED) and CAS ``scoring -> completed`` (section 7.5).

    Refuses (``InvalidTransition``) unless the job is in ``scoring`` with its confirmation stamp set and, when
    ``expected_revision`` is given, at that revision; refuses (``ValueError``) a result that is not a completed,
    confirmed-rows scoring output. Nothing is written on refusal."""
    if not isinstance(result, dict) or result.get("confirmed") is not True \
            or str(result.get("status") or "").lower() != states.COMPLETED:
        raise ValueError("not a completed confirmed-rows scoring result")
    with _tx() as cur:
        _require_scoring(cur, job_id, expected_revision)
        _upsert_report_sync(cur, job_id, result)
        _cas_sync(cur, job_id, (states.SCORING,), states.COMPLETED)
    logger.info("[%s] scoring completed", job_id)


def fail_scoring(job_id: str) -> bool:
    """CAS ``scoring -> failed`` (retries exhausted). Rows, edits and the stamp are kept; reopen is allowed."""
    with _tx() as cur:
        job = _lock_job_sync(cur, job_id)
        if states.normalize(job["status"]) != states.SCORING:
            return False
        _cas_sync(cur, job_id, (states.SCORING,), states.FAILED)
    logger.info("[%s] scoring marked failed", job_id)
    return True


def default_stale_seconds() -> int:
    """How long a job may sit in ``extracting`` or ``scoring`` before the sweep fails it: every task attempt (hard
    limit) plus its retry delay, over the retries the tasks allow, with a margin. A job older than this has lost its
    worker for good (P2 review F4)."""
    from app.core.config import settings

    return int((settings.TASK_HARD_TIME_LIMIT + 60) * 5)


def fail_stale_jobs(max_age_seconds: Optional[int] = None, now: Optional[datetime] = None) -> list[str]:
    """Bounded-time exit for report jobs a lost worker left behind (P2 review F4): CAS ``extracting -> failed``
    for jobs created more than ``max_age_seconds`` ago, and ``scoring -> failed`` for jobs whose confirmation is
    older than that. The age is re-read under each job's row lock, so a job that moved on meanwhile is skipped.
    Rows, edits and the confirmation stamp are kept (as ``fail_scoring`` does): a failed scored job can be
    reopened, a failed extraction is re-uploaded. Never touches ``queued`` (a long backlog is not a lost worker),
    ``awaiting_review`` (a clinician is working) or terminal jobs. Returns the failed job ids."""
    limit = int(default_stale_seconds() if max_age_seconds is None else max_age_seconds)
    cutoff = (now or _now()) - timedelta(seconds=limit)
    failed: list[str] = []
    with _tx() as cur:
        cur.execute(
            "SELECT j.id FROM async_jobs j LEFT JOIN report_extractions e ON e.job_id = j.id "
            "WHERE j.pipeline = 'report' AND ((j.status = 'extracting' AND j.created_at < %s) "
            "OR (j.status = 'scoring' AND e.confirmed_at < %s)) ORDER BY j.created_at",
            (cutoff, cutoff),
        )
        candidates = [r["id"] for r in cur.fetchall()]
    for job_id in candidates:
        with _tx() as cur:
            job = _lock_job_sync(cur, job_id)
            current = states.normalize(job["status"])
            cur.execute("SELECT j.created_at, e.confirmed_at FROM async_jobs j "
                        "LEFT JOIN report_extractions e ON e.job_id = j.id WHERE j.id = %s", (str(job_id),))
            ages = cur.fetchone()
            stale = ((current == states.EXTRACTING and ages["created_at"] < cutoff)
                     or (current == states.SCORING and ages["confirmed_at"] is not None
                         and ages["confirmed_at"] < cutoff))
            if not stale:
                continue
            _cas_sync(cur, job_id, (current,), states.FAILED)
        failed.append(str(job_id))
        logger.warning("[%s] job stuck in %s for over %d s; marked failed", job_id, current, limit)
    return failed


def history_reader(patient_id: str, job_id: Optional[str]) -> list[dict]:
    """The scorer's ``history_reader`` (SR-08): confirmed, completed, non-superseded reports of the same owner,
    excluding this job (``patient_history_service.get_patient_history_sync`` applies the gate's predicate)."""
    from app.services.patient_history_service import get_patient_history_sync

    return get_patient_history_sync(patient_id, limit=5, owner_job_id=job_id)


# ═════════════════════════════════════════════════════════════════════════════
# async (routes)
# ═════════════════════════════════════════════════════════════════════════════

async def create_report_job(db: AsyncSession, *, job_id: str, user: dict, file_path: str, file_kind: str,
                            patient_id: Optional[str] = None, sex: Any = None, age: Any = None,
                            explanation_mode: str = "brief") -> ReportExtraction:
    """Insert ``async_jobs(status=queued, pipeline=report)`` and its ``report_extractions`` row (flushed; the
    upload route commits before it dispatches, section 2.2)."""
    from app.core.ownership import record_job_ownership

    await record_job_ownership(db, job_id, user, REPORT_PIPELINE)
    ext = ReportExtraction(
        job_id=job_id, file_path=file_path, file_kind=file_kind,
        patient_id=(str(patient_id)[:64] if patient_id else None), sex=_norm_sex(sex), age=_norm_age(age),
        explanation_mode=(explanation_mode or "brief")[:8], extractor_version=EXTRACTOR_VERSION,
    )
    db.add(ext)
    await db.flush()
    return ext


async def lock_job(db: AsyncSession, job_id: str) -> Optional[AsyncJobRecord]:
    """``SELECT ... FOR UPDATE`` on the job row (fresh values, even if the session already holds the object).
    Every review write, sign-off and reopen takes it first, so they serialise per job."""
    return (await db.execute(
        select(AsyncJobRecord).where(AsyncJobRecord.id == str(job_id)).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _locked_report_job(db: AsyncSession, job_id: str) -> AsyncJobRecord:
    job = await lock_job(db, job_id)
    if job is None or job.pipeline != REPORT_PIPELINE:
        raise ReviewError("JOB_NOT_FOUND", status_code=404)
    return job


async def _cas(db: AsyncSession, job: AsyncJobRecord, from_states: Sequence[str], to: str) -> None:
    """Compare-and-set the job's status. A transition the state machine forbids is a programming error
    (``InvalidTransition``); a lost race (the row is no longer in ``from_states``) is 409 INVALID_TRANSITION."""
    for s in from_states:
        states.check_transition(s, to)
    res = await db.execute(
        update(AsyncJobRecord)
        .where(AsyncJobRecord.id == job.id, AsyncJobRecord.pipeline == REPORT_PIPELINE,
               AsyncJobRecord.status.in_(list(from_states)))
        .values(status=to)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        raise ReviewError("INVALID_TRANSITION")
    set_committed_value(job, "status", to)          # the row already says so; no second UPDATE at flush


async def mark_dispatch_failed(db: AsyncSession, job_id: str) -> None:
    """``queued -> failed`` when the upload's dispatch raised (the route answers 503)."""
    job = await _locked_report_job(db, job_id)
    await _cas(db, job, (states.QUEUED,), states.FAILED)


async def cancel_report_job(db: AsyncSession, job_id: str, user_id: Any = None) -> Optional[str]:
    """Cancel a report job (P2 review F4), under the job row lock, in the caller's transaction.

    ``queued | extracting | awaiting_review | scoring -> failed`` (compare-and-set; plans/P2.md section 3.5). The
    stored state is ``failed`` rather than a new state: every reader already treats it as final and unreadable
    (S1), and ``failed`` needs no new vocabulary in the UI. The confirmation stamp is cleared, so a cancelled job
    can never be reopened (reopen needs a stamp on a failed job) and its rows can never reach the scorer
    (scoring needs ``scoring`` status plus a stamp) or the result gate (needs ``completed``). An extraction or
    scoring task already running finds the job ``failed`` and changes nothing. Cancelling races with confirm on
    the same row lock: either confirm wins (cancel then leaves ``scoring``) or cancel wins (confirm answers 409).

    Returns the state the job was cancelled from, or ``None`` when it is already final (``completed``,
    ``failed``): nothing changes and a signed or completed report is never touched."""
    job = await _locked_report_job(db, job_id)
    current = states.normalize(job.status)
    if current not in CANCELLABLE_STATES:
        return None
    ext = (await db.execute(select(ReportExtraction).where(ReportExtraction.job_id == str(job_id))
                            .execution_options(populate_existing=True))).scalars().first()
    await _cas(db, job, (current,), states.FAILED)
    if ext is not None:
        ext.confirmed_at = None
        ext.confirmed_by = None
    _audit(db, user_id, "report.job.cancel", job_id, {"from": current})
    await db.flush()
    logger.info("[%s] job cancelled from %s", job_id, current)
    return current


async def load_extraction(db: AsyncSession, job_id: str) -> ReportExtraction:
    """The job's ``report_extractions`` row; a legacy (pre-P2) report job has none -> 409 NO_EXTRACTION."""
    ext = (await db.execute(
        select(ReportExtraction).where(ReportExtraction.job_id == str(job_id))
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if ext is None:
        raise ReviewError("NO_EXTRACTION")
    return ext


async def load_rows(db: AsyncSession, job_id: str) -> list[ExtractedRowRecord]:
    return list((await db.execute(
        select(ExtractedRowRecord).where(ExtractedRowRecord.job_id == str(job_id))
        .order_by(ExtractedRowRecord.row_index).execution_options(populate_existing=True)
    )).scalars().all())


def require_editable(status: Optional[str]) -> None:
    """Row writes are allowed only in ``awaiting_review`` (section 4.1)."""
    s = states.normalize(status)
    if s in (states.QUEUED, states.EXTRACTING):
        raise ReviewError("EXTRACTION_NOT_READY")
    if s != states.AWAITING_REVIEW:
        raise ReviewError("EXTRACTION_LOCKED")


# ── row edits (sections 4.4, 4.5, 7.2; S6, S9) ───────────────────────────────

# The ``extracted_rows`` columns a clinician changes, in audit order (section 3.3; ``kind`` and ``status`` are
# audited separately). ``value_num``, ``qualifier`` and ``text_value`` are derived from ``value_raw``.
VALUE_FIELDS = ("name_raw", "value_raw", "unit_raw", "ref_low", "ref_high", "ref_text", "printed_flag", "specimen")
_DERIVED_VALUE_COLUMNS = ("value_num", "qualifier", "text_value")
_RANGE_FIELDS = ("ref_low", "ref_high", "ref_text")

NAME_UNRECOGNISED = "Test name not recognised; it will be scored only against the range you enter."
NON_BLOOD_SPECIMEN = ("Blood reference ranges and critical limits are not applied to a urine, CSF, fluid or other "
                      "specimen; this result is compared with its printed range only.")

# Acceptance refusals (S6/S5/S2) at the API; also used when a field edit would leave a row unacceptable.
ACCEPTANCE_MESSAGES = {
    "VALUE_REQUIRED": "Enter a result before this row can be used.",
    "UNIT_REQUIRED": "Enter the unit first: this result cannot be read safely without one.",
    "SPECIMEN_REQUIRED": "Choose the specimen first (blood, urine, CSF, fluid or other).",
}


@dataclass
class RowWrite:
    """The outcome of a row write: the row as stored, the extraction revision, and plain-English warnings."""

    row: ExtractedRowRecord
    revision: int
    warnings: list[str]
    changed: bool


def analyte_key_for(p: Any) -> Optional[str]:
    """Server-side identity of an edited row: ``match_analyte``, then the S5 floor for its specimen (section
    4.4). Never client-settable."""
    from app.services.lab_engine.analytes import match_analyte
    from app.services.lab_engine.evaluate import apply_specimen_floor

    analyte, _note = apply_specimen_floor(p, match_analyte(p.name))
    return analyte.key if analyte is not None else None


def _blood_analyte_on_other_specimen(p: Any) -> bool:
    from app.services.lab_engine.analytes import match_analyte
    from app.services.lab_engine.evaluate import NON_BLOOD_SPECIMENS, is_blood_analyte_key

    hit = match_analyte(p.name)
    return p.specimen in NON_BLOOD_SPECIMENS and hit is not None and is_blood_analyte_key(hit.key)


def _range_inputs(fields: dict[str, Any]) -> dict[str, Any]:
    """API rule for range fields: a ``null`` bound sent next to a non-empty ``ref_text`` means "read the bounds from
    the text" (a form posts all three), never "score this row without a numeric range while showing one"."""
    out = dict(fields)
    if str(out.get("ref_text") or "").strip():
        for k in ("ref_low", "ref_high"):
            if k in out and out[k] is None:
                del out[k]
    return out


def _new_row_range(fields: dict[str, Any]) -> dict[str, Any]:
    """Range kwargs for ``build_manual_row``: absent (or null) fields are ``UNSET`` so ``apply_row_edit`` reads
    bounds from a text-only range and formats the text from bounds-only input (rows.py merge policy, 7.2)."""
    f = _range_inputs(fields)
    return {k: (UNSET if f.get(k) is None else f[k]) for k in _RANGE_FIELDS}


def _input_error(exc: RowInputError) -> ReviewError:
    return ReviewError(exc.code, status_code=422, message=ACCEPTANCE_MESSAGES.get(exc.code, exc.message))


async def _load_row(db: AsyncSession, job_id: str, row_id: Any) -> ExtractedRowRecord:
    """A row of THIS job; anything else (another job's row, a malformed id) is 404 (section 4.1)."""
    try:
        rid = uuid.UUID(str(row_id))
    except (ValueError, TypeError, AttributeError):
        raise ReviewError("ROW_NOT_FOUND", status_code=404) from None
    row = (await db.execute(
        select(ExtractedRowRecord)
        .where(ExtractedRowRecord.id == rid, ExtractedRowRecord.job_id == str(job_id))
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if row is None:
        raise ReviewError("ROW_NOT_FOUND", status_code=404)
    return row


async def load_edits(db: AsyncSession, job_id: str) -> list[tuple[ExtractionEdit, Optional[str]]]:
    """The job's audit trail with each editor's username, oldest first (S9; AC-1.5)."""
    from app.models.user import User

    res = await db.execute(
        select(ExtractionEdit, User.username)
        .outerjoin(User, User.id == ExtractionEdit.user_id)
        .where(ExtractionEdit.job_id == str(job_id))
        .order_by(ExtractionEdit.at, ExtractionEdit.field, ExtractionEdit.id)
    )
    return [(edit, username) for edit, username in res.all()]


async def _has_field_edits(db: AsyncSession, row_id: Any) -> bool:
    return (await db.execute(
        select(ExtractionEdit.id).where(ExtractionEdit.row_id == row_id, ExtractionEdit.field != "status").limit(1)
    )).first() is not None


def _columns(row: Any) -> dict[str, Any]:
    return {c: getattr(row, c) for c in (*VALUE_FIELDS, *_DERIVED_VALUE_COLUMNS, "kind", "status")}


def _edited_columns(row: ExtractedRowRecord, fields: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """(new column values, new ParsedRow) for ``fields`` applied to ``row`` through the merge policy (7.2).

    An unread line becomes a row built by ``build_manual_row`` from the edited fields: it must then have a name,
    a value and a specimen (T07 decision); its provenance is kept."""
    if row.kind == "unread_line":
        p = build_manual_row(
            name_raw=fields.get("name_raw", row.name_raw), value_raw=fields.get("value_raw", UNSET),
            unit_raw=fields.get("unit_raw"), printed_flag=fields.get("printed_flag"),
            specimen=fields.get("specimen", row.specimen), **_new_row_range(fields),
        )
        value = parse_value_input(fields["value_raw"])
        new = {"kind": "row", "name_raw": p.name, "value_raw": value.value_raw, "value_num": value.value_num,
               "qualifier": value.qualifier, "text_value": value.text_value, "unit_raw": p.unit,
               "ref_low": p.ref_low, "ref_high": p.ref_high, "ref_text": p.ref_text,
               "printed_flag": p.printed_flag, "specimen": p.specimen}
        return new, p

    fields = _range_inputs(fields)
    p = apply_row_edit(deserialize_parsed(row.parsed_payload or {"name": row.name_raw}), **fields)
    new: dict[str, Any] = {}
    if "name_raw" in fields:
        new["name_raw"] = p.name
    if "value_raw" in fields:
        value = parse_value_input(fields["value_raw"])
        new.update(value_raw=value.value_raw, value_num=value.value_num, qualifier=value.qualifier,
                   text_value=value.text_value)
    if "unit_raw" in fields:
        new["unit_raw"] = p.unit
    if any(f in fields for f in _RANGE_FIELDS):
        new.update(ref_low=p.ref_low, ref_high=p.ref_high, ref_text=p.ref_text)
    if "printed_flag" in fields:
        new["printed_flag"] = p.printed_flag
    if "specimen" in fields:
        new["specimen"] = p.specimen
    return new, p


async def edit_row(db: AsyncSession, job_id: str, row_id: Any, user_id: Any, *, version: int,
                   fields: dict[str, Any], status: Optional[str] = None) -> RowWrite:
    """PATCH one row (section 4.4) under the job row lock, in the caller's transaction.

    Refusals, in order: legacy job -> 409 NO_EXTRACTION; a row of another job -> 404 ROW_NOT_FOUND; job not in
    ``awaiting_review`` -> 409 EXTRACTION_NOT_READY / EXTRACTION_LOCKED; stale ``version`` -> 409
    ROW_VERSION_CONFLICT; invalid input, transition or an unacceptable result -> 422 with the rows.py code.

    Field changes go through ``rows.apply_row_edit`` (the merge policy the eval also uses) and set the status to
    ``edited`` (``added`` rows stay ``added``). A row a clinician edits is a row they vouch for, so it must pass
    ``acceptance_errors`` exactly as an accept must (S6: a unit-less count is never scored on an assumed unit).
    Each changed column -> one ``extraction_edits`` row (user, time, old -> new, JSON-encoded); an explicit status
    request -> one ``status`` edit. The row ``version`` and the extraction ``revision`` move by one. A request
    that changes nothing writes nothing."""
    job = await _locked_report_job(db, job_id)
    ext = await load_extraction(db, job_id)
    row = await _load_row(db, job_id, row_id)
    require_editable(job.status)
    if int(version) != int(row.version):
        raise ReviewError("ROW_VERSION_CONFLICT", version=int(row.version))
    if set(fields) - set(VALUE_FIELDS):
        raise ValueError("not a row field")
    if status is not None and status not in STATUS_REQUESTS:
        raise ReviewError("INVALID_TRANSITION", status_code=422,
                          message="A row can only be accepted, deleted or restored.")

    before = _columns(row)
    warnings: list[str] = []
    changed_fields: list[str] = []
    try:
        if fields:
            if row.status == "deleted":
                raise ReviewError("ROW_DELETED", status_code=422)
            new, parsed = _edited_columns(row, fields)
            changed_fields = [c for c, v in new.items() if v != before[c]]
            if changed_fields:
                converting = row.kind == "unread_line"
                for c, v in new.items():
                    setattr(row, c, v)
                row.parsed_payload = serialize_parsed(parsed)
                if converting or "name_raw" in fields or "specimen" in fields:
                    row.analyte_key = analyte_key_for(parsed)
                    if row.analyte_key is None and _blood_analyte_on_other_specimen(parsed):
                        warnings.append(NON_BLOOD_SPECIMEN)
                    elif row.analyte_key is None:
                        warnings.append(NAME_UNRECOGNISED)
                row.status = "added" if row.status == "added" else "edited"
                errors = acceptance_errors(row_data(row))
                if errors:
                    raise RowInputError(errors[0], ACCEPTANCE_MESSAGES[errors[0]])
        if status is not None:
            has_edits = bool(changed_fields) or await _has_field_edits(db, row.id)
            row.status = next_status(
                kind=row.kind, current=row.status, requested=status,
                errors=acceptance_errors(row_data(row)) if status == "accepted" else (),
                has_field_edits=has_edits, manual=row.origin == "manual",
            )
    except RowInputError as exc:
        raise _input_error(exc) from None

    after = _columns(row)
    audited = [c for c in (*VALUE_FIELDS, "kind") if after[c] != before[c]]
    status_audited = status is not None and after["status"] != before["status"]
    if not audited and not status_audited and after == before:
        return RowWrite(row=row, revision=int(ext.revision), warnings=[], changed=False)

    now = _now()
    user_uuid = uuid.UUID(str(user_id))
    for c in audited:
        db.add(ExtractionEdit(row_id=row.id, job_id=str(job_id), user_id=user_uuid, field=c,
                              old_value=encode_edit_value(before[c]), new_value=encode_edit_value(after[c]), at=now))
    if status_audited:
        db.add(ExtractionEdit(row_id=row.id, job_id=str(job_id), user_id=user_uuid, field="status",
                              old_value=encode_edit_value(before["status"]),
                              new_value=encode_edit_value(after["status"]), at=now))
    row.version = int(row.version) + 1
    ext.revision = int(ext.revision) + 1
    await db.flush()
    logger.info("[%s] row edited: %d field(s)%s", job_id, len(audited), ", status" if status_audited else "")
    return RowWrite(row=row, revision=int(ext.revision), warnings=warnings, changed=True)


async def add_manual_row(db: AsyncSession, job_id: str, user_id: Any, fields: dict[str, Any]) -> RowWrite:
    """POST a clinician-added row (section 4.5) under the job row lock, in the caller's transaction.

    The specimen is required (a urine value defaulted to serum could fire a serum critical, S5), and the row must
    pass ``acceptance_errors`` like any row Confirm will score (a number for a unit-bearing test needs its unit,
    S6). The row is
    ``kind=row, origin=manual, status=added, confidence=1.0, needs_review=false``, without provenance, appended at
    ``max(row_index) + 1``. Audit: one edit per non-null field (old NULL) plus ``status: NULL -> added`` (3.3)."""
    job = await _locked_report_job(db, job_id)
    ext = await load_extraction(db, job_id)
    require_editable(job.status)
    try:
        p = build_manual_row(
            name_raw=fields.get("name_raw"), value_raw=fields.get("value_raw", UNSET),
            unit_raw=fields.get("unit_raw"), specimen=fields.get("specimen"), **_new_row_range(fields),
        )
        value = parse_value_input(fields.get("value_raw"))
    except RowInputError as exc:
        raise _input_error(exc) from None

    top = (await db.execute(
        select(func.max(ExtractedRowRecord.row_index)).where(ExtractedRowRecord.job_id == str(job_id))
    )).scalar()
    row = ExtractedRowRecord(
        id=uuid.uuid4(), job_id=str(job_id), row_index=(int(top) + 1 if top is not None else 0), kind="row",
        name_raw=p.name, analyte_key=analyte_key_for(p), value_raw=value.value_raw, value_num=value.value_num,
        qualifier=value.qualifier, text_value=value.text_value, unit_raw=p.unit, ref_low=p.ref_low,
        ref_high=p.ref_high, ref_text=p.ref_text, printed_flag=None, specimen=p.specimen, confidence=1.0,
        needs_review=False, review_reason=None, review_codes=[], prelim_flag=None, source_page=None,
        source_bbox=None, source_text=None, origin="manual", status="added", parsed_payload=serialize_parsed(p),
        version=1,
    )
    errors = acceptance_errors(row_data(row))          # an added row is scored at confirm: S6 applies (T20 H2)
    if errors:
        raise ReviewError(errors[0], status_code=422, message=ACCEPTANCE_MESSAGES[errors[0]])
    db.add(row)
    await db.flush()
    now = _now()
    user_uuid = uuid.UUID(str(user_id))
    for c in VALUE_FIELDS:
        v = getattr(row, c)
        if v is not None and v != "":
            db.add(ExtractionEdit(row_id=row.id, job_id=str(job_id), user_id=user_uuid, field=c, old_value=None,
                                  new_value=encode_edit_value(v), at=now))
    db.add(ExtractionEdit(row_id=row.id, job_id=str(job_id), user_id=user_uuid, field="status", old_value=None,
                          new_value=encode_edit_value("added"), at=now))
    ext.revision = int(ext.revision) + 1
    await db.flush()
    warnings = []
    if row.analyte_key is None:
        warnings.append(NON_BLOOD_SPECIMEN if _blood_analyte_on_other_specimen(p) else NAME_UNRECOGNISED)
    logger.info("[%s] manual row added", job_id)
    return RowWrite(row=row, revision=int(ext.revision), warnings=warnings, changed=True)


def _audit(db: AsyncSession, user_id: Any, action: str, job_id: str, details: dict) -> None:
    db.add(AuditLog(user_id=uuid.UUID(str(user_id)) if user_id else None, action=action, resource_type="async_job",
                    resource_id=str(job_id), status="success", details=details))


async def confirm_extraction(db: AsyncSession, job_id: str, user_id: Any, revision: int) -> dict:
    """Confirm (section 4.6), under the job row lock, in the caller's transaction:

    1. status != awaiting_review                         -> 409 JOB_NOT_AWAITING_REVIEW
    2. stale ``revision``                                -> 409 REVIEW_CHANGED
    3. a needs_review row (or unread line) still pending -> 409 REVIEW_INCOMPLETE {pending_review, row_ids}
    4. a pending row that fails ``acceptance_errors``    -> 409 REVIEW_INCOMPLETE (defensive)
    5. no confirmable row                                -> 409 NOTHING_TO_CONFIRM
    then pending rows -> accepted (one ``status`` edit each, by the confirmer), the stamp, ``awaiting_review ->
    scoring`` and an audit entry. The revision is not bumped: confirm is the end of the review it quotes, and a
    retry after a failed dispatch must still match it. The route commits, then dispatches scoring."""
    job = await _locked_report_job(db, job_id)
    ext = await load_extraction(db, job_id)
    if states.normalize(job.status) != states.AWAITING_REVIEW:
        raise ReviewError("JOB_NOT_AWAITING_REVIEW")
    if int(revision) != int(ext.revision):
        raise ReviewError("REVIEW_CHANGED", revision=int(ext.revision))
    rows = await load_rows(db, job_id)
    pending_review = [r for r in rows if r.needs_review and r.status == "pending"]
    if pending_review:
        raise ReviewError("REVIEW_INCOMPLETE", pending_review=len(pending_review),
                          row_ids=[str(r.id) for r in pending_review])
    blocked = _blocked_pending(rows)
    if blocked:
        raise ReviewError("REVIEW_INCOMPLETE", pending_review=len(blocked), row_ids=[str(r.id) for r in blocked])
    if not confirmable(rows):
        raise ReviewError("NOTHING_TO_CONFIRM")

    now = _now()
    user_uuid = uuid.UUID(str(user_id))
    implicit = [r for r in rows if r.kind == "row" and r.status == "pending"]
    for r in implicit:
        r.status = "accepted"
        r.version = int(r.version) + 1
        db.add(ExtractionEdit(row_id=r.id, job_id=str(job_id), user_id=user_uuid, field="status",
                              old_value=encode_edit_value("pending"), new_value=encode_edit_value("accepted"),
                              at=now))
    ext.confirmed_by = user_uuid
    ext.confirmed_at = now
    await db.flush()
    await _cas(db, job, (states.AWAITING_REVIEW,), states.SCORING)
    scored = sum(1 for r in rows if r.kind == "row" and r.status in SCORED_STATUSES)
    _audit(db, user_uuid, "report.extraction.confirm", job_id,
           {"revision": int(ext.revision), "rows_scored": scored, "implicit_accepts": len(implicit)})
    await db.flush()
    logger.info("[%s] extraction confirmed: %d rows to score", job_id, scored)
    return {"job_id": str(job_id), "status": states.SCORING, "revision": int(ext.revision)}


async def revert_confirmation(db: AsyncSession, job_id: str, user_id: Any = None) -> None:
    """``scoring -> awaiting_review`` with the stamp cleared, when dispatching the scoring task raised. Implicit
    accepts stay (audited): the clinician did confirm them, and the retry quotes the same revision."""
    job = await _locked_report_job(db, job_id)
    ext = await load_extraction(db, job_id)
    await _cas(db, job, (states.SCORING,), states.AWAITING_REVIEW)
    ext.confirmed_at = None
    ext.confirmed_by = None
    _audit(db, user_id, "report.extraction.confirm_reverted", job_id, {"revision": int(ext.revision)})
    await db.flush()


async def reopen_extraction(db: AsyncSession, job_id: str, user_id: Any) -> dict:
    """Reopen (section 4.7), under the job row lock: allowed when ``completed`` with no sign-off, or ``failed``
    with the stamp set (scoring failed). The result becomes ``SUPERSEDED`` (unreadable through the gate), the
    stamp is cleared, the revision is bumped (the clinician reviews again) and the status returns to
    ``awaiting_review``. Signed jobs -> 409 ALREADY_SIGNED_OFF; anything else -> 409 REOPEN_NOT_ALLOWED."""
    job = await _locked_report_job(db, job_id)
    ext = await load_extraction(db, job_id)
    current = states.normalize(job.status)
    if await is_signed_off(db, job_id):
        raise ReviewError("ALREADY_SIGNED_OFF")
    if not (current == states.COMPLETED or (current == states.FAILED and ext.confirmed_at is not None)):
        raise ReviewError("REOPEN_NOT_ALLOWED")
    await db.execute(
        update(Report).where(Report.celery_task_id == str(job_id)).values(status=REPORT_SUPERSEDED)
        .execution_options(synchronize_session=False)
    )
    ext.confirmed_at = None
    ext.confirmed_by = None
    ext.revision = int(ext.revision) + 1
    await db.flush()
    await _cas(db, job, (current,), states.AWAITING_REVIEW)
    _audit(db, user_id, "report.extraction.reopen", job_id, {"from": current, "revision": int(ext.revision)})
    await db.flush()
    logger.info("[%s] extraction reopened from %s", job_id, current)
    return {"job_id": str(job_id), "status": states.AWAITING_REVIEW, "revision": int(ext.revision)}
