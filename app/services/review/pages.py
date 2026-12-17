"""Page PNG rendering and disk cache for the review API (plans/P2.md section 4.3; FR-1.6, P2 decision 18).

The Review screen shows the page a row was read from, with the row's ``source_bbox`` drawn on it. Pixels must
line up with the stored geometry:

- PDF: ``page.get_pixmap(matrix=fitz.Matrix(s, s))`` renders the displayed (rotated) page, so a pixel is a point
  times ``s`` in the same top-left-origin space as ``source_bbox`` (decision 17).
- Image: ``ImageOps.exif_transpose`` first (the OCR read the transposed image; LY-06), then a resize by ``s``. The
  PNG is re-encoded from pixels only, so EXIF (GPS included) and text chunks never leave the server (PG-03).

``scale`` is clamped to [0.5, 3.0] and rounded to 0.25; the output is capped at 4000 px on the long side. Renders
are cached lazily on disk under ``uploads/pages/<job_id>/p<n>@<scale>.png`` (git-ignored). The ETag is
SHA-256(file SHA-256, n, scale, renderer version), so it is computed without rendering and a 304 costs no render.

Nothing here logs a path, a value or exception text (S10).
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

RENDERER_VERSION = "p2.1"
MIN_SCALE, MAX_SCALE, SCALE_STEP = 0.5, 3.0, 0.25
DEFAULT_SCALE = {"pdf": 1.5, "image": 1.0}
MAX_SIDE_PX = 4000
CACHE_ROOT = Path("uploads").resolve() / "pages"

_SAFE_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_sha_cache: dict[tuple[str, int, int], str] = {}
_sha_lock = threading.Lock()


class PageUnavailable(Exception):
    """The page cannot be served: ``PAGE_NOT_FOUND`` or ``SOURCE_FILE_UNAVAILABLE`` (both 404 at the API)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PageRequest:
    job_id: str
    file_path: str
    file_kind: str
    n: int
    scale: float
    etag: str                       # quoted, ready for the ETag header


def normalize_scale(file_kind: str, requested: Optional[float]) -> float:
    """Default 1.5 (PDF) / 1.0 (image); clamped to [0.5, 3.0]; rounded to the nearest 0.25."""
    s = DEFAULT_SCALE.get(file_kind, 1.0) if requested is None or not math.isfinite(requested) else float(requested)
    s = min(MAX_SCALE, max(MIN_SCALE, s))
    return round(s / SCALE_STEP) * SCALE_STEP


def _file_sha256(path: str) -> str:
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size)
    with _sha_lock:
        hit = _sha_cache.get(key)
    if hit is not None:
        return hit
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _sha_lock:
        if len(_sha_cache) > 512:
            _sha_cache.clear()
        _sha_cache[key] = digest
    return digest


def prepare(job_id: str, file_path: Optional[str], file_kind: str, page_count: int, n: int,
            scale: Optional[float]) -> PageRequest:
    """Validate the request and compute its ETag (no rendering). Raises ``PageUnavailable``."""
    if file_kind not in DEFAULT_SCALE or n < 1 or n > int(page_count or 0):
        raise PageUnavailable("PAGE_NOT_FOUND")
    if not file_path or not os.path.isfile(file_path):
        raise PageUnavailable("SOURCE_FILE_UNAVAILABLE")
    s = normalize_scale(file_kind, scale)
    try:
        file_sha = _file_sha256(file_path)
    except OSError:
        raise PageUnavailable("SOURCE_FILE_UNAVAILABLE") from None
    tag = hashlib.sha256(f"{file_sha}|{n}|{s:.2f}|{RENDERER_VERSION}".encode()).hexdigest()
    return PageRequest(job_id=str(job_id), file_path=file_path, file_kind=file_kind, n=n, scale=s, etag=f'"{tag}"')


def etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """RFC 9110 weak comparison of an ``If-None-Match`` header against our (strong) ETag."""
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        c = candidate.strip()
        if c == "*":
            return True
        if c.startswith("W/"):
            c = c[2:]
        if c == etag:
            return True
    return False


def _cache_path(req: PageRequest) -> Optional[Path]:
    if not _SAFE_JOB_ID.fullmatch(req.job_id):
        return None                     # never build a path from an id we did not mint
    return CACHE_ROOT / req.job_id / f"p{req.n}@{req.scale:.2f}.png"


def _capped(scale: float, width: float, height: float) -> float:
    long_side = max(width, height) * scale
    return scale if long_side <= MAX_SIDE_PX else scale * MAX_SIDE_PX / long_side


def _render_pdf(path: str, n: int, scale: float) -> bytes:
    import fitz

    doc = fitz.open(path)
    try:
        if n > doc.page_count:
            raise PageUnavailable("PAGE_NOT_FOUND")
        page = doc[n - 1]
        s = _capped(scale, page.rect.width, page.rect.height)
        return page.get_pixmap(matrix=fitz.Matrix(s, s), alpha=False).tobytes("png")
    finally:
        doc.close()


def _render_image(path: str, n: int, scale: float) -> bytes:
    from PIL import Image, ImageOps

    if n != 1:
        raise PageUnavailable("PAGE_NOT_FOUND")
    with Image.open(path) as src:
        img = ImageOps.exif_transpose(src)
        if img.mode not in ("RGB", "RGBA", "L", "LA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        s = _capped(scale, img.width, img.height)
        size = (max(1, round(img.width * s)), max(1, round(img.height * s)))
        if size != img.size:
            img = img.resize(size, Image.LANCZOS)
        clean = Image.new(img.mode, img.size)      # pixels only: no EXIF, GPS, ICC or text chunks
        clean.paste(img)
        out = io.BytesIO()
        clean.save(out, format="PNG")
        return out.getvalue()


def render(req: PageRequest) -> bytes:
    """The PNG for ``req``, from the disk cache when present. Raises ``PageUnavailable``."""
    cached = _cache_path(req)
    if cached is not None and cached.is_file():
        try:
            return cached.read_bytes()
        except OSError:
            pass
    try:
        png = _render_pdf(req.file_path, req.n, req.scale) if req.file_kind == "pdf" else \
            _render_image(req.file_path, req.n, req.scale)
    except PageUnavailable:
        raise
    except Exception as exc:
        logger.warning("[%s] page %d could not be rendered (%s)", req.job_id, req.n, type(exc).__name__)
        raise PageUnavailable("SOURCE_FILE_UNAVAILABLE") from None
    if cached is not None:
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_name(f".{cached.name}.{uuid.uuid4().hex}.tmp")
            tmp.write_bytes(png)
            os.replace(tmp, cached)                 # atomic: concurrent renders of one page never tear
        except OSError:
            logger.warning("[%s] page cache not writable", req.job_id)
    return png
