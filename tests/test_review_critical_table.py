"""Review-only critical limits (P2 independent review F2; S3, S5, S6; plans/P2.md section 6.6 NR-CRITICAL). No database.

NR-MARKED fires only more than 50 % beyond the bound, so a critical value the engine has no registry limit for could
be accepted silently at Confirm (haemoglobin 21.5 g/dL is +26 % above 17.0; haematocrit 62 % is +24 % above 50).
``rules.REVIEW_CRITICAL`` makes every blood value beyond a Table C critical limit a review item ("Looks critical —
please verify"), whatever the engine's own limits say; the engine itself is unchanged.

Expectations are clinical facts written here by hand, in the units a report prints, never read from the code:
Table C of the eval (Kost GJ, JAMA 1990;263:704-7, with guard bands from later surveys): a value is critical when it is
below the lower guard band or above the upper one, strictly (a value AT a limit is not critical). Haematocrit is not in
Table C's critical list; its limits are Kost 1990's mean US limits (< 18 %, > 61 %). The drift tests tie the app's
constants to ``tools/eval/critical_table.py`` (app/ cannot import tools/), so neither can change alone.
"""

from __future__ import annotations

import math

import pytest

from app.services.lab_engine import analyze_lab_rows, match_analyte, parse_lab_text
from app.services.lab_engine.analytes import REGISTRY
from app.services.lab_engine.models import ParsedRow
from app.services.review import rules
from app.services.review.rules import REVIEW_CRITICAL, RowContext, beyond_review_critical, review_verdict
from app.services.review.specimen import assign_specimens
from tools.eval import critical_table, units as eval_units

LOOKS_CRITICAL = "Looks critical — please verify"


def scored(name, value, unit, lo=None, hi=None, *, section="", specimen=None, qualifier=None, sex="male", age=45):
    p = ParsedRow(name=name, value=value, unit=unit, ref_low=lo, ref_high=hi, section=section, qualifier=qualifier,
                  line=f"{name} {value} {unit or ''}")
    if specimen is None:
        assign_specimens([p])
    else:
        p.specimen = specimen
    rows = analyze_lab_rows([p], sex, age).rows
    assert len(rows) == 1, rows
    return rows[0]


def verdict(*a, **kw):
    r = scored(*a, **kw)
    return r, review_verdict(r, RowContext())


def text_codes(text, sex="male", age=45):
    rows, _ = parse_lab_text(text)
    assign_specimens(rows)
    analysis = analyze_lab_rows(rows, sex, age)
    assert len(analysis.rows) == 1, analysis.rows
    r = analysis.rows[0]
    warns = [w for w in analysis.warnings if w.startswith(f"{r.display_name}:")]
    return r, review_verdict(r, RowContext(warnings=warns))


