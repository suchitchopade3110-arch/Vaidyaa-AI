"""Specimen-specific analytes and urine/CSF handling tests (plans/P3.md §9.2, SPX-01…10)."""

# ══ P3 T03: Appendix A reproductions for specimen-specific analytes (plans/P3.md section 3: A-N3a-d, A-N12) ═══════
# Fictional data. Urine and CSF values are never read against blood limits (S5): no critical, no serum interpretation.
import pytest  # noqa: E402

from tests.p3_helpers import read, text_line, write_pdf  # noqa: E402


def _lines(*texts, y0=100.0, pitch=16.0):
    return [text_line(y0 + i * pitch, t) for i, t in enumerate(texts)]


@pytest.mark.usefixtures("p3_offline")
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
def test_a_n3b_urine_creatinine_is_normal_against_its_printed_range_and_not_renal_failure(tmp_path):
    rd = read(write_pdf(tmp_path / "n3b.pdf", [_lines("URINE", "Creatinine 88 mg/dL 39-259")]), "male", 50)
    row = rd.one("creatinine")
    assert row.analyte_key == "urine_creatinine" and row.prelim_flag == "NORMAL"
    assert "renal failure" not in rd.response_text()


@pytest.mark.usefixtures("p3_offline")
def test_a_n3c_urine_glucose_1000_is_high_not_critical(tmp_path):
    """Urine glucose 1000 mg/dL against a printed '< 15' is HIGH; 'diabetic crisis' is a blood rule (S5)."""
    rd = read(write_pdf(tmp_path / "n3c.pdf", [_lines("URINE", "Glucose 1000 mg/dL < 15")]), "male", 50)
    row = rd.one("glucose")
    assert row.analyte_key == "urine_glucose" and row.prelim_flag == "HIGH"
    assert "diabetic crisis" not in rd.response_text()


@pytest.mark.usefixtures("p3_offline")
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
def test_a_n12_a_phone_number_is_not_the_urine_ph_and_no_legacy_rows_are_invented(tmp_path):
    lines = _lines("Ph: 0422-2345678", "URINE ROUTINE EXAMINATION", "pH 6.0", "Colour Pale yellow", "Protein Nil")
    rd = read(write_pdf(tmp_path / "n12.pdf", [lines]), None, None)
    ph = [r for r in rd.rows if r.analyte_key == "urine_ph"]
    assert len(ph) == 1 and ph[0].value_num == 6.0 and ph[0].prelim_flag == "NORMAL"
    assert not [r for r in rd.rows if "0422" in (r.value_raw or "") or "0422" in (r.source_text or "")]
    assert "0422" not in rd.unread_text()
    assert not [r for r in rd.rows if "blood=count" in (r.name_raw or "").lower() or "casts" in (r.name_raw or "").lower()]
    assert all(r.origin == "text" for r in rd.rows)


# ══ P3 T09: registry content, specimen variants, qualitative / titre / info results (SPX-01…10) ══════════════════

def _parsed(name, value=None, *, text=None, unit=None, lo=None, hi=None, specimen=None, section="", ref_text=None,
            titre=None, cutoff=None, qualifier=None):
    from app.services.lab_engine.models import ParsedRow

    return ParsedRow(name=name, value=value, text_value=text, unit=unit, ref_low=lo, ref_high=hi, specimen=specimen,
                     section=section, ref_text=ref_text, titre=titre, titre_cutoff=cutoff, qualifier=qualifier,
                     line=f"{name} {value if value is not None else text}")


def _score(p, sex="M", age=45):
    from app.services.lab_engine import analyze_lab_rows

    rows = analyze_lab_rows([p], sex, age).rows
    assert len(rows) == 1
    return rows[0]


def test_spx_01_no_urine_or_csf_analyte_carries_a_critical_limit():
    """S5: a blood limit never applies to urine or CSF, and none is registered for them."""
    from app.services.lab_engine.analytes import REGISTRY

    specimen_keys = [k for k, a in REGISTRY.items() if a.specimen or k.startswith(("urine_", "csf_"))]
    assert len(specimen_keys) >= 25
    assert not [k for k in specimen_keys if REGISTRY[k].criticals], "a urine/CSF analyte has a critical limit"


