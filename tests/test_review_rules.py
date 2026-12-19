"""needs_review trigger tests RR-01..RR-27 (S2; plans/P2.md section 6.6, 12.2). No database.

Expected codes are derived from clinical facts (stated per test), never from running the code. Where a case
depends on a registry fact (a missing critical limit, an unrecognised name) the test asserts that fact first.
"""

from __future__ import annotations

import pytest

from app.services.lab_engine import analyze_lab_rows, match_analyte, parse_lab_text
from app.services.lab_engine.analytes import REGISTRY
from app.services.lab_engine.models import ParsedRow
from app.services.review.rules import RowContext, compute_confidence, review_verdict, unread_verdict
from app.services.review.specimen import assign_specimens


def verdicts(text, sex="male", age=45, ctx=None, rows=None):
    """Parse report text, assign specimens, score preliminarily and return [(name, scored, verdict)]."""
    rows = rows if rows is not None else parse_lab_text(text)[0]
    assign_specimens(rows)
    analysis = analyze_lab_rows(rows, sex, age)
    out = []
    for r in analysis.rows:
        warns = [w for w in analysis.warnings if w.startswith(f"{r.display_name}:")]
        c = ctx(r) if callable(ctx) else (ctx or RowContext())
        c = RowContext(origin=c.origin, ocr_min_conf=c.ocr_min_conf, line_count=c.line_count, located=c.located,
                       warnings=warns)
        out.append((r.display_name, r, review_verdict(r, c)))
    return out


def one(text, **kw):
    got = verdicts(text, **kw)
    assert len(got) == 1, got
    return got[0]


def codes(text, **kw):
    return one(text, **kw)[2].codes


def test_rr01_certain_normal_row_needs_no_review():
    _, r, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1")
    assert r.flag == "NORMAL" and v.codes == [] and not v.needs_review and v.reason is None


def test_rr02_critical_potassium():
    c = codes("Serum Potassium 6.9 mmol/L 3.5 - 5.1")
    assert c[0] == "NR-CRITICAL"          # 6.9 is above Table C's 6.0-6.5 guard band


def test_rr03_missing_unit_on_leucocyte_count():
    got = one("Total Leucocyte Count 7.2 4.0 - 11.0")
    assert "NR-UNIT" in got[2].codes
    assert "Unit not printed" in got[2].reasons


def test_rr04_missing_unit_on_haemoglobin():
    assert "NR-UNIT" in codes("Haemoglobin 13.5 13.0 - 17.0")


def test_rr05_ph_dimensionless_inside_range_needs_none():
    rows, _ = parse_lab_text("ARTERIAL BLOOD GAS\npH 7.40 7.35 - 7.45")
    got = verdicts("", rows=rows)
    assert len(got) == 1 and got[0][1].analyte_key == "blood_ph" and got[0][2].codes == []


def test_rr06_unknown_test_name():
    name = "Zorbit Marker"
    assert match_analyte(name) is None
    c = codes(f"{name} 85 ug/dL 60 - 120")
    assert c == ["NR-UNKNOWN-TEST"]


def test_rr07_tsh_52_far_outside_and_marked():
    assert not REGISTRY["tsh"].criticals, "precondition: the registry has no TSH critical limit"
    c = codes("TSH 52 uIU/mL 0.4 - 4.5")
    assert "NR-RANGE10" in c and "NR-MARKED" in c       # 52 > 10 x 4.5; (52-4.5)/4.5 = 1055 % above the bound


def test_rr08_creatinine_0_06_decimal_slip():
    assert not [c for c in REGISTRY["creatinine"].criticals if c.direction == "below"], "precondition"
    c = codes("Serum Creatinine 0.06 mg/dL 0.7 - 1.3")
    assert "NR-RANGE10" in c and "NR-MARKED" in c       # 0.06 < 0.07; (0.7-0.06)/0.7 = 91 %


def test_rr09_printed_flag_disagrees_with_range():
    assert "NR-FLAG" in codes("Haemoglobin 12.1 g/dL 13.0 - 17.0 H")   # printed H, value below range


def test_rr10_ocr_low_token_confidence():
    ctx = RowContext(origin="ocr", ocr_min_conf=0.82)
    _, _, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1", ctx=ctx)
    assert "NR-OCR" in v.codes
    assert compute_confidence("ocr", min_token_conf=0.82) == 0.82