# ── Clinical boundary table (hand-written; units as printed on the report) ─────────────────────────────────────
# (analyte key, printed name, section, printed unit, reference range in that unit, direction, limit, step)
BOUNDARIES = [
    ("potassium", "Serum Potassium", "", "mmol/L", (3.5, 5.1), "below", 2.5, 0.1),
    ("potassium", "Serum Potassium", "", "mmol/L", (3.5, 5.1), "above", 6.5, 0.1),
    ("sodium", "Serum Sodium", "", "mmol/L", (135, 145), "below", 118, 1),
    ("sodium", "Serum Sodium", "", "mmol/L", (135, 145), "above", 160, 1),
    ("glucose_fasting", "Glucose Fasting", "", "mg/dL", (70, 100), "below", 40, 1),
    ("glucose_fasting", "Glucose Fasting", "", "mg/dL", (70, 100), "above", 500, 1),
    ("glucose_pp", "Glucose PP", "", "mg/dL", (70, 140), "below", 40, 1),
    ("glucose_pp", "Glucose PP", "", "mg/dL", (70, 140), "above", 500, 1),
    ("glucose_random", "Random Blood Sugar", "", "mg/dL", (70, 140), "below", 40, 1),
    ("glucose_random", "Random Blood Sugar", "", "mg/dL", (70, 140), "above", 500, 1),
    ("glucose_unspecified", "Glucose", "", "mg/dL", (70, 100), "below", 40, 1),
    ("glucose_unspecified", "Glucose", "", "mg/dL", (70, 100), "above", 500, 1),
    ("calcium", "Serum Calcium", "", "mg/dL", (8.5, 10.5), "below", 6.0, 0.1),
    ("calcium", "Serum Calcium", "", "mg/dL", (8.5, 10.5), "above", 13.5, 0.1),
    ("ionized_calcium", "Ionized Calcium", "", "mmol/L", (1.12, 1.32), "below", 0.75, 0.01),
    ("ionized_calcium", "Ionized Calcium", "", "mmol/L", (1.12, 1.32), "above", 1.65, 0.01),
    ("magnesium", "Serum Magnesium", "", "mg/dL", (1.7, 2.4), "below", 0.9, 0.1),
    ("magnesium", "Serum Magnesium", "", "mg/dL", (1.7, 2.4), "above", 5.0, 0.1),
    ("phosphorus", "Serum Phosphorus", "", "mg/dL", (2.5, 4.5), "below", 0.9, 0.1),
    ("hemoglobin", "Haemoglobin", "", "g/dL", (13.0, 17.0), "below", 6.0, 0.1),
    ("hemoglobin", "Haemoglobin", "", "g/dL", (13.0, 17.0), "above", 21.0, 0.1),
    ("hematocrit", "Haematocrit", "", "%", (40, 50), "below", 18, 1),
    ("hematocrit", "Haematocrit", "", "%", (40, 50), "above", 61, 1),
    # counts printed in 10^3/uL; the engine's canonical unit is /uL (x 1000), so these also prove the conversion
    ("wbc", "Total Leucocyte Count", "", "x10^3/uL", (4.0, 11.0), "below", 1.0, 0.1),
    ("wbc", "Total Leucocyte Count", "", "x10^3/uL", (4.0, 11.0), "above", 50, 1),
    ("neutrophils_abs", "Absolute Neutrophil Count", "", "x10^3/uL", (2.0, 7.0), "below", 0.5, 0.05),
    ("platelets", "Platelet Count", "", "x10^3/uL", (150, 450), "below", 20, 1),
    ("platelets", "Platelet Count", "", "x10^3/uL", (150, 450), "above", 1000, 10),
    ("inr", "INR", "", "", (0.8, 1.2), "above", 5.0, 0.1),
    ("blood_ph", "pH", "arterial blood gas", "", (7.35, 7.45), "below", 7.15, 0.01),
    ("blood_ph", "pH", "arterial blood gas", "", (7.35, 7.45), "above", 7.65, 0.01),
    ("pco2", "pCO2", "arterial blood gas", "mmHg", (35, 45), "below", 15, 1),
    ("pco2", "pCO2", "arterial blood gas", "mmHg", (35, 45), "above", 70, 1),
    ("po2", "pO2", "arterial blood gas", "mmHg", (80, 100), "below", 40, 1),
    ("bicarbonate", "Bicarbonate", "", "mmol/L", (22, 29), "below", 10, 1),
    ("bicarbonate", "Bicarbonate", "", "mmol/L", (22, 29), "above", 45, 1),
    ("creatinine", "Serum Creatinine", "", "mg/dL", (0.7, 1.3), "above", 10.0, 0.1),
    ("hs_troponin_t", "hs Troponin T", "", "ng/L", (0, 14), "above", 100, 1),
    ("troponin_i", "Troponin I", "", "ng/mL", (0, 0.04), "above", 0.5, 0.01),
]


def _id(b):
    return f"{b[0]}-{b[5]}"


def test_every_review_limit_has_a_clinical_boundary_case():
    covered = {(b[0], b[5]) for b in BOUNDARIES}
    declared = {(k, d) for k, (lo, hi) in REVIEW_CRITICAL.items() for d, v in (("below", lo), ("above", hi))
                if v is not None}
    assert declared == covered


