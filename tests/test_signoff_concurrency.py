"""FR-9.1 concurrency tests against a real uvicorn with two worker processes (plans/P2.md section 12.3).

SC-01 one sign-off per job under 16 concurrent requests; SC-02 one confirm wins 8 concurrent confirms; SC-03
sign-off and reopen never both succeed. The server is a subprocess on a free port sharing the test database, so
the serialisation under test is the database's (row lock plus ``uq_sign_offs_job_id``), not an in-process lock.
Jobs are created through the in-process review flow of tests/test_extraction_review.py (database required; the
fixtures skip without one and fail when REQUIRE_DB_TESTS=1).
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.test_extraction_review import N1_CERTAIN, api, flow, offline, pg  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
WORKERS = 2


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(pg, tmp_path_factory):  # noqa: F811
    port = _free_port()
    env = {**os.environ, "WHO_MULTIMODAL_STARTUP_INGEST": "false", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "RATE_LIMIT_ENABLED": "false"}
    log = (tmp_path_factory.mktemp("uvicorn") / "uvicorn.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "tests.concurrency_app:app", "--workers", str(WORKERS),
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 240
    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"uvicorn exited early with code {proc.returncode}")
            try:
                if httpx.get(f"{base}/api/v1/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        else:
            pytest.fail("uvicorn did not become healthy in time")
        yield base
    finally:
        try:
            os.killpg(proc.pid, 15)
            proc.wait(timeout=20)
        except Exception:                                        # pragma: no cover - cleanup only
            os.killpg(proc.pid, 9)
        log.close()


def _fire(base: str, requests: list[tuple[str, str, dict, dict]]) -> list[httpx.Response]:
    """Send every ``(method, path, headers, json)`` at once (one connection each) and return the responses."""
    async def go():
        async with httpx.AsyncClient(base_url=base, timeout=120,
                                     limits=httpx.Limits(max_connections=len(requests))) as client:
            barrier = asyncio.Event()

            async def one(method, path, headers, body):
                await barrier.wait()
                return await client.request(method, path, headers=headers, json=body)

            tasks = [asyncio.ensure_future(one(*r)) for r in requests]
            await asyncio.sleep(0.2)
            barrier.set()
            return await asyncio.gather(*tasks)

    return asyncio.run(go())


def _completed_job(flow, uid: str) -> str:  # noqa: F811
    job = flow.uploaded(uid, N1_CERTAIN)
    assert flow.confirm_api(job, uid).status_code == 202
    assert flow.status(job) == "completed"
    return job


def _code(response: httpx.Response) -> str | None:
    try:
        return response.json()["error"]["code"]               # the API's error envelope
    except (KeyError, TypeError, ValueError):
        return None


def test_sc01_sixteen_concurrent_sign_offs_give_one_201_and_fifteen_409(server, flow):  # noqa: F811
    uid = flow.user()
    headers = flow.h(uid)
    for _ in range(5):
        job = _completed_job(flow, uid)
        responses = _fire(server, [("POST", f"/api/v1/jobs/{job}/sign-off", headers, {"model_versions": "sc01"})] * 16)
        codes = sorted(r.status_code for r in responses)
        assert codes == [201] + [409] * 15, codes
        assert {_code(r) for r in responses if r.status_code == 409} == {"ALREADY_SIGNED_OFF"}
        assert flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"] == 1
        assert flow.sql("SELECT count(*) AS n FROM audit_logs WHERE action = 'report.sign_off' AND resource_id = :j",
                        j=job)[0]["n"] == 1


def test_sc02_eight_concurrent_confirms_give_one_202_and_seven_409(server, flow):  # noqa: F811
    uid = flow.user()
    headers = flow.h(uid)
    for _ in range(3):
        job = flow.uploaded(uid, N1_CERTAIN)
        revision = flow.extraction(job, uid)["revision"]
        responses = _fire(server, [("POST", f"/api/v1/jobs/{job}/extraction/confirm", headers,
                                    {"revision": revision})] * 8)
        codes = sorted(r.status_code for r in responses)
        assert codes == [202] + [409] * 7, codes
        assert {_code(r) for r in responses if r.status_code == 409} == {"JOB_NOT_AWAITING_REVIEW"}
        assert flow.status(job) == "scoring"
        assert flow.sql("SELECT count(*) AS n FROM audit_logs WHERE action = 'report.extraction.confirm' "
                        "AND resource_id = :j", j=job)[0]["n"] == 1


def test_sc03_sign_off_and_reopen_never_both_succeed(server, flow):  # noqa: F811
    uid = flow.user()
    headers = flow.h(uid)
    outcomes = set()
    for _ in range(10):
        job = _completed_job(flow, uid)
        reqs = [("POST", f"/api/v1/jobs/{job}/sign-off", headers, {"model_versions": "sc03"}),
                ("POST", f"/api/v1/jobs/{job}/extraction/reopen", headers, None)] * 2
        sign_a, reopen_a, sign_b, reopen_b = _fire(server, reqs)
        signed = [r for r in (sign_a, sign_b) if r.status_code == 201]
        reopened = [r for r in (reopen_a, reopen_b) if r.status_code == 200]
        assert not (signed and reopened), (job, [r.status_code for r in (sign_a, reopen_a, sign_b, reopen_b)])
        assert len(signed) + len(reopened) == 1, "exactly one of the two operations wins"
        n_signs = flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"]
        status = flow.status(job)
        if signed:
            assert n_signs == 1 and status == "completed"
            assert {_code(r) for r in (reopen_a, reopen_b)} == {"ALREADY_SIGNED_OFF"}
        else:
            assert n_signs == 0 and status == "awaiting_review"
            assert {r.status_code for r in (sign_a, sign_b)} == {409}
        outcomes.add("signed" if signed else "reopened")
    assert outcomes                                              # which side wins is the scheduler's choice
