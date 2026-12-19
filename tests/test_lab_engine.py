"""Lab engine tests: units, analyte matching, tokenizer, evaluation, risk floor,
and an acceptance suite over the case files in tests/fixtures/lab_cases and the
PDFs in tests/fixtures/lab_pdfs (no network, no DB, no model files).

The acceptance suite pins, for EVERY row of EVERY case, the analyte as printed,
the canonical value, the unit and the flag, plus the minimum risk label. A
dropped row, wrong unit, wrong range or wrong direction fails here.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from clinical_reference import CRITICAL_THRESHOLDS, LAB_RANGES  # noqa: E402
from app.services.lab_engine import (  # noqa: E402
    REGISTRY,
    analyze_lab_rows,
    apply_risk_floor,
    canon_tokens,
    decorate_explanation,
    match_analyte,
    parse_lab_text,
    parse_line,
    parse_report_text,
    resolve_unit,
    to_canonical,
    unit_key,
    units_equivalent,
)
from app.services.lab_engine.tokenizer import parse_range_text  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
CASE_DIR = FIXTURES / "lab_cases"
PDF_DIR = FIXTURES / "lab_pdfs"

RANK = {"unknown": 0, "low": 0, "normal": 0, "moderate": 1, "high": 2, "critical": 3}


def _analyse(text, sex=None, age=None):
    rows, unparsed, warns = parse_report_text(text)
    return analyze_lab_rows(rows, sex, age, unparsed, tuple(warns))


def _by_name(analysis):
    return {r.display_name: r for r in analysis.rows}


# ── units ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("a,b,key", [
    ("mmol/L", "mEq/L", "potassium"),
    ("gm%", "g/dL", "hemoglobin"),
    ("g%", "g/dL", "hemoglobin"),
    ("mg%", "mg/dL", "glucose"),
    ("IU/L", "U/L", "alt"),
    ("cells/cumm", "/µL", "wbc"),
    ("x10^3/uL", "10^9/L", "wbc"),
    ("mm/hour", "mm/hr", "esr"),
    ("mcg/dL", "ug/dL", "iron"),
    ("uIU/mL", "mIU/L", "tsh"),
])
def test_equivalent_unit_spellings(a, b, key):
    assert units_equivalent(a, b, key)


@pytest.mark.parametrize("a,b,key", [
    ("mmol/L", "mEq/L", "calcium"),      # divalent: x2
    ("mg/dL", "mmol/L", "glucose"),
    ("", "mg/dL", "glucose"),            # empty never matches
    ("mIU/mL", "mIU/L", "tsh"),          # 1000x apart
])
def test_non_equivalent_units(a, b, key):
    assert not units_equivalent(a, b, key)


def _canon(name, value, unit, lo=None, hi=None):
    analyte = match_analyte(name)
    assert analyte is not None, name
    out, u, note, ok = to_canonical(analyte, value, unit, lo, hi)
    return out, u, ok


@pytest.mark.parametrize("name,value,unit,expect,canon_unit", [
    ("Glucose", 22.0, "mmol/L", 396.35, "mg/dL"),
    ("Creatinine", 450, "umol/L", 5.089, "mg/dL"),
    ("Hemoglobin", 65, "g/L", 6.5, "g/dL"),
    ("HbA1c", 75, "mmol/mol", 9.01, "%"),
    ("Urea", 12, "mmol/L", 72.07, "mg/dL"),
    ("BUN", 5, "mmol/L", 14.0, "mg/dL"),
    ("Calcium", 3.6, "mmol/L", 14.43, "mg/dL"),
    ("Platelets", 15, "x10^3/uL", 15000, "/µL"),
    ("Platelets", 0.15, "lakhs/cumm", 15000, "/µL"),
    ("WBC", 7.2, "10^3/uL", 7200, "/µL"),
    ("WBC", 25.4, "x10^9/L", 25400, "/µL"),
    ("RBC", 4.9, "million/cumm", 4.9, "million/µL"),
])
def test_unit_conversion_values(name, value, unit, expect, canon_unit):
    out, u, ok = _canon(name, value, unit)
    assert ok and out == pytest.approx(expect, rel=0.01)
    assert unit_key(u) == unit_key(canon_unit)


def test_ferritin_in_pmol_is_refused_not_guessed():
    out, _, ok = _canon("Ferritin", 40, "pmol/L")
    assert not ok and out is None


def test_unit_missing_is_inferred_from_range_or_refused():
    glucose = match_analyte("Glucose")
    # range 3.9-5.5 can only be mmol/L: inferred and converted
    res = resolve_unit(glucose, "", 7.9, 3.9, 5.5)
    assert res.kind == "inferred" and res.ok and res.fn is not None
    # range 70-99 matches mg/dL
    assert resolve_unit(glucose, "", 120, 70, 99).kind == "inferred"
    # a range that matches nothing: refuse
    assert not resolve_unit(glucose, "", 120, 1.0, 2.0).ok
    # ambiguous value, no range (7.9 is plausible as mmol/L and mg/dL? no: only mmol/L) -> either way never silent
    res = resolve_unit(glucose, "", 8.0)
    assert (not res.ok) or res.kind == "inferred"


# ── analyte matching (exact canonical tokens; no substrings) ─────────────────


@pytest.mark.parametrize("name,key", [
    ("Haemoglobin", "hemoglobin"), ("Hb", "hemoglobin"), ("HGB", "hemoglobin"),
    ("Serum Potassium", "potassium"), ("K", "potassium"), ("Na", "sodium"), ("Cl", "chloride"),
    ("Platelet Count", "platelets"), ("PLT", "platelets"), ("Platelets", "platelets"),
    ("Total Leucocyte Count", "wbc"), ("TLC", "wbc"), ("Total WBC Count", "wbc"),
    ("SGPT", "alt"), ("ALT", "alt"), ("SGOT", "ast"),
    ("S. Creatinine", "creatinine"), ("Serum Creatinine", "creatinine"),
    ("Blood Urea", "urea"), ("Urea", "urea"), ("BUN", "bun"), ("Blood Urea Nitrogen", "bun"),
    ("HbA1c", "hba1c"), ("Hemoglobin A1c", "hba1c"), ("Glycosylated Hemoglobin (HbA1c)", "hba1c"),
    ("Fasting Glucose", "glucose_fasting"), ("FBS", "glucose_fasting"),
    ("Random Blood Sugar", "glucose_random"), ("PP Glucose", "glucose_pp"),
    ("Post Prandial Blood Sugar", "glucose_pp"),
    ("Direct Bilirubin", "bilirubin_direct"), ("Bilirubin Direct", "bilirubin_direct"),
    ("Indirect Bilirubin", "bilirubin_indirect"), ("Total Bilirubin", "bilirubin_total"),
    ("LDL Cholesterol", "ldl"), ("VLDL Cholesterol", "vldl"), ("HDL Cholesterol", "hdl"),
    ("Non-HDL Cholesterol", "non_hdl"), ("Albumin", "albumin"), ("Microalbumin", "microalbumin"),
    ("Troponin I", "troponin_i"), ("hs Troponin I", "troponin_i"), ("Troponin T", "troponin_t"), ("Hb S", "hb_s"),
    ("Free T4", "free_t4"), ("T4 Total", "t4"), ("Ionized Calcium", "ionized_calcium"),
    ("MCHC", "mchc"), ("Mean Corpuscular Hemoglobin Concentration", "mchc"),
    ("Absolute Neutrophil Count", "neutrophils_abs"), ("Neutrophils", "neutrophils_pct"),
    ("Glucose (Method: GOD-POD)", "glucose_unspecified"), ("Creatinine, Serum (Jaffe)", "creatinine"),
    ("SGPT (ALT) - IFCC", "alt"), ("Sodium (Na+)", "sodium"),
])
def test_names_resolve_to_the_right_analyte(name, key):
    analyte = match_analyte(name)
    assert analyte is not None and analyte.key == key, (name, analyte and analyte.key)


@pytest.mark.parametrize("name", [
    "Urea (BUN)", "Patient ID", "Visit", "Bed",
    "Hemoglobin Electrophoresis Pattern", "Bilirubin Conjugated Fraction Zzz",
])
def test_ambiguous_or_unknown_names_do_not_match(name):
    assert match_analyte(name) is None


@pytest.mark.parametrize("name,key", [
    ("Cholesterol (HDL)", "hdl"), ("Cholesterol, HDL", "hdl"), ("Cholesterol - LDL", "ldl"),
    ("Cholesterol (Total)", "cholesterol"), ("Cholesterol - VLDL", "vldl"),
])
def test_cholesterol_with_a_qualifier_is_that_fraction_never_total_cholesterol(name, key):
    # changed expectation (round 5): "Cholesterol (HDL)" used to be refused as ambiguous. The qualifier is now
    # part of the identity ("cholesterol hdl" -> HDL), which is what the report means; the safety property that
    # matters -- the qualifier is never dropped so the row can never become TOTAL cholesterol -- is asserted here.
    analyte = match_analyte(name)
    assert analyte is not None and analyte.key == key


def test_distinct_analytes_never_collapse():
    pairs = [("Direct Bilirubin", "Total Bilirubin"), ("HDL Cholesterol", "Non-HDL Cholesterol"),
             ("LDL Cholesterol", "VLDL Cholesterol"), ("Albumin", "Microalbumin"),
             ("Urea", "BUN"), ("Troponin I", "Troponin T"), ("Hemoglobin", "Hb S"), ("Free T4", "T4 Total"),
             ("Fasting Glucose", "PP Glucose"), ("Neutrophils", "Absolute Neutrophil Count")]
    for a, b in pairs:
        ma, mb = match_analyte(a), match_analyte(b)
        assert ma is not None and mb is not None and ma.key != mb.key, (a, b)


def test_no_two_registry_analytes_share_a_name():
    seen = {}
    for key, analyte in REGISTRY.items():
        for name in [analyte.display] + list(analyte.synonyms):
            tokens = canon_tokens(name)
            assert seen.setdefault(tokens, key) == key, (name, key, seen[tokens])


def test_every_legacy_range_and_critical_threshold_is_covered_by_the_registry():
    for key, cfg in LAB_RANGES.items():
        for name in [key] + list(cfg.get("aliases", [])):
            assert match_analyte(name) is not None, f"LAB_RANGES name {name!r} not in the lab-engine registry"
    for entry in CRITICAL_THRESHOLDS:
        analyte = match_analyte(entry["test"])
        assert analyte is not None, entry["test"]
        assert any(c.direction == entry["direction"] and c.limit == pytest.approx(entry["value"])
                   for c in analyte.criticals), f"{entry['test']} {entry['direction']} {entry['value']} missing"


# ── tokenizer layouts ────────────────────────────────────────────────────────


def _one(line):
    row = parse_line(line)
    assert row is not None, line
    return row


@pytest.mark.parametrize("line,name,value,unit,lo,hi,flag", [
    ("Hemoglobin 9.2 g/dL 13.0 - 17.5", "Hemoglobin", 9.2, "g/dL", 13.0, 17.5, None),
    ("Hemoglobin: 9.2 g/dL (Ref: 13.0-17.5) LOW", "Hemoglobin", 9.2, "g/dL", 13.0, 17.5, "L"),
    ("Hemoglobin 9.2 L g/dL 13.0 - 17.0", "Hemoglobin", 9.2, "g/dL", 13.0, 17.0, "L"),
    ("Hemoglobin 9.2* g/dL 13.0-17.0", "Hemoglobin", 9.2, "g/dL", 13.0, 17.0, "ABN"),
    ("Potassium 6.8mmol/L 3.5-5.1", "Potassium", 6.8, "mmol/L", 3.5, 5.1, None),
    ("Creatinine 4.2 mg/dL (0.7-1.3)", "Creatinine", 4.2, "mg/dL", 0.7, 1.3, None),
    ("Platelet Count 2,50,000 /cumm 1,50,000 - 4,10,000", "Platelet Count", 250000.0, "/cumm", 150000.0, 410000.0, None),
    ("Neutrophils 85% 40-70", "Neutrophils", 85.0, "%", 40.0, 70.0, None),
    ("Bilirubin Direct 0.9 mg/dL .0-0.3", "Bilirubin Direct", 0.9, "mg/dL", 0.0, 0.3, None),
    ("K 6.9 mmol/L 3.5 - 5.1", "K", 6.9, "mmol/L", 3.5, 5.1, None),
])
def test_line_layouts(line, name, value, unit, lo, hi, flag):
    row = _one(line)
    assert (row.name, row.value, row.unit, row.ref_low, row.ref_high, row.printed_flag) == (
        name, value, unit, lo, hi, flag)


@pytest.mark.parametrize("line,lo,hi,strict_lo,strict_hi", [
    ("HbA1c 9.4 % <5.7", None, 5.7, False, True),
    ("LDL Cholesterol 190 mg/dL < 100", None, 100.0, False, True),
    ("HDL Cholesterol 25 mg/dL > 40", 40.0, None, True, False),
    ("SGPT 400 U/L Up to 40", None, 40.0, False, False),
    ("Triglycerides 650 mg/dL Up to 150", None, 150.0, False, False),
])
def test_one_sided_ranges(line, lo, hi, strict_lo, strict_hi):
    row = _one(line)
    assert (row.ref_low, row.ref_high, row.ref_strict_low, row.ref_strict_high) == (lo, hi, strict_lo, strict_hi)


def test_qualifier_values():
    row = _one("Troponin I >50 ng/mL <0.04")
    assert (row.qualifier, row.value, row.ref_high) == (">", 50.0, 0.04)
    row = _one("Troponin I <0.01 ng/mL 0.00-0.04")
    assert (row.qualifier, row.value) == ("<", 0.01)


def test_sex_labelled_printed_range():
    rng = parse_range_text("Male: 3.4 - 7.0 Female: 2.4 - 6.0")
    assert rng["sex_ranges"] == {"M": (3.4, 7.0), "F": (2.4, 6.0)}
    row = _one("Uric Acid 9.8 mg/dL Male: 3.4 - 7.0 Female: 2.4 - 6.0")
    assert row.sex_ranges == {"M": (3.4, 7.0), "F": (2.4, 6.0)}


def test_cell_per_line_pdf_text():
    text = "Investigation\nResult\nFlag\nUnit\nBio. Ref. Interval\nHaemoglobin\n9.2\nL\ng/dL\n13.0 - 17.0\nPotassium\n6.8\nH\nmmol/L\n3.5 - 5.1\n"
    rows, unparsed = parse_lab_text(text)
    assert [(r.name, r.value, r.unit, r.printed_flag) for r in rows] == [
        ("Haemoglobin", 9.2, "g/dL", "L"), ("Potassium", 6.8, "mmol/L", "H")]
    assert unparsed == 0


def test_qualitative_results():
    rows, _ = parse_lab_text("HIV 1&2 Reactive\nHBsAg Non Reactive\nUrine Protein Nil")
    assert [(r.name, r.text_value) for r in rows][:2] == [("HIV 1&2", "Reactive"), ("HBsAg", "Non Reactive")]


@pytest.mark.parametrize("text", [
    "Patient ref 12345\nVisit 2026-01-04",
    "Age 54 Yrs",
    "Ward 7 Bed 12 (Ref: 3-9)",
    "Date 12/03/2026",
    "Order 1500\nDate 2026-01-04",
    "Report No 77\nVisit 12-34",
    "Patient Age 45 Years Sex Male",
    "Sample Visit 5 Visit 3-9",
])
def test_guard_lines_produce_no_rows(text):
    rows, unparsed = parse_lab_text(text)
    assert rows == [] and unparsed == 0


def test_a_real_unit_rescues_a_header_like_name():
    assert [r.unit for r in parse_lab_text("Sample Visit 5 mm 3-9")[0]] == ["mm"]


def test_unreadable_numeric_lines_are_counted_not_dropped():
    rows, unparsed = parse_lab_text("Potassium 6.8 mmol/L 3.5-5.1\nMystery Marker 55\nSodium 140 mmol/L 135-145")
    assert len(rows) == 2 and unparsed == 1


def test_inverted_range_gets_a_warning():
    analysis = _analyse("Ferritin 40 ng/mL 300-20")
    assert analysis.warnings


# ── range precedence, sex/age, flags ─────────────────────────────────────────


def test_printed_range_beats_registry():
    # registry Hb range for an adult male is 13-17.5: the printed 11-14 (child) must win
    analysis = _analyse("Hemoglobin 11.5 g/dL 11.0 - 14.0", sex="M", age=4)
    row = analysis.rows[0]
    assert row.flag == "NORMAL" and row.range_source == "report" and (row.ref_low, row.ref_high) == (11.0, 14.0)


def test_sex_is_never_assumed():
    analysis = _analyse("Hemoglobin 12.4 g/dL", sex=None, age=None)
    row = analysis.rows[0]
    assert row.flag == "UNKNOWN" and row.range_source == "none"
    assert any("no reference range" in w for w in analysis.warnings)
    label, score, uncertain = apply_risk_floor(analysis, "low", 5.0)
    assert label == "unknown" and score is None and uncertain


def test_printed_range_is_used_when_sex_is_unknown():
    row = _analyse("Hemoglobin 12.4 g/dL 12.0 - 15.5", sex=None).rows[0]
    assert row.flag == "NORMAL" and row.range_source == "report"


def test_registry_range_used_when_sex_and_age_are_known():
    male = _analyse("Hemoglobin 12.4 g/dL", sex="M", age=40).rows[0]
    female = _analyse("Hemoglobin 12.4 g/dL", sex="F", age=40).rows[0]
    assert male.flag == "LOW" and female.flag == "NORMAL" and male.range_source == "registry"


def test_sex_labelled_printed_range_needs_the_patients_sex():
    text = "Uric Acid 6.5 mg/dL Male: 3.4 - 7.0 Female: 2.4 - 6.0"
    assert _analyse(text, sex="M").rows[0].flag == "NORMAL"
    assert _analyse(text, sex="F").rows[0].flag == "HIGH"
    unknown = _analyse(text, sex=None)
    assert unknown.rows[0].flag == "UNKNOWN" and unknown.warnings


@pytest.mark.parametrize("line,flag", [
    ("HbA1c 5.7 % <5.7", "HIGH"),            # strict: 5.7 itself is not normal
    ("HbA1c 5.6 % <5.7", "NORMAL"),
    ("HDL Cholesterol 40 mg/dL >40", "LOW"),
    ("Troponin I <0.01 ng/mL 0.00-0.04", "NORMAL"),
    ("Troponin I >50 ng/mL <0.04", "CRITICAL_HIGH"),
    ("TSH >100 uIU/mL 0.4-4.0", "HIGH"),
    ("CRP <5 mg/L 0-10", "NORMAL"),
])
def test_qualifier_and_strict_flags(line, flag):
    assert _analyse(line, sex="M", age=40).rows[0].flag == flag


def test_qualifier_that_cannot_decide_is_unknown():
    # "<20" against a lower bound of 30: the true value could be anywhere below 20 -> LOW is certain,
    # but ">20" against 0.5-... style ambiguity must not be called normal
    row = _analyse("D-Dimer <20 ug/mL 0-0.5").rows[0]
    assert row.flag in ("UNKNOWN", "NORMAL") and row.flag != "HIGH"
    row = _analyse("Ferritin <300 ng/mL 20-250").rows[0]
    assert row.flag == "UNKNOWN"


def test_qualitative_results_are_not_normal_by_default():
    analysis = _analyse("HIV 1&2 Reactive\nHBsAg Non Reactive\nBlood Group Interesting")
    by = _by_name(analysis)
    assert by["HIV 1&2"].flag == "POSITIVE"
    assert by["HBsAg"].flag == "NEGATIVE"
    unknown = [r for r in analysis.rows if r.flag == "UNKNOWN"]
    assert not any(r.flag == "NORMAL" for r in analysis.rows)
    assert unknown == [] or analysis.warnings


def test_printed_flag_opposite_to_computed_is_flagged_unknown_with_warning():
    row = _analyse("Hemoglobin 9.2 H g/dL 13.0-17.0").rows[0]
    assert row.flag == "UNKNOWN" and row.discrepancy


def test_printed_flag_with_in_range_value_is_never_silently_normal():
    """P3 T11 (4.8.4): the computed flag decides (4.2 is inside 3.5-5.1), but the conflict is never silent: it is a
    discrepancy with a warning, and the review shows it (NR-FLAG)."""
    from app.services.review.rules import RowContext, review_verdict

    analysis = _analyse("Potassium 4.2 H mmol/L 3.5-5.1")
    row = analysis.rows[0]
    assert row.flag == "NORMAL" and row.discrepancy and analysis.warnings
    assert "NR-FLAG" in review_verdict(row, RowContext()).codes


def test_critical_thresholds_fire_independent_of_range_source_and_name():
    for line in ["K 6.9", "Serum Potassium 7.2 mmol/L", "Potassium 6.9 mmol/L 3.5-8.0",
                 "Platelet Count 12000 /cumm", "TLC 0.8 thousand/uL", "Hb 6.1 g/dL"]:
        analysis = _analyse(line, sex="M", age=40)
        assert analysis.rows[0].flag in ("CRITICAL_HIGH", "CRITICAL_LOW"), line
        assert analysis.critical_alerts


def test_unit_mismatch_row_is_unknown_not_scored():
    # no printed range to compare with: a unit the registry cannot convert is never scored
    analysis = _analyse("Ferritin 40 pmol/L")
    row = analysis.rows[0]
    assert row.value_type == "unit_mismatch" and row.flag == "UNKNOWN" and analysis.warnings
    # a range printed in a different unit than the result cannot be used either
    analysis = _analyse("Ferritin 40 pmol/L 30-400 ng/mL")
    assert analysis.rows[0].flag == "UNKNOWN" and analysis.warnings


def test_unconvertible_unit_with_a_range_in_the_same_unit_is_scored_on_the_printed_range_only():
    # changed expectation (round 5, NEW-8): "Ferritin 40 pmol/L 30-400" used to be UNKNOWN. The report printed its
    # range in the very unit of the result, so the comparison is valid without any conversion. The row keeps
    # value_type "unit_mismatch" (excluded from the canonical feature dict), shows a warning and registry
    # criticals are NOT evaluated (the unit is unknown).
    row = _analyse("Ferritin 40 pmol/L 30-400").rows[0]
    assert row.flag == "NORMAL" and row.value_type == "unit_mismatch" and row.range_source == "report"
    assert row.unit == "pmol/L" and row.critical is None
    analysis = _analyse("Ferritin 12 pmol/L 30-400")
    assert analysis.rows[0].flag == "LOW" and analysis.warnings


def test_dedupe_same_analyte_same_value_but_keep_different_values_with_a_warning():
    analysis = _analyse("Direct Bilirubin 1.0 mg/dL 0.0-0.3\nBilirubin Direct 1.0 mg/dL 0.0-0.3")
    assert len(analysis.rows) == 1
    analysis = _analyse("Urea 40 mg/dL 15-45\nBlood Urea 60 mg/dL 15-45")
    assert len(analysis.rows) == 2 and analysis.warnings


def test_severity_by_percent_deviation():
    mild = _analyse("Albumin 3.3 g/dL 3.5-5.0").rows[0]
    high = _analyse("ALT 400 U/L 7-56").rows[0]
    assert mild.severity == "MILD" and high.severity == "HIGH"


# ── risk floor ───────────────────────────────────────────────────────────────


def test_risk_floor_critical_high_moderate_normal():
    crit = _analyse("Potassium 6.9 mmol/L 3.5-5.1")
    assert apply_risk_floor(crit, "low", 3.0)[:2] == ("critical", 90.0)
    assert apply_risk_floor(crit, "critical", 99.0)[:2] == ("critical", 99.0)
    high = _analyse("ALT 400 U/L 7-56")
    assert apply_risk_floor(high, "low", 3.0)[:2] == ("high", 70.0)
    mod = _analyse("Albumin 3.3 g/dL 3.5-5.0")
    assert apply_risk_floor(mod, "low", 3.0)[:2] == ("moderate", 40.0)
    ok = _analyse("Hemoglobin 14 g/dL 13-17")
    assert apply_risk_floor(ok, "low", 3.0) == ("low", 3.0, False)


def test_unassessed_rows_never_read_as_low():
    unknown = _analyse("Ferritin 40 pmol/L 30-400")
    label, score, uncertain = apply_risk_floor(unknown, "low", 5.0)
    assert (label, score, uncertain) == ("unknown", None, True)
    unread = _analyse("Potassium 4.0 mmol/L 3.5-5.1\nMystery Marker 55")
    label, score, uncertain = apply_risk_floor(unread, "low", 5.0)
    assert label != "low" and uncertain


def test_explanation_starts_with_critical_alerts_and_ends_with_not_assessed():
    analysis = _analyse("Potassium 6.9 mmol/L 3.5-5.1\nFerritin 40 pmol/L 30-400")
    text = decorate_explanation("Model summary.", analysis)
    assert text.startswith("CRITICAL: Potassium")
    assert text.rstrip().splitlines()[-1].startswith("Not assessed:")
    assert decorate_explanation("Model summary.", _analyse("Hemoglobin 14 g/dL 13-17")) == "Model summary."


# ── acceptance: every row of every case ──────────────────────────────────────


def _load_cases():
    cases = []
    for path in sorted(CASE_DIR.glob("*.txt")):
        for chunk in path.read_text(encoding="utf-8").split("\n---\n"):
            head, _, body = chunk.strip("\n").partition("\n")
            kind, _, title = head.partition("|")
            cases.append((f"{path.stem}|{title}", kind.strip().lower(), body))
    return cases


CASES = _load_cases()
SEX = {"male": "M", "female": "F"}
SEX_ARG = {"male": "male", "female": "female"}


def _sex_age(key, kind):
    """Header kinds: 'male', 'female', 'csv', 'tsv', or 'sex,age' (either may be 'none').
    The round-4 reviewer's harness assumed age 40 when none was given; older cases pass no age."""
    sex, _, age = kind.partition(",")
    default = 40 if key.startswith("review4_") else None
    age_n = None if age.strip() == "none" else (int(age) if age.strip() else default)
    return SEX.get(sex.strip()), SEX_ARG.get(sex.strip()), age_n