def test_spx_02_the_contract_keys_are_all_registered_with_their_kinds():
    from app.services.lab_engine.analytes import REGISTRY

    qualitative = {"hiv_screen", "hbsag", "anti_hcv", "vdrl", "dengue_ns1", "dengue_igm", "urine_protein",
                   "urine_glucose", "urine_ketones", "urine_blood", "urine_bilirubin", "urine_urobilinogen",
                   "urine_nitrite", "urine_leukocyte_esterase", "urine_casts", "urine_bacteria"}
    titre = {"widal_o", "widal_h", "widal_ah", "widal_bh"}
    info = {"blood_group_abo", "blood_group_rh", "urine_colour", "urine_appearance", "urine_crystals",
            "csf_appearance", "csf_neutrophils_pct", "csf_lymphocytes_pct"}
    numeric = {"urine_sodium", "urine_potassium", "urine_creatinine", "csf_glucose", "csf_protein", "csf_wbc",
               "csf_chloride", "ra_factor", "aso"}
    assert len(qualitative | titre | info | numeric) == 37
    for keys, kind in ((qualitative, "qualitative"), (titre, "titre"), (info, "info"), (numeric, "numeric")):
        for key in keys:
            assert key in REGISTRY and REGISTRY[key].kind == kind, (key, kind)


@pytest.mark.parametrize("name,specimen,key", [
    ("Sodium", None, "sodium"), ("Sodium", "serum", "sodium"), ("Sodium", "urine", "urine_sodium"),
    ("Potassium", "urine", "urine_potassium"), ("Glucose", "csf", "csf_glucose"), ("Glucose", "urine", "urine_glucose"),
    ("Protein", "csf", "csf_protein"), ("Protein", "urine", "urine_protein"), ("Creatinine", "urine", "urine_creatinine"),
    ("Blood", "urine", "urine_blood"), ("Neutrophils", "csf", "csf_neutrophils_pct"),
    ("Appearance", "csf", "csf_appearance"), ("Appearance", "urine", "urine_appearance"),
    ("Sodium, Urine", None, "urine_sodium"), ("Glucose, CSF", None, "csf_glucose"),
    ("Total Cell Count, CSF", None, "csf_wbc"), ("RBC", "urine", "urine_rbc"), ("WBC", "urine", "urine_pus_cells"),
])
def test_spx_03_specimen_variants_resolve_only_with_a_specimen(name, specimen, key):
    from app.services.lab_engine.analytes import match_analyte

    assert match_analyte(name, specimen).key == key


@pytest.mark.parametrize("name", ["Blood", "Colour", "Appearance", "Protein", "Casts", "Crystals", "Neutrophils"])
def test_spx_03b_a_bare_specimen_word_with_no_specimen_is_never_guessed(name):
    from app.services.lab_engine.analytes import match_analyte

    hit = match_analyte(name)
    assert hit is None or not hit.key.startswith(("urine_", "csf_")) or name in ("Casts",), (name, hit and hit.key)


def test_spx_04_a_urine_row_is_never_scored_against_a_blood_limit():
    """Sodium 112 mmol/L: critical in blood (< 118), meaningless in a spot urine."""
    serum = _score(_parsed("Sodium", 112.0, unit="mmol/L", lo=135.0, hi=145.0, specimen="serum"))
    urine = _score(_parsed("Sodium", 112.0, unit="mmol/L", lo=135.0, hi=145.0, specimen="urine"))
    assert serum.flag == "CRITICAL_LOW"
    assert urine.analyte_key == "urine_sodium" and not urine.flag.startswith("CRITICAL") and not urine.critical


