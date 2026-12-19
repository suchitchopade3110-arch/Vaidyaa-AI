"""Tokenising lab-report lines into ParsedRow objects.

parse_line_rows() reads ONE logical line by tokenising it (name tokens, then a
value, then flag/unit/range tokens in any order) rather than matching one big
regex, so every printed layout the reviewers threw at the old regex (flag
between value and unit, glued units, range before unit, one-sided ranges,
qualifiers, bracketed ranges, bare "K"/"Na" names, cell-per-line PDF text ...)
goes through the same code path. The rules that keep it honest:

  * a line can hold SEVERAL tests ("Sodium 138 mmol/L 135-145  Potassium 6.9
    mmol/L 3.5-5.1"): after one row's value/unit/range the remainder is parsed
    again as further rows; nothing after the first test is dropped;
  * the result is the number directly followed by a unit, a flag, a range or
    the end of the line; a number followed by name words ("2 hr post prandial",
    "25 Hydroxy", "B 12") is part of the NAME;
  * two bare numbers before the unit (cumulative "Previous Current" layout) are
    resolved only from a column header (previous/prior vs current/latest, or
    two dates: the latest is current); otherwise the row is ambiguous and the
    engine reports UNKNOWN with a warning;
  * every printed range keeps its LABEL: only unlabelled / neutral / normal-like
    ("Ref", "Normal", "Desirable", "Sufficiency") ranges, or sex / age labelled
    ranges that match the patient, are reference ranges. "Deficiency: <20",
    "Low: <40", "Kidney failure: <15", "0-14 yrs:" are interpretation, not range;
  * lines that are only interpretation prose / category lists are not rows and
    are not "unread results"; a line that does look like a result but cannot be
    read IS counted by parse_lab_text() so it is reported, never swallowed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from .admin_lines import classify_admin_line, names_analyte
from .models import ParsedRow, RangeOption
from .units import NUM_RE, fmt_num, is_unit_token, parse_number

# ── vocabularies ─────────────────────────────────────────────────────────────

# Header / administrative words: a line carrying one of them is not a result unless a real unit,
# a qualitative result word or a known analyte says otherwise.
STRONG_DEMOGRAPHIC = {
    "age", "yrs", "yr", "years", "year", "id", "uhid", "ward", "bed", "date", "page", "pages", "dr", "mobile",
    "mob", "phone", "tel", "telephone", "collected", "reported", "visit", "lab", "mrn", "reg", "registration",
    "registered", "barcode", "sid", "refd", "order", "bill", "invoice", "receipt", "address", "pin", "pincode",
    "fax", "email", "nabl", "accreditation", "license", "licence", "printed", "received", "dob", "birth", "sex",
    "gender", "doctor", "physician", "consultant", "referred", "accession", "episode", "room", "floor",
    "specimen", "sampled", "drawn", "centre", "center", "branch", "hospital", "clinic", "laboratory", "labs",
    "signed", "verified", "authorised", "authorized", "checked", "pathologist", "technician", "version",
    "revision", "history", "impression", "diagnosis", "advice", "mr", "mrs", "ms", "street", "road", "www",
    "http", "https", "total_pages", "since", "batch", "lot", "serial", "sheet",
}
# Words that also occur inside real test names ("HBsAg BY ELISA", "HIV Status", "Patient INR", "eGFR by CKD-EPI"):
# they only mark a line as administrative when it has no qualitative result, no unit and no known analyte.
WEAK_DEMOGRAPHIC = {
    "by", "status", "method", "sample", "patient", "no", "number", "name", "test", "tests", "report", "type",
    "ref", "reference", "result", "results", "comment", "comments", "remark", "remarks", "note", "notes",
    "interpretation", "refd",
}
DEMOGRAPHIC = STRONG_DEMOGRAPHIC | WEAK_DEMOGRAPHIC

# Section / header words: a dropped line carrying one ("Page 1 of 2", "LIPID PROFILE (8 parameters)",
# "Complete Blood Count (CBC) - 2 tests", "Test 3 of 5") is a heading, not an unread result.
HEADER_LIKE = {"page", "pages", "of", "test", "tests", "panel", "panels", "profile", "profiles", "parameter",
               "parameters", "section", "group", "batch", "set", "sheet", "report", "summary", "results",
               "investigations", "investigation", "items", "item", "pg", "copy"}

PROSE_START = {"interpretation", "interpretations", "note", "notes", "comment", "comments", "remark", "remarks",
               "kindly", "please", "advice", "impression", "disclaimer", "instructions", "clinical", "criteria",
               "guideline", "guidelines", "method", "methodology", "instrument", "analyzer", "analyser", "kit",
               "reagent", "principle", "technique", "limitations", "limitation", "recommendation", "recommendations"}
PROSE_WORDS = {"is", "are", "was", "were", "the", "this", "that", "these", "those", "indicates", "indicate",
               "indicating", "suggests", "suggest", "suggestive", "denotes", "means", "represents", "consistent",
               "considered", "defined", "recommended", "should", "may", "might", "must", "therefore", "however",
               "because", "whereas", "associated", "advised", "please", "kindly", "if", "shown"}

# Words of interpretive category lists ("Deficiency: <20", "Borderline high 130-159", "Kidney failure: <15").
CATEGORY_VOCAB = {
    "deficient", "deficiency", "insufficient", "insufficiency", "sufficient", "sufficiency", "adequate",
    "inadequate", "normal", "abnormal", "borderline", "high", "low", "very", "near", "optimal", "suboptimal",
    "desirable", "undesirable", "mild", "mildly", "moderate", "moderately", "severe", "severely", "critical",
    "toxic", "toxicity", "kidney", "failure", "renal", "impairment", "impaired", "prediabetes", "pre", "diabetes",
    "diabetic", "non", "nondiabetic", "hypothyroid", "hyperthyroid", "hypothyroidism", "hyperthyroidism",
    "euthyroid", "subclinical", "overt", "increased", "decreased", "elevated", "reduced", "risk", "cutoff", "cut",
    "off", "stage", "stages", "ckd", "anemia", "anaemia", "obese", "obesity", "overweight", "underweight",
    "healthy", "target", "goal", "expected", "acceptable", "positive", "negative", "equivocal", "reactive",
    "nonreactive", "immune", "protective", "level", "levels", "range", "ranges", "reference", "ref",
    "interval", "intervals", "above", "below", "upto", "up", "to", "than", "less", "more", "greater", "equal",
    "and", "or", "of", "for", "in", "the", "a", "hyper", "hypo", "glycemic", "control", "poor", "good", "fair",
    "excellent", "ideal", "lipid", "intermediate", "indeterminate", "borderline", "ng", "ml", "mg", "dl", "bio",
    "biological", "value", "values", "limit", "limits", "diagnostic", "diagnosis", "hypoglycemia",
    "hyperglycemia", "hyperglycaemia", "hypoglycaemia", "fasting", "random", "postprandial", "pp", "g1", "g2",
    "g3a", "g3b", "g4", "g5", "grade", "category", "unit", "units", "adult", "adults", "children", "child",
    "pediatric", "paediatric", "infant", "infants", "neonate", "neonates", "newborn", "men", "women", "male",
    "female", "males", "females", "man", "woman", "pregnancy", "pregnant", "trimester", "first", "second",
    "third", "st", "nd", "rd", "th", "geriatric", "elderly", "adolescent", "teen", "general", "population",
}
# Labels that make a printed range THE reference range (neutral / normal-like).
NEUTRAL_LABEL_WORDS = {
    "ref", "reference", "refs", "range", "ranges", "interval", "intervals", "bio", "biological", "biol", "value",
    "values", "level", "levels", "expected", "normal", "desirable", "optimal", "sufficient", "sufficiency",
    "adequate", "acceptable", "healthy", "target", "euthyroid", "general", "population", "lab", "laboratory",
    "limit", "limits", "is", "for", "the", "of", "and", "a", "to", "in", "all", "ages", "age", "any",
}
_SEX_WORDS_M = {"male", "males", "men", "man", "m", "gents"}
_SEX_WORDS_F = {"female", "females", "women", "woman", "f", "ladies"}
_AGE_WORDS = {
    "adult": (18.0, 200.0), "adults": (18.0, 200.0), "child": (0.0, 17.99), "children": (0.0, 17.99),
    "pediatric": (0.0, 17.99), "paediatric": (0.0, 17.99), "infant": (0.0, 1.99), "infants": (0.0, 1.99),
    "neonate": (0.0, 0.08), "neonates": (0.0, 0.08), "newborn": (0.0, 0.08), "newborns": (0.0, 0.08),
    "kid": (0.0, 17.99), "kids": (0.0, 17.99), "geriatric": (60.0, 200.0), "elderly": (60.0, 200.0),
    "adolescent": (12.0, 17.99), "adolescents": (12.0, 17.99), "teen": (12.0, 17.99), "teens": (12.0, 17.99),
}

_QUAL_POSITIVE = {"reactive", "positive", "present", "detected", "trace", "+", "++", "+++", "++++"}
_QUAL_NEGATIVE = {"non-reactive", "nonreactive", "negative", "absent", "nil", "not detected", "non reactive"}
_QUAL_WORDS = ("non-reactive", "non reactive", "nonreactive", "reactive", "not detected", "detected", "positive",
               "negative", "present", "absent", "nil", "trace", "+", "++", "+++", "++++")

_FLAG_WORDS = {"h": "H", "l": "L", "hh": "HH", "ll": "LL", "high": "H", "low": "L", "*": "ABN", "**": "ABN",
               "abnormal": "ABN", "abn": "ABN", "critical": "CRIT", "↑": "H", "↓": "L"}
_NORMAL_WORDS = {"normal", "wnl", "n", "nrml"}

_VALUE_RE = re.compile(rf"^(?P<q><=|>=|<|>|=)?(?P<n>[+-]?(?:{NUM_RE}))$")
_NUMERICISH_RE = re.compile(r"^[<>=]*[+-]?\d[\d.,]*(?:[eE][+-]?\d+)?$")
_RANGE_LABEL = (r"(?:(?:bio\.?\s*)?(?:ref(?:erence)?\.?)(?:\s*(?:range|interval|value|values))?"
                r"|normal(?:\s+(?:range|values?))?|range|desirable|optimal|expected|adult)")
_NUM = NUM_RE
_TWO_SIDED = re.compile(
    rf"(?P<lo>[+-]?{_NUM})\s*(?:(?P<dash>-|~)\s*(?P<hi>\+?{_NUM})|\s+to\s+(?P<hi2>[+-]?{_NUM}))(?![\d/]|-\d|\.\d)", re.I)
_ONE_SIDED_HIGH = re.compile(
    rf"(?:(?P<op><=|<)\s*|(?P<w>up\s*to|upto|less\s+than|below|max(?:imum)?\.?|not\s+more\s+than)\s*)(?P<n>{_NUM})", re.I)
_ONE_SIDED_LOW = re.compile(
    rf"(?:(?P<op>>=|>)\s*|(?P<w>more\s+than|above|greater\s+than|min(?:imum)?\.?|not\s+less\s+than)\s*)(?P<n>{_NUM})", re.I)
_SEX_LABEL = re.compile(r"(?P<s>male|female|males|females|men|women)\s*[:\-]?\s*|(?P<s2>[mf])\s*:\s*", re.I)
_LABEL = re.compile(rf"{_RANGE_LABEL}\s*[:=\-]?\s*", re.I)
_DATEISH = re.compile(r"\d{1,4}[-/]\d{1,2}[-/]\d{2,4}")
_FLAG_TOKEN = re.compile(
    r"(?:HH|LL|H|L|N|\*{1,2}|↑|↓|(?i:high|low|abnormal|abn|critical(?:ly)?(?:\s+(?:high|low))?|normal|wnl))(?=\s|$)")
_AGE_UNITS = r"(?:years?|yrs?|y|months?|mos?|days?|weeks?|wks?)"
_AGE_LABEL = re.compile(
    rf"(?:age\s*[:\-]?\s*)?(?P<op>[<>]=?)?\s*(?P<a>{_NUM})(?:\s*-\s*(?P<b>{_NUM}))?\s*(?P<u>{_AGE_UNITS})\b\.?\s*[:\-]?", re.I)
_RANGE_TOKEN = re.compile(rf"^[+-]?{_NUM}-{_NUM}$")
_RANGE_TOKEN_G = re.compile(rf"^(?P<lo>[+-]?{_NUM})-(?P<hi>{_NUM})$")


def _is_range_token(tok: str) -> bool:
    """"13.0-17.0" is a range; "19-9" (CA 19-9), "15-3" are name fragments: a range never runs downhill."""
    m = _RANGE_TOKEN_G.match(tok)
    if not m:
        return False
    lo, hi = parse_number(m.group("lo")), parse_number(m.group("hi"))
    return lo is not None and hi is not None and lo <= hi
_HPF_UNIT = re.compile(r"^/\s*(?:hpf|lpf|hp|lp|field|hpf\.)", re.I)


def normalize_line(line: str) -> str:
    s = (line or "").replace(" ", " ").replace("\t", " ")
    for a, b in (("–", "-"), ("—", "-"), ("−", "-"), ("‒", "-"), ("≤", "<="), ("≥", ">="), ("×", "x")):
        s = s.replace(a, b)
    sup = {"⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"}
    s = re.sub(r"10([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", lambda m: "10^" + "".join(sup[c] for c in m.group(1)), s)
    # "x 10^3/uL" / "X 10³ / µL" / "x10E3/uL" / "x 10*9/L" -> "x10^3/uL". The replacement MUST use \g<n>:
    # "\1" followed by a digit is read as an octal escape ("\110" == "H"), which turned "7.2 x 10^3/uL" into "7.2 H^3/uL".
    s = re.sub(r"(?i)\b[x×]\s*10\s*(?:\^|\*|e)?\s*(\d{1,2})\b", r"x10^\g<1>", s)
    s = re.sub(r"10\s*\^\s*(\d)", r"10^\g<1>", s)
    s = re.sub(r"(10\^\d{1,2})\s*/\s*(?=[A-Za-zµμ])", r"\g<1>/", s)
    s = re.sub(r"(?i)(10\^\d{1,2})\s+cells?\s*/", r"\g<1>/", s)          # "x10^3 cells/uL" -> "x10^3/uL"
    s = s.replace("|", " ")                                                    # table rules are column breaks
    s = re.sub(r";(?=\s|$)", " ", s)                                           # "Hemoglobin; 6.1; g/dL"
    s = re.sub(r"(?<=\d),(?=\s|$)", " ", s)                                   # "6.1, g/dL"
    s = re.sub(r"cu\.?\s*mm", "cumm", s, flags=re.I)
    s = re.sub(r"(?<=[A-Za-zµμ%])\s+/\s*(?=[A-Za-zµμ])|(?<=[A-Za-zµμ%])\s*/\s+(?=[A-Za-zµμ])", "/", s)
    # ESR: "mm/1st hr", "mm at 1 hr", "mm in 1st hour" -> mm/hr
    s = re.sub(r"(?i)\bmm\s*(?:/|at|in|after)\s*(?:the\s+)?(?:1\s*(?:st)?|first|one)\s*(?:hr|hrs|hour|h)\b", "mm/hr", s)
    # Quest style "> OR = 40" / "< OR = 5"
    s = re.sub(r"(?i)([<>])\s*or\s*=", r"\g<1>=", s)
    s = re.sub(r"(?<=[A-Za-z]):(?=[<>=]|\d)", ": ", s)
    s = re.sub(r"(↑|↓)", r" \g<1> ", s)
    return re.sub(r"[ ]+", " ", s).strip()


def _split_glued(tok: str) -> List[str]:
    """'6.8mmol/L' -> ['6.8', 'mmol/L']; '9.2*' -> ['9.2', '*']; '85%' -> ['85', '%'].
    Only splits when the remainder is a known unit or flag, so 'HbA1c' / 'B12' stay whole."""
    m = re.match(rf"^(?P<q><=|>=|<|>)?(?P<n>[+-]?(?:{_NUM}))(?P<rest>.+)$", tok)
    if m and not re.match(r"^[-/\d.,]", m.group("rest")):
        rest = m.group("rest")
        if rest in ("*", "**", "H", "L", "HH", "LL", "↑", "↓") or rest.lower() in ("high", "low") or is_unit_token(rest):
            return [(m.group("q") or "") + m.group("n"), rest]
    m = re.match(rf"^(?P<r>[+-]?{_NUM}-{_NUM})(?P<rest>[A-Za-zµμ%/].*)$", tok)
    if m and is_unit_token(m.group("rest")):
        return [m.group("r"), m.group("rest")]
    # "RBC Nil /hpf" is glued to "Nil/hpf" by the spaced-unit rule: a result word followed by a microscopy unit
    m = re.match(r"^(?P<w>[A-Za-z]+)(?P<u>/(?:hpf|lpf|hp|lp)\.?)$", tok, re.I)
    if m and m.group("w").lower() in ("nil", "absent", "none", "present", "negative", "positive", "trace", "occasional"):
        return [m.group("w"), m.group("u")]
    return [tok]


def _tokens(line: str) -> List[str]:
    out: List[str] = []
    for tok in line.split(" "):
        if tok:
            out.extend(_split_glued(tok))
    return out


def normalize_flag(words: List[str]) -> Optional[str]:
    """Printed flag words -> 'H' | 'L' | 'HH' | 'LL' | 'ABN' | None."""
    direction, critical, abnormal = None, False, False
    for w in words:
        wl = w.lower()
        mapped = _FLAG_WORDS.get(wl) or _FLAG_WORDS.get(w)
        if wl.startswith("critical"):
            critical = True
            if wl.endswith("high"):
                direction = "H"
            elif wl.endswith("low"):
                direction = "L"
            continue
        if mapped in ("H", "L"):
            direction = mapped
        elif mapped in ("HH", "LL"):
            direction, critical = mapped[0], True
        elif mapped == "CRIT":
            critical = True
        elif mapped == "ABN":
            abnormal = True
    if direction and critical:
        return direction * 2
    if direction:
        return direction
    if critical or abnormal:
        return "ABN"
    return None


def _clean_name(tokens: List[str]) -> str:
    name = " ".join(tokens).strip()
    name = re.sub(r"^[\s:;,\-|.*#•]+|[\s:;,\-|]+$", "", name).strip()
    return name


def _word_set(tokens: List[str]) -> set:
    """Lower-case alphabetic words of `tokens`, ignoring parentheticals ("Glucose (Method: GOD-POD)")."""
    text = re.sub(r"\([^)]*\)?", " ", " ".join(tokens))
    return set(re.findall(r"[a-z]+", text.lower()))


def _is_demographic(tokens: List[str]) -> bool:
    """True when the name part reads like a header/demographic line. A
    parenthetical ("Glucose (Method: GOD-POD)") is not part of the test name."""
    return bool(_word_set(tokens) & DEMOGRAPHIC)


def _known_name(tokens: List[str]) -> bool:
    """Does the name (ignoring weak administrative words) denote a known analyte?"""
    words = _word_set(tokens)
    if words & STRONG_DEMOGRAPHIC:
        return False
    from .analytes import match_analyte  # local import: analytes imports nothing from here

    kept = [t for t in tokens if re.sub(r"[^a-z]", "", t.lower()) not in WEAK_DEMOGRAPHIC]
    return bool(kept) and match_analyte(" ".join(kept)) is not None


def _strip_method(tokens: List[str]) -> List[str]:
    """"eGFR by CKD-EPI", "Hemoglobin (Hb) Method: Cyanmethemoglobin": the method phrase is not part of the name."""
    for i in range(1, len(tokens)):
        if re.sub(r"[^a-z]", "", tokens[i].lower()) in ("by", "using", "via") or tokens[i].lower().rstrip(":") == "method":
            return tokens[:i]
    return tokens


def _strip_serial(tokens: List[str]) -> List[str]:
    """"1. Hemoglobin", "12) Potassium", "3 Platelet Count": a leading serial number is not part of the name
    (a bare number is only dropped when the rest is a known analyte and the whole is not: "25 OH Vitamin D")."""
    if len(tokens) < 2 or not re.search(r"[A-Za-z]", tokens[1]):
        return tokens
    first = tokens[0]
    if re.fullmatch(r"\d{1,3}[.):]|\(\d{1,3}\)|\d{1,3}\.\)", first):
        return tokens[1:]
    if re.fullmatch(r"\d{1,3}", first):
        from .analytes import match_analyte  # local import: analytes imports nothing from here

        rest = tokens[1:]
        if match_analyte(" ".join(rest)) is not None and match_analyte(" ".join(tokens)) is None:
            return rest
    return tokens


# interpretive phrases that carry numbers but are not results (P3 FR-2.7): "Not calculated (TG > 400 mg/dL)",
# "Unable to calculate", "Diagnosing Diabetes >= 6.5 %", "Reference: ADA". They count only in the LEAD of a line
# (before its first value): "Glucose 250 mg/dL 70-100 Interpretation: ..." is still a result (T08 I1-H2).
_PROSE_PHRASE = re.compile(
    r"(?i)\b(?:not|unable\s+to|cannot|can't|unable)\s+(?:be\s+)?calculat|\bdiagnos(?:ing|tic\s+criteria)\b"
    r"|\breference\s*:\s*ada\b|\binterpretation\s*:")
# an index line STARTS with its index word ("S/Co 28.4", "Cut-off index 0.9", "COI 12.1"); "Anti HCV 12.5 S/Co" is a
# result whose unit is S/Co and "HBsAg Reactive S/Co 28.4" a qualitative result with its index
_INDEX_START = re.compile(r"(?i)^\s*(?:s\s*/\s*co|cut[\s-]*off\s+index|coi)\b")
_VALUE_START = re.compile(r"^[<>=\u2264\u2265~]*[+-]?\.?\d")


def _lead(tokens: List[str]) -> List[str]:
    """The tokens of a line before its first value: a number (with a qualifier) or a qualitative result word."""
    end = len(tokens)
    for i, t in enumerate(tokens):
        if _VALUE_START.match(t.strip("()[],;:")):
            end = i
            break
    q = _find_qualitative(tokens[:end], 1)
    return tokens[:q[0]] if q is not None else tokens[:end]


def _is_prose(tokens: List[str]) -> bool:
    words = [re.sub(r"[^a-z]", "", t.lower()) for t in tokens]
    words = [w for w in words if w]
    if not words:
        return False
    if words[0] in PROSE_START:
        return True
    if _INDEX_START.match(" ".join(tokens)) or _PROSE_PHRASE.search(" ".join(_lead(tokens))):
        return True
    return any(w in PROSE_WORDS for w in words)


# ── ranges ───────────────────────────────────────────────────────────────────

def _match_range(text: str, pos: int, decimal_comma: bool = False):
    """Try to read a reference range at text[pos:]. Returns
    (lo, hi, strict_lo, strict_hi, end) or None."""
    if _DATEISH.match(text, pos):
        return None
    m = _TWO_SIDED.match(text, pos)
    if m:
        lo = parse_number(m.group("lo"), decimal_comma)
        hi = parse_number(m.group("hi") or m.group("hi2"), decimal_comma)
        if lo is None or hi is None or lo > hi:
            return None
        return lo, hi, False, False, m.end()
    m = _ONE_SIDED_HIGH.match(text, pos)
    if m:
        hi = parse_number(m.group("n"), decimal_comma)
        if hi is None:
            return None
        strict = m.group("op") == "<" or bool(m.group("w") and m.group("w").lower().startswith(("less", "below")))
        return None, hi, False, strict, m.end()
    m = _ONE_SIDED_LOW.match(text, pos)
    if m:
        lo = parse_number(m.group("n"), decimal_comma)
        if lo is None:
            return None
        strict = m.group("op") == ">" or bool(m.group("w") and m.group("w").lower().startswith(("more", "above", "greater")))
        return lo, None, strict, False, m.end()
    return None


def parse_range_text(text: str, decimal_comma: bool = False):
    """Parse a stand-alone reference-range cell/text.
    Returns dict(lo, hi, strict_lo, strict_hi, unit, sex_ranges) or None."""
    t = normalize_line(text or "")
    t = re.sub(r"[()\[\]]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return None
    t = _LABEL.sub("", t, count=1).strip() if _LABEL.match(t) else t
    sex_ranges: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    pos = 0
    while True:
        sm = _SEX_LABEL.match(t, pos)
        if not sm:
            break
        r = _match_range(t, sm.end(), decimal_comma)
        if r is None:
            break
        sex = ((sm.group("s") or sm.group("s2") or "")[0]).upper()
        sex_ranges[sex] = (r[0], r[1])
        pos = r[4]
        while pos < len(t) and t[pos] in " ,;|":
            pos += 1
    if sex_ranges:
        return {"lo": None, "hi": None, "strict_lo": False, "strict_hi": False, "unit": None, "sex_ranges": sex_ranges}
    r = _match_range(t, 0, decimal_comma)
    if r is None:
        return None
    rest = t[r[4]:].strip()
    unit = None
    if rest:
        first = rest.split(" ")[0]
        if is_unit_token(first):
            unit = first
    return {"lo": r[0], "hi": r[1], "strict_lo": r[2], "strict_hi": r[3], "unit": unit, "sex_ranges": None}


def classify_label(label: str) -> Tuple[str, Optional[str], Optional[float], Optional[float]]:
    """(kind, sex, age_lo, age_hi) for the words printed in front of / after a range.
    kind: "plain" (no label or neutral / normal-like), "sex", "age" or "category"."""
    words = re.findall(r"[a-z]+", (label or "").lower())
    if not words:
        return "plain", None, None, None
    wset = set(words)
    if wset & (_SEX_WORDS_M | _SEX_WORDS_F):
        sex = "F" if wset & _SEX_WORDS_F else "M"
        return "sex", sex, None, None
    for w in words:
        if w in _AGE_WORDS:
            lo, hi = _AGE_WORDS[w]
            return "age", None, lo, hi
    if wset <= NEUTRAL_LABEL_WORDS:
        return "plain", None, None, None
    return "category", None, None, None


def _age_years(n: float, unit: str) -> float:
    u = unit.lower()
    if u.startswith("m"):
        return n / 12.0
    if u.startswith("d"):
        return n / 365.0
    if u.startswith("w"):
        return n / 52.0
    return n


_REFERENCE_LABELS = {"normal", "desirable", "optimal", "reference", "ref", "expected", "healthy", "acceptable"}


def finalize_ranges(row: ParsedRow) -> ParsedRow:
    """Derive the row's usable printed range from its labelled range options (idempotent)."""
    opts = row.range_options
    if not opts:
        return row
    plains = [o for o in opts if o.kind == "plain"]
    # "Low <40 Normal 40-59 High >=60": the interval labelled Normal / Desirable / Reference IS the reference range; the
    # unlabelled "<40" in front of it is the category word "Low" read as a flag, never the range
    labelled = [o for o in plains if o.label and set(re.findall(r"[a-z]+", o.label.lower())) & _REFERENCE_LABELS]
    plain = labelled[0] if labelled and len(plains) > 1 else (plains[0] if plains else None)
    sexes = [o for o in opts if o.kind == "sex"]
    ages = [o for o in opts if o.kind == "age"]
    row.ref_low = row.ref_high = None
    row.ref_strict_low = row.ref_strict_high = False
    row.ref_text = None
    if plain is not None:
        row.ref_low, row.ref_high = plain.lo, plain.hi
        row.ref_strict_low, row.ref_strict_high = plain.strict_lo, plain.strict_hi
        row.ref_text = plain.text
    row.sex_ranges = {o.sex: (o.lo, o.hi) for o in sexes} or None
    row.age_ranges = [(o.age_lo if o.age_lo is not None else 0.0, o.age_hi if o.age_hi is not None else 200.0,
                       o.lo, o.hi, o.strict_lo, o.strict_hi) for o in ages] or None
    row.interpretive_only = plain is None and not sexes and not ages
    return row


