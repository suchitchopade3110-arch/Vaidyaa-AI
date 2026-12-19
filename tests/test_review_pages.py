"""Page rendering for the review API (app/services/review/pages.py): request validation, ETag, scale policy, PDF
and image rendering, the 4000 px cap, the disk cache and its failure modes. Expectations are derived from the
module's contract (plans/P2.md section 4.3) and from the geometry of the files made here. All data is fictional."""
from __future__ import annotations

import io

import fitz
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from app.services.review import pages


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "CACHE_ROOT", tmp_path / "cache")
    return tmp_path / "cache"


def _pdf(path, n_pages=2, size=(200, 100)):
    doc = fitz.open()
    for i in range(n_pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((20, 50), f"page {i + 1}")
    doc.save(str(path))
    doc.close()
    return str(path)


def _png(path, size=(60, 40), mode="RGB"):
    Image.new(mode, size, "white" if mode != "P" else 0).save(path, format="PNG")
    return str(path)


def _size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as im:
        return im.size


# ── scale policy ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,requested,expected", [
    ("pdf", None, 1.5), ("image", None, 1.0),            # defaults
    ("pdf", float("nan"), 1.5), ("image", float("inf"), 1.0),   # a non-finite request is the default
    ("pdf", 0.1, 0.5), ("pdf", 9.0, 3.0),                # clamped to [0.5, 3.0]
    ("pdf", 1.1, 1.0), ("pdf", 1.13, 1.25), ("pdf", 2.0, 2.0),  # rounded to the nearest 0.25
])
def test_scale_is_defaulted_clamped_and_rounded_to_a_quarter(kind, requested, expected):
    assert pages.normalize_scale(kind, requested) == expected


# ── prepare / ETag ────────────────────────────────────────────────────────────────────────────────────────────

def test_prepare_refuses_unknown_kind_and_pages_outside_the_document(tmp_path):
    f = _pdf(tmp_path / "a.pdf", 2)
    for kind, n in (("docx", 1), ("pdf", 0), ("pdf", 3), ("pdf", -1)):
        with pytest.raises(pages.PageUnavailable) as exc:
            pages.prepare("j1", f, kind, 2, n, None)
        assert exc.value.code == "PAGE_NOT_FOUND"
    with pytest.raises(pages.PageUnavailable) as exc:       # a legacy job with no page count has no pages
        pages.prepare("j1", f, "pdf", 0, 1, None)
    assert exc.value.code == "PAGE_NOT_FOUND"


def test_prepare_refuses_a_missing_or_unreadable_source_file(tmp_path, monkeypatch):
    for path in (None, "", str(tmp_path / "gone.pdf")):
        with pytest.raises(pages.PageUnavailable) as exc:
            pages.prepare("j1", path, "pdf", 1, 1, None)
        assert exc.value.code == "SOURCE_FILE_UNAVAILABLE"
    f = _pdf(tmp_path / "a.pdf", 1)

    def boom(path):
        raise PermissionError

    monkeypatch.setattr(pages, "_file_sha256", boom)
    with pytest.raises(pages.PageUnavailable) as exc:
        pages.prepare("j1", f, "pdf", 1, 1, None)
    assert exc.value.code == "SOURCE_FILE_UNAVAILABLE"


def test_etag_depends_on_file_page_and_scale_but_not_on_the_job(tmp_path):
    a, b = _pdf(tmp_path / "a.pdf", 2), _pdf(tmp_path / "b.pdf", 2, size=(300, 100))
    base = pages.prepare("j1", a, "pdf", 2, 1, 1.5)
    assert base.etag == pages.prepare("j2", a, "pdf", 2, 1, 1.5).etag           # same content, same ETag
    assert base.etag == pages.prepare("j1", a, "pdf", 2, 1, 1.4).etag           # 1.4 rounds to 1.5
    for other in (pages.prepare("j1", a, "pdf", 2, 2, 1.5), pages.prepare("j1", a, "pdf", 2, 1, 2.0),
                  pages.prepare("j1", b, "pdf", 2, 1, 1.5)):
        assert other.etag != base.etag
    assert base.etag.startswith('"') and base.etag.endswith('"')


def test_file_hash_is_cached_per_path_mtime_and_size_and_recomputed_when_the_file_changes(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"one")
    first = pages._file_sha256(str(f))
    assert first == pages._file_sha256(str(f))
    f.write_bytes(b"two!")                                  # size changes: the cache key changes
    assert pages._file_sha256(str(f)) != first
    pages._sha_cache.update({(str(i), i, i): "x" for i in range(600)})   # over the bound: cleared, not unbounded
    g = tmp_path / "y.bin"
    g.write_bytes(b"other")
    pages._file_sha256(str(g))
    assert len(pages._sha_cache) == 1


@pytest.mark.parametrize("header,etag,expected", [
    (None, '"a"', False), ("", '"a"', False), ('"a"', '"a"', True), ('"b"', '"a"', False),
    ('W/"a"', '"a"', True), ('"x", "a"', '"a"', True), ("*", '"a"', True), ('"x" , W/"y"', '"a"', False),
])
def test_if_none_match_uses_weak_comparison_over_a_list(header, etag, expected):
    assert pages.etag_matches(header, etag) is expected