@pytest.mark.parametrize("b", BOUNDARIES, ids=_id)
def test_boundary_just_inside_at_and_beyond_each_limit(b):
    """The printed value goes through the engine (so its unit conversion is what is judged); ``beyond_review_critical``
    must answer the clinical expectation: inside -> None, at the limit -> None, beyond -> the direction."""
    key, name, section, unit, (lo, hi), direction, limit, step = b
    assert match_analyte(name) is not None, f"precondition: {name!r} is a registry analyte"
    inside = limit + step if direction == "below" else limit - step
    beyond = limit - step if direction == "below" else limit + step
    for value, want in ((inside, None), (limit, None), (beyond, direction)):
        r = scored(name, round(value, 4), unit, lo, hi, section=section)
        assert r.analyte_key == key, (name, r.analyte_key)
        assert r.value_type in ("numeric", "qualified"), (name, r.value_type, r.note)
        assert beyond_review_critical(r.analyte_key, r.value, r.qualifier) == want, (name, value, unit, r.value)


@pytest.mark.parametrize("b", BOUNDARIES, ids=_id)
def test_a_value_beyond_each_limit_needs_review_as_looks_critical(b):
    key, name, section, unit, (lo, hi), direction, limit, step = b
    beyond = limit - step if direction == "below" else limit + step
    r, v = verdict(name, round(beyond, 4), unit, lo, hi, section=section)
    assert "NR-CRITICAL" in v.codes and v.needs_review, (name, beyond, v.codes)
    assert v.reasons[0] == LOOKS_CRITICAL


# ── Table C limits end to end (engine + review rules) ─────────────────────────────────────────────────────────────
# P2 review F2 found analytes the engine had no limit for; P3 T09 gave the engine its own limit inside each Table C
# guard band (haemoglobin > 19.9, haematocrit < 18 / > 61, pCO2 < 19 / > 67, pO2 < 43, bicarbonate < 10 / > 40). The
# review limits (REVIEW_CRITICAL, Table C's outer edges) stay as defence in depth, so a value needs review when it is
# beyond EITHER limit; the engine flags it critical when it is beyond its own. Expectations are hand-derived.

@pytest.mark.parametrize("name, section, value, unit, lo, hi, engine, review", [
    # haemoglobin high: engine limit 19.9, Table C critical above 21.0 g/dL
    ("Haemoglobin", "", 19.9, "g/dL", 13.0, 17.0, False, False),
    ("Haemoglobin", "", 20.0, "g/dL", 13.0, 17.0, True, True),
    ("Haemoglobin", "", 21.0, "g/dL", 13.0, 17.0, True, True),
    ("Haemoglobin", "", 21.1, "g/dL", 13.0, 17.0, True, True),
    # haematocrit: Kost 1990 means, critical below 18 % and above 61 % (engine and review agree)
    ("Haematocrit", "", 61, "%", 40, 50, False, False),
    ("Haematocrit", "", 62, "%", 40, 50, True, True),
    ("Haematocrit", "", 18, "%", 40, 50, False, False),
    ("Haematocrit", "", 17, "%", 40, 50, True, True),
    # pCO2: engine limits < 19 and > 67; Table C critical below 15 and above 70 mmHg
    ("pCO2", "arterial blood gas", 67, "mmHg", 35, 45, False, False),
    ("pCO2", "arterial blood gas", 68, "mmHg", 35, 45, True, True),
    ("pCO2", "arterial blood gas", 71, "mmHg", 35, 45, True, True),
    ("pCO2", "arterial blood gas", 19, "mmHg", 35, 45, False, False),
    ("pCO2", "arterial blood gas", 18, "mmHg", 35, 45, True, True),
    ("pCO2", "arterial blood gas", 14, "mmHg", 35, 45, True, True),
    # pO2: engine limit < 43; Table C critical below 40 mmHg (40 is exactly 50 % below 80)
    ("pO2", "arterial blood gas", 43, "mmHg", 80, 100, False, False),
    ("pO2", "arterial blood gas", 42, "mmHg", 80, 100, True, True),
    ("pO2", "arterial blood gas", 39, "mmHg", 80, 100, True, True),
    # bicarbonate: engine limits < 10 and > 40; Table C critical below 10 and above 45 mmol/L
    ("Bicarbonate", "", 10, "mmol/L", 22, 29, False, False),
    ("Bicarbonate", "", 9, "mmol/L", 22, 29, True, True),
    ("Bicarbonate", "", 40, "mmol/L", 22, 29, False, False),
    ("Bicarbonate", "", 41, "mmol/L", 22, 29, True, True),
    ("Bicarbonate", "", 46, "mmol/L", 22, 29, True, True),
])
def test_engine_and_review_limits_agree_exactly_at_each_boundary(name, section, value, unit, lo, hi, engine, review):
    r, v = verdict(name, value, unit, lo, hi, section=section)
    assert r.flag.startswith("CRITICAL") is engine, (name, value, r.flag)
    assert ("NR-CRITICAL" in v.codes) is review, (name, value, v.codes)
    if review:
        assert v.needs_review and v.reasons[0] == LOOKS_CRITICAL


