"""needs_review triggers (S2, plans/P2.md section 6.6).

``review_verdict`` turns one engine-scored row (the preliminary pass) plus its provenance into review codes and
plain-English reasons. A row needs review when ANY code fires; ``review_reason`` joins the texts in priority order.
Reason texts never contain codes. Invariants (tested): every unread line and every row whose preliminary flag is
UNKNOWN or CRITICAL_* needs review; a row without a code does not; the reason is non-empty iff review is needed.

The preliminary flag feeds ONLY these triggers and the internal ``prelim_flag`` column; it is never shown (S1).

NR-CRITICAL ("Looks critical — please verify") fires when the preliminary flag is CRITICAL_*, when a blood value lies
beyond a review-only Table C critical limit the engine may not have (``REVIEW_CRITICAL``, P2 review F2), or when one
reading of an ambiguous row would be critical (P2 review F7).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from app.services.lab_engine.analytes import REGISTRY, match_analyte
from app.services.lab_engine.evaluate import NON_BLOOD_SPECIMENS
from app.services.lab_engine.models import ScoredRow
from app.services.lab_engine.units import candidate_criticals, canonical_critical, plausible_candidates, resolve_unit

OCR_CONFIDENCE_THRESHOLD = 0.90          # FR-1.3
MARKED_PCT = 50.0                        # the engine's HIGH severity: more than 50 % beyond the bound

# Review-only critical limits (P2 review F2; S3). NR-MARKED (more than 50 % beyond the bound) misses criticals the
# engine has no registry limit for: haemoglobin 21.5 g/dL is +26 % above 17.0, haematocrit 62 % is +24 % above 50,
# pCO2 71 mmHg is +58 % but pCO2/pO2/bicarbonate have no engine limit at all. Any blood-specimen value beyond one of
# these limits needs review ("Looks critical — please verify") whatever the engine's own limits say. The engine is
# unchanged: its flag, alerts and headline after confirm still come from its registry only.
#
# Derivation: Table C of the eval (tools/eval/critical_table.py; Kost GJ, JAMA 1990;263:704-7, guard bands from
# later surveys, Dighe 2006 and CAP Q-Probes). A value is critical when it lies BELOW the lower guard band's lower
# edge or ABOVE the upper guard band's upper edge (Table C's ``critical_direction``), i.e. critical under every
# reasonable institutional policy; the band interiors are institution-dependent and left to the engine's own limits.
# Limits are strict (a value AT a limit is not critical), as in Table C. Each limit is in the ENGINE's canonical unit
# for that analyte (the unit of ``ScoredRow.value`` after the engine's conversion): counts are per uL, so Table C's
# 10^3/uL limits are x 1000. app/ never imports tools/; tests/test_review_critical_table.py asserts that this table
# equals Table C for every analyte both cover, so the two cannot drift.
# Haematocrit is not in Table C's critical list (Table C caps generated haematocrit at 22-57 % so that no corpus
# value is critical); its limits are Kost 1990's mean US institutional limits, < 18 % and > 61 %.
REVIEW_CRITICAL: dict[str, tuple[Optional[float], Optional[float]]] = {
    # key: (critical below, critical above), engine canonical unit
    "potassium": (2.5, 6.5),                  # mmol/L
    "sodium": (118.0, 160.0),                 # mmol/L
    "glucose_fasting": (40.0, 500.0),         # mg/dL ("any blood glucose" limits)
    "glucose_pp": (40.0, 500.0),
    "glucose_random": (40.0, 500.0),
    "glucose_unspecified": (40.0, 500.0),
    "calcium": (6.0, 13.5),                   # mg/dL
    "ionized_calcium": (0.75, 1.65),          # mmol/L
    "magnesium": (0.9, 5.0),                  # mg/dL
    "phosphorus": (0.9, None),                # mg/dL (no high critical)
    "hemoglobin": (6.0, 21.0),                # g/dL
    "hematocrit": (18.0, 61.0),               # % (Kost 1990 means; not in Table C, see above)
    "wbc": (1000.0, 50000.0),                 # /uL (Table C 1.0 and 50 x10^3/uL)
    "neutrophils_abs": (500.0, None),         # /uL (Table C 0.5 x10^3/uL)
    "platelets": (20000.0, 1000000.0),        # /uL (Table C 20 and 1000 x10^3/uL)
    "inr": (None, 5.0),
    "blood_ph": (7.15, 7.65),
    "pco2": (15.0, 70.0),                     # mmHg
    "po2": (40.0, None),                      # mmHg (no high critical)
    "bicarbonate": (10.0, 45.0),              # mmol/L
    "creatinine": (None, 10.0),               # mg/dL
    "hs_troponin_t": (None, 100.0),           # ng/L
    "troponin_i": (None, 0.5),                # ng/mL
}
CRITICAL_REASON = "Looks critical — please verify"

PRIORITY = (
    "NR-CRITICAL", "NR-UNREAD", "NR-MULTI", "NR-UNIT", "NR-RANGE10", "NR-MARKED", "NR-FLAG", "NR-OCR",
    "NR-SPECIMEN", "NR-UNKNOWN-TEST", "NR-NORANGE", "NR-RANGE-PART", "NR-COLUMN", "NR-REASSEMBLED", "NR-INVALID",
    "NR-QUAL", "NR-TITRE", "NR-NOLOCATE", "NR-WARNING", "NR-UNKNOWN",
)

_NUMERIC_TYPES = ("numeric", "qualified", "unit_mismatch")


@dataclass
class RowContext:
    """What the extractor knows about a row besides the engine's verdict."""

    origin: str = "text"                       # text | ocr | column | csv | manual
    ocr_min_conf: Optional[float] = None       # minimum token confidence of an OCR-read row
    line_count: int = 1                        # physical lines the row was built from
    located: bool = True                       # source_bbox found
    warnings: Sequence[str] = field(default_factory=tuple)   # engine warnings attributed to this row
    column_agrees: Optional[bool] = None       # cross-check with the column reading: True / False / None (none made)
    column_doubt: bool = False                 # a cell straddled two columns