def test_spx_05_the_clinician_changing_the_specimen_changes_the_key_and_drops_the_blood_limit():
    from app.services.review import rows as rows_mod

    blood = _parsed("Potassium", 6.9, unit="mmol/L", lo=3.5, hi=5.1, specimen="serum")
    assert _score(blood).flag == "CRITICAL_HIGH"                   # 6.9 > 6.5: critical under every policy
    edited = rows_mod.apply_row_edit(blood, specimen="urine")
    row = _score(edited)
    assert row.analyte_key == "urine_potassium" and row.flag == "HIGH"      # against the printed 3.5-5.1, no critical
    back = _score(rows_mod.apply_row_edit(edited, specimen="serum"))
    assert back.analyte_key == "potassium" and back.flag == "CRITICAL_HIGH"


@pytest.mark.parametrize("name,text,flag", [
    ("Protein", "Nil", "NEGATIVE"), ("Protein", "Trace", "POSITIVE"), ("Glucose", "1+", "POSITIVE"),
    ("Ketones", "Absent", "NEGATIVE"), ("Blood", "3+", "POSITIVE"), ("Nitrite", "Negative", "NEGATIVE"),
    ("Nitrite", "Positive", "POSITIVE"), ("Urobilinogen", "Normal", "NEGATIVE"), ("Bilirubin", "++", "POSITIVE"),
    ("Leukocyte Esterase", "Nil", "NEGATIVE"), ("Casts", "Absent", "NEGATIVE"), ("Bacteria", "Present", "POSITIVE"),
])
def test_spx_06_dipstick_words_are_graded_against_negative_and_positive_classes(name, text, flag):
    row = _score(_parsed(name, text=text, specimen="urine"))
    assert row.flag == flag and row.analyte_key.startswith("urine_")


@pytest.mark.parametrize("name,text,key,specimen", [
    ("Colour", "Pale yellow", "urine_colour", "urine"), ("Appearance", "Slightly turbid", "urine_appearance", "urine"),
    ("Crystals", "Absent", "urine_crystals", "urine"), ("Appearance", "Hazy", "csf_appearance", "csf"),
    ("Blood Group", "AB", "blood_group_abo", "serum"), ("Rh Type", "Negative", "blood_group_rh", "serum"),
])
def test_spx_07_identity_and_description_results_are_info_and_never_abnormal(name, text, key, specimen):
    row = _score(_parsed(name, text=text, specimen=specimen))
    assert row.analyte_key == key and row.flag == "INFO" and row.value_type == "informational"


def test_spx_08_a_microscopy_count_of_nil_is_zero_against_the_printed_or_registry_range():
    assert _score(_parsed("RBC", text="Nil", unit="/hpf", ref_text="0-2", specimen="urine")).flag == "NORMAL"
    row = _score(_parsed("Pus cells", text="Nil", specimen="urine"))                # registry range 0-5 per hpf
    assert row.flag == "NORMAL" and row.range_source == "registry"
    # a count that is not Nil is read as before
    assert _score(_parsed("Pus cells", 12.0, unit="/hpf", specimen="urine")).flag == "HIGH"


@pytest.mark.parametrize("titre,cutoff,flag", [(160, 80, "POSITIVE"), (80, 80, "POSITIVE"), (40, 80, "NEGATIVE"),
                                               (20, 160, "NEGATIVE"), (320, 160, "POSITIVE")])
def test_spx_09_a_titre_at_or_above_the_printed_cutoff_is_positive(titre, cutoff, flag):
    row = _score(_parsed("Widal S. Typhi O", text=f"1:{titre}", titre=titre, cutoff=cutoff, specimen="serum"))
    assert row.analyte_key == "widal_o" and row.flag == flag and row.value_type == "titre"


def test_spx_10_a_titre_without_a_cutoff_is_unknown_and_reviewed_with_nr_titre():
    from app.services.review.rules import review_verdict

    row = _score(_parsed("Widal S. Typhi H", text="1:320", titre=320, specimen="serum"))
    assert row.flag == "UNKNOWN" and row.value_type == "titre"
    verdict = review_verdict(row)
    assert "NR-TITRE" in verdict.codes and verdict.needs_review and "cut-off" in verdict.reason
    with_cutoff = review_verdict(_score(_parsed("Widal S. Typhi H", text="1:320", titre=320, cutoff=80,
                                               specimen="serum")))
    assert "NR-TITRE" not in with_cutoff.codes


