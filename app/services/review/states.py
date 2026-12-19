"""Report job states, allowed transitions and progress values (FR-1.1; plans/P2.md section 3.5).

The database (``async_jobs.status``) is the source of truth for report jobs, never Celery (P2 decision 1). Every
transition below is applied by ``app.services.review.store`` as a compare-and-set under the job's row lock;
anything not listed is refused with ``InvalidTransition`` (409 at the API).

| From                  | To                | Actor                                   |
|-----------------------|-------------------|-----------------------------------------|
| (new)                 | queued            | upload route                            |
| queued                | failed            | upload route (dispatch raised)          |
| queued, extracting    | extracting        | extraction task start (idempotent)      |
| extracting            | awaiting_review   | extraction task (with the row inserts)  |
| queued, extracting    | failed            | extraction task                         |
| awaiting_review       | scoring           | confirm                                 |
| scoring               | awaiting_review   | confirm (dispatch raised)               |
| scoring               | completed         | scoring task (with the ``reports`` row) |
| scoring               | failed            | scoring task (retries exhausted)        |
| completed             | awaiting_review   | reopen (no sign-off)                    |
| failed                | awaiting_review   | reopen (confirmation stamp set)         |
| queued, extracting,   | failed            | cancel route (P2 review F4); the stamp  |
| awaiting_review,      |                   | is cleared, so a cancelled job can never|
| scoring               |                   | be reopened or scored                   |
| extracting, scoring   | failed            | stale-job sweep (``fail_stale_jobs``)   |

``low_quality`` is kept for image jobs and is never produced by report jobs.
"""

from __future__ import annotations

QUEUED = "queued"
EXTRACTING = "extracting"
AWAITING_REVIEW = "awaiting_review"
SCORING = "scoring"
COMPLETED = "completed"
FAILED = "failed"
LOW_QUALITY = "low_quality"

REPORT_STATES = (QUEUED, EXTRACTING, AWAITING_REVIEW, SCORING, COMPLETED, FAILED, LOW_QUALITY)

# A job in one of these has no confirmed result yet: every result read answers EXTRACTION_NOT_CONFIRMED.
PRE_CONFIRM_STATES = (QUEUED, EXTRACTING, AWAITING_REVIEW, SCORING)
TERMINAL_STATES = (COMPLETED, FAILED, LOW_QUALITY)
# The WebSocket sends its last message and closes in these: the client has something to act on.
WS_FINAL_STATES = (AWAITING_REVIEW, COMPLETED, FAILED, LOW_QUALITY)

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    QUEUED: frozenset({EXTRACTING, FAILED}),
    EXTRACTING: frozenset({EXTRACTING, AWAITING_REVIEW, FAILED}),
    AWAITING_REVIEW: frozenset({SCORING, FAILED}),
    SCORING: frozenset({AWAITING_REVIEW, COMPLETED, FAILED}),
    COMPLETED: frozenset({AWAITING_REVIEW}),
    FAILED: frozenset({AWAITING_REVIEW}),
    LOW_QUALITY: frozenset(),
}

PROGRESS: dict[str, float] = {
    QUEUED: 0.0,
    EXTRACTING: 0.25,
    AWAITING_REVIEW: 0.5,
    SCORING: 0.75,
    COMPLETED: 1.0,
    FAILED: 1.0,
    LOW_QUALITY: 1.0,
}

# Short, non-clinical progress labels (WebSocket ``step``).
STEPS: dict[str, str] = {
    QUEUED: "Queued",
    EXTRACTING: "Reading the report",
    AWAITING_REVIEW: "Waiting for review",
    SCORING: "Scoring the confirmed results",
    COMPLETED: "Done",
    FAILED: "Failed",
    LOW_QUALITY: "Failed",
}


class InvalidTransition(Exception):
    """A report job state change the state machine does not allow (or whose compare-and-set lost a race)."""

    def __init__(self, current: str | None, target: str):
        super().__init__(f"report job cannot go from {current!r} to {target!r}")
        self.current = current
        self.target = target


def normalize(status: str | None) -> str:
    """The stored status as a state name; a missing value is ``queued`` (never ``completed``)."""
    s = (status or "").strip().lower()
    return s or QUEUED


def is_allowed(current: str | None, target: str) -> bool:
    return target in ALLOWED_TRANSITIONS.get(normalize(current), frozenset())


def check_transition(current: str | None, target: str) -> None:
    if not is_allowed(current, target):
        raise InvalidTransition(normalize(current), target)


def progress(status: str | None) -> float:
    return PROGRESS.get(normalize(status), 0.0)


def step(status: str | None) -> str:
    return STEPS.get(normalize(status), "")