# ── qualitative results ──────────────────────────────────────────────────────

_GRADE_WORD = re.compile(r"^[1-4]\+$")        # dipstick grade 1+ .. 4+ (the same as + .. ++++)


def _find_qualitative(tokens: List[str], start: int) -> Optional[Tuple[int, int, str]]:
    """Index span (i, j) and canonical text of the first qualitative result token(s) at/after `start`."""
    for i in range(start, len(tokens)):
        for width in (2, 1):
            if i + width > len(tokens):
                continue
            cand = " ".join(tokens[i:i + width]).lower().strip(":,;")
            if cand in _QUAL_WORDS or (width == 1 and _GRADE_WORD.match(cand)):
                if "reactive" in cand.split() and cand != "non reactive":
                    # "C Reactive Protein" names a test; Reactive is a result only when it is not part of that name
                    before = tokens[i - 1].lower().strip(":,;") if i >= 1 else ""
                    after = tokens[i + width].lower().strip(":,;") if i + width < len(tokens) else ""
                    if (before == "c" and i + width == i + 1) or after == "protein":
                        continue
                return i, i + width, " ".join(tokens[i:i + width]).strip(":,;")
    return None


def qualitative_class(text: str) -> Optional[str]:
    t = (text or "").strip().lower().replace("_", " ")
    t = re.sub(r"\s+", " ", t)
    if t in _QUAL_NEGATIVE or t.replace("-", " ") in _QUAL_NEGATIVE:
        return "NEGATIVE"
    if t in _QUAL_POSITIVE or _GRADE_WORD.match(t):
        return "POSITIVE"
    return None