def test_the_review_table_alone_still_flags_table_c_beyond_values_the_engine_might_not_limit():
    """Defence in depth (P2 F2): even with no engine limit, a blood value beyond Table C's outer edge is a review item.
    A hand-built scored row whose flag the engine left HIGH (as if it had no limit) still gets NR-CRITICAL."""
    from app.services.lab_engine.models import ScoredRow

    p = ParsedRow(name="pCO2", value=71.0, unit="mmHg", ref_low=35.0, ref_high=45.0, specimen="serum")
    r = ScoredRow(parsed=p, analyte_key="pco2", display_name="pCO2", value=71.0, unit="mmHg", note="", ref_low=35.0,
                  ref_high=45.0, range_source="report", flag="HIGH", value_type="numeric")
    assert "NR-CRITICAL" in review_verdict(r, RowContext()).codes


def test_reviewer_fixtures_haemoglobin_21_5_and_haematocrit_62_are_flagged(monkeypatch, tmp_path):
    """The review's two reproductions (offline, native PDF, male 45): before the fix both were prelim HIGH with no
    review code and were accepted implicitly at Confirm. Haemoglobin 21.5 g/dL is above Table C's 21.0; haematocrit
    62 % is above 61 %."""
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    from app.services import ocr_service
    from app.services.review.extract import extract_report

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    pdf = tmp_path / "f2.pdf"
    c = canvas.Canvas(str(pdf))
    for i, line in enumerate(["HAEMATOLOGY", "Haemoglobin 21.5 g/dL 13.0 - 17.0", "Haematocrit 62 % 40 - 50"]):
        c.drawString(60, 780 - 16 * i, line)
    c.save()
    out = extract_report(str(pdf), "lab", "male", 45)
    assert out.status == "ok"
    by = {r.name_raw: r for r in out.rows if r.kind == "row"}
    for name in ("Haemoglobin", "Haematocrit"):
        row = by[name]
        assert row.prelim_flag == "CRITICAL_HIGH", "P3 T09: the engine's own limits (19.9 g/dL, 61 %) now flag both"
        assert row.needs_review and row.review_codes[0] == "NR-CRITICAL", (name, row.review_codes)
        assert row.review_reason.startswith(LOOKS_CRITICAL)


# ── Unit conversions: the row's unit differs from the limit's ─────────────────────────────────────────────────────

