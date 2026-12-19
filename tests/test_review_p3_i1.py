"""P3 T08: reproductions of the zoro review findings of Iteration 1 (reviews/P3-zoro.md section I1, ZR-01..12).

Every fixture is fictional and drawn in the test (reportlab through ``tests/p3_helpers``, or plain text lines), read
with the product's own ``extract_report`` / ``parse_lab_text_traced``. The expectations are clinical or follow from
how a printed lab table reads; none was taken from the code's output:

* a printed result is a row or an unread line, never nothing (S2, completeness, plans/P3.md 4.4);
* K > 6.5 mmol/L is critical under every policy, fasting glucose 250 mg/dL is high but not critical (< 500);
* ionized calcium 1.20 mmol/L is normal (1.12-1.32); the same number read as TOTAL calcium is 4.8 mg/dL, critical;
* urine values are never scored with serum ranges or criticals (S5);
* a header unit applies to a row whose value cell prints none, whatever its flag cell says (FR-2.4);
* a value whose result column was found from a header read approximately, or from columns whose order is unclear,
  needs review and the warning names every printed value (FR-2.10).
"""

from __future__ import annotations

import pytest

from app.services.lab_engine import table as tm
from app.services.lab_engine.admin_lines import classify_admin_cells, classify_admin_line
from app.services.lab_engine.tokenizer import parse_lab_text_traced
from tests.p3_helpers import grid, read, text_line, write_pdf

HDR_REMARKS = ["Test", "Result", "Unit", "Reference Range", "Remarks"]


def _covered(text: str) -> list[bool]:
    """For every physical line of ``text``: is it part of a row or an unread line? (pure coverage, no classifier)"""
    tp = parse_lab_text_traced(text)
    ids = {i for t in tp.rows for i in t.line_ids} | {i for u in tp.unread for i in u.line_ids}
    return [i in ids for i in range(len(tp.lines))]


# ── ZR-01 (I1-H1): a Remarks column never turns a result row into prose ───────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_01_a_remark_beside_a_result_never_drops_the_result(tmp_path):
    rows = [["Potassium", "6.9", "mmol/L", "3.5 - 5.1", "Sample is haemolysed"],
            ["Glucose Fasting", "250", "mg/dL", "70 - 100", "Repeat if clinically indicated"],
            ["Sodium", "139", "mmol/L", "135 - 145", ""]]
    rd = read(write_pdf(tmp_path / "zr01.pdf", [grid([40, 220, 300, 360, 470], [HDR_REMARKS, *rows])]), "male", 40)
    k = rd.one("potassium")
    assert k.value_num == 6.9 and k.prelim_flag == "CRITICAL_HIGH" and "NR-CRITICAL" in rd.codes(k)
    glu = rd.one("glucose")
    assert glu.value_num == 250 and glu.prelim_flag == "HIGH"
    assert rd.one("sodium").prelim_flag == "NORMAL"
    assert rd.headline() == "critical"


# ── ZR-02 (I1-H2): index words and interpretive phrases count only where an index/note line starts ────────────

@pytest.mark.parametrize("line,name,value,text_value", [
    ("Anti HCV   12.5   S/Co   < 1.0", "Anti HCV", 12.5, None),               # S/Co is the unit of the index result
    ("HBsAg   Reactive   S/Co 28.4", "HBsAg", None, "Reactive"),             # the index printed beside the result
    ("HIV 1/2 Antibody   Reactive   Cut-off index 12.0", "HIV 1/2 Antibody", None, "Reactive"),
    ("Glucose Fasting   250   mg/dL   70 - 100   Interpretation: diabetic range", "Glucose Fasting", 250.0, None),
])
def test_zr_02_a_result_followed_by_an_index_or_a_note_is_still_a_result(line, name, value, text_value):
    rows = [t.row for t in parse_lab_text_traced(line).rows]
    assert [(r.name, r.value, r.text_value) for r in rows] == [(name, value, text_value)]


def test_zr_02_index_and_note_lines_themselves_stay_neither_rows_nor_unread_lines():
    text = "\n".join(["S/Co 28.4", "Cut-off index 0.9", "LDL: Not calculated (TG > 400 mg/dL)",
                      "Unable to calculate (TG > 4.5 mmol/L)", "Diagnosing Diabetes >= 6.5 %",
                      "Reference: ADA 2026 cut-off 6.5"])
    tp = parse_lab_text_traced(text)
    assert not tp.rows and tp.unread_count == 0


# ── ZR-03 (I1-H3): weak address evidence is never applied to a name cell and its value ─────────────────────────

