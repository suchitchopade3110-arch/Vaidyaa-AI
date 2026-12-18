"""P2 review F6 (PRD section 10, plan hard rule 7): extracting a CSV never writes a lab row, a test name, a value
or a file path to a log line; only counts and classes. All data is fictional."""
from __future__ import annotations

import logging

from app.services.review.extract import extract_report

# One row the reader cannot parse (a value with a trailing letter) among rows it can. Every distinctive token below
# must stay out of the logs.
CSV = (
    "Test,Result,Unit,Reference\n"
    "Serum Potassium,6.9x,mmol/L,3.5-5.1\n"
    "Haemoglobin,14.2,g/dL,13.0-17.0\n"
    "Zorblax Marker,8123.5,furlongs,1.0-2.0\n"
)
FORBIDDEN = ("Serum Potassium", "6.9x", "6.9", "mmol/L", "3.5-5.1", "Haemoglobin", "14.2", "g/dL", "13.0-17.0",
             "Zorblax", "8123.5", "furlongs", "Test,Result")


def _logged(caplog, path) -> str:
    return "\n".join(f"{r.name} {r.getMessage()}" for r in caplog.records) + "\n" + caplog.text


def test_f6_csv_extraction_logs_no_values_names_or_paths(tmp_path, caplog):
    path = tmp_path / "patient_ravi_kumar_labs.csv"
    path.write_text(CSV)
    caplog.set_level(logging.DEBUG)                       # every logger, every level

    out = extract_report(str(path), "lab", "male", 45)

    assert out.status == "ok"
    text = _logged(caplog, path)
    for token in FORBIDDEN + (str(path), path.name, "ravi", "kumar", str(tmp_path)):
        assert token not in text, token
    # counts only: the one unparsed row is reported as a number
    assert any("1 row(s)" in r.getMessage() and "CSV" in r.getMessage() for r in caplog.records)


def test_f6_a_clean_csv_logs_no_unparsed_row_message(tmp_path, caplog):
    path = tmp_path / "labs.csv"
    path.write_text("Test,Result,Unit,Reference\nHaemoglobin,14.2,g/dL,13.0-17.0\n")
    caplog.set_level(logging.DEBUG)
    extract_report(str(path), "lab", "male", 45)
    assert not any("could not be parsed" in r.getMessage() for r in caplog.records)
    assert "14.2" not in caplog.text and "Haemoglobin" not in caplog.text