def _is_big_int(tok: str) -> bool:
    return bool(re.fullmatch(r"\d{8,}", tok))


# ── column headers (cumulative "Previous / Current" layouts) ─────────────────

_PREV_WORDS = {"previous", "prev", "prior", "last", "old", "earlier", "before", "baseline"}
_CUR_WORDS = {"current", "latest", "today", "recent", "new", "present"}
_RESULT_WORDS = {"result", "results", "value", "values", "observed"}
_HEADER_VOCAB = (_PREV_WORDS | (_CUR_WORDS - {"present", "new"}) | _RESULT_WORDS | {
    "test", "tests", "name", "parameter", "parameters", "investigation", "investigations", "analyte", "analytes",
    "unit", "units", "reference", "ref", "range", "ranges", "interval", "bio", "biological", "biol", "flag", "flags",
    "remark", "remarks", "status", "method", "date", "dates", "on", "and", "of", "sr", "no", "min", "max", "limits",
    "normal", "low", "high", "critical",
    # Column titles seen on cumulative reports ("Last Visit | Today", "Follow-up").
    "visit", "visits", "reading", "readings", "report", "reports", "sample", "run", "follow", "up", "followup",
    "day", "days", "week", "weeks", "month", "months", "ago", "admission", "discharge"})
_DATE_TOKEN = re.compile(r"^(\d{1,4})[/.-](\d{1,2})[/.-](\d{2,4})$")
_TIME_TOKEN = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?(?:[ap]m)?$", re.I)
_HISTORY_WORDS = _PREV_WORDS | {"delta", "change", "trend"}
_MON = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}


def _date_readings(tok: str) -> Optional[List[date]]:
    """All calendar readings of a printed date (dd/mm and mm/dd both, when ambiguous)."""
    m = _DATE_TOKEN.match(tok)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))
        out: List[date] = []
        if len(m.group(1)) == 4:
            combos = [(a, b, c)]                       # yyyy-mm-dd
        else:
            c = c + 2000 if c < 100 else c
            combos = [(c, b, a), (c, a, b)]            # dd/mm/yyyy, mm/dd/yyyy
        for y, mo, d in combos:
            try:
                out.append(date(y, mo, d))
            except ValueError:
                continue
        return out or None
    m = re.match(r"^(\d{1,2})[- ]?([A-Za-z]{3})[a-z]*[- ,]*(\d{2,4})$", tok)
    if m and m.group(2).lower() in _MON:
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            return [date(y, _MON[m.group(2).lower()], int(m.group(1)))]
        except ValueError:
            return None
    return None


def _header_roles(tokens: List[str]) -> Optional[List[object]]:
    """Result-column roles of a header ('prev' | 'cur' | list-of-dates), in column order; None if not a header."""
    cols: List[object] = []
    i = 0
    n = len(tokens)
    while i < n:
        t = tokens[i].lower().strip(":,|")
        if t in _PREV_WORDS:
            cols.append("prev")
            if i + 1 < n and tokens[i + 1].lower().strip(":,|") in _RESULT_WORDS:
                i += 1
        elif t in _CUR_WORDS - {"present", "new"}:
            cols.append("cur")
            if i + 1 < n and tokens[i + 1].lower().strip(":,|") in _RESULT_WORDS:
                i += 1
        elif t in _RESULT_WORDS:
            cols.append("cur")
        else:
            d = _date_readings(tokens[i].strip(":,|"))
            if d:
                cols.append(d)
        i += 1
    return cols or None


def _is_header_line(line: str) -> bool:
    toks = _tokens(normalize_line(line))
    if not toks:
        return False
    for t in toks:
        tl = t.lower().strip(":,|().")  # "Bio. Ref." -> bio, ref
        if not tl or tl in ("|", "-", "/", "&"):
            continue
        if tl in _HEADER_VOCAB or _date_readings(t.strip(":,|()")):
            continue
        return False
    return True


def _pick_current(roles: Optional[List[object]], n: int) -> Optional[int]:
    """Index (0-based) of the CURRENT-result column among n bare numbers, or None when it cannot be told."""
    if not roles or len(roles) != n:
        return None
    if all(isinstance(r, list) for r in roles):
        picks = set()
        for variant in range(min(len(r) for r in roles)):
            try:
                ds = [r[min(variant, len(r) - 1)] for r in roles]
            except IndexError:
                return None
            if len(set(ds)) != len(ds):
                return None
            picks.add(ds.index(max(ds)))
        return picks.pop() if len(picks) == 1 else None
    if any(isinstance(r, list) for r in roles):
        return None
    curs = [i for i, r in enumerate(roles) if r == "cur"]
    if len(curs) == 1 and all(r in ("cur", "prev") for r in roles):
        return curs[0]
    return None


# ── the reader ───────────────────────────────────────────────────────────────

@dataclass
class _Ctx:
    roles: Optional[List[object]] = None   # result-column roles from the last header seen
    section: str = ""                      # last section heading ("URINE ROUTINE")
    base_section: str = ""                 # the last heading that named a specimen ("URINE ROUTINE EXAMINATION")
    decimal_comma: bool = False
    source: str = "text"


@dataclass
class _Line:
    rows: List[ParsedRow] = field(default_factory=list)
    options: List[RangeOption] = field(default_factory=list)   # a pure interpretation line: label + range(s)
    kind: str = "none"                                         # rows | interp | prose | dropped | none
    unread: int = 0                                            # result-like parts that could not be read


