"""Column reader for lab tables (P3 section 4.3): cells strictly by header column, used as a cross-check of the
text reading and, for one unread line, as its stand-in. It never replaces the text path."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class LabValue:
    test: str
    result: Optional[str] = None
    unit: Optional[str] = None
    ref_low: Optional[float] = None
    ref_high: Optional[float] = None
    ref_raw: Optional[str] = None
    flag: str = "NORMAL"
    section: str = "GENERAL"
    page: Optional[int] = None                       # 1-based source page (provenance, E7)
    bbox: Optional[tuple[float, float, float, float]] = None  # union of the words used, displayed-page points


_NUMERIC_CELL = re.compile(r"^\s*(?:<=|>=|[<>\u2264\u2265])?\s*[+-]?(?:\d[\d,]*\.?\d*|\.\d+)(?:\s|$)")

PANEL_KEYWORDS = {
    "urinalysis": ["urine", "pus cells", "epithelial", "specific gravity"],
    "haematology": ["haemoglobin", "wbc", "rbc", "platelet", "esr", "differential"],
    "biochemistry": ["sodium", "potassium", "creatinine", "bilirubin", "glucose", "bicarbonate"],
    "serology": ["crp", "dengue", "hiv", "hbsag", "vdrl", "widal"],
    "microbiology": ["culture", "sensitivity", "organism"],
}


@dataclass
class ColumnRow:
    """One table row read strictly by header column (P3 section 4.3): every field is the text of the cell(s) under
    its header, never re-read by the line tokenizer. ``value_text`` is a number with its qualifier or a known
    result word; ``ref_raw`` is the printed range cell verbatim."""

    name: str
    value_text: str
    unit: Optional[str] = None
    ref_raw: Optional[str] = None
    flag_text: Optional[str] = None


def read_cells(cells: dict) -> Optional[ColumnRow]:
    """A ColumnRow from the role cells of a table row (``name``, ``value``, ``unit``, ``range``, ``flag``), or None
    when there is no usable result: the result cell must be a number or a known result word."""
    from app.services.lab_engine.tokenizer import qualitative_class

    name = str(cells.get("name") or "").strip()
    value = str(cells.get("value") or "").strip()
    if not name or not value:
        return None
    if not _NUMERIC_CELL.match(value) and qualitative_class(value) is None:
        return None
    unit = str(cells.get("unit") or "").strip() or None
    m = re.search(r"\s*[\(\[]([^()\[\]]+)[\)\]]\s*$", name)
    if m and unit is None:
        from app.services.lab_engine.units import is_unit_token

        inner = m.group(1).strip()
        if is_unit_token(inner) and not re.fullmatch(r"[\d.,\s-]+", inner):
            unit, name = inner, name[:m.start()].strip()      # "Hemoglobin (g/dL)": the bracket is the unit
    return ColumnRow(name=name, value_text=value, unit=unit,
                     ref_raw=(str(cells.get("range") or "").strip() or None),
                     flag_text=(str(cells.get("flag") or "").strip() or None))


def column_row_to_dict(row: ColumnRow) -> dict:
    return {"test": row.name, "name": row.name, "result": row.value_text, "unit": row.unit or "",
            "ref_raw": row.ref_raw}


def parse_lab_pdf(pdf_path: str) -> list[LabValue]:
    """Rows of a lab PDF read by header columns (no fixed bands): the table model's plan over the native visual
    lines of every page, each row's cells read by ``read_cells``."""
    import fitz

    from app.services.lab_engine import table
    from app.services.ocr_service import _native_page_layout

    texts: list[str] = []
    visual: list = []
    pages: list[Optional[int]] = []
    doc = fitz.open(pdf_path)
    try:
        for page_no, page in enumerate(doc, start=1):
            for ln in _native_page_layout(page_no, page).lines:
                texts.append(ln.text)
                visual.append(ln)
                pages.append(page_no)
    finally:
        doc.close()
    lines = table.lines_from_visual(visual, pages)
    results: list[LabValue] = []
    section = "GENERAL"
    for it in table.plan(texts, lines):
        if it.kind == "line" and len(it.ids) == 1 and len(texts[it.ids[0]].split()) <= 4 and texts[it.ids[0]].isupper():
            section = texts[it.ids[0]].strip().upper().replace(" ", "_")
        if it.kind != "row" or it.facts is None:
            continue
        cr = read_cells(it.facts.cells)
        if cr is None:
            continue
        rng = _parse_ref(cr.ref_raw)
        first = visual[it.ids[0]]
        results.append(LabValue(test=cr.name, result=cr.value_text, unit=cr.unit or "", ref_low=rng[0], ref_high=rng[1],
                                ref_raw=cr.ref_raw[:120] if cr.ref_raw else None,
                                flag=_determine_flag(cr.value_text, rng[0], rng[1]), section=section,
                                page=pages[it.ids[0]], bbox=tuple(first.bbox)))
    return results


