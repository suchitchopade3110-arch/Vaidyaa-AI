"""Dispatch seam between the API and the report tasks (plans/P2.md sections 2.2 and 3.5).

Routes never call ``apply_async`` themselves for report jobs; they call ``dispatch_extraction`` (after the upload
transaction committed) and ``dispatch_scoring`` (after the confirm transaction committed). Both pass ids only: the
file path, demographics and rows stay in the database, and the broker message carries no clinical value.

Tests run the tasks inline through the same seam with ``inline()`` (eager, no broker), and spy on the seam to see
what the database held at the moment of dispatch. A dispatch that raises means the task was NOT enqueued; the
caller undoes its transition (upload: ``queued -> failed``; confirm: ``scoring -> awaiting_review``).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

logger = logging.getLogger(__name__)

EXTRACTION_TASK = "app.workers.pipeline_tasks.analyze_report_task"
SCORING_TASK = "app.workers.pipeline_tasks.score_report_task"
REPORTS_QUEUE = "reports"

_inline = False


def scoring_task_id(job_id: str, revision: int) -> str:
    """One Celery id per confirmation: a reopen bumps the revision, so a later confirm never reuses an id."""
    return f"{job_id}:score:{int(revision)}"


@contextmanager
def inline() -> Iterator[None]:
    """Run dispatched report tasks eagerly in this process (unit tests). A task failure is not raised to the
    dispatcher, exactly as with a broker; its effect is whatever the task wrote through the store."""
    global _inline
    previous, _inline = _inline, True
    try:
        yield
    finally:
        _inline = previous


def is_inline() -> bool:
    return _inline


def _send(task, args: list, task_id: str) -> str:
    if _inline:
        task.apply(args=args, task_id=task_id, throw=False)
        return task_id
    return task.apply_async(args=args, task_id=task_id, queue=REPORTS_QUEUE).id


def dispatch_extraction(job_id: str, report_type: str = "lab") -> str:
    """Enqueue the extraction task for ``job_id`` (task id = job id). Call only after the job row is committed."""
    from app.workers.pipeline_tasks import analyze_report_task

    logger.info("[%s] dispatch extraction", job_id)
    return _send(analyze_report_task, [str(job_id), report_type], str(job_id))


def dispatch_scoring(job_id: str, revision: int) -> str:
    """Enqueue the scoring task for the confirmation at ``revision``. Call only after the confirm committed."""
    from app.workers.pipeline_tasks import score_report_task

    logger.info("[%s] dispatch scoring (revision %s)", job_id, revision)
    return _send(score_report_task, [str(job_id), int(revision)], scoring_task_id(job_id, revision))