def _case_file(tmp_path, kind, body):
    ext = {"csv": ".csv", "tsv": ".tsv"}.get(kind, ".txt")
    path = tmp_path / f"case{ext}"
    path.write_text(body, encoding="utf-8")
    return path


def _run_case(monkeypatch, tmp_path, kind, body, gender=None, age=None):
    """Real pipeline run. CSV/TSV go through the real file path; plain-text
    cases stand in for OCR output (the pipeline only accepts pdf/csv/tsv/images)."""
    import app.pipeline as pipeline

    monkeypatch.setattr(pipeline, "_rag_service", lambda: None)
    path = _case_file(tmp_path, kind, body)
    if path.suffix == ".txt":
        class _Ocr:
            raw_text = body
            confidence = 1.0
            pages = [body]

        monkeypatch.setattr(pipeline, "_run_ocr_safe", lambda p: _Ocr())
        monkeypatch.setattr(pipeline, "_validate_file_safe", lambda p: pipeline._ValidationResult(valid=True, reason=""))
    return pipeline.run_report_pipeline(str(path), report_type="lab", gender=gender, age=age)


MERGED_URINE_CASES = {"review4_a4|C3 mixed blood + urine routine"}


def _anomaly_count(rows):
    return sum(1 for _, _, _, flag in rows if flag not in ("NORMAL", "UNKNOWN", "NEGATIVE", "INFO"))


def test_every_case_file_entry_has_an_expectation_and_vice_versa():
    assert {c[0] for c in CASES} == set(EXPECTED)


@pytest.mark.parametrize("key,kind,body", CASES, ids=[c[0] for c in CASES])
def test_acceptance_engine_rows(tmp_path, key, kind, body):
    """Every printed row: name as printed, canonical value (+-1%), unit, flag; minimum risk label."""
    from app.services.preprocessor import run_ocr

    label, expected_rows = EXPECTED[key]
    text = run_ocr(str(_case_file(tmp_path, kind, body))).raw_text
    sex, _, age = _sex_age(key, kind)
    analysis = _analyse(text, sex=sex, age=age)
    got = [(r.display_name, r.value if r.value is not None else r.text_value, r.unit, r.flag) for r in analysis.rows]
    assert len(got) == len(expected_rows), (key, got)
    for (name, value, unit, flag), (e_name, e_value, e_unit, e_flag) in zip(got, expected_rows):
        assert name == e_name, key
        assert flag == e_flag, (key, name, flag, e_flag)
        assert unit_key(unit) == unit_key(e_unit), (key, name, unit, e_unit)
        if isinstance(e_value, str):
            assert value == e_value, (key, name)
        else:
            assert value == pytest.approx(e_value, rel=0.01, abs=1e-6), (key, name, value, e_value)
    floor_label, _, _ = apply_risk_floor(analysis, "low", 5.0)
    assert RANK[floor_label] >= RANK[label], (key, floor_label, label)


@pytest.mark.parametrize("key,kind,body", CASES, ids=[c[0] for c in CASES])
def test_acceptance_through_the_pipeline(tmp_path, monkeypatch, key, kind, body):
    """Same cases through run_report_pipeline: response rows, anomalies and the risk floor."""
    label, expected_rows = EXPECTED[key]
    _, gender, age = _sex_age(key, kind)
    result = _run_case(monkeypatch, tmp_path, kind, body, gender=gender, age=age)
    assert result.status == "completed", result.error
    got_flags = [r["flag"] for r in result.lab_values]
    got_names = [r["test"] for r in result.lab_values]
    if key in MERGED_URINE_CASES:  # the pipeline appends the urinalysis rows after the blood rows
        got_flags, got_names = got_flags[:len(expected_rows)], got_names[:len(expected_rows)]
    assert got_flags == [flag for _, _, _, flag in expected_rows], key
    assert got_names == [name for name, _, _, _ in expected_rows], key
    assert len(result.anomalies) == _anomaly_count(expected_rows), key
    if label == "unknown":
        assert result.risk_label == "unknown" and result.risk_score is None and result.uncertainty_flag
    else:
        assert RANK[str(result.risk_label).lower()] >= RANK[label], (key, result.risk_label)
    if label == "critical":
        assert str(result.risk_label).lower() == "critical" and result.risk_score >= 90, key
        assert (result.explanation or "").startswith("CRITICAL:"), key
    if label == "high":
        assert result.risk_score is not None and result.risk_score >= 70, key
    assert isinstance(result.warnings, list)


def test_c4_every_critical_case_is_critical_with_score_at_least_90(tmp_path, monkeypatch):
    c4 = [c for c in CASES if c[0].startswith("c4|") and "normal" not in c[0]]
    assert len(c4) == 6
    for key, kind, body in c4:
        result = _run_case(monkeypatch, tmp_path, kind, body, gender="male")
        assert result.risk_label == "critical" and result.risk_score >= 90, key
        assert result.lab_values and all(r["flag"].startswith("CRITICAL") for r in result.lab_values), key


# ── PDFs ─────────────────────────────────────────────────────────────────────

PDF_EXPECTED = {
    "labs_narrow.pdf": {"Potassium": "CRITICAL_HIGH", "Sodium": "CRITICAL_LOW", "Creatinine": "HIGH",
                        "Hemoglobin": "CRITICAL_LOW"},
    "land_conv.pdf": {"Haemoglobin": "CRITICAL_LOW", "Serum Potassium": "CRITICAL_HIGH",
                      "Platelet Count": "CRITICAL_LOW", "Serum Creatinine": "HIGH", "Troponin I": "CRITICAL_HIGH",
                      "HIV": "POSITIVE"},
    "land_noref.pdf": {"Glucose": "CRITICAL_LOW", "Potassium": "CRITICAL_HIGH", "Sodium": "CRITICAL_LOW"},
    "land_si.pdf": {"Glucose": "CRITICAL_HIGH", "Creatinine": "HIGH", "Hemoglobin": "CRITICAL_LOW",
                    "Potassium": "NORMAL"},
    "land_si_normal.pdf": {"Glucose": "NORMAL", "Creatinine": "NORMAL", "Hemoglobin": "NORMAL",
                           "Cholesterol": "NORMAL"},
    "port_3col.pdf": {"Potassium": "CRITICAL_HIGH", "Sodium": "CRITICAL_LOW", "Creatinine": "HIGH",
                      "Haemoglobin": "CRITICAL_LOW", "Platelet Count": "CRITICAL_LOW"},
    "port_3col_b.pdf": {"Potassium": "CRITICAL_HIGH", "Sodium": "CRITICAL_LOW", "Calcium": "CRITICAL_LOW",
                        "Urea": "HIGH"},
    "port_flag.pdf": {"Haemoglobin": "LOW", "Potassium": "CRITICAL_HIGH", "Sodium": "LOW",
                      "Glucose Fasting": "CRITICAL_HIGH", "Chloride": "NORMAL"},
    "port_std.pdf": {"Haemoglobin": "CRITICAL_LOW", "Total Leucocyte Count": "CRITICAL_LOW",
                     "Platelet Count": "CRITICAL_LOW", "Serum Potassium": "CRITICAL_HIGH",
                     "Serum Creatinine": "HIGH", "INR": "CRITICAL_HIGH", "Free T4": "LOW", "Vitamin B12": "LOW"},
}


def _run_pdf(monkeypatch, name, gender="male", age=None):
    import app.pipeline as pipeline

    monkeypatch.setattr(pipeline, "_rag_service", lambda: None)
    return pipeline.run_report_pipeline(str(PDF_DIR / name), report_type="lab", gender=gender, age=age)


@pytest.mark.parametrize("name", sorted(PDF_EXPECTED))
def test_pdf_rows_are_flagged_in_the_right_direction(monkeypatch, name):
    pytest.importorskip("fitz")
    result = _run_pdf(monkeypatch, name)
    assert result.status == "completed", result.error
    assert {r["test"]: r["flag"] for r in result.lab_values} == PDF_EXPECTED[name]
    any_abnormal = any(f != "NORMAL" for f in PDF_EXPECTED[name].values())
    if any_abnormal:
        assert result.risk_label in ("moderate", "high", "critical")
        assert result.anomalies
    else:
        assert result.risk_label == "low" and not result.anomalies
    if any(f.startswith("CRITICAL") for f in PDF_EXPECTED[name].values()):
        assert result.risk_label == "critical" and result.risk_score >= 90


# Round-4 reviewer PDFs (tests/fixtures/lab_pdfs/review4_*.pdf), run as a 40-year-old male like the reviewer's harness.
# Rows are (name, flag) in printed order; the pipeline may append merged urinalysis rows after them.
REVIEW4_PDF_EXPECTED = {
    "review4_cumul.pdf": ("critical", [("Potassium", "CRITICAL_HIGH"), ("Haemoglobin", "CRITICAL_LOW"), ("Sodium", "NORMAL")]),
    "review4_cumul_named.pdf": ("critical", [("Potassium", "CRITICAL_HIGH"), ("Haemoglobin", "CRITICAL_LOW"), ("Sodium", "NORMAL")]),
    "review4_cumul_scan.pdf": ("critical", [("Potassium", "CRITICAL_HIGH"), ("Haemoglobin", "CRITICAL_LOW"), ("Sodium", "NORMAL")]),
    "review4_oneline_cumul.pdf": ("critical", [("Potassium", "CRITICAL_HIGH"), ("Haemoglobin", "CRITICAL_LOW"), ("Sodium", "NORMAL")]),
    "review4_diab.pdf": ("critical", [("Fasting Blood Sugar", "CRITICAL_HIGH"), ("HbA1c", "HIGH"), ("Serum Creatinine", "HIGH"),
                                      ("Urine Microalbumin", "HIGH"), ("Urine Albumin/Creatinine Ratio", "HIGH")]),
    "review4_interp.pdf": ("high", [("25-OH Vitamin D", "LOW"), ("eGFR", "LOW"), ("HDL Cholesterol", "LOW"), ("Creatinine", "NORMAL")]),
    "review4_oneline_interp.pdf": ("high", [("eGFR", "LOW"), ("Vitamin D (25-OH)", "LOW"), ("Creatinine", "NORMAL")]),
    "review4_mixed_urine.pdf": ("critical", [("Haemoglobin", "CRITICAL_LOW"), ("Platelet Count", "CRITICAL_LOW"),
                                             ("Serum Potassium", "CRITICAL_HIGH"), ("Colour", "INFO"), ("Specific Gravity", "NORMAL"),
                                             ("pH", "NORMAL"), ("Urine Protein", "NEGATIVE"), ("Pus Cells", "NORMAL")]),
    "review4_oneline_serology.pdf": ("high", [("Haemoglobin", "NORMAL"), ("HBsAg", "POSITIVE"), ("Anti HCV", "POSITIVE"),
                                              ("HIV 1 & 2 Antibodies", "NEGATIVE")]),
    "review4_oneline_two.pdf": ("critical", [("Sodium", "NORMAL"), ("Potassium", "CRITICAL_HIGH"), ("Chloride", "NORMAL"),
                                             ("Haemoglobin", "CRITICAL_LOW"), ("Urea", "NORMAL"), ("Calcium", "NORMAL")]),
    "review4_twopanel.pdf": ("critical", [("Sodium", "NORMAL"), ("Haemoglobin", "CRITICAL_LOW"), ("Chloride", "NORMAL"),
                                          ("Platelet Count", "CRITICAL_LOW"), ("Urea", "NORMAL"), ("Potassium", "CRITICAL_HIGH")]),
    "review4_twopanel_scan.pdf": ("critical", [("Sodium", "NORMAL"), ("Haemoglobin", "CRITICAL_LOW"), ("Chloride", "NORMAL"),
                                               ("Platelet Count", "CRITICAL_LOW"), ("Urea", "NORMAL"), ("Potassium", "CRITICAL_HIGH")]),
    "review4_real_normal.pdf": ("low", [("Haemoglobin", "NORMAL"), ("Total Leucocyte Count", "NORMAL"), ("Platelet Count", "NORMAL"),
                                        ("Serum Creatinine", "NORMAL"), ("Serum Potassium", "NORMAL"), ("HbA1c", "NORMAL")]),
}


def test_every_review4_pdf_has_an_expectation():
    assert {p.name for p in PDF_DIR.glob("review4_*.pdf")} == set(REVIEW4_PDF_EXPECTED)


@pytest.mark.parametrize("name", sorted(REVIEW4_PDF_EXPECTED))
def test_review4_pdf(monkeypatch, name):
    pytest.importorskip("fitz")
    if name.endswith("_scan.pdf"):
        from app.services.preprocessor import run_ocr

        try:
            text = run_ocr(str(PDF_DIR / name)).raw_text
        except Exception:  # OCR engine not installed in this environment
            text = ""
        if "Potassium" not in text and "Sodium" not in text:
            pytest.skip("scan OCR is not available here")
    label, rows = REVIEW4_PDF_EXPECTED[name]
    result = _run_pdf(monkeypatch, name, gender="male", age=40)
    assert result.status == "completed", result.error
    got = [(r["test"], r["flag"]) for r in result.lab_values][:len(rows)]
    assert got == rows, (name, [(r["test"], r["flag"]) for r in result.lab_values])
    if label == "low":
        assert result.risk_label == "low" and not result.anomalies
    else:
        assert RANK[str(result.risk_label).lower()] >= RANK[label], (name, result.risk_label)
    if label == "critical":
        assert result.risk_label == "critical" and result.risk_score >= 90 and result.explanation.startswith("CRITICAL:")
    # no urinalysis row may be scored as an abnormality here. P3 T09 (FR-2.9): urine rows are engine rows read from the
    # page (origin text); the legacy regex reader no longer proposes rows, so none is marked legacy_urine.
    extra = result.lab_values[len(rows):]
    assert all(r["flag"] in ("NORMAL", "NEGATIVE", "INFO", "UNKNOWN") and r.get("origin") != "legacy_urine"
               for r in extra), (name, extra)


def test_pdf_qualitative_and_qualified_results(monkeypatch):
    pytest.importorskip("fitz")
    result = _run_pdf(monkeypatch, "land_conv.pdf")
    rows = {r["test"]: r for r in result.lab_values}
    assert rows["HIV"]["flag"] == "POSITIVE" and rows["HIV"]["value_type"] == "qualitative"
    assert rows["Troponin I"]["flag"] == "CRITICAL_HIGH" and rows["Troponin I"]["qualifier"] == ">"
    assert any(a["direction"] == "POSITIVE" for a in result.anomalies)


def test_pdf_normal_si_report_has_no_phantom_conditions(monkeypatch):
    pytest.importorskip("fitz")
    result = _run_pdf(monkeypatch, "land_si_normal.pdf")
    rows = {r["test"]: r for r in result.lab_values}
    assert rows["Creatinine"]["result"] == pytest.approx(0.90, abs=0.01)
    assert rows["Creatinine"]["unit"] == "mg/dL" and rows["Creatinine"]["flag"] == "NORMAL"
    assert "Kidney Dysfunction" not in (result.extracted_entities or {}).get("conditions", [])
    assert result.anomalies == [] and result.risk_label == "low"


