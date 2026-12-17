"""The vendored browser scripts are served only when their tarball matches the pinned sha512 (plans/P2.md 8.7).

Offline: no stack, no browser, no network (downloads are injected).
"""

from __future__ import annotations

import base64
import io
import re
import tarfile
from pathlib import Path

import pytest

from tests.e2e_ui import vendor

UI_HTML = Path(__file__).resolve().parents[2] / "ui" / "VAIDYAAI.html"


def _tgz(members: dict[str, bytes], symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if symlink:
            info = tarfile.TarInfo(symlink)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return buf.getvalue()


def _fake(monkeypatch, tarball: bytes, member: str = "package/umd/fake.js") -> vendor.VendoredScript:
    script = vendor.VendoredScript(url="https://unpkg.com/fake@1.0.0/umd/fake.js",
                                   tarball="https://registry.npmjs.org/fake/-/fake-1.0.0.tgz",
                                   integrity=vendor.integrity_of(tarball), member=member)
    monkeypatch.setattr(vendor, "SCRIPTS", (script,))
    return script


class Downloads:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        return self.payload


def test_pins_cover_exactly_the_cdn_scripts_of_the_page():
    """Every unpkg script in VAIDYAAI.html is vendored and pinned; a version bump there must update vendor.py."""
    page = UI_HTML.read_text(encoding="utf-8")
    cdn = set(re.findall(r'<script[^>]+src="(https://[^"]+)"', page))
    assert cdn == {s.url for s in vendor.SCRIPTS}
    for script in vendor.SCRIPTS:
        assert script.tarball.startswith("https://registry.npmjs.org/")
        assert script.integrity.startswith("sha512-")
        assert len(base64.b64decode(script.integrity.removeprefix("sha512-"))) == 64


def test_a_download_that_fails_its_pin_is_refused_and_not_kept(tmp_path, monkeypatch):
    _fake(monkeypatch, _tgz({"package/umd/fake.js": b"window.fake = 1;"}))
    with pytest.raises(vendor.IntegrityError):
        vendor.ensure_vendored(tmp_path, download=Downloads(b"not the pinned tarball"))
    assert list(tmp_path.iterdir()) == []


def test_a_good_cache_is_verified_and_used_without_downloading(tmp_path, monkeypatch):
    good = _tgz({"package/umd/fake.js": b"window.fake = 1;"})
    script = _fake(monkeypatch, good)
    first = Downloads(good)
    files = vendor.ensure_vendored(tmp_path, download=first)
    assert first.calls == [script.tarball]
    assert files[script.url].read_bytes() == b"window.fake = 1;"

    again = Downloads(b"unused")
    vendor.ensure_vendored(tmp_path, download=again)
    assert again.calls == []


def test_a_tampered_cache_is_refetched_and_must_verify(tmp_path, monkeypatch):
    good = _tgz({"package/umd/fake.js": b"window.fake = 1;"})
    script = _fake(monkeypatch, good)
    (tmp_path / script.tarball_name).write_bytes(_tgz({"package/umd/fake.js": b"window.fake = 'evil';"}))
    (tmp_path / script.local_name).write_bytes(b"window.fake = 'evil';")

    refetch = Downloads(good)
    files = vendor.ensure_vendored(tmp_path, download=refetch)
    assert refetch.calls == [script.tarball]
    assert files[script.url].read_bytes() == b"window.fake = 1;"
    assert (tmp_path / script.tarball_name).read_bytes() == good

    (tmp_path / script.tarball_name).write_bytes(b"tampered again")
    with pytest.raises(vendor.IntegrityError):
        vendor.ensure_vendored(tmp_path, download=Downloads(b"still not the pinned tarball"))


def test_only_a_regular_file_member_is_served(tmp_path, monkeypatch):
    linked = _tgz({}, symlink="package/umd/fake.js")
    _fake(monkeypatch, linked)
    with pytest.raises(vendor.IntegrityError):
        vendor.ensure_vendored(tmp_path, download=Downloads(linked))