def test_rr11_ocr_confident_row():
    ctx = RowContext(origin="ocr", ocr_min_conf=0.95)
    _, _, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1", ctx=ctx)
    assert "NR-OCR" not in v.codes and v.codes == []
    assert compute_confidence("ocr", min_token_conf=0.95) == 0.95


def test_rr12_mixed_report_row_before_any_heading_is_specimen_unknown():
    text = "Haemoglobin 14.2 g/dL 13.0 - 17.0\nURINE ROUTINE EXAMINATION\nSpecific Gravity 1.020"
    got = verdicts(text)
    by = {n: v for n, _, v in got}
    assert "NR-SPECIMEN" in by["Haemoglobin"].codes
    assert "NR-SPECIMEN" not in by["Specific Gravity"].codes


def test_rr13_several_candidates_none_chosen():
    rows, _ = parse_lab_text("Potassium 4.2 5.1 6.7 mmol/L 3.5 - 5.1")
    assert rows and rows[0].candidates, "precondition: the reader found several candidates"
    got = verdicts("", rows=rows)
    assert "NR-MULTI" in got[0][2].codes


def test_rr14_column_parser_row():
    ctx = RowContext(origin="column")
    _, _, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1", ctx=ctx)
    assert v.codes == ["NR-COLUMN"]
    assert compute_confidence("column") == 0.85


def test_rr15_cell_per_line_text_is_reassembled():
    ctx = RowContext(origin="text", line_count=4)
    _, _, v = one("Haemoglobin 14.2 g/dL 13.0 - 17.0", ctx=ctx)
    assert v.codes == ["NR-REASSEMBLED"]
    assert compute_confidence("text", line_count=4) == 0.85
    assert compute_confidence("text", line_count=1) == 1.0


def test_rr15b_ocr_row_rebuilt_from_two_lines_is_reassembled():
    """T20 H1 (FR-1.3 "reassembly of a split row", plan 6.6 #13 has no origin condition). On a scan each OCR line
    group is a physical line; a name group joined with the value group below it may pair cells from two printed
    rows, so it needs review even when every token was read confidently (0.97 >= 0.90) and the value is normal
    (K 4.2 inside 3.5-5.1)."""
    _, _, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1", ctx=RowContext(origin="ocr", ocr_min_conf=0.97, line_count=2))
    assert v.codes == ["NR-REASSEMBLED"] and v.needs_review
    _, _, v = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1", ctx=RowContext(origin="ocr", ocr_min_conf=0.97, line_count=1))
    assert v.codes == []                                    # the same row read from one line group is certain (RR-11)
    assert compute_confidence("ocr", line_count=2, min_token_conf=0.97) == 0.97   # OCR keeps its token minimum (6.4)


def test_rr16_unread_line_verdict():
    v = unread_verdict()
    assert v.codes == ["NR-UNREAD"] and v.needs_review and v.reason
    assert "NR-" not in v.reason


def test_rr17_a_markedly_abnormal_value_with_no_critical_limit_is_marked():
    # P3 T09: pCO2 has an engine limit now (82 mmHg is CRITICAL, not just marked), so the NR-MARKED safety net is pinned
    # on an analyte that has no critical limit: albumin 1.5 g/dL is 57 % below 3.5 (a registry limit does not exist)
    assert not REGISTRY["albumin"].criticals, "precondition: no albumin limit"
    assert "NR-MARKED" in codes("Albumin 1.5 g/dL 3.5 - 5.0")
    c = codes("ARTERIAL BLOOD GAS\npCO2 82 mmHg 35 - 45")
    assert "NR-CRITICAL" in c and "NR-MARKED" not in c   # a critical value is a critical, not merely "marked"


def test_rr18_bicarbonate_8_is_critical_by_the_engine_limit():
    key = match_analyte("Bicarbonate").key
    assert [c for c in REGISTRY[key].criticals if c.direction == "below"], "P3 T09: HCO3 < 10 is an engine limit"
    c = codes("Bicarbonate 8 mmol/L 22 - 29")                         # (22-8)/22 = 64 % below, and below 10
    assert "NR-CRITICAL" in c and "NR-MARKED" not in c


def test_rr19_a_registered_qualitative_row_has_its_key_and_an_unregistered_one_does_not():
    assert "NR-UNKNOWN-TEST" not in codes("HBsAg Reactive")                  # P3 T09: hbsag is a registry analyte
    assert "NR-UNKNOWN-TEST" in codes("Mystery Antigen Reactive")


