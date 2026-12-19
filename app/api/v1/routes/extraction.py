"""Review API under ``/api/v1/jobs`` (plans/P2.md section 4; PRD FR-1.4, FR-1.5, FR-1.6, S1, S6, S9, S10, S11).

| Endpoint                                         | Success | Refusals                                              |
|--------------------------------------------------|---------|-------------------------------------------------------|
| GET   /{task_id}/extraction                      | 200     | 404, 409 NO_EXTRACTION                                |
| GET   /{task_id}/pages/{n}.png?scale=            | 200/304 | 404 PAGE_NOT_FOUND / SOURCE_FILE_UNAVAILABLE, 409     |
| PATCH /{task_id}/extraction/rows/{row_id}        | 200     | 404 ROW_NOT_FOUND, 409 (state, ROW_VERSION_CONFLICT), 422 |
| POST  /{task_id}/extraction/rows                 | 201     | 409 (state), 422                                      |
| POST  /{task_id}/extraction/confirm              | 202     | 409 (JOB_NOT_AWAITING_REVIEW, REVIEW_CHANGED, REVIEW_INCOMPLETE, NOTHING_TO_CONFIRM), 503 SCORING_UNAVAILABLE |
| POST  /{task_id}/extraction/reopen               | 200     | 409 ALREADY_SIGNED_OFF / REOPEN_NOT_ALLOWED           |

Rules (section 4.1): owner only, admins included in "other users" (404, never 403: a 403 would confirm the job
exists); the job must be a report job (else 404); no token -> 401. Every write takes the job row lock first, so
writes, confirm, reopen and sign-off serialise per job. Error messages are fixed strings (S10). Every response
carries ``Cache-Control: no-store`` except the page image (private, one hour).

S1: nothing here returns a score. The response models below are the allowlist (FastAPI drops every other key):
no ``prelim_flag``, flag, risk, anomaly, alert, explanation or summary can leave through this router, and
``tests/test_s1_static.py`` (S1-ST-04) checks the models. The review reason "Looks critical - please verify" is
the only trace of the engine's critical assessment before confirm (FR-1.6).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.auth import get_current_user
from app.core.ownership import require_job_owner
from app.db.session import get_db
from app.models.async_job import AsyncJobRecord
from app.services.review import pages, states, store
from app.services.review.extract import NO_ROWS_WARNING
from app.services.review.gate import REPORT_PIPELINE
from app.workers import dispatch

logger = logging.getLogger(__name__)

PAGE_MESSAGES = {
    "PAGE_NOT_FOUND": "Page not found.",
    "SOURCE_FILE_UNAVAILABLE": "The original file for this report is no longer available.",
}


class NoStoreRoute(APIRoute):
    """Adds ``Cache-Control: no-store`` to every response and refusal of this router unless the route set its own
    (the page image sets ``private, max-age=3600``). Review data is patient data: no shared or disk cache."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                response = await handler(request)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers.setdefault("cache-control", "no-store")
            return response

        return route


router = APIRouter(route_class=NoStoreRoute)


# ── response models: the S1 allowlist (plans/P2.md 4.2) ───────────────────────────────────────────────────────

class EditView(BaseModel):
    field: str
    old_value: Any = None
    new_value: Any = None
    at: datetime
    user_id: str
    username: Optional[str] = None


class RowView(BaseModel):
    row_id: str
    row_index: int
    kind: str
    status: str
    version: int
    name_raw: str
    analyte_key: Optional[str] = None
    analyte_display: Optional[str] = None
    value_raw: Optional[str] = None
    value_num: Optional[float] = None
    qualifier: Optional[str] = None
    text_value: Optional[str] = None
    unit_raw: Optional[str] = None
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    ref_text: Optional[str] = None
    printed_flag: Optional[str] = None
    specimen: str
    confidence: float
    needs_review: bool
    review_codes: list[str] = []
    review_reason: Optional[str] = None
    origin: str
    source_page: Optional[int] = None
    source_bbox: Optional[list[float]] = None
    source_text: Optional[str] = None
    edits: list[EditView] = []


class CountsView(BaseModel):
    rows: int
    unread_lines: int
    needs_review: int
    pending_review: int
    accepted: int
    edited: int
    added: int
    deleted: int


class PageView(BaseModel):
    n: int
    width: float
    height: float
    unit: str
    method: str
    rotation: int = 0


class PatientView(BaseModel):
    sex: Optional[str] = None
    age: Optional[int] = None


class ExtractionView(BaseModel):
    job_id: str
    status: str
    review_state: str
    revision: int
    file_kind: str
    page_count: int
    pages: list[PageView]
    patient: PatientView
    warnings: list[str]
    notes: list[str]
    counts: CountsView
    unread_lines: list[str]
    review_all: bool
    rows: list[RowView]
    confirmed_at: Optional[datetime] = None
    confirmed_by: Optional[str] = None


