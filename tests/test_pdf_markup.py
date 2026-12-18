"""Markup in report text never breaks or alters the patient PDF (P2 independent review F1; S9, S10).

Test names, values, units and ranges are clinician-editable since P2 (PATCH, manual rows, Convert) and reach the PDF
(``app/services/pdf_report.py``) and the QR download. reportlab's ``Paragraph`` parses its text as markup, so before
the fix a confirmed name ``Na<K ratio`` made the PDF route 500 and every QR download of the signed report 500 (and a
signed report cannot be reopened), ``<b>Bold`` raised ``ValueError``, ``Test </para>`` raised ``IndexError``, and
``<a href="https://x.invalid">K</a>`` put a clickable link into the patient PDF.

Expected: every such string prints literally (checked with PyMuPDF text extraction, whitespace ignored because table
cells wrap) and the PDF has no link annotation. The route tests need the PostgreSQL stack (they skip without it and
fail under REQUIRE_DB_TESTS=1), like tests/test_extraction_review.py, whose fixtures they reuse. Fictional data only.
"""

from __future__ import annotations

import pytest

import tests.test_extraction_review as base
from app.services.pdf_report import _esc, generate_report_pdf
from tests.test_extraction_review import N1_CERTAIN, Flow

pg, api, offline, flow = base.pg, base.api, base.offline, base.flow          # the driver's fixtures
fitz = pytest.importorskip("fitz")

HOSTILE = [
    "Na<K ratio",                              # the review's live reproduction
    "A & B > C",
    "<b>Bold",                                 # an unclosed tag (ValueError before the fix)
    "Test </para>",                            # a closing tag the parser does not expect (IndexError)
    '<a href="https://x.invalid">K</a>',       # a live link before the fix
    "<font color='red'>Red",
    "&nbsp;&amp; entity",
    "<br/> break",
    "unclosed <i",
]


def _squash(text: str) -> str:
    return "".join(str(text).split())


def pdf_text_and_links(pdf: bytes) -> tuple[str, list]:
    doc = fitz.open(stream=pdf, filetype="pdf")
    try:
        text = "".join(page.get_text() for page in doc)
        links = [link for page in doc for link in page.get_links()]
    finally:
        doc.close()
    return text, links


def assert_literal(pdf: bytes, strings) -> None:
    text, links = pdf_text_and_links(pdf)
    flat = _squash(text)
    for s in strings:
        assert _squash(s) in flat, (s, text[:2000])
    assert links == [], links


# ── the generator ──────────────────────────────────────────────────────────────────────────────────────────────

def test_esc_truncates_before_escaping_and_never_cuts_an_entity():
    assert _esc("Na<K ratio") == "Na&lt;K ratio"
    assert _esc('<a href="x">') == "&lt;a href=&quot;x&quot;&gt;"
    assert _esc("&&&<", 3) == "&amp;&amp;&amp;"           # cut at 3 characters of TEXT, then escaped
    assert _esc(None) == "" and _esc(7.2) == "7.2"


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_test_name_prints_literally_in_the_lab_table(name):
    pdf = generate_report_pdf({"report_type": "lab", "patient_id": "P-1", "risk_score": 20,
                               "lab_values": [{"test": name, "value": 32, "unit": "mmol/L", "reference": "--",
                                               "flag": "NORMAL", "source_page": 1, "confidence": 1.0,
                                               "review_status": "added", "origin": "manual"}]})
    assert pdf.startswith(b"%PDF")
    assert_literal(pdf, [name])


def test_every_dynamic_field_of_a_lab_report_is_text():
    rows = [{"test": n, "value": "5<6", "unit": "mg/dL&", "reference": "<3.5-5.1>", "flag": "HIGH<b>",
             "source_page": 1, "confidence": 0.85, "review_status": "edited"} for n in HOSTILE]
    data = {
        "report_type": "lab<b>", "patient_id": "P<1>&co", "risk_score": 50, "risk_label": "high<i>",
        "lab_values": rows,
        "anomalies": [{"field": "Na<K ratio", "value": "<1", "unit": "&u", "reference": "<x>", "severity": "HIGH",
                       "explanation": "Raised </para> & <b>check</b>"}],
        "shap_factors": {"<b>feature&1": 0.5},
        "explanation": "Summary with <script>alert(1)</script> & </para> inside",
        "sources": [{"title": "<a href='https://x.invalid'>T</a>", "url": "https://x.invalid/?a=1&b=<2>",
                     "text": "snippet <i>open", "score": 0.9}],
        "generated_at": "not-a-date <b>",
    }
    pdf = generate_report_pdf(data, signed=False)
    assert_literal(pdf, HOSTILE + ["LAB<B>", "P<1>&co", "High<I>", "5<6mg/dL&", "<3.5-5.1>", "HIGH<b>",
                                   "<1 &u (ref: <x>) - Raised </para> & <b>check</b>", "<b>feature&1",
                                   "<script>alert(1)</script> & </para>", "<a href='https://x.invalid'>T</a>",
                                   "https://x.invalid/?a=1&b=<2>", "snippet <i>open", "not-a-date <b>"])