def test_rr20_the_legacy_urine_trigger_is_retired_with_the_legacy_rows():
    from app.services.review.rules import PRIORITY

    assert "NR-LEGACY-URINE" not in PRIORITY                                  # P3 T09, FR-2.9
    p = ParsedRow(name="Nitrite", text_value="Positive", section="urine examination", specimen="urine")
    r = analyze_lab_rows([p], None, None).rows[0]
    assert r.analyte_key == "urine_nitrite" and r.flag == "POSITIVE"           # the engine reads urine rows itself


def test_rr21_sex_dependent_range_without_sex():
    c = codes("Haemoglobin 14.0 g/dL Male: 13.0 - 17.0 Female: 12.0 - 15.5", sex=None)
    assert "NR-NORANGE" in c
    _, _, v = one("Haemoglobin 14.0 g/dL Male: 13.0 - 17.0 Female: 12.0 - 15.5", sex=None)
    assert any("sex/age, which was not given" in t for t in v.reasons)     # S4: sex is never assumed


def test_rr22_same_row_with_sex_male_is_clean():
    assert codes("Haemoglobin 14.0 g/dL Male: 13.0 - 17.0 Female: 12.0 - 15.5", sex="male") == []


def test_rr23_negative_potassium_is_invalid():
    assert "NR-INVALID" in codes("Serum Potassium -4.2 mmol/L 3.5 - 5.1")


def test_rr24_spot_urine_sodium_is_never_hyponatraemia():
    got = verdicts("URINE SPOT ELECTROLYTES\nSodium 38 mmol/L")
    _, r, v = got[0]
    assert r.parsed.specimen == "urine" and r.analyte_key == "urine_sodium"        # P3 T09: a urine analyte of its own
    assert not r.flag.startswith("CRITICAL")
    assert "NR-NORANGE" in v.codes and "NR-UNKNOWN-TEST" not in v.codes            # no universal spot-urine range


def test_rr26_certain_normal_glucose():
    assert codes("Glucose Fasting 92 mg/dL 70 - 100") == []


def test_rr27_critical_low_sodium():
    assert "NR-CRITICAL" in codes("Serum Sodium 112 mmol/L 135 - 145")     # below Table C's 118-125 guard band


def test_reason_text_never_contains_codes_and_is_nonempty_iff_review():
    cases = ["Serum Potassium 6.9 mmol/L 3.5 - 5.1", "Total Leucocyte Count 7.2 4.0 - 11.0",
             "TSH 52 uIU/mL 0.4 - 4.5", "Serum Potassium 4.2 mmol/L 3.5 - 5.1", "HBsAg Reactive"]
    for t in cases:
        for _, _, v in verdicts(t):
            assert "NR-" not in (v.reason or "")
            assert bool(v.reason) == v.needs_review == bool(v.codes)
            assert len(v.codes) == len(v.reasons)


def test_priority_order_of_reasons():
    _, _, v = one("Serum Potassium 6.9 mmol/L 3.5 - 5.1", ctx=RowContext(origin="column"))
    assert v.codes[0] == "NR-CRITICAL" and v.codes[-1] == "NR-COLUMN"
    assert v.reason.startswith("Looks critical — please verify")


def test_unknown_flag_always_needs_review():
    p = ParsedRow(name="Serum Potassium", value=4.2, unit="mmol/L")           # no printed range, sex/age irrelevant
    rows = verdicts("", rows=[p], sex=None, age=None)
    for _, r, v in rows:
        if r.flag == "UNKNOWN":
            assert v.needs_review


@pytest.mark.parametrize("origin, n, conf, want", [("csv", 1, None, 1.0), ("manual", 1, None, 1.0),
                                                   ("ocr", 1, None, 0.5), ("ocr", 1, 0.7, 0.7), ("column", 1, None, 0.85),
                                                   ("column", 1, 0.6, 0.6), ("text", 1, None, 1.0), ("text", 2, None, 0.85)])
def test_compute_confidence_table(origin, n, conf, want):
    assert compute_confidence(origin, line_count=n, min_token_conf=conf) == want


