"""Urine handling in the review flow (app/services/review/urine.py): the legacy reader's proposals at extraction
(every one still needs review) and the urine entities rebuilt, for scoring, from confirmed rows only (S1).
Expectations are derived from the module's contract and from urinalysis practice (dipstick grades, casts, pus
cells per high-power field). All data is fictional."""
from __future__ import annotations

import logging
import sys
import types
from types import SimpleNamespace

import pytest

from app.services.review import urine


def _row(name, text=None, value=None, flag="NORMAL", unit=""):
    return SimpleNamespace(display_name=name, text_value=text, value=value, flag=flag, unit=unit)


# ── scoring side ──────────────────────────────────────────────────────────────────────────────────────────────

def test_entities_have_the_shape_the_pattern_rules_read_and_nothing_when_no_rows():
    e = urine.urine_entities_from_rows([])
    assert e == {"report_type": "urinalysis", "dipstick": {}, "microscopy": {"casts": {}}, "quantitative": {},
                 "detected_patterns": [], "conditions": [], "urgency": "routine"}


def test_casts_are_present_when_flagged_or_reported_present_and_absent_otherwise():
    e = urine.urine_entities_from_rows([
        _row("Urine RBC Casts", text="Seen", flag="POSITIVE"),          # red-cell casts, flagged
        _row("White Blood Cell Casts", text="Absent"),                    # white-cell casts, not flagged
        _row("Granular Casts", text="Few", flag="HIGH"),
        _row("Waxy Casts", text="Present"),                               # not flagged, but reported present
        _row("Hyaline Cast", text="Absent"),                              # any other cast keeps its own name
    ])
    assert e["microscopy"]["casts"] == {"rbc_casts": "present", "wbc_casts": "absent", "granular_casts": "present",
                                        "waxy_casts": "present", "hyaline_cast": "absent"}
    assert urine.urine_entities_from_rows([_row("Pus Cell Casts", flag="CRITICAL_HIGH")]
                                          )["microscopy"]["casts"] == {"wbc_casts": "present"}   # pus = white cells


def test_microscopy_cells_keep_value_unit_and_an_abnormal_or_normal_flag():
    e = urine.urine_entities_from_rows([
        _row("Pus Cells", value=12.0, flag="HIGH", unit="/hpf"),
        _row("Red Blood Cells", value=1.0, flag="NORMAL", unit="/hpf"),
        _row("Epithelial Cells", text="Occasional"),
        _row("Bacteria", text="Seen", flag="POSITIVE"),
    ])
    m = e["microscopy"]
    assert m["wbc"] == {"value": "12", "unit": "/hpf", "flag": "abnormal"}
    assert m["rbc"] == {"value": "1", "unit": "/hpf", "flag": "normal"}
    assert m["epithelial_cells"] == {"value": "Occasional", "unit": "", "flag": "normal"}
    assert m["bacteria"] == "present"
    assert urine.urine_entities_from_rows([_row("Bacteria", text="Nil")])["microscopy"]["bacteria"] == "absent"


def test_dipstick_rows_map_to_their_keys_first_row_wins_and_unknown_rows_are_ignored():
    e = urine.urine_entities_from_rows([
        _row("Urine Glucose", text="Negative"),
        _row("Nitrite", text="Positive", flag="POSITIVE"),
        _row("Leucocyte Esterase", text="1+", flag="HIGH"),
        _row("Protein", text="Trace"),
        _row("Urine pH", value=6.5),
        _row("Specific Gravity", value=1.015),
        _row("Occult Blood", text="Negative"),
        _row("Ketone Bodies", text="Negative"),
        _row("Urobilinogen", text="Normal"),
        _row("Bilirubin", text="Negative"),
        _row("Colour", text="Yellow"),                                    # not a dipstick parameter: ignored
        _row("Urine Glucose", text="4+", flag="HIGH"),                    # a duplicate never replaces the first
    ])
    d = e["dipstick"]
    assert set(d) == {"glucose", "nitrite", "leukocyte_esterase", "protein", "ph", "specific_gravity", "blood",
                      "ketones", "urobilinogen", "bilirubin"}
    assert d["glucose"] == {"value": "Negative", "unit": "", "flag": "normal"}          # first wins, not the 4+
    assert d["nitrite"]["flag"] == "abnormal" and d["leukocyte_esterase"]["flag"] == "abnormal"
    assert d["ph"]["value"] == "6.5" and d["specific_gravity"]["value"] == "1.015"
    assert urine.urine_entities_from_rows([_row("Glucose")])["dipstick"]["glucose"]["value"] == ""   # no text, no number