@pytest.mark.parametrize("line", [
    "Total Count   55000",                       # a WBC count printed the Indian way, its value critical (> 50 000)
    "Reticulocytes   125000",
    "180000   /cumm   150000 - 450000",          # a platelet value line whose name sits on the line above
    "Absolute Count   12500",
])
def test_zr_03_a_test_line_with_a_large_count_is_not_an_address_or_a_toll_free_number(line):
    assert classify_admin_line(line) is None
    assert classify_admin_line(line, in_table=True) is None
    assert _covered(line) == [True]              # a row or an unread line, never dropped


def test_zr_03_inside_a_table_a_single_cell_name_and_count_is_not_a_city_line():
    assert classify_admin_line("Total Count 55000", in_table=True) is None
    assert classify_admin_cells(["Total Count", "55000"]) is None


@pytest.mark.parametrize("line,kind", [
    ("Flat 4, 22 Mill Street, Exampleford EX1 2AB", "address"),   # UK postcode, a form the corpus never prints
    ("Exampleton 600001", "address"),                              # a city with its PIN, one printed cell
    ("12 Example Road   Exampleton 600001", "address"),            # street and city as two cells
    ("Toll free 1800-000-0150", "tollfree"),
    ("For queries: 1-800-555-0123", "tollfree"),
])
def test_zr_03_real_footer_lines_keep_their_kind(line, kind):
    assert classify_admin_line(line) == kind


@pytest.mark.usefixtures("p3_offline")
def test_zr_03_a_table_row_of_an_unregistered_count_is_shown_for_review(tmp_path):
    rows = [["Hemoglobin", "13.9", "g/dL", "13.0-17.0"], ["Total Count", "55000", "", ""]]
    rd = read(write_pdf(tmp_path / "zr03.pdf", [grid([40, 305, 375, 445], [["Test Name", "Result", "Units",
                                                                           "Reference Range"], *rows])]), "male", 40)
    seen = [r for r in rd.rows if "total count" in (r.name_raw or "").lower()] or \
           [u for u in rd.unread if "55000" in (u.source_text or "")]
    assert seen and all(r.needs_review for r in seen)


# ── ZR-04 (I1-H4): the completeness sweep is not exempted by a unit or a word after the value ──────────────────

@pytest.mark.parametrize("line", [
    "MCH   .33.2 H   27.0-32.0   pg",                         # pg (picograms) is a unit, not "page"
    "Test   10-40   Serum Creatinine   0.47mg/dL 0.30-0.70",   # an OCR merge that starts with a header word
    "Potassium 6.9 mmol/L 3.5 - 5.1 (sample is haemolysed)",   # prose AFTER the value
])
def test_zr_04_a_result_line_that_cannot_be_read_is_an_unread_line(line):
    assert _covered(line) == [True]


@pytest.mark.parametrize("line", [
    "Thyroid Profile (T3, T4, TSH) 3 tests",                  # a heading: header word in the lead, no unit, no range
    "Note: potassium above 6.5 mmol/L is critical",           # a note: prose from its first word
])
def test_zr_04_headings_and_notes_stay_out(line):
    assert _covered(line) == [False]


@pytest.mark.usefixtures("p3_offline")
def test_zr_04_a_native_line_naming_mch_with_a_garbled_value_is_unread(tmp_path):
    rd = read(write_pdf(tmp_path / "zr04.pdf", [[text_line(100, "MCH   .33.2 H   27.0-32.0   pg")]]), "male", 40)
    assert not rd.rows and len(rd.unread) == 1 and "MCH" in rd.unread_text()


# ── ZR-05 (I1-H5): a panel the line did not consume is never discarded ─────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_05_a_value_in_one_panel_beside_a_row_in_the_other_is_an_unread_line(tmp_path):
    xs = [40, 150, 200, 300, 410, 460]
    rows = [["Test", "Result", "Unit", "Test", "Result", "Unit"],
            ["Haemoglobin", "13.9", "g/dL", "Sodium", "139", "mmol/L"],
            ["Mean Corpuscular Hb", "", "", "Potassium", "4.2", "mmol/L"],
            ["", "6.9", "pg", "Chloride", "101", "mmol/L"]]
    rd = read(write_pdf(tmp_path / "zr05.pdf", [grid(xs, rows)]), "male", 40)
    assert {r.name_raw for r in rd.rows} >= {"Haemoglobin", "Sodium", "Potassium", "Chloride"}
    assert any("6.9" in (u.source_text or "") for u in rd.unread)