def _spacify(text: str) -> str:
    """Brackets -> spaces, SAME length (positions stay valid for the original text)."""
    return re.sub(r"[()\[\]]", " ", text)


def _numeric_tok(tok: str) -> bool:
    return bool(re.fullmatch(rf"[+-]?{_NUM}", tok.strip("()[],;")))


def _atom_at(tokens: List[str], i: int):
    """(end, qualifier, number_string) when a value atom starts at tokens[i]."""
    tok = tokens[i]
    if tok in ("<", ">", "<=", ">=") and i + 1 < len(tokens):
        m = _VALUE_RE.match(tokens[i + 1])
        if m and not m.group("q"):
            return i + 2, tok, m.group("n")
        return None
    m = _VALUE_RE.match(tok)
    if m:
        q = m.group("q")
        return i + 1, (q if q in ("<", ">", "<=", ">=") else None), m.group("n")
    return None


def _range_token_end(tokens: List[str], i: int) -> Optional[int]:
    """End index when a two-sided range ("13.0-17.0", "13.0 - 17.0", "13.0 to 17.0") starts at tokens[i]."""
    t = tokens[i].strip("()[],;")
    if _is_range_token(t) and not _DATEISH.match(t):
        return i + 1
    n = len(tokens)
    if _numeric_tok(t) and i + 2 < n and tokens[i + 1].lower() in ("-", "~", "to") and _numeric_tok(tokens[i + 2]):
        if not tokens[i + 2].startswith("-") or tokens[i + 1].lower() == "to":
            return i + 3
    if re.fullmatch(rf"[+-]?{_NUM}-", t) and i + 1 < n and _numeric_tok(tokens[i + 1]):
        return i + 2
    return None


def _is_flag_tok(tok: str) -> bool:
    t = tok.strip("()[],;")
    return t in ("H", "L", "HH", "LL", "N", "*", "**", "↑", "↓") or t.lower() in (
        "high", "low", "abnormal", "abn", "critical", "normal", "wnl")


def _range_start(tokens: List[str], j: int) -> bool:
    """Does a printed range (or an age-band label such as "0-14 yrs:") start at tokens[j]?"""
    if j >= len(tokens):
        return False
    text = _spacify(" ".join(tokens[j:j + 6])).strip()
    if _match_range(text, 0) is not None:
        return True
    am = _AGE_LABEL.match(text)
    return bool(am and am.group("a") is not None)


def _follow_class(tokens: List[str], j: int) -> str:
    """What stands directly after a number: unit | flag | range | end | qual | word."""
    if j >= len(tokens):
        return "end"
    t = tokens[j]
    ts = t.strip("()[],;")
    if _is_flag_tok(t):
        return "flag"
    if ts and is_unit_token(ts) and not _numeric_tok(ts):
        return "unit"
    atom = _atom_at(tokens, j)
    if atom is not None and atom[1] is not None:       # "<5.7", ">= 40"
        return "range"
    if _range_start(tokens, j) or _range_token_end(tokens, j) is not None:
        return "range"
    hit = _find_qualitative(tokens[j:j + 2], 0)
    if hit is not None and hit[0] == 0:
        return "qual"
    return "word"


@dataclass
class _Found:
    start: int                       # index of the first value token (name = tokens[:start])
    after: int                       # index after the value token(s)
    atoms: List[Tuple[Optional[str], str]]   # (qualifier, number string) per bare number in the run
    result_range: Optional[Tuple[float, float]] = None


def _find_value(tokens: List[str], decimal_comma: bool, min_start: int = 0) -> Optional[_Found]:
    n = len(tokens)
    runs: List[Tuple[int, int, List[Tuple[Optional[str], str]], str, bool]] = []
    # numbers inside a parenthetical that is part of the NAME ("Prothrombin Time (Control 12 sec) 18 sec 11-13.5")
    # are only a fallback: the result is the number outside the brackets when there is one
    inside: List[bool] = []
    depth_p = 0
    for tk in tokens:
        opens, closes = tk.count("("), tk.count(")")
        inside.append(depth_p > 0 or opens > closes)
        depth_p = max(0, depth_p + opens - closes)
    name_has_letter = False
    i = 0
    if min_start > 0:
        # the first table cell (set off by 3+ spaces) is the NAME, digits and all: "CA 15.3   52   U/mL"
        name_has_letter = True
        i = min(min_start, n)
    while i < n:
        rt_end = _range_token_end(tokens, i) if name_has_letter else None
        if rt_end is not None:
            # a result printed as a range: only meaningful for microscopy counts ("2-3 /hpf")
            if rt_end < n and _HPF_UNIT.match(tokens[rt_end]):
                rm = re.match(rf"^\s*({_NUM})\s*(?:-|~|to)\s*({_NUM})\s*$", " ".join(tokens[i:rt_end]).strip("()[],;"))
                lo_hi = [parse_number(rm.group(1), decimal_comma), parse_number(rm.group(2), decimal_comma)] if rm else []
                if len(lo_hi) == 2 and None not in lo_hi:
                    return _Found(i, rt_end, [(None, fmt_num(max(lo_hi)))], result_range=(min(lo_hi), max(lo_hi)))
            i = rt_end
            continue
        atom = _atom_at(tokens, i) if name_has_letter else None
        if atom is not None:
            end, q, num = atom
            atoms = [(q, num)]
            if q is None:
                while end < n and _range_token_end(tokens, end) is None:
                    nxt = _atom_at(tokens, end)
                    if nxt is None or nxt[1] is not None:
                        break
                    atoms.append((None, nxt[2]))
                    end = nxt[0]
            start = i
            if len(atoms) > 1:
                from .analytes import match_analyte  # local import: analytes imports nothing from here

                for k in range(1, len(atoms)):
                    # "Vitamin B 12 500 pg/mL": the leading number(s) complete a known test name
                    if match_analyte(" ".join(tokens[:i + k])) is not None and match_analyte(" ".join(tokens[:i])) is None:
                        start, atoms = i + k, atoms[k:]
                        break
            runs.append((start, end, atoms, _follow_class(tokens, end), inside[i]))
            i = end
            continue
        if re.search(r"[A-Za-z]", tokens[i]):
            name_has_letter = True
        i += 1
    runs.sort(key=lambda r: r[4])                                # stable: numbers outside brackets first
    for start, end, atoms, follow, _inb in runs:                 # phase 1: number followed by unit / flag / range / end
        if follow in ("unit", "flag", "range", "end"):
            return _Found(start, end, atoms)
    for start, end, atoms, follow, _inb in runs:                 # phase 2: value followed by label words ("Children: 11-14")
        if follow == "word":
            k = end
            while k < n and _follow_class(tokens, k) == "word":
                k += 1
            if k >= n or _follow_class(tokens, k) == "range":
                return _Found(start, end, atoms)
    return None


# ---- tail: flags, unit, labelled ranges, further tests --------------------------------

@dataclass
class _Tail:
    unit: Optional[str] = None
    ref_unit: Optional[str] = None
    options: List[RangeOption] = field(default_factory=list)
    flag_words: List[str] = field(default_factory=list)
    leftovers: List[str] = field(default_factory=list)
    extra: List[ParsedRow] = field(default_factory=list)
    unread: int = 0


def _next_token(t: str, pos: int) -> Tuple[str, int]:
    end = t.find(" ", pos)
    end = len(t) if end < 0 else end
    return t[pos:end], end


def _skip_sep(t: str, pos: int) -> int:
    while pos < len(t) and t[pos] in " ,;|:":
        pos += 1
    return pos


def _parse_tail(tail: str, ctx: _Ctx, depth: int, allow_rows: bool = True) -> _Tail:
    t = _spacify(tail)
    out = _Tail()
    pending: List[str] = []
    pending_age: Optional[Tuple[float, float]] = None
    last_opt: Optional[RangeOption] = None
    pos = 0
    dc = ctx.decimal_comma

    def add_option(r, text_start: int) -> None:
        nonlocal pending, pending_age, last_opt
        label = " ".join(pending).strip(" :")
        kind, sex, a_lo, a_hi = classify_label(label)
        if pending_age is not None:
            kind, sex, a_lo, a_hi = "age", None, pending_age[0], pending_age[1]
            label = (label + " age band").strip()
        opt = RangeOption(kind=kind, label=label, lo=r[0], hi=r[1], strict_lo=r[2], strict_hi=r[3],
                          text=t[text_start:r[4]].strip(), sex=sex, age_lo=a_lo, age_hi=a_hi)
        out.options.append(opt)
        last_opt = opt
        pending, pending_age = [], None

    while True:
        pos = _skip_sep(t, pos)
        if pos >= len(t):
            break
        # 1. an age band used as a label ("0-14 yrs:", ">14 yrs:", "Age 18-60 y")
        am = _AGE_LABEL.match(t, pos)
        if am and (am.group("a") is not None):
            a = parse_number(am.group("a"), dc)
            b = parse_number(am.group("b"), dc) if am.group("b") else None
            if a is not None:
                unit_w = am.group("u")
                if am.group("op") and am.group("op").startswith(">"):
                    pending_age = (_age_years(a, unit_w), 200.0)
                elif am.group("op"):
                    pending_age = (0.0, _age_years(a, unit_w))
                elif b is not None:
                    pending_age = (_age_years(a, unit_w), _age_years(b, unit_w))
                else:
                    pending_age = (_age_years(a, unit_w), _age_years(a, unit_w))
                pos = am.end()
                continue
        # 2. a range (with whatever label words were collected in front of it)
        r = _match_range(t, pos, dc)
        if r is not None:
            add_option(r, pos)
            pos = r[4]
            continue
        # 3. flags ("H", "Low", "Critical High", "Normal"); a flag WORD directly in front of a range is a label
        fm = _FLAG_TOKEN.match(t, pos)
        if fm:
            word = fm.group(0)
            nxt = _skip_sep(t, fm.end())
            before_range = _match_range(t, nxt, dc) is not None or (
                _AGE_LABEL.match(t, nxt) is not None and re.match(r"[<>]?=?\s*\d", t[nxt:nxt + 4]) is not None)
            if word.lower() in _NORMAL_WORDS:
                if before_range:
                    pending.append(word)
                pos = fm.end()
                continue
            if before_range and word.isalpha() and len(word) > 2 and (out.options or pending):
                pending.append(word)
                pos = fm.end()
                continue
            out.flag_words.append(word)
            pos = fm.end()
            continue
        word, end = _next_token(t, pos)
        stripped = word.strip(".,;")
        if stripped and is_unit_token(stripped) and not _NUMERICISH_RE.match(stripped):
            if out.unit is None:
                out.unit = stripped
            elif out.ref_unit is None and out.options:
                out.ref_unit = stripped
            pos = end
            continue
        if word in ("/", "&", "-", "~"):
            pos = end
            continue
        # 4. a group of words: label of the next range, annotation of the last range, or a further test
        if re.match(r"[A-Za-z]", word) or (word[:1] in "*#" and len(word) > 1):
            k = pos
            group: List[str] = []
            while True:
                k = _skip_sep(t, k)
                if k >= len(t):
                    break
                if group and _match_range(t, k, dc) is not None:
                    break                     # "(Ref: Up to 150)": "Up to 150" is the range, "Ref:" its label
                w, e = _next_token(t, k)
                ws = w.strip(".,;")
                if not (re.match(r"[A-Za-z*#]", w) or re.fullmatch(r"\d+(?:st|nd|rd|th):?", w)) \
                        or (ws and is_unit_token(ws)) or w in ("H", "L", "HH", "LL"):
                    break
                group.append(w)
                k = e
            if not group:
                out.leftovers.append(word)
                pos = end
                continue
            if group[0].strip(":.,;").lower() in _HISTORY_WORDS and len(group) <= 2:
                # annotation of an EARLIER result ("Previous: 4.2", "Prev 4.2 on 05/01/2026"): not a result of
                # this report, and never the range or a further test
                k2 = k
                while k2 < len(t):
                    k2 = _skip_sep(t, k2)
                    w2, e2 = _next_token(t, k2)
                    w2s = w2.strip(".,;()")
                    if w2s and (_numeric_tok(w2s) or _DATE_TOKEN.match(w2s) or _TIME_TOKEN.match(w2s)
                                or w2s.lower() in ("on", "at", "dated", "-", "@") or (is_unit_token(w2s) and not _RANGE_TOKEN.match(w2s))):
                        k2 = e2
                        continue
                    break
                pos = k2
                continue
            nxt = _skip_sep(t, k)
            label_follows = nxt < len(t) and (
                _match_range(t, nxt, dc) is not None
                or (_AGE_LABEL.match(t, nxt) is not None and re.match(r"[<>]?=?\s*\d", t[nxt:nxt + 4]) is not None))
            if label_follows:
                pending.extend(group)
                pos = k
                continue
            if allow_rows and depth < 4:
                sub = _parse_internal(tail[pos:], ctx, depth + 1)
                if sub.rows:
                    out.extra.extend(sub.rows)
                    out.unread += sub.unread
                    pos = len(t)
                    break
                out.unread += sub.unread
            # trailing annotation of the previous range: "0.5 - 1.5 (adult)"
            label_text = " ".join(group)
            if last_opt is not None and last_opt.kind == "plain" and not last_opt.label and len(group) <= 4 \
                    and set(re.findall(r"[a-z]+", label_text.lower())) <= (CATEGORY_VOCAB | NEUTRAL_LABEL_WORDS):
                kind, sex, a_lo, a_hi = classify_label(label_text)
                if kind in ("sex", "age"):
                    last_opt.kind, last_opt.sex, last_opt.age_lo, last_opt.age_hi = kind, sex, a_lo, a_hi
                    last_opt.label = label_text
            pending = []
            out.leftovers.extend(group)
            pos = k
            continue
        out.leftovers.append(word)
        pos = end
    return out