def _parse_ref(ref_raw: Optional[str]) -> tuple[Optional[float], Optional[float]]:
    from app.services.lab_engine.tokenizer import parse_range_text

    r = parse_range_text(ref_raw) if ref_raw else None
    return (r["lo"], r["hi"]) if r else (None, None)


def _determine_flag(result_str: str, ref_low: Optional[float], ref_high: Optional[float]) -> str:
    m = re.match(r"^[<>=\s]*(\d+(?:\.\d+)?)", (result_str or "").replace(",", ""))
    if not m:
        return "NORMAL"
    value = float(m.group(1))
    if ref_low is not None and value < ref_low:
        return "ABNORMAL_LOW"
    if ref_high is not None and value > ref_high:
        return "ABNORMAL_HIGH"
    return "NORMAL"


def detect_panel_type(lab_values: list[LabValue | dict]) -> str:
    section_to_panel = {
        "haematology": "haematology",
        "differential_count": "haematology",
        "serology": "serology",
        "biochemistry": "biochemistry",
        "electrolytes": "biochemistry",
        "urine_analysis": "urinalysis",
        "macroscopic": "urinalysis",
        "microscopic": "urinalysis",
        "dengue": "serology",
        "esr": "haematology",
    }
    counts: dict[str, int] = {}
    for item in lab_values:
        if isinstance(item, dict):
            section = str(item.get("section") or "").lower()
            name = str(item.get("name") or item.get("test") or "").lower()
        else:
            section = str(item.section or "").lower()
            name = str(item.test or "").lower()
        panel = section_to_panel.get(section)
        if panel is None:
            panel = next((key for key, words in PANEL_KEYWORDS.items() if any(word in name for word in words)), "general")
        counts[panel] = counts.get(panel, 0) + 1
    non_general = {key: value for key, value in counts.items() if key != "general" and value > 0}
    if len(non_general) > 2:
        return "comprehensive"
    if non_general:
        return max(non_general, key=non_general.get)
    return "general"


def parse_lab_report_for_pipeline(pdf_path: str) -> dict:
    parsed = parse_lab_pdf(pdf_path)
    panel_type = detect_panel_type(parsed)
    lab_values = []
    for item in parsed:
        if item.ref_low is not None and item.ref_high is not None:
            reference = f"{item.ref_low} - {item.ref_high}"
        elif item.ref_high is not None:
            reference = f"< {item.ref_high}"
        elif item.ref_low is not None:
            reference = f"> {item.ref_low}"
        else:
            reference = item.ref_raw or "--"
        lab_values.append(
            {
                "name": item.test,
                "test": item.test,
                "value": item.result,
                "result": item.result,
                "unit": item.unit or "",
                "reference": reference,
                "reference_range": reference,
                "ref_low": item.ref_low,
                "ref_high": item.ref_high,
                "ref_raw": item.ref_raw,
                "flag": item.flag,
                "section": item.section,
                "page": item.page,
                "bbox": item.bbox,
            }
        )

    abnormal_items = [
        {"name": item.test, "value": item.result, "flag": item.flag, "section": item.section}
        for item in parsed
        if item.flag != "NORMAL"
    ]
    return {
        "lab_values": lab_values,
        "panel_type": panel_type,
        "abnormal_count": len(abnormal_items),
        "normal_count": len(parsed) - len(abnormal_items),
        "abnormal_items": abnormal_items,
    }