@dataclass
class ReviewVerdict:
    codes: list[str]
    reasons: list[str]

    @property
    def needs_review(self) -> bool:
        return bool(self.codes)

    @property
    def reason(self) -> Optional[str]:
        return "; ".join(self.reasons) if self.reasons else None


def _critical_limit_in(analyte_key: Optional[str], direction: str) -> bool:
    a = REGISTRY.get(analyte_key) if analyte_key else None
    return bool(a and any(c.direction == direction for c in a.criticals))


def requires_unit(analyte_key: Optional[str]) -> bool:
    """A registry analyte whose result has a unit (not pH, specific gravity, INR, ratios, indices). The same
    predicate decides NR-UNIT here and UNIT_REQUIRED in ``rows.acceptance_errors`` (S6)."""
    a = REGISTRY.get(analyte_key) if analyte_key else None
    return bool(a and (a.unit or "").strip() and not a.generic)


def unread_verdict() -> ReviewVerdict:
    return ReviewVerdict(["NR-UNREAD"], ["Line could not be read — add it as a result or dismiss it"])


def beyond_review_critical(analyte_key: Optional[str], value: Optional[float],
                           qualifier: Optional[str] = None) -> Optional[str]:
    """'below' or 'above' when ``value`` (in the engine's canonical unit for ``analyte_key``) lies beyond a review-only
    critical limit (``REVIEW_CRITICAL``), else None. A qualifier is read as the engine reads it for its own limits:
    "<x" is surely below a limit only when x <= the limit, ">x" surely above only when x >= it."""
    limits = REVIEW_CRITICAL.get(analyte_key or "")
    if limits is None or value is None:
        return None
    below, above = limits
    if below is not None and qualifier not in (">", ">="):
        if value <= below if qualifier == "<" else value < below:
            return "below"
    if above is not None and qualifier not in ("<", "<="):
        if value >= above if qualifier == ">" else value > above:
            return "above"
    return None