def test_image_report_findings_are_text():
    data = {"report_type": "XRAY", "patient_id": "P-2", "confidence": 0.8,
            "classification": {"findings": [{"label": "Opacity <b>left", "severity": "HIGH</para>",
                                             "detection_confidence": 0.7, "description": "Seen & <a href='u'>x</a>"}]}}
    pdf = generate_report_pdf(data)
    assert_literal(pdf, ["Opacity <b>left", "HIGH</PARA>", "Seen & <a href='u'>x</a>"])


def test_a_gradcam_failure_shows_no_exception_text(tmp_path, monkeypatch):
    """The heat-map branch printed the exception (with markup and a file path) into the patient PDF; S10."""
    from app.services import pdf_report

    heat = tmp_path / "heat.png"
    heat.write_bytes(b"\x89PNG")

    def broken(path, *a, **kw):
        raise OSError(f"cannot read <b>{path}</b>")

    monkeypatch.setattr(pdf_report, "Image", broken)
    pdf = generate_report_pdf({"report_type": "XRAY", "patient_id": "P-3", "gradcam_path": str(heat),
                               "classification": {"label": "Normal"}})
    text, _ = pdf_text_and_links(pdf)
    assert "GradCAM image unavailable." in text
    assert "cannot read" not in text and "heat.png" not in text         # no exception text or path


# ── the PDF route and the QR download of a signed report (live review flow) ───────────────────────────────────

MANUAL = [
    {"name_raw": "Na<K ratio", "value_raw": "32", "specimen": "serum"},
    {"name_raw": '<a href="https://x.invalid">Zq</a>', "value_raw": "4.1", "unit_raw": "mg/dL", "specimen": "serum"},
    {"name_raw": "<b>Bold & co", "value_raw": "7", "unit_raw": "U/L", "specimen": "serum"},
    {"name_raw": "Test </para>", "value_raw": "3", "unit_raw": "mg/L", "specimen": "serum"},
]


def _confirmed_with_hostile_rows(flow: Flow) -> tuple[str, str]:
    a = flow.user()
    job = flow.uploaded(a, N1_CERTAIN)
    for fields in MANUAL:
        r = flow.add_row(job, a, **fields)
        assert r.status_code == 201, (fields, r.text)
        assert r.json()["row"]["name_raw"] == fields["name_raw"]           # stored as typed, never altered
    assert flow.confirm_api(job, a).status_code == 202
    assert flow.status(job) == "completed"
    return a, job


def test_pdf_route_serves_a_report_whose_confirmed_names_contain_markup(flow):
    a, job = _confirmed_with_hostile_rows(flow)
    r = flow.api.get(f"/api/v1/report/{job}/pdf", headers=flow.h(a))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert_literal(r.content, [m["name_raw"] for m in MANUAL] + ["Haemoglobin", "Serum Potassium"])


def test_qr_download_of_a_signed_report_with_markup_in_names_works_and_spends_the_token_once(flow):
    a, job = _confirmed_with_hostile_rows(flow)
    assert flow.sign(job, a).status_code == 201
    report_id = str(flow.reports(job)[0]["id"])
    token = flow.qr_token(report_id)

    preview = flow.api.get("/reports/preview", params={"token": token})
    assert preview.status_code == 200, preview.text
    assert flow.token_active(token)                                     # a preview never spends the token

    download = flow.api.get("/reports/download", params={"token": token})
    assert download.status_code == 200, download.text
    assert download.headers["content-type"] == "application/pdf"
    assert_literal(download.content, [m["name_raw"] for m in MANUAL])
    assert not flow.token_active(token)
    again = flow.api.get("/reports/download", params={"token": token})
    assert again.status_code in (403, 410)                             # single use, as before