def test_rr25_invariants_over_the_golden_samples(monkeypatch):
    from pathlib import Path

    from app.services import ocr_service
    from app.services.review.extract import extract_report

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    golden = sorted((Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "eval_golden").glob("*.native.pdf"))
    assert len(golden) == 3
    total = 0
    for pdf in golden:
        out = extract_report(str(pdf), "lab", "male", 45)
        assert out.status == "ok"
        for r in out.rows:
            total += 1
            assert r.needs_review == bool(r.review_codes)
            assert bool(r.review_reason) == r.needs_review
            assert "NR-" not in (r.review_reason or "")
            if r.kind == "unread_line":
                assert r.needs_review and r.review_codes == ["NR-UNREAD"]
            if r.prelim_flag == "UNKNOWN" or (r.prelim_flag or "").startswith("CRITICAL"):
                assert r.needs_review, (pdf.name, r.name_raw, r.prelim_flag)
    assert total > 60           # three non-trivial reports (39 + ...): the property is checked on real rows


# ── P2 review F7: a possible critical on an ambiguous line is shown before confirm ─────────────────────────────
# An ambiguous row is UNKNOWN, so NR-CRITICAL never fired from the flag, and the engine's own "would be CRITICAL"
# warning was dropped because NR-MULTI "explains" warnings (T20 L3). The chip must say "Looks critical" whenever one
# reading of the line would be critical, by the engine's limits or by Table C, and keep the candidate hint.

LOOKS_CRITICAL = "Looks critical — please verify"


def test_rr28_two_values_one_of_them_critical_shows_looks_critical_and_keeps_the_hint():
    """The review's reproduction: potassium 4.2 and 6.9 before the unit; 6.9 is above Table C's 6.0-6.5 guard band
    (and the engine's 6.0 limit), so one reading is critical. Choosing 4.2 would confirm a normal K."""
    _, r, v = one("Serum Potassium 4.2 6.9 mmol/L 3.5 - 5.1")
    assert r.value_type == "ambiguous" and r.flag == "UNKNOWN", "precondition: no value was chosen"
    assert v.codes == ["NR-CRITICAL", "NR-MULTI"]
    assert v.reasons == [LOOKS_CRITICAL, "Two values on this line (2 candidates)"]


def test_rr29_two_values_neither_critical_has_only_the_candidate_hint():
    assert codes("Serum Potassium 4.2 4.4 mmol/L 3.5 - 5.1") == ["NR-MULTI"]       # both inside 3.5-5.1


def test_rr30_candidate_beyond_table_c_where_the_engine_has_no_limit():
    """pCO2 82 mmHg is above Table C's 60-70 guard band (and the engine's 67 limit, P3 T09)."""
    assert codes("ARTERIAL BLOOD GAS\npCO2 40 82 mmHg 35 - 45")[:2] == ["NR-CRITICAL", "NR-MULTI"]
    assert "NR-CRITICAL" not in codes("ARTERIAL BLOOD GAS\npCO2 40 52 mmHg 35 - 45")  # 52: HIGH, not critical


def test_rr31_candidates_are_converted_as_the_engine_converts_them():
    """Haemoglobin 215 g/L is 21.5 g/dL, above Table C's 21.0; 150 g/L is 15.0 g/dL."""
    assert codes("Haemoglobin 140 215 g/L 130 - 170")[:2] == ["NR-CRITICAL", "NR-MULTI"]
    assert "NR-CRITICAL" not in codes("Haemoglobin 140 150 g/L 130 - 170")


@pytest.mark.parametrize("value, critical", [
    ("7.05", True),     # below Table C's 7.15 and the engine's 7.2: critical if the specimen is blood
    ("7.18", True),     # inside Table C's 7.15-7.25 guard band but below the engine's 7.2 (what its warning says)
    ("7.40", False),    # a normal blood pH
])
def test_rr32_bare_ph_without_specimen_or_range_that_would_be_a_critical_blood_ph(value, critical):
    """A bare "pH" with no blood-gas or urine context and no range is not scored (it could be urine); the engine warns
    "it would be a critical blood pH if the specimen is blood". That reading must reach the chip."""
    _, r, v = one(f"pH {value}")
    assert r.value_type == "ambiguous" and r.analyte_key is None, "precondition: specimen undecidable"
    assert ("NR-CRITICAL" in v.codes) is critical, v.codes
    assert v.needs_review