def test_zr_05_plan_hands_the_unconsumed_panel_on_as_its_own_line():
    def line(i, y, cells):
        return tm.Line(i, 1, [tm.Cell(t, x, x + 5 * len(t), 1.0, [(t, x, x + 5 * len(t))]) for x, t in cells], y, y + 10, 10)
    hdr = [(40, "Test"), (150, "Result"), (200, "Unit"), (300, "Test"), (410, "Result"), (460, "Unit")]
    lines = [line(0, 100, hdr), line(1, 116, [(150, "6.9"), (200, "pg"), (300, "Chloride"), (410, "101"), (460, "mmol/L")])]
    items = tm.plan(["   ".join(c.text for c in ln.cells) for ln in lines], lines)
    orphan = [it for it in items if it.kind == "line" and it.value_orphan]
    assert [it.text for it in orphan] == ["6.9   pg"]
    assert [it.text for it in items if it.kind == "row"] == ["Chloride   101   mmol/L"]


# ── ZR-06 (I1-M1): a fuzzy or unresolved column choice is reviewed and every value is named ───────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_06_a_value_chosen_by_an_ocr_damaged_header_needs_review_and_names_both_values(tmp_path):
    rows = [["Test", "Prev1ous", "Curent", "Unit", "Range"], ["Haemoglobin", "14.8", "13.9", "g/dL", "13.0-17.0"]]
    rd = read(write_pdf(tmp_path / "zr06a.pdf", [grid([40, 190, 280, 370, 430], rows)]), "male", 50)
    hb = rd.one("haemoglobin")
    assert hb.value_num == 13.9 and hb.prelim_flag == "NORMAL"         # the value is still read and scored
    assert "NR-MULTI" in rd.codes(hb) and hb.needs_review
    shown = " ".join([*rd.out.warnings, hb.review_reason or ""] + list((hb.parsed_payload or {}).get("warnings") or []))
    assert "14.8" in shown and "13.9" in shown


@pytest.mark.usefixtures("p3_offline")
def test_zr_06_the_only_value_of_columns_whose_date_order_is_unclear_needs_review(tmp_path):
    # 05/06/2026 vs 06/05/2026: day-first says the right column is newer, month-first the left one
    rows = [["Test", "05/06/2026", "06/05/2026", "Unit", "Range"], ["Potassium", "4.2", "", "mmol/L", "3.5-5.1"]]
    rd = read(write_pdf(tmp_path / "zr06b.pdf", [grid([40, 150, 250, 350, 420], rows)]), "male", 50)
    k = rd.one("potassium")
    assert k.value_num == 4.2 and "NR-MULTI" in rd.codes(k)


@pytest.mark.usefixtures("p3_offline")
def test_zr_06_an_exact_previous_current_header_needs_no_column_review(tmp_path):
    rows = [["Test", "Previous", "Current", "Unit", "Range"], ["Haemoglobin", "14.8", "13.9", "g/dL", "13.0-17.0"]]
    rd = read(write_pdf(tmp_path / "zr06c.pdf", [grid([40, 190, 280, 370, 430], rows)]), "male", 50)
    hb = rd.one("haemoglobin")
    assert hb.value_num == 13.9 and "NR-MULTI" not in rd.codes(hb)


# ── ZR-07 (I1-M2): a printed Specimen column is S5 evidence ───────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_07_urine_rows_of_a_specimen_column_never_get_serum_ranges_or_criticals(tmp_path):
    rows = [["Test Name", "Specimen", "Result", "Units", "Reference Range"],
            ["Sodium", "Serum", "139", "mmol/L", "135-145"],
            ["Sodium", "Urine", "140", "mmol/L", ""],
            ["Glucose", "Urine", "1000", "mg/dL", ""]]
    rd = read(write_pdf(tmp_path / "zr07.pdf", [grid([40, 160, 260, 330, 400], rows)]), "male", 40)
    serum, urine_na = [r for r in rd.rows if r.name_raw == "Sodium"]
    assert serum.value_num == 139 and serum.prelim_flag == "NORMAL"
    glucose = rd.one("glucose")
    for r in (urine_na, glucose):
        assert not str(r.prelim_flag).startswith("CRITICAL"), r.name_raw          # S5: no blood critical on urine
        assert r.prelim_flag != "NORMAL" and r.needs_review, r.name_raw           # never the serum range, silently
        assert r.specimen != "serum", r.name_raw


# ── ZR-08 (I1-M3): the header unit applies whatever the flag cell says ────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_08_a_flag_cell_does_not_cancel_the_header_unit(tmp_path):
    rows = [["Test Name", "Result (x10^3/uL)", "Flag", "Reference Range"], ["WBC", "14.2", "H", "4.0-11.0"],
            ["Platelets", "250", "", "150-450"]]
    rd = read(write_pdf(tmp_path / "zr08.pdf", [grid([40, 200, 330, 400], rows)]), "male", 40)
    wbc, plt = rd.one("wbc"), rd.one("platelets")
    assert wbc.unit_raw == plt.unit_raw == "x10^3/uL"
    assert wbc.prelim_flag == "HIGH" and "NR-UNIT" not in rd.codes(wbc)     # 14.2 > 11.0, far from critical (> 50)
    assert plt.prelim_flag == "NORMAL"


