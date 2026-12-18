"""Layout capture for provenance (E7, plans/P2.md section 6.2-6.3).

Pure data structures and geometry helpers; no OCR, no database, no imports from the lab engine.

- ``LayoutToken`` / ``LayoutLine`` / ``PageLayout``: what a page looked like, in displayed-page space
  (PDF points, top-left origin, rotation applied) or, for images, pixels of the EXIF-transposed image.
- ``align_native_lines``: pairs the non-empty lines of a native page's text with the word-box lines.
- ``build_visual_lines``: groups word or OCR boxes into visual (printed) lines with cells (plans/P3.md 4.1).
- ``DocumentLayout``: the physical (non-empty, stripped) lines of the whole report text, numbered from 0 in
  document order, each with its page and its ``LayoutLine`` when one could be found. The tokenizer's traced
  parse reports which physical line ids a row came from; ``DocumentLayout`` turns ids into page, bbox, source
  text and reading confidence.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

BBox = tuple[float, float, float, float]


@dataclass(frozen=True)
class LayoutToken:
    text: str
    bbox: BBox
    conf: float = 1.0


@dataclass
class LayoutLine:
    text: str
    bbox: BBox
    tokens: list[LayoutToken] = field(default_factory=list)

    @property
    def min_conf(self) -> float:
        return min((t.conf for t in self.tokens), default=1.0)


@dataclass
class PageLayout:
    n: int                       # 1-based
    width: float
    height: float
    unit: str                    # "pt" (PDF) | "px" (image)
    method: str                  # "text" | "ocr"
    rotation: int = 0
    lines: list[LayoutLine] = field(default_factory=list)

    def meta(self) -> dict[str, Any]:
        return {"n": self.n, "width": self.width, "height": self.height, "unit": self.unit,
                "method": self.method, "rotation": self.rotation}


@dataclass
class VisualCell:
    """A run of words on one printed line with no column gap between them."""

    text: str
    bbox: BBox
    conf: float = 1.0
    tokens: list[LayoutToken] = field(default_factory=list)


@dataclass
class VisualLine(LayoutLine):
    """A printed line: its cells in x order. ``text`` joins the cells with three spaces (the column break the
    tokenizer knows). ``source_idx`` are the indexes of the input tokens (for OCR callers that need the boxes)."""

    id: int = 0
    page: int = 0
    cells: list[VisualCell] = field(default_factory=list)
    skew_deg: float = 0.0
    source_idx: tuple[int, ...] = ()

    def mapped(self, fn: Any) -> "VisualLine":
        """The same line with every box passed through ``fn(bbox) -> bbox`` (a scale or a page rotation)."""
        toks = [LayoutToken(t.text, fn(t.bbox), t.conf) for t in self.tokens]
        cells = [VisualCell(c.text, fn(c.bbox), c.conf, [LayoutToken(t.text, fn(t.bbox), t.conf) for t in c.tokens])
                 for c in self.cells]
        return VisualLine(text=self.text, bbox=fn(self.bbox), tokens=toks, id=self.id, page=self.page, cells=cells,
                          skew_deg=self.skew_deg, source_idx=self.source_idx)

    def scaled(self, s: float) -> "VisualLine":
        return self.mapped(lambda b: (b[0] * s, b[1] * s, b[2] * s, b[3] * s))


@dataclass
class PhysicalLine:
    id: int
    page: Optional[int]
    text: str
    line: Optional[LayoutLine] = None


@dataclass
class RowGeometry:
    page: Optional[int]
    bbox: Optional[BBox]
    source_text: str
    confidence: Optional[float]      # minimum token confidence over the located lines; None if none located


def union_bbox(boxes: Iterable[Sequence[float]]) -> Optional[BBox]:
    xs0: list[float] = []
    ys0: list[float] = []
    xs1: list[float] = []
    ys1: list[float] = []
    for b in boxes:
        xs0.append(float(b[0]))
        ys0.append(float(b[1]))
        xs1.append(float(b[2]))
        ys1.append(float(b[3]))
    if not xs0:
        return None
    return (min(xs0), min(ys0), max(xs1), max(ys1))


def quad_to_bbox(quad: Sequence[Sequence[float]], scale: float = 1.0) -> BBox:
    """A 4-point OCR polygon -> axis-aligned [x0, y0, x1, y1], multiplied by ``scale``."""
    xs = [float(p[0]) for p in quad]
    ys = [float(p[1]) for p in quad]
    return (min(xs) * scale, min(ys) * scale, max(xs) * scale, max(ys) * scale)


_SUPERSCRIPT = str.maketrans("0123456789", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079")
_POW10_BASE = re.compile(r"(?:^|[x\u00d7X*])10$")
MAX_SKEW_DEG = 15.0


def estimate_skew_deg(quads: Sequence[Sequence[Sequence[float]]], min_boxes: int = 8) -> float:
    """Page skew in degrees (positive: the text runs downward to the right) from the top edges of 4-point OCR
    polygons: the median over boxes of at least 3 characters-wide proportions (width > 2 x height). 0 when fewer
    than ``min_boxes`` qualify or the estimate is below 0.3 degrees; clamped to +-15 degrees."""
    angles: list[float] = []
    for q in quads:
        try:
            (x0, y0), (x1, y1) = q[0], q[1]
            h = abs(float(q[3][1]) - float(y0))
        except (IndexError, TypeError, ValueError):
            continue
        dx, dy = float(x1) - float(x0), float(y1) - float(y0)
        if dx > 0 and dx > 2.0 * max(h, 1e-6):
            angles.append(math.degrees(math.atan2(dy, dx)))
    if len(angles) < min_boxes:
        return 0.0
    angles.sort()
    med = angles[len(angles) // 2] if len(angles) % 2 else (angles[len(angles) // 2 - 1] + angles[len(angles) // 2]) / 2
    if abs(med) < 0.3:
        return 0.0
    return max(-MAX_SKEW_DEG, min(MAX_SKEW_DEG, med))


def build_visual_lines(tokens: Sequence[tuple[str, Sequence[float], float]], *, page: int = 1, unit: str = "pt",
                       skew_deg: float = 0.0, cell_gap: float = 1.0,
                       attach_superscripts: bool = False) -> list[VisualLine]:
    """Group ``(text, bbox, conf)`` tokens into visual lines (plans/P3.md 4.1).

    1. ``h`` is the median token height (tokens of 2+ characters when there are any);
    2. token centres are de-rotated by ``-skew_deg`` (OCR pages), so a tilted row stays one row;
    3. a token joins the current line when its de-rotated y-centre is within ``0.5 h`` of the line's running mean
       and it overlaps the line's y-band by at least 40 % of its own height;
    4. tokens of a line are ordered by x; a gap wider than ``cell_gap x h`` starts a new cell; the line text joins
       cells by three spaces and words inside a cell by one;
    5. every bbox stays in the input frame (AC-1.6), whatever frame was used for grouping.

    ``attach_superscripts`` (native pages) merges a raised short digit run after "10" ("x10" + "3") into the
    token it belongs to as a superscript character."""
    items: list[dict[str, Any]] = []
    for i, (text, bbox, conf) in enumerate(tokens):
        t = str(text).strip()
        if not t or not bbox:
            continue
        b = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        items.append({"text": t, "bbox": b, "conf": float(conf), "idx": [i]})
    if not items:
        return []

    ang = math.radians(skew_deg)
    cos_a, sin_a = math.cos(ang), math.sin(ang)

    def derot(x: float, y: float) -> tuple[float, float]:
        return x * cos_a + y * sin_a, -x * sin_a + y * cos_a

    def height_of(it: dict[str, Any]) -> float:
        return max(it["bbox"][3] - it["bbox"][1], 0.0)

    heights = sorted(height_of(i) for i in items if len(i["text"]) >= 2 and height_of(i) > 0)
    if not heights:
        heights = sorted(height_of(i) for i in items if height_of(i) > 0) or [10.0]
    h = heights[len(heights) // 2]

    if attach_superscripts:
        items = _attach_superscripts(items, h)

    for it in items:
        x0, y0, x1, y1 = it["bbox"]
        cx, cy = derot((x0 + x1) / 2.0, (y0 + y1) / 2.0)
        hh = max(y1 - y0, 1e-6)
        it["cx"], it["cy"] = cx, cy
        it["dx0"], it["dx1"] = cx - (x1 - x0) / 2.0, cx + (x1 - x0) / 2.0
        it["dy0"], it["dy1"] = cy - hh / 2.0, cy + hh / 2.0

    groups: list[list[dict[str, Any]]] = []
    bands: list[list[float]] = []
    for it in sorted(items, key=lambda d: d["cy"]):
        if groups:
            mean = sum(g["cy"] for g in groups[-1]) / len(groups[-1])
            top, bot = bands[-1]
            overlap = min(it["dy1"], bot) - max(it["dy0"], top)
            if abs(it["cy"] - mean) <= 0.5 * h and overlap >= 0.4 * (it["dy1"] - it["dy0"]):
                groups[-1].append(it)
                bands[-1] = [min(top, it["dy0"]), max(bot, it["dy1"])]
                continue
        groups.append([it])
        bands.append([it["dy0"], it["dy1"]])

    lines: list[VisualLine] = []
    for gi, grp in enumerate(groups):
        grp.sort(key=lambda d: d["dx0"])
        cells_items: list[list[dict[str, Any]]] = [[grp[0]]]
        for prev, cur in zip(grp, grp[1:]):
            if cur["dx0"] - prev["dx1"] > cell_gap * h:
                cells_items.append([cur])
            else:
                cells_items[-1].append(cur)
        cells: list[VisualCell] = []
        for ci in cells_items:
            toks = [LayoutToken(d["text"], d["bbox"], d["conf"]) for d in ci]
            cells.append(VisualCell(" ".join(d["text"] for d in ci), union_bbox(d["bbox"] for d in ci),  # type: ignore[arg-type]
                                    min(d["conf"] for d in ci), toks))
        all_toks = [t for c in cells for t in c.tokens]
        lines.append(VisualLine(
            text="   ".join(c.text for c in cells), bbox=union_bbox(d["bbox"] for d in grp),  # type: ignore[arg-type]
            tokens=all_toks, id=gi, page=page, cells=cells, skew_deg=skew_deg,
            source_idx=tuple(sorted(i for d in grp for i in d["idx"]))))
    return lines


def _attach_superscripts(items: list[dict[str, Any]], h: float) -> list[dict[str, Any]]:
    """Merge a raised one- or two-digit token that follows a "10" token (gap <= 0.5 h, 0.2 h to 0.7 h higher)."""
    used: set[int] = set()
    out: list[dict[str, Any]] = []
    for ri, r in enumerate(items):
        if not (len(r["text"]) <= 2 and r["text"].isdigit()):
            continue
        rcy = (r["bbox"][1] + r["bbox"][3]) / 2.0
        for bi, b in enumerate(items):
            if bi == ri or bi in used or not _POW10_BASE.search(b["text"]):
                continue
            gap = r["bbox"][0] - b["bbox"][2]
            bcy = (b["bbox"][1] + b["bbox"][3]) / 2.0
            if -0.3 * h <= gap <= 0.5 * h and 0.2 * h <= (bcy - rcy) <= 0.7 * h:
                b["text"] = b["text"] + r["text"].translate(_SUPERSCRIPT)
                b["bbox"] = (min(b["bbox"][0], r["bbox"][0]), min(b["bbox"][1], r["bbox"][1]),
                             max(b["bbox"][2], r["bbox"][2]), max(b["bbox"][3], r["bbox"][3]))
                b["idx"] = b["idx"] + r["idx"]
                used.add(ri)
                break
    for ri, it in enumerate(items):
        if ri not in used:
            out.append(it)
    return out


def norm_text(text: str) -> str:
    return " ".join((text or "").split())


def align_native_lines(text_lines: Sequence[str], layout_lines: Sequence[LayoutLine],
                       lookahead: int = 5) -> list[Optional[LayoutLine]]:
    """Pair each text line with a layout line by whitespace-normalised equality.

    Two pointers over document order; a text line may skip at most ``lookahead`` layout lines. A text line with
    no partner gets None (no geometry; the row is then flagged NR-NOLOCATE, which is the safe outcome)."""
    out: list[Optional[LayoutLine]] = []
    j = 0
    norm_layout = [norm_text(ln.text) for ln in layout_lines]
    for text in text_lines:
        t = norm_text(text)
        found: Optional[int] = None
        for k in range(j, min(j + lookahead + 1, len(layout_lines))):
            if norm_layout[k] == t:
                found = k
                break
        if found is None:
            out.append(None)
        else:
            out.append(layout_lines[found])
            j = found + 1
    return out


def stripped_lines(text: str) -> list[str]:
    return [ln for ln in (raw.strip() for raw in (text or "").splitlines()) if ln]


@dataclass
class DocumentLayout:
    kind: str = "unknown"                       # "pdf" | "image" | "csv" | "unknown"
    pages: list[PageLayout] = field(default_factory=list)
    physical: list[PhysicalLine] = field(default_factory=list)

    @classmethod
    def build(cls, kind: str, raw_text: str, page_texts: Sequence[str],
              page_layouts: Sequence[Optional[PageLayout]]) -> "DocumentLayout":
        """Number the physical lines of ``raw_text`` and attach geometry page by page.

        Geometry is attached only when the per-page text lines concatenate to exactly the report's physical
        lines (pages are separated by blank lines, so this holds for every PDF and image read); otherwise the
        lines keep no geometry rather than a wrong one."""
        phys_text = stripped_lines(raw_text)
        pages = [p for p in page_layouts if p is not None]
        per_page = [stripped_lines(t) for t in page_texts]
        flat = [ln for lines in per_page for ln in lines]
        physical: list[PhysicalLine] = []
        if flat == phys_text and len(page_texts) == len(page_layouts):
            for pg_text_lines, layout in zip(per_page, page_layouts):
                if layout is None:
                    physical.extend(PhysicalLine(len(physical) + i, None, t) for i, t in enumerate(pg_text_lines))
                    continue
                if (len(layout.lines) == len(pg_text_lines)
                        and all(norm_text(a.text) == norm_text(b) for a, b in zip(layout.lines, pg_text_lines))):
                    aligned = list(layout.lines)           # physical line i IS visual line i (P3, exact provenance)
                else:
                    aligned = align_native_lines(pg_text_lines, layout.lines)
                for t, ln in zip(pg_text_lines, aligned):
                    physical.append(PhysicalLine(len(physical), layout.n, t, ln))
        else:
            physical = [PhysicalLine(i, None, t) for i, t in enumerate(phys_text)]
        return cls(kind=kind, pages=pages, physical=physical)

    def page_meta(self) -> list[dict[str, Any]]:
        return [p.meta() for p in self.pages]

    def page(self, n: int) -> Optional[PageLayout]:
        return next((p for p in self.pages if p.n == n), None)

    def locate(self, line_ids: Sequence[int]) -> RowGeometry:
        """Page, bbox (union on the first located line's page), source text and reading confidence of a row."""
        found = [self.physical[i] for i in line_ids if 0 <= i < len(self.physical)]
        text = " | ".join(p.text for p in found)
        located = [p for p in found if p.line is not None and p.page is not None]
        if not located:
            return RowGeometry(None, None, text, None)
        page = located[0].page
        on_page = [p for p in located if p.page == page]
        bbox = union_bbox(p.line.bbox for p in on_page)  # type: ignore[union-attr]
        conf = min(p.line.min_conf for p in located)  # type: ignore[union-attr]
        return RowGeometry(page, bbox, text, conf)

    def find_line(self, *needles: str) -> Optional[PhysicalLine]:
        """First physical line (document order) whose normalised text contains every needle (case-insensitive)."""
        wanted = [norm_text(n).lower() for n in needles if norm_text(n)]
        for p in self.physical:
            low = norm_text(p.text).lower()
            if wanted and all(w in low for w in wanted):
                return p
        return None