def _tail_is_interpretive(norm: str, tokens: List[str], ctx: _Ctx) -> Optional[List[RangeOption]]:
    """A pure category line ("Deficient : < 20 ng/mL", "Normal <5.7 / Prediabetes 5.7 - 6.4", "Kidney failure: <15"):
    only vocabulary words, units and ranges. Returns its range options, else None."""
    words = []
    for tok in tokens:
        ts = tok.strip("()[],;:.")
        if not ts or ts in ("/", "&", "-", "~", "<", ">", "<=", ">="):
            continue
        if _numeric_tok(ts) or _RANGE_TOKEN.match(ts) or re.fullmatch(r"[<>]=?[+-]?[\d.,]+", ts):
            continue
        if is_unit_token(ts) or tok in ("H", "L", "HH", "LL", "*", "**", "↑", "↓"):
            continue
        if re.fullmatch(r"\d+(?:st|nd|rd|th)", ts.lower()):
            continue
        w = re.sub(r"[^a-z0-9]", "", ts.lower())
        if w in ("percent",):
            continue
        words.append(w)
    if not words or not all(w in CATEGORY_VOCAB for w in words):
        return None
    tail = _parse_tail(norm, ctx, 0, allow_rows=False)
    if not tail.options or any(re.search(r"\d", x) for x in tail.leftovers):
        return None
    return tail.options


def _result_like(norm: str, tokens: List[str]) -> bool:
    """A line that could not be read but reads like a RESULT: a qualitative word after a name, or a number after
    a name together with a unit / range / flag, or a known analyte, or a bare number on a line with no header,
    prose or administrative words. Headings ("Page 1 of 2"), prose and category lists are not results."""
    low = norm.lower()
    if any(w in low for w in ("@", "www.", "http")) or len(tokens) > 14:
        return False
    if _is_prose(tokens):
        return False
    words = _word_set(tokens)
    if words & STRONG_DEMOGRAPHIC or words & HEADER_LIKE:
        return False
    first_alpha = next((i for i, t in enumerate(tokens) if re.search(r"[A-Za-z]", t)), None)
    if first_alpha is None:
        return False
    if _find_qualitative(tokens, first_alpha + 1) is not None:
        return True
    num_idx = None
    name_toks: List[str] = []
    for i, t in enumerate(tokens):
        ts = t.strip("()[],;:")
        if i > first_alpha and (_NUMERICISH_RE.match(ts) or _VALUE_RE.match(ts) or _RANGE_TOKEN.match(ts)
                                or re.match(r"^[<>=~+-]*\d", ts)):
            if _is_big_int(ts):
                return False
            num_idx = i
            break
        if re.search(r"[A-Za-z]", t):
            name_toks.append(t)
    if num_idx is None:
        return False
    rest = tokens[num_idx:]
    if any(is_unit_token(t.strip("()[],;")) and not _numeric_tok(t) for t in rest) or _range_start(tokens, num_idx) \
            or any(_is_flag_tok(t) for t in rest):
        return True
    if _known_name(name_toks):
        return True
    return not (words & DEMOGRAPHIC)


def _looks_like_result_line(line: str) -> bool:
    """A line that reads like `name ... number` but could not be parsed."""
    norm = normalize_line(line)
    return _result_like(norm, _tokens(norm))


def _parse_qualitative(norm: str, tokens: List[str], line: str, ctx: _Ctx) -> Optional[ParsedRow]:
    hit = _find_qualitative(tokens, 1)
    if hit is None:
        return None
    i, j, text = hit
    name_tokens = _strip_method(tokens[:i])
    name = _clean_name(name_tokens)
    if not name or not re.search(r"[A-Za-z]", name) or len(name_tokens) > 7 or _word_set(name_tokens) & STRONG_DEMOGRAPHIC:
        return None
    tail = " ".join(tokens[j:]).strip(" :;,()[]")
    row = ParsedRow(name=name, value=None, text_value=text, unit=None, ref_text=tail or None, source=ctx.source,
                    line=line, section=ctx.section)
    if text.lower() in ("nil", "absent", "none") and re.search(r"(?i)/\s*(?:hpf|lpf|hp|lp)\b|\d", tail):
        # a microscopy count of Nil ("RBC Nil /hpf 0-2") keeps its unit and printed range: it is a count of 0 (T09)
        t = _parse_tail(tail, ctx, 0)
        row.unit = t.unit
        row.range_options = list(t.options)
        row.ref_unit = t.ref_unit
        finalize_ranges(row)
    return row


# a titre is 1:N ("1:160", "1/320"); a cut-off is the significant titre printed on the report
_TITRE_TOKEN = re.compile(r"^1\s*[:/]\s*(\d{1,5})$")
_CUTOFF_TEXT = re.compile(
    r"(?i)(?:signific\w*|cut[\s-]*off|positive|diagnostic|titre|titer|clinically)[^0-9]{0,40}?"
    r"(?:>=|\u2265|>|at\s+least|equal\s+to\s+or\s+(?:more|greater)\s+than|\s)\s*1\s*[:/]\s*(\d{1,5})")


_CUTOFF_BARE = re.compile(r"(?:>=|\u2265|>)\s*1\s*[:/]\s*(\d{1,5})")


def _titre_of(tok: str) -> Optional[int]:
    """The denominator of a titre token "1:160" / "1/160". A slash needs a denominator of 10 or more: "HIV 1/2" and
    "1/2 strength" are not dilutions."""
    t = tok.strip("()[],;")
    m = _TITRE_TOKEN.match(t)
    if not m:
        return None
    n = int(m.group(1))
    if n < 2 or ("/" in t and n < 10):
        return None
    return n


def titre_cutoff_in(text: str) -> Optional[int]:
    """The significant titre a note prints ("Significant titre: >= 1:80", "Cut-off 1:80"), else None."""
    m = _CUTOFF_TEXT.search(text or "") or _CUTOFF_BARE.search(text or "")
    return int(m.group(1)) if m else None


def titre_denominator(text: Optional[str]) -> Optional[int]:
    """The denominator of a titre result text ("1:160" -> 160), else None."""
    return _titre_of(str(text or "").strip().replace(" ", "")) if text else None


def _parse_titre(tokens: List[str], line: str, ctx: _Ctx) -> Optional[ParsedRow]:
    """"Widal S. Typhi O 1:160 [Significant titre: >= 1:80]": the name, one titre, an optional printed cut-off."""
    idx = next((i for i, t in enumerate(tokens) if i >= 1 and _titre_of(t) is not None), None)
    if idx is None:
        return None
    name_tokens = tokens[:idx]
    name = _clean_name(name_tokens)
    if not name or not re.search(r"[A-Za-z]", name) or len(name_tokens) > 7 or _word_set(name_tokens) & STRONG_DEMOGRAPHIC:
        return None
    tail = " ".join(tokens[idx + 1:])
    cutoff = titre_cutoff_in(tail)
    denom = _titre_of(tokens[idx])
    return ParsedRow(name=name, value=None, text_value=f"1:{denom}", titre=denom, titre_cutoff=cutoff,
                     ref_text=tail.strip(" :;,()[]") or None, source=ctx.source, line=line, section=ctx.section)


_ABO_WORDS = {"a", "b", "ab", "o"}
_RESULT_WORD = re.compile(r"^[A-Za-z][A-Za-z/-]*$")


def _titre_of_any(line: str) -> Optional[int]:
    return next((t for t in (_titre_of(tok) for tok in _tokens(normalize_line(line))) if t is not None), None)


def _is_cutoff_note(line: str) -> bool:
    """A line that is only a cut-off note ("Significant titre: >= 1:80"): no name before the note, no titre result."""
    toks = _tokens(normalize_line(line))
    words = [re.sub(r"[^a-z]", "", t.lower()) for t in toks]
    words = [w for w in words if w]
    return bool(words) and len(words) <= 8 and words[0] in {"significant", "cutoff", "cut", "titre", "titer", "positive",
                                                            "diagnostic", "clinically"}


def _parse_text_result(tokens: List[str], line: str, ctx: _Ctx) -> Optional[ParsedRow]:
    """A word result of a registry analyte that describes or grades (identity / appearance, "Normal"): "Colour Pale
    yellow", "Appearance Slightly turbid", "Blood Group O Positive", "Urobilinogen Normal". The NAME must be a
    registry analyte of kind info or qualitative, so ordinary prose never becomes a row."""
    from .analytes import match_analyte  # local import: analytes imports nothing from here
    from .specimen_words import specimen_from_section

    if len(tokens) < 2 or len(tokens) > 7:
        return None
    specimen = specimen_from_section(ctx.section)
    for k in range(min(len(tokens) - 1, 4), 0, -1):
        rest = tokens[k:]
        if not 1 <= len(rest) <= 4 or not all(_RESULT_WORD.match(t.strip(":,;")) for t in rest):
            continue
        a = match_analyte(" ".join(tokens[:k]), specimen)
        if a is None or a.kind not in ("info", "qualitative") or a.generic:
            continue
        words = [t.strip(":,;") for t in rest]
        if a.key == "blood_group_abo" and words[0].lower() not in _ABO_WORDS:
            continue
        ref_words: List[str] = []
        if a.kind == "qualitative":
            # qualitative words are read by the qualitative parser; only "Normal" here, optionally followed by the
            # printed reference word ("Urobilinogen   Normal   Normal")
            lowered = [w.lower() for w in words]
            if lowered[0] != "normal" or any(w not in ("normal", "negative", "nil", "absent") for w in lowered[1:]):
                continue
            words, ref_words = words[:1], words[1:]
        if _word_set(tokens[:k]) & STRONG_DEMOGRAPHIC or any(w.lower() in PROSE_WORDS for w in words):
            continue
        return ParsedRow(name=_clean_name(tokens[:k]), value=None, text_value=" ".join(words),
                         ref_text=" ".join(ref_words) or None, source=ctx.source, line=line, section=ctx.section)
    return None