def test_spx_11_the_tokenizer_reads_titres_cutoffs_grades_and_word_results():
    from app.services.lab_engine.tokenizer import parse_lab_text

    text = "\n".join(["WIDAL TEST", "Widal S. Typhi O 1:160", "Widal S. Typhi H 1:320   Significant titre: >= 1:160",
                      "Widal S. Paratyphi AH 1:40", "Significant titre: >= 1:80", "URINE ROUTINE EXAMINATION",
                      "Colour Pale yellow", "Protein 2+", "Urobilinogen Normal", "Some prose about colour here"])
    rows, unread = parse_lab_text(text)
    by_name = {r.name: r for r in rows}
    assert unread == 0
    assert (by_name["Widal S. Typhi O"].titre, by_name["Widal S. Typhi O"].titre_cutoff) == (160, 80)
    assert (by_name["Widal S. Typhi H"].titre, by_name["Widal S. Typhi H"].titre_cutoff) == (320, 160)   # its own wins
    assert by_name["Widal S. Paratyphi AH"].titre_cutoff == 80
    assert by_name["Colour"].text_value == "Pale yellow" and by_name["Protein"].text_value == "2+"
    assert by_name["Urobilinogen"].text_value == "Normal" and len(rows) == 6


def test_spx_12_a_cutoff_note_never_reaches_a_titre_in_another_section():
    from app.services.lab_engine.tokenizer import parse_lab_text

    text = "\n".join(["WIDAL TEST", "Widal S. Typhi O 1:80", "BRUCELLA TEST", "Significant titre: >= 1:160"])
    rows, _ = parse_lab_text(text)
    assert [r.titre_cutoff for r in rows] == [None]


def test_spx_13_urine_rows_are_read_by_the_engine_and_never_by_the_legacy_regex(tmp_path):
    lines = _lines("URINE ROUTINE EXAMINATION", "Colour Straw", "Protein Nil", "Glucose Nil", "Ketones Absent",
                   "Pus cells 1-2 /hpf", "RBC Nil")
    rd = read(write_pdf(tmp_path / "spx13.pdf", [lines]), "male", 40)
    assert {r.analyte_key for r in rd.rows} >= {"urine_colour", "urine_protein", "urine_glucose", "urine_ketones",
                                                  "urine_pus_cells", "urine_rbc"}
    assert all(r.origin == "text" and r.specimen == "urine" for r in rd.rows)
    assert not {c for r in rd.rows for c in r.review_codes} & {"NR-LEGACY-URINE", "NR-UNKNOWN-TEST", "NR-SPECIMEN"}


def test_spx_14_serology_and_blood_group_rows_need_no_review_when_read_cleanly(tmp_path):
    lines = _lines("SEROLOGY", "HBsAg Non-Reactive", "Anti-HCV Non-Reactive", "BLOOD GROUP", "Blood Group O",
                   "Rh Type Positive")
    rd = read(write_pdf(tmp_path / "spx14.pdf", [lines]), "male", 40)
    assert {r.analyte_key for r in rd.rows} == {"hbsag", "anti_hcv", "blood_group_abo", "blood_group_rh"}
    assert [r.prelim_flag for r in rd.rows] == ["NEGATIVE", "NEGATIVE", "INFO", "INFO"]
    assert not any(r.needs_review for r in rd.rows), [(r.name_raw, r.review_codes) for r in rd.rows]


def test_spx_15_a_label_must_start_a_line_for_the_urine_regex_reader():
    """"Ph: 0422-2345678" is a telephone line, and a pH is one number: neither is a urine pH (FR-2.9, N12)."""
    from app.services import clinical_ner_service as ner

    phone = ner._extract_urine_entities_regex("Ph: 0422-2345678\nProtein Nil")
    assert phone["dipstick"]["ph"]["value"] == ""
    inline = ner._extract_urine_entities_regex("Sample for pH 7.0 testing\nProtein Nil")
    assert inline["dipstick"]["ph"]["value"] == ""                    # "ph" is not at the start of a line
    real = ner._extract_urine_entities_regex("pH 6.0\nProtein Nil")
    assert real["dipstick"]["ph"]["value"] == "6.0"


