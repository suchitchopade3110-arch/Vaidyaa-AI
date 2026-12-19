"""ASGI entry point for tests/test_signoff_concurrency.py: the real application with the broker send of report
tasks disabled, so a confirm that wins its race stays in ``scoring`` instead of enqueueing work on a shared broker.
Everything else (routes, row locks, constraints, the database) is the product's own."""

from app.main import app  # noqa: F401  (re-exported for uvicorn)
from app.workers import dispatch

dispatch._send = lambda task, args, task_id: task_id
