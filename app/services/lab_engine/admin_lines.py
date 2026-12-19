"""Non-result line classifier for the P3 engine (plans/P3.md section 4.4, FR-2.7, FR-2.11).

``classify_admin_line(text, region=...)`` names the kind of an administrative line (phone, toll-free, turnaround
time, page number, accreditation, address, contact, signature, demographic label, index value) or returns None.
It answers only with POSITIVE evidence of the kind and never for a line that carries a registry analyte name or
synonym: a missed footer is one more line for the clinician to look at, a result misread as a footer would be an
omission. Administrative lines are neither rows nor unread lines and end a table's scope.
"""
from __future__ import annotations

import re
from typing import Optional

KINDS = ("phone", "tollfree", "tat", "page", "accreditation", "address", "contact", "signature", "demographic",
         "index")

_DIGITS = re.compile(r"\d")
_PHONE_LABEL = re.compile(
    r"(?i)\b(?:tel(?:ephone)?|phone|ph|mobile|mob|cell|fax|helpline|contact|call(?:\s+us)?)\b\.?\s*(?:no\.?|number|#)?"
    r"\s*[:.\-]?\s*(?P<num>\+?\(?\d[\d\s()\-]{5,})(?!\.\d)")
_TOLLFREE = re.compile(r"(?i)toll[\s-]*free|\b1[\s-]?800[\s-]?\d{2,}")
_TAT = re.compile(r"(?i)\bturn[\s-]*around\b|\bTAT\b|\breports?\s+(?:within|in|ready|available|will)\b|\bworking\s+days?\b"
                  r"|\bready\s+(?:in|within)\b")
_PAGE = re.compile(r"(?i)^\s*(?:page|pg)\.?\s*\d+\s*(?:of|/)\s*\d+\s*$|^\s*\d+\s*/\s*\d+\s*$|^\s*-+\s*page\s*\d+\s*-+\s*$")
_ACCRED = re.compile(r"(?i)\baccredit\w*|\bcert(?:ificate|\.)?\s*(?:no|number|#)\b|\blicen[sc]e\w*\s*(?:no|number|#)?"
                     r"|\bNABL\b|\bISO\s*\d{4,5}\b|\bregistration\s*(?:no|number|#)\b|\breg\.?\s*no\b")
_ADDRESS_WORDS = re.compile(
    r"(?i)\b(?:road|rd|street|st|lane|ln|nagar|avenue|ave|marg|colony|sector|block|plot|floor|building|bldg|tower|"
    r"park|circle|chowk|cross|main|highway|hwy|suite|ste|boulevard|blvd|drive|dr|plaza|complex|opp|near|behind|"
    r"path|way|terrace|row|court|square|close|crescent|grove|place|walk|trail|gardens|mews|hill|heights|"
    r"nagar|vihar|enclave|apartments?)\b\.?")
_PIN_LABEL = re.compile(r"(?i)\b(?:pin(?:code)?|zip(?:\s*code)?|post\s*code|postal\s*code)\b\s*[:\-]?\s*\d")
_PIN_END = re.compile(r"(?<![\d.])\d{5,6}\s*$|\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\s*$")
_STATE_ZIP = re.compile(r",\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\s*$")
_STATE_ZIP_ANY = re.compile(r",\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?")
_US_CITY = re.compile(r"^[A-Za-z .'-]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?$")
_EMAIL = re.compile(r"\S+@\S+\.\S+")
_URL = re.compile(r"(?i)\bwww\.\S+|https?://\S+|\b\S+\.(?:com|org|net|in|co\.uk)\b")
_SIGNATURE = re.compile(
    r"(?i)\bpathologist\b|\b(?:verified|authori[sz]ed|checked|approved|reported|signed)\s+by\b|\bsignature\b"
    r"|\bend\s+of\s+(?:the\s+)?report\b|\bauthori[sz]ed\s+signator\w*|\btechnologist\b|\bconsultant\b|^\s*dr\.?\s+\w+"
    r"|\bM\.?D\.?\b.*\bpatholog")