def _blood(r: ScoredRow) -> bool:
    """S5: blood criticals never apply to urine, CSF, fluid or other specimens (an unknown specimen may be blood)."""
    return (r.parsed.specimen or "") not in NON_BLOOD_SPECIMENS


def _review_critical(r: ScoredRow) -> bool:
    """A numeric blood row whose value is beyond a review-only critical limit (F2). Only values the engine expressed
    in its canonical unit qualify: a ``unit_mismatch`` value is in an unconvertible unit (NR-UNIT covers it, S6)."""
    return (r.value_type in ("numeric", "qualified") and r.value is not None and _blood(r)
            and beyond_review_critical(r.analyte_key, r.value, r.qualifier) is not None)


def _ambiguous_critical(r: ScoredRow) -> bool:
    """An ambiguous row one reading of which would be critical (F7): one of several candidate values on the line, or
    a bare "pH" read as a blood pH. The candidates are converted exactly as the engine converts them for its own
    "would be CRITICAL" warning; each is judged by the engine's limits and by ``REVIEW_CRITICAL``."""
    p = r.parsed
    if not _blood(r):
        return False
    if p.candidates:
        analyte = REGISTRY.get(r.analyte_key) if r.analyte_key else None
        if analyte is None or analyte.generic:
            return False
        values = []
        for cand in p.candidates:
            res = resolve_unit(analyte, p.unit, cand, p.ref_low, p.ref_high)
            if res.ok:
                values.append(res.fn(cand) if res.fn else cand)
    elif r.value_type == "ambiguous" and r.value is not None and getattr(match_analyte(p.name), "key", None) == "ph_unspecified":
        analyte, values = REGISTRY["blood_ph"], [r.value]
    else:
        return False
    return any(canonical_critical(analyte, v) is not None or beyond_review_critical(analyte.key, v) is not None
               for v in values)


def _unit_candidate_critical(r: ScoredRow) -> bool:
    """A numeric blood row printed WITHOUT a unit that the engine could not place (UNKNOWN, unit_mismatch) but that
    would be a critical value in some unit the analyte is printed in (P3 T10, S3/S6): the critical must reach a
    clinician even though the engine, rightly, assumed no unit. Hemoglobin 6.1 is critical as g/dL (< 7.0) and 9.8 g/dL
    (not critical) as mmol/L."""
    p = r.parsed
    if r.value_type != "unit_mismatch" or (p.unit or "").strip() or p.value is None or not _blood(r):
        return False
    analyte = REGISTRY.get(r.analyte_key) if r.analyte_key else None
    if analyte is None or analyte.generic:
        return False
    return bool(candidate_criticals(analyte, p.value)) or any(
        beyond_review_critical(analyte.key, cv, p.qualifier) is not None
        for _label, _fn, cv in plausible_candidates(analyte, p.value))