class RowWriteView(BaseModel):
    job_id: str
    row: RowView
    revision: int
    review_state: str
    counts: CountsView
    warnings: list[str]


class ConfirmView(BaseModel):
    job_id: str
    status: str
    revision: int
    poll_url: str


class ReopenView(BaseModel):
    job_id: str
    status: str
    revision: int


# ── request bodies ────────────────────────────────────────────────────────────────────────────────────────────

class RowPatch(BaseModel):
    """PATCH body (4.4). Only the fields present are changed; ``null`` clears a field where that is allowed.
    Unknown keys (``analyte_key``, ``prelim_flag``, ``kind`` ...) are refused: they are not client-settable."""

    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    version: int
    name_raw: Optional[str] = None
    value_raw: Optional[str] = None
    unit_raw: Optional[str] = None
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    ref_text: Optional[str] = None
    printed_flag: Optional[str] = None
    specimen: Optional[str] = None
    status: Optional[str] = None


class RowCreate(BaseModel):
    """POST body (4.5). ``specimen`` is required (checked in the store, so the refusal carries its own code)."""

    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    name_raw: Optional[str] = None
    value_raw: Optional[str] = None
    unit_raw: Optional[str] = None
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    ref_text: Optional[str] = None
    specimen: Optional[str] = None


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int


# ── helpers ───────────────────────────────────────────────────────────────────────────────────────────────────

async def report_job(job: AsyncJobRecord = Depends(require_job_owner)) -> AsyncJobRecord:
    """Owner-only report job (4.1): image and claim jobs are 404 here, exactly like unknown or foreign jobs."""
    if job.pipeline != REPORT_PIPELINE:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _decode(value: Optional[str]) -> Any:
    """``extraction_edits`` values are JSON-encoded scalars (T11 decision); the API returns the scalar."""
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return value