_RESULT_CELL = re.compile(
    r"^\s*(?P<q><=|>=|[<>\u2264\u2265])?\s*(?P<n>[+-]?(?:\d[\d,]*\.?\d*|\.\d+))\s*(?P<rest>.*?)\s*$"
)
_QUALIFIERS = {"<": "<", ">": ">", "<=": "<=", ">=": ">=", "\u2264": "<=", "\u2265": ">="}


def column_rows_to_parsed(lab_values: list) -> list:
    """Column-parser rows (see ``column_rows_to_parsed_located``) as ParsedRows only."""
    return [parsed for parsed, _page, _bbox in column_rows_to_parsed_located(lab_values)]


def column_rows_to_parsed_located(lab_values: list) -> list:
    """Column-parser rows (the dicts from parse_lab_report_for_pipeline) ->
    lab-engine ParsedRow list, so they are scored by exactly the same code as
    rows read from text or CSV.

    The printed reference text (`ref_raw`) is re-read with the engine's range
    parser, which understands one-sided, strict and sex-labelled ranges; the
    parser's own ref_low/ref_high (first number pair found) is only a fallback.

    Returns ``(ParsedRow, page, bbox)`` triples; page and bbox are None when the dict carries none."""
    from app.services.lab_engine.models import ParsedRow
    from app.services.lab_engine.tokenizer import normalize_flag, parse_range_text, qualitative_class
    from app.services.lab_engine.units import is_unit_token, parse_number

    out = []
    for item in lab_values or []:
        row = item if isinstance(item, dict) else dict(getattr(item, "__dict__", {}))
        name = str(row.get("test") or row.get("name") or "").strip()
        result = str(row.get("result", row.get("value", "")) if row.get("result", row.get("value")) is not None else "").strip()
        unit = (row.get("unit") or "").strip() or None
        ref_raw = row.get("ref_raw") or None
        if not name or not result:
            continue
        parsed = ParsedRow(name=name, unit=unit, source="column_parser",
                           line=f"{name} | {result} | {unit or ''} | {ref_raw or row.get('reference') or ''}")
        m = _RESULT_CELL.match(result)
        value = parse_number(m.group("n").lstrip("+"), False) if m else None
        if m and value is not None:
            parsed.value = value
            parsed.qualifier = _QUALIFIERS.get(m.group("q") or "")
            flags, leftovers = [], []
            for tok in re.sub(r"[()\[\]]", " ", m.group("rest")).split():
                if normalize_flag([tok]):
                    flags.append(tok)
                elif is_unit_token(tok) and not parsed.unit:
                    parsed.unit = tok
                else:
                    leftovers.append(tok)
            parsed.printed_flag = normalize_flag(flags) if flags else None
            if leftovers:
                parsed.warnings.append(f"{name}: unread text after the result ({' '.join(leftovers)})")
        else:
            parsed.text_value = result
            if qualitative_class(result) is None:
                parsed.warnings.append(f"{name}: result '{result}' is not a number the parser could read")
        rng = parse_range_text(ref_raw) if ref_raw else None
        if rng is not None:
            parsed.ref_low, parsed.ref_high = rng["lo"], rng["hi"]
            parsed.ref_strict_low, parsed.ref_strict_high = rng["strict_lo"], rng["strict_hi"]
            parsed.ref_unit, parsed.sex_ranges, parsed.ref_text = rng["unit"], rng["sex_ranges"], ref_raw
        elif row.get("ref_low") is not None or row.get("ref_high") is not None:
            parsed.ref_low, parsed.ref_high = row.get("ref_low"), row.get("ref_high")
            parsed.ref_text = ref_raw or row.get("reference")
        out.append((parsed, row.get("page"), row.get("bbox")))
    return out