# ── ZR-09 (I1-M4): an identity qualifier printed under the name is part of the name ──────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_zr_09_a_qualifier_line_under_the_name_changes_the_analyte_and_is_reviewed(tmp_path):
    rows = [["Test Name", "Result", "Units", "Reference Range"], ["Bilirubin", "0.2", "mg/dL", "0.0 - 0.3"],
            ["Direct", "", "", ""], ["Calcium", "1.20", "mmol/L", "1.12 - 1.32"], ["(Ionized)", "", "", ""]]
    rd = read(write_pdf(tmp_path / "zr09.pdf", [grid([40, 200, 260, 330], rows)]), "male", 40)
    bili, ca = rd.one("bilirubin"), rd.one("calcium")
    assert "direct" in bili.name_raw.lower() and bili.analyte_key == "bilirubin_direct"
    assert "ionized" in ca.name_raw.lower() and ca.analyte_key == "ionized_calcium"
    assert ca.prelim_flag == "NORMAL"            # as TOTAL calcium 1.20 mmol/L (4.8 mg/dL) would read critical
    assert all("NR-REASSEMBLED" in rd.codes(r) for r in (bili, ca))   # built from two printed lines: reviewed


def test_zr_09_a_method_line_is_still_a_method_and_a_mixed_line_is_not_a_qualifier():
    assert tm._qualifier_only("Direct") and tm._qualifier_only("(PP, 2 Hrs)") and tm._qualifier_only("High Sensitivity")
    assert not tm._qualifier_only("ISE Indirect") and tm._method_only("ISE Indirect")
    assert not tm._qualifier_only("High") and not tm._qualifier_only("Photometry")


# ── ZR-10 (I1-M6): completeness by clinical reading, independent of the product's own classifiers ────────────

def test_zr_10_every_printed_result_line_is_a_row_or_an_unread_line():
    results = ["Anti HCV   12.5   S/Co   < 1.0", "HBsAg   Reactive   S/Co 28.4",
               "Potassium   6.9   mmol/L   3.5 - 5.1   Sample is haemolysed", "MCH   .33.2 H   27.0-32.0   pg",
               "Total Count   55000", "180000   /cumm   150000 - 450000",
               "Glucose Fasting   250   mg/dL   70 - 100   Interpretation: diabetic range",
               "Vitamin B12   415   pg/mL   200 - 900", "Specimen: Serum   Creatinine   1.1   mg/dL   0.7 - 1.3"]
    assert all(_covered("\n".join(results))), [ln for ln, ok in zip(results, _covered("\n".join(results))) if not ok]


# ── ZR-11 (I1-H6): a section with its own header that names no result column never revives an older header ────

@pytest.mark.usefixtures("p3_offline")
def test_zr_11_rows_under_a_header_without_result_columns_are_unlabelled_never_the_old_current_column(tmp_path):
    xs = [40, 220, 290, 360, 430, 490]
    main = grid(xs, [["Test", "Current", "21/08/2026", "04/07/2026", "Unit", "Reference"],
                     ["Sodium", "139", "141", "138", "mmol/L", "135-145"]], y0=100)
    extra = [text_line(150, "ADDITIONAL RESULTS")] + grid([40, 430, 490], [["Test", "Unit", "Reference"]], y0=166) \
        + grid(xs, [["Potassium", "4.2", "5.1", "4.4", "mmol/L", "3.5-5.1"]], y0=182)
    rd = read(write_pdf(tmp_path / "zr11.pdf", [main + extra], size=(612.0, 792.0)), "male", 40)
    assert rd.one("sodium").value_num == 139 and "NR-MULTI" not in rd.codes(rd.one("sodium"))   # labelled: Current
    k = rd.one("potassium")
    assert k.value_num is None and "NR-MULTI" in rd.codes(k) and k.needs_review                 # unlabelled


def test_zr_03_a_street_address_with_its_zip_is_administrative_even_inside_a_table():
    # a lab-code footnote printed under a table: house number, street word, "City, ST ZIP"
    assert classify_admin_line("01 = Main Laboratory, 12 Example Street, Fairtown, CA 90000", in_table=True) == "address"
    assert classify_admin_line("12 Example Road, Exampleton 600001", in_table=True) == "address"
    # ... but a name and a count never are, with or without a comma and a two-letter abbreviation
    assert classify_admin_line("Leucocyte Count, TC 12000", in_table=True) is None