def test_rr33_non_blood_candidates_never_look_critical():
    """S5: on a fluid specimen the blood analyte is dropped by the floor, so neither the engine's limits nor Table C
    apply to the candidates."""
    p = ParsedRow(name="Serum Potassium", candidates=[4.2, 6.9], unit="mmol/L", ambiguity="2 values", specimen="fluid")
    r = analyze_lab_rows([p], "male", 45).rows[0]
    v = review_verdict(r, RowContext())
    assert "NR-MULTI" in v.codes and "NR-CRITICAL" not in v.codes


def test_rr34_extracted_two_value_line_carries_looks_critical(monkeypatch, tmp_path):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    from app.services import ocr_service
    from app.services.review.extract import extract_report

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    pdf = tmp_path / "f7.pdf"
    c = canvas.Canvas(str(pdf))
    for i, line in enumerate(["BIOCHEMISTRY", "Serum Potassium 4.2 6.9 mmol/L 3.5 - 5.1",
                              "Serum Sodium 139 mmol/L 135 - 145"]):
        c.drawString(60, 780 - 16 * i, line)
    c.save()
    out = extract_report(str(pdf), "lab", "male", 45)
    by = {r.name_raw: r for r in out.rows if r.kind == "row"}
    k = by["Serum Potassium"]
    assert k.prelim_flag == "UNKNOWN" and k.review_codes[:2] == ["NR-CRITICAL", "NR-MULTI"]
    assert k.review_reason.startswith(LOOKS_CRITICAL)
    assert by["Serum Sodium"].review_codes == []


# ── P3 T06: NR-COLUMN is a disagreement, a doubt or a column-read row, never a layout (plans/P3.md 6.3) ─────────

def test_rr_p3_01_nr_column_fires_only_on_disagreement_doubt_or_a_column_row():
    _, r, _ = one("Serum Potassium 4.2 mmol/L 3.5 - 5.1")
    assert "NR-COLUMN" not in review_verdict(r, RowContext()).codes                       # no column reading made
    assert "NR-COLUMN" not in review_verdict(r, RowContext(column_agrees=True)).codes     # the two readings agree
    for ctx in (RowContext(column_agrees=False), RowContext(column_doubt=True), RowContext(origin="column")):
        got = review_verdict(r, ctx)
        assert "NR-COLUMN" in got.codes and got.needs_review, ctx
    # FR-2.1: a disagreement says so in plain words, a column-read row says it was read from columns
    assert "read differently" in dict(zip(review_verdict(r, RowContext(column_agrees=False)).codes,
                                          review_verdict(r, RowContext(column_agrees=False)).reasons))["NR-COLUMN"]


# ── P3 T11: partial printed options (RR-P3 NR-RANGE-PART; plans/P3.md 6.3, S4) ───────────────────────────────────

def test_rr_p3_partial_sex_options_fire_nr_range_part_and_never_borrow_the_registry_range():
    c = codes("Haemoglobin 11.0 g/dL M: 13.0 - 17.0", sex="female", age=40)
    assert "NR-RANGE-PART" in c and "NR-NORANGE" not in c        # the precise reason replaces the generic one
    _, r, v = one("Haemoglobin 11.0 g/dL M: 13.0 - 17.0", sex="female", age=40)
    assert r.flag == "UNKNOWN" and r.range_source == "none" and v.needs_review
    assert any("sex or age not found" in t for t in v.reasons)
    # the option for the patient's own sex is on the page: nothing to flag
    assert "NR-RANGE-PART" not in codes("Haemoglobin 11.0 g/dL M: 13.0 - 17.0 F: 12.0 - 15.5", sex="female", age=40)


def test_rr_p3_age_bands_that_do_not_cover_the_age_fire_nr_range_part():
    c = codes("ALP 120 U/L 1-12 yrs: 150 - 420 13-17 yrs: 50 - 390", sex="male", age=40)
    assert "NR-RANGE-PART" in c


def test_rr_p3_unknown_sex_is_still_nr_norange_not_nr_range_part():
    c = codes("AST 45 U/L M: 10 - 40 F: 8 - 35", sex=None, age=40)
    assert "NR-NORANGE" in c and "NR-RANGE-PART" not in c


def test_rr_p3_a_printed_flag_that_contradicts_the_computed_flag_fires_nr_flag_on_a_normal_row():
    _, r, v = one("25-OH Vitamin D 103 nmol/L 75 - 250 L", sex="male", age=40)
    assert r.flag == "NORMAL" and "NR-FLAG" in v.codes and v.needs_review
