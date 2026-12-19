"""Pure table model for the P3 header-aware reader (plans/P3.md section 4.2).

Input: the visual lines of a report (cells with x extents, from ``review.layout``), duck-typed so this module
imports nothing from the review layer. Output: a plan, a list of ``Item`` in document order, that the tokenizer
walks instead of guessing rows back from text order:

  header   a table header line (roles by fuzzy words, panels, header units); the tokenizer forgets stale roles
  row      one logical line ``name   value   flag   unit   range`` built from the cells of one printed row and its
           continuations (method cells and method lines dropped, header unit applied, value chosen by the header)
  line     any other line, handed to the tokenizer unchanged
  unread   a row whose chosen result cell is empty although an older column has a value: never borrowed
  page     a page break (the tokenizer resets its column roles)

No I/O. Every decision is recorded in ``RowFacts`` (for the review evidence of P3 T14).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .admin_lines import classify_admin_cells, classify_admin_line

# ── roles ────────────────────────────────────────────────────────────────────

NAME, RESULT, CUR, PREV, UNIT, RANGE, FLAG, METHOD, DATE, OTHER, SKIP = (
    "NAME", "RESULT", "CUR", "PREV", "UNIT", "RANGE", "FLAG", "METHOD", "DATE", "OTHER", "SKIP")
VALUE_ROLES = (RESULT, CUR, PREV, DATE)
_PRECEDENCE = (FLAG, UNIT, RANGE, PREV, CUR, METHOD, RESULT, NAME, SKIP, OTHER)

_VOCAB: dict[str, set[str]] = {
    NAME: {"test", "tests", "name", "names", "investigation", "investigations", "parameter", "parameters", "analyte",
           "analytes", "examination", "description", "particulars", "determination"},
    RESULT: {"result", "results", "value", "values", "observed", "reading", "outcome"},
    CUR: {"current", "latest", "today", "recent"},
    PREV: {"previous", "prior", "last", "prev", "earlier"},
    UNIT: {"unit", "units", "uom"},
    RANGE: {"reference", "ref", "range", "ranges", "interval", "intervals", "normal", "biological", "bio", "limits",
            "limit", "expected"},
    FLAG: {"flag", "flags"},
    METHOD: {"method", "methods", "methodology", "technology", "technique", "lab", "labs", "specimen", "sample",
             "instrument", "analyzer", "analyser", "principle", "assay", "platform"},
    OTHER: {"remark", "remarks", "status", "comment", "comments", "interpretation", "note", "notes", "abnormal"},
    SKIP: {"date", "dated", "time", "sr", "no", "sno", "serial", "code"},
}
_ROLE_OF_WORD: dict[str, str] = {}
for _r in _PRECEDENCE:
    for _w in _VOCAB.get(_r, ()):
        _ROLE_OF_WORD.setdefault(_w, _r)
_DIGIT_AS_LETTER = str.maketrans({"0": "o", "1": "i", "5": "s", "3": "e", "4": "a", "8": "b"})

# words that make a name-column line an assay method (dropped, FR-2.2)
METHOD_WORDS = {
    "method", "methodology", "technology", "technique", "photometry", "photometric", "spectrophotometry",
    "spectrophotometric", "colorimetric", "colorimetry", "enzymatic", "enzyme", "hexokinase", "god", "pod", "godpod",
    "gpo", "clia", "cmia", "eclia", "elisa", "elfa", "eia", "hplc", "ise", "ion", "selective", "electrode", "indirect",
    "direct", "potentiometry", "potentiometric", "turbidimetry", "turbidimetric", "immunoturbidimetry",
    "immunoturbidimetric", "nephelometry", "nephelometric", "jaffe", "jaffes", "kinetic", "calculated", "calculation",
    "impedance", "flow", "cytometry", "microscopy", "microscopic", "capillary", "electrophoresis", "chemiluminescence",
    "chemiluminescent", "luminescence", "fluorescence", "immunoassay", "immunofluorescence", "agglutination", "latex",
    "tube", "slide", "dipstick", "strip", "reflectance", "automated", "manual", "cyanmethemoglobin", "sls", "oximetry",
    "amperometry", "amperometric", "coagulation", "clot", "clotting", "optical", "uv", "ifcc", "dpd", "dcpip", "bcg",
    "bcp", "azo", "vanadate", "arsenazo", "nbt", "pnpp", "p5p", "enz", "ldh", "pcr", "rtpcr", "wintrobe", "westergren",
    "modified", "by", "using", "with", "end", "point", "rate", "fixed", "time", "and", "of", "c", "l", "i", "a",
    "calorimetric", "gel", "card", "rapid", "chromatography", "polarography", "mass", "spectrometry", "ms", "lc",
}
_METHOD_PREFIX = re.compile(r"^\s*(?:method|methodology|technology|technique|principle)\b\s*[:\-]?", re.I)
# identity-changing qualifiers (plans/P3.md 4.6.3): printed on their own line under a name they change the analyte
# ("Bilirubin" / "Direct", "Calcium" / "Ionized"), so such a line joins the name and is never dropped as a method
QUALIFIER_WORDS = {
    "hs", "high", "sensitivity", "sensitive", "ultrasensitive", "direct", "indirect", "total", "free", "conjugated",
    "unconjugated", "fasting", "random", "pp", "postprandial", "post", "prandial", "ionized", "ionised", "absolute",
    "urine", "urinary", "csf", "spot", "serum", "plasma",
}
_QUALIFIER_FILLER = {"hr", "hrs", "hour", "hours", "h"}
# a METHOD-role column whose title names the specimen ("Specimen", "Sample Type"): its cell is S5 evidence, not a method
_SPECIMEN_TITLE = re.compile(r"(?i)\b(?:specimen|sample)\b")

_BRACKET = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_DATE_TOK = re.compile(r"^(\d{1,4})[/.-](\d{1,2})[/.-](\d{2,4})$")
_VALUEISH = re.compile(r"\d")


@dataclass
class Cell:
    text: str
    x0: float
    x1: float
    conf: float = 1.0
    tokens: list[tuple[str, float, float]] = field(default_factory=list)   # (text, x0, x1)


@dataclass
class Line:
    id: int
    page: int
    cells: list[Cell]
    y0: float
    y1: float
    h: float = 10.0


@dataclass
class HeaderColumn:
    role: str
    x0: float
    x1: float
    title: str
    date: Optional[list] = None
    unit_hint: Optional[str] = None
    fuzzy: bool = False


@dataclass
class TableHeader:
    columns: list[HeaderColumn]
    line_ids: tuple[int, ...]
    fuzzy: bool = False
    panels: list[list[HeaderColumn]] = field(default_factory=list)
    panel_split: list[float] = field(default_factory=list)   # x boundaries between panels


@dataclass
class RowFacts:
    header: str = "none"                  # none | exact | fuzzy
    value_choice: str = "single"          # single | header | fuzzy | unresolved
    column_doubt: bool = False
    unit_source: str = "printed"          # printed | header | none
    continuations: list[str] = field(default_factory=list)   # method | range_option | range_text | name
    visual_lines: int = 1
    panel: int = 0
    # role texts of the row: name, value, values (every value cell, column order), unit, range, flag, specimen, other
    cells: dict = field(default_factory=dict)


@dataclass
class Item:
    kind: str                              # header | row | line | unread | page | admin
    text: str = ""
    ids: tuple[int, ...] = ()
    facts: Optional[RowFacts] = None
    header: Optional[TableHeader] = None
    key: tuple = (0, 0, 0)
    in_table: bool = False                 # a "line" printed inside an active table (P3 T08: no weak admin rule)
    value_orphan: bool = False             # ... with a value under a value column but no row: never dropped silently


# ── small helpers ────────────────────────────────────────────────────────────

def _lev(a: str, b: str, cap: int = 3) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _word_role(word: str) -> tuple[Optional[str], bool]:
    """(role, fuzzy) of one header word."""
    w = word.lower()
    if w in _ROLE_OF_WORD:
        return _ROLE_OF_WORD[w], False
    if not any(c.isalpha() for c in w):
        return None, False
    cand = w.translate(_DIGIT_AS_LETTER) if any(c.isdigit() for c in w) else w
    fuzzy_ok = len(cand) >= 4
    if cand in _ROLE_OF_WORD:
        return _ROLE_OF_WORD[cand], True
    if cand.replace("1", "l") in _ROLE_OF_WORD:
        return _ROLE_OF_WORD[cand.replace("1", "l")], True
    if not fuzzy_ok:
        return None, False
    best: Optional[tuple[int, str]] = None
    for v, r in _ROLE_OF_WORD.items():
        if len(v) < 4:
            continue
        limit = 2 if len(v) >= 7 else 1
        d = _lev(cand, v, limit)
        if d <= limit and (best is None or d < best[0]):
            best = (d, r)
    return (best[1], True) if best else (None, False)


def _split_words(text: str) -> list[str]:
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.findall(r"[A-Za-z][A-Za-z0-9]*", text)


def _is_date_token(tok: str) -> Optional[list]:
    from .tokenizer import _date_readings

    return _date_readings(tok.strip(":,|()"))


def _cell_role(text: str) -> tuple[Optional[str], bool, Optional[str], Optional[list]]:
    """(role, fuzzy, unit_hint, date readings) of a header cell; role None when the cell maps to nothing."""
    from .units import is_unit_token

    unit_hint = None
    m = _BRACKET.search(text)
    plain = text
    if m:
        inner = m.group(1).strip()
        if inner and is_unit_token(inner) and not re.fullmatch(r"[\d.,\s-]+", inner):
            unit_hint = inner
        plain = _BRACKET.sub(" ", text)
    for tok in plain.split():
        d = _is_date_token(tok)
        if d:
            return DATE, False, unit_hint, d
    roles: list[str] = []
    fuzzy = False
    for w in _split_words(plain):
        r, f = _word_role(w)
        if r:
            roles.append(r)
            fuzzy = fuzzy or f
    if not roles:
        return None, False, unit_hint, None
    for r in _PRECEDENCE:
        if r in roles:
            return r, fuzzy, unit_hint, None
    return None, False, unit_hint, None


def _cell_height(line: Line) -> float:
    return line.h if line.h > 0 else 10.0


# ── header detection ─────────────────────────────────────────────────────────

def _merge_header_cells(a: Sequence[Cell], b: Sequence[Cell]) -> list[Cell]:
    """Two stacked header lines ("Bio. Ref." over "Interval"): cells that overlap in x are joined."""
    out = [Cell(c.text, c.x0, c.x1, c.conf, list(c.tokens)) for c in a]
    for c in b:
        best, best_ov = None, 0.0
        for o in out:
            ov = min(o.x1, c.x1) - max(o.x0, c.x0)
            if ov > best_ov:
                best, best_ov = o, ov
        if best is not None and best_ov > 0:
            best.text = f"{best.text} {c.text}"
            best.x0, best.x1 = min(best.x0, c.x0), max(best.x1, c.x1)
        else:
            out.append(Cell(c.text, c.x0, c.x1, c.conf, list(c.tokens)))
    return sorted(out, key=lambda c: c.x0)


def detect_header(cells: Sequence[Cell], line_ids: tuple[int, ...] = ()) -> Optional[TableHeader]:
    """A header: >= 3 cells, at most one unmapped, one NAME and one value role (RESULT, CUR, DATE)."""
    if len(cells) < 3:
        return None
    cols: list[HeaderColumn] = []
    unmapped = 0
    fuzzy = False
    for c in cells:
        role, f, hint, dates = _cell_role(c.text)
        if role is None:
            unmapped += 1
            continue
        cols.append(HeaderColumn(role, c.x0, c.x1, c.text, dates, hint, f))
        fuzzy = fuzzy or f
    if unmapped > 1 or len(cols) < 3:
        return None
    roles = [c.role for c in cols]
    if NAME not in roles or not any(r in (RESULT, CUR, DATE) for r in roles):
        return None
    hdr = TableHeader(cols, line_ids, fuzzy)
    # two tables side by side: a second NAME column starts a second panel
    name_idx = [i for i, c in enumerate(cols) if c.role == NAME]
    if len(name_idx) >= 2:
        bounds = name_idx + [len(cols)]
        hdr.panels = [cols[bounds[k]:bounds[k + 1]] for k in range(len(name_idx))]
        hdr.panel_split = [(hdr.panels[k][-1].x1 + hdr.panels[k + 1][0].x0) / 2.0 for k in range(len(hdr.panels) - 1)]
    else:
        hdr.panels = [cols]
    return hdr


# ── cell assignment ──────────────────────────────────────────────────────────

def _numericish(text: str) -> bool:
    t = text.strip()
    return bool(t) and bool(re.match(r"^[<>=~+-]*\s*\d", t))


def _col_error(cell_x0: float, cell_x1: float, col: HeaderColumn) -> float:
    c = (cell_x0 + cell_x1) / 2.0
    return min(abs(cell_x0 - col.x0), abs(cell_x1 - col.x1), abs(c - (col.x0 + col.x1) / 2.0))


def assign_cells(cells: Sequence[Cell], columns: Sequence[HeaderColumn], h: float) -> tuple[dict[int, list[Cell]], bool]:
    """Cells -> header column index. Returns ({column: [cells in x order]}, column_doubt)."""
    out: dict[int, list[Cell]] = {}
    doubt = False
    work = list(cells)
    guard = 0
    cap = 4 * len(cells) + 20                  # splits only ever shorten cells, so this is never reached on real lines
    while work:
        guard += 1
        if guard > cap:
            # never silently ignore the rest of a line (T08 I1-L3): it is assigned, and the row is a column doubt
            doubt = True
            for cell in work:
                j = max([k for k, col in enumerate(columns) if cell.x0 >= col.x0 - 0.5 * h] or [0])
                out.setdefault(j, []).append(cell)
            break
        cell = work.pop(0)
        split = _split_numeric_cell(cell, columns, h)
        if split is not None:
            work[0:0] = split
            continue
        errs = [(_col_error(cell.x0, cell.x1, col), j) for j, col in enumerate(columns)]
        err, j = min(errs)
        if err > 2.0 * h:
            # none lines up: the column whose territory holds the cell's left edge
            j = 0
            for k, col in enumerate(columns):
                if cell.x0 >= col.x0 - 0.5 * h:
                    j = k
        # a cell that runs into the next column is two cells when a word starts there after a gap ("Prothrombin
        # Time (PT) 16.6" printed with a short gap), else a doubt
        if j + 1 < len(columns) and cell.x0 < columns[j + 1].x0 - 0.5 * h:
            nxt = columns[j + 1].x0 - 0.5 * h
            if cell.x1 > nxt:
                cut = next((k for k, t in enumerate(cell.tokens) if k > 0 and t[1] >= nxt), None)
                if cut is not None and cell.tokens[cut][1] - cell.tokens[cut - 1][2] > 0.25 * h:
                    left, right = cell.tokens[:cut], cell.tokens[cut:]
                    work.insert(0, Cell(" ".join(t[0] for t in right), right[0][1], right[-1][2], cell.conf, right))
                    cell = Cell(" ".join(t[0] for t in left), left[0][1], left[-1][2], cell.conf, left)
                elif cell.x1 > nxt + 0.3 * (cell.x1 - cell.x0):
                    doubt = True
        out.setdefault(j, []).append(cell)
    for lst in out.values():
        lst.sort(key=lambda c: c.x0)
    return out, doubt


def _split_numeric_cell(cell: Cell, columns: Sequence[HeaderColumn], h: float) -> Optional[list[Cell]]:
    """"0.5 0.7 0.6" printed close together under three value columns is three cells: every word is a number and
    each lines up with a different value column."""
    toks = cell.tokens
    if len(toks) < 2 or not all(_numericish(t[0]) and not re.search(r"[A-Za-z]", t[0]) for t in toks):
        return None
    vcols = [j for j, c in enumerate(columns) if c.role in VALUE_ROLES]
    if len(vcols) < 2:
        return None
    picked: list[int] = []
    for t in toks:
        errs = [(min(abs(t[1] - columns[j].x0), abs(t[2] - columns[j].x1),
                     abs((t[1] + t[2]) / 2 - (columns[j].x0 + columns[j].x1) / 2)), j) for j in vcols]
        err, j = min(errs)
        if err > 1.5 * h:
            return None
        picked.append(j)
    if len(set(picked)) != len(picked):
        return None
    return [Cell(t[0], t[1], t[2], cell.conf, [t]) for t in toks]


def _join(cells: Sequence[Cell]) -> str:
    return " ".join(c.text for c in cells).strip()


def aligns(line: Line, header: TableHeader) -> bool:
    """Do this line's cells sit on the header's columns (a continuation page or a table after a heading)?"""
    cols = header.columns
    if not line.cells:
        return False
    h = _cell_height(line)
    fit = sum(1 for c in line.cells if min(_col_error(c.x0, c.x1, col) for col in cols) <= 1.5 * h)
    return fit >= max(2, int(0.6 * len(line.cells) + 0.999))


# ── value choice ─────────────────────────────────────────────────────────────

def _choose_value_column(columns: Sequence[HeaderColumn], present: dict[int, list[Cell]]) -> tuple[Optional[int], str, list[int]]:
    """(chosen column index or None, how, all value column indexes)."""
    from .tokenizer import _pick_current

    vcols = [j for j, c in enumerate(columns) if c.role in VALUE_ROLES]
    if not vcols:
        return None, "unresolved", []
    if len(vcols) == 1:
        return vcols[0], "single", vcols
    # one "Current"/"Result" column among older ones (previous, dated) is the current result wherever it sits
    curs = [j for j in vcols if columns[j].role in (CUR, RESULT)]
    if len(curs) == 1:
        return curs[0], ("fuzzy" if any(columns[j].fuzzy for j in vcols) else "header"), vcols
    roles: list[object] = []
    for j in vcols:
        c = columns[j]
        roles.append("prev" if c.role == PREV else ([*c.date] if c.role == DATE and c.date else "cur"))
    pick = _pick_current(roles, len(vcols))
    if pick is None:
        return None, "unresolved", vcols
    fuzzy = any(columns[j].fuzzy for j in vcols)
    return vcols[pick], ("fuzzy" if fuzzy else "header"), vcols


# ── the planner ──────────────────────────────────────────────────────────────

def _method_only(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    if _METHOD_PREFIX.match(t):
        return True
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", t)]
    return bool(words) and all(w in METHOD_WORDS for w in words) and not re.search(r"\d", re.sub(r"\([^)]*\)", "", t))


def _qualifier_only(text: str) -> bool:
    """A name-column line made only of identity-changing qualifiers ("Direct", "(Ionized)", "(PP, 2 Hrs)", "High
    Sensitivity"): it continues the name above (it is never a method, never dropped)."""
    t = text.strip()
    # the only digits allowed are a post-prandial interval ("2 Hrs", "2-hour")
    if not t or re.search(r"\d", re.sub(r"(?i)\d+\s*-?\s*(?:hrs?|hours?)\b", " ", t)):
        return False
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", t)]
    real = [w for w in words if w not in _QUALIFIER_FILLER]
    if not real:
        return False
    if "high" in real and not ({"sensitivity", "sensitive"} & set(real)):
        return False
    return all(w in QUALIFIER_WORDS or w == "high" for w in real)


@dataclass
class _Pending:
    anchor: Line
    name: str
    value_cells: dict[int, str]
    chosen: Optional[int]
    how: str
    other: dict[str, list[str]]           # role -> texts
    header: TableHeader
    doubt: bool
    ids: list[int]
    cont: list[str] = field(default_factory=list)
    range_extra: list[str] = field(default_factory=list)
    name_extra: list[str] = field(default_factory=list)
    panel: int = 0
    unit_hint: Optional[str] = None
    has_unit_cell: bool = False
    unread: bool = False
    raw: str = ""


def _value_like(text: str) -> bool:
    return bool(_VALUEISH.search(text)) or _qual_like(text)


def _qual_like(text: str) -> bool:
    from .tokenizer import _find_qualitative, _tokens, normalize_line

    toks = _tokens(normalize_line(text))
    return bool(toks) and _find_qualitative(toks, 0) is not None


def _is_section_heading_line(text: str) -> bool:
    from .tokenizer import _is_section_heading

    return _is_section_heading(text)


def plan(texts: Sequence[str], lines: Sequence[Optional[Line]]) -> list[Item]:
    """The reading plan of a report. ``texts[i]`` is physical line i (as the tokenizer sees it) and ``lines[i]``
    its geometry (None: no cells known, the line is handed through unchanged)."""
    items: list[Item] = []
    seq = 0

    def emit(kind: str, text: str, ids: tuple[int, ...], key_line: int, panel: int = 0, **kw: Any) -> None:
        nonlocal seq
        seq += 1
        items.append(Item(kind, text, ids, key=(key_line, panel, seq), **kw))

    active: Optional[TableHeader] = None
    carry: Optional[TableHeader] = None
    pending: dict[int, _Pending] = {}
    cur_page: Optional[int] = None
    hdr_end: Optional[tuple[int, float]] = None       # (last line id, bottom y) of the most recent header
    n = len(texts)

    def flush(panel: Optional[int] = None) -> None:
        for p in [k for k in list(pending) if panel is None or k == panel]:
            pd = pending.pop(p)
            _emit_row(pd)

    def _emit_row(pd: _Pending) -> None:
        facts = RowFacts(
            header="fuzzy" if pd.header.fuzzy else "exact", value_choice=pd.how, column_doubt=pd.doubt,
            continuations=list(pd.cont), visual_lines=len(pd.ids),
            panel=pd.panel)
        chosen_txt = "" if pd.how == "unresolved" or pd.chosen is None else pd.value_cells.get(pd.chosen, "")
        facts.cells = {
            "name": " ".join([pd.name] + pd.name_extra).strip(), "value": chosen_txt,
            "values": [pd.value_cells[j] for j in sorted(pd.value_cells)],
            "unit": (lambda u: "sec" if u.lower() == "s" else u)(" ".join(pd.other.get(UNIT, [])).strip()) or (pd.unit_hint or ""),
            "range": " ".join([*pd.other.get(RANGE, []), *pd.range_extra]).strip(),
            "flag": " ".join(pd.other.get(FLAG, [])).strip(),
            "specimen": " ".join(pd.other.get("SPECIMEN", [])).strip(),
            "other": " ".join(pd.other.get(OTHER, [])).strip()}
        if pd.unread:
            emit("unread", pd.raw or pd.name, tuple(pd.ids), pd.anchor.id, pd.panel, facts=facts)
            return
        name = " ".join([pd.name] + pd.name_extra).strip()
        parts = [name]
        if pd.how == "unresolved":
            value_txt = " ".join(pd.value_cells[j] for j in sorted(pd.value_cells))
            if pd.chosen is not None:
                value_txt = pd.value_cells.get(pd.chosen, "")    # the only value cell of an unclear column order
        else:
            value_txt = pd.value_cells.get(pd.chosen, "") if pd.chosen is not None else ""
        parts.append(value_txt)
        parts += pd.other.get(FLAG, [])
        unit_txt = " ".join(pd.other.get(UNIT, [])).strip()
        if unit_txt.lower() == "s":
            unit_txt = "sec"                    # a bare "s" in a unit column is seconds (PT, aPTT)
        if unit_txt:
            parts.append(unit_txt)
        # the header unit applies unless the value cell itself prints one (a flag cell "H" is not a unit, T08 I1-M3)
        elif pd.unit_hint and not re.search(r"[A-Za-z%µμ/]", value_txt.replace("e", "")):
            parts.append(pd.unit_hint)
            facts.unit_source = "header"
        elif not unit_txt:
            facts.unit_source = "none" if not re.search(r"[A-Za-z%µμ]", value_txt) else "printed"
        parts += [" ".join([*pd.other.get(RANGE, []), *pd.range_extra]).strip()]
        # OTHER cells (Remarks, Comment, Interpretation) never enter the logical line: prose there would make the
        # whole row prose and drop the result silently (T08 I1-H1); they are kept in the facts
        emit("row", "   ".join(p for p in parts if p), tuple(pd.ids), pd.anchor.id, pd.panel, facts=facts)

    i = 0
    while i < n:
        line = lines[i]
        text = texts[i]
        if line is None or not line.cells:
            flush()
            emit("line", text, (i,), i)
            i += 1
            continue
        if cur_page is not None and line.page != cur_page:
            flush()
            carry = active or carry
            active = None
            emit("page", "", (), i)
        cur_page = line.page
        h = _cell_height(line)

        # ---- header (one line, or two stacked lines) --------------------------------------------------
        hdr = detect_header(line.cells, (i,))
        merged_next = False
        if hdr is None and i + 1 < n and lines[i + 1] is not None and lines[i + 1].cells and lines[i + 1].page == line.page:
            nxt = lines[i + 1]
            if (nxt.y0 - line.y1 <= 0.8 * h and all(_cell_role(c.text)[0] is not None for c in nxt.cells)
                    and sum(1 for c in line.cells if _cell_role(c.text)[0] is not None) >= 2):
                hdr = detect_header(_merge_header_cells(line.cells, nxt.cells), (i, i + 1))
                merged_next = hdr is not None
        if hdr is not None:
            flush()
            active, carry = hdr, None
            ids = (i, i + 1) if merged_next else (i,)
            emit("header", text, ids, i, header=hdr)
            hdr_end = (i + 1 if merged_next else i, line.y1 if not merged_next else lines[i + 1].y1)
            i += 2 if merged_next else 1
            continue
        if (active is not None and hdr_end is not None and hdr_end[0] == i - 1 and line.y0 - hdr_end[1] <= 0.8 * h
                and _names_no_result_column(line)):
            emit("header", text, (i,), i)           # the second printed line of the header above ("Name   Interval")
            hdr_end = (i, line.y1)
            i += 1
            continue
        if _names_no_result_column(line):
            # a header of its own that prints no result column ("Test | Unit | Reference"): the rows under it are
            # unlabelled, so no earlier table's Current/date columns may be revived for them (T08 I1-H6)
            flush()
            active, carry = None, None
            emit("header", text, (i,), i)
            i += 1
            continue

        # ---- administrative lines (phone, footer, address ...) are not results and end the table's scope --------
        intab = active is not None
        admin = (classify_admin_cells([c.text for c in line.cells], in_table=intab)
                 or classify_admin_line(text, in_table=intab))
        if admin is not None:
            flush()
            carry = active or carry
            active = None
            emit("admin", text, (i,), i)
            i += 1
            continue

        # ---- section headings end the scope (the table may resume when rows align again) --------------
        if len(line.cells) <= 2 and _is_section_heading_line(text) and not re.search(r"\d", text):
            flush()
            carry = active or carry
            active = None
            emit("line", text, (i,), i)
            i += 1
            continue

        if active is None and carry is not None and aligns(line, carry) and _any_value_cell(line):
            active, carry = carry, None
        if active is None:
            flush()
            emit("line", text, (i,), i)
            i += 1
            continue

        # ---- inside a table ------------------------------------------------------------------------
        streams = _split_panels(line, active)
        consumed = False
        left: list[tuple[int, list[Cell], bool]] = []          # panels this line did not consume
        for p, (cols, cells) in enumerate(streams):
            if not cells:
                continue
            handled, valued = _process_stream(line, text, i, p, cols, cells, active, pending, h, len(streams) > 1,
                                              flush, emit)
            consumed = consumed or handled
            if not handled:
                left.append((p, cells, valued))
        if not consumed:
            flush()
            emit("line", text, (i,), i, in_table=True, value_orphan=any(v for _p, _c, v in left))
        else:
            # a panel the line did not consume is read on its own; it is never discarded (T08 I1-H5)
            for p, cells, valued in left:
                flush(p)
                emit("line", "   ".join(c.text for c in cells), (i,), i, p, in_table=True, value_orphan=valued)
        i += 1
    flush()
    items.sort(key=lambda it: it.key)
    return items


def _names_no_result_column(line: Line) -> bool:
    """A printed header line without a result column: two or more cells, every one a header word (a NAME among
    them), no digit, and no RESULT / CUR / PREV / DATE role."""
    if len(line.cells) < 2 or any(_VALUEISH.search(c.text) for c in line.cells):
        return False
    roles = [_cell_role(c.text)[0] for c in line.cells]
    if None in roles or NAME not in roles:
        return False
    # any result word in any cell names a result column, even when OCR glued it to another ("Result Unit")
    words = [w for c in line.cells for w in _split_words(_BRACKET.sub(" ", c.text))]
    return not any(_word_role(w)[0] in VALUE_ROLES for w in words)


def _any_value_cell(line: Line) -> bool:
    return any(_numericish(c.text) or _qual_like(c.text) for c in line.cells)


def _split_panels(line: Line, header: TableHeader) -> list[tuple[list[HeaderColumn], list[Cell]]]:
    if len(header.panels) <= 1:
        return [(header.columns, list(line.cells))]
    out: list[tuple[list[HeaderColumn], list[Cell]]] = []
    bounds = [-1e9, *header.panel_split, 1e9]
    for k, cols in enumerate(header.panels):
        cells = [c for c in line.cells if bounds[k] <= (c.x0 + c.x1) / 2.0 < bounds[k + 1]]
        out.append((cols, cells))
    return out


def _process_stream(line: Line, text: str, i: int, panel: int, cols: list[HeaderColumn], cells: list[Cell],
                    header: TableHeader, pending: dict[int, _Pending], h: float, multi: bool,
                    flush: Any, emit: Any) -> tuple[bool, bool]:
    """One panel's share of one printed line: (consumed, value cell). ``consumed`` when the share was an anchor or a
    continuation; ``value cell`` when it held a value-like cell under a value column (so if nothing reads it, it is
    an unread line, never dropped)."""
    by_col, doubt = assign_cells(cells, cols, h)
    roles = {j: cols[j].role for j in by_col}
    name_cells = [c for j, cs in by_col.items() if roles[j] == NAME for c in cs]
    value_cols_present = {j: _join(cs) for j, cs in by_col.items() if roles[j] in VALUE_ROLES and _join(cs)}
    name_txt = _join(name_cells)
    chosen, how, vcols = _choose_value_column(cols, by_col)

    # anchor: a name and a value-like cell in a value column
    value_like = {j: t for j, t in value_cols_present.items() if _value_like(t)}
    if name_txt and value_like:
        flush(panel)
        other: dict[str, list[str]] = {}
        for j, cs in by_col.items():
            r = roles[j]
            if r in (UNIT, RANGE, FLAG, OTHER):
                other.setdefault(r, []).append(_join(cs))
            elif r == METHOD and _SPECIMEN_TITLE.search(cols[j].title):
                other.setdefault("SPECIMEN", []).append(_join(cs))     # S5 evidence (T08 I1-M2), not a method
        pd = _Pending(anchor=line, name=name_txt, value_cells=value_cols_present, chosen=chosen, how=how, other=other,
                      header=header, doubt=doubt, ids=[i], panel=panel,
                      unit_hint=next((c.unit_hint for c in cols if c.unit_hint), None),
                      has_unit_cell=UNIT in roles.values(), raw=text)
        if how == "unresolved" and len(value_cols_present) <= 1:
            # one value cell but the column order is not clear: it may be an older column's value (plan 4.2 rule 6),
            # so the value is read but the choice stays "unresolved" (NR-MULTI, T08 I1-M1)
            pd.chosen = next(iter(value_cols_present), None)
        elif chosen is not None and chosen not in value_cols_present:
            if any(len(re.findall(r"[+-]?\d[\d,.]*\d|\d", t)) >= 2 for t in value_cols_present.values()):
                # several bare numbers in one cell that line up with no column: unlabelled, so every candidate is
                # handed on (NR-MULTI), never one silently chosen
                pd.how, pd.chosen = "unresolved", None
            else:
                pd.unread = True        # the chosen (newest) cell is empty: no older value is borrowed
        if pd.how in ("single", "header") and sum(1 for c in cols if c.role in VALUE_ROLES) == 1:
            pd.how = "single"
        pending[panel] = pd
        return True, True

    # continuation of the anchor above (same panel, close below, no value cell)
    pd = pending.get(panel)
    if pd is not None and not value_cols_present:
        if line.y0 - pd.anchor.y1 <= 0.8 * h:          # within 1.8 line heights of the printed line above
            kinds = _continuation_kind(by_col, roles, pd)
            if kinds is not None:
                pd.ids.append(i)
                pd.cont.extend(dict.fromkeys(kinds))
                pd.anchor = Line(pd.anchor.id, pd.anchor.page, pd.anchor.cells, pd.anchor.y0, line.y1, pd.anchor.h)
                if "range_option" in kinds or "range_text" in kinds:
                    pd.range_extra.append(" ".join(_join(cs) for j, cs in by_col.items() if roles[j] == RANGE))
                if "name" in kinds:
                    pd.name_extra.append(" ".join(_join(cs) for j, cs in by_col.items() if roles[j] == NAME))
                return True, False
    return False, bool(value_like)


def _continuation_kind(by_col: dict[int, list[Cell]], roles: dict[int, str], pd: _Pending) -> Optional[list[str]]:
    """The kinds of one continuation line (method, range_option, range_text, name), or None when the line is not
    a continuation. A method word and a second labelled range option may share the line ("Photometry   F: 12-15")."""
    allowed = {NAME, METHOD, RANGE, SKIP}
    if any(r not in allowed for r in roles.values()):
        return None
    name_txt = " ".join(_join(cs) for j, cs in by_col.items() if roles[j] == NAME)
    range_txt = " ".join(_join(cs) for j, cs in by_col.items() if roles[j] == RANGE)
    method_txt = " ".join(_join(cs) for j, cs in by_col.items() if roles[j] == METHOD)
    kinds: list[str] = []
    if name_txt:
        if _qualifier_only(name_txt):
            kinds.append("name")           # "Direct" under "Bilirubin": part of the name (NR-REASSEMBLED keeps firing)
        elif _method_only(name_txt):
            kinds.append("method")
        elif _method_beside_option(name_txt, range_txt, pd):
            kinds.append("method")         # "Uricase   F: 2.6 - 6.0": an assay name printed beside the second sex option
        else:
            return None
    if method_txt:
        kinds.append("method")
    if range_txt:
        if _labelled_option(range_txt) and any(_labelled_option(t) for t in pd.other.get(RANGE, [])):
            kinds.append("range_option")
        elif re.search(r"\d", range_txt) and not _category_text(range_txt) and not _labelled_option(range_txt):
            kinds.append("range_text")
        else:
            return None
    return kinds or None


def _method_beside_option(name_txt: str, range_txt: str, pd: _Pending) -> bool:
    """A name-column cell with no digit, no more than four words and no analyte name, on the line that prints the
    second labelled range option of the row above: it can only be that row's assay note, whatever its words (a
    closed list of method words cannot name every enzyme and reagent). Never when it names an analyte."""
    from .admin_lines import names_analyte

    if not range_txt or not _labelled_option(range_txt) or not any(_labelled_option(t) for t in pd.other.get(RANGE, [])):
        return False
    t = name_txt.strip()
    return bool(t) and not re.search(r"\d", t) and len(t.split()) <= 4 and not names_analyte(t)


_OPTION_LABEL = re.compile(r"^\s*(?:male|female|males|females|men|women|m|f|adult|child|children|infant)s?\b\s*[:\-]", re.I)


def _labelled_option(text: str) -> bool:
    return bool(_OPTION_LABEL.match(text)) and bool(re.search(r"\d", text))


def _category_text(text: str) -> bool:
    return bool(re.match(r"^\s*[A-Za-z][A-Za-z ]{3,}\s*[:\-]?\s*[<>0-9]", text)) and not _labelled_option(text)


# ── adapter from review.layout visual lines ──────────────────────────────────

def lines_from_visual(visual: Sequence[Optional[Any]], pages: Sequence[Optional[int]]) -> list[Optional[Line]]:
    """Duck-typed conversion of ``VisualLine`` objects (cells with bbox and tokens) into ``Line``."""
    import statistics

    heights: dict[int, list[float]] = {}
    for vl, pg in zip(visual, pages):
        if vl is None or not getattr(vl, "cells", None):
            continue
        for c in vl.cells:
            hh = c.bbox[3] - c.bbox[1]
            if hh > 0:
                heights.setdefault(pg or 0, []).append(hh)
    med = {pg: statistics.median(v) for pg, v in heights.items()}
    out: list[Optional[Line]] = []
    for idx, (vl, pg) in enumerate(zip(visual, pages)):
        if vl is None or not getattr(vl, "cells", None):
            out.append(None)
            continue
        cells = [Cell(c.text, float(c.bbox[0]), float(c.bbox[2]), float(c.conf),
                      [(t.text, float(t.bbox[0]), float(t.bbox[2])) for t in c.tokens]) for c in vl.cells]
        out.append(Line(idx, pg or 0, cells, float(vl.bbox[1]), float(vl.bbox[3]), med.get(pg or 0, 10.0)))
    return out
