"""Specimen words of a section heading (S5, plans/P3.md 4.6.2): pure text rules shared by the reader and the review
layer. ``serum`` means any blood specimen (P1 decision). A heading that contains a non-blood word wins over a blood
word ("URINE SPOT ELECTROLYTES" is urine)."""
from __future__ import annotations

import re
from typing import Optional

# Order matters when a heading holds several non-blood words: csf, then body fluids, then urine, then other.
NON_BLOOD = (
    ("csf", re.compile(r"\bcsf\b|cerebrospinal|cerebro-spinal", re.I)),
    ("fluid", re.compile(r"\bfluids?\b|pleural|ascitic|peritoneal|synovial|pericardial", re.I)),
    ("urine", re.compile(r"\burine\b|\burinary\b|urinalysis|\b24[\s-]*(?:hr|hrs|hour|hours)\b", re.I)),
    ("other", re.compile(r"\bstool\b|\bsemen\b|\bsputum\b|\bswabs?\b", re.I)),
)
BLOOD = re.compile(
    r"haematolog|hematolog|biochem|chemistry|\bserum\b|\bplasma\b|\bblood\b|\bcbc\b|haemogram|hemogram|\blipid|"
    r"thyroid|\bliver\b|\blft\b|kidney|renal|\bkft\b|\brft\b|electrolyte|serolog|coagulation|hormone|"
    r"blood gas|\babg\b|diabet|cardiac|\biron\b|vitamin|\bgas\b",
    re.I)


def specimen_from_section(section: str) -> Optional[str]:
    """Specimen named by a section heading, or None when the heading names none."""
    text = section or ""
    for specimen, pattern in NON_BLOOD:
        if pattern.search(text):
            return specimen
    if BLOOD.search(text):
        return "serum"
    return None