def _split_known_pair(tokens: List[str], start: int, ctx: _Ctx, depth: int) -> Optional[_Line]:
    """"Glucose Fasting 92 Glucose PP 410", "Hb 6.1 K 6.9": a known analyte name, a bare number, then ANOTHER
    known analyte name and its value: two tests, the first number is NOT part of the second test's name."""
    from .analytes import match_analyte  # local import: analytes imports nothing from here

    for k in range(1, start):
        if not re.fullmatch(rf"[+-]?{_NUM}", tokens[k]) or k + 1 >= len(tokens) or not re.match(r"[A-Za-z]", tokens[k + 1]):
            continue
        if match_analyte(" ".join(tokens[:k])) is None:
            continue
        sub = _parse_internal(" ".join(tokens[k + 1:]), ctx, depth + 1)
        if not sub.rows or match_analyte(sub.rows[0].name) is None:
            continue
        first = _parse_internal(" ".join(tokens[:k + 1]), ctx, depth + 1)
        if not first.rows:
            continue
        return _Line(rows=first.rows + sub.rows, kind="rows", unread=first.unread + sub.unread)
    return None


def _parse_internal(line: str, ctx: _Ctx, depth: int = 0) -> _Line:
    res = _parse_internal_inner(line, ctx, depth)
    if not res.rows and res.unread == 0 and res.kind in ("dropped", "none") and depth == 0:
        norm = normalize_line(line)
        if " " not in norm and norm.count(",") + norm.count(";") >= 2 and re.search(r"[A-Za-z]", norm) and re.search(r"\d", norm):
            res.unread = 1                      # a delimited row that could not be read is never silently dropped
    return res


def _parse_internal_inner(line: str, ctx: _Ctx, depth: int = 0) -> _Line:
    norm = normalize_line(line)
    if not norm or not re.search(r"[A-Za-z]", norm):
        return _Line()
    tokens = _tokens(norm)
    if len(tokens) == 1 and re.search(r"[A-Za-z]", norm) and re.search(r"\d", norm) and norm.count(",") + norm.count(";") >= 2:
        # a comma / semicolon separated row ("Hemoglobin,6.1,g/dL,13.0-17.0") is a row, not one big word - but only
        # in the name,value,... order: with another column second (name,unit,value) the columns cannot be told
        # apart, so the line stays unread (counted by the wrapper) instead of being guessed
        cells = [c for c in re.split(r"[;,]+", norm) if c]
        if len(cells) >= 2 and re.match(r"[<>=~]*[-+]?\d", cells[1].strip()):
            norm = re.sub(r"[;,]+", " ", norm).strip()
            tokens = _tokens(norm)
    if len(tokens) < 2:
        return _Line()
    if _is_prose(tokens):
        return _Line(kind="prose")
    interp = _tail_is_interpretive(norm, tokens, ctx)
    if interp is not None:
        return _Line(kind="interp", options=interp)
    dc = ctx.decimal_comma

    min_start = 0
    if depth == 0:
        cells = [c for c in re.split(r"\s{3,}|\t+", line.strip()) if c]
        if len(cells) >= 3:
            c0 = _tokens(normalize_line(cells[0]))
            c1 = _tokens(normalize_line(cells[1]))
            if len(c0) >= 2 and re.search(r"[A-Za-z]", c0[0]) and _numeric_tok(c0[-1]) and c1 and _atom_at(c1, 0) is not None \
                    and tokens[:len(c0)] == c0:
                min_start = len(c0)
    found = _find_value(tokens, dc, min_start)
    if found is None:
        row = _parse_titre(tokens, line, ctx) or _parse_qualitative(norm, tokens, line, ctx) \
            or _parse_text_result(tokens, line, ctx)
        if row is not None:
            return _Line(rows=[row], kind="rows")
        return _Line(kind="dropped", unread=1 if _result_like(norm, tokens) else 0)

    def dropped(rows: Optional[List[ParsedRow]] = None, unread: int = 0) -> _Line:
        if rows:
            return _Line(rows=rows, kind="rows", unread=unread)
        return _Line(kind="dropped", unread=unread)

    # phone / id numbers are never results
    if any(_is_big_int(num.lstrip("+-")) for _q, num in found.atoms):
        return _Line(kind="dropped")
    # "HBsAg by ELISA Reactive   Hemoglobin 14.1 g/dL 13.0-17.0": a qualitative result BEFORE the first number
    # (with other words in between) ends that test; the rest of the line is read again as further tests. The
    # number must never be attached to the qualitative test.
    qh = _find_qualitative(tokens, 1)
    if qh is not None and qh[1] < found.start and depth < 4:
        first = tokens[:qh[1]]
        q_row = _parse_qualitative(" ".join(first), first, line, ctx)
        if q_row is not None:
            sub = _parse_internal(" ".join(tokens[qh[1]:]), ctx, depth + 1)
            return _Line(rows=[q_row] + sub.rows, kind="rows", unread=sub.unread)
    if depth < 4:
        pair = _split_known_pair(tokens, found.start, ctx, depth)
        if pair is not None:
            return pair
    name_tokens = tokens[:found.start]
    # "Date: 12/03/2026 Hemoglobin 6.1": a date / time in front of the name is not part of the name
    cut = max((i for i, tk in enumerate(name_tokens)
               if _DATE_TOKEN.match(tk.strip("()[],;:")) or _TIME_TOKEN.match(tk.strip("()[],;:"))), default=-1)
    if 0 <= cut and cut + 1 < len(name_tokens):
        name_tokens = name_tokens[cut + 1:]
    # qualitative words directly before the number belong to the result, not the name
    text_value = None
    qual_tail = _find_qualitative(name_tokens, max(1, len(name_tokens) - 2))
    if qual_tail and qual_tail[1] == len(name_tokens) and qual_tail[0] >= 1:
        text_value = qual_tail[2]
        name_tokens = name_tokens[:qual_tail[0]]
    name_tokens = _strip_serial(_strip_method(name_tokens))
    # "Hemoglobin (g/dL) 6.1 (13.0-17.0)": a unit in brackets after the name is the result's unit, not name
    bracket_unit: Optional[str] = None
    kept_tokens: List[str] = []
    for tk in name_tokens:
        inner = tk.strip("[]():,;")
        if kept_tokens and bracket_unit is None and re.fullmatch(r"[\[(][^\])]+[\])]:?", tk) and is_unit_token(inner) \
                and not _numeric_tok(inner):
            bracket_unit = inner
            continue
        kept_tokens.append(tk)
    name_tokens = kept_tokens
    # "Hemoglobin L 6.1" (flag cell between name and value): the flag is not part of the name when the name
    # without it is a known analyte ("Factor H" stays whole)
    pre_flag: List[str] = []
    if len(name_tokens) >= 2 and name_tokens[-1] in ("H", "L", "HH", "LL", "↑", "↓"):
        from .analytes import match_analyte  # local import: analytes imports nothing from here

        if match_analyte(" ".join(name_tokens[:-1])) is not None:
            pre_flag = [name_tokens[-1]]
            name_tokens = name_tokens[:-1]
    # "H   Total Bilirubin   2.4 mg/dL": a flag token IN FRONT of a known analyte name is that row's printed flag (a
    # flag-first layout), never part of the name and never the flag of the row above (FR-2.5, P3 T11)
    if len(name_tokens) >= 2 and name_tokens[0] in ("H", "L", "HH", "LL", "\u2191", "\u2193"):
        from .analytes import match_analyte  # local import: analytes imports nothing from here

        if match_analyte(" ".join(name_tokens[1:])) is not None:
            pre_flag = [name_tokens[0]] + pre_flag
            name_tokens = name_tokens[1:]
    name = _clean_name(name_tokens)
    if (not name or not re.search(r"[A-Za-z]", name) or len(name_tokens) > 9 or len(name) > 70
            or re.fullmatch(r"[\W\d_]*", name)
            or any(_is_range_token(tk.strip("()[],;")) for tk in name_tokens)):
        return dropped(unread=1 if _result_like(norm, tokens) else 0)

    tail = _parse_tail(" ".join(tokens[found.after:]), ctx, depth)
    extra = tail.extra

    # ---- the result: one number, or several bare numbers (cumulative layout) -----------------------
    qualifier: Optional[str] = None
    value: Optional[float] = None
    candidates: Optional[List[float]] = None
    ambiguity: Optional[str] = None
    note = ""
    nums = [parse_number(num, dc) for _q, num in found.atoms]
    if any(x is None for x in nums):
        return dropped(extra, tail.unread + 1)
    if len(nums) == 1:
        value = nums[0]
        qualifier = found.atoms[0][0]
    else:
        pick = _pick_current(ctx.roles, len(nums))
        if pick is not None:
            value = nums[pick]
            note = f"{len(nums)} result columns on the report; read the current one (column {pick + 1}) from its header"
        else:
            candidates = [float(x) for x in nums]
            ambiguity = (f"{len(nums)} values ({', '.join(fmt_num(x) for x in nums)}) are printed before the unit "
                         "and no column header says which is the current result")

    # ---- administrative lines ------------------------------------------------------------------------
    if _is_demographic(name_tokens) and tail.unit is None and bracket_unit is None and text_value is None and not _known_name(name_tokens):
        return dropped(extra, tail.unread)
    # a row must be a known analyte, or carry a two-sided range, or carry a recognised unit with a name that reads
    # like a test name (P3 FR-2.7 invented-row rule): ids, page numbers, addresses and interpretive notes that
    # happen to hold a number never become results
    if text_value is None and found.result_range is None:
        from .analytes import match_analyte  # local import: analytes imports nothing from here

        has_unit = tail.unit is not None or bracket_unit is not None
        two_sided = any(o.lo is not None and o.hi is not None for o in tail.options)
        name_ok = len(name.split()) <= 6 and not _is_prose(name_tokens)
        if match_analyte(name) is None and not two_sided and not (has_unit and name_ok):
            return dropped(extra, tail.unread + (1 if _result_like(norm, tokens) else 0))

    warnings: List[str] = []
    range_unreadable = False
    if candidates:
        # FR-2.10: every candidate is named, so a clinician sees which numbers were on the line
        warnings.append(f"{name}: values {' and '.join(fmt_num(c) for c in candidates)} are all printed here; "
                        "no column says which is the current result")
    if not tail.options:
        for w in tail.leftovers:
            if re.search(r"\d", w) and not re.fullmatch(r"[A-Za-z]+\d*", w.strip(".,;")):
                warnings.append(f"{name}: could not interpret '{w}' (reference range unreadable)")
                range_unreadable = True
                break
    unit = tail.unit if tail.unit is not None else bracket_unit
    ref_unit = tail.ref_unit
    if unit is not None and ref_unit is not None and ref_unit.lower() == unit.lower():
        ref_unit = None
    if found.result_range is not None:
        lo_r, hi_r = found.result_range
        note = f"result printed as a range {fmt_num(lo_r)}-{fmt_num(hi_r)}; scored on the upper end"

    row = ParsedRow(
        name=name, value=value, qualifier=qualifier, text_value=text_value, unit=unit,
        printed_flag=normalize_flag(pre_flag + tail.flag_words), source=ctx.source, line=line, ref_unit=ref_unit,
        warnings=warnings, range_options=list(tail.options), candidates=candidates, ambiguity=ambiguity,
        section=ctx.section, result_range=found.result_range, note=note, range_unreadable=range_unreadable,
    )
    finalize_ranges(row)
    return _Line(rows=[row] + extra, kind="rows", unread=tail.unread)