@pytest.mark.parametrize("name, section, value, unit, lo, hi, critical", [
    # haemoglobin in g/L (x 0.1 -> g/dL): 211 g/L = 21.1 g/dL beyond 21.0; 210 g/L is exactly the limit
    ("Haemoglobin", "", 215, "g/L", 130, 170, True),
    ("Haemoglobin", "", 211, "g/L", 130, 170, True),
    ("Haemoglobin", "", 210, "g/L", 130, 170, False),
    ("Haemoglobin", "", 200, "g/L", 130, 170, False),
    # haemoglobin in mmol/L (x 1.611 -> g/dL): 13.2 mmol/L = 21.3 g/dL; 13.0 mmol/L = 20.9 g/dL
    ("Haemoglobin", "", 13.2, "mmol/L", 8.1, 10.6, True),
    ("Haemoglobin", "", 13.0, "mmol/L", 8.1, 10.6, False),
    # haematocrit as a fraction (x 100 -> %): 0.62 L/L = 62 %; 0.60 L/L = 60 %
    ("Haematocrit", "", 0.62, "L/L", 0.40, 0.50, True),
    ("Haematocrit", "", 0.60, "L/L", 0.40, 0.50, False),
    # glucose in mmol/L (x 18.016 -> mg/dL): 27.8 mmol/L = 500.8 mg/dL beyond 500; 2.1 mmol/L = 37.8 mg/dL below 40
    ("Glucose Fasting", "", 27.8, "mmol/L", 3.9, 5.5, True),
    ("Glucose Fasting", "", 2.1, "mmol/L", 3.9, 5.5, True),
    # creatinine in umol/L (/ 88.4 -> mg/dL): 900 umol/L = 10.2 mg/dL beyond 10.0; 870 umol/L = 9.8 mg/dL
    ("Serum Creatinine", "", 900, "umol/L", 62, 115, True),
    ("Serum Creatinine", "", 870, "umol/L", 62, 115, False),
    # calcium in mmol/L (x 4.008 -> mg/dL): 3.40 mmol/L = 13.6 mg/dL beyond 13.5; 1.45 mmol/L = 5.8 mg/dL below 6.0
    ("Serum Calcium", "", 3.40, "mmol/L", 2.12, 2.62, True),
    ("Serum Calcium", "", 1.45, "mmol/L", 2.12, 2.62, True),
    ("Serum Calcium", "", 3.30, "mmol/L", 2.12, 2.62, False),
    # counts as /cumm (= /uL): platelets 15,000 /cumm below 20 x10^3/uL; 25,000 /cumm is not
    ("Platelet Count", "", 15000, "/cumm", 150000, 450000, True),
    ("Platelet Count", "", 25000, "/cumm", 150000, 450000, False),
    # magnesium in mmol/L (x 2.431 -> mg/dL): 0.30 mmol/L = 0.73 mg/dL below 0.9
    ("Serum Magnesium", "", 0.30, "mmol/L", 0.70, 1.00, True),
])
def test_unit_conversions_are_the_engines_and_the_limit_is_judged_in_its_unit(name, section, value, unit, lo, hi,
                                                                             critical):
    r = scored(name, value, unit, lo, hi, section=section)
    assert r.value_type == "numeric", (name, unit, r.note)
    assert (beyond_review_critical(r.analyte_key, r.value, r.qualifier) is not None) is critical, (name, value, unit,
                                                                                                    r.value, r.unit)
    v = review_verdict(r, RowContext())
    assert ("NR-CRITICAL" in v.codes) is (critical or r.flag.startswith("CRITICAL")), (name, value, v.codes)


def test_an_unconvertible_unit_is_never_judged_critical_but_still_needs_review():
    """S6: haemoglobin 25 printed in mg/dL with its range in mg/dL is not a unit the engine can convert; the value is
    compared with the printed range only (unit_mismatch), never with a g/dL limit. NR-UNIT keeps it in review."""
    r, v = verdict("Haemoglobin", 25, "mg/dL", 13, 17)
    assert r.value_type == "unit_mismatch"
    assert "NR-CRITICAL" not in v.codes and "NR-UNIT" in v.codes and v.needs_review


# ── Qualifiers, read as the engine reads its own limits ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, qualifier, review, critical", [
    (70, ">", True, True),        # true value > 70: beyond the 70 mmHg review limit (and the engine's 67) for sure
    (75, ">", True, True),
    (65, ">", False, False),      # true value > 65: maybe not beyond 67 / 70
    (75, "<", False, False),      # true value < 75: may be normal
    (14, "<", True, True),        # true value < 14: below the 15 mmHg review limit (and the engine's 19) for sure
    (15, "<", True, True),        # true value < 15
    (15, "<=", False, True),      # true value <= 15: may be exactly the review limit, but below the engine's 19 for sure
])
def test_qualified_pco2(value, qualifier, review, critical):
    r = scored("pCO2", value, "mmHg", 35, 45, section="arterial blood gas", qualifier=qualifier)
    assert r.qualifier == qualifier and r.value_type == "qualified"
    assert (beyond_review_critical(r.analyte_key, r.value, r.qualifier) is not None) is review
    v = review_verdict(r, RowContext())
    assert ("NR-CRITICAL" in v.codes) is critical