# ── extraction side ───────────────────────────────────────────────────────────────────────────────────────────

def test_legacy_to_parsed_numbers_text_grades_and_printed_ranges():
    p = urine.legacy_to_parsed({"field": "Specific Gravity", "value": "1.015", "unit": "", "reference": "1.005 - 1.030"})
    assert (p.name, p.value, p.specimen, p.section) == ("Specific Gravity", 1.015, "urine", urine.URINE_SECTION)
    assert (p.ref_low, p.ref_high, p.ref_text, p.unit) == (1.005, 1.03, "1.005 - 1.030", None)

    g = urine.legacy_to_parsed({"test": "Protein", "result": "1+", "reference": "Negative"})
    assert g.value is None and g.text_value == "1+"                       # the grade is kept as printed
    assert g.ref_text == "Negative" and g.ref_low is None and g.ref_high is None   # no digits: text only

    odd = urine.legacy_to_parsed({"field": "Colour", "value": "  straw?? "})
    assert odd.text_value == "straw??" and odd.value is None

    glued = urine.legacy_to_parsed({"field": "Pus Cells", "value": "12/hpf"})     # a number with its unit glued on
    assert glued.value is None and glued.text_value == "12/hpf"              # never guessed into a number

    sexed = urine.legacy_to_parsed({"field": "Haemoglobin", "value": "14", "reference": "M: 13-17 F: 12-15"})
    assert sexed.ref_text == "M: 13-17 F: 12-15" and sexed.ref_low is None     # a sex-split range is not one range

    for dash in ("--", "-"):
        assert urine.legacy_to_parsed({"field": "pH", "value": "6", "reference": dash}).ref_text is None


@pytest.mark.parametrize("row", [
    {"field": "", "value": "1"}, {"field": "pH", "value": None}, {"field": "pH", "value": "  "}, {"value": "5"},
    {"field": "  ", "result": "5"},
])
def test_legacy_to_parsed_drops_rows_with_no_name_or_no_value(row):
    assert urine.legacy_to_parsed(row) is None


def _fake_ner(monkeypatch, report_type="urinalysis", entities=None, boom=False):
    import app.services as services

    def detect(text):
        if boom:
            raise RuntimeError("secret patient text should never be logged")
        return report_type

    fake = types.ModuleType("app.services.clinical_ner_service")
    fake.detect_report_type = detect
    fake.extract_urine_entities = lambda text: entities
    monkeypatch.setitem(sys.modules, "app.services.clinical_ner_service", fake)
    monkeypatch.setattr(services, "clinical_ner_service", fake, raising=False)


def test_legacy_entities_only_for_a_urinalysis_and_never_raise(monkeypatch, caplog):
    ents = {"dipstick": {"ph": {"value": "6.0"}}}
    _fake_ner(monkeypatch, "urinalysis", ents)
    assert urine.legacy_entities("any text") == ents
    _fake_ner(monkeypatch, "lab", ents)
    assert urine.legacy_entities("any text") is None                     # a blood report is not read as urine
    _fake_ner(monkeypatch, boom=True)
    with caplog.at_level(logging.WARNING):
        assert urine.legacy_entities("any text") is None
    assert "RuntimeError" in caplog.text and "secret patient text" not in caplog.text   # class only (S10)


def test_legacy_rows_are_urine_parsed_rows_and_empty_slots_and_non_urinalysis_give_none(monkeypatch):
    _fake_ner(monkeypatch, "lab", {"dipstick": {}})
    assert urine.legacy_rows("x") == []
    ents = {"dipstick": {"ph": {"value": "6.0"}, "glucose": {"value": "Negative"}, "nitrite": {"value": ""}},
            "microscopy": {"casts": {"hyaline_casts": "present"}}, "quantitative": {}}
    _fake_ner(monkeypatch, "urinalysis", ents)
    rows = urine.legacy_rows("x")
    by_name = {r.name: r for r in rows}
    assert set(by_name) == {"Ph", "Glucose", "Hyaline Casts"}               # the empty nitrite slot is not a result
    assert by_name["Ph"].value == 6.0 and by_name["Glucose"].text_value == "Negative"
    assert by_name["Hyaline Casts"].text_value == "present"
    assert all(r.specimen == "urine" for r in rows)
    _fake_ner(monkeypatch, "urinalysis", None)
    assert urine.legacy_rows("x") == []