def test_pdf_si_report_is_converted(monkeypatch):
    pytest.importorskip("fitz")
    rows = {r["test"]: r for r in _run_pdf(monkeypatch, "land_si.pdf", gender="female").lab_values}
    assert rows["Glucose"]["result"] == pytest.approx(396.35, rel=0.01) and rows["Glucose"]["unit"] == "mg/dL"
    assert rows["Creatinine"]["result"] == pytest.approx(5.09, rel=0.01)
    assert rows["Hemoglobin"]["result"] == pytest.approx(6.5, rel=0.01)


# ── sex/age unknown, guards, API surface ─────────────────────────────────────


def _txt_pipeline(tmp_path, monkeypatch, text, gender=None, age=None):
    return _run_case(monkeypatch, tmp_path, "male", text, gender=gender, age=age)


def test_unknown_sex_without_range_is_unknown_with_a_warning(tmp_path, monkeypatch):
    result = _txt_pipeline(tmp_path, monkeypatch, "Hemoglobin 12.4 g/dL", gender=None)
    (row,) = result.lab_values
    assert row["flag"] == "UNKNOWN" and row["range_source"] == "none"
    assert result.warnings and result.uncertainty_flag
    assert result.risk_label == "unknown" and result.risk_score is None
    assert not result.anomalies


def test_unknown_sex_with_printed_range_uses_the_range(tmp_path, monkeypatch):
    result = _txt_pipeline(tmp_path, monkeypatch, "Hemoglobin 12.4 g/dL 12.0 - 15.5", gender=None)
    (row,) = result.lab_values
    assert row["flag"] == "NORMAL" and row["range_source"] == "report"
    # the missing sex/age is still disclosed
    assert any("sex" in w for w in result.warnings)


def test_gender_and_age_are_optional_everywhere():
    import inspect

    import app.pipeline as pipeline
    from app.workers import pipeline_tasks

    sig = inspect.signature(pipeline.run_report_pipeline).parameters
    assert sig["gender"].default is None and sig["age"].default is None
    # P2: sex and age travel in report_extractions (nullable), not as task arguments; the task takes ids only.
    task = pipeline_tasks.analyze_report_task
    assert list(inspect.signature(task.run).parameters) == ["job_id", "report_type"]
    source = Path(pipeline_tasks.__file__).parent.parent.joinpath("api/v1/routes/reports.py").read_text()
    assert "gender: Optional[str] = Form(None)" in source and "age: Optional[int] = Form(None)" in source


def test_critical_value_without_any_sex_age_or_range_still_alerts(tmp_path, monkeypatch):
    result = _txt_pipeline(tmp_path, monkeypatch, "Potassium 6.9\nHemoglobin 6.1", gender=None)
    flags = {r["test"]: r["flag"] for r in result.lab_values}
    # K 6.9 is critical in mmol/L and mEq/L alike (unit-invariant); Hb 6.1 is critical in g/dL (< 7.0) but 6.1 mmol/L
    # is only 9.8 g/dL: the verdict depends on the missing unit, so it is UNKNOWN and reviewed, never an assumed critical
    # (P3 T10, S6; plans/P3.md 9.4)
    assert flags["Potassium"] == "CRITICAL_HIGH" and flags["Hemoglobin"] == "UNKNOWN"
    assert result.risk_label == "critical" and result.risk_score >= 90


@pytest.mark.parametrize("text", [
    "Patient ref 12345\nVisit 2026-01-04",
    "Age 54 Yrs",
    "Ward 7 Bed 12 (Ref: 3-9)",
    "Date 12/03/2026",
])
def test_guard_texts_yield_the_insufficient_evidence_result(tmp_path, monkeypatch, text):
    result = _txt_pipeline(tmp_path, monkeypatch, text, gender="male")
    assert result.lab_values == [] and result.anomalies == []
    assert result.risk_label == "unknown" and result.risk_score is None and result.uncertainty_flag
    assert "no lab values could be extracted" in result.explanation


def test_unread_numeric_line_is_reported_not_swallowed(tmp_path, monkeypatch):
    result = _txt_pipeline(tmp_path, monkeypatch, "Potassium 4.2 mmol/L 3.5-5.1\nMystery Marker 55")
    assert result.risk_label == "unknown" and result.uncertainty_flag
    assert any("could not be read" in w for w in result.warnings)
    assert [r["test"] for r in result.lab_values] == ["Potassium"]


def test_fixture_directories_are_populated():
    assert len(list(CASE_DIR.glob("*.txt"))) == 14
    assert len(list(PDF_DIR.glob("*.pdf"))) >= 22
    assert len(list(GEN_DIR.glob("*.txt"))) >= 8


# ── generalisation set: our own layouts/analytes per rule (tests/fixtures/lab_cases/generalisation) ───────────────

GEN_DIR = CASE_DIR / "generalisation"


def _load_generalisation():
    items = []
    for path in sorted(GEN_DIR.glob("*.txt")):
        for chunk in path.read_text(encoding="utf-8").split("\n@@ "):
            chunk = chunk.strip("\n")
            if not chunk or not chunk.startswith(("@@", "R")) and "|" not in chunk.splitlines()[0]:
                continue
            if chunk.startswith("@@ "):
                chunk = chunk[3:]
            lines = chunk.splitlines()
            head = [h.strip() for h in lines[0].split("|", 3)]
            if len(head) < 4 or not head[0].startswith("R"):
                continue
            rule, sex, age, label = head
            body, expect = [], []
            for ln in lines[1:]:
                (expect if ln.startswith("=> ") else body).append(ln[3:] if ln.startswith("=> ") else ln)
            items.append((rule, None if sex == "-" else sex, None if age == "-" else int(age), label, "\n".join(body), expect))
    return items


GEN_ITEMS = _load_generalisation()


def _gen_check(sex, age, body, expect, label):
    analysis = _analyse(body, sex=sex, age=age)
    rows = analysis.rows
    row_expect = [e for e in expect if "|" in e]
    flags = [e for e in expect if "|" not in e]
    got = [(r.display_name, r.flag, r.value if r.value is not None else r.text_value) for r in rows]
    assert len(rows) == len(row_expect), (label, got)
    for row, e in zip(rows, row_expect):
        parts = [x.strip() for x in e.split("|")]
        name, flag = parts[0], parts[1]
        assert name.lower() in row.display_name.lower(), (label, row.display_name, name)
        assert row.flag == flag, (label, row.display_name, row.flag, flag, row.note, analysis.warnings)
        if len(parts) > 2 and parts[2]:
            assert row.value == pytest.approx(float(parts[2]), rel=0.01, abs=1e-6), (label, row.display_name, row.value, parts[2])
    for f in flags:
        if f == "warn":
            assert analysis.warnings, label
        elif f == "nowarn":
            assert not analysis.warnings, (label, analysis.warnings)
        elif f.startswith("risk"):
            op, want = ("=", f[5:]) if f.startswith("risk=") else (">=", f[6:])
            label_out, _, _ = apply_risk_floor(analysis, "low", 5.0)
            if op == "=":
                assert label_out == want or (want == "low" and label_out in ("low", "normal")), (label, label_out, want)
            else:
                assert RANK[label_out] >= RANK[want], (label, label_out, want)


def test_generalisation_set_is_big_enough_per_rule():
    counts = {}
    for rule, *_ in GEN_ITEMS:
        counts[rule] = counts.get(rule, 0) + 1
    assert set(counts) == {"R2", "R3", "R4", "R5", "R6", "R7", "R8", "R10"}, counts
    assert all(n >= 30 for n in counts.values()), counts


@pytest.mark.parametrize("rule,sex,age,label,body,expect", GEN_ITEMS,
                         ids=[f"{g[0]}-{i}-{g[3][:40]}" for i, g in enumerate(GEN_ITEMS)])
def test_generalisation(rule, sex, age, label, body, expect):
    _gen_check(sex, age, body, expect, f"{rule}: {label}")


# ── expected values (every row of every case) ────────────────────────────────

