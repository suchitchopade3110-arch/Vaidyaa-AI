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


def test_ui_st_09_a_refused_row_action_shows_the_servers_field_message():
    """P2 review F5: a 422 whose code maps to a form field (UNIT_REQUIRED for a TLC whose unit the extractor did not
    flag) came back as ``{fieldErrors}``, which the row actions ignored, so Accept failed silently. Every status action
    now hands its refusal to ``showRefusal``, which opens the form on that field with the server's message (the T18
    "Accept opens the form with the server message" behaviour) and keeps focus there."""
    src = _read("review-screen.jsx")
    on_action = _block(src, "const onAction = async (action, row) => {")
    # each of the three PATCH status actions (accept, delete/dismiss, restore/unaccept) surfaces its refusal
    assert on_action.count("await patchRow(row, { status:") == 3
    assert on_action.count("else formOpened = showRefusal(row, out);") == 3
    # the row's re-focus after an action must not pull focus out of the form that was just opened
    assert "!['edit', 'convert'].includes(action) && !formOpened" in on_action
    show = _block(src, "const showRefusal = (row, out) => {")
    assert "openEditor(view.editor, row, view.errors)" in show and "setRowMessage(row.row_id, view.message)" in show
    # a 422 with a mapped code is what handleWriteError turns into fieldErrors (the input of refusedActionView)
    handler = _block(src, "const handleWriteError = async (r, rowId) => {")
    assert "if (field) return { fieldErrors: { [field]: r.message } };" in handler


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ui_st_10_refused_action_view_behaves():
    src = _read("review-screen.jsx")
    code = "\n".join([
        _block(src, "function refusedActionView("),
        """
        const msg = 'Enter the unit for this result.';
        const pending = { row_id: 'r1', kind: 'row', status: 'pending' };
        const out = {
          ok: refusedActionView(pending, { ok: true, body: {} }),
          formError: refusedActionView(pending, { formError: 'Row changed elsewhere.' }),
          empty: refusedActionView(pending, { fieldErrors: {} }),
          pending: refusedActionView(pending, { fieldErrors: { unit_raw: msg } }),
          accepted: refusedActionView({ ...pending, status: 'accepted' }, { fieldErrors: { unit_raw: msg } }),
          unread: refusedActionView({ ...pending, kind: 'unread_line' }, { fieldErrors: { specimen: 'Choose one.' } }),
          deleted: refusedActionView({ ...pending, status: 'deleted' }, { fieldErrors: { unit_raw: msg } }),
        };
        process.stdout.write(JSON.stringify(out));
        """,
    ])
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=30).stdout)
    msg = "Enter the unit for this result."
    assert out == {
        "ok": None, "formError": None, "empty": None,
        "pending": {"editor": "edit", "errors": {"unit_raw": msg}},
        "accepted": {"editor": "edit", "errors": {"unit_raw": msg}},
        "unread": {"editor": "convert", "errors": {"specimen": "Choose one."}},
        "deleted": {"message": msg},
    }


# ── the patient-facing QR preview page (P2 review F1: markup sinks beyond the PDF) ──────────────────────────────

PREVIEW_SAFE_INTERPOLATIONS = {
    "urgency",                              # one of URGENCY_CLASSES, never the server's string
    "urgency.replace('_', ' ')",
    "confidence",                           # a finite number clamped to 0-100
    "finding.abnormal ? '▲' : '✓'",
    "findings",                             # the joined output of findingHtml (escaped there)
}


def test_ui_st_11_qr_preview_page_builds_html_only_from_escaped_values():
    src = _read("report-preview.html")
    # innerHTML is assigned only from the page's own builders
    assigned = re.findall(r"\.innerHTML\s*=\s*([^;]+);", src)
    assert sorted(a.strip() for a in assigned) == ["errorHtml(message)", "previewHtml(data)"], assigned
    assert "insertAdjacentHTML" not in src and "outerHTML" not in src and "document.write" not in src
    for fn in ("function errorHtml(", "function findingHtml(", "function previewHtml("):
        body = _block(src, fn)
        for expr in re.findall(r"\$\{([^}]*)\}", body):
            expr = expr.strip()
            assert expr.startswith("esc(") or expr in PREVIEW_SAFE_INTERPOLATIONS, (fn, expr)
    assert re.search(r"const URGENCY_CLASSES = \['routine', 'follow_up', 'urgent'\];", src)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ui_st_12_qr_preview_page_renders_hostile_report_text_inertly():
    src = _read("report-preview.html")
    hostile = {
        "patient_name": "<img src=x onerror=alert(1)>",
        "report_type": "lab<script>alert(2)</script>",
        "report_date": "not a date <b>",
        "urgency_flag": 'urgent" onmouseover="alert(3)',
        "confidence": "50<svg>",
        "disclaimer": "<a href='https://x.invalid'>Consult</a>",
        "expires_at": "<i>soon",
        "key_findings": [{"name": "Na<K ratio", "value": "<b>32", "unit": "&amp;", "abnormal": True,
                          "reference_range": "</div><script>alert(4)</script>"}],
    }
    code = "\n".join([
        _block(src, "function formatDate("),
        _block(src, "function esc("),
        re.search(r"const URGENCY_CLASSES = [^\n]*", src).group(0),
        _block(src, "function errorHtml("),
        _block(src, "function findingHtml("),
        _block(src, "function previewHtml("),
        f"const data = {json.dumps(hostile)};",
        "process.stdout.write(JSON.stringify({html: previewHtml(data), err: errorHtml('<img src=y onerror=alert(5)>')}));",
    ])
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=30).stdout)
    html, err = out["html"], out["err"]
    for tag in ("<img", "<script", "<svg", "<a ", "<b>", "<i>", "onmouseover="):
        assert tag not in html and tag not in err, tag
    for literal in ("&lt;img src=x onerror=alert(1)&gt;", "LAB&lt;SCRIPT&gt;ALERT(2)&lt;/SCRIPT&gt;",
                    "Na&lt;K ratio", "&lt;b&gt;32", "&amp;amp;", "&lt;/div&gt;&lt;script&gt;alert(4)&lt;/script&gt;",
                    "&lt;a href=&#39;https://x.invalid&#39;&gt;Consult&lt;/a&gt;", "&lt;i&gt;soon"):
        assert literal in html, literal
    assert '<span class="badge routine">routine</span>' in html          # an unknown urgency falls back
    assert "<strong>0%</strong>" in html and "width:0%" in html          # a non-numeric confidence is 0
    assert "&lt;img src=y onerror=alert(5)&gt;" in err
