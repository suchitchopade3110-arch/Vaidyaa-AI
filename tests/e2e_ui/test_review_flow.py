"""End-to-end review flow in a real browser (AC-1.8; UI-01 to UI-06; plans/P2.md section 12.4).

Every report here is fictional and built in the test with reportlab. Expectations are hand-derived from the
reference values of plans/P2.md section 12 (adult male, 45), never read from the product:

- "N1 without platelets": haemoglobin 14.2 g/dL (13.0-17.0), sodium 139 mmol/L (135-145), potassium 4.2 mmol/L
  (3.5-5.1), creatinine 0.9 mg/dL (0.7-1.3), fasting glucose 92 mg/dL (70-100), and a leucocyte count 7.2 printed
  without a unit (4.0-11.0). Six rows; only the leucocyte count needs review (a count without a unit cannot be read,
  S6), so the counter reads "1 of 6". Needs-review rows are listed first, then document order (plan 8.2), so the
  list is TLC, Hb, Na, K, creatinine, glucose.
- The leucocyte count with the unit x10^3/uL is 7.2 x10^3/uL: inside 4.0-11.0, normal.
- Potassium edited from 4.2 to 6.9 mmol/L: above Table C's 6.0-6.5 guard band, so critical under every policy. It
  is the only critical value: every other result lies inside its reference range.

UI-01 to UI-04 are one clinician's session (AC-1.8: upload -> review -> edit one value -> confirm -> result shows
the edited value -> sign-off -> QR renders), one test per step, in order; a step whose predecessor failed fails too.
UI-05 and UI-06 use their own accounts.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

import pytest

from tests.e2e_ui.conftest import (
    BASE_URL,
    EXTRACT_TIMEOUT_S,
    PASSWORD,
    SCORE_TIMEOUT_S,
    UI_URL,
    UiSession,
    lab_pdf,
    login_ui,
    new_ui_session,
)

pytestmark = pytest.mark.e2e_ui

N1_NO_PLATELETS = [
    "HAEMATOLOGY", "Haemoglobin 14.2 g/dL 13.0 - 17.0", "BIOCHEMISTRY", "Serum Sodium 139 mmol/L 135 - 145",
    "Serum Potassium 4.2 mmol/L 3.5 - 5.1", "Serum Creatinine 0.9 mg/dL 0.7 - 1.3",
    "Glucose Fasting 92 mg/dL 70 - 100", "Total Leucocyte Count 7.2 4.0 - 11.0",
]
# The same report without the leucocyte line: nothing needs review, so it can be confirmed as read.
N1_CERTAIN = [line for line in N1_NO_PLATELETS if not line.startswith("Total Leucocyte")]
REVIEW_ORDER = ["Total Leucocyte Count", "Haemoglobin", "Serum Sodium", "Serum Potassium", "Serum Creatinine",
                "Glucose Fasting"]
ACTION_TESTID = re.compile(r"^(row-(accept|edit|delete|restore|unaccept|convert|dismiss)-\d+|review-confirm|"
                           r"review-add-row|bbox-\d+|review-job-.+)$")


def _expect():
    from playwright.sync_api import expect

    return expect


# ── page helpers ─────────────────────────────────────────────────────────────────────────────────────────────


def review_rows(page):
    return page.locator("[role=row][data-row-id]")


def review_row(page, name: str):
    return review_rows(page).filter(has=page.locator(".rv-c-name", has_text=name))


def row_index(row) -> str:
    return row.get_attribute("data-testid").removeprefix("review-row-")


def upload_via_ui(page, lines: list[str]) -> str:
    """Report Analyzer -> Lab Panel -> file, male, 45 -> Analyze; returns the job id the server answered."""
    expect = _expect()
    page.locator("nav").get_by_role("button", name="Report Analyzer", exact=True).click()
    lab = page.get_by_role("button", name="Lab Panel", exact=True)
    lab.click()
    expect(lab).to_have_attribute("aria-pressed", "true")
    page.locator("input[type=file]").set_input_files(
        {"name": "fictional-lab-report.pdf", "mimeType": "application/pdf", "buffer": lab_pdf(lines)})
    page.get_by_role("button", name="Male", exact=True).click()
    page.locator("#report-patient-age").fill("45")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/v1/analyze/report/lab")) as up:
        page.get_by_role("button", name="Analyze Report").click()
    assert up.value.status == 202, up.value.status
    return up.value.json()["job_id"]


def tab_to_first_row(page):
    """Press Tab until a list row has focus (the list has one tab stop: the selected or first row)."""
    for _ in range(40):
        page.keyboard.press("Tab")
        if page.evaluate("() => document.activeElement && document.activeElement.getAttribute('role')") == "row":
            return
    pytest.fail("Tab never reached the list of extracted results")


def assert_focus_in_form(page) -> None:
    assert page.evaluate("() => !!(document.activeElement && document.activeElement.closest('form'))"), \
        "the edit form did not take keyboard focus"


def assert_no_horizontal_scroll(page, where: str) -> None:
    widths = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert widths[0] <= widths[1], f"{where}: the page scrolls sideways (scrollWidth {widths[0]} > {widths[1]})"


def assert_controls_labelled(scope, where: str) -> None:
    unlabelled = scope.evaluate("""root => [...root.querySelectorAll('input, select, textarea')]
        .filter(el => el.type !== 'hidden' && el.getAttribute('aria-hidden') !== 'true')
        .filter(el => {
          const named = [...(el.labels || [])].some(l => l.textContent.trim())
            || (el.getAttribute('aria-label') || '').trim()
            || (el.getAttribute('aria-labelledby') || '').split(/\\s+/).some(id => {
                 const t = id && document.getElementById(id); return t && t.textContent.trim(); });
          return !named;
        })
        .map(el => el.outerHTML.slice(0, 120))""")
    assert not unlabelled, f"{where}: controls without a label: {unlabelled}"


def assert_actions_are_buttons(page, *, at_least: int) -> None:
    found = page.evaluate("""re => [...document.querySelectorAll('[data-testid]')]
        .filter(el => new RegExp(re).test(el.dataset.testid)).map(el => [el.dataset.testid, el.tagName])""",
                          ACTION_TESTID.pattern)
    assert len(found) >= at_least, found
    not_buttons = [t for t, tag in found if tag != "BUTTON"]
    assert not not_buttons, f"actions that are not <button>: {not_buttons}"


# ── UI-01 to UI-04: one clinician, one report (AC-1.8) ──────────────────────────────────────────────────────────


@dataclass
class Flow:
    ui: UiSession
    username: str
    job_id: str = ""
    k_index: str = ""
    passed: set[str] = field(default_factory=set)

    def after(self, step: str) -> None:
        if step not in self.passed:
            pytest.fail(f"{step} did not pass; this step continues the same session", pytrace=False)


@pytest.fixture(scope="module")
def flow(browser, vendored_scripts, live_stack):
    ui = new_ui_session(browser, vendored_scripts, 1280, 900)
    yield Flow(ui=ui, username=f"e2eflow{uuid.uuid4().hex[:12]}")
    ui.context.close()
    ui.assert_clean()


def test_ui_01_upload_shows_review_screen(flow):
    """UI-01: register and log in through LoginScreen; upload N1 without platelets; the Review screen appears."""
    expect = _expect()
    page = flow.ui.page
    login_ui(page, flow.username, PASSWORD, register=True)
    flow.job_id = upload_via_ui(page, N1_NO_PLATELETS)

    counter = page.get_by_test_id("review-counter")
    expect(counter).to_contain_text("1 of 6 need review", timeout=EXTRACT_TIMEOUT_S * 1000)
    expect(page.get_by_role("heading", name="Review the extracted results")).to_be_visible()
    expect(page.get_by_test_id("review-screen")).to_contain_text("Male, 45 years")
    expect(review_rows(page)).to_have_count(6)
    tlc = review_row(page, "Total Leucocyte Count")
    expect(tlc.locator(".rv-c-unit")).to_contain_text("missing")

    confirm = page.get_by_test_id("review-confirm")
    expect(confirm).to_be_disabled()
    assert confirm.get_attribute("disabled") is not None
    assert confirm.get_attribute("aria-describedby") == "confirm-help"
    helper = page.locator("#confirm-help")
    expect(helper).to_be_visible()
    expect(helper).to_contain_text("Review the highlighted row to enable Confirm")
    flow.ui.assert_clean()
    flow.passed.add("UI-01")


def test_ui_02_keyboard_review_and_edits(flow):
    """UI-02: Tab into the list (TLC first), E, unit, Enter -> 0 of 6; arrow down to K, E, 6.9, Enter -> Edited."""
    flow.after("UI-01")
    expect = _expect()
    page = flow.ui.page

    # The review screen moves focus to its heading on load; one tab stop leads into the list.
    assert page.evaluate("() => document.activeElement.textContent") == "Review the extracted results"
    tab_to_first_row(page)
    tlc = review_row(page, "Total Leucocyte Count")
    expect(tlc).to_be_focused()
    expect(tlc).to_have_attribute("aria-selected", "true")

    page.keyboard.press("e")
    unit = page.get_by_test_id("row-edit-unit")
    expect(unit).to_be_visible()
    assert_focus_in_form(page)
    unit.fill("x10^3/uL")
    unit.press("Enter")
    counter = page.get_by_test_id("review-counter")
    expect(counter).to_contain_text("0 of 6 need review")
    expect(tlc.locator(".rv-c-status")).to_contain_text("Edited")
    expect(page.get_by_test_id("row-edit-unit")).to_have_count(0)
    expect(tlc).to_be_focused()            # focus returns to the row after Save

    # Arrow keys walk the list in its review order.
    for name in REVIEW_ORDER[1:4]:
        page.keyboard.press("ArrowDown")
        row = review_row(page, name)
        expect(row).to_be_focused()
        expect(row).to_have_attribute("aria-selected", "true")
    expect(tlc).to_have_attribute("aria-selected", "false")

    k = review_row(page, "Serum Potassium")
    flow.k_index = row_index(k)
    hb_index = row_index(review_row(page, "Haemoglobin"))
    # Selecting a row highlights its box on the page image (solid, labelled with the row's name).
    expect(page.get_by_test_id("page-image")).to_be_visible()
    k_box = page.get_by_test_id(f"bbox-{flow.k_index}")
    expect(k_box).to_be_visible()
    expect(k_box).to_contain_text("Serum Potassium")
    assert k_box.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    expect(page.get_by_test_id(f"bbox-{hb_index}")).to_have_text("")

    page.keyboard.press("e")
    value = page.get_by_test_id("row-edit-value")
    expect(value).to_have_value("4.2")
    assert_focus_in_form(page)
    value.fill("6.9")
    value.press("Enter")
    expect(k.locator(".rv-c-status")).to_contain_text("Edited")
    expect(k.locator(".rv-c-value")).to_contain_text("6.9")
    expect(counter).to_contain_text("0 of 6 need review")
    expect(k_box).to_contain_text("Serum Potassium")

    confirm = page.get_by_test_id("review-confirm")
    expect(confirm).to_be_enabled()
    expect(confirm).to_have_text("Confirm 6 results")
    expect(page.locator("#confirm-help")).to_contain_text("Ready to confirm 6 results")
    flow.ui.assert_clean()
    flow.passed.add("UI-02")


def test_ui_03_confirm_shows_the_edited_value(flow):
    """UI-03: Confirm -> result: critical banner names potassium; K shows 6.9, CRITICAL HIGH, edited, p. 1."""
    flow.after("UI-02")
    expect = _expect()
    page = flow.ui.page
    with page.expect_response(lambda r: r.request.method == "POST"
                              and r.url.endswith(f"/jobs/{flow.job_id}/extraction/confirm")) as confirmed:
        page.get_by_test_id("review-confirm").click()
    assert confirmed.value.status == 202, confirmed.value.status

    banner = page.get_by_test_id("critical-banner")
    expect(banner).to_be_visible(timeout=SCORE_TIMEOUT_S * 1000)
    expect(banner).to_contain_text("Potassium")
    expect(banner).to_contain_text("critically high")
    expect(banner.locator("li")).to_have_count(1)          # nothing else in the report is critical

    rows = page.locator('[data-testid^="lab-row-"]')
    expect(rows).to_have_count(6)
    k = rows.filter(has_text="Potassium")
    expect(k).to_have_count(1)
    cells = k.locator("td")
    expect(cells.nth(1)).to_contain_text("6.9")
    assert "4.2" not in cells.nth(1).inner_text()
    expect(cells.nth(3)).to_contain_text("▲▲ CRITICAL HIGH")
    expect(k.get_by_test_id("lab-edited")).to_have_text("✎ edited")
    assert k.get_by_test_id("lab-source").evaluate("el => el.childNodes[0].textContent.trim()") == "p. 1"

    # Only the two rows the clinician changed are marked edited; every other result is inside its range.
    expect(page.get_by_test_id("lab-edited")).to_have_count(2)
    expect(rows.filter(has_text="Leucocyte").get_by_test_id("lab-edited")).to_have_count(1)
    for i in range(6):
        row = rows.nth(i)
        if "Potassium" in row.inner_text():
            continue
        flag = row.locator("td").nth(3).inner_text()
        assert "NORMAL" in flag and "CRITICAL" not in flag, (row.inner_text(), flag)
    flow.ui.assert_clean()
    flow.passed.add("UI-03")


def test_ui_04_sign_off_then_qr_renders(flow):
    """UI-04: before sign-off the QR waits for it; Review & sign off, tick, confirm -> 201 and the QR image loads."""
    flow.after("UI-03")
    expect = _expect()
    page = flow.ui.page
    qr = page.get_by_role("img", name="Report download QR code")
    expect(page.get_by_text("Awaiting clinician sign-off")).to_be_visible()   # the QR route answered 403
    expect(qr).to_have_count(0)

    page.get_by_role("button", name="Review & sign off").click()
    sign = page.get_by_role("button", name="Confirm sign-off")
    expect(sign).to_be_disabled()
    page.get_by_label("I have reviewed this AI-assisted output").check()
    expect(sign).to_be_enabled()
    with page.expect_response(lambda r: r.request.method == "GET"
                              and r.url.split("?")[0].endswith(f"/reports/{flow.job_id}/qr")) as minted:
        with page.expect_response(lambda r: r.request.method == "POST"
                                  and r.url.endswith(f"/jobs/{flow.job_id}/sign-off")) as signed:
            sign.click()
    assert signed.value.status == 201, signed.value.status
    assert minted.value.status == 200, minted.value.status
    assert (minted.value.header_value("content-type") or "").startswith("image/png")

    expect(qr).to_be_visible()
    page.wait_for_function("""() => {
        const img = document.querySelector('img[alt="Report download QR code"]');
        return img && img.complete && img.naturalWidth > 0;
    }""")
    flow.ui.assert_clean()
    flow.passed.add("UI-04")


# ── UI-05: the dashboard review queue (FR-1.7) ──────────────────────────────────────────────────────────────────


def test_ui_05_dashboard_review_queue(open_ui, stack_api):
    """UI-05: with one completed report, a second upload stopped at review is the only queue entry; Review opens it."""
    expect = _expect()
    user = stack_api.new_user("e2equeue")
    done = stack_api.upload_pdf(user["token"], lab_pdf(N1_CERTAIN), sex="male", age=45)
    stack_api.wait_status(user["token"], done, {"awaiting_review"}, EXTRACT_TIMEOUT_S)
    stack_api.confirm(user["token"], done)
    stack_api.wait_status(user["token"], done, {"completed"}, SCORE_TIMEOUT_S)

    ui = open_ui(1280, 900)
    page = ui.page
    login_ui(page, user["username"], user["password"])
    # The jobs have loaded once the completed report is counted; only then is "0 awaiting" meaningful.
    expect(page.locator("body")).to_contain_text(re.compile(r"Completed\s*1\s*analyses finished"))
    stat = page.get_by_test_id("stat-awaiting-review")
    expect(stat).to_have_text(re.compile(r"Awaiting review\s*0(?!\d)"))
    expect(page.get_by_test_id("review-queue")).to_have_count(0)

    job = upload_via_ui(page, N1_NO_PLATELETS)
    expect(page.get_by_test_id("review-counter")).to_contain_text("1 of 6 need review",
                                                                 timeout=EXTRACT_TIMEOUT_S * 1000)
    page.locator("nav").get_by_role("button", name="Dashboard", exact=True).click()

    expect(stat).to_have_text(re.compile(r"Awaiting review\s*1(?!\d)"))
    queue = page.get_by_test_id("review-queue")
    expect(queue).to_contain_text("Awaiting review: 1")
    entries = page.locator('[data-testid^="review-job-"]')
    expect(entries).to_have_count(1)
    assert entries.get_attribute("data-testid") == f"review-job-{job}"
    expect(entries).to_contain_text("Review")
    expect(page.get_by_test_id(f"review-job-{done}")).to_have_count(0)

    with page.expect_response(lambda r: r.request.method == "GET"
                              and r.url.endswith(f"/jobs/{job}/extraction")) as opened:
        entries.click()
    assert opened.value.status == 200, opened.value.status
    expect(page.get_by_test_id("review-counter")).to_contain_text("1 of 6 need review")
    expect(page.get_by_role("heading", name="Review the extracted results")).to_be_visible()
    ui.assert_clean()


# ── UI-06: accessibility smoke at 360 px, keyboard only on the review screen ─────────────────────────────────


def test_ui_06_accessibility_at_360px(open_ui, stack_api):
    """UI-06: buttons, labels, a visible focus outline, keyboard-only review, no sideways scroll at 360 px."""
    expect = _expect()
    user = stack_api.new_user("e2enarrow")
    job = stack_api.upload_pdf(user["token"], lab_pdf(N1_NO_PLATELETS), sex="male", age=45)
    stack_api.wait_status(user["token"], job, {"awaiting_review"}, EXTRACT_TIMEOUT_S)

    ui = open_ui(360, 740)
    page = ui.page
    page.goto(UI_URL)
    expect(page.locator("#vaidya-username")).to_be_visible()
    assert_controls_labelled(page.locator("form"), "login form")
    assert_no_horizontal_scroll(page, "login")
    login_ui(page, user["username"], user["password"])
    assert_no_horizontal_scroll(page, "dashboard")
    page.get_by_test_id(f"review-job-{job}").click()
    counter = page.get_by_test_id("review-counter")
    expect(counter).to_contain_text("1 of 6 need review")
    assert_no_horizontal_scroll(page, "review screen")
    assert_actions_are_buttons(page, at_least=6 * 3 + 2)     # Accept, Edit, Delete per row; Add; Confirm

    # At 360 px the page image starts collapsed above the list; opening it must not widen the page.
    show = page.get_by_role("button", name="Show page")
    expect(show).to_have_attribute("aria-expanded", "false")
    show.click()
    expect(page.get_by_test_id("page-image")).to_be_visible()
    assert_no_horizontal_scroll(page, "review screen with the page shown")
    assert_actions_are_buttons(page, at_least=6 * 3 + 2 + 6)  # plus one box per row

    # Keyboard: one tab stop into the list; the focused row has a visible outline.
    tab_to_first_row(page)
    tlc = review_row(page, "Total Leucocyte Count")
    expect(tlc).to_be_focused()
    outline = tlc.evaluate("el => { const s = getComputedStyle(el); return [s.outlineStyle, s.outlineWidth]; }")
    assert outline[0] != "none" and float(outline[1].removesuffix("px")) >= 1, outline
    page.keyboard.press("ArrowDown")
    hb = review_row(page, "Haemoglobin")
    expect(hb).to_be_focused()
    expect(hb).to_have_attribute("aria-selected", "true")
    expect(tlc).to_have_attribute("aria-selected", "false")
    page.keyboard.press("ArrowUp")
    expect(tlc).to_be_focused()

    # E opens a labelled form with focus in it, fully visible above the sticky Confirm bar; Esc closes it.
    page.keyboard.press("e")
    form = page.locator("form").filter(has=page.get_by_test_id("row-edit-unit"))
    expect(form).to_be_visible()
    assert_focus_in_form(page)
    assert_controls_labelled(form, "row edit form")
    place = page.evaluate("""() => {
        const f = document.activeElement.getBoundingClientRect();
        const bar = document.querySelector('[data-testid=review-confirm]').parentElement.parentElement;
        return {top: f.top, bottom: f.bottom, barTop: bar.getBoundingClientRect().top};
    }""")
    assert place["top"] >= 0 and place["bottom"] <= place["barTop"], place
    assert_no_horizontal_scroll(page, "review screen with the edit form open")
    page.keyboard.press("Escape")
    expect(form).to_have_count(0)
    expect(tlc).to_be_focused()

    # Finish the review from the keyboard and confirm with Enter on the button.
    page.keyboard.press("e")
    unit = page.get_by_test_id("row-edit-unit")
    unit.fill("x10^3/uL")
    unit.press("Enter")
    expect(counter).to_contain_text("0 of 6 need review")
    confirm = page.get_by_test_id("review-confirm")
    expect(confirm).to_be_enabled()
    confirm.focus()
    page.keyboard.press("Enter")

    rows = page.locator('[data-testid^="lab-row-"]')
    expect(rows).to_have_count(6, timeout=SCORE_TIMEOUT_S * 1000)
    expect(page.get_by_test_id("critical-banner")).to_have_count(0)   # K 4.2 and nothing else is critical
    assert_no_horizontal_scroll(page, "result")
    # The source tooltip opens on keyboard focus and stays on screen.
    tip = page.locator('[data-testid="lab-source"].src-tip').first
    tip.focus()
    text = page.locator(".src-tip:focus .src-tip-text")
    expect(text).to_be_visible()
    box = text.bounding_box()
    width = page.evaluate("() => document.documentElement.clientWidth")
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= width, (box, width)
    assert_no_horizontal_scroll(page, "result with a tooltip open")
    ui.assert_clean()


# ── UI-07: an Accept the server refuses opens the form with the server's message (P2 review F5) ────────────────────

# A leucocyte count printed as -7.2 is not possible (NR-INVALID) but carries no NR-UNIT code, so the screen's mirror of
# the acceptance rules lets Accept through; the server refuses it because a number of an analyte that has a unit needs
# one (422 UNIT_REQUIRED, T20 H2). Haemoglobin 14.2 g/dL (13.0-17.0) is normal and certain.
F5_REPORT = ["HAEMATOLOGY", "Haemoglobin 14.2 g/dL 13.0 - 17.0", "Total Leucocyte Count -7.2 4.0 - 11.0"]


def test_ui_07_server_refused_accept_opens_the_form_with_the_server_message(open_ui, stack_api):
    expect = _expect()
    user = stack_api.new_user("e2erefuse")
    job = stack_api.upload_pdf(user["token"], lab_pdf(F5_REPORT), sex="male", age=45)
    stack_api.wait_status(user["token"], job, {"awaiting_review"}, EXTRACT_TIMEOUT_S)
    tlc_api = next(r for r in stack_api.extraction(user["token"], job)["rows"] if r["name_raw"] == "Total Leucocyte Count")
    assert tlc_api["needs_review"] and "NR-UNIT" not in tlc_api["review_codes"], tlc_api["review_codes"]

    ui = open_ui(1280, 900)
    page = ui.page
    login_ui(page, user["username"], user["password"])
    page.get_by_test_id(f"review-job-{job}").click()
    expect(page.get_by_test_id("review-counter")).to_contain_text("1 of 2 need review")
    tlc = review_row(page, "Total Leucocyte Count")
    with page.expect_response(lambda r: r.request.method == "PATCH" and "/extraction/rows/" in r.url) as refused:
        tlc.get_by_role("button", name="Accept Total Leucocyte Count").click()
    assert refused.value.status == 422, refused.value.status
    error = refused.value.json()["error"]
    assert error["code"] == "UNIT_REQUIRED"

    # the form opens on the Unit field, focused, marked invalid, with the server's own words under it
    unit = page.get_by_test_id("row-edit-unit")
    expect(unit).to_be_visible()
    expect(unit).to_be_focused()
    expect(unit).to_have_attribute("aria-invalid", "true")
    described = unit.get_attribute("aria-describedby")
    assert described, "the unit field is not described by its error"
    expect(page.locator(f"#{described.split()[0]}")).to_have_text(error["message"])
    expect(tlc.locator(".rv-c-status")).to_contain_text("Needs review")      # nothing was accepted
    expect(page.get_by_test_id("review-counter")).to_contain_text("1 of 2 need review")
    page.keyboard.press("Escape")
    expect(unit).to_have_count(0)
    expect(tlc).to_be_focused()
    ui.assert_clean()


# ── UI-08: the patient-facing QR preview page shows report text as text (P2 review F1) ─────────────────────────────


def test_ui_08_qr_preview_page_renders_markup_in_report_text_inertly(open_ui):
    """Names, values, units and ranges are clinician-editable; the unauthenticated preview page put them into
    innerHTML. The preview API's answer is replaced here by a hostile one (the page is what is under test)."""
    import json

    expect = _expect()
    ui = open_ui(390, 844)
    page = ui.page
    hostile = {
        "report_id": "00000000-0000-0000-0000-000000000000", "patient_name": "<img src=x onerror=\"window.__xss=1\">",
        "report_type": "lab", "report_date": None, "urgency_flag": "urgent\" onmouseover=\"window.__xss=2",
        "confidence": 50, "download_token": "t", "expires_at": None, "disclaimer": "AI-assisted analysis.",
        "key_findings": [{"name": "Na<K ratio", "value": "<b>32</b>", "unit": "mmol/L", "abnormal": True,
                          "reference_range": "<script>window.__xss=3</script>"}],
    }
    page.route(f"{BASE_URL}/reports/preview?**",
               lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(hostile)))
    page.goto(f"{BASE_URL}/ui/report-preview.html?token=fictional")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text(hostile["patient_name"])
    finding = page.locator(".finding")
    expect(finding).to_contain_text("Na<K ratio")
    expect(finding).to_contain_text("<b>32</b>")
    expect(finding).to_contain_text("<script>window.__xss=3</script>")
    assert page.evaluate("() => document.querySelectorAll('#app img, #app script, #app b, #app svg').length") == 0
    assert page.evaluate("() => window.__xss === undefined")
    expect(page.locator(".badge")).to_have_class("badge routine")
    ui.assert_clean()