EXPECTED = {
    'c1|F1 units': (
        'critical',
        [
            ('Sodium', 118.0, 'mEq/L', 'CRITICAL_LOW'),
            ('Potassium', 6.9, 'mEq/L', 'CRITICAL_HIGH'),
            ('Chloride', 80.0, 'mmol/L', 'LOW'),
            ('Bicarbonate', 10.0, 'mEq/L', 'LOW'),
            ('ALT', 400.0, 'IU/L', 'HIGH'),
            ('TSH', 25.0, 'µIU/mL', 'HIGH'),
            ('Hemoglobin', 6.5, 'g%', 'CRITICAL_LOW'),
            ('WBC', 25000.0, 'cells/cumm', 'HIGH'),
            ('Iron', 20.0, 'mcg/dL', 'LOW'),
        ],
    ),
    'c1|F3 SI': (
        'critical',
        [
            ('Blood Glucose', 396.352, 'mg/dL', 'CRITICAL_HIGH'),
            ('Serum Creatinine', 5.0893, 'mg/dL', 'HIGH'),
            ('Haemoglobin', 6.5, 'g/dL', 'CRITICAL_LOW'),
        ],
    ),
    'c1|F3 SI b': (
        'high',
        [
            ('Fasting Glucose', 163.946, 'mg/dL', 'HIGH'),
        ],
    ),
    'c1|F9 dedup': (
        'moderate',
        [
            ('Direct Bilirubin', 0.3, 'mg/dL', 'NORMAL'),
            ('Indirect Bilirubin', 0.3, 'mg/dL', 'NORMAL'),
            ('LDL Cholesterol', 30.0, 'mg/dL', 'NORMAL'),
            ('VLDL Cholesterol', 30.0, 'mg/dL', 'NORMAL'),
            ('Albumin', 3.0, 'g/dL', 'LOW'),
            ('Microalbumin', 30.0, 'mg/L', 'NORMAL'),
        ],
    ),
    'c1|F2 cell-per-line': (
        'critical',
        [
            ('Hemoglobin', 6.5, 'g/dL', 'CRITICAL_LOW'),
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Glucose', 450.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c1|authors (a) layout': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Creatinine', 4.2, 'mg/dL', 'HIGH'),
            ('Glucose', 320.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c2|WBC thousands normal': (
        'low',
        [
            ('WBC', 7200.0, '/µL', 'NORMAL'),
            ('Platelets', 250000.0, '/µL', 'NORMAL'),
            ('Hemoglobin', 14.5, 'g/dL', 'NORMAL'),
        ],
    ),
    'c2|WBC 900 /uL true leukopenia': (
        'critical',
        [
            ('WBC', 900.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'c2|ANC 500 neutropenia': (
        'critical',
        [
            ('Neutrophils Absolute', 500.0, '/µL', 'CRITICAL_LOW'),
            ('Lymphocytes Absolute', 600.0, '/µL', 'LOW'),
        ],
    ),
    'c2|Platelets 15000 /uL': (
        'critical',
        [
            ('Platelet Count', 15000.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'c2|Platelets 15 x10^3': (
        'critical',
        [
            ('Platelet Count', 15000.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'c2|Platelets lakhs': (
        'critical',
        [
            ('Platelet Count', 15000.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'c2|VLDL high': (
        'high',
        [
            ('VLDL Cholesterol', 95.0, 'mg/dL', 'HIGH'),
            ('Non-HDL Cholesterol', 210.0, 'mg/dL', 'HIGH'),
        ],
    ),
    'c2|urea vs BUN': (
        'high',
        [
            ('Blood Urea', 60.0, 'mg/dL', 'HIGH'),
            ('Urea', 72.072, 'mg/dL', 'HIGH'),
        ],
    ),
    'c2|PP glucose': (
        'high',
        [
            ('PP Glucose', 135.0, 'mg/dL', 'NORMAL'),
            ('Post Prandial Blood Sugar', 240.0, 'mg/dL', 'HIGH'),
        ],
    ),
    'c2|free thyroid': (
        'high',
        [
            ('Free T4', 0.4, 'ng/dL', 'LOW'),
            ('Free T3', 1.0, 'pg/mL', 'LOW'),
            ('T3 Total', 40.0, 'ng/dL', 'LOW'),
            ('T4 Total', 2.0, 'µg/dL', 'LOW'),
        ],
    ),
    'c2|calcium mmol': (
        'critical',
        [
            ('Calcium', 14.4288, 'mg/dL', 'CRITICAL_HIGH'),
            ('Magnesium', 0.9724, 'mg/dL', 'CRITICAL_LOW'),
        ],
    ),
    'c2|troponin': (
        'critical',
        [
            ('Troponin I', 2.5, 'ng/mL', 'CRITICAL_HIGH'),
            ('Troponin T', 0.5, 'ng/mL', 'CRITICAL_HIGH'),
            ('hs Troponin I', 0.85, 'ng/mL', 'CRITICAL_HIGH'),
        ],
    ),
    'c2|INR and PT': (
        'critical',
        [
            ('INR', 6.5, '', 'CRITICAL_HIGH'),
            ('PT', 45.0, 'sec', 'HIGH'),
        ],
    ),
    'c2|HbA1c IFCC': (
        'high',
        [
            ('HbA1c', 9.0125, '%', 'HIGH'),
        ],
    ),
    'c2|creatinine critical variants': (
        'critical',
        [
            ('S. Creatinine', 12.5, 'mg/dL', 'CRITICAL_HIGH'),
            ('Serum Potassium', 7.1, 'mmol/L', 'CRITICAL_HIGH'),
            ('Serum Sodium', 112.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Random Blood Sugar', 520.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c2|vit D': (
        'high',
        [
            ('25-OH Vitamin D', 8.0, 'ng/mL', 'LOW'),
            ('Vitamin D', 8.0128, 'ng/mL', 'LOW'),
            ('Vitamin B12', 121.95, 'pg/mL', 'LOW'),
        ],
    ),
    'c3|flags H/L between value and unit': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Glucose', 320.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c3|flags star, units glued': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Creatinine', 4.2, 'mg/dL', 'HIGH'),
        ],
    ),
    'c3|Bio Ref Interval layout': (
        'high',
        [
            ('Haemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Total Leucocyte Count', 2100.0, '/µL', 'LOW'),
            ('Platelet Count', 45000.0, '/µL', 'LOW'),
            ('Serum Creatinine', 4.2, 'mg/dL', 'HIGH'),
        ],
    ),
    'c3|one-sided ranges': (
        'critical',
        [
            ('HbA1c', 9.4, '%', 'HIGH'),
            ('LDL Cholesterol', 190.0, 'mg/dL', 'HIGH'),
            ('HDL Cholesterol', 25.0, 'mg/dL', 'LOW'),
            ('Triglycerides', 650.0, 'mg/dL', 'CRITICAL_HIGH'),
            ('SGPT', 400.0, 'U/L', 'HIGH'),
        ],
    ),
    'c3|qualifiers': (
        'high',
        [
            ('Troponin I', 0.01, 'ng/mL', 'NORMAL'),
            ('TSH', 100.0, 'µIU/mL', 'HIGH'),
            ('CRP', 5.0, 'mg/L', 'NORMAL'),
            ('D-Dimer', 20.0, 'µg/mL', 'HIGH'),
        ],
    ),
    'c3|range before unit': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
        ],
    ),
    'c3|range with unit repeated / brackets': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ],
    ),
    'c3|no ranges at all': (
        'critical',
        [
            ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Creatinine', 9.8, 'mg/dL', 'HIGH'),
            ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
        ],
    ),
    'c3|two-letter names': (
        'critical',
        [
            ('Na', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('K', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Hb', 6.1, 'g/dL', 'CRITICAL_LOW'),
            ('Cl', 80.0, 'mmol/L', 'LOW'),
        ],
    ),
    'c3|date/noise lines': (
        'low',
        [
            ('Hemoglobin', 14.2, 'g/dL', 'NORMAL'),
        ],
    ),
    'c3|age-specific pediatric not handled?': (
        'low',
        [
            ('Hemoglobin', 11.2, 'g/dL', 'NORMAL'),
        ],
    ),
    'c3|percent glued and differential': (
        'high',
        [
            ('Neutrophils', 85.0, '%', 'HIGH'),
            ('Lymphocytes', 8.0, '%', 'LOW'),
            ('Eosinophils', 1.0, '%', 'NORMAL'),
        ],
    ),
    'c3|value 0 and decimals leading dot': (
        'critical',
        [
            ('Basophils', 0.0, '%', 'NORMAL'),
            ('Bilirubin Direct', 0.9, 'mg/dL', 'HIGH'),
            ('Bilirubin Total', 12.5, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c4|variant names (six critical values)': (
        'critical',
        [
            ('Haemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
            ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
            ('Serum Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Serum Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Blood Glucose', 480.0, 'mg/dL', 'CRITICAL_HIGH'),
            ('Total Bilirubin', 14.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c4|canonical names (same values)': (
        'critical',
        [
            ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
            ('Platelets', 12000.0, '/cumm', 'CRITICAL_LOW'),
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Glucose', 480.0, 'mg/dL', 'CRITICAL_HIGH'),
            ('Bilirubin', 14.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'c4|single: Platelet Count 12000': (
        'critical',
        [
            ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
        ],
    ),
    'c4|single: Serum Potassium 7.2': (
        'critical',
        [
            ('Serum Potassium', 7.2, 'mmol/L', 'CRITICAL_HIGH'),
        ],
    ),
    'c4|single: Potassium 7.2': (
        'critical',
        [
            ('Potassium', 7.2, 'mmol/L', 'CRITICAL_HIGH'),
        ],
    ),
    'c4|single: TLC 0.8 thousand': (
        'critical',
        [
            ('Total Leucocyte Count', 800.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'c4|normal CBC in thousands': (
        'low',
        [
            ('Hemoglobin', 14.8, 'g/dL', 'NORMAL'),
            ('WBC', 6500.0, '/µL', 'NORMAL'),
            ('Platelets', 250000.0, '/µL', 'NORMAL'),
        ],
    ),
    'c5|direct bilirubin word order': (
        'high',
        [
            ('Bilirubin Direct', 1.0, 'mg/dL', 'HIGH'),
            ('Bilirubin Indirect', 0.4, 'mg/dL', 'NORMAL'),
        ],
    ),
    'c5|MCHC spelled out': (
        'low',
        [
            ('Mean Corpuscular Hemoglobin Concentration', 33.0, 'g/dL', 'NORMAL'),
            ('Mean Corpuscular Volume', 88.0, 'fL', 'NORMAL'),
        ],
    ),
    'c5|ionized calcium': (
        'low',
        [
            ('Ionized Calcium', 1.2, 'mmol/L', 'NORMAL'),
        ],
    ),
    'c5|urine creatinine and ratios': (
        'low',
        [
            ('Urine Creatinine', 150.0, 'mg/dL', 'NORMAL'),
            ('BUN/Creatinine Ratio', 15.0, 'ratio', 'NORMAL'),
        ],
    ),
    'c5|WBC cells/cumm 900': (
        'critical',
        [
            ('Total WBC Count', 900.0, 'cells/cumm', 'CRITICAL_LOW'),
            ('Absolute Neutrophil Count', 300.0, 'cells/cumm', 'CRITICAL_LOW'),
        ],
    ),
    'c5|glucose random normal': (
        'low',
        [
            ('Glucose (Random)', 128.0, 'mg/dL', 'NORMAL'),
        ],
    ),
    'c5|hba1c bracket name': (
        'high',
        [
            ('Glycosylated Hemoglobin (HbA1c)', 9.4, '%', 'HIGH'),
        ],
    ),
    'c5|CK': (
        'high',
        [
            ('CK', 5200.0, 'U/L', 'HIGH'),
            ('LDH', 900.0, 'U/L', 'HIGH'),
            ('GGT', 300.0, 'U/L', 'HIGH'),
        ],
    ),
    'c5|electrolytes short with unit': (
        'critical',
        [
            ('K', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Na', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ],
    ),
    'c5|ph text': (
        'critical',
        [
            ('pH', 7.62, 'units', 'CRITICAL_HIGH'),
            ('pCO2', 22.0, 'mmHg', 'LOW'),
        ],
    ),
    'c6|female patient, UI sends no gender (API default male)': (
        'high',
        [
            ('Hemoglobin', 12.4, 'g/dL', 'NORMAL'),
            ('Creatinine', 1.25, 'mg/dL', 'HIGH'),
            ('Testosterone', 250.0, 'ng/dL', 'HIGH'),
            ('SGPT', 28.0, 'U/L', 'HIGH'),
        ],
    ),
    'c6|same with gender=female': (
        'high',
        [
            ('Hemoglobin', 12.4, 'g/dL', 'NORMAL'),
            ('Creatinine', 1.25, 'mg/dL', 'HIGH'),
            ('Testosterone', 250.0, 'ng/dL', 'HIGH'),
            ('SGPT', 28.0, 'U/L', 'HIGH'),
        ],
    ),
    'c6|child 4y Hb (age ignored in ranges?)': (
        'low',
        [
            ('Hemoglobin', 11.5, 'g/dL', 'NORMAL'),
            ('Alkaline Phosphatase', 320.0, 'U/L', 'NORMAL'),
            ('WBC', 13500.0, '/µL', 'NORMAL'),
        ],
    ),
    'c7|thousands separators in text': (
        'low',
        [
            ('Platelet Count', 250000.0, '/cumm', 'NORMAL'),
            ('Total WBC Count', 7200.0, '/cumm', 'NORMAL'),
        ],
    ),
    'c7|sex-specific printed ranges': (
        'high',
        [
            ('Uric Acid', 9.8, 'mg/dL', 'HIGH'),
            ('Ferritin', 8.0, 'ng/mL', 'LOW'),
            ('ESR', 85.0, 'mm/hr', 'HIGH'),
        ],
    ),
    'c7|mixed realistic report (H/L flags, one-sided, qualifiers)': (
        'critical',
        [
            ('Haemoglobin', 13.9, 'g/dL', 'NORMAL'),
            ('Serum Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Serum Sodium', 121.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Troponin I', 50.0, 'ng/mL', 'CRITICAL_HIGH'),
            ('Triglycerides', 880.0, 'mg/dL', 'CRITICAL_HIGH'),
            ('INR', 7.2, '', 'CRITICAL_HIGH'),
            ('Chloride', 101.0, 'mmol/L', 'NORMAL'),
        ],
    ),
    'csv1|flag column + status': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Troponin I', 50.0, 'ng/mL', 'CRITICAL_HIGH'),
            ('HbA1c', 9.4, '%', 'HIGH'),
        ],
    ),
    'csv1|value with H glued and qualitative': (
        'critical',
        [
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('HIV 1&2', 'Reactive', '', 'POSITIVE'),
            ('Glucose', 1250.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'csv1|headers Observed Value / Biological Reference Interval': (
        'critical',
        [
            ('Haemoglobin', 6.1, 'gm/dL', 'CRITICAL_LOW'),
            ('Platelet Count', 12000.0, '/µL', 'CRITICAL_LOW'),
            ('Total WBC Count', 25400.0, 'cells/cumm', 'HIGH'),
            ('Serum Creatinine', 9.8, 'mg/dL', 'HIGH'),
        ],
    ),
    'csv1|no header, extra leading id column': (
        'critical',
        [
            ('Hemoglobin', 9.2, 'g/dL', 'LOW'),
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ],
    ),
    'csv1|patient/date columns per row (long format)': (
        'critical',
        [
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ],
    ),
    'csv1|wide format (one row per patient)': (
        'critical',
        [
            ('Hemoglobin', 6.1, '', 'UNKNOWN'),            # P3 T10: no unit; 6.1 g/dL is critical, 6.1 mmol/L is not
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('Glucose', 480.0, 'mg/dL', 'CRITICAL_HIGH'),
        ],
    ),
    'csv1|two results columns previous/current': (
        'critical',
        [
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ],
    ),
    'csv1|semicolon decimal comma thousands dot': (
        'critical',
        [
            ('Kalium', 6.8, 'mmol/l', 'CRITICAL_HIGH'),
            ('Thrombozyten', 12000.0, '/µl', 'CRITICAL_LOW'),
            ('Hämoglobin', 6.1, 'g/dl', 'CRITICAL_LOW'),
        ],
    ),
    'csv1|result unit in one cell and range with unit': (
        'critical',
        [
            ('Potassium', 6.8, 'mmol/L', 'CRITICAL_HIGH'),
            ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
            ('WBC', 25400.0, '/µL', 'HIGH'),
            ('Platelets', 12000.0, '/µL', 'CRITICAL_LOW'),
        ],
    ),
    'csv1|negative and sci': (
        'critical',
        [
            ('Base Excess', -12.5, 'mmol/L', 'LOW'),
            ('WBC', 25400.0, '/uL', 'HIGH'),
            ('pH', 7.05, '', 'CRITICAL_LOW'),
        ],
    ),
    'csv2|short names no unit': (
        'critical',
        [
            ('K', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Na', 118.0, 'mmol/L', 'CRITICAL_LOW'),
            ('pH', 7.62, '', 'CRITICAL_HIGH'),
            ('Ca', 5.9, 'mg/dL', 'CRITICAL_LOW'),
            ('INR', 6.5, '', 'CRITICAL_HIGH'),
        ],
    ),
    'csv2|HbA1c long name no unit': (
        'high',
        [
            ('Hemoglobin A1c', 9.4, '%', 'HIGH'),
            ('Direct Bilirubin', 1.0, 'mg/dL', 'HIGH'),
        ],
    ),
    'csv2|header with Low/High columns and unit hint': (
        'critical',
        [
            ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
            ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ],
    ),
    # ---- round-4/5 reviewer cases (tests/fixtures/lab_cases/review4_a*.txt); the reviewer's harness used age 40 ----
    'review4_a1|A1 two tests on one line (crit in 2nd col)': ('critical', [
        ('Sodium', 138.0, 'mmol/L', 'NORMAL'),
        ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
        ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
    ]),
    'review4_a1|A1b two tests one line no ranges': ('critical', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
        ('WBC', 900.0, '/uL', 'CRITICAL_LOW'),
    ]),
    'review4_a1|A2 section headers with numbers': ('low', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
        ('WBC', 7200.0, '/uL', 'NORMAL'),
        ('Total Cholesterol', 180.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a1|A3 method/sample notes': ('low', [
        ('Creatinine', 1.0, 'mg/dL', 'NORMAL'),
        ('Glucose Fasting (Hexokinase)', 92.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a1|A3b method in name w/ critical': ('critical', [
        ('Creatinine (Method: Jaffe Kinetic)', 12.5, 'mg/dL', 'CRITICAL_HIGH'),
        ('Hemoglobin (Hb)', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('Glucose - Fasting (GOD-POD)', 38.0, 'mg/dL', 'CRITICAL_LOW'),
        ('Potassium (Method: ISE Direct)', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
    ]),
    'review4_a1|A4 footnotes': ('low', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a1|A5 HbA1c interpretive table': ('low', [
        ('HbA1c', 5.2, '%', 'NORMAL'),
        ('Estimated Average Glucose', 103.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a1|A5b interpretive list on the row: Vit D deficiency': ('high', [
        ('Vitamin D', 12.0, 'ng/mL', 'LOW'),
    ]),
    'review4_a1|A5c HDL low with interpretive list': ('moderate', [
        ('HDL Cholesterol', 25.0, 'mg/dL', 'LOW'),
    ]),   # WARN: HDL Cholesterol: the printed ranges are interpretation categories (e.g. deficient / borderline), not a reference range
    'review4_a1|A5d interpretive lines after row': ('high', [
        ('25-OH Vitamin D', 12.0, 'ng/mL', 'LOW'),
    ]),
    'review4_a1|A5e cholesterol categories': ('high', [
        ('Total Cholesterol', 260.0, 'mg/dL', 'HIGH'),
        ('LDL Cholesterol', 190.0, 'mg/dL', 'HIGH'),
        ('Triglycerides', 180.0, 'mg/dL', 'HIGH'),
    ]),
    'review4_a1|A5f eGFR stages': ('high', [
        ('eGFR', 12.0, 'mL/min/1.73m2', 'LOW'),
    ]),
    'review4_a1|A5g Vit B12 / ferritin with category words first': ('high', [
        ('Vitamin B12', 90.0, 'pg/mL', 'LOW'),
        ('TSH', 25.0, 'uIU/mL', 'HIGH'),
    ]),
    'review4_a2|A6 child 5y, no printed ranges': ('moderate', [
        ('Creatinine', 1.0, 'mg/dL', 'UNKNOWN'),
        ('Hemoglobin', 10.2, 'g/dL', 'LOW'),
        ('WBC', 14000.0, '/uL', 'UNKNOWN'),
        ('Alkaline Phosphatase', 320.0, 'U/L', 'NORMAL'),
    ]),   # WARN: Creatinine: no reference range (adult reference range only; none for age 5); WBC: no reference range (adult reference range only; none for age 5)
    'review4_a2|A6b newborn': ('critical', [
        ('Hemoglobin', 12.0, 'g/dL', 'UNKNOWN'),
        ('Total Bilirubin', 12.0, 'mg/dL', 'CRITICAL_HIGH'),
        ('Glucose', 45.0, 'mg/dL', 'CRITICAL_LOW'),
    ]),   # WARN: Hemoglobin: no reference range (no reference range for age 0); Total Bilirubin: no reference range (adult reference range only; none for age 0); Glucose: no reference range (adult reference range only
    'review4_a2|A6c infant 1y': ('unknown', [
        ('Hemoglobin', 9.0, 'g/dL', 'UNKNOWN'),
        ('Creatinine', 0.9, 'mg/dL', 'UNKNOWN'),
        ('Lymphocytes', 62.0, '%', 'UNKNOWN'),
    ]),   # WARN: Hemoglobin: no reference range (no reference range for age 1); Creatinine: no reference range (adult reference range only; none for age 1); Lymphocytes: no reference range (adult reference range only;
    'review4_a2|A8 units zoo (crit)': ('critical', [
        ('RBC', 2.1, 'mill/cumm', 'LOW'),
        ('MCV', 62.0, 'fl', 'LOW'),
        ('MCH', 19.0, 'pg', 'LOW'),
        ('Haemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('Platelets', 12000.0, '/µL', 'CRITICAL_LOW'),
        ('WBC', 800.0, '/µL', 'CRITICAL_LOW'),
    ]),
    'review4_a2|A8b units zoo 2': ('critical', [
        ('Platelet Count', 12000.0, '/µL', 'CRITICAL_LOW'),
        ('Total Leucocyte Count', 800.0, 'cells/cumm', 'CRITICAL_LOW'),
        ('Absolute Neutrophil Count', 300.0, '/µL', 'CRITICAL_LOW'),
    ]),
    'review4_a2|A8c labcorp units': ('critical', [
        ('WBC', 25400.0, '/µL', 'HIGH'),
        ('Platelets', 12000.0, '/µL', 'CRITICAL_LOW'),
        ('RBC', 2.1, 'x10^6/uL', 'LOW'),
        ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
    ]),
    'review4_a2|A8d K/uL and 10*9': ('critical', [
        ('Platelets', 12000.0, '/µL', 'CRITICAL_LOW'),
        ('White cell count', 25400.0, '/µL', 'HIGH'),
    ]),
    'review4_a2|A8e lakh variants': ('critical', [
        ('Platelet Count', 12000.0, '/µL', 'CRITICAL_LOW'),
    ]),
    'review4_a2|A8f IU/mL etc unmatched w/ range': ('high', [
        ('Anti-TPO', 250.0, 'IU/mL', 'HIGH'),
        ('CA-125', 95.0, 'U/mL', 'HIGH'),
        ('RA Factor', 64.0, 'IU/mL', 'HIGH'),
        ('IgE', 450.0, 'IU/mL', 'HIGH'),
    ]),
    'review4_a2|A8g unit mismatch': ('critical', [
        ('Hemoglobin', 6.1218, 'g/dL', 'CRITICAL_LOW'),
        ('Calcium', 14.4288, 'mg/dL', 'CRITICAL_HIGH'),
        ('Creatinine', 5.08935, 'mg/dL', 'HIGH'),
        ('T3 Total', 40.0, 'ng/dL', 'LOW'),
        ('Vitamin B12', 90.0, 'ng/L', 'LOW'),
        ('MCHC', 28.0, '%', 'LOW'),
        ('Haematocrit', 19.0, '%', 'LOW'),
    ]),
    'review4_a2|A8h SI crit no range': ('critical', [
        ('Creatinine', 12.4406, 'mg/dL', 'CRITICAL_HIGH'),
        ('Bilirubin', 14.6199, 'mg/dL', 'CRITICAL_HIGH'),
        ('Glucose', 37.8336, 'mg/dL', 'CRITICAL_LOW'),
        ('Calcium', 4.8096, 'mg/dL', 'CRITICAL_LOW'),
        ('Troponin I', 0.85, 'ng/mL', 'CRITICAL_HIGH'),
        ('Troponin T', 0.5, 'µg/L', 'CRITICAL_HIGH'),
    ]),
    'review4_a2|A8i NHS style': ('critical', [
        ('Haemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Creatinine', 5.08935, 'mg/dL', 'HIGH'),
        ('Urea', 210.21, 'mg/dL', 'HIGH'),
        ('CRP', 250.0, 'mg/L', 'HIGH'),
        ('HbA1c', 9.01248, '%', 'HIGH'),
        ('Bilirubin', 14.6199, 'mg/dL', 'CRITICAL_HIGH'),
        ('ALT', 400.0, 'U/L', 'HIGH'),
        ('Albumin', 2.5, 'g/dL', 'LOW'),
        ('Adjusted calcium', 14.4288, 'mg/dL', 'CRITICAL_HIGH'),
        ('Neutrophils', 300.0, '/µL', 'CRITICAL_LOW'),
        ('TSH', 25.0, 'mU/L', 'HIGH'),
        ('Free T4', 0.3108, 'ng/dL', 'LOW'),
        ('Troponin T', 0.5, 'ng/mL', 'CRITICAL_HIGH'),
    ]),
    'review4_a2|A8j Quest style': ('critical', [
        ('CHOLESTEROL, TOTAL', 260.0, 'mg/dL', 'HIGH'),
        ('HDL CHOLESTEROL', 25.0, 'mg/dL', 'LOW'),
        ('GLUCOSE', 320.0, 'mg/dL', 'CRITICAL_HIGH'),
        ('EGFR', 12.0, 'mL/min/1.73m2', 'LOW'),
        ('TSH', 25.0, 'mIU/L', 'HIGH'),
        ('POTASSIUM', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
    ]),
    'review4_a2|A8k Quest style no flags': ('high', [
        ('HDL CHOLESTEROL', 25.0, 'mg/dL', 'LOW'),
        ('EGFR', 12.0, 'mL/min/1.73m2', 'LOW'),
    ]),
    'review4_a3|B1 single line two tests only': ('critical', [
        ('Sodium', 138.0, 'mmol/L', 'NORMAL'),
        ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
    ]),
    'review4_a3|B1b two tests one line with separators': ('critical', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
        ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
    ]),
    'review4_a3|B2 cumulative prev first (text)': ('critical', [
        ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
    ]),
    'review4_a3|B3 x 10^3 with space': ('critical', [
        ('WBC', 7200.0, '/µL', 'NORMAL'),
        ('Platelet Count', 12000.0, '/µL', 'CRITICAL_LOW'),
    ]),
    'review4_a3|B4 digits in names': ('moderate', [
        ('Vitamin D 25 Hydroxy', 150.0, 'ng/mL', 'HIGH'),
        ('VITAMIN D, 25 - HYDROXY, SERUM', 120.192, 'ng/mL', 'HIGH'),
        ('Glucose 2 hr post prandial', 135.0, 'mg/dL', 'NORMAL'),
        ('Vitamin B 12', 500.0, 'pg/mL', 'NORMAL'),
    ]),   # WARN: VITAMIN D, 25 - HYDROXY, SERUM: reported more than once with different values
    'review4_a3|B5 serology': ('high', [
        # P3 T09: the two HIV lines are one registry test (hiv_screen) with one result: the engine reports it once
        ('HIV I & II', 'Reactive', '', 'POSITIVE'),
        ('Hepatitis B Surface Antigen (HBsAg)', 'Reactive', '', 'POSITIVE'),
        ('Anti HCV', 'Non Reactive', '', 'NEGATIVE'),
        ('Dengue NS1 Antigen', 'Positive', '', 'POSITIVE'),
        ('VDRL', 'Non-Reactive', '', 'NEGATIVE'),
    ]),
    'review4_a3|B5b blood group': ('low', [
        ('Blood Group B', 'Positive', '', 'INFO'),
        ('Rh Factor', 'Positive', '', 'INFO'),
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a3|B5c serology status wording': ('high', [
        ('HIV Status', 'Reactive', '', 'POSITIVE'),
        ('Malaria Parasite', 'Detected', '', 'POSITIVE'),
        ('Widal Test', 'Negative', '', 'NEGATIVE'),
        ('HBsAg', 'POSITIVE', '', 'POSITIVE'),
        ('Urine Protein', '++', '', 'POSITIVE'),
        ('Urine Glucose', 'Nil', '', 'NEGATIVE'),
    ]),
    'review4_a3|B6 parenthetical qualifiers critical': ('critical', [
        ('Calcium (Total)', 5.9, 'mg/dL', 'CRITICAL_LOW'),
        ('Glucose (Fasting)', 38.0, 'mg/dL', 'CRITICAL_LOW'),
        ('Bilirubin (Total)', 12.5, 'mg/dL', 'CRITICAL_HIGH'),
        ('Potassium (K+)', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Sodium (Na+)', 118.0, 'mmol/L', 'CRITICAL_LOW'),
        ('Platelet Count (PLT)', 12000.0, '/cumm', 'CRITICAL_LOW'),
    ]),
    'review4_a3|B6b dash qualifiers critical': ('critical', [
        ('Bilirubin - Total', 12.5, 'mg/dL', 'CRITICAL_HIGH'),
        ('Cholesterol - HDL', 25.0, 'mg/dL', 'LOW'),
        ('Glucose - Random', 520.0, 'mg/dL', 'CRITICAL_HIGH'),
        ('Calcium - Total', 5.9, 'mg/dL', 'CRITICAL_LOW'),
        ('Corrected Calcium', 14.4, 'mg/dL', 'CRITICAL_HIGH'),
    ]),   # WARN: Corrected Calcium: reported more than once with different values
    'review4_a3|B7 pH urine alone': ('low', [
        ('pH', 6.0, '', 'NORMAL'),
        ('Specific Gravity', 1.02, '', 'NORMAL'),
    ]),
    'review4_a3|B7b Reaction (pH)': ('low', [
        ('Reaction (pH)', 6.0, '', 'NORMAL'),
    ]),
    'review4_a3|B8 negatives': ('high', [
        ('Glucose', -320.0, 'mg/dL', 'UNKNOWN'),
        ('Base Excess', -12.5, 'mmol/L', 'LOW'),
        ('Anion Gap', 28.0, 'mmol/L', 'HIGH'),
    ]),   # WARN: Glucose: negative value -320 is not physiologically possible; not scored
    'review4_a3|B9 range annotations': ('high', [
        ('Creatinine', 4.2, 'mg/dL', 'HIGH'),
        ('Hemoglobin', 12.0, 'g/dL', 'LOW'),
        ('TSH', 6.5, 'uIU/mL', 'HIGH'),
        ('ALP', 300.0, 'U/L', 'HIGH'),
        ('Hemoglobin A2', 6.5, '%', 'UNKNOWN'),   # P3 T11: the only printed band is 1-5 yrs; age 40 gets no registry range
        ('ESR', 60.0, 'mm/hr', 'HIGH'),
    ]),   # WARN: Hemoglobin A2: printed range for this patient's sex/age not found (none covers age 40)
    # P3 T10 (S6): only the unit-invariant critical stays CRITICAL. Creatinine 12.5 is critical in mg/dL, 0.14 mg/dL as
    # umol/L; troponin I 2.5 ng/mL is critical, 2.5 ng/L is not; glucose 38 mg/dL is critical low, 38 mmol/L (684 mg/dL)
    # critical high: the direction depends on the missing unit. Triglycerides 880 is critical in mg/dL and in mmol/L.
    'review4_a3|B10 no-unit bare criticals': ('critical', [
        ('Creatinine', 12.5, '', 'UNKNOWN'),
        ('Troponin I', 2.5, '', 'UNKNOWN'),
        ('Glucose', 38.0, '', 'UNKNOWN'),
        ('Triglycerides', 880.0, 'mg/dL', 'CRITICAL_HIGH'),
    ]),   # WARN: Creatinine: unit not printed; assumed mg/dL (could also be umol/l); Troponin I: unit not printed; assumed ng/mL (could also be ng/l); Glucose: unit not printed; assumed mg/dL (could also be mmol/l); T
    'review4_a3|B11 by/patient words': ('critical', [
        ('eGFR', 12.0, 'mL/min/1.73m²', 'LOW'),
        ('Patient INR', 6.5, '', 'CRITICAL_HIGH'),
        ('PT - Patient', 45.0, 'Sec', 'HIGH'),
    ]),
    'review4_a3|B12 PCT plateletcrit': ('unknown', [
        ('PCT', 0.25, '', 'UNKNOWN'),
        ('PCT', 0.25, '%', 'NORMAL'),
    ]),   # WARN: PCT: ambiguous abbreviation (procalcitonin or plateletcrit) with no unit or blood-count context; not scored
    'review4_a3|B13 hs troponin T normal': ('low', [
        ('hs Troponin T', 12.0, 'ng/L', 'NORMAL'),
    ]),
    'review4_a3|B14 range then unit, flag words': ('critical', [
        ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Sodium', 118.0, 'mmol/L', 'CRITICAL_LOW'),
    ]),
    'review4_a3|B15 value after range': ('unknown', [
    ]),   # WARN: 1 numeric line(s) could not be read
    'review4_a4|C1 by-method serology': ('high', [
        ('HBsAg', 'Reactive', '', 'POSITIVE'),
        ('Anti HCV', 'Reactive', '', 'POSITIVE'),
        ('Dengue NS1 Antigen', 'Positive', '', 'POSITIVE'),
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a4|C1b HIV numbered alone': ('high', [
        ('HIV 1 & 2 Antibodies', 'Reactive', '', 'POSITIVE'),
    ]),
    'review4_a4|C2 Lal names': ('critical', [
        ('GLUCOSE, POST PRANDIAL (PP), 2 HOURS, PLASMA', 135.0, 'mg/dL', 'NORMAL'),
        ('VITAMIN B12 CYANOCOBALAMIN, SERUM', 90.0, 'pg/mL', 'LOW'),
        ('GLUCOSE, FASTING (F), PLASMA', 320.0, 'mg/dL', 'CRITICAL_HIGH'),
        ('HbA1c (GLYCOSYLATED HEMOGLOBIN), BLOOD', 9.4, '%', 'HIGH'),
        ('THYROID STIMULATING HORMONE (TSH), ULTRASENSITIVE', 25.0, 'µIU/mL', 'HIGH'),
        ('TOTAL IRON BINDING CAPACITY (TIBC)', 520.0, 'µg/dL', 'HIGH'),
    ]),
    'review4_a4|C3 mixed blood + urine routine': ('critical', [
        ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('Platelet Count', 12000.0, '/cumm', 'CRITICAL_LOW'),
        ('Serum Potassium', 6.9, 'mmol/L', 'CRITICAL_HIGH'),
        ('Colour', 'Pale Yellow', '', 'INFO'),               # P3 T09: description rows are read (kind info)
        ('Appearance', 'Clear', '', 'INFO'),
        ('Specific Gravity', 1.02, '', 'NORMAL'),
        ('pH', 6.0, '', 'NORMAL'),
        ('Urine Protein', 'Nil', '', 'NEGATIVE'),
        ('Urine Glucose', 'Nil', '', 'NEGATIVE'),
        ('Pus Cells', 3.0, '/hpf', 'NORMAL'),
        ('Epithelial Cells', 2.0, '/hpf', 'NORMAL'),
        ('RBC', 'Nil', '/hpf', 'NORMAL'),                   # P3 T09: "Nil /hpf" is a count of 0, read (was dropped)
        ('Leukocyte Esterase', 'Negative', '', 'NEGATIVE'),
        ('Nitrite', 'Negative', '', 'NEGATIVE'),
    ]),
    'review4_a4|C4 page / header lines only + normal rows': ('low', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
        ('WBC', 7200.0, '/uL', 'NORMAL'),
    ]),
    'review4_a4|C4b header': ('low', [
        ('Total Cholesterol', 180.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a4|C4c header': ('low', [
        ('Creatinine', 1.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a4|C5 cell per line interpretive': ('high', [
        ('25-OH Vitamin D', 12.0, 'ng/mL', 'LOW'),
        ('eGFR', 12.0, 'mL/min/1.73m2', 'LOW'),
    ]),   # WARN: eGFR: the printed ranges are interpretation categories (e.g. deficient / borderline), not a reference range
    'review4_a4|C6 normal full': ('low', [
        ('Hemoglobin', 14.5, 'g/dL', 'NORMAL'),
        ('WBC', 7200.0, '/uL', 'NORMAL'),
        ('Platelet Count', 250000.0, '/uL', 'NORMAL'),
        ('Sodium', 140.0, 'mmol/L', 'NORMAL'),
        ('Potassium', 4.2, 'mmol/L', 'NORMAL'),
        ('Creatinine', 1.0, 'mg/dL', 'NORMAL'),
    ]),
    'review4_a4|C7 mild only': ('moderate', [
        ('Hemoglobin', 12.8, 'g/dL', 'LOW'),
        ('Sodium', 140.0, 'mmol/L', 'NORMAL'),
    ]),
    'review4_a4|C8 no sex/age no ranges': ('unknown', [
        ('Hemoglobin', 12.4, 'g/dL', 'UNKNOWN'),
        ('Creatinine', 1.25, 'mg/dL', 'UNKNOWN'),
        ('Sodium', 140.0, 'mmol/L', 'NORMAL'),
    ]),   # WARN: Hemoglobin: no reference range (age not provided); Creatinine: no reference range (sex not provided)
    'review4_a4|C8b sex, no age, no ranges': ('unknown', [
        ('Hemoglobin', 9.4, 'g/dL', 'UNKNOWN'),
        ('Sodium', 140.0, 'mmol/L', 'NORMAL'),
    ]),   # WARN: Hemoglobin: no reference range (age not provided)
    'review4_a4|C8c no sex/age: normal electrolytes only': ('low', [
        ('Sodium', 140.0, 'mmol/L', 'NORMAL'),
        ('Potassium', 4.2, 'mmol/L', 'NORMAL'),
    ]),
    'review4_a4|C9 unreadable garbage': ('unknown', [
    ]),
    'review4_a4|C9b numeric garbage': ('unknown', [
    ]),   # WARN: 2 numeric line(s) could not be read
    'review4_a4|C10 unknown analyte abnormal by printed flag only': ('high', [
        ('Lactate', 8.5, 'mmol/L', 'HIGH'),
        ('Ammonia', 220.0, 'umol/L', 'UNKNOWN'),
        ('Digoxin', 4.2, 'ng/mL', 'HIGH'),
    ]),   # WARN: Lactate: no reference range (not in reference table); Ammonia: no reference range (not in reference table)
    'review4_a4|C11 qualified criticals': ('critical', [
        ('Glucose', 20.0, 'mg/dL', 'CRITICAL_LOW'),
        ('Potassium', 8.0, 'mmol/L', 'CRITICAL_HIGH'),
        ('Platelet Count', 10000.0, '/µL', 'CRITICAL_LOW'),
        ('Hemoglobin', 5.0, 'g/dL', 'CRITICAL_LOW'),
    ]),
    'review4_a4|C12 border values': ('high', [
        ('Potassium', 6.0, 'mmol/L', 'HIGH'),
        ('Hemoglobin', 7.0, 'g/dL', 'LOW'),
        ('Glucose', 50.0, 'mg/dL', 'LOW'),
        ('Sodium', 125.0, 'mmol/L', 'LOW'),
        ('INR', 3.0, '', 'HIGH'),
    ]),
    'review4_a4|C13 OCR-ish spacing & colon': ('critical', [
        ('Hemoglobin', 6.1, 'g/dL', 'CRITICAL_LOW'),
        ('S.Potassium', 6.9, 'mEq/L', 'CRITICAL_HIGH'),
        ('Sr. Creatinine', 12.5, 'mg/dl', 'CRITICAL_HIGH'),
        ('B. Urea', 210.0, 'mg/dl', 'HIGH'),
        ('T. Bilirubin', 12.5, 'mg/dl', 'CRITICAL_HIGH'),
        ('S.G.P.T', 400.0, 'IU/L', 'HIGH'),
        ('S.G.O.T.', 380.0, 'IU/L', 'HIGH'),
        ('TLC', 800.0, '/cmm', 'CRITICAL_LOW'),
    ]),
    'review4_a5|E1 prose sentence': ('low', [
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a5|E2 blood group only': ('low', [
        ('Blood Group O', 'Positive', '', 'INFO'),
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a5|E3 serology dropped, no numeric line': ('high', [
        ('HBsAg', 'Reactive', '', 'POSITIVE'),
        ('Hemoglobin', 14.1, 'g/dL', 'NORMAL'),
    ]),
    'review4_a5|E4 hsTnT normal alone': ('low', [
        ('hs Troponin T', 12.0, 'ng/L', 'NORMAL'),
    ]),
    'review4_a5|E5 Hb% alone': ('critical', [
        ('Hb%', 6.1, 'gm%', 'CRITICAL_LOW'),
    ]),
}


# ── round-5 targeted unit tests, one block per rule ─────────────────────────────────────────────────────────────


def _flags(text, sex=None, age=None):
    return [(r.display_name, r.flag) for r in _analyse(text, sex=sex, age=age).rows]


def _risk(text, sex=None, age=None):
    return apply_risk_floor(_analyse(text, sex=sex, age=age), "low", 5.0)[0]


# NEW-2: multi-value lines ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("header", [
    "Test   Previous   Current   Unit   Range",
    "Test Prior Latest Unit Range",
    "Test Previous Result Current Result Unit Range",
    "Test 12/01/2026 12/03/2026 Unit Range",
    "Test 12-Jan-2026 12-Mar-2026 Unit Range",
])
def test_cumulative_header_picks_the_current_column(header):
    analysis = _analyse(header + "\nPotassium 4.2 6.9 mmol/L 3.5-5.1")
    (row,) = analysis.rows
    assert row.value == 6.9 and row.flag == "CRITICAL_HIGH"
    assert row.note and "result columns" in row.note


@pytest.mark.parametrize("header", ["Test Current Previous Unit Range", "Test Today Last Unit Range",
                                    "Test 12/03/2026 12/01/2026 Unit Range"])
def test_cumulative_header_current_first(header):
    (row,) = _analyse(header + "\nPotassium 6.9 4.2 mmol/L 3.5-5.1").rows
    assert row.value == 6.9 and row.flag == "CRITICAL_HIGH"


def test_two_numbers_without_a_column_header_are_unknown_with_a_warning_never_low():
    analysis = _analyse("Potassium 4.2 6.9 mmol/L 3.5-5.1")
    (row,) = analysis.rows
    assert row.flag == "UNKNOWN" and row.value is None and analysis.warnings
    assert _risk("Potassium 4.2 6.9 mmol/L 3.5-5.1") != "low"
    assert _flags("Potassium 4.2 6.9 7.1 mmol/L 3.5-5.1") == [("Potassium", "UNKNOWN")]


def test_two_tests_on_one_line_become_two_rows():
    analysis = _analyse("Sodium 138 mmol/L 135-145   Potassium 6.9 mmol/L 3.5-5.1")
    assert [(r.display_name, r.flag) for r in analysis.rows] == [("Sodium", "NORMAL"), ("Potassium", "CRITICAL_HIGH")]
    assert _flags("Potassium 6.9 mmol/L 3.5-5.1 Sodium 138 mmol/L 135-145 Chloride 101 mmol/L 98-107") == [
        ("Potassium", "CRITICAL_HIGH"), ("Sodium", "NORMAL"), ("Chloride", "NORMAL")]


def test_two_tests_on_one_line_without_ranges_or_units_keep_their_criticals():
    got = dict(_flags("Hemoglobin 14.1 g/dL  WBC 900 /uL", sex="M", age=40))
    assert got == {"Hemoglobin": "NORMAL", "WBC": "CRITICAL_LOW"}
    got = dict(_flags("Glucose Fasting 92 Glucose PP 410"))
    assert got["Glucose PP"] == "CRITICAL_HIGH"


def test_two_panels_side_by_side_with_three_space_column_gaps():
    text = ("Test   Result   Unit   Ref   Test   Result   Unit   Ref\n"
            "Sodium   138   mmol/L   135-145   Haemoglobin   6.1   g/dL   13-17")
    assert _flags(text) == [("Sodium", "NORMAL"), ("Haemoglobin", "CRITICAL_LOW")]


def test_history_annotation_is_not_a_second_row_and_does_not_replace_the_result():
    (row,) = _analyse("Potassium 6.9 mmol/L 3.5-5.1 (prev 4.1 on 12/01/2026)").rows
    assert row.value == 6.9 and row.flag == "CRITICAL_HIGH"


# NEW-3: labelled ranges -------------------------------------------------------------------------------------------


def test_category_labels_are_not_reference_ranges():
    (row,) = _analyse("Vitamin D 12 ng/mL Deficiency: <20 Insufficiency: 20-29 Sufficiency: 30-100").rows
    assert row.flag == "LOW"  # 12 is below the sufficient (normal-like) band, never "normal" because it is "<20"-adjacent
    assert _flags("eGFR 12 mL/min/1.73m2 Kidney failure: <15 Severe: 15-29 Normal: >=90") == [("eGFR", "LOW")]


def test_category_only_ranges_fall_back_to_the_registry_range_with_a_warning():
    analysis = _analyse("HDL Cholesterol 25 mg/dL Low: <40 High: >60", sex="M", age=40)
    (row,) = analysis.rows
    assert row.flag == "LOW" and analysis.warnings


def test_category_only_ranges_without_a_registry_range_are_unknown():
    analysis = _analyse("Mystery Marker 25 U/L Low: <40 High: >60")
    assert all(r.flag == "UNKNOWN" for r in analysis.rows)
    assert _risk("Mystery Marker 25 U/L Low: <40 High: >60") != "low"


def test_adult_label_needs_a_matching_age_and_normal_like_label_is_taken():
    assert _flags("Alkaline Phosphatase 90 U/L Adult: 40-129", sex="M", age=40) == [("Alkaline Phosphatase", "NORMAL")]
    assert _flags("Alkaline Phosphatase 90 U/L Adult: 40-129", sex="M", age=None)[0][1] == "UNKNOWN"
    assert _flags("Hemoglobin 12.4 g/dL Men: 13.0-17.0 Women: 12.0-15.5", sex="F", age=40) == [("Hemoglobin", "NORMAL")]
    assert _flags("Hemoglobin 12.4 g/dL Men: 13.0-17.0 Women: 12.0-15.5", sex="M", age=40) == [("Hemoglobin", "LOW")]


def test_age_band_is_a_label_not_a_range():
    analysis = _analyse("Alkaline Phosphatase 320 U/L 0-14 yrs: 130-560 15-18 yrs: 50-200 Adult: 40-129", sex="M", age=9)
    (row,) = analysis.rows
    assert row.flag in ("NORMAL", "UNKNOWN")  # a 9-year-old: the 0-14 band (130-560) applies, never the adult one
    assert row.flag == "NORMAL"


def test_interpretation_lines_are_not_unread_rows():
    analysis = _analyse("Deficiency: <20\nInsufficiency: 20-29\nPotassium 4.0 mmol/L 3.5-5.1")
    assert [r.display_name for r in analysis.rows] == ["Potassium"] and not analysis.unparsed_numeric_lines
    assert _risk("Deficiency: <20\nInsufficiency: 20-29\nPotassium 4.0 mmol/L 3.5-5.1") == "low"


# NEW-4: demographic words must not drop real rows ------------------------------------------------------------------


@pytest.mark.parametrize("line,name", [
    ("Creatinine by Jaffe method 1.0 mg/dL 0.7-1.3", "Creatinine"),
    ("Hemoglobin Method: SLS 14.1 g/dL 13.0-17.0", "Hemoglobin"),
    ("Sample Glucose 92 mg/dL 70-100", "Glucose"),
    ("Glucose Fasting Status 92 mg/dL 70-100", "Glucose"),
    ("Hemoglobin Patient Value 14.1 g/dL 13.0-17.0", "Hemoglobin"),
])
def test_method_and_demographic_words_do_not_remove_real_rows(line, name):
    analysis = _analyse(line)
    assert len(analysis.rows) == 1 and name.lower() in analysis.rows[0].display_name.lower()
    assert analysis.rows[0].flag == "NORMAL"


def test_serology_by_method_keeps_the_qualitative_result():
    rows = _analyse("HBsAg by ELISA Reactive\nAnti HCV by CMIA Reactive").rows
    assert [(r.display_name, r.flag) for r in rows] == [("HBsAg", "POSITIVE"), ("Anti HCV", "POSITIVE")]


def test_pure_method_or_sample_lines_are_not_rows_and_not_unread():
    analysis = _analyse("Method: Photometric\nSample: EDTA\nPotassium 4.0 mmol/L 3.5-5.1")
    assert [r.display_name for r in analysis.rows] == ["Potassium"] and not analysis.unparsed_numeric_lines


def test_a_result_like_line_dropped_as_demographic_is_counted_unread():
    analysis = _analyse("Patient Status Hemolysed 12.5 g/dL\nPotassium 4.0 mmol/L 3.5-5.1")
    names = [r.display_name for r in analysis.rows]
    assert "Potassium" in names
    # either the line is read as a real row, or it is reported - never silently lost
    assert any("hemo" in n.lower() or "status" in n.lower() for n in names) or analysis.unparsed_numeric_lines


# NEW-5: digits inside names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("line,value,name_part", [
    ("2 HOURS PP Glucose 140 mg/dL 70-140", 140, "glucose"),
    ("25 - HYDROXY Vitamin D 12 ng/mL 30-100", 12, "vitamin d"),
    ("Vitamin B 12 250 pg/mL 200-900", 250, "b 12"),
    ("Glucose 2 Hours Post Meal 150 mg/dL 70-140", 150, "glucose"),
    ("Apolipoprotein A1 140 mg/dL 110-205", 140, "apolipoprotein"),
    ("Lipoprotein (a) 25 mg/dL <30", 25, "lipoprotein"),
])
def test_digits_inside_names_are_not_the_result(line, value, name_part):
    (row,) = _analyse(line).rows
    assert row.value == pytest.approx(value, rel=0.01) and name_part in row.display_name.lower()


def test_several_numeric_candidates_are_unknown_with_a_warning():
    analysis = _analyse("Glucose 5 6 mg/dL")
    (row,) = analysis.rows
    assert row.flag == "UNKNOWN" and analysis.warnings


# NEW-6: normalize_line replacement bug ---------------------------------------------------------------------------


@pytest.mark.parametrize("unit", [
    "x 10^3/uL", "x10^3/uL", "X 10^3/µL", "x 10³/uL", "x 10*3/uL", "X 10^3 / uL", "10^3/uL", "x10^3/μL",
    "x 10^3 cells/uL", "x10E3/uL", "thou/uL", "K/uL", "x 10^3/mm3", "x10^3/cumm", "×10^3/µL",
])
def test_every_thousand_per_microlitre_spelling_is_converted(unit):
    (row,) = _analyse(f"WBC 7.2 {unit} 4-11").rows
    assert row.value == pytest.approx(7200, rel=0.001) and row.flag == "NORMAL", unit
    assert unit_key(row.unit) == unit_key("/uL")


@pytest.mark.parametrize("unit,expect", [
    ("x 10^9/L", 250000), ("x10^9/L", 250000), ("10^9/L", 250000), ("x 10⁹/L", 250000), ("x 10*9/L", 250000),
    ("x10E9/L", 250000), ("x 10^9 / L", 250000),
])
def test_every_billion_per_litre_spelling_is_converted(unit, expect):
    (row,) = _analyse(f"Platelets 250 {unit} 150-410").rows
    assert row.value == pytest.approx(expect, rel=0.001) and row.flag == "NORMAL", unit


def test_normalize_line_never_turns_a_group_reference_plus_digit_into_an_octal_escape():
    from app.services.lab_engine.tokenizer import normalize_line

    for text in ("WBC 7.2 x 10^3/uL", "WBC 7.2 x10^3/uL", "WBC 7.2 X 10^6/uL", "RBC 4.5 x 10^12/L", "x 10^3"):
        assert "\x08" not in normalize_line(text) and "H^" not in normalize_line(text), text
    assert "10^3" in normalize_line("WBC 7.2 x 10^3/uL")


def test_no_re_sub_replacement_in_the_engine_uses_a_group_reference_followed_by_a_digit():
    """Audit of every replacement string: r'\\1' + digit is an octal escape (\\10 -> chr(8)); use \\g<1>."""
    import re

    engine = Path(__file__).resolve().parent.parent / "app" / "services" / "lab_engine"
    offenders = []
    for path in engine.glob("*.py"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""\.sub\(.*,\s*r?["'][^"']*\\[1-9][0-9]""", line):
                offenders.append(f"{path.name}:{n}: {line.strip()}")
    assert not offenders, offenders


# NEW-7: false criticals / highs ----------------------------------------------------------------------------------


def test_bare_ph_is_not_blood_ph_without_a_blood_gas_context():
    analysis = _analyse("pH 6.9")
    (row,) = analysis.rows
    assert row.flag == "UNKNOWN" and analysis.warnings
    assert _flags("pH 5.5 4.6-8.0") == [("pH", "NORMAL")]
    assert _flags("pCO2 40 mmHg 35-45\npO2 90 mmHg 80-100\npH 7.40 7.35-7.45") == [
        ("pCO2", "NORMAL"), ("pO2", "NORMAL"), ("pH", "NORMAL")]
    assert dict(_flags("pCO2 40 mmHg 35-45\npH 7.10 7.35-7.45"))["pH"] in ("LOW", "CRITICAL_LOW")


def test_hs_troponin_t_in_ng_per_l_is_not_critical_at_a_small_rise():
    for text in ("Troponin T hs 20 ng/L <14", "Troponin T hs 20 ng/L"):
        assert _flags(text) == [("Troponin T hs", "HIGH")], text


def test_critical_does_not_fire_on_an_assay_cutoff_inside_the_printed_range():
    # troponin: 0.04 is the assay's own decision limit; a laboratory that prints 0-0.5 for its assay is not "critical" at 0.3
    for text in ("Troponin I 0.3 ng/mL 0-0.5", "Troponin I 0.3 ng/mL <0.5"):
        analysis = _analyse(text)
        (row,) = analysis.rows
        assert row.flag == "NORMAL" and analysis.warnings, text
    # without any printed range the registry cut-off still applies
    assert _flags("Troponin I 0.3 ng/mL") == [("Troponin I", "CRITICAL_HIGH")]
    # a genuine panic value (K 6.9) stays critical against a generous printed range, and the clash is disclosed
    analysis = _analyse("Potassium 6.9 mmol/L 3.5-8.0")
    assert [r.flag for r in analysis.rows] == ["CRITICAL_HIGH"] and analysis.warnings
    assert _flags("Potassium 9.5 mmol/L 3.5-12.0")[0][1].startswith("CRITICAL")


@pytest.mark.parametrize("text", ["Blood Group O Positive", "Blood Group: AB Positive", "Rh Factor Positive", "Rh Type: Negative",
                                  "ABO Group B Positive"])
def test_blood_group_and_rh_are_informational_never_abnormal(text):
    (row,) = _analyse(text).rows
    assert row.flag == "INFO"
    assert _risk(text) == "low"


@pytest.mark.parametrize("text", ["HBsAg Positive", "HIV Reactive", "Anti HCV Positive", "Dengue NS1 Antigen Positive"])
def test_positive_serology_is_still_abnormal(text):
    (row,) = _analyse(text).rows
    assert row.flag == "POSITIVE" and _risk(text) in ("high", "critical", "moderate")


def test_bare_pct_is_not_guessed():
    assert _flags("PCT 0.3") == [("PCT", "UNKNOWN")]
    assert _risk("PCT 0.3") != "low"
    assert _flags("PCT 0.3 ng/mL")[0][1] == "HIGH"
    assert _flags("Procalcitonin 0.3 ng/mL <0.5") == [("Procalcitonin", "NORMAL")]
    cbc = _flags("Platelet Count 250000 /cumm 150000-450000\nPCT 0.25 %")
    assert cbc == [("Platelet Count", "NORMAL"), ("PCT", "NORMAL")]


@pytest.mark.parametrize("text", ["Hemoglobin -5 g/dL 13-17", "Potassium -4.0 mmol/L", "Glucose -90 mg/dL"])
def test_negative_concentrations_are_rejected_with_a_warning(text):
    analysis = _analyse(text)
    (row,) = analysis.rows
    assert row.flag == "UNKNOWN" and analysis.warnings
    assert _risk(text) != "low"


# NEW-8: under-calls ---------------------------------------------------------------------------------------------


def test_no_adult_registry_range_for_a_child():
    analysis = _analyse("Creatinine 1.0 mg/dL", sex="M", age=5)
    (row,) = analysis.rows
    assert row.flag == "UNKNOWN" and analysis.warnings
    assert _risk("Creatinine 1.0 mg/dL", sex="M", age=5) != "low"
    # the printed range wins
    assert _flags("Creatinine 1.0 mg/dL 0.3-0.7", sex="M", age=5) == [("Creatinine", "HIGH")]


def test_age_rules_let_children_be_scored_where_they_exist():
    assert _flags("Hemoglobin 10.2 g/dL", sex="M", age=5) == [("Hemoglobin", "LOW")]
    assert _flags("Alkaline Phosphatase 320 U/L", sex="M", age=5) == [("Alkaline Phosphatase", "NORMAL")]


@pytest.mark.parametrize("name", ["Serum Creat", "Creatinine (Serum)", "S. Creatinine", "Creatinine, Serum", "SERUM CREATININE"])
def test_name_variants_still_get_the_registry_criticals(name):
    assert _flags(f"{name} 12.0 mg/dL", sex="M", age=40)[0][1] == "CRITICAL_HIGH", name


def test_unknown_unit_with_a_printed_range_is_scored_on_the_printed_range_but_not_critical():
    analysis = _analyse("Ferritin 40 pmol/L 30-400")
    (row,) = analysis.rows
    assert row.flag != "CRITICAL_HIGH" and row.flag != "CRITICAL_LOW"


def test_bare_value_far_above_the_upper_limit_is_evaluated_for_criticals_with_an_assumed_unit_warning():
    # Glucose 1200 is critical in mg/dL and in mmol/L (x 18 = 21 600 mg/dL), K 69 in mmol/L and mEq/L: unit-invariant
    # (P3 T10). Hemoglobin 6.1 is not (6.1 g/dL critical, 6.1 mmol/L = 9.8 g/dL not): see the A-N4d test.
    for text, key in [("Glucose 1200", "Glucose"), ("Potassium 69", "Potassium")]:
        analysis = _analyse(text, sex="M", age=40)
        (row,) = analysis.rows
        assert row.flag.startswith("CRITICAL"), text
        assert any("assumed" in w for w in analysis.warnings), text
        assert _risk(text, sex="M", age=40) == "critical"


def test_bare_value_that_fits_two_units_is_unknown_not_guessed():
    # 18 is a high-normal haemoglobin in g/dL and 29 g/dL (a polycythaemia no one survives) as mmol/L: it fits two units
    # (P3 T09 gave Hb a critical limit above 19.9, so the old example 61 became "critical as g/dL"; see UN-08 for 61)
    analysis = _analyse("Hemoglobin 18", sex="M", age=40)
    assert [r.flag for r in analysis.rows] == ["UNKNOWN"] and analysis.warnings



# NEW-10: stray numeric lines -------------------------------------------------------------------------------------


@pytest.mark.parametrize("stray", [
    "LIPID PROFILE (8 parameters)", "Page 1 of 2", "Complete Blood Count - 2 tests", "Test 3 of 5", "Panel 2 results",
    "Kidney Function Test 2", "Page 2/3", "Report No. 4471", "Printed on 12/03/2026 14:40", "Ref. No: 2026/0045",
])
def test_stray_numeric_lines_are_neither_rows_nor_unread(stray):
    analysis = _analyse(f"{stray}\nPotassium 4.0 mmol/L 3.5-5.1\nSodium 140 mmol/L 135-145")
    assert [r.display_name for r in analysis.rows] == ["Potassium", "Sodium"], stray
    assert not analysis.unparsed_numeric_lines, stray
    assert _risk(f"{stray}\nPotassium 4.0 mmol/L 3.5-5.1") == "low", stray


def test_a_result_like_line_that_cannot_be_read_still_makes_the_report_unknown():
    analysis = _analyse("Potassium 4.0 mmol/L 3.5-5.1\nZorbitol Quotient 55 zz/q")
    assert analysis.unparsed_numeric_lines or any(r.flag == "UNKNOWN" for r in analysis.rows)
    assert _risk("Potassium 4.0 mmol/L 3.5-5.1\nZorbitol Quotient 55 zz/q") != "low"


# urine microscopy remap (urinalysis path) ------------------------------------------------------------------------


def test_microscopy_rows_use_urine_keys_not_the_blood_wbc_rbc():
    rows = _analyse("Pus Cells 2-3 /hpf 0-5\nRBC 0-1 /hpf 0-2\nEpithelial Cells 1-2 /hpf 0-5").rows
    assert [r.analyte_key for r in rows] == ["urine_pus_cells", "urine_rbc", "urine_epithelial"]
    assert all(r.flag == "NORMAL" for r in rows)
    blood = _analyse("WBC 7200 /uL 4000-11000\nRBC 4.8 million/uL 4.5-5.9").rows
    assert [r.analyte_key for r in blood] == ["wbc", "rbc"]


# ══ P3 T03: Appendix A reproductions (plans/P3.md section 3) ═══════════════════════════════════════════════════
# Every fixture is drawn in the test (reportlab, fictional data) and read with the product's extract_report. The
# expectations are clinical (Table C zones, printed ranges, S2-S6) and were written in the plan before any code ran.
# A reproduction that the current product gets wrong is xfail(strict=True) until the named task lands.

from tests.p3_helpers import (  # noqa: E402
    A4_LANDSCAPE,
    confirmed_flag,
    grid,
    p3_xfail,
    read,
    text_line,
    write_pdf,
)

HDR4 = ["Test Name", "Result", "Units", "Reference Range"]
XS4 = [40, 305, 375, 445]


def _p3_table(tmp_path, name, rows, *, xs=XS4, header=None, size=None, extra=(), y0=100.0, pages=None):
    hdr = HDR4 if header is None else header
    lines = grid(xs, [hdr, *rows], y0=y0) + list(extra)
    kw = {"size": size} if size else {}
    return write_pdf(tmp_path / f"{name}.pdf", pages or [lines], **kw)


# ── N1: columns and layouts ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n1a_printed_range_wins_over_the_registry_range_for_a_woman(tmp_path):
    """ALT 25 U/L, printed 0-35, F 40 y: NORMAL against the printed range (registry F 7-19 would call it HIGH)."""
    rd = read(_p3_table(tmp_path, "n1a", [["ALT (SGPT)", "25", "U/L", "0-35"]]), "female", 40)
    row = rd.one("alt")
    assert row.prelim_flag == "NORMAL" and (row.ref_low, row.ref_high) == (0, 35)
    assert "NR-COLUMN" not in rd.codes(row)


@pytest.mark.usefixtures("p3_offline")
def test_a_n1b_alt_38_is_normal_against_the_printed_0_45(tmp_path):
    """M 45 y, ALT 38 U/L printed 0-45: 38 <= 45 is NORMAL, never HIGH against the registry M 7-30."""
    rd = read(_p3_table(tmp_path, "n1b", [["ALT", "38", "U/L", "0-45"]]), "male", 45)
    row = rd.one("alt")
    assert row.prelim_flag == "NORMAL" and (row.ref_low, row.ref_high) == (0, 45)


@pytest.mark.usefixtures("p3_offline")
def test_a_n1c_a_child_report_is_read_against_its_printed_paediatric_ranges(tmp_path):
    """M 8 y; Hb 12.1, WBC 9.8, platelets 310, neutrophils 40 %, lymphocytes 45 %, ESR 10 are all normal for a child.
    No adult registry range may be applied to a child (S4), so none is UNKNOWN or flagged."""
    rows = [["Hb", "12.1", "g/dL", "11.5-15.5"], ["WBC", "9.8", "×10³/µL", "5.0-14.5"],
            ["Platelets", "310", "×10³/µL", "150-450"], ["Neutrophils", "40", "%", "25-60"],
            ["Lymphocytes", "45", "%", "30-60"], ["ESR", "10", "mm/hr", "0-20"]]
    rd = read(_p3_table(tmp_path, "n1c", rows), "male", 8)
    printed = {"hb": (11.5, 15.5), "wbc": (5.0, 14.5), "platelets": (150, 450), "neutrophils": (25, 60),
               "lymphocytes": (30, 60), "esr": (0, 20)}
    assert len(rd.rows) == 6
    for key, rng in printed.items():
        row = rd.one(key)
        assert row.prelim_flag == "NORMAL", key
        assert (row.ref_low, row.ref_high) == rng, key


def _n1d_pages(tmp_path):
    footer = text_line(800, "Toll free 1800-000-0150 · Reports in 24 hrs = 15.0")
    p1 = grid(XS4, [HDR4, ["Hemoglobin", "14.5", "g/dL", "13.0-17.0"], ["ESR", "10", "mm/hr", "0-15"],
                    ["WBC", "7.2", "×10³/µL", "4.0-11.0"]], y0=100) + [footer]
    p2 = grid(XS4, [HDR4, ["Platelets", "250", "×10³/µL", "150-450"],
                    ["Sodium", "139", "mmol/L", "135-145"]], y0=100) + [footer]
    return write_pdf(tmp_path / "n1d.pdf", [p1, p2])


@pytest.mark.usefixtures("p3_offline")
def test_a_n1d_esr_row_is_present_and_normal_on_a_two_page_report(tmp_path):
    rd = read(_n1d_pages(tmp_path), "male", 45)
    row = rd.one("esr")
    assert row.prelim_flag == "NORMAL" and row.value_num == 10 and (row.ref_low, row.ref_high) == (0, 15)
    assert len(rd.rows) == 5


@pytest.mark.usefixtures("p3_offline")
def test_a_n1d_the_footer_is_neither_a_row_nor_an_unread_line(tmp_path):
    rd = read(_n1d_pages(tmp_path), "male", 45)
    assert not rd.unread, rd.unread_text()
    assert not [r for r in rd.rows if "toll" in (r.source_text or "").lower() or "reports" in (r.name_raw or "").lower()]
    assert not [r for r in rd.rows if r.value_num == 15.0 or r.value_num == 24.0]


@pytest.mark.usefixtures("p3_offline")
def test_a_n1d_every_row_is_certain_and_the_report_is_ready(tmp_path):
    rd = read(_n1d_pages(tmp_path), "male", 45)
    assert rd.ready(), [(r.name_raw, r.review_codes) for r in rd.rows]


def _n1e_pdf(tmp_path):
    xs = [40, 260, 340, 430, 520]
    rows = [["Test", "Previous", "Current", "Unit", "Ref"], ["Hb", "12.8", "5.2", "g/dL", "13.0-17.0"],
            ["Platelet Count", "210000", "14000", "/cumm", "150000-410000"],
            ["Sodium", "139", "121", "mmol/L", "135-145"], ["Potassium", "6.8", "4.1", "mmol/L", "3.5-5.1"]]
    return write_pdf(tmp_path / "n1e.pdf", [grid(xs, rows, y0=100)], size=A4_LANDSCAPE)


@pytest.mark.usefixtures("p3_offline")
def test_a_n1e_the_current_column_is_the_result_and_the_previous_never_alerts(tmp_path):
    """Hb 5.2 (< 6.0: critical everywhere), platelets 14000 /cumm = 14 x10^3/uL (< 20), Na 121 (registry limit 125,
    inside Table C's guard) are CRITICAL_LOW; K 4.1 is NORMAL and the previous K 6.8 raises nothing."""
    rd = read(_n1e_pdf(tmp_path), "male", 60)
    hb, plt, na, k = rd.one("hb"), rd.one("platelet"), rd.one("sodium"), rd.one("potassium")
    assert (hb.value_num, hb.prelim_flag) == (5.2, "CRITICAL_LOW")
    assert (plt.value_num, plt.prelim_flag) == (14000, "CRITICAL_LOW")
    assert (na.value_num, na.prelim_flag) == (121, "CRITICAL_LOW")
    assert (k.value_num, k.prelim_flag) == (4.1, "NORMAL")
    assert not [r for r in rd.rows if r.prelim_flag and r.prelim_flag.startswith("CRITICAL") and r.value_num == 6.8]
    unread = rd.unread_text().lower()
    assert not any(w in unread for w in ("hb", "platelet", "sodium", "potassium"))


def _n1f_pdf(tmp_path, name, dates, values):
    xs = [40, 240, 320, 400, 470, 530]
    rows = [["Test", *dates, "Unit", "Ref"], ["Potassium", *values, "mmol/L", "3.5-5.1"]]
    return write_pdf(tmp_path / f"{name}.pdf", [grid(xs, rows, y0=100)], size=A4_LANDSCAPE)


@pytest.mark.usefixtures("p3_offline")
@pytest.mark.parametrize("order", ["oldest_left", "newest_left"])
def test_a_n1f_the_newest_dated_column_is_the_result_wherever_it_sits(tmp_path, order):
    """K 6.9 on 26/03/2026 is > 6.5 (critical everywhere): CRITICAL_HIGH with NR-CRITICAL, whether the newest date is
    the right-most or the left-most column."""
    dates = ["12/01/2026", "19/02/2026", "26/03/2026"]
    values = ["4.2", "5.1", "6.9"]
    if order == "newest_left":
        dates, values = dates[::-1], values[::-1]
    rd = read(_n1f_pdf(tmp_path, order, dates, values), "male", 50)
    k = rd.one("potassium")
    assert k.value_num == 6.9 and k.prelim_flag == "CRITICAL_HIGH" and "NR-CRITICAL" in rd.codes(k)


def _n1g_pdfs(tmp_path):
    std = write_pdf(tmp_path / "g_std.pdf", [grid(XS4, [HDR4, ["Hemoglobin", "14.2", "g/dL", "13.0-17.0"],
                                                          ["Sodium", "139", "mmol/L", "135-145"],
                                                          ["Potassium", "4.2", "mmol/L", "3.5-5.1"]], y0=100)])
    flag = write_pdf(tmp_path / "g_flag.pdf", [grid(
        [40, 260, 320, 370, 445], [["Test Name", "Result", "Flag", "Units", "Reference Range"],
                                   ["Hemoglobin", "17.8", "H", "g/dL", "13.0-17.0"],
                                   ["Sodium", "139", "", "mmol/L", "135-145"],
                                   ["Potassium", "4.2", "", "mmol/L", "3.5-5.1"]], y0=100)])
    after = write_pdf(tmp_path / "g_after.pdf", [grid(
        [40, 260, 330, 450], [["Test Name", "Result", "Reference Range", "Units"],
                              ["Hemoglobin", "14.2", "13.0-17.0", "g/dL"], ["Sodium", "139", "135-145", "mmol/L"],
                              ["Potassium", "4.2", "3.5-5.1", "mmol/L"]], y0=100)])
    return {"std": std, "flag": flag, "after": after}


@pytest.mark.usefixtures("p3_offline")
@pytest.mark.parametrize("layout", [
    "std", "flag", "after",
])
def test_a_n1g_the_column_reader_agrees_with_the_text_path_on_standard_layouts(tmp_path, layout):
    rd = read(_n1g_pdfs(tmp_path)[layout], "male", 50)
    hb_value, hb_flag = (17.8, "HIGH") if layout == "flag" else (14.2, "NORMAL")
    want = {"hemoglobin": (hb_value, "g/dL", (13.0, 17.0), hb_flag), "sodium": (139, "mmol/L", (135, 145), "NORMAL"),
            "potassium": (4.2, "mmol/L", (3.5, 5.1), "NORMAL")}
    assert len(rd.rows) == 3
    for key, (value, unit, rng, flag) in want.items():
        row = rd.one(key)
        assert (row.value_num, row.unit_raw, (row.ref_low, row.ref_high), row.prelim_flag) == (value, unit, rng, flag)
        assert row.origin != "column" and "NR-COLUMN" not in rd.codes(row)


# ── N2: method and technology cells ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n2a_technology_column_is_dropped_and_the_criticals_are_found(tmp_path):
    """K 6.9 (> 6.5), Na 112 (< 118) and fasting glucose 32 (< 40) are critical under every policy."""
    xs = [40, 190, 300, 370, 440]
    rows = [["Test Name", "Technology", "Value", "Units", "Bio. Ref. Interval"],
            ["Potassium", "ISE Indirect", "6.9", "mmol/L", "3.5-5.1"],
            ["Sodium", "ISE Indirect", "112", "mmol/L", "136-145"],
            ["Glucose Fasting", "Hexokinase", "32", "mg/dL", "70-100"]]
    rd = read(write_pdf(tmp_path / "n2a.pdf", [grid(xs, rows, y0=100)]), "male", 50)
    assert [r.name_raw for r in rd.rows] == ["Potassium", "Sodium", "Glucose Fasting"]
    flags = {r.name_raw: r.prelim_flag for r in rd.rows}
    assert flags == {"Potassium": "CRITICAL_HIGH", "Sodium": "CRITICAL_LOW", "Glucose Fasting": "CRITICAL_LOW"}
    assert all("NR-CRITICAL" in rd.codes(r) for r in rd.rows)
    assert "ise" not in rd.unread_text().lower() and "hexokinase" not in rd.unread_text().lower()
    assert rd.headline() == "critical"


@pytest.mark.usefixtures("p3_offline")
def test_a_n2b_method_under_the_name_never_makes_a_value_or_a_critical(tmp_path):
    xs = [40, 300, 370, 440]
    lines = grid(xs, [HDR4, ["GLUCOSE (PP, 2 Hrs)", "268", "mg/dL", "< 140"]], y0=100)
    lines += [text_line(124, "Method: GOD-POD")]
    lines += grid(xs, [["FBS", "186", "mg/dL", "70 - 100"]], y0=140)
    rd = read(write_pdf(tmp_path / "n2b.pdf", [lines]), "female", 55)
    pp, fbs = rd.one("glucose"), rd.one("fbs")
    assert (pp.value_num, pp.prelim_flag) == (268, "HIGH") and (fbs.value_num, fbs.prelim_flag) == (186, "HIGH")
    assert not [r for r in rd.rows if r.value_num == 2]                          # the "2" of "2 Hrs"
    assert not [r for r in rd.rows if (r.prelim_flag or "").startswith("CRITICAL")]  # 40 < 186, 268 < 500
    assert "hypoglyc" not in rd.response_text()


@pytest.mark.usefixtures("p3_offline")
def test_a_n2c_method_cells_are_neither_rows_nor_unread_lines(tmp_path):
    xs = [40, 170, 300, 370, 440]
    rows = [["Test Name", "Method", "Result", "Units", "Reference Range"],
            ["TSH", "C.L.I.A", "2.1", "uIU/mL", "0.4-4.0"], ["Glucose Fasting", "GOD-POD", "88", "mg/dL", "70-100"],
            ["HbA1c", "HPLC", "5.4", "%", "< 5.7"]]
    rd = read(write_pdf(tmp_path / "n2c.pdf", [grid(xs, rows, y0=100)]), "male", 40)
    assert len(rd.rows) == 3
    for method in ("c.l.i.a", "god-pod", "hplc"):
        assert not [r for r in rd.rows if method in (r.name_raw or "").lower()]
        assert method not in rd.unread_text().lower()


# ── N4: units ──────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n4a_the_header_unit_applies_to_rows_without_a_unit_cell(tmp_path):
    xs = [40, 240, 360]
    rows = [["Test Name", "Result (x10^3/uL)", "Reference Range"], ["WBC", "7.2", "4.0-11.0"],
            ["Platelets", "250", "150-450"]]
    rd = read(write_pdf(tmp_path / "n4a.pdf", [grid(xs, rows, y0=100)]), "male", 40)
    wbc, plt = rd.one("wbc"), rd.one("platelets")
    assert wbc.prelim_flag == "NORMAL" and plt.prelim_flag == "NORMAL"
    assert "10" in (wbc.unit_raw or "") and "10" in (plt.unit_raw or "")
    assert not [r for r in rd.rows if (r.prelim_flag or "").startswith("CRITICAL")]


@pytest.mark.usefixtures("p3_offline")
def test_a_n4b_a_unitless_wbc_is_never_a_critical_and_cannot_be_accepted_without_a_unit(tmp_path):
    from app.services.review import rows as rows_mod

    rd = read(write_pdf(tmp_path / "n4b.pdf", [[text_line(100, "Total WBC Count 7.2 H")]]), "male", 40)
    wbc = rd.one("wbc")
    assert wbc.prelim_flag not in ("CRITICAL_LOW", "CRITICAL_HIGH") and "NR-UNIT" in rd.codes(wbc)
    assert "UNIT_REQUIRED" in rows_mod.acceptance_errors(wbc)
    assert confirmed_flag(rd, wbc, unit_raw="×10³/µL") not in ("CRITICAL_LOW", "CRITICAL_HIGH")


@pytest.mark.usefixtures("p3_offline")
def test_a_n4c_a_garbled_unit_is_reviewed_and_never_critical(tmp_path):
    rd = read(write_pdf(tmp_path / "n4c.pdf", [[text_line(100, "WBC 7.2 KuL 4.0-10.5")]]), "male", 40)
    wbc = rd.one("wbc")
    assert "NR-UNIT" in rd.codes(wbc) and (wbc.prelim_flag or "") not in ("CRITICAL_LOW", "CRITICAL_HIGH")


@pytest.mark.usefixtures("p3_offline")
def test_a_n4d_a_unitless_hemoglobin_that_looks_critical_is_unknown_until_the_unit_is_confirmed(tmp_path):
    """6.1 g/dL is critical (the engine's haemoglobin limit is 7.0); 6.1 mmol/L = 9.8 g/dL is only LOW. The verdict depends on the unit, so the unit must be confirmed, and the critical must not be hidden."""
    rd = read(write_pdf(tmp_path / "n4d.pdf", [[text_line(100, "Hemoglobin 6.1")]]), "male", 40)
    hb = rd.one("hemoglobin")
    assert hb.prelim_flag == "UNKNOWN"
    assert {"NR-UNIT", "NR-CRITICAL"} <= rd.codes(hb)
    assert confirmed_flag(rd, hb, unit_raw="g/dL") == "CRITICAL_LOW"
    assert confirmed_flag(rd, hb, unit_raw="mmol/L") == "LOW"


# ── N5: serology and urine on one report (regression) ───────────────────────────────────────────────────────────

URINE_ROUTINE = ["URINE ROUTINE EXAMINATION", "Colour Pale yellow", "Specific Gravity 1.020", "Protein Nil",
                 "Glucose Nil", "Ketones Absent", "Nitrite Negative", "Pus cells 1-2 /hpf"]


def _n5_pdf(tmp_path):
    lines = [text_line(100, "SEROLOGY"), text_line(116, "HBsAg Reactive")]
    lines += [text_line(150 + 16 * i, t) for i, t in enumerate(URINE_ROUTINE)]
    return write_pdf(tmp_path / "n5.pdf", [lines])


@pytest.mark.usefixtures("p3_offline")
def test_a_n5_serology_rows_are_blood_rows_and_hbsag_reactive_is_positive(tmp_path):
    rd = read(_n5_pdf(tmp_path), "male", 40)
    hb = rd.one("hbsag")
    assert hb.prelim_flag == "POSITIVE" and hb.specimen != "urine" and hb.analyte_key not in ("urine_protein",)


@pytest.mark.usefixtures("p3_offline")
def test_a_n5_urine_rows_are_engine_rows_never_legacy(tmp_path):
    rd = read(_n5_pdf(tmp_path), "male", 40)
    urine = [r for r in rd.rows if r.specimen == "urine"]
    assert urine, "precondition: the urine routine rows were read"
    assert all(r.origin == "text" for r in urine), sorted({r.origin for r in urine})
    assert "NR-LEGACY-URINE" not in {c for r in rd.rows for c in r.review_codes}


# ── N8: flag-first table ────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n8_a_blank_flag_cell_inherits_nothing(tmp_path):
    xs = [40, 80, 270, 330, 400]
    rows = [["Flag", "Test", "Result", "Unit", "Range"], ["LL", "Haemoglobin", "5.2", "g/dL", "13.0-17.0"],
            ["", "Sodium", "139", "mmol/L", "135-145"], ["L", "Platelet Count", "110", "x10^3/uL", "150-450"]]
    rd = read(write_pdf(tmp_path / "n8.pdf", [grid(xs, rows, y0=100)]), "male", 50)
    hb, na, plt = rd.one("haemoglobin"), rd.one("sodium"), rd.one("platelet")
    assert hb.prelim_flag == "CRITICAL_LOW"
    assert na.prelim_flag == "NORMAL" and not na.printed_flag
    assert plt.prelim_flag == "LOW" and plt.printed_flag == "L" and "NR-FLAG" not in rd.codes(plt)


# ── N9: titres ──────────────────────────────────────────────────────────────────────────────────────────────────

def _titre_pdf(tmp_path, name, with_cutoff):
    lines = [text_line(100, "Widal S. Typhi O 1:160"), text_line(116, "Widal S. Typhi H 1:320")]
    if with_cutoff:
        lines.append(text_line(132, "Significant titre: >= 1:80"))
    return write_pdf(tmp_path / f"{name}.pdf", [lines])


@pytest.mark.usefixtures("p3_offline")
def test_a_n9a_titres_at_or_above_the_printed_cutoff_are_positive(tmp_path):
    """1:160 and 1:320 are at or above the printed significant titre 1:80: POSITIVE, an abnormal (never "low")
    report."""
    rd = read(_titre_pdf(tmp_path, "n9a", True), "male", 30)
    assert len(rd.rows) == 2 and all(r.prelim_flag == "POSITIVE" for r in rd.rows)
    assert {(r.parsed_payload or {}).get("value_type") for r in rd.rows} == {"titre"} or all(
        (r.text_value or "").replace(" ", "") in ("1:160", "1:320") for r in rd.rows)
    assert rd.headline() == "abnormal"


@pytest.mark.usefixtures("p3_offline")
def test_a_n9b_a_titre_without_a_printed_cutoff_is_unknown_and_reviewed_never_dropped(tmp_path):
    rd = read(_titre_pdf(tmp_path, "n9b", False), "male", 30)
    assert len(rd.rows) == 2
    assert all(r.prelim_flag == "UNKNOWN" and "NR-TITRE" in rd.codes(r) for r in rd.rows)


# ── N10: interpretive lines ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n10_interpretive_lines_are_neither_rows_nor_unread_lines(tmp_path):
    lines = [text_line(100, "HBsAg Reactive"), text_line(116, "S/Co 28.4"),
             text_line(140, "LDL: Not calculated (TG > 400 mg/dL)"),
             text_line(156, "Unable to calculate (TG > 4.5 mmol/L)"), text_line(172, "Diagnosing Diabetes >= 6.5 %")]
    rd = read(write_pdf(tmp_path / "n10.pdf", [lines]), "male", 50)
    assert len(rd.rows) == 1 and rd.rows[0].prelim_flag == "POSITIVE" and "hbsag" in rd.rows[0].name_raw.lower()
    assert not rd.unread, rd.unread_text()


# ── N11: form-style report ──────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T12", "a 'Label : value' form is not read by its labels")
def test_a_n11_a_form_block_is_one_row_named_by_its_test_name_label(tmp_path):
    """K 2.2 < 2.5 (critical everywhere); the second block's 2.6 is critical by the registry limit 3.0 (Table C's
    guard band 2.5-3.0)."""
    def block(y, value):
        return [text_line(y, "Test Name : Serum Potassium"), text_line(y + 14, "Specimen : Serum"),
                text_line(y + 28, f"Result : {value} mmol/L"), text_line(y + 42, "Reference : 3.5 - 5.1")]

    rd = read(write_pdf(tmp_path / "n11.pdf", [block(100, "2.2") + block(180, "2.6")]), "male", 50)
    assert len(rd.rows) == 2 and not [r for r in rd.rows if r.name_raw.strip().lower() == "result"]
    first, second = rd.rows
    assert first.name_raw == "Serum Potassium" and first.analyte_key == "potassium"
    assert (first.value_num, first.prelim_flag) == (2.2, "CRITICAL_LOW") and "NR-CRITICAL" in rd.codes(first)
    assert (second.value_num, second.prelim_flag) == (2.6, "CRITICAL_LOW")


# ── N14: OCR-damaged column headers ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n14a_a_fuzzy_header_still_finds_the_current_column(tmp_path):
    xs = [40, 190, 280, 370, 430]
    rows = [["Test", "Prev1ous", "Curent", "Unit", "Range"], ["Haemoglobin", "11.8", "5.6", "g/dL", "13.0-17.0"]]
    rd = read(write_pdf(tmp_path / "n14a.pdf", [grid(xs, rows, y0=100)]), "male", 50)
    hb = rd.one("haemoglobin")
    assert hb.value_num == 5.6 and hb.prelim_flag == "CRITICAL_LOW"


@pytest.mark.usefixtures("p3_offline")
def test_a_n14b_an_unresolvable_header_lists_both_candidates_and_warns_about_the_critical(tmp_path):
    xs = [40, 190, 280, 370]
    rows = [["Test", "Col A", "Col B", "Unit"], ["Haemoglobin", "11.8", "5.6", "g/dL"]]
    rd = read(write_pdf(tmp_path / "n14b.pdf", [grid(xs, rows, y0=100)]), "male", 50)
    hb = rd.one("haemoglobin")
    assert {"NR-MULTI", "NR-CRITICAL"} <= rd.codes(hb)          # 5.6 g/dL would be critical (< 7.0)
    shown = " ".join([*rd.out.warnings, hb.review_reason or ""] + list((hb.parsed_payload or {}).get("warnings") or []))
    assert "11.8" in shown and "5.6" in shown


# ── N15: administrative lines ───────────────────────────────────────────────────────────────────────────────────

def _n15_pdf(tmp_path):
    lines = grid(XS4, [HDR4, ["Hemoglobin", "14.2", "g/dL", "13.0-17.0"], ["Sodium", "139", "mmol/L", "135-145"],
                       ["Potassium", "4.2", "mmol/L", "3.5-5.1"]], y0=100)
    lines += [text_line(700, "For queries call 1800-000-0123"), text_line(714, "Turnaround time 4 hrs"),
              text_line(728, "Accreditation Cert. No. FA-1234"),
              text_line(742, "12 Example Road, Fictional Town 560001"), text_line(790, "Page 1 of 1")]
    return write_pdf(tmp_path / "n15.pdf", [lines])


@pytest.mark.usefixtures("p3_offline")
def test_a_n15_administrative_lines_are_neither_rows_nor_unread_lines(tmp_path):
    rd = read(_n15_pdf(tmp_path), "male", 45)
    assert len(rd.rows) == 3 and not rd.unread, rd.unread_text()


@pytest.mark.usefixtures("p3_offline")
def test_a_n15_a_normal_report_with_footers_is_ready(tmp_path):
    assert read(_n15_pdf(tmp_path), "male", 45).ready()


# ── N16: printed flag with a one-sided range ────────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("p3_offline")
def test_a_n16a_hba1c_7_8_h_against_a_one_sided_range_is_high_and_agrees(tmp_path):
    rd = read(write_pdf(tmp_path / "n16a.pdf", [[text_line(100, "HbA1c 7.8 H <5.7 % of total Hgb")]]), "male", 50)
    row = rd.one("hba1c")
    assert row.prelim_flag == "HIGH" and row.ref_low is None and row.ref_high == 5.7
    assert "NR-FLAG" not in rd.codes(row)


@pytest.mark.usefixtures("p3_offline")
def test_a_n16b_a_printed_h_that_conflicts_with_the_computed_normal_needs_review(tmp_path):
    rd = read(write_pdf(tmp_path / "n16b.pdf", [[text_line(100, "HbA1c 5.2 H <5.7 %")]]), "male", 50)
    row = rd.one("hba1c")
    assert row.prelim_flag == "NORMAL" and "NR-FLAG" in rd.codes(row) and row.needs_review


# ── P3 T07: completeness invariant (PR-01, plans/P3.md 4.4) ────────────────────────────────────────────────────

def _uncovered_analyte_lines(text, layout=None):
    """Lines that name an analyte and carry a digit but are neither in a row, nor an unread line, nor administrative,
    a heading, a column header or interpretive prose."""
    from app.services.lab_engine import tokenizer as tk
    from app.services.lab_engine.admin_lines import classify_admin_line, names_analyte

    tp = tk.parse_report_text_traced(text, layout=layout)
    covered = {i for t in tp.rows for i in t.line_ids} | {i for u in tp.unread for i in u.line_ids}
    bad = []
    for i, ln in enumerate(tp.lines):
        norm = tk.normalize_line(ln)
        has_number = any(tk._NUMERICISH_RE.match(t.strip("()[],;:%")) for t in tk._tokens(norm))   # not "HbA1c", "T3"
        if i in covered or not has_number or not names_analyte(ln):
            continue
        if tk._word_set(tk._tokens(norm)) & (tk.HEADER_LIKE | tk.STRONG_DEMOGRAPHIC):
            continue                     # "Thyroid Profile (T3, T4, TSH) 3 tests", "Collected: ..."
        if (classify_admin_line(ln) or tk._is_section_heading(ln) or tk._is_header_line(ln)
                or tk._is_prose(tk._tokens(norm)) or tk._tail_is_interpretive(norm, tk._tokens(norm), tk._Ctx())):
            continue
        bad.append(ln)
    return bad


@pytest.mark.parametrize("sample", ["D043", "D071", "D203"])
def test_pr_01_every_line_naming_an_analyte_with_a_digit_is_a_row_or_an_unread_line(sample, monkeypatch):
    import pathlib

    from app.services import ocr_service
    from app.services.preprocessor import run_ocr_with_layout

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    path = pathlib.Path(__file__).parent / "fixtures" / "eval_golden" / f"{sample}.native.pdf"
    out, layout = run_ocr_with_layout(str(path))
    assert _uncovered_analyte_lines(out.raw_text, layout) == []


def test_pr_01_hand_built_lines_never_vanish_silently():
    text = "\n".join(["Haemoglobin 14.2 g/dL 13.0 - 17.0", "Serum Potassium see note 4.2x", "Glucose Fasting ?? 92 %%",
                      "Sodium - 139 (repeat) mmol/L", "Phone: 0422-2345678"])
    assert _uncovered_analyte_lines(text) == []


# ── P3 T09: critical limits inside Table C's guard bands (plans/P3.md 4.6.1, CL-P3-01…06) ──────────────────────

def _engine_priority1(key, direction):
    from app.services.lab_engine.analytes import REGISTRY

    return [c for c in REGISTRY[key].criticals if c.priority == 1 and c.direction == direction]


def test_engine_critical_limits_lie_inside_table_c_guard_bands():
    """For every Table C analyte and direction the engine has a priority-1 limit inside the guard band (closed
    interval); a value strictly beyond the guard's outer edge is CRITICAL, a value strictly inside the inner edge is
    not. (Tests may import tools.eval; the engine's limits were derived independently, 4.6.1.)"""
    from app.services.lab_engine.analytes import REGISTRY
    from app.services.lab_engine.units import canonical_critical
    from tools.eval.critical_table import CRITICAL

    per_ul = {"wbc", "platelets", "neutrophils_abs"}            # Table C counts are x10^3/uL, the engine's are /uL
    checked = 0
    for key, entry in CRITICAL.items():
        if key == "glucose_capillary":
            continue                                             # printed under the other glucose keys
        scale = 1000.0 if key in per_ul else 1.0
        analyte = REGISTRY[key]
        if entry.low_guard is not None:
            outer, inner = (v * scale for v in entry.low_guard)
            limits = _engine_priority1(key, "below")
            assert limits, f"{key}: no engine limit below"
            assert outer <= limits[0].limit <= inner, (key, "below", limits[0].limit, entry.low_guard)
            assert canonical_critical(analyte, outer - 0.001 * scale) is not None, (key, "below the outer edge")
            assert canonical_critical(analyte, inner + 0.001 * scale) is None, (key, "above the inner edge")
            checked += 1
        if entry.high_guard is not None:
            inner_h, outer_h = entry.high_guard
            limits = _engine_priority1(key, "above")
            assert limits, f"{key}: no engine limit above"
            assert limits[0].limit <= outer_h * scale, (key, "above", limits[0].limit, entry.high_guard)
            assert canonical_critical(analyte, outer_h * scale + 0.001 * scale) is not None, (key, "beyond outer")
            if inner_h is not None:                              # troponins: the inner edge is the printed URL
                assert inner_h * scale <= limits[0].limit, (key, "above", limits[0].limit, entry.high_guard)
                assert canonical_critical(analyte, inner_h * scale - 0.001 * scale) is None, (key, "inside inner")
            checked += 1
    assert checked >= 30                                         # every direction of every Table C analyte


@pytest.mark.parametrize("name,value,unit,lo,hi,sex,want", [
    # INR: therapeutic anticoagulation (to 3.5, mechanical valves to 4.0) is not critical; 5.2 > 5.0 is critical
    ("INR", 3.4, "", 0.8, 1.2, "M", "HIGH"),
    ("INR", 5.2, "", 0.8, 1.2, "M", "CRITICAL_HIGH"),
    # haemoglobin high: 22.0 is critical everywhere (> 21.0); 20.5 by the registry limit 19.9 (Table C guard 18.5-21.0);
    # 18.0 g/dL is raised but not critical
    ("Hemoglobin", 22.0, "g/dL", 13.0, 17.0, "M", "CRITICAL_HIGH"),
    ("Hemoglobin", 20.5, "g/dL", 13.0, 17.0, "M", "CRITICAL_HIGH"),
    ("Hemoglobin", 18.0, "g/dL", 13.0, 17.0, "M", "HIGH"),
    # blood gases: pCO2 82 > 70 critical, 52 HIGH only; pO2 35 < 40 critical, 60 LOW only
    ("pCO2", 82, "mmHg", 35, 45, "M", "CRITICAL_HIGH"),
    ("pCO2", 52, "mmHg", 35, 45, "M", "HIGH"),
    ("pCO2", 12, "mmHg", 35, 45, "M", "CRITICAL_LOW"),
    ("pO2", 35, "mmHg", 80, 100, "M", "CRITICAL_LOW"),
    ("pO2", 60, "mmHg", 80, 100, "M", "LOW"),
    # bicarbonate: 8 < 10 critical (acidosis), 18 LOW only; 48 > 45 critical
    ("Bicarbonate", 8, "mmol/L", 22, 29, "M", "CRITICAL_LOW"),
    ("Bicarbonate", 18, "mmol/L", 22, 29, "M", "LOW"),
    ("Bicarbonate", 48, "mmol/L", 22, 29, "M", "CRITICAL_HIGH"),
    # haematocrit (Kost 1990 limits < 18, > 61): 15 and 65 critical, 55 and 30 not
    ("Hematocrit", 15, "%", 40, 50, "M", "CRITICAL_LOW"),
    ("Hematocrit", 65, "%", 40, 50, "M", "CRITICAL_HIGH"),
    ("Hematocrit", 55, "%", 40, 50, "M", "HIGH"),
    ("Hematocrit", 30, "%", 40, 50, "M", "LOW"),
])
def test_cl_p3_engine_critical_limits_by_clinical_value(name, value, unit, lo, hi, sex, want):
    from app.services.lab_engine import analyze_lab_rows
    from app.services.lab_engine.models import ParsedRow

    p = ParsedRow(name=name, value=float(value), unit=unit or None, ref_low=float(lo), ref_high=float(hi),
                  line=f"{name} {value}")
    row = analyze_lab_rows([p], sex, 45).rows[0]
    assert row.flag == want, (name, value, row.flag, row.note)


# ── P3 T09: name normalisation keeps identity (plans/P3.md 4.6.3, NN-01…08) ───────────────────────────────────

@pytest.mark.parametrize("name,key", [
    ("Total RBC Count", "rbc"), ("Total Red Blood Cell Count", "rbc"), ("Platelet Count, Total", "platelets"),
    ("Total Platelet Count", "platelets"),                                           # NN-01: a count is a total count
    ("TSH, Ultrasensitive", "tsh"), ("Glucose, Hexokinase", "glucose_unspecified"),
    ("Creatinine, Jaffe", "creatinine"), ("Creatinine (Jaffe)", "creatinine"),      # NN-02: assay words are dropped
    ("Potassium, Serum", "potassium"),
])
def test_nn_01_02_count_totals_and_assay_qualifiers_do_not_change_the_analyte(name, key):
    from app.services.lab_engine.analytes import match_analyte

    assert getattr(match_analyte(name), "key", None) == key


@pytest.mark.parametrize("name,key,not_key", [
    ("hs-CRP", "hs_crp", "crp"), ("CRP, High Sensitivity", "hs_crp", "crp"), ("C-Reactive Protein", "crp", "hs_crp"),   # NN-03
    ("Troponin T, High Sensitivity", "hs_troponin_t", "troponin_t"), ("Troponin T", "troponin_t", "hs_troponin_t"),     # NN-04
    ("Bilirubin, Direct", "bilirubin_direct", "bilirubin_total"), ("Bilirubin, Total", "bilirubin_total", "bilirubin_direct"),
    ("Bilirubin, Indirect", "bilirubin_indirect", "bilirubin_total"),                                                  # NN-05
    ("Calcium, Ionized", "ionized_calcium", "calcium"), ("Calcium, Total", "calcium", "ionized_calcium"),             # NN-06
    ("Glucose, Fasting", "glucose_fasting", "glucose_unspecified"), ("Glucose, Post Prandial", "glucose_pp", "glucose_fasting"),
    ("Glucose, Random", "glucose_random", "glucose_fasting"),                                                          # NN-07
])
def test_nn_03_07_identity_changing_qualifiers_are_never_dropped(name, key, not_key):
    from app.services.lab_engine.analytes import match_analyte

    hit = match_analyte(name)
    assert hit is not None and hit.key == key and hit.key != not_key


@pytest.mark.parametrize("name", ["CRP (Highly Sensitive)", "Troponin T (hs)", "Bilirubin (Direct)", "Calcium (Ionized)",
                                  "Glucose (Urine)", "Creatinine, 24 Hour Urine", "Sodium, Spot Urine"])
def test_nn_08_a_qualifier_that_changes_identity_never_resolves_to_the_plain_blood_analyte(name):
    from app.services.lab_engine.analytes import match_analyte

    hit = match_analyte(name)
    plain = {"CRP (Highly Sensitive)": "crp", "Troponin T (hs)": "troponin_t", "Bilirubin (Direct)": "bilirubin_total",
             "Calcium (Ionized)": "calcium", "Glucose (Urine)": "glucose_unspecified",
             "Creatinine, 24 Hour Urine": "creatinine", "Sodium, Spot Urine": "sodium"}[name]
    assert hit is None or hit.key != plain, (name, hit and hit.key)


# ── P3 T10: units (plans/P3.md 4.7; UN-01…07, PR-02) ───────────────────────────────────────────────────────────

def _bare(name, value, unit=None, lo=None, hi=None, sex="M", age=45, **kw):
    from app.services.lab_engine import analyze_lab_rows
    from app.services.lab_engine.models import ParsedRow

    p = ParsedRow(name=name, value=float(value), unit=unit, ref_low=lo, ref_high=hi, line=f"{name} {value}", **kw)
    analysis = analyze_lab_rows([p], sex, age)
    return analysis.rows[0], analysis


@pytest.mark.parametrize("name,value,lo,hi,canonical_value", [
    # a count with a printed range but no unit takes the multiplier that puts the range where the registry has it:
    # 4.0-11.0 is x10^3/uL (4 000-11 000 /uL), 150-450 is x10^3/uL, 1.5-4.5 is lakh/uL (150 000-450 000 /uL)
    ("WBC", 7.2, 4.0, 11.0, 7200.0), ("Platelets", 250, 150, 450, 250000.0), ("Platelets", 2.5, 1.5, 4.5, 250000.0),
    ("Neutrophils Absolute", 4.2, 1.8, 7.7, 4200.0),
])
def test_un_01_a_count_without_a_unit_takes_its_multiplier_from_the_printed_range(name, value, lo, hi, canonical_value):
    row, _ = _bare(name, value, None, lo, hi)
    assert row.flag == "NORMAL" and row.value == pytest.approx(canonical_value)
    assert not row.flag.startswith("CRITICAL")


def test_un_02_a_count_range_that_fits_no_single_multiplier_is_unknown_not_guessed():
    row, analysis = _bare("WBC", 7.2, None, 0.1, 900.0)
    assert row.flag == "UNKNOWN" and analysis.warnings


@pytest.mark.parametrize("name,value", [
    ("Hemoglobin", 6.1),     # 6.1 g/dL is critical (< 7.0); 6.1 mmol/L = 9.8 g/dL is not
    ("Platelets", 15),       # 15 x10^3/uL is critical LOW (< 20); 15 lakh/uL = 1.5 million /uL is critical HIGH
    ("Creatinine", 12.5),    # 12.5 mg/dL is critical (> 10); 12.5 umol/L = 0.14 mg/dL is not
])
def test_un_03_no_critical_from_an_assumed_unit_unless_the_verdict_is_the_same_in_every_unit(name, value):
    row, analysis = _bare(name, value, None)
    assert row.flag == "UNKNOWN" and row.value_type == "unit_mismatch", (name, row.flag)
    assert any("critical" in w.lower() and "unit" in w.lower() for w in analysis.warnings), analysis.warnings


@pytest.mark.parametrize("text,key", [("Glucose 1200", "glucose"), ("Potassium 69", "potassium"), ("Sodium 99", "sodium")])
def test_un_04_a_unit_invariant_critical_value_is_still_critical_without_a_unit(text, key):
    """mmol/L and mEq/L are the same number for the ions; glucose 1200 is critical in mg/dL and (x 18) in mmol/L."""
    analysis = _analyse(text, sex="M", age=40)
    (row,) = analysis.rows
    assert row.flag.startswith("CRITICAL")


def test_un_05_the_review_flags_a_unitless_value_that_would_be_critical_in_some_unit():
    from app.services.review.rules import RowContext, review_verdict

    row, _ = _bare("Hemoglobin", 6.1)
    verdict = review_verdict(row, RowContext())
    assert {"NR-UNIT", "NR-CRITICAL"} <= set(verdict.codes) and verdict.reasons[0] == "Looks critical — please verify"
    # a unit-less value that is ordinary in every possible unit only needs its unit: no critical wording
    ordinary, _ = _bare("Potassium", 4.2)
    assert review_verdict(ordinary, RowContext()).codes == ["NR-UNIT"]
    # a printed unit settles it
    printed, _ = _bare("Hemoglobin", 6.1, "g/dL")
    assert printed.flag == "CRITICAL_LOW"
    mmol, _ = _bare("Hemoglobin", 6.1, "mmol/L")
    assert mmol.flag == "LOW" and "NR-CRITICAL" not in review_verdict(mmol, RowContext()).codes


def test_un_06_an_unrecognised_unit_is_a_unit_problem_and_never_a_critical():
    from app.services.review.rules import RowContext, review_verdict

    row, _ = _bare("WBC", 7.2, "KuL", 4.0, 10.5)
    verdict = review_verdict(row, RowContext())
    assert "NR-UNIT" in verdict.codes and not row.flag.startswith("CRITICAL")
    no_range, _ = _bare("WBC", 1.5, "KuL")
    assert no_range.flag == "UNKNOWN" and "NR-UNIT" in review_verdict(no_range, RowContext()).codes


def test_un_07_lakh_range_text_with_a_plain_count_is_normal_not_high():
    """Platelets 2,50,000 /cumm against "1.5-4.5 lakh": 250 000 lies inside 150 000-450 000."""
    from app.services.lab_engine import analyze_lab_rows, parse_lab_text

    rows, _ = parse_lab_text("Platelets 2,50,000 /cumm 1.5-4.5 lakh/cumm")
    row = analyze_lab_rows(rows, "M", 45).rows[0]
    assert row.flag == "NORMAL"


def test_un_08_a_bare_haemoglobin_of_61_is_critical_in_two_directions_so_it_is_unknown_and_reviewed():
    """61 g/dL (critical high, > 19.9) or 61 g/L = 6.1 g/dL (critical low, < 7.0): both critical, opposite directions:
    never an assumed critical; the review says it looks critical."""
    from app.services.review.rules import RowContext, review_verdict

    row, analysis = _bare("Hemoglobin", 61)
    assert row.flag == "UNKNOWN" and analysis.warnings
    assert "NR-CRITICAL" in review_verdict(row, RowContext()).codes


def test_pr_02_no_prelim_critical_without_a_unit_unless_every_possible_unit_agrees():
    """Property: sweep values on a log grid for every analyte with a critical limit, with no unit and no range. A
    CRITICAL flag may only appear when the critical verdict (and its direction) is the same under the canonical unit,
    every conversion the registry knows and the cell-count multipliers the analyte is printed in, over the units in
    which the number is a possible result (clinical window: 0.2 x the lowest and 5 x the highest reference bound,
    widened to 0.3 x / 3 x the critical limits so that a critical value is never "impossible")."""
    from app.services.lab_engine.analytes import REGISTRY
    from app.services.lab_engine.units import canonical_critical

    checked = flagged = 0
    for key, analyte in REGISTRY.items():
        limits = [c for c in analyte.criticals if c.priority == 1]
        if not limits or analyte.generic:
            continue
        lows = [lo for lo, _ in analyte.all_ranges() if lo is not None]
        highs = [hi for _, hi in analyte.all_ranges() if hi is not None]
        floor = 0.2 * min(lows) if lows else 0.0
        ceil = 5.0 * max(highs) if highs else 1e12
        below = [c.limit for c in limits if c.direction == "below"]
        above = [c.limit for c in limits if c.direction == "above"]
        if below:
            floor = min(floor, 0.3 * min(below))
        if above:
            ceil = max(ceil, 3.0 * max(above))
        factors = [lambda v: v]
        for ukey, conv in analyte.equivalents.items():
            if "/" in ukey and ukey.split("/")[0] in ("x10^3", "x10^9", "lakh", "x10^6", "x10^12", "thou", "million"):
                continue
            factors.append(conv if callable(conv) else (lambda v, f=float(conv): v * f))
        if analyte.unit == "/µL":
            factors += [lambda v, m=m: v * m for m in ((1e3, 1e5) if key == "platelets" else (1e3,))]
        for i in range(-12, 28):
            value = round(0.05 * 10 ** (i / 4.0), 4)
            row, _ = _bare(analyte.display, value)
            if row.analyte_key != key:
                continue                        # the display name resolves to a sibling analyte: not this key
            canon = [f(value) for f in factors]
            possible = [v for v in canon if floor <= v <= ceil] or canon
            verdicts = {getattr(canonical_critical(analyte, v), "direction", None) for v in possible}
            if row.flag.startswith("CRITICAL"):
                flagged += 1
                assert verdicts in ({"below"}, {"above"}), (key, value, row.flag, verdicts)
            checked += 1
    assert checked > 300 and flagged > 20


# ── P3 T11: ranges and flags (plans/P3.md 4.8; RG-01…12) ───────────────────────────────────────────────────────

def _row(text, sex=None, age=None):
    from app.services.lab_engine import analyze_lab_rows, parse_lab_text

    rows, _ = parse_lab_text(text)
    analysis = analyze_lab_rows(rows, sex, age)
    assert len(analysis.rows) == 1, (text, [r.display_name for r in analysis.rows])
    return analysis.rows[0], analysis


def test_rg_01_a_printed_sex_option_the_patient_does_not_have_never_falls_back_to_the_registry_range():
    """Only "M: 13.0 - 17.0" is printed and the patient is a woman: her interval is not on the page. The registry's F
    range (12.0-15.5) must not be applied silently in its place (S4): UNKNOWN, with the reason."""
    row, analysis = _row("Hemoglobin 11.0 g/dL M: 13.0 - 17.0", "F", 40)
    assert row.flag == "UNKNOWN" and row.range_source == "none" and row.range_part
    assert any("printed range for this patient's sex/age not found" in w for w in analysis.warnings)
    both, _ = _row("Hemoglobin 11.0 g/dL M: 13.0 - 17.0 F: 12.0 - 15.5", "F", 40)
    assert both.flag == "LOW" and both.range_source == "report" and (both.ref_low, both.ref_high) == (12.0, 15.5)


def test_rg_02_printed_age_bands_none_of_which_covers_the_patient_do_not_fall_back_either():
    row, analysis = _row("ALP 120 U/L 1-12 yrs: 150 - 420 13-17 yrs: 50 - 390", "M", 40)
    assert row.flag == "UNKNOWN" and row.range_part
    assert any("printed range for this patient's sex/age not found" in w for w in analysis.warnings)
    covered, _ = _row("ALP 120 U/L 1-12 yrs: 150 - 420 13-17 yrs: 50 - 390 18-100 yrs: 44 - 147", "M", 40)
    assert covered.flag == "NORMAL" and (covered.ref_low, covered.ref_high) == (44.0, 147.0)


def test_rg_03_sex_unknown_with_printed_sex_options_is_unknown_for_every_analyte_not_a_registry_range():
    """AST has one registry range for both sexes (10-40), but this report printed two intervals and does not say which
    is whose: the registry range must not decide a value of 45 as HIGH; it is unknown until the sex is entered."""
    row, _ = _row("AST 45 U/L M: 10 - 40 F: 8 - 35", None, 40)
    assert row.flag == "UNKNOWN" and row.range_source == "none"
    assert _row("AST 45 U/L M: 10 - 40 F: 8 - 35", "F", 40)[0].flag == "HIGH"
    assert _row("AST 36 U/L M: 10 - 40 F: 8 - 35", "M", 40)[0].flag == "NORMAL"


def test_rg_04_an_unreadable_printed_range_is_never_replaced_by_the_registry_range():
    row, analysis = _row("Sodium 150 mmol/L ref. range as per lab SOP 135/145 x", "M", 40)
    assert row.range_source == "none" and row.flag == "UNKNOWN"
    assert any("reference range unreadable" in w for w in analysis.warnings)


@pytest.mark.parametrize("line,lo,hi,strict_hi", [
    ("Triglycerides 120 mg/dL (Ref: Up to 150)", None, 150.0, False),
    ("Creatinine 0.9 mg/dL [Ref: 0.70 to 1.30]", 0.7, 1.3, False),
    ("HbA1c 5.2 % (Normal: < 5.7)", None, 5.7, True),
    ("Cholesterol 180 mg/dL (Desirable: < 200)", None, 200.0, True),
])
def test_rg_05_labelled_ranges_in_brackets_read_like_bare_ones(line, lo, hi, strict_hi):
    from app.services.lab_engine import parse_lab_text

    rows, unread = parse_lab_text(line)
    assert unread == 0 and len(rows) == 1
    assert (rows[0].ref_low, rows[0].ref_high, rows[0].ref_strict_high) == (lo, hi, strict_hi)


@pytest.mark.parametrize("line,name,value,flag", [
    ("H   Total Bilirubin   2.4 mg/dL   0.1 - 1.2", "Total Bilirubin", 2.4, "H"),
    ("L   Hemoglobin   11.2 g/dL   13.0 - 17.0", "Hemoglobin", 11.2, "L"),
    ("HH   Potassium   6.9 mmol/L   3.5 - 5.1", "Potassium", 6.9, "HH"),
    ("↓ Platelet Count 110 x10^3/uL 150 - 450", "Platelet Count", 110.0, "L"),
    ("Hemoglobin 11.2L g/dL 13.0 - 17.0", "Hemoglobin", 11.2, "L"),
    ("TSH 6.9H uIU/mL 0.4 - 4.0", "TSH", 6.9, "H"),
    ("Hemoglobin 11.2 L g/dL 13.0 - 17.0", "Hemoglobin", 11.2, "L"),
])
def test_rg_06_a_flag_token_beside_the_value_or_before_the_name_is_that_rows_printed_flag(line, name, value, flag):
    from app.services.lab_engine import parse_lab_text

    rows, unread = parse_lab_text(line)
    assert unread == 0 and len(rows) == 1
    assert (rows[0].name, rows[0].value, rows[0].printed_flag) == (name, value, flag)


def test_rg_07_a_flag_token_does_not_become_part_of_a_name_that_is_not_an_analyte():
    from app.services.lab_engine import parse_lab_text

    rows, _ = parse_lab_text("Factor H   0.9 g/L   0.5 - 1.5")
    assert [r.name for r in rows] == ["Factor H"] and rows[0].printed_flag is None


def test_rg_08_a_printed_flag_that_contradicts_a_normal_value_keeps_the_computed_flag_and_is_reviewed():
    """25-OH vitamin D 103 nmol/L is inside 75-250 yet printed "L": the computed flag (NORMAL) decides, the conflict is
    the review trigger (the ground truth calls this AMB_PRINTED_FLAG_CONFLICT)."""
    row, _ = _row("25-OH Vitamin D 103 nmol/L 75 - 250 L", "M", 40)
    assert row.flag == "NORMAL" and row.discrepancy
    from app.services.review.rules import RowContext, review_verdict

    assert "NR-FLAG" in review_verdict(row, RowContext()).codes


def test_rg_09_a_printed_flag_is_honoured_when_the_computed_flag_is_unknown_and_critical_flags_still_win():
    unknown, _ = _row("CA-125 85 U/mL H", "F", 50)                 # no range printed, none in the registry: take the flag
    assert unknown.flag == "HIGH" and unknown.range_source == "none"
    critical, _ = _row("Potassium 6.9 mmol/L 3.5 - 5.1 HH", "M", 40)
    assert critical.flag == "CRITICAL_HIGH"
    ll, _ = _row("Hemoglobin 13.5 g/dL 13.0 - 17.0 LL", "M", 40)    # printed critical on a normal value: still critical
    assert ll.flag == "CRITICAL_LOW" and ll.discrepancy


def test_rg_10_the_range_shown_for_a_row_is_the_range_the_engine_used(tmp_path):
    """RowData.ref_low/ref_high mirror the engine's choice: the sex option for a known sex, the age band covering a
    known age, nothing when none applies (the silent IN-A error class: the flag was right, the shown range empty)."""
    from tests.p3_helpers import read, text_line, write_pdf

    pdf = write_pdf(tmp_path / "rg10.pdf", [[text_line(100, "Hemoglobin 12.1 g/dL 2-5 yrs: 11.0 - 14.0 6-11 yrs: 11.5 - 15.5"),
                                            text_line(116, "ALT 25 U/L M: 7 - 30 F: 7 - 19")]])
    child = read(pdf, "male", 8)
    hb = child.one("hemoglobin")
    assert (hb.ref_low, hb.ref_high, hb.prelim_flag) == (11.5, 15.5, "NORMAL")
    woman = read(pdf, "female", 40)
    alt = woman.one("alt")
    assert (alt.ref_low, alt.ref_high, alt.prelim_flag) == (7.0, 19.0, "HIGH")
    unknown_age = read(pdf, "male", None)
    assert (unknown_age.one("hemoglobin").ref_low, unknown_age.one("hemoglobin").ref_high) == (None, None)
