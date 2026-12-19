"""Specimen inference for review rows (S5, plans/P2.md section 6.5).

``serum`` means any blood specimen (P1 decision). A heading that contains a non-blood word wins over a blood word
("URINE SPOT ELECTROLYTES" is urine). In a report that mixes blood and non-blood specimens a row whose specimen
cannot be told is ``unknown`` (needs review); in a report with no non-blood specimen anywhere it is ``serum``.
"""

from __future__ import annotations

from typing import Optional, Sequence

from app.services.lab_engine.analytes import match_analyte
from app.services.lab_engine.models import ParsedRow
from app.services.lab_engine.specimen_words import specimen_from_section

SPECIMENS = ("serum", "urine", "csf", "fluid", "other", "unknown")

def specimen_from_key(analyte_key: Optional[str]) -> Optional[str]:
    if not analyte_key:
        return None
    if analyte_key.startswith("urine_") or analyte_key in ("specific_gravity", "urine_ph", "microalbumin",
                                                          "microalbumin_creatinine"):
        return "urine"
    if analyte_key.startswith("csf_"):
        return "csf"
    return None


def _evidence(row: ParsedRow) -> Optional[str]:
    """A non-blood specimen this row names on its own (heading or analyte), else None."""
    non_blood = specimen_from_section(row.section)
    if non_blood is not None and non_blood != "serum":
        return non_blood
    analyte = match_analyte(row.name)
    return specimen_from_key(analyte.key if analyte else None)


def report_has_non_blood(rows: Sequence[ParsedRow]) -> bool:
    return any(_evidence(r) is not None for r in rows)


def infer_specimen(row: ParsedRow, mixed: bool) -> str:
    non_blood = _evidence(row)
    if non_blood is not None:
        return non_blood
    if specimen_from_section(row.section) == "serum":
        return "serum"
    analyte = match_analyte(row.name)
    if analyte is not None and analyte.kind in ("titre", "qualitative", "info") and not analyte.specimen:
        return "serum"                    # serology, titres and blood groups are blood tests by nature
    return "unknown" if mixed else "serum"


def assign_specimens(rows: Sequence[ParsedRow]) -> list[str]:
    """Set ``ParsedRow.specimen`` on every row (the engine's S5 floor reads it) and return the values."""
    mixed = report_has_non_blood(rows)
    out = []
    for r in rows:
        r.specimen = infer_specimen(r, mixed)
        out.append(r.specimen)
    return out