def _analyte_display(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    from app.services.lab_engine.analytes import get_analyte

    analyte = get_analyte(key)
    return analyte.display if analyte is not None else None


def _row_view(row: Any, edits: list[tuple[Any, Optional[str]]]) -> RowView:
    return RowView(
        row_id=str(row.id), row_index=row.row_index, kind=row.kind, status=row.status, version=row.version,
        name_raw=row.name_raw or "", analyte_key=row.analyte_key, analyte_display=_analyte_display(row.analyte_key),
        value_raw=row.value_raw, value_num=row.value_num, qualifier=row.qualifier, text_value=row.text_value,
        unit_raw=row.unit_raw, ref_low=row.ref_low, ref_high=row.ref_high, ref_text=row.ref_text,
        printed_flag=row.printed_flag, specimen=row.specimen or "unknown", confidence=row.confidence,
        needs_review=row.needs_review, review_codes=list(row.review_codes or []), review_reason=row.review_reason,
        origin=row.origin, source_page=row.source_page,
        source_bbox=list(row.source_bbox) if row.source_bbox else None, source_text=row.source_text,
        edits=[EditView(field=e.field, old_value=_decode(e.old_value), new_value=_decode(e.new_value), at=e.at,
                        user_id=str(e.user_id), username=username) for e, username in edits],
    )


def _edits_by_row(edits: list[tuple[Any, Optional[str]]]) -> dict[Any, list]:
    out: dict[Any, list] = {}
    for edit, username in edits:
        out.setdefault(edit.row_id, []).append((edit, username))
    return out


async def _write_view(db: AsyncSession, job: AsyncJobRecord, out: store.RowWrite) -> RowWriteView:
    rows = await store.load_rows(db, job.id)
    ext = await store.load_extraction(db, job.id)
    edits = _edits_by_row(await store.load_edits(db, job.id)).get(out.row.id, [])
    return RowWriteView(job_id=job.id, row=_row_view(out.row, edits), revision=out.revision,
                        review_state=store.review_state(job.status, ext.confirmed_at, rows),
                        counts=CountsView(**store.extraction_counts(rows)), warnings=out.warnings)


# ── routes ────────────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/{task_id}/extraction", response_model=ExtractionView)
async def get_extraction(task_id: str, job: AsyncJobRecord = Depends(report_job), db: AsyncSession = Depends(get_db)):
    """The extraction for review (4.2): extracted data, provenance, confidence and review reasons; never a score."""
    ext = await store.load_extraction(db, task_id)
    rows = await store.load_rows(db, task_id)
    edits = _edits_by_row(await store.load_edits(db, task_id))
    return ExtractionView(
        job_id=job.id, status=states.normalize(job.status),
        review_state=store.review_state(job.status, ext.confirmed_at, rows), revision=int(ext.revision),
        file_kind=ext.file_kind, page_count=int(ext.page_count or 0), pages=[PageView(**p) for p in ext.pages or []],
        patient=PatientView(sex=ext.sex, age=ext.age), warnings=list(ext.warnings or []),
        notes=list(ext.notes or []), counts=CountsView(**store.extraction_counts(rows)),
        unread_lines=[str(r.id) for r in rows if r.kind == "unread_line"],
        review_all=NO_ROWS_WARNING in (ext.warnings or []),
        rows=[_row_view(r, edits.get(r.id, [])) for r in rows],
        confirmed_at=ext.confirmed_at, confirmed_by=str(ext.confirmed_by) if ext.confirmed_by else None,
    )


@router.get("/{task_id}/pages/{n:int}.png", response_class=Response,
            responses={200: {"content": {"image/png": {}}}, 304: {"description": "Not modified"}})
async def get_page(task_id: str, n: int, request: Request, scale: Optional[float] = None,
                   job: AsyncJobRecord = Depends(report_job), db: AsyncSession = Depends(get_db)):
    """One page of the source as PNG (4.3), in any job state. EXIF is stripped; ETag/If-None-Match -> 304."""
    ext = await store.load_extraction(db, task_id)
    try:
        req = await run_in_threadpool(pages.prepare, job.id, ext.file_path, ext.file_kind, int(ext.page_count or 0),
                                      n, scale)
        headers = {"Cache-Control": "private, max-age=3600", "ETag": req.etag, "X-Content-Type-Options": "nosniff"}
        if pages.etag_matches(request.headers.get("if-none-match"), req.etag):
            return Response(status_code=304, headers=headers)
        png = await run_in_threadpool(pages.render, req)
    except pages.PageUnavailable as exc:
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": PAGE_MESSAGES[exc.code]}) from None
    return Response(content=png, media_type="image/png", headers=headers)


@router.patch("/{task_id}/extraction/rows/{row_id}", response_model=RowWriteView)
async def patch_row(task_id: str, row_id: str, body: RowPatch, job: AsyncJobRecord = Depends(report_job),
                    user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Edit, accept, delete or restore one row (4.4). Audited per field (S9); S6 acceptance rules apply."""
    fields = {f: getattr(body, f) for f in body.model_fields_set if f in store.VALUE_FIELDS}
    out = await store.edit_row(db, task_id, row_id, user["sub"], version=body.version, fields=fields,
                               status=body.status)
    await db.commit()
    return await _write_view(db, job, out)


@router.post("/{task_id}/extraction/rows", status_code=201, response_model=RowWriteView)
async def add_row(task_id: str, body: RowCreate, job: AsyncJobRecord = Depends(report_job),
                  user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Add a result the extractor missed (4.5). The specimen is required (S5)."""
    fields = {f: getattr(body, f) for f in body.model_fields_set}
    out = await store.add_manual_row(db, task_id, user["sub"], fields)
    await db.commit()
    return await _write_view(db, job, out)


@router.post("/{task_id}/extraction/confirm", status_code=202, response_model=ConfirmView)
async def confirm_extraction(task_id: str, body: ConfirmBody, job: AsyncJobRecord = Depends(report_job),
                             user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Confirm exactly the revision the clinician saw (4.6), commit, then dispatch scoring. If the dispatch
    raises, the confirmation is undone (``scoring -> awaiting_review``, stamp cleared) and the answer is 503."""
    out = await store.confirm_extraction(db, task_id, user["sub"], body.revision)
    await db.commit()
    accepted = ConfirmView(job_id=job.id, status=states.SCORING, revision=out["revision"],
                           poll_url=f"/api/v1/jobs/{job.id}")
    try:
        dispatch.dispatch_scoring(task_id, out["revision"])
    except Exception:
        logger.error("[%s] could not enqueue the scoring task", task_id)
        try:
            await store.revert_confirmation(db, task_id, user["sub"])
            await db.commit()
        except store.ReviewError:
            await db.rollback()              # the job already left `scoring`: the task did run, the confirm stands
            return accepted
        raise store.ReviewError("SCORING_UNAVAILABLE", status_code=503) from None
    return accepted


@router.post("/{task_id}/extraction/reopen", response_model=ReopenView)
async def reopen_extraction(task_id: str, job: AsyncJobRecord = Depends(report_job),
                            user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Reopen a completed, unsigned review (or one whose scoring failed) (4.7). The old result is superseded."""
    out = await store.reopen_extraction(db, task_id, user["sub"])
    await db.commit()
    return ReopenView(**out)
