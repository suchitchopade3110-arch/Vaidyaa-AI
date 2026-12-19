"""Cross-check between the text reading and the column reading of a table row (plans/P3.md section 4.3, FR-2.1).

The text path (table plan -> logical line -> tokenizer) is the reader. The column reader takes the same cells
strictly by header column. Rows are paired by anchor line; they agree when they name the same analyte, carry the
same value and qualifier, the same unit and the same printed range. A disagreement keeps the text reading and
raises NR-COLUMN. Pure functions: no I/O.
"""
from __future__ import annotations

from typing import Any, Optional

from app.services.lab_engine.models import ParsedRow


def column_parsed(cells: dict) -> Optional[ParsedRow]:
    """The column reading of a row's role cells as a ParsedRow (None when it has no usable result)."""
    from app.services import lab_report_column_parser as cp

    cr = cp.read_cells(cells)
    if cr is None:
        return None
    got = cp.column_rows_to_parsed_located([cp.column_row_to_dict(cr)])
    return got[0][0] if got else None


def _key(name: str) -> Any:
    from app.services.lab_engine.analytes import match_analyte

    a = match_analyte(name)
    return a.key if a is not None else " ".join(sorted("".join(c for c in w.lower() if c.isalnum()) for w in name.split()))


def _unit(u: Optional[str]) -> str:
    from app.services.lab_engine.tokenizer import normalize_line
    from app.services.lab_engine.units import clean_unit

    return clean_unit(normalize_line(u)) if u else ""


def _range_sig(p: ParsedRow) -> tuple:
    sex = tuple(sorted((k, v) for k, v in (p.sex_ranges or {}).items()))
    return (p.ref_low, p.ref_high, bool(p.ref_strict_low), bool(p.ref_strict_high), sex)


def agrees(text_row: ParsedRow, col_row: ParsedRow) -> bool:
    """Do the two readings of one row agree on analyte, result, unit and printed range?"""
    if _key(text_row.name) != _key(col_row.name):
        return False
    if text_row.candidates:
        return False
    if (text_row.value, text_row.qualifier) != (col_row.value, col_row.qualifier):
        return False
    if (text_row.text_value or "").lower() != (col_row.text_value or "").lower():
        return False
    if _unit(text_row.unit) != _unit(col_row.unit):
        return False
    if text_row.age_ranges or any(o.kind not in ("plain", "sex") for o in text_row.range_options):
        return True        # age-labelled and category ranges are read by the tokenizer only; nothing to compare
    return _range_sig(text_row) == _range_sig(col_row)


def check_row(text_row: ParsedRow, facts: Any) -> Optional[bool]:
    """True / False when a column reading exists for the row, None when none could be made."""
    cells = getattr(facts, "cells", None)
    if not cells:
        return None
    col = column_parsed(cells)
    if col is None:
        return None
    return agrees(text_row, col)