# ── S5: never for urine, CSF, fluid or other specimens ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, value, unit, specimen", [
    ("Glucose", 20, "mg/dL", "csf"),            # CSF glucose 20 is not a blood glucose < 40
    ("Serum Potassium", 7.2, "mmol/L", "fluid"),
    ("Sodium", 170, "mmol/L", "urine"),         # spot urine sodium is never hypernatraemia
    ("Haemoglobin", 22, "g/dL", "other"),
    ("pCO2", 80, "mmHg", "fluid"),
])
def test_non_blood_specimens_never_get_a_blood_critical(name, value, unit, specimen):
    r, v = verdict(name, value, unit, specimen=specimen)
    assert "NR-CRITICAL" not in v.codes, (name, specimen, v.codes)
    assert not r.flag.startswith("CRITICAL")


@pytest.mark.parametrize("specimen", ["urine", "csf", "fluid", "other"])
def test_review_table_guards_s5_itself_even_if_a_blood_key_reached_a_non_blood_row(specimen):
    """Defence in depth: the engine's S5 floor already drops a blood analyte on a non-blood row (key None, so the table
    is never consulted). The review rule checks the specimen itself too, so a future engine change cannot leak a
    blood critical onto urine/CSF/fluid: a hand-built scored row with a blood key and a non-blood specimen."""
    from app.services.lab_engine.models import ScoredRow

    p = ParsedRow(name="Haemoglobin", value=22.0, unit="g/dL", ref_low=13.0, ref_high=17.0, specimen=specimen)
    r = ScoredRow(parsed=p, analyte_key="hemoglobin", display_name="Haemoglobin", value=22.0, unit="g/dL", note="",
                  ref_low=13.0, ref_high=17.0, range_source="report", flag="HIGH", value_type="numeric")
    assert "NR-CRITICAL" not in review_verdict(r, RowContext()).codes
    p.specimen = "serum"
    assert "NR-CRITICAL" in review_verdict(r, RowContext()).codes


def test_urine_section_heading_sets_the_specimen_and_no_blood_critical_follows():
    r, v = text_codes("URINE SPOT ELECTROLYTES\nSodium 170 mmol/L")
    assert r.parsed.specimen == "urine" and "NR-CRITICAL" not in v.codes


def test_an_unknown_specimen_may_be_blood_so_a_critical_looking_value_is_flagged():
    """A mixed report's row before any heading: the specimen is unknown (NR-SPECIMEN) and the engine treats it as
    possibly blood (S5 floor unchanged), so a Table C value is flagged too (review only, never an alert)."""
    r, v = verdict("Haemoglobin", 21.5, "g/dL", 13.0, 17.0, specimen="unknown")
    assert {"NR-CRITICAL", "NR-SPECIMEN"} <= set(v.codes)


# ── Control: ordinary abnormal values get no extra review ────────────────────────────────────────────────────────

@pytest.mark.parametrize("line", [
    "Haemoglobin 18.0 g/dL 13.0 - 17.0",           # HIGH (polycythaemia range), inside Table C's 18.5-21.0 guard
    "Haemoglobin 11.5 g/dL 13.0 - 17.0",           # LOW, anaemia
    "Haematocrit 55 % 40 - 50",                    # HIGH
    "ARTERIAL BLOOD GAS\npCO2 52 mmHg 35 - 45",    # HIGH, hypercapnia that is not critical
    "ARTERIAL BLOOD GAS\npO2 70 mmHg 80 - 100",    # LOW, mild hypoxaemia
    "Bicarbonate 18 mmol/L 22 - 29",               # LOW
    "Bicarbonate 33 mmol/L 22 - 29",               # HIGH
    "Serum Potassium 5.6 mmol/L 3.5 - 5.1",        # HIGH, below the engine's and Table C's limits
    "Serum Sodium 131 mmol/L 135 - 145",           # LOW
    "Glucose Fasting 250 mg/dL 70 - 100",          # HIGH, diabetic range
    "Total Leucocyte Count 14.0 x10^3/uL 4.0 - 11.0",
    "Platelet Count 120 x10^3/uL 150 - 450",
    "Serum Creatinine 2.5 mg/dL 0.7 - 1.3",
    "Serum Calcium 11.2 mg/dL 8.5 - 10.5",
    "INR 2.5 0.8 - 1.2",                           # therapeutic anticoagulation range
])
def test_ordinary_abnormal_values_add_no_review_burden(line):
    r, v = text_codes(line)
    assert r.flag in ("HIGH", "LOW"), (line, r.flag)
    assert v.codes == [], (line, v.codes)


