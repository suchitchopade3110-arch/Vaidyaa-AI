"""Administrative-line classifier, interpretive vocabulary and invented-row rule (plans/P3.md section 4.4,
FR-2.7, FR-2.11; tests AD-01..12). Every line is fictional and none is copied from the eval corpus (P3 T08
I1-L2); the expectations are what a lab report's furniture is."""
from __future__ import annotations

import pytest

from app.services.lab_engine.admin_lines import classify_admin_cells, classify_admin_line
from app.services.lab_engine.tokenizer import parse_lab_text_traced


@pytest.mark.parametrize("text,kind", [
    ("Ph: 0422-2345678", "phone"),                                     # a telephone number, not a urine pH
    ("Tel: +91 22 2345 6789", "phone"),
    ("Toll free 1800-000-0150", "tollfree"),
    ("Turnaround time 4 hrs", "tat"),
    ("Reports within 24 hours", "tat"),
    ("Page 1 of 3", "page"),
    ("Accreditation Cert. No. FA-1234", "accreditation"),
    ("12 Example Road, Fictional Town 560001", "address"),
    ("50 Orchard Crescent, Exampleton 600001", "address"),
    ("64 Mill Mews, Exampleford EX1 2AB", "address"),
    ("2328 Maple Grove, Fairtown, CA 90000", "address"),               # "CA" here is a state, not calcium
    ("info@lab.example.org", "contact"),
    ("www.lab.example.org", "contact"),
    ("Verified by Dr. A. Example, Consultant Pathologist", "signature"),
    ("** End of Report **", "signature"),
    ("Patient Name: Rohan Example", "demographic"),
    ("Age / Sex: 45 Years / Male", "demographic"),
    ("Collected: 12/03/2026", "demographic"),
    ("S/Co 28.4", "index"),
])
def test_ad_01_a_line_with_positive_evidence_gets_its_kind(text, kind):
    assert classify_admin_line(text) == kind


@pytest.mark.parametrize("text", [
    "pH 6.0", "pH 7.40 7.35 - 7.45", "Hemoglobin 14.2 g/dL 13.0 - 17.0", "Calcium 9.5 mg/dL 8.5 - 10.5",
    "Total WBC Count 7.2 x10^3/uL 4.0 - 11.0", "Serum Potassium 4.2 mmol/L 3.5 - 5.1", "Platelets 250000 /cumm",
    "Reports in 24 hrs = 15.0 ESR 10 mm/hr 0-15", "Test Name : Serum Potassium", "HBsAg Reactive",
    "Sodium 139 mmol/L 135-145 info@lab.example.org",   # an OCR line may merge a result with a footer: never dropped
])
def test_ad_02_a_result_line_is_never_administrative(text):
    assert classify_admin_line(text) is None


def test_ad_03_a_line_of_cells_is_administrative_only_when_every_digit_cell_is():
    assert classify_admin_cells(["EX", "81 Orchard Crescent, Exampleton 600002", "Age / Sex: 40 Years / Male"]) == "address"
    assert classify_admin_cells(["Example Diagnostics", "Patient Name: Rohan Example"]) == "demographic"
    # a real result next to a footer cell keeps the line a result line
    assert classify_admin_cells(["Page 1 of 2", "Sodium 139 mmol/L"]) is None


def test_ad_04_administrative_lines_are_neither_rows_nor_unread_lines():
    text = "\n".join(["Hemoglobin   14.2   g/dL   13.0 - 17.0", "For queries call 1800-000-0123", "Turnaround time 4 hrs",
                      "Page 1 of 1", "Accreditation Cert. No. FA-1234", "12 Example Road, Fictional Town 560001"])
    tp = parse_lab_text_traced(text)
    assert [t.row.name for t in tp.rows] == ["Hemoglobin"] and tp.unread_count == 0


def test_ad_05_interpretive_lines_with_numbers_are_not_results():
    text = "\n".join(["LDL: Not calculated (TG > 400 mg/dL)", "Unable to calculate (TG > 4.5 mmol/L)",
                      "Diagnosing Diabetes >= 6.5 %", "Reference: ADA 2026 cut-off 6.5"])
    tp = parse_lab_text_traced(text)
    assert not tp.rows and tp.unread_count == 0


def test_ad_06_a_result_with_calculated_in_its_name_is_still_read():
    tp = parse_lab_text_traced("LDL Cholesterol (Calculated)   96   mg/dL   < 100")
    assert [(t.row.name, t.row.value) for t in tp.rows] == [("LDL Cholesterol (Calculated)", 96.0)]


def test_ad_07_invented_row_rule_needs_an_analyte_a_two_sided_range_or_a_unit_with_a_test_like_name():
    # unknown name, one-sided range, no unit: not a result (an unread line, so a clinician still sees it)
    tp = parse_lab_text_traced("Foo bar 5 < 10")
    assert not tp.rows and tp.unread_count == 1
    # unknown name with a recognised unit, or with a two-sided range, is a row (NR-UNKNOWN-TEST later)
    assert [t.row.name for t in parse_lab_text_traced("Zeta factor 5 mg/dL").rows] == ["Zeta factor"]
    assert [t.row.name for t in parse_lab_text_traced("Zeta factor 5 3 - 9").rows] == ["Zeta factor"]
    # a long prose-like name with a unit is not a test name
    tp = parse_lab_text_traced("This particular sentence has seven words 5 mg/dL")
    assert not tp.rows
