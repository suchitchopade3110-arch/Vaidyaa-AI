import asyncio
import logging

from celery.result import AsyncResult
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.core.auth import decode_access_token
from app.db.session import AsyncSessionLocal
from app.models.async_job import AsyncJobRecord
from app.services.review import states as review_states
from app.services.review.gate import REPORT_PIPELINE, GateRefusal, require_confirmed_result
from app.workers.celery_app import celery_app

router = APIRouter()
log = logging.getLogger(__name__)

POLL_SECONDS = 2.0
GENERIC_FAILURE = "The analysis failed. See server logs for details."


WS_AUTH_SUBPROTOCOL = "vaidya.bearer"


def _ws_credentials(websocket: WebSocket) -> tuple[str | None, str | None]:
    """Access token from `Sec-WebSocket-Protocol: vaidya.bearer, <jwt>`
    (preferred — browsers can't set an Authorization header on a WebSocket,
    and unlike a query string it isn't written to access logs), falling back
    to the legacy `?token=` query parameter. Returns (token, subprotocol to
    echo on accept)."""
    offered = [p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
    if WS_AUTH_SUBPROTOCOL in offered:
        others = [p for p in offered if p != WS_AUTH_SUBPROTOCOL]
        if others:
            return others[0], WS_AUTH_SUBPROTOCOL
    return websocket.query_params.get("token"), None


@router.websocket("/ws/{job_id}")
async def websocket_endpoint(websocket: WebSocket, job_id: str):
    """Stream job status for `job_id` every 2s until it is finished.

    Report jobs (P2): the stored state, polled from the database (never
    Celery). Sends `{job_id, status, progress, step}`; on awaiting_review,
    completed, failed or low_quality it sends a last message and closes.
    `result` is attached only for a job completed from a confirmed
    extraction (S1 gate); a finished job without one carries
    `result_unavailable` ({code, message}) instead.

    Image and claim jobs: live Celery task status, plus `result` on SUCCESS
    or `error` on FAILURE, then the connection closes.

    Any server-side exception ends the stream with a generic message (S10).

    SEC-02: authenticates before accepting, via the `vaidya.bearer`
    subprotocol (or the legacy `?token=` query param).
    SEC-01: also checks the token's owner matches AsyncJobRecord.user_id
    for `job_id`, same rule `require_job_owner` applies to the HTTP routes
    — a job with no AsyncJobRecord (nothing has written one yet, or it
    predates this check) is refused too, not silently allowed.
    """
    token, subprotocol = _ws_credentials(websocket)
    try:
        user = decode_access_token(token)
    except ValueError:
        await websocket.close(code=4401)  # unauthorized
        return

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job_id))
        record = result.scalar_one_or_none()

    if record is None or str(record.user_id) != user.get("sub"):
        await websocket.close(code=4404)  # not found / not yours
        return

    await websocket.accept(subprotocol=subprotocol)
    try:
        if record.pipeline == REPORT_PIPELINE:
            await _stream_report_job(websocket, job_id)
        else:
            await _stream_celery_job(websocket, job_id)
    except WebSocketDisconnect:
        pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


def _error_message(job_id: str) -> dict:
    return {"job_id": job_id, "status": "ERROR", "progress": 0, "step": "", "error": GENERIC_FAILURE}


async def report_job_message(job_id: str) -> tuple[dict, bool]:
    """One status message for a report job, read from the database, and whether it is the last one."""
    async with AsyncSessionLocal() as db:
        job = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job_id))).scalar_one_or_none()
        status = review_states.normalize(job.status if job is not None else None)
        payload = {"job_id": job_id, "status": status, "progress": review_states.progress(status),
                   "step": review_states.step(status)}
        if job is not None and status == review_states.COMPLETED:
            try:
                payload["result"] = await require_confirmed_result(db, job)
            except GateRefusal as refusal:
                payload["result_unavailable"] = {"code": refusal.code, "message": refusal.message}
        elif status in (review_states.FAILED, review_states.LOW_QUALITY):
            payload["error"] = GENERIC_FAILURE
    return payload, status in review_states.WS_FINAL_STATES


async def _stream_report_job(websocket: WebSocket, job_id: str) -> None:
    while True:
        try:
            payload, final = await report_job_message(job_id)
        except Exception as exc:
            log.error("[%s] websocket status read failed (%s)", job_id, type(exc).__name__)
            await websocket.send_json(_error_message(job_id))
            return
        await websocket.send_json(payload)
        if final:
            return
        await asyncio.sleep(POLL_SECONDS)


async def _stream_celery_job(websocket: WebSocket, job_id: str) -> None:
    while True:
        try:
            result = AsyncResult(job_id, app=celery_app)
            state = result.state
            info = result.info if isinstance(result.info, dict) else {}
            payload = {
                "job_id": job_id,
                "status": state,
                "progress": info.get("pct", 0),
                "step": info.get("step", ""),
            }

            if state == "SUCCESS":
                payload["result"] = result.result
                await websocket.send_json(payload)
                return

            if state == "FAILURE":
                # Raw worker exceptions can carry SQL, paths or PHI; the
                # HTTP routes already hide them.
                payload["error"] = GENERIC_FAILURE
                await websocket.send_json(payload)
                return

            await websocket.send_json(payload)

        except WebSocketDisconnect:
            raise
        except Exception as exc:
            # Never the exception text (S10; plans/P2.md F16).
            log.error("[%s] websocket status read failed (%s)", job_id, type(exc).__name__)
            await websocket.send_json(_error_message(job_id))
            return

        await asyncio.sleep(POLL_SECONDS)