def test_normal_rows_stay_certain():
    for line in ("Haemoglobin 14.2 g/dL 13.0 - 17.0", "ARTERIAL BLOOD GAS\npCO2 40 mmHg 35 - 45",
                 "Bicarbonate 25 mmol/L 22 - 29", "Haematocrit 45 % 40 - 50"):
        r, v = text_codes(line)
        assert r.flag == "NORMAL" and v.codes == [], (line, v.codes)


# ── Drift: the app's constants equal Table C (tools/eval/critical_table.py) ─────────────────────────────────────

def _to_table_c_unit(key: str, value: float) -> float:
    """An app limit (engine canonical unit) in Table C's conventional unit, through the eval's own converter."""
    out, _ = eval_units.to_canonical(key, value, REGISTRY[key].unit)
    return out


def test_app_table_equals_table_c_for_every_analyte_both_cover():
    shared = sorted(set(REVIEW_CRITICAL) & set(critical_table.CRITICAL))
    assert len(shared) >= 20, shared
    for key in shared:
        e = critical_table.CRITICAL[key]
        want_below = e.low_guard[0] if e.low_guard is not None else None
        want_above = e.high_guard[1] if e.high_guard is not None else None
        below, above = REVIEW_CRITICAL[key]
        for got, want, side in ((below, want_below, "below"), (above, want_above, "above")):
            assert (got is None) == (want is None), (key, side, got, want)
            if got is not None:
                assert math.isclose(_to_table_c_unit(key, got), want, rel_tol=1e-9), (key, side, got, want)


def test_every_table_c_analyte_the_engine_knows_is_covered():
    missing = [k for k in critical_table.CRITICAL if k in REGISTRY and k not in REVIEW_CRITICAL]
    assert missing == []
    # the only Table C key without an engine analyte shares the glucose limits the app applies to every glucose key
    assert [k for k in critical_table.CRITICAL if k not in REGISTRY] == ["glucose_capillary"]


@pytest.mark.parametrize("key", sorted(set(REVIEW_CRITICAL) & set(critical_table.CRITICAL)))
def test_app_and_table_c_agree_on_a_sweep_of_values(key):
    """``beyond_review_critical`` and Table C's ``critical_direction`` give the same answer on values around and far
    from each limit (in each module's own unit)."""
    below, above = REVIEW_CRITICAL[key]
    anchors = [v for v in (below, above) if v is not None]
    probes = {0.0}
    for a in anchors:
        for f in (0.5, 0.9, 0.99, 0.999, 1.0, 1.001, 1.01, 1.1, 2.0):
            probes.add(a * f)
    words = {"low": "below", "high": "above", None: None}
    for v in sorted(probes):
        mine = beyond_review_critical(key, v)
        theirs = words[critical_table.critical_direction(key, _to_table_c_unit(key, v))]
        assert mine == theirs, (key, v, mine, theirs)


def test_haematocrit_limits_sit_outside_the_corpus_cap_so_no_corpus_value_is_critical():
    """Table C caps generated haematocrit at 22-57 % instead of listing a critical limit; the app's Kost limits
    (18, 61) must lie outside that cap, or a corpus value the judge calls non-critical would read as critical."""
    lo_cap, hi_cap = critical_table.CAPS["hematocrit"]
    below, above = REVIEW_CRITICAL["hematocrit"]
    assert below < lo_cap and above > hi_cap
    assert "hematocrit" not in critical_table.CRITICAL


def test_app_does_not_import_the_eval_package():
    """app/ must not depend on tools/ (the judge stays independent of the product)."""
    import ast
    import pathlib

    src = pathlib.Path(rules.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
            assert not any(n == "tools" or n.startswith("tools.") for n in names), names