_DEMOGRAPHIC = re.compile(
    r"(?i)^\s*(?:ward(?:\s*/\s*bed)?|bed|patient(?:\s*(?:name|id|no\.?))?|name|age(?:\s*/\s*(?:sex|gender))?|sex(?:\s*/\s*age)?|gender|"
    r"uhid|mrn|lab\s*(?:no|id|number)|sample\s*(?:id|no|number|collected|received)|sid|collected(?:\s*(?:on|at|date))?|"
    r"reported(?:\s*(?:on|at|date))?|received(?:\s*(?:on|at|date))?|referred\s*by|ref(?:\.|erred)?\s*(?:by|doctor)|"
    r"registered(?:\s*(?:on|at))?|printed(?:\s*(?:on|at))?|dob|date\s*of\s*birth|barcode|accession(?:\s*no)?|"
    r"visit\s*(?:id|no|date)|bill\s*(?:no|date)|invoice\s*(?:no|date)|report\s*(?:id|no|date|status)|"
    r"order\s*(?:id|no|date))\b\s*[:/\-]")
_INDEX = re.compile(r"(?i)^\s*(?:s\s*/\s*co|cut[\s-]*off\s*index|coi)\b")
_UNITISH = re.compile(r"(?i)\b(?:mg|g|ng|pg|ug|µg|iu|u|mmol|mol|meq|mm|ml|dl|l|fl|%|cells?|hpf|lpf|cumm|mmhg)\s*/")


def names_analyte(text: str) -> bool:
    """Does any 1-4 word window of the line name a registry analyte?"""
    return _has_analyte(text)


def _has_analyte(text: str, ignore: tuple[str, ...] = ()) -> bool:
    """Does any 1-4 word window of the line name a registry analyte (so the line may be a result)?"""
    from .analytes import match_analyte

    words = re.findall(r"[A-Za-z][A-Za-z0-9+\-']*", text)
    n = len(words)
    for size in (1, 2, 3, 4):
        for i in range(0, n - size + 1):
            gram = words[i:i + size]
            if size == 1 and gram[0].lower() in ignore:
                continue
            if match_analyte(" ".join(gram)) is not None:
                return True
    return False


def classify_admin_line(text: str, *, region: str = "body") -> Optional[str]:
    """The kind of administrative line ``text`` is, or None. ``region`` is "top", "body" or "bottom" (where on
    the page the line sits); a bare "1/2" counts as a page number only at the top or bottom."""
    t = " ".join((text or "").split())
    if not t:
        return None
    # page numbers carry no analyte by construction
    if _PAGE.match(t) and (region != "body" or re.search(r"(?i)page|pg", t)):
        return "page"
    if _INDEX.match(t):
        return "index"
    phone = _PHONE_LABEL.search(t)
    phone_digits = len(_DIGITS.findall(phone.group("num"))) if phone else 0
    if phone and phone_digits >= 7:
        # "Ph" is also pH: only a long number after the label makes it a telephone number
        if not _has_analyte(t, ignore=("ph", "tel", "call", "contact", "mobile", "cell", "phone", "fax")):
            return "tollfree" if _TOLLFREE.search(t) else "phone"
    if _STATE_ZIP.search(t):
        return "address"                       # "Springfield, CA 69261": a state code is not calcium
    # a state code and ZIP inside a longer line ("..., Riverton, CA 56186 | info@lab.example.org") is not calcium either
    if _has_analyte(_STATE_ZIP_ANY.sub(" ", t)):
        return None
    if _TOLLFREE.search(t):
        return "tollfree"
    if _TAT.search(t):
        return "tat"
    if _ACCRED.search(t):
        return "accreditation"
    if _EMAIL.search(t) or _URL.search(t):
        return "contact"
    if _DEMOGRAPHIC.match(t):
        return "demographic"
    if _SIGNATURE.search(t):
        return "signature"
    if _PIN_LABEL.search(t):
        return "address"
    if not _UNITISH.search(t):
        has_num = bool(re.search(r"\d", t))
        if _ADDRESS_WORDS.search(t) and has_num and (_PIN_END.search(t) or re.match(r"^\s*\d{1,4}\b", t)):
            return "address"
        # a city line: words then a 5-6 digit PIN, nothing else
        if _PIN_END.search(t) and re.fullmatch(r"[A-Za-z .,'&-]+[\s,]+\d{5,6}", t):
            return "address"
        if _US_CITY.match(t):
            return "address"
    return None


def classify_admin_cells(cells: list[str], *, region: str = "body") -> Optional[str]:
    """A printed line made of cells (a letterhead and a patient label side by side): it is administrative when at
    least one cell is and every other cell is administrative too or carries no digit and no analyte name."""
    if len(cells) < 2:
        return None
    kinds = [classify_admin_line(c, region=region) for c in cells]
    first = next((k for k in kinds if k), None)
    if first is None:
        return None
    for c, k in zip(cells, kinds):
        if k is None and (re.search(r"\d", c) or _has_analyte(c)):
            return None
    return first
