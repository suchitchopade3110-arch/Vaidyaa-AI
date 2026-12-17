"""Static checks of the in-browser-Babel UI for the P2 review flow (plans/P2.md section 8; PRD FR-1.6, FR-1.7,
FR-7.2, S1). No browser: the live flow is tests/e2e_ui (T19). These pin the contracts a refactor could silently
break: an unknown job status never reads as Completed (F12), the review screen never shows a computed result before
confirm (S1), the data-testids the browser tests drive, the script load order and the accepted upload types.

The status helpers are plain JavaScript inside shared.jsx; when Node is installed they are executed (UI-ST-02),
otherwise that one test skips.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "ui"


def _read(name: str) -> str:
    return (UI / name).read_text(encoding="utf-8")


def _block(src: str, start: str) -> str:
    """The balanced-brace block that begins at ``start`` (a ``const X = {`` or ``function f(...) {`` line)."""
    i = src.index(start)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                end = k + 1
                if src[end:end + 1] == ";":
                    end += 1
                return src[i:end]
    raise AssertionError(f"unbalanced block after {start!r}")


def test_ui_st_01_normalize_job_status_never_defaults_to_completed():
    src = _read("shared.jsx")
    sig = re.search(r"function normalizeJobStatus\(raw, fallback = '([a-z_]*)'\)", src)
    assert sig and sig.group(1) == "pending"
    meta = _block(src, "const STATUS_META = {")
    for state, label in (("extracting", "Reading"), ("awaiting_review", "Needs review"), ("scoring", "Scoring"),
                         ("low_quality", "Low quality")):
        assert re.search(rf"\b{state}:\s*\{{\s*label: '{label}'", meta), state
    # awaiting_review carries an icon: its state is never told by colour alone
    assert re.search(r"awaiting_review:[^\n]*icon: '", meta)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ui_st_02_status_helpers_behave():
    src = _read("shared.jsx")
    code = "\n".join([
        _block(src, "const TONE = {"),
        _block(src, "const STATUS_META = {"),
        _block(src, "function normalizeJobStatus("),
        _block(src, "function resolveResultStatus("),
        """
        const out = {
          unknown: normalizeJobStatus('something_new'),
          empty: normalizeJobStatus(''),
          awaiting: normalizeJobStatus('awaiting_review'),
          extracting: normalizeJobStatus('EXTRACTING'),
          scoring: normalizeJobStatus('scoring'),
          success: normalizeJobStatus('SUCCESS'),
          failure: normalizeJobStatus('FAILURE'),
          queued: normalizeJobStatus('queued'),
          explicitFallback: normalizeJobStatus('', 'completed'),
          resultNoStatus: resolveResultStatus({}, undefined),
          resultUnknown: resolveResultStatus({}, 'something_new'),
          resultInnerFailed: resolveResultStatus({status: 'low_quality'}, 'SUCCESS'),
          resultAwaiting: resolveResultStatus({}, 'awaiting_review'),
        };
        process.stdout.write(JSON.stringify(out));
        """,
    ])
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=30).stdout)
    assert out == {
        "unknown": "pending", "empty": "pending", "awaiting": "awaiting_review", "extracting": "extracting",
        "scoring": "scoring", "success": "completed", "failure": "failed", "queued": "pending",
        "explicitFallback": "completed", "resultNoStatus": "completed", "resultUnknown": "pending",
        "resultInnerFailed": "failed", "resultAwaiting": "awaiting_review",
    }


def test_ui_st_03_review_screen_shows_no_computed_result_before_confirm():
    """S1: the review screen reads the extraction payload only; no computed flag, score, alert or summary."""
    src = _read("review-screen.jsx")
    code = re.sub(r"//[^\n]*", "", src)                 # comments may name what must not be shown
    for token in ("prelim_flag", "risk_score", "risk_label", "risk_level", "anomalies", "critical_alerts",
                  "explanation", "plain_language_summary", "shap"):
        assert token not in code, token
    assert not re.search(r"\.flag\b", code), "only the printed flag (printed_flag) may be shown"
    assert "/extraction" in code and "/analyze/report" not in code and "/result" not in code


def test_ui_st_04_review_screen_test_ids_and_controls():
    src = _read("review-screen.jsx")
    for tid in ("review-screen", "review-counter", "review-row-${", "review-confirm", "page-image", "bbox-${",
                "row-edit-value", "row-edit-unit", "row-save"):
        assert f'data-testid="{tid}"' in src or f"data-testid={{`{tid}" in src, tid
    # Confirm is a real disabled button with an explanation (FR-1.6)
    confirm = re.search(r'<Button[^>]*data-testid="review-confirm"[^>]*>', src, re.S).group(0)
    assert "disabled=" in confirm and 'aria-describedby="confirm-help"' in confirm and "title=" in confirm
    assert 'id="confirm-help"' in src
    # every native button states its type (none submits a form by accident)
    for tag in re.findall(r"<button\b[^>]*>", src, re.S):
        assert "type=" in tag, tag
    # keyboard contract (plans/P2.md 8.2)
    for key in ("'ArrowDown'", "'ArrowUp'", "'Enter'", "'Escape'", "'e'"):
        assert key in src, key
    assert 'role="grid"' in src and "aria-selected" in src
    assert src.count("window.ReviewScreen = ReviewScreen") == 1


def test_ui_st_05_shell_loads_review_screen_and_passes_resume_id():
    html = _read("VAIDYAAI.html")
    order = [m.group(1) for m in re.finditer(r'<script type="text/babel" src="([^"]+)"', html)]
    assert order.index("shared.jsx") < order.index("review-screen.jsx") < order.index("report-analyzer.jsx")
    assert "resumeJobId={nav.params.reviewJobId}" in html
    assert ":focus-visible" in html and "@container" in html


def test_ui_st_06_report_upload_accepts_p2_file_types():
    src = _read("report-analyzer.jsx")
    limits = re.search(r"const REPORT_FILE_LIMITS_MB = \{([^}]*)\}", src).group(1)
    assert dict(re.findall(r"'(\.[a-z]+)': (\d+)", limits)) == {
        ".pdf": "20", ".csv": "10", ".png": "10", ".jpg": "10", ".jpeg": "10"}
    assert "accept={REPORT_ACCEPT}" in src
    # the result is read only through the gated result route after the job completed
    assert "/analyze/report/report/result/" in src
    assert "ReviewScreen jobId={serverJobId}" in src


def test_ui_st_07_result_shows_provenance_and_critical_banner():
    src = _read("report-analyzer.jsx")
    for needle in ("'Source'", "source_page", "source_text", "review_status", "✎ edited", "ConfidenceDot",
                   'data-testid="critical-banner"', "critical_alerts"):
        assert needle in src, needle


def test_ui_st_08_dashboard_review_queue():
    src = _read("dashboard.jsx")
    assert "review_queue" in src and "review_queue_total" in src
    assert "onNavigate('report', { reviewJobId" in src
    assert "Awaiting review: {queueTotal}" in src
