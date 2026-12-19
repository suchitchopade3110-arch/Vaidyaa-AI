"""Playwright fixtures for the live review-flow stack (AC-1.8; plans/P2.md section 8.7).

What the run needs, and what happens without it (skip, or fail when `REQUIRE_E2E_UI=1`):
- the `playwright` Python package (`pip install -r requirements-e2e.txt`; never `playwright install`);
- a system Chrome: `E2E_CHROME_PATH`, else `google-chrome` on PATH;
- the live stack at `E2E_BASE_URL` (default `http://127.0.0.1:8000`, the `scripts/dev_up.sh` stack) serving the
  API and `/ui/VAIDYAAI.html`;
- React, ReactDOM and Babel from integrity-pinned npm tarballs (`vendor.py`). A tarball that fails its pinned
  sha512 always fails the run, whatever `REQUIRE_E2E_UI` says.

The browser reaches nothing but the stack: the three unpkg URLs are answered from the vendored files, Google Fonts
are aborted, and any other request (or WebSocket) to another origin is aborted and recorded; a test that recorded
one fails (privacy, plans/P2.md section 8.7).
"""

from __future__ import annotations

import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
import pytest

from tests.e2e_ui import vendor

REQUIRE = os.environ.get("REQUIRE_E2E_UI") == "1"
BASE_URL = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
UI_URL = f"{BASE_URL}/ui/VAIDYAAI.html"
FONT_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}
NO_EGRESS_PROXY = "http://127.0.0.1:9"     # the discard port: nothing listens, so a proxied connection fails here
PASSWORD = "Fictional-pass-123"      # throwaway accounts on a dev stack; no real user or patient data

# Upper bounds on the stack's asynchronous work. Reading a one-page PDF takes about 7 s on the dev stack, and
# scoring about as long; CI runners are slower and the first job warms the OCR and RAG models.
EXTRACT_TIMEOUT_S = float(os.environ.get("E2E_EXTRACT_TIMEOUT", "180"))
SCORE_TIMEOUT_S = float(os.environ.get("E2E_SCORE_TIMEOUT", "240"))


def unavailable(reason: str):
    """Skip a missing prerequisite, or fail it when REQUIRE_E2E_UI=1 (the gate run must not pass by skipping)."""
    if REQUIRE:
        pytest.fail(f"REQUIRE_E2E_UI=1 but {reason}", pytrace=False)
    pytest.skip(reason)


# ── prerequisites ───────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="session")
def sync_api():
    try:
        from playwright import sync_api
    except ImportError:
        unavailable("the playwright package is not installed (pip install -r requirements-e2e.txt)")
    return sync_api


@pytest.fixture(scope="session")
def chrome_path() -> str:
    path = os.environ.get("E2E_CHROME_PATH") or shutil.which("google-chrome")
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        unavailable("no system Chrome (set E2E_CHROME_PATH or put google-chrome on PATH)")
    return path


@pytest.fixture(scope="session")
def live_stack() -> str:
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            health = client.get(f"{BASE_URL}/health")
            page = client.get(UI_URL)
    except httpx.HTTPError as exc:
        unavailable(f"the stack at {BASE_URL} is not reachable ({type(exc).__name__})")
    if health.status_code != 200 or page.status_code != 200:
        unavailable(f"the stack at {BASE_URL} is not serving the API and the UI "
                    f"(/health {health.status_code}, /ui/VAIDYAAI.html {page.status_code})")
    return BASE_URL


@pytest.fixture(scope="session")
def vendored_scripts() -> dict[str, str]:
    try:
        files = vendor.ensure_vendored()
    except vendor.VendorUnavailable as exc:
        unavailable(f"the pinned browser scripts could not be fetched ({exc})")
    except vendor.IntegrityError as exc:
        pytest.fail(f"vendored browser script failed its pinned integrity check: {exc}", pytrace=False)
    return {url: str(path) for url, path in files.items()}


@pytest.fixture(scope="session")
def browser(sync_api, chrome_path, live_stack, vendored_scripts):
    playwright = sync_api.sync_playwright().start()
    try:
        # Page requests are routed in-process before they reach the network (new_ui_session). Chrome's own
        # background traffic (component and GCM check-ins) is not; a dead-end proxy that only the stack's host
        # bypasses keeps it on this machine too.
        stack_host = urlsplit(BASE_URL).hostname or "127.0.0.1"
        chrome = playwright.chromium.launch(
            executable_path=chrome_path, headless=True,
            proxy={"server": NO_EGRESS_PROXY, "bypass": f"{stack_host},127.0.0.1,localhost"})
    except Exception as exc:  # the launch error names the binary and the reason
        playwright.stop()
        unavailable(f"Chrome at {chrome_path} did not start: {str(exc).splitlines()[0]}")
    sync_api.expect.set_options(timeout=20_000)
    yield chrome
    chrome.close()
    playwright.stop()


# ── browser sessions that can reach only the stack ───────────────────────────────────────────────────────────


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    return scheme, parts.netloc


@dataclass
class UiSession:
    page: object
    context: object
    external: list[str] = field(default_factory=list)      # aborted requests to any other origin
    page_errors: list[str] = field(default_factory=list)   # uncaught exceptions in the page
    console_errors: list[str] = field(default_factory=list)  # kept for failure messages only

    def assert_clean(self) -> None:
        assert not self.external, f"the page requested non-local URLs (privacy): {self.external}"
        assert not self.page_errors, f"uncaught errors in the page: {self.page_errors}"