# ── rendering ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_pdf_page_renders_at_scale_and_is_cached_on_disk(tmp_path, cache):
    f = _pdf(tmp_path / "a.pdf", 2, size=(200, 100))        # 200 x 100 pt
    req = pages.prepare("job-1", f, "pdf", 2, 2, 2.0)
    png = pages.render(req)
    assert _size(png) == (400, 200)                         # points x scale (2.0)
    cached = cache / "job-1" / "p2@2.00.png"
    assert cached.is_file() and cached.read_bytes() == png
    cached.write_bytes(b"cached-bytes")                     # the second call is served from the cache
    assert pages.render(req) == b"cached-bytes"


def test_a_page_past_the_end_of_the_file_is_page_not_found_even_if_the_caller_miscounted(tmp_path, cache):
    f = _pdf(tmp_path / "a.pdf", 1)
    req = pages.PageRequest("job-1", f, "pdf", 2, 1.0, '"e"')      # prepare() would have refused this
    with pytest.raises(pages.PageUnavailable) as exc:
        pages.render(req)
    assert exc.value.code == "PAGE_NOT_FOUND"
    req = pages.PageRequest("job-1", _png(tmp_path / "i.png"), "image", 2, 1.0, '"e"')
    with pytest.raises(pages.PageUnavailable) as exc:             # an image has exactly one page
        pages.render(req)
    assert exc.value.code == "PAGE_NOT_FOUND"


def test_the_long_side_is_capped_at_4000_px_for_pdf_and_image(tmp_path, cache):
    pdf = _pdf(tmp_path / "big.pdf", 1, size=(2000, 1000))        # 2000 pt x 3.0 = 6000 px > 4000
    out = pages.render(pages.prepare("big", pdf, "pdf", 1, 1, 3.0))
    assert max(_size(out)) <= pages.MAX_SIDE_PX and max(_size(out)) >= pages.MAX_SIDE_PX - 2
    img = _png(tmp_path / "wide.png", size=(5000, 100))
    out = pages.render(pages.prepare("wide", img, "image", 1, 1, 1.0))
    assert _size(out)[0] == pages.MAX_SIDE_PX and _size(out)[1] == 80      # 100 * 4000 / 5000


def test_an_image_is_rescaled_and_re_encoded_from_pixels_only(tmp_path, cache):
    path = tmp_path / "s.png"
    im = Image.new("RGB", (60, 40), "white")
    info = PngInfo()
    info.add_text("Comment", "patient-secret")
    im.save(path, format="PNG", pnginfo=info)
    out = pages.render(pages.prepare("img", str(path), "image", 1, 1, 2.0))
    assert _size(out) == (120, 80) and b"patient-secret" not in out and b"Comment" not in out


@pytest.mark.parametrize("mode", ["P", "CMYK", "1", "I;16"])
def test_unusual_image_modes_are_converted_not_crashed(tmp_path, cache, mode):
    src = tmp_path / f"{mode.replace(';', '_')}.png"
    if mode == "CMYK":
        Image.new("CMYK", (20, 20)).save(src.with_suffix(".tiff"))
        path = str(src.with_suffix(".tiff"))
    else:
        Image.new(mode, (20, 20)).save(src)
        path = str(src)
    out = pages.render(pages.prepare("m", path, "image", 1, 1, 1.0))
    assert _size(out) == (20, 20)


def test_a_corrupt_source_is_source_file_unavailable_and_logs_no_path_or_exception_text(tmp_path, cache, caplog):
    bad = tmp_path / "patient_secret_name.pdf"
    bad.write_bytes(b"this is not a pdf at all")
    req = pages.prepare("job-9", str(bad), "pdf", 1, 1, 1.0)
    with pytest.raises(pages.PageUnavailable) as exc:
        pages.render(req)
    assert exc.value.code == "SOURCE_FILE_UNAVAILABLE"
    assert "patient_secret_name" not in caplog.text and str(tmp_path) not in caplog.text


def test_an_id_that_could_climb_out_of_the_cache_is_rendered_but_never_cached(tmp_path, cache):
    f = _pdf(tmp_path / "a.pdf", 1)
    req = pages.prepare("../escape", f, "pdf", 1, 1, 1.0)
    assert pages._cache_path(req) is None
    assert _size(pages.render(req)) == (200, 100)            # 200 x 100 pt at scale 1.0
    assert not (tmp_path / "escape").exists() and not cache.exists()


def test_an_unreadable_cache_entry_is_rendered_again_and_an_unwritable_cache_is_not_fatal(tmp_path, cache, monkeypatch,
                                                                                         caplog):
    f = _pdf(tmp_path / "a.pdf", 1)
    req = pages.prepare("job-2", f, "pdf", 1, 1, 1.0)
    entry = cache / "job-2" / "p1@1.00.png"
    entry.mkdir(parents=True)                                # a directory where the file should be: not is_file()
    assert _size(pages.render(req)) == (200, 100)

    entry.rmdir()
    entry.write_bytes(b"x")
    real = type(entry).read_bytes

    def unreadable(self):
        if self == entry:
            raise OSError("denied")
        return real(self)

    monkeypatch.setattr(type(entry), "read_bytes", unreadable)
    assert _size(pages.render(req)) == (200, 100)           # fell back to rendering

    monkeypatch.setattr(type(entry), "read_bytes", real)
    monkeypatch.setattr(pages.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    entry.unlink()
    assert _size(pages.render(req)) == (200, 100) and "page cache not writable" in caplog.text
