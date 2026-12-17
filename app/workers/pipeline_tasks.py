"""Celery tasks that dispatch to the Phase 2 pipeline orchestrator."""

import logging
from typing import Optional

from celery import Task

from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _retry_delay(retries: int) -> int:
    """Exponential backoff: 10s, 40s, 160s."""
    return 10 * (4 ** retries)


def pipeline_outcome(result) -> str:
    """The pipeline's own verdict on a run. Pipelines report errors as a
    normal return value (status="failed" / "low_quality"), so Celery's
    SUCCESS only means "the task returned", not "the analysis worked"."""
    if isinstance(result, dict):
        return str(result.get("status") or "completed").lower()
    return "completed"


REPORT_TASKS = {
    "app.workers.pipeline_tasks.analyze_report_task": "extraction",
    "app.workers.pipeline_tasks.score_report_task": "scoring",
}


class PipelineTask(Task):
    abstract = True

    def on_success(self, retval, task_id, args, kwargs):
        # A report task never writes a status or a result here: every report job transition is a compare-and-set
        # inside app.services.review.store (an unconditional write could clobber `scoring`, WK-04).
        if self.name in REPORT_TASKS:
            return
        from app.workers.db_persist import set_job_status

        set_job_status(task_id, pipeline_outcome(retval))

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        stage = REPORT_TASKS.get(self.name)
        if stage is None:
            logger.error("[%s] Pipeline task failed: %s", task_id, exc)
            from app.workers.db_persist import set_job_status

            set_job_status(task_id, "failed")
            return
        # Retries exhausted. Log the type only (S10) and CAS the job to failed; a job that already moved on is kept.
        job_id = str(args[0]) if args else str(task_id)
        logger.error("[%s] report %s task failed: %s", job_id, stage, type(exc).__name__)
        from app.services.review import store

        try:
            (store.fail_extraction if stage == "extraction" else store.fail_scoring)(job_id)
        except Exception as err:
            logger.error("[%s] could not mark the job failed: %s", job_id, type(err).__name__)


def _status_only(job_id: str, status: str) -> dict:
    return {"job_id": str(job_id), "status": status}


@celery_app.task(
    bind=True,
    base=PipelineTask,
    name="app.workers.pipeline_tasks.analyze_report_task",
    max_retries=3,
)
def analyze_report_task(self, job_id: str, report_type: str = "lab"):
    """Extraction only (FR-1.3): read the file, store the rows, wait for a clinician. Never scores.

    Everything else (file path, patient, sex, age) is read from ``report_extractions``. Idempotent: a retry after a
    crash restarts from ``extracting`` and the rows land once; a job already past extraction is left untouched. The
    return value is the status-only summary (counts, no values) that reaches the Celery result backend."""
    from app.services.review import store
    from app.services.review.extract import extract_report
    from app.services.review.states import InvalidTransition, normalize

    job_id = str(job_id)
    logger.info("[%s] Extraction task started: type=%s", job_id, report_type)
    try:
        job = store.begin_extraction(job_id, report_type)
        output = extract_report(job.file_path, job.report_type, job.sex, job.age)
        return store.persist_extraction(job_id, output)
    except InvalidTransition as exc:
        logger.info("[%s] extraction skipped: job is %s", job_id, exc.current)
        return _status_only(job_id, normalize(exc.current))
    except LookupError:
        logger.error("[%s] extraction skipped: not a report job with an extraction", job_id)
        return _status_only(job_id, "failed")
    except Exception as exc:
        logger.error("[%s] Extraction task failed: %s", job_id, type(exc).__name__)
        raise self.retry(exc=exc, countdown=_retry_delay(self.request.retries))


@celery_app.task(
    bind=True,
    base=PipelineTask,
    name="app.workers.pipeline_tasks.score_report_task",
    max_retries=3,
)
def score_report_task(self, job_id: str, revision: int):
    """Score the rows a clinician confirmed (S1): the only production caller of ``score_confirmed_rows``.

    Loads the confirmed rows at ``revision``, scores them, and ``complete_scoring`` writes ``reports`` and CASes
    ``scoring -> completed`` in one transaction. A stale task (job reopened or re-confirmed) is refused by the store
    and changes nothing. Returns ``{job_id, status}`` only."""
    from app.services.review import store
    from app.services.review.scoring import score_confirmed_rows
    from app.services.review.states import InvalidTransition, normalize

    job_id = str(job_id)
    logger.info("[%s] Scoring task started (revision %s)", job_id, revision)
    try:
        inp = store.load_scoring_input(job_id, expected_revision=revision)
        out = score_confirmed_rows(
            inp.rows, sex=inp.sex, age=inp.age, patient_id=inp.patient_id, job_id=job_id,
            explanation_mode=inp.explanation_mode, history_reader=store.history_reader,
            ocr_confidence=inp.ocr_confidence, ocr_engine="text" if inp.file_kind == "csv" else "paddle",
        )
        from app.pipeline import to_json_safe

        result = to_json_safe(out.response.model_dump())
        if str(result.get("status") or "").lower() != "completed":
            raise RuntimeError("scoring did not complete")      # retried; the final failure marks the job failed
        store.complete_scoring(job_id, result, expected_revision=revision)
        return _status_only(job_id, "completed")
    except InvalidTransition as exc:
        logger.info("[%s] scoring skipped: job is %s", job_id, exc.current)
        return _status_only(job_id, normalize(exc.current))
    except LookupError:
        logger.error("[%s] scoring skipped: not a report job with an extraction", job_id)
        return _status_only(job_id, "failed")
    except Exception as exc:
        logger.error("[%s] Scoring task failed: %s", job_id, type(exc).__name__)
        raise self.retry(exc=exc, countdown=_retry_delay(self.request.retries))


@celery_app.task(
    bind=True,
    base=PipelineTask,
    name="app.workers.pipeline_tasks.analyze_image_task",
    max_retries=3,
)
def analyze_image_task(
    self,
    file_path: str,
    image_type: str,
    patient_id: Optional[str],
    clinical_context: str = "",
):
    """Run image pipeline asynchronously."""
    job_id = self.request.id
    logger.info("[%s] Image task started: type=%s", job_id, image_type)
    try:
        from app.pipeline import run_image_pipeline, to_json_safe

        result = run_image_pipeline(
            image_path=file_path,
            image_type=image_type,
            patient_id=patient_id,
            job_id=job_id,
            clinical_context=clinical_context,
        )
        return to_json_safe(result.model_dump())
    except Exception as exc:
        logger.error("[%s] Image task failed: %s", job_id, exc)
        raise self.retry(exc=exc, countdown=_retry_delay(self.request.retries))


@celery_app.task(
    bind=True,
    base=PipelineTask,
    name="app.workers.pipeline_tasks.verify_claim_task",
    max_retries=3,
)
def verify_claim_task(self, claim_text: str, patient_id: Optional[str]):
    """Run claim verification pipeline asynchronously."""
    job_id = self.request.id
    logger.info("[%s] Claim task started", job_id)
    try:
        from app.pipeline import run_claim_pipeline, to_json_safe

        result = run_claim_pipeline(
            claim_text=claim_text,
            patient_id=patient_id,
            job_id=job_id,
        )
        return to_json_safe(result.model_dump())
    except Exception as exc:
        logger.error("[%s] Claim task failed: %s", job_id, exc)
        raise self.retry(exc=exc, countdown=_retry_delay(self.request.retries))