def new_ui_session(browser, vendored_scripts: dict[str, str], width: int = 1280, height: int = 900) -> UiSession:
    """A fresh browser context (no storage shared with any other) whose only reachable origin is the stack."""
    local = _origin(BASE_URL)
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
    page = context.new_page()
    session = UiSession(page=page, context=context)

    def route(r):
        url = r.request.url
        if url in vendored_scripts:
            return r.fulfill(path=vendored_scripts[url], content_type="application/javascript; charset=utf-8")
        if urlsplit(url).scheme in ("data", "blob") or _origin(url) == local:
            return r.continue_()
        if urlsplit(url).hostname not in FONT_HOSTS:
            session.external.append(url)
        return r.abort("blockedbyclient")

    def on_websocket(ws):
        if _origin(ws.url) != local:
            session.external.append(ws.url)

    context.route("**/*", route)
    page.on("websocket", on_websocket)
    page.on("pageerror", lambda exc: session.page_errors.append(str(exc)))
    page.on("console", lambda m: session.console_errors.append(m.text) if m.type == "error" else None)
    return session


@pytest.fixture
def open_ui(browser, vendored_scripts):
    """open_ui(width=1280, height=900) -> UiSession on a fresh context (no shared storage between tests)."""
    sessions: list[UiSession] = []

    def _open(width: int = 1280, height: int = 900) -> UiSession:
        session = new_ui_session(browser, vendored_scripts, width, height)
        sessions.append(session)
        return session

    yield _open
    for session in sessions:
        session.context.close()
    leaked = [url for session in sessions for url in session.external]
    if leaked:
        pytest.fail(f"the page requested non-local URLs (privacy): {leaked}", pytrace=False)


# ── the API, for setting up state the test is not about ──────────────────────────────────────────────────────


class StackApi:
    """Plain HTTP calls to the stack (bypassing any proxy): accounts, uploads, polling and confirm."""

    def __init__(self, base_url: str):
        self.client = httpx.Client(base_url=base_url, timeout=60, trust_env=False)

    def close(self) -> None:
        self.client.close()

    def new_user(self, prefix: str = "e2eui") -> dict:
        username = f"{prefix}{uuid.uuid4().hex[:12]}"
        r = self.client.post("/auth/register", json={"username": username, "password": PASSWORD})
        assert r.status_code == 201, (r.status_code, r.text[:200])
        return {"username": username, "password": PASSWORD, "token": self.login(username, PASSWORD)}

    def login(self, username: str, password: str) -> str:
        r = self.client.post("/auth/login", json={"username": username, "password": password})
        assert r.status_code == 200, (r.status_code, r.text[:200])
        return r.json()["access_token"]

    def _h(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def upload_pdf(self, token: str, pdf: bytes, *, sex: str, age: int, name: str = "fictional-lab.pdf") -> str:
        r = self.client.post("/api/v1/analyze/report/lab", headers=self._h(token),
                             files={"file": (name, pdf, "application/pdf")}, data={"gender": sex, "age": str(age)})
        assert r.status_code == 202, (r.status_code, r.text[:200])
        return r.json()["job_id"]

    def wait_status(self, token: str, job_id: str, want: set[str], timeout_s: float) -> dict:
        deadline = time.monotonic() + timeout_s
        while True:
            body = self.client.get(f"/api/v1/jobs/{job_id}", headers=self._h(token)).json()
            if body.get("status") in want:
                return body
            assert body.get("status") not in {"failed", "low_quality"}, body.get("status")
            assert time.monotonic() < deadline, f"job {job_id} still {body.get('status')} after {timeout_s} s"
            time.sleep(0.5)

    def extraction(self, token: str, job_id: str) -> dict:
        r = self.client.get(f"/api/v1/jobs/{job_id}/extraction", headers=self._h(token))
        assert r.status_code == 200, (r.status_code, r.text[:200])
        return r.json()

    def confirm(self, token: str, job_id: str) -> None:
        revision = self.extraction(token, job_id)["revision"]
        r = self.client.post(f"/api/v1/jobs/{job_id}/extraction/confirm", headers=self._h(token),
                             json={"revision": revision})
        assert r.status_code == 202, (r.status_code, r.text[:200])


@pytest.fixture(scope="session")
def stack_api(live_stack):
    api = StackApi(live_stack)
    yield api
    api.close()


# ── UI steps shared by the tests ─────────────────────────────────────────────────────────────────────────────


def login_ui(page, username: str, password: str, *, register: bool = False) -> None:
    """Sign in (or create the account first) through LoginScreen, then wait for the dashboard."""
    page.goto(UI_URL)
    if register:
        page.get_by_role("button", name="Create account", exact=True).click()
    page.locator("#vaidya-username").fill(username)
    page.locator("#vaidya-password").fill(password)
    if register:
        page.locator("#vaidya-confirm").fill(password)
    page.locator("form").get_by_role("button", name=re.compile(r"^(Sign in|Create account)$")).click()
    page.get_by_role("heading", name="Dashboard", level=1).wait_for(timeout=30_000)


def lab_pdf(lines: list[str]) -> bytes:
    """A fictional one-page native-text lab report, one result per line (the `_text_pdf` pattern of
    tests/test_clinical_safety.py)."""
    import io

    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i, line in enumerate(lines):
        c.drawString(60, 780 - 16 * i, line)
    c.save()
    return buf.getvalue()
