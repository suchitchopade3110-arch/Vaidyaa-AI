"""Shared fixture kit for the P3 Appendix A reproductions (plans/P3.md section 3).

Not a test module. Reports are drawn with reportlab at explicit x positions (so a column sits where the reproduction
says it sits), read with the product's own ``extract_report`` (OCR stubbed, so a native page keeps its text layer),
and scored with ``score_confirmed_rows`` the way Confirm would. Names, numbers and ranges are fictional or generic.

``p3_xfail`` marks a reproduction that must fail until the named task lands: ``strict=True`` (an early pass fails
the suite, so nothing passes by accident) and ``raises=AssertionError`` (a fixture or API mistake never hides behind
an expected failure; the fixture sanity checks use ``pytest.fail``, which an xfail does not swallow).
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

import pytest

# imported now, while ``tools`` is still this repository's package: PaddleOCR puts its own ``tools`` package first on
# sys.path the first time a test runs real OCR, after which ``tools.eval`` can no longer be imported in a run that
# did not import it at collection time
import tools.eval.adapters.base  # noqa: E402,F401

A4 = (595.0, 842.0)
A4_LANDSCAPE = (842.0, 595.0)
LETTER = (612.0, 792.0)

Cell = tuple[float, str]
Line = tuple[float, Sequence[Cell]]


def p3_xfail(task: str, why: str):
    """``xfail(strict=True)`` until ``task`` (plans/P3.md section 8) lands."""
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"P3 {task}: {why}")


# ---------------------------------------------------------------- drawing

def grid(xs: Sequence[float], rows: Iterable[Sequence[str]], y0: float = 110.0, pitch: float = 16.0) -> list[Line]:
    """Lines for a table: row ``i`` has its cells at ``xs`` (empty cells are not drawn), ``y0`` from the page top."""
    out: list[Line] = []
    for i, row in enumerate(rows):
        out.append((y0 + i * pitch, [(x, c) for x, c in zip(xs, row) if c]))
    return out


def text_line(y: float, text: str, x: float = 40.0) -> Line:
    return (y, [(x, text)])


def write_pdf(path: pathlib.Path, pages: Sequence[Sequence[Line]], size: tuple[float, float] = A4,
              font: str = "Helvetica", font_size: float = 9.0) -> str:
    """One PDF page per entry of ``pages``; every line is ``(y_from_top, [(x, text), ...])``."""
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=size, invariant=1)
    for lines in pages:
        c.setFont(font, font_size)
        for y, cells in lines:
            for x, text in cells:
                c.drawString(x, size[1] - y, text)
        c.showPage()
    c.save()
    check_pdf_words(str(path), [t for lines in pages for _, cells in lines for _, t in cells])
    return str(path)


def check_pdf_words(path: str, texts: Iterable[str]) -> None:
    """Fixture sanity: every drawn string is in the PDF's own text layer (a mistake here is ``pytest.fail``, never
    an expected failure)."""
    import fitz

    with fitz.open(path) as doc:
        have = " ".join(p.get_text() for p in doc).split()
    joined = " ".join(have)
    for t in texts:
        for word in t.split():
            if word not in joined:
                pytest.fail(f"fixture sanity: {word!r} is not in the PDF text layer")


# ---------------------------------------------------------------- reading and scoring

@dataclass
class Read:
    out: Any
    sex: Optional[str]
    age: Optional[int]
    rows: list[Any] = field(default_factory=list)
    unread: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rows = [r for r in self.out.rows if r.kind == "row"]
        self.unread = [r for r in self.out.rows if r.kind == "unread_line"]

    def named(self, *needles: str) -> list[Any]:
        """Rows whose printed name contains every needle (case-insensitive)."""
        ns = [n.lower() for n in needles]
        return [r for r in self.rows if all(n in (r.name_raw or "").lower() for n in ns)]

    def one(self, *needles: str) -> Any:
        found = self.named(*needles)
        assert len(found) == 1, f"expected one row named {needles}, got {[r.name_raw for r in self.rows]}"
        return found[0]

    def codes(self, row: Any) -> set[str]:
        return set(row.review_codes or [])

    def source_texts(self) -> str:
        return " | ".join((r.source_text or "") for r in self.out.rows)

    def unread_text(self) -> str:
        return " | ".join((r.source_text or "") for r in self.unread)

    def headline(self, rows: Optional[Sequence[Any]] = None) -> str:
        from app.services.review import scoring
        from tools.eval.adapters.base import headline_from_label

        shown = scoring.accept_as_shown(list(self.out.rows) if rows is None else rows)
        scored = scoring.score_confirmed_rows(shown, sex=self.sex, age=self.age, unread_line_count=len(self.unread))
        return headline_from_label(getattr(scored.response, "risk_label", None))

    def response_text(self) -> str:
        from app.services.review import scoring

        shown = scoring.accept_as_shown(self.out.rows)
        scored = scoring.score_confirmed_rows(shown, sex=self.sex, age=self.age, unread_line_count=len(self.unread))
        return json.dumps(scored.response.model_dump(), default=str).lower()

    def ready(self) -> bool:
        """M6 "ready to confirm": rows, none flagged, no unread line, no report-level warning, headline normal."""
        return (bool(self.rows) and not any(r.needs_review for r in self.rows) and not self.unread
                and not self.out.warnings and not self.out.review_all and self.headline() == "normal")


def read(path: str, sex: Optional[str] = None, age: Optional[int] = None) -> Read:
    from app.services.review.extract import extract_report

    out = extract_report(str(path), "lab", sex, age)
    if out.status != "ok":
        pytest.fail(f"fixture sanity: extraction failed ({out.error_code})")
    return Read(out, sex, age)


def score_rows(rows: Sequence[Any], sex: Optional[str], age: Optional[int]) -> Any:
    """The scorer's output for confirmed rows (the product function Confirm calls)."""
    from app.services.review import scoring

    return scoring.score_confirmed_rows(list(rows), sex=sex, age=age)


def flags_of(scored: Any) -> list[str]:
    return [str(f) for f in scored.row_flags]


def confirmed_flag(rd: Read, row: Any, **edit: Any) -> str:
    """The scorer's flag for ``row`` after the clinician's field edits (``rows.apply_row_edit``, the PATCH path)."""
    from app.services.review import rows as rows_mod
    from app.services.review.scoring import ConfirmedRow

    parsed = rows_mod.apply_row_edit(rows_mod.deserialize_parsed(row.parsed_payload), **edit)
    confirmed = ConfirmedRow(parsed=parsed, review_status="edited", origin="edited", specimen=parsed.specimen)
    return flags_of(score_rows([confirmed], rd.sex, rd.age))[0]