def parse_line_rows(line: str, decimal_comma: bool = False, source: str = "text",
                    roles: Optional[List[object]] = None) -> List[ParsedRow]:
    """Every test on ONE logical line (a line may hold several: "Sodium 138 mmol/L 135-145  Potassium 6.9 ...")."""
    res = _parse_internal(line, _Ctx(roles=roles, decimal_comma=decimal_comma, source=source))
    return res.rows


def parse_line(line: str, decimal_comma: bool = False, source: str = "text") -> Optional[ParsedRow]:
    """Parse ONE logical line. Returns None for headers, labels, demographic
    lines and anything that does not read as `name value [flag] [unit] [range]`.
    A line holding several tests returns the first; use parse_line_rows() for all."""
    rows = parse_line_rows(line, decimal_comma=decimal_comma, source=source)
    return rows[0] if rows else None


# ── cell-per-line PDF text ────────────────────────────────────────────────────

_TAIL_WORDS = {"to", "up", "upto", "less", "than", "more", "above", "below", "ref", "reference", "range", "normal",
               "interval", "bio", "male", "female", "m", "f", "-", "~", "desirable", "optimal", "max", "min"}


def _is_tail_cell(line: str) -> bool:
    norm = normalize_line(line)
    if not norm:
        return False
    toks = _tokens(norm)
    for tok in toks:
        t = tok.strip("()[],;:")
        if not t:
            continue
        if _NUMERICISH_RE.match(t) or re.fullmatch(rf"[<>=]*{_NUM}(?:-{_NUM})?", t):
            continue
        if t in ("<", ">", "<=", ">=", "-", "~", "*", "**", "↑", "↓", "H", "L", "HH", "LL", "+", "++", "+++"):
            continue
        tl = t.lower().rstrip(".")
        if tl in _TAIL_WORDS or tl in _FLAG_WORDS or tl in _NORMAL_WORDS:
            continue
        if any(tl == q or tl in q.split() for q in _QUAL_WORDS):
            continue
        if is_unit_token(t) and tl not in ("unit", "units"):
            continue
        return False
    return True


def _is_atomic(line: str) -> bool:
    toks = _tokens(normalize_line(line))
    return len(toks) <= 1 or _is_tail_cell(line)


def reassemble_cells_traced(lines: List[str]) -> List[Tuple[str, Tuple[int, ...]]]:
    """``reassemble_cells`` that also reports, for every output line, the indexes (into ``lines``) of the
    physical lines it was built from."""
    out: List[Tuple[str, Tuple[int, ...]]] = []
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        if parse_line(line) is not None or _is_tail_cell(line) or not re.search(r"[A-Za-z]", line):
            out.append((line, (i,)))
            i += 1
            continue
        j = i + 1
        acc = line
        while j < n and j - i <= 9 and _is_tail_cell(lines[j]):
            acc += " " + lines[j]
            j += 1
        if j > i + 1 and parse_line(acc) is not None:
            out.append((acc, tuple(range(i, j))))
            i = j
        else:
            out.append((line, (i,)))
            i += 1
    return out


def reassemble_cells(lines: List[str]) -> List[str]:
    """Join PDF text emitted one table cell per line ("Hemoglobin", "6.5",
    "g/dL", "13.0 - 17.0") back into rows. A name cell absorbs the following
    tail cells only when the joined text actually parses as a row."""
    return [text for text, _ in reassemble_cells_traced(lines)]


_SECTION_WORDS = {"routine", "examination", "profile", "panel", "count", "function", "analysis", "microscopy",
                  "urinalysis", "gas", "culture", "serology", "haematology", "hematology", "biochemistry", "chemistry",
                  "physical", "chemical", "electrolytes", "lipid", "thyroid", "coagulation", "cbc", "lft", "kft", "rft"}


# sub-headings of a specimen panel that name no specimen themselves ("Chemical Examination" under "URINE ROUTINE")
_SUBSECTION = re.compile(r"\b(?:physical|chemical|microscop\w*|macroscop\w*|dipstick|sediment|cytolog\w*|biochemical)\b")


def _section_after(ctx: _Ctx, heading: str) -> str:
    """The section a new heading opens. A sub-heading of a urine / CSF / fluid panel that names no specimen of its own
    stays inside that panel: "Chemical Examination" under "URINE ROUTINE EXAMINATION" is still urine (S5), so its rows
    are not left with an unknown specimen."""
    from .specimen_words import specimen_from_section

    if specimen_from_section(heading) is not None:
        ctx.base_section = heading
        return heading
    base_specimen = specimen_from_section(ctx.base_section)
    if base_specimen not in (None, "serum") and _SUBSECTION.search(heading):
        return f"{ctx.base_section} {heading}"
    ctx.base_section = ""
    return heading


def _is_section_heading(line: str) -> bool:
    norm = normalize_line(line)
    toks = _tokens(norm)
    if not toks or len(toks) > 8 or not re.search(r"[A-Za-z]", norm):
        return False
    if re.search(r"\d", re.sub(r"\([^)]*\)", "", norm)) or _is_prose(toks):
        return False
    from .analytes import match_analyte  # local import: analytes imports nothing from here

    if match_analyte(norm) is not None:
        return False                           # "ESR", "HEMOGLOBIN": a test, never a section (FR-2.1)
    letters = re.sub(r"[^A-Za-z]", "", norm)
    words = {re.sub(r"[^a-z]", "", t.lower()) for t in toks}
    return letters.isupper() or bool(words & _SECTION_WORDS)


@dataclass
class TracedRow:
    row: ParsedRow
    line_ids: Tuple[int, ...]          # indexes into TracedParse.lines (or CSV file line numbers for @row meta)
    facts: Optional[object] = None     # table.RowFacts when the row was read by the table model (P3)


@dataclass
class UnreadLine:
    line_ids: Tuple[int, ...]
    text: str                          # the logical line that held result-like parts that could not be read
    count: int                         # how many such parts
    facts: Optional[object] = None     # table.RowFacts of the table row that could not be read (P3)


@dataclass
class TracedParse:
    rows: List[TracedRow] = field(default_factory=list)
    unread: List[UnreadLine] = field(default_factory=list)
    unread_count: int = 0
    lines: List[str] = field(default_factory=list)       # the non-empty stripped physical lines parsed
    warnings: List[str] = field(default_factory=list)
    structured: bool = False                              # True for the structured-CSV format


def _table_plan(lines: List[str], layout: object) -> Optional[list]:
    """The table model's reading plan for these physical lines, or None when no usable geometry came with them."""
    phys = getattr(layout, "physical", None)
    if not phys or len(phys) != len(lines):
        return None
    for p, ln in zip(phys, lines):
        if " ".join((p.text or "").split()) != " ".join(ln.split()):
            return None
    from . import table

    tl = table.lines_from_visual([getattr(p, "line", None) for p in phys], [getattr(p, "page", None) for p in phys])
    if not any(tl):
        return None
    return table.plan(lines, tl)


def _is_ocr_line(layout: object, ids: Tuple[int, ...]) -> bool:
    """Is this line from an OCR page? There any digit on an analyte line keeps it a row or an unread line (OCR splits
    and merges lines; a missed result must stay visible); on a native page only a number does."""
    phys = getattr(layout, "physical", None)
    if not phys or not ids or ids[0] >= len(phys):
        return False
    page = layout.page(phys[ids[0]].page) if phys[ids[0]].page is not None else None
    return page is not None and page.method == "ocr"


# a number as printed in a result line: "4.2", ".33.2" (OCR), "27.0-32.0", "0.47mg/dL", "1:160"; never a name with a
# digit ("HbA1c", "T3", "25-OH Vitamin D")
_SWEEP_NUMBER = re.compile(r"^[<>=\u2264\u2265~]*[+-]?(?:\d[\d.,]*|\.\d[\d.,]*)(?:[-\u2013:]\d[\d.,]*)?"
                           r"[A-Za-z\u00b5\u03bc%/^\d]*$")


_HEADER_UNIT_WORDS = {"unit", "units", "uom"}      # column-header words the unit parser would accept as "U"


def _needs_unread(ln: str, kind: str, layout: object, ids: Tuple[int, ...], value_orphan: bool) -> bool:
    """Completeness (plans/P3.md 4.4, T08 I1-H4/H5) for a line that gave no row and no unread part.

    It becomes an unread line when it names a registry analyte and carries a number (on an OCR page: any line), or
    when the table model saw a value under a value column on it; unless it is a category list, prose by its LEAD
    (the words before its first value: "Note: ...", "Not calculated ..."), a section heading, or a heading/label line
    (a header or demographic word) that carries no unit and no range. A printed unit or range keeps it in ("MCH
    .33.2 H 27.0-32.0 pg": pg is picograms, not "page"), and prose AFTER the value never exempts it ("Potassium 6.9
    mmol/L 3.5 - 5.1 sample is haemolysed")."""
    if kind == "interp":
        return False
    toks = _tokens(normalize_line(ln))
    lead = _lead(toks)
    if _is_prose(lead):
        return False
    if value_orphan:
        return True
    has_number = any(_SWEEP_NUMBER.match(t.strip("()[],;")) for t in toks) or _is_ocr_line(layout, ids)
    if not has_number or _is_section_heading(ln) or not names_analyte(ln):
        return False
    if _word_set(toks) & (HEADER_LIKE | STRONG_DEMOGRAPHIC):
        carries = (any(is_unit_token(t.strip("()[],;:")) and t.strip("()[],;:").lower() not in _HEADER_UNIT_WORDS
                       for t in toks)
                   or _TWO_SIDED.search(" ".join(toks)) is not None)
        if not carries:
            # "Thyroid Profile (T3, T4, TSH) 3 tests", "Collected: 12/03/2026", an OCR'd column header naming a test
            # ("Blood Glucose   Units   Lab"); a printed unit or range makes it a result line again
            return False
    return True


def _apply_row_facts(rows: List[ParsedRow], facts: object) -> None:
    """What the table model knows about a row that the logical line cannot say (T08 I1-M1, I1-M2).

    * a value chosen by a fuzzy header, or the only value of a table whose column order is unclear, is not certain:
      the row carries ``ambiguity`` (NR-MULTI; the value is still scored) and a warning naming every printed value
      (FR-2.10: warn on every candidate, the current one included);
    * a Specimen / Sample cell is S5 evidence: it joins the row's section, which specimen inference reads."""
    choice = getattr(facts, "value_choice", None)
    cells = getattr(facts, "cells", None) or {}
    values = [v for v in (cells.get("values") or []) if v]
    for r in rows:
        if choice in ("fuzzy", "unresolved") and r.value is not None and not r.candidates and r.ambiguity is None:
            if choice == "fuzzy":
                r.ambiguity = "the result column was found from a header read approximately"
                r.warnings.append(f"{r.name}: values {' and '.join(values)} are printed in this row and the column "
                                  "headers were read approximately; check which one is the current result")
            else:
                r.ambiguity = "the order of the result columns is not clear"
                r.warnings.append(f"{r.name}: only {' and '.join(values)} is printed and the order of the result "
                                  "columns is not clear; check that it is the current result")
        spec = str(cells.get("specimen") or "").strip()
        if spec:
            r.section = f"{r.section} {spec}".strip() if r.section else spec