def review_verdict(r: ScoredRow, ctx: Optional[RowContext] = None) -> ReviewVerdict:
    ctx = ctx or RowContext()
    p = r.parsed
    found: dict[str, str] = {}
    numeric = r.value_type in _NUMERIC_TYPES and r.value is not None

    if r.flag.startswith("CRITICAL") or _review_critical(r) or _ambiguous_critical(r) or _unit_candidate_critical(r):
        found["NR-CRITICAL"] = CRITICAL_REASON

    if p.candidates or p.ambiguity or r.value_type == "ambiguous":
        n = len(p.candidates or [])
        if n == 2:
            found["NR-MULTI"] = f"Two values on this line ({n} candidates)"
        elif n == 0 and p.ambiguity and p.value is not None:
            # a value read from a result column the table header did not identify for certain (FR-2.10, P3 T08)
            found["NR-MULTI"] = "Result column unclear — check this is the current value"
        else:
            found["NR-MULTI"] = "Several numbers on this line — which is the result?"

    if numeric:
        unit_blank = not (p.unit or "").strip()
        if unit_blank and requires_unit(r.analyte_key):
            found["NR-UNIT"] = "Unit not printed"
        elif r.value_type == "unit_mismatch" or "not convertible" in (r.note or ""):
            found["NR-UNIT"] = "Unit not recognised"

        lo, hi = r.ref_low, r.ref_high
        if r.range_source != "none":
            v = r.value
            if (lo is not None and lo > 0 and v < 0.1 * lo) or (hi is not None and hi > 0 and v > 10 * hi):
                found["NR-RANGE10"] = "Value far outside the usual range — check the decimal point and unit"

    if r.flag in ("HIGH", "LOW") and r.severity == "HIGH":
        direction = "above" if r.flag == "HIGH" else "below"
        if not _critical_limit_in(r.analyte_key, direction):
            found["NR-MARKED"] = "Markedly abnormal — please verify"

    if p.printed_flag and r.discrepancy:
        found["NR-FLAG"] = "Printed flag disagrees with the range"

    if ctx.origin == "ocr" and ctx.ocr_min_conf is not None and ctx.ocr_min_conf < OCR_CONFIDENCE_THRESHOLD:
        found["NR-OCR"] = "Hard to read on the scan — check it against the page"

    if p.specimen == "unknown":
        found["NR-SPECIMEN"] = "Specimen unclear — choose blood, urine, CSF or other"

    if r.analyte_key is None:
        found["NR-UNKNOWN-TEST"] = "Test not recognised"

    if r.range_part:
        # the report printed ranges for other sexes / ages only (P3 T11, S4): never the registry's range in their place
        found["NR-RANGE-PART"] = "Printed range for this patient's sex or age not found — check the report"
    elif r.flag == "UNKNOWN" and r.range_source == "none" and r.value_type != "invalid":
        text = "No reference range for this patient"
        if any("not provided" in w for w in ctx.warnings):
            text += " — it depends on sex/age, which was not given"
        found["NR-NORANGE"] = text

    if ctx.origin == "column":
        found["NR-COLUMN"] = "Read from table columns — check the row"
    elif ctx.column_agrees is False or ctx.column_doubt:
        found["NR-COLUMN"] = "Table columns read differently — check the row"
    if ctx.line_count >= 2:
        # any origin (FR-1.3): an OCR row is rebuilt from separate line groups exactly as a native one is from cells
        found["NR-REASSEMBLED"] = "Rebuilt from separate cells — check the values belong together"

    if r.value_type == "invalid":
        found["NR-INVALID"] = "Value is not possible — check it"
    if r.value_type == "qualitative" and r.flag == "UNKNOWN":
        found["NR-QUAL"] = "Result word not understood"
    if r.value_type == "titre" and r.flag == "UNKNOWN":
        found["NR-TITRE"] = "Titre without a printed cut-off — check it against the report"

    if ctx.origin not in ("csv", "manual") and not ctx.located:
        found["NR-NOLOCATE"] = "Could not find this on the page — check the source"

    explained = {"NR-INVALID", "NR-NORANGE", "NR-RANGE-PART", "NR-MULTI", "NR-QUAL", "NR-TITRE", "NR-CRITICAL", "NR-FLAG", "NR-UNIT"} & set(found)
    warns = [w for w in [*p.warnings, *ctx.warnings] if w]
    if warns and not explained:
        text = warns[0].split(":", 1)[1].strip() if ":" in warns[0] else warns[0]
        found["NR-WARNING"] = text[:300]

    if r.flag == "UNKNOWN" and not found:
        found["NR-UNKNOWN"] = "Not assessed — check the row"

    codes = [c for c in PRIORITY if c in found]
    return ReviewVerdict(codes, [found[c] for c in codes])


def compute_confidence(origin: str, *, line_count: int = 1, min_token_conf: Optional[float] = None) -> float:
    """Reading confidence of a row (FR-7.1, plans/P2.md section 6.4)."""
    if origin in ("csv", "manual"):
        return 1.0
    if origin == "column":
        return 0.85 if min_token_conf is None else float(min_token_conf)
    if origin == "ocr":
        return float(min_token_conf) if min_token_conf is not None else 0.5
    return 1.0 if line_count < 2 else 0.85
