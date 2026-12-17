"""Vendors the three browser scripts of ui/VAIDYAAI.html for the Playwright run (plans/P2.md section 8.7).

The UI loads React, ReactDOM and Babel from unpkg. The test browser never reaches unpkg: it is served these exact
files from the npm registry tarballs, each checked against a sha512 integrity string pinned here (copied once from
the registry's `dist.integrity` for that version). A tarball that does not match is deleted and the run fails; it is
never served. Files live in the git-ignored `tests/e2e_ui/.vendor/`.

    python -m tests.e2e_ui.vendor      # fetch and verify ahead of a run (CI does this; pytest also does it on demand)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
import sys
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent / ".vendor"


@dataclass(frozen=True)
class VendoredScript:
    url: str            # the exact <script src> in ui/VAIDYAAI.html
    tarball: str        # npm registry tarball for that exact version
    integrity: str      # the registry's dist.integrity for that tarball (pinned)
    member: str         # the UMD file inside the tarball

    @property
    def tarball_name(self) -> str:
        return self.tarball.rsplit("/", 1)[-1]

    @property
    def local_name(self) -> str:
        return f"{self.tarball_name[:-len('.tgz')]}--{self.member.rsplit('/', 1)[-1]}"


SCRIPTS: tuple[VendoredScript, ...] = (
    VendoredScript(
        url="https://unpkg.com/react@18.3.1/umd/react.development.js",
        tarball="https://registry.npmjs.org/react/-/react-18.3.1.tgz",
        integrity="sha512-wS+hAgJShR0KhEvPJArfuPVN1+Hz1t0Y6n5jLrGQbkb4urgPE/0Rve+1kMB1v/oWgHgm4WIcV+i7F2pTVj+2iQ==",
        member="package/umd/react.development.js",
    ),
    VendoredScript(
        url="https://unpkg.com/react-dom@18.3.1/umd/react-dom.development.js",
        tarball="https://registry.npmjs.org/react-dom/-/react-dom-18.3.1.tgz",
        integrity="sha512-5m4nQKp+rZRb09LNH59GM4BxTh9251/ylbKIbpe7TpGxfJ+9kv6BLkLBXIjjspbgbnIBNqlI23tRnTWT0snUIw==",
        member="package/umd/react-dom.development.js",
    ),
    VendoredScript(
        url="https://unpkg.com/@babel/standalone@7.24.0/babel.min.js",
        tarball="https://registry.npmjs.org/@babel/standalone/-/standalone-7.24.0.tgz",
        integrity="sha512-yIZ/X3EAASgX/MW1Bn8iZKxCwixgYJAUaIScoZ9C6Gapw5l3eKIbtVSgO/IGldQed9QXm22yurKVWyWj5/j+SQ==",
        member="package/babel.min.js",
    ),
)


class IntegrityError(RuntimeError):
    """A downloaded or cached tarball does not match its pinned integrity string."""


class VendorUnavailable(RuntimeError):
    """The registry could not be reached (the caller decides between skip and fail)."""


def integrity_of(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def verify(data: bytes, expected: str) -> None:
    if not hmac.compare_digest(integrity_of(data), expected):
        raise IntegrityError("tarball does not match its pinned sha512 integrity")


def _download(url: str, timeout: float = 60.0) -> bytes:
    # urllib honours HTTPS_PROXY and SSL_CERT_FILE from the environment.
    request = urllib.request.Request(url, headers={"User-Agent": "e2e-ui-vendor"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except OSError as exc:  # URLError, timeouts, TLS and connection errors
        raise VendorUnavailable(f"could not download {url}: {type(exc).__name__}") from exc


def _extract_member(data: bytes, member: str) -> bytes:
    # Read the one named regular file; nothing else in the archive is written to disk.
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        info = archive.getmember(member)
        if not info.isfile():
            raise IntegrityError(f"{member} is not a regular file in the tarball")
        handle = archive.extractfile(info)
        assert handle is not None
        return handle.read()


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def ensure_vendored(dest: Path = VENDOR_DIR, *, download=_download) -> dict[str, Path]:
    """Return {unpkg URL: local file}. Downloads missing tarballs; verifies every tarball on every call."""
    dest.mkdir(parents=True, exist_ok=True)
    served: dict[str, Path] = {}
    for script in SCRIPTS:
        tarball = dest / script.tarball_name
        data = tarball.read_bytes() if tarball.is_file() else None
        if data is not None:
            try:
                verify(data, script.integrity)
            except IntegrityError:
                tarball.unlink()        # a corrupt or tampered cache is refetched once, then must verify
                data = None
        if data is None:
            data = download(script.tarball)
            verify(data, script.integrity)
            _write_atomic(tarball, data)
        local = dest / script.local_name
        content = _extract_member(data, script.member)
        if not local.is_file() or local.read_bytes() != content:
            _write_atomic(local, content)
        served[script.url] = local
    return served


def main() -> int:
    try:
        files = ensure_vendored()
    except (VendorUnavailable, IntegrityError) as exc:
        print(f"vendor: {exc}", file=sys.stderr)
        return 1
    for url, path in files.items():
        print(f"{url} -> {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
