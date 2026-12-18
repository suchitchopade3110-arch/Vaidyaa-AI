"""Specimen-specific analytes and urine/CSF handling tests (plans/P3.md §9.2, SPX-01…10)."""

# ══ P3 T03: Appendix A reproductions for specimen-specific analytes (plans/P3.md section 3: A-N3a-d, A-N12) ═══════
# Fictional data. Urine and CSF values are never read against blood limits (S5): no critical, no serum interpretation.
import pytest  # noqa: E402

from tests.p3_helpers import p3_xfail, read, text_line, write_pdf  # noqa: E402


def _lines(*texts, y0=100.0, pitch=16.0):
    return [text_line(y0 + i * pitch, t) for i, t in enumerate(texts)]


@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T09", "urine spot electrolytes are read as serum sodium and potassium")
def test_a_n3a_spot_urine_electrolytes_have_no_universal_range_and_no_serum_reading(tmp_path):
    """Urine sodium 38 and potassium 42 mmol/L have no universal reference range: UNKNOWN + NR-NORANGE. Read as
    serum, 38 would be a hyponatraemia critical and 42 a hyperkalaemia critical (S5)."""
    pdf = write_pdf(tmp_path / "n3a.pdf", [_lines("URINE SPOT ELECTROLYTES", "Sodium 38 mmol/L",
                                                  "Potassium 42 mmol/L")])
    rd = read(pdf, "male", 50)
    na, k = rd.one("sodium"), rd.one("potassium")
    assert (na.analyte_key, k.analyte_key) == ("urine_sodium", "urine_potassium")
    assert na.specimen == "urine" and k.specimen == "urine"
    for row in (na, k):
        assert row.prelim_flag == "UNKNOWN" and "NR-NORANGE" in rd.codes(row)
    text = rd.response_text()
    assert "hyponatremia" not in text and "hyponatraemia" not in text and "hyperkalemia" not in text
    assert "hyperkalaemia" not in text


@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T09", "urine creatinine is read as serum creatinine")
def test_a_n3b_urine_creatinine_is_normal_against_its_printed_range_and_not_renal_failure(tmp_path):
    rd = read(write_pdf(tmp_path / "n3b.pdf", [_lines("URINE", "Creatinine 88 mg/dL 39-259")]), "male", 50)
    row = rd.one("creatinine")
    assert row.analyte_key == "urine_creatinine" and row.prelim_flag == "NORMAL"
    assert "renal failure" not in rd.response_text()


@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T09", "urine glucose is read as blood glucose")
def test_a_n3c_urine_glucose_1000_is_high_not_critical(tmp_path):
    """Urine glucose 1000 mg/dL against a printed '< 15' is HIGH; 'diabetic crisis' is a blood rule (S5)."""
    rd = read(write_pdf(tmp_path / "n3c.pdf", [_lines("URINE", "Glucose 1000 mg/dL < 15")]), "male", 50)
    row = rd.one("glucose")
    assert row.analyte_key == "urine_glucose" and row.prelim_flag == "HIGH"
    assert "diabetic crisis" not in rd.response_text()


@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T09", "CSF values are read against blood analytes or are unknown")
def test_a_n3d_csf_values_use_the_printed_csf_ranges_and_never_a_critical(tmp_path):
    pdf = write_pdf(tmp_path / "n3d.pdf", [_lines("CSF ANALYSIS", "Glucose 28 mg/dL 40-70", "Protein 62 mg/dL 15-45",
                                                  "Neutrophils 10 %", "Lymphocytes 90 %")])
    rd = read(pdf, "male", 50)
    glucose, protein = rd.one("glucose"), rd.one("protein")
    assert (glucose.analyte_key, glucose.prelim_flag) == ("csf_glucose", "LOW")
    assert (protein.analyte_key, protein.prelim_flag) == ("csf_protein", "HIGH")
    diff = {r.analyte_key: r.prelim_flag for r in rd.rows if r.name_raw in ("Neutrophils", "Lymphocytes")}
    assert diff == {"csf_neutrophils_pct": "INFO", "csf_lymphocytes_pct": "INFO"}
    assert not [r for r in rd.rows if (r.prelim_flag or "").startswith("CRITICAL")]


@pytest.mark.usefixtures("p3_offline")
@p3_xfail("T09", "the phone line is an unread line (admin classifier T07) and urine rows still come from the legacy reader")
def test_a_n12_a_phone_number_is_not_the_urine_ph_and_no_legacy_rows_are_invented(tmp_path):
    lines = _lines("Ph: 0422-2345678", "URINE ROUTINE EXAMINATION", "pH 6.0", "Colour Pale yellow", "Protein Nil")
    rd = read(write_pdf(tmp_path / "n12.pdf", [lines]), None, None)
    ph = [r for r in rd.rows if r.analyte_key == "urine_ph"]
    assert len(ph) == 1 and ph[0].value_num == 6.0 and ph[0].prelim_flag == "NORMAL"
    assert not [r for r in rd.rows if "0422" in (r.value_raw or "") or "0422" in (r.source_text or "")]
    assert "0422" not in rd.unread_text()
    assert not [r for r in rd.rows if "blood=count" in (r.name_raw or "").lower() or "casts" in (r.name_raw or "").lower()]
    assert all(r.origin == "text" for r in rd.rows)