def parse_lab_text_traced(text: str, decimal_comma: bool = False, layout: object = None) -> TracedParse:
    """``parse_lab_text_ex`` that also says which physical lines every row, and every unread part, came from.

    Physical lines are the non-empty stripped lines of ``text`` numbered from 0. With a ``layout`` (a
    ``DocumentLayout``: visual lines with cells) the table model (P3 section 4.2) decides which cells form a row;
    without one the text is read exactly as before (CSV, plain text, old callers)."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    lines = [ln for ln in lines if ln]
    plan = _table_plan(lines, layout) if layout is not None else None
    # entries: (kind, logical line, physical line ids, facts, printed inside a table, value cell with no row yet)
    entries: List[Tuple[str, str, Tuple[int, ...], Optional[object], bool, bool]]
    if plan is not None:
        entries = [(it.kind, it.text, it.ids, it.facts, it.in_table, it.value_orphan) for it in plan]
    else:
        atomic = sum(1 for ln in lines if _is_atomic(ln))
        if lines and atomic / len(lines) >= 0.3:
            logical = reassemble_cells_traced(lines)
        else:
            logical = [(ln, (i,)) for i, ln in enumerate(lines)]
        entries = [("line", ln, ids, None, False, False) for ln, ids in logical]
    ctx = _Ctx(decimal_comma=decimal_comma)
    out = TracedParse(lines=lines)
    last: Optional[ParsedRow] = None       # the row a following category list ("Deficient: <20") belongs to
    last_tr: Optional[TracedRow] = None
    i = 0
    while i < len(entries):
        kind, ln, ids, facts, in_table, value_orphan = entries[i]
        if kind in ("header", "page"):
            ctx.roles = None                # a new table or page never inherits another table's column roles
            last = None
            last_tr = None
            i += 1
            continue
        if kind == "unread":
            out.unread_count += 1
            out.unread.append(UnreadLine(ids, ln, 1))
            last = None
            last_tr = None
            i += 1
            continue
        if kind == "admin" or (kind == "line" and classify_admin_line(ln, in_table=in_table) is not None):
            last = None                     # a footer, phone number or address line is neither a row nor unread
            last_tr = None
            i += 1
            continue
        if kind == "line" and _is_header_line(ln):
            j = i
            toks: List[str] = []
            while j < len(entries) and entries[j][0] == "line" and _is_header_line(entries[j][1]):
                toks.extend(_tokens(normalize_line(entries[j][1])))
                j += 1
            if j - i >= 2 or len(toks) >= 2:
                ctx.roles = _header_roles(toks)
                last = None
                last_tr = None
                i = j
                continue
        cutoff = titre_cutoff_in(ln) if kind == "line" and _titre_of_any(ln) is not None else None
        if cutoff is not None and _is_cutoff_note(ln):
            # "Significant titre: >= 1:80" under the titres it applies to: it is their printed cut-off (FR-2.6)
            for tr in reversed(out.rows):
                if tr.row.titre is None or tr.row.section != ctx.section:
                    break
                if tr.row.titre_cutoff is None:
                    tr.row.titre_cutoff = cutoff
            last = None
            last_tr = None
            i += 1
            continue
        res = _parse_internal(ln, ctx)
        if res.rows and facts is not None:
            _apply_row_facts(res.rows, facts)
        if res.unread:
            out.unread_count += res.unread
            out.unread.append(UnreadLine(ids, ln, res.unread, facts))
        if res.rows:
            trs = [TracedRow(r, ids, facts) for r in res.rows]
            out.rows.extend(trs)
            last = res.rows[-1] if len(res.rows) == 1 else None
            last_tr = trs[-1] if len(res.rows) == 1 else None
        elif res.kind == "interp" and last is not None:
            last.range_options.extend(res.options)
            finalize_ranges(last)
            if last_tr is not None:
                last_tr.line_ids = last_tr.line_ids + ids
        else:
            if res.kind != "interp":
                last = None
                last_tr = None
            if not res.unread and _needs_unread(ln, res.kind, layout, ids, value_orphan):
                # completeness (P3 4.4): a line that names an analyte and carries a digit, or a value printed under a
                # table's value column, is a row or an unread line, never silently dropped
                out.unread_count += 1
                out.unread.append(UnreadLine(ids, ln, 1, None))
            if _is_section_heading(ln):
                ctx.section = _section_after(ctx, normalize_line(ln).lower())
                if plan is not None:
                    ctx.roles = None        # a section heading ends the scope of the header above it
        i += 1
    return out


def parse_lab_text_ex(text: str, decimal_comma: bool = False) -> Tuple[List[ParsedRow], int]:
    """Plain report text -> (rows, number of result-like lines that could not be read)."""
    traced = parse_lab_text_traced(text, decimal_comma)
    return [t.row for t in traced.rows], traced.unread_count


def parse_lab_text(text: str, decimal_comma: bool = False) -> Tuple[List[ParsedRow], int]:
    """Plain report text -> (rows, number of result-like lines that could not be read)."""
    return parse_lab_text_ex(text, decimal_comma)


# ── canonical CSV lines (preprocessor's structured CSV path) ─────────────────

def build_canonical_line(name: str, value: Optional[float], prefix: str, unit: str,
                         low: Optional[float], high: Optional[float], *, strict_low: bool = False,
                         strict_high: bool = False, flag: Optional[str] = None, ref_unit: str = "",
                         text: str = "", sex_ranges: Optional[dict] = None) -> str:
    parts = [re.sub(r"\s+", " ", name).strip()]
    if value is not None:
        parts.append(f"{prefix}{fmt_num(value)}")
    unit = re.sub(r"\s+", "", unit or "")
    if unit and value is not None:
        parts.append(unit)
    if low is not None and high is not None:
        parts.append(f"{fmt_num(low)}~{fmt_num(high)}" if low < 0 else f"{fmt_num(low)}-{fmt_num(high)}")
    elif high is not None:
        parts.append(f"{'lt' if strict_high else 'le'}{fmt_num(high)}")
    elif low is not None:
        parts.append(f"{'gt' if strict_low else 'ge'}{fmt_num(low)}")
    if flag:
        parts.append(f"@flag={flag}")
    if ref_unit:
        parts.append("@refu=" + re.sub(r"\s+", "", ref_unit))
    if text:
        parts.append("@txt=" + re.sub(r"\s+", "_", text.strip()))
    if sex_ranges:
        enc = ";".join(f"{s}:{'' if lo is None else fmt_num(lo)}:{'' if hi is None else fmt_num(hi)}"
                       for s, (lo, hi) in sex_ranges.items())
        parts.append("@sx=" + enc)
    return " ".join(parts)


_CANON_RANGE = re.compile(
    r"^(?:(?P<lo>[+-]?\d+(?:\.\d+)?)[-~](?P<hi>\d+(?:\.\d+)?)|(?P<k>lt|le|gt|ge)(?P<n>\d+(?:\.\d+)?))$")
_CANON_VALUE = re.compile(r"^(?P<q><=|>=|<|>)?(?P<n>[+-]?\d+(?:\.\d+)?)$")


def parse_canonical_line(line: str) -> Optional[ParsedRow]:
    """Parse one `#structured-lab-csv v1` line (parsed right to left, so it
    is unambiguous even for names containing digits)."""
    toks = line.strip().split(" ")
    meta: Dict[str, str] = {}
    while toks and toks[-1].startswith("@") and "=" in toks[-1]:
        k, _, v = toks.pop().partition("=")
        meta[k[1:]] = v
    low = high = None
    strict_low = strict_high = False
    if toks:
        rm = _CANON_RANGE.match(toks[-1])
        if rm and len(toks) > 1:
            if rm.group("lo") is not None:
                low, high = float(rm.group("lo")), float(rm.group("hi"))
                if low > high:
                    low = high = None
            else:
                n = float(rm.group("n"))
                if rm.group("k") in ("lt", "le"):
                    high, strict_high = n, rm.group("k") == "lt"
                else:
                    low, strict_low = n, rm.group("k") == "gt"
            toks.pop()
    unit = ""
    value = None
    qualifier = None
    text_value = meta.get("txt", "").replace("_", " ") or None
    if toks and not _CANON_VALUE.match(toks[-1]) and len(toks) >= 3 and _CANON_VALUE.match(toks[-2]):
        unit = toks.pop()
    if toks and _CANON_VALUE.match(toks[-1]) and len(toks) >= 2:
        vm = _CANON_VALUE.match(toks.pop())
        value = float(vm.group("n"))
        qualifier = vm.group("q") or None
    elif text_value is None:
        return None
    name = " ".join(toks).strip()
    if not re.search(r"[A-Za-z]", name):
        return None
    sex_ranges = None
    if meta.get("sx"):
        sex_ranges = {}
        for item in meta["sx"].split(";"):
            s, lo_s, hi_s = (item.split(":") + ["", ""])[:3]
            sex_ranges[s] = (float(lo_s) if lo_s else None, float(hi_s) if hi_s else None)
    return ParsedRow(
        name=name, value=value, qualifier=qualifier, text_value=text_value, unit=unit or None,
        ref_low=low, ref_high=high, printed_flag=normalize_flag([meta["flag"]]) if meta.get("flag") else None,
        source="csv", line=line, ref_strict_low=strict_low, ref_strict_high=strict_high,
        ref_unit=meta.get("refu") or None, sex_ranges=sex_ranges,
    )


# ── whole-report entry points ─────────────────────────────────────────────────

STRUCTURED_LAB_MARKER = "#structured-lab-csv v1"
OTHER_ROWS_MARKER = "#other-rows"
WARN_PREFIX = "#warn "


_ROW_META_RE = re.compile(r"\s+@row=(\d+)\s*$")


def _split_row_meta(line: str) -> Tuple[str, Tuple[int, ...]]:
    m = _ROW_META_RE.search(line)
    if not m:
        return line, ()
    return line[:m.start()], (int(m.group(1)),)


def parse_structured_csv_traced(text: str) -> Optional[TracedParse]:
    """Structured CSV output of run_ocr -> TracedParse, or None if `text` is not that format.

    Line ids are the 1-based physical file lines named by ``@row=N`` meta (empty when the meta is absent)."""
    lines = (text or "").lstrip().splitlines()
    if not lines or lines[0].strip() != STRUCTURED_LAB_MARKER:
        return None
    out = TracedParse(structured=True)
    in_other = False
    for line in lines[1:]:
        s = line.strip()
        if not s:
            continue
        if s == OTHER_ROWS_MARKER:
            in_other = True
            continue
        if s.startswith(WARN_PREFIX):
            out.warnings.append(s[len(WARN_PREFIX):].strip())
            continue
        s, ids = _split_row_meta(s)
        if in_other:
            if _looks_like_result_line(s):
                out.unread_count += 1
                out.unread.append(UnreadLine(ids, s, 1))
            continue
        row = parse_canonical_line(s)
        if row is not None:
            out.rows.append(TracedRow(row, ids))
    return out


def parse_structured_csv(text: str) -> Optional[Tuple[List[ParsedRow], int, List[str]]]:
    """(rows, unread_numeric_lines, warnings) for run_ocr's structured CSV
    output, or None if `text` is not that format."""
    traced = parse_structured_csv_traced(text)
    if traced is None:
        return None
    return [t.row for t in traced.rows], traced.unread_count, traced.warnings


def parse_report_text_traced(text: str, layout: object = None) -> TracedParse:
    """Structured CSV text or plain report text -> TracedParse (rows with line ids, unread lines, warnings).

    ``layout`` (a ``DocumentLayout``) switches on the table model for PDF and image text (P3 section 4.2)."""
    structured = parse_structured_csv_traced(text)
    if structured is not None:
        return structured
    return parse_lab_text_traced(text, layout=layout)


def parse_report_text(text: str) -> Tuple[List[ParsedRow], int, List[str]]:
    """Structured CSV text or plain report text -> (rows, unread lines, warnings)."""
    traced = parse_report_text_traced(text)
    return [t.row for t in traced.rows], traced.unread_count, traced.warnings