def test_spx_16_a_titre_is_read_from_its_text_so_a_clinician_edit_changes_the_flag():
    """The oracle and the clinician edit rows by text: "1:40" against a printed "Significant titre: >= 1:80" is
    NEGATIVE; the clinician correcting it to 1:160 makes it POSITIVE, whatever the extractor stored."""
    from app.services.review import rows as rows_mod

    p = _parsed("Widal S. Typhi O", text="1:40", ref_text="Significant titre: >= 1:80", specimen="serum")
    assert _score(p).flag == "NEGATIVE"
    edited = rows_mod.apply_row_edit(p, value_raw="1:160")
    assert edited.text_value == "1:160" and _score(edited).flag == "POSITIVE"
    stale = _parsed("Widal S. Typhi O", text="1:160", titre=40, cutoff=80, specimen="serum")        # stale stored titre
    assert _score(stale).flag == "POSITIVE"
    # a bare comparator is a cut-off too; an edit of the range text replaces the stored cut-off
    bare = _parsed("Widal S. Typhi H", text="1:80", ref_text=">= 1:160", specimen="serum")
    assert _score(bare).flag == "NEGATIVE"
    cleared = rows_mod.apply_row_edit(_parsed("Widal S. Typhi H", text="1:80", cutoff=80, specimen="serum"), ref_text="")
    assert _score(cleared).flag == "UNKNOWN"


def test_spx_17_a_urine_panel_sub_heading_keeps_the_urine_specimen():
    """"Chemical Examination" names no specimen, but it sits inside "URINE ROUTINE EXAMINATION": its rows are urine
    rows (S5), not rows of unknown specimen."""
    from app.services.lab_engine.tokenizer import parse_lab_text

    text = "\n".join(["URINE ROUTINE EXAMINATION", "Physical Examination", "Colour Straw", "Chemical Examination",
                      "Protein Negative", "Microscopic Examination", "RBC 0-2 /hpf", "COMPLETE BLOOD COUNT",
                      "Hemoglobin 14.0 g/dL 13.0-17.0", "Special Tests", "DENGUE PANEL", "Dengue NS1 Antigen Negative"])
    rows, _ = parse_lab_text(text)
    from app.services.review.specimen import specimen_from_section

    by = {r.name: specimen_from_section(r.section) for r in rows}
    assert by["Colour"] == by["Protein"] == by["RBC"] == "urine"
    assert by["Hemoglobin"] == "serum" and by["Dengue NS1 Antigen"] is None      # a new panel never inherits urine


def test_spx_18_description_words_are_read_only_for_registry_analytes():
    from app.services.lab_engine.tokenizer import parse_lab_text

    rows, unread = parse_lab_text("URINE ROUTINE EXAMINATION\nColour Pale yellow\nThe colour of the sample was pale\n"
                                  "Remarks Sample received in good condition")
    assert [r.name for r in rows] == ["Colour"] and unread == 0


def test_spx_19_c_reactive_protein_is_a_test_name_not_a_reactive_result():
    from app.services.lab_engine.tokenizer import parse_lab_text

    rows, _ = parse_lab_text("C Reactive Protein 3.9 mg/L < 5.0\nCRP Reactive")
    assert [(r.name, r.value, r.text_value) for r in rows] == [("C Reactive Protein", 3.9, None), ("CRP", None, "Reactive")]


def test_spx_20_a_nil_microscopy_row_keeps_its_unit_and_printed_range():
    from app.services.lab_engine.tokenizer import parse_lab_text

    rows, unread = parse_lab_text("URINE ROUTINE EXAMINATION\nRBC Nil /hpf 0 - 2\nPus Cells Nil /hpf")
    assert unread == 0 and [(r.name, r.text_value, r.unit) for r in rows] == [("RBC", "Nil", "/hpf"),
                                                                               ("Pus Cells", "Nil", "/hpf")]
    assert (rows[0].ref_low, rows[0].ref_high) == (0.0, 2.0)
    assert _score(rows[0]).flag == "NORMAL" and _score(rows[0]).range_source == "report"
