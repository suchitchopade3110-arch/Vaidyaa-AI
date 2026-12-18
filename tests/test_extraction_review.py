"""Review flow tests: AC-1.1 to AC-1.7, S1, S9, PV-07, PG-* (plans/P2.md section 12.1).

The provenance tests AC-1.6-* need no database: they compare what ``extract_report`` reports with the generator's
ground-truth geometry, which is independent of product code. The database-backed tests (T11: AC-1.1, S1-3..S1-8,
the S1 gate on every read path, the store's transitions, SR-08 and ownership/auth probes) need PostgreSQL through
the ``pg`` fixture (skipped without it, failed when REQUIRE_DB_TESTS=1). The review API tests (T13: AC-1.2..AC-1.5,
AC-1.7, S1-2, S9, ST-01..ST-05, PG-01..PG-03) drive the HTTP routes with the report tasks run inline.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fitz
import pytest

from app import pipeline
from app.services import ocr_service
from app.services.review.extract import extract_report
from tools.eval import render
from tools.eval.geometry import gt_bbox_in_input

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "eval_golden"
SAMPLES = ("D043", "D071", "D203")


def _gt(sample):
    return json.loads((GOLDEN / f"{sample}.gt.json").read_text())


def _tokens(name):
    return {t for t in re.findall(r"[a-z0-9]+", name.lower()) if len(t) >= 2}


def numeric_gt_rows(gt):
    return [g for g in gt["rows"] if g.get("value") is not None and g.get("value_type") in ("numeric", "qualified")]


def validity_floor(gt):
    """The plan asks for >= 10 matched rows per sample; D071 prints only 5 numeric results, so the floor is
    min(10, numeric rows in the ground truth): every numeric row of a small report must be matched."""
    return min(10, len(numeric_gt_rows(gt)))


def match_rows(out, gt):
    """(gt_row, extracted_row) pairs by numeric value and a shared name token, on the same page when known."""
    pairs = []
    used = set()
    extracted = [r for r in out.rows if r.kind == "row" and r.origin != "legacy_urine" and r.value_num is not None]
    for g in gt["rows"]:
        if g.get("value") is None or g.get("value_type") not in ("numeric", "qualified"):
            continue
        gtok = _tokens(g["name"])
        for r in extracted:
            if id(r) in used or float(r.value_num) != float(g["value"]):
                continue
            if gtok & _tokens(r.name_raw) and r.source_page == g["page"]:
                pairs.append((g, r, next(iter(gtok & _tokens(r.name_raw)))))
                used.add(id(r))
                break
    return pairs


@pytest.mark.parametrize("sample", SAMPLES)
def test_ac16_native_page_bbox_and_text_match_ground_truth(sample, monkeypatch):
    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    gt = _gt(sample)
    pdf = GOLDEN / f"{sample}.native.pdf"
    out = extract_report(str(pdf), "lab", "male", 45)
    pairs = match_rows(out, gt)
    assert len(pairs) >= validity_floor(gt) >= 5, f"validity guard: only {len(pairs)} rows matched for {sample}"
    doc = fitz.open(str(pdf))
    try:
        for g, r, token in pairs:
            assert r.source_page == g["page"]
            gx0, gy0, gx1, gy1 = g["bbox"]
            cy = (r.source_bbox[1] + r.source_bbox[3]) / 2
            assert gy0 - 1 <= cy <= gy1 + 1, (g["row_id"], r.source_bbox, g["bbox"])
            words = doc[r.source_page - 1].get_textbox(fitz.Rect(r.source_bbox))
            assert g["value_text"] in words and token in words.lower(), (g["row_id"], words)
    finally:
        doc.close()


def _spy_ocr(monkeypatch):
    calls = []
    real = ocr_service.ocr_image

    def spy(image):
        lines = real(image)
        calls.append(lines)
        return lines

    monkeypatch.setattr(ocr_service, "ocr_image", spy)
    return calls


def _min_conf_inside(boxes, bbox_pt, k, source_text):
    """Minimum Paddle confidence over the boxes that lie in ``bbox_pt`` (pixels * k -> points) and whose text is
    part of the row's source text (a neighbouring cell stacked inside the same band is not the row's box)."""
    x0, y0, x1, y1 = bbox_pt
    best = None
    for b in boxes:
        xs = [p[0] * k for p in b["bbox"]]
        ys = [p[1] * k for p in b["bbox"]]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        if x0 - 0.5 <= cx <= x1 + 0.5 and y0 - 0.5 <= cy <= y1 + 0.5 and b["text"] in source_text:
            best = b["confidence"] if best is None else min(best, b["confidence"])
    return best


def test_ac16_ocr_scan_bbox_and_confidence_match_ground_truth(tmp_path, monkeypatch):
    gt = _gt("D043")
    scan = tmp_path / "D043.scan.pdf"
    meta = render.render_scan(str(GOLDEN / "D043.native.pdf"), str(scan), seed=7)
    pages = {int(p["page"]): p for p in meta["pages"]}
    calls = _spy_ocr(monkeypatch)
    out = extract_report(str(scan), "lab", "male", 45)
    assert out.status == "ok" and all(p["method"] == "ocr" for p in out.pages)
    pairs = match_rows(out, gt)
    assert len(pairs) >= validity_floor(gt), f"validity guard: only {len(pairs)} rows matched"
    for g, r, _tok in pairs:
        box = gt_bbox_in_input(g["bbox"], "scan", pages[g["page"]])
        cy = (r.source_bbox[1] + r.source_bbox[3]) / 2
        assert box[1] - 2 <= cy <= box[3] + 2, (g["row_id"], r.source_bbox, box)
        assert min(r.source_bbox[2], box[2]) - max(r.source_bbox[0], box[0]) > 0          # horizontal overlap
        assert r.confidence < 1.0
        page_boxes = calls[g["page"] - 1]
        expected = _min_conf_inside(page_boxes, r.source_bbox, 72 / 200, r.source_text)
        assert expected is not None and r.confidence == pytest.approx(expected, abs=1e-6)


def test_ac16_photo_bbox_in_pixels_matches_ground_truth(tmp_path):
    gt = _gt("D071")
    meta = render.render_photo(str(GOLDEN / "D071.native.pdf"), str(tmp_path / "D071"), seed=5)
    pages = {int(p["page"]): p for p in meta["pages"]}
    png = meta["files"][0]
    out = extract_report(png, "lab", "male", 45)
    assert out.file_kind == "image" and out.pages[0]["unit"] == "px"
    gt1 = {**gt, "rows": [g for g in gt["rows"] if g["page"] == 1]}
    pairs = match_rows(out, gt1)
    assert len(pairs) >= validity_floor(gt1) >= 5, f"validity guard: only {len(pairs)} rows matched"
    for g, r, _tok in pairs:
        box = gt_bbox_in_input(g["bbox"], "photo", pages[1])
        cy = (r.source_bbox[1] + r.source_bbox[3]) / 2
        assert box[1] - 4 <= cy <= box[3] + 4, (g["row_id"], r.source_bbox, box)


def test_ac16_csv_rows_have_no_page_and_keep_the_file_line(tmp_path):
    f = tmp_path / "r.csv"
    lines = ["Test,Result,Unit,Reference", "Haemoglobin,14.2,g/dL,13.0-17.0", "Serum Potassium,4.2,mmol/L,3.5-5.1"]
    f.write_text("\n".join(lines) + "\n")
    out = extract_report(str(f), "lab", "male", 45)
    assert len(out.rows) == 2
    for r, line in zip(out.rows, lines[1:]):
        assert r.source_page is None and r.source_bbox is None and r.source_text == line and r.confidence == 1.0


# ═════════════════════════════════════════════════════════════════════════════════════════════════════════════
# Database-backed tests (T11): the S1 read gate, the store's transitions and every gated read path.
#
# Real PostgreSQL migrated to head; the extraction and scoring halves run inline exactly as the T12 tasks will
# (store.begin_extraction -> extract_report -> store.persist_extraction; store.load_scoring_input ->
# score_confirmed_rows -> store.complete_scoring). Confirm and reopen are the store functions the T13 routes
# wrap; S1-7 and S1-8 also drive the routes themselves (PATCH, confirm, reopen), and so do the T13 tests below.
#
# Clinical expectations (Table C zones, adult male 45): Hb 14.2 g/dL (13.0-17.0), Na 139 (135-145), K 4.2
# (3.5-5.1), creatinine 0.9 mg/dL (0.7-1.3) and fasting glucose 92 mg/dL (70-100) are normal; K 6.9 mmol/L is
# above the 6.0-6.5 guard band, so critical under every policy; platelets 12000 /cumm (12 x10^3/uL) are below the
# 20-50 guard band, so critical; TLC 7.2 without a unit cannot be read (S6).
# ═════════════════════════════════════════════════════════════════════════════════════════════════════════════

N1 = ["HAEMATOLOGY", "Haemoglobin 14.2 g/dL 13.0 - 17.0", "BIOCHEMISTRY", "Serum Sodium 139 mmol/L 135 - 145",
      "Serum Potassium 4.2 mmol/L 3.5 - 5.1", "Serum Creatinine 0.9 mg/dL 0.7 - 1.3",
      "Glucose Fasting 92 mg/dL 70 - 100", "Platelet Count 12000 /cumm 150000 - 450000",
      "Total Leucocyte Count 7.2 4.0 - 11.0"]
# N1 without its two review rows (platelets: NR-CRITICAL; TLC: NR-UNIT): every row certain, so the flow can be
# confirmed without row edits.
N1_CERTAIN = [line for line in N1 if not line.startswith(("Platelet", "Total Leucocyte"))]
N1_VALUES = ("14.2", "139", "4.2", "0.9", "92", "12000", "7.2")
CERTAIN_CSV = ("Test,Result,Unit,Reference\nHaemoglobin,14.2,g/dL,13.0-17.0\nSerum Potassium,4.2,mmol/L,3.5-5.1\n"
               "Serum Sodium,139,mmol/L,135-145\n")
RESULT_KEYS = {"lab_values", "risk_label", "risk_score", "anomalies", "critical_alerts", "explanation",
               "plain_language_summary", "shap_values", "result"}
GENERIC_FAILURE = "The analysis failed. See server logs for details."


@pytest.fixture(scope="module")
def pg():
    """A real PostgreSQL schema at head. Skips without one; fails when REQUIRE_DB_TESTS=1 (CI)."""
    from sqlalchemy import create_engine, text

    from app.core.config import settings

    engine = create_engine(settings.SYNC_DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1))
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM report_extractions LIMIT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        engine.dispose()
        if os.getenv("REQUIRE_DB_TESTS") == "1":
            pytest.fail(f"REQUIRE_DB_TESTS=1 but the database is unavailable: {type(exc).__name__}")
        pytest.skip(f"database unavailable: {type(exc).__name__}")
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def api(pg):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    with client:            # one event loop for the async engine's pool; async store calls run on its portal
        yield client


@pytest.fixture
def offline(monkeypatch):
    """No RAG and no OCR model: the fixture PDFs are native text (an empty OCR pass keeps the native text)."""
    monkeypatch.setattr(pipeline, "_rag_service", lambda: None)
    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])


class Flow:
    """Drives one report job through the P2 state machine with the product's own functions."""

    def __init__(self, api, pg, tmp_path):
        self.api, self.pg, self.tmp = api, pg, tmp_path

    # ── people ──────────────────────────────────────────────────────────────
    def user(self, role: str = "clinician") -> str:
        from sqlalchemy.orm import Session

        from app.models.user import User

        uid = uuid.uuid4()
        with Session(self.pg) as s:
            s.add(User(id=uid, username=f"t11_{uid.hex[:12]}", hashed_password="x", role=role))
            s.commit()
        return str(uid)

    @staticmethod
    def token(uid: str, role: str = "clinician") -> str:
        from jose import jwt

        from app.core.config import settings

        return jwt.encode({"sub": uid, "role": role, "type": "access",
                           "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
                          settings.SECRET_KEY, algorithm="HS256")

    def h(self, uid: str, role: str = "clinician") -> dict:
        return {"Authorization": f"Bearer {self.token(uid, role)}"}

    # ── db helpers ──────────────────────────────────────────────────────────
    def sql(self, query: str, **params):
        from sqlalchemy import text

        with self.pg.begin() as conn:
            res = conn.execute(text(query), params)
            return res.mappings().all() if res.returns_rows else None

    def run(self, fn):
        """Run ``fn(db)`` in a fresh AsyncSession on the app's event loop, then commit."""
        from app.db.session import AsyncSessionLocal

        async def go():
            async with AsyncSessionLocal() as db:
                out = await fn(db)
                await db.commit()
                return out

        return self.api.portal.call(go)

    # ── the flow ────────────────────────────────────────────────────────────
    def new_job(self, owner: str, lines=None, csv: str | None = None, sex="male", age=45, patient_id=None) -> str:
        from app.services.review import store

        job_id = str(uuid.uuid4())
        if csv is not None:
            path = self.tmp / f"{job_id}.csv"
            path.write_text(csv)
            kind = "csv"
        else:
            canvas = pytest.importorskip("reportlab.pdfgen.canvas")
            path = self.tmp / f"{job_id}.pdf"
            c = canvas.Canvas(str(path))
            for i, line in enumerate(lines or N1):
                c.drawString(60, 780 - 16 * i, line)
            c.save()
            kind = "pdf"
        user = {"sub": owner, "role": "clinician"}
        self.run(lambda db: store.create_report_job(db, job_id=job_id, user=user, file_path=str(path), file_kind=kind,
                                                    patient_id=patient_id, sex=sex, age=age))
        return job_id

    def extract(self, job_id: str) -> dict:
        from app.services.review import store

        job = store.begin_extraction(job_id)
        out = extract_report(job.file_path, job.report_type, job.sex, job.age)
        return store.persist_extraction(job_id, out)

    def revision(self, job_id: str) -> int:
        return int(self.sql("SELECT revision FROM report_extractions WHERE job_id = :j", j=job_id)[0]["revision"])

    def confirm(self, job_id: str, uid: str, revision: int | None = None) -> dict:
        from app.services.review import store

        rev = self.revision(job_id) if revision is None else revision
        return self.run(lambda db: store.confirm_extraction(db, job_id, uid, rev))

    def score(self, job_id: str) -> dict:
        from app.services.review import store
        from app.services.review.scoring import score_confirmed_rows

        inp = store.load_scoring_input(job_id)
        out = score_confirmed_rows(inp.rows, sex=inp.sex, age=inp.age, patient_id=inp.patient_id, job_id=job_id,
                                   explanation_mode=inp.explanation_mode, history_reader=store.history_reader,
                                   ocr_confidence=inp.ocr_confidence, ocr_engine="text")
        result = pipeline.to_json_safe(out.response.model_dump())
        store.complete_scoring(job_id, result, expected_revision=inp.revision)
        return result

    def reopen(self, job_id: str, uid: str) -> dict:
        from app.services.review import store

        return self.run(lambda db: store.reopen_extraction(db, job_id, uid))

    def completed(self, owner: str, lines=None, **kw) -> str:
        job = self.new_job(owner, lines or N1_CERTAIN, **kw)
        self.extract(job)
        self.confirm(job, owner)
        self.score(job)
        return job

    def sign(self, job_id: str, uid: str):
        return self.api.post(f"/api/v1/jobs/{job_id}/sign-off", json={"model_versions": "t11"}, headers=self.h(uid))

    def status(self, job_id: str) -> str:
        return self.sql("SELECT status FROM async_jobs WHERE id = :j", j=job_id)[0]["status"]

    def reports(self, job_id: str):
        return self.sql("SELECT id, status, analysis_result FROM reports WHERE celery_task_id = :j", j=job_id)

    def rows(self, job_id: str):
        return self.sql("SELECT * FROM extracted_rows WHERE job_id = :j ORDER BY row_index", j=job_id)

    def qr_token(self, report_id: str) -> str:
        """A live QR token inserted directly (not minted), as an attacker or a stale link would hold one."""
        from jose import jwt

        from app.services import qr_service

        token_id = str(uuid.uuid4())
        exp = datetime.now(timezone.utc) + timedelta(minutes=30)
        token = jwt.encode({"token_id": token_id, "report_id": report_id, "patient_id": None, "exp": exp,
                            "iat": datetime.now(timezone.utc)}, qr_service._qr_secret(), algorithm=qr_service.ALGORITHM)
        self.sql("INSERT INTO qr_tokens (id, report_id, patient_id, token_hash, expires_at, scan_count, is_active, "
                 "created_at) VALUES (:id, :r, NULL, :h, :e, 0, true, now())", id=token_id, r=report_id,
                 h=token[-16:], e=exp)
        return token

    def token_active(self, token: str) -> bool:
        return bool(self.sql("SELECT is_active FROM qr_tokens WHERE token_hash = :h", h=token[-16:])[0]["is_active"])

    def legacy_job(self, owner: str, patient_id: str | None = None, signed: bool = False) -> tuple[str, str]:
        """A pre-P2 completed report job: async_jobs + a COMPLETED reports row with values, no extraction."""
        job_id, report_id = str(uuid.uuid4()), str(uuid.uuid4())
        result = {"status": "completed", "job_id": job_id, "risk_label": "critical", "risk_score": 91.0,
                  "lab_values": [{"test": "Serum Potassium", "result": 6.9, "unit": "mmol/L", "flag": "CRITICAL_HIGH"}],
                  "anomalies": [{"field": "Serum Potassium", "direction": "HIGH"}], "explanation": "Hyperkalaemia"}
        self.sql("INSERT INTO async_jobs (id, user_id, org_id, pipeline, status, created_at) "
                 "VALUES (:j, :u, :u, 'report', 'completed', now())", j=job_id, u=owner)
        if patient_id:
            self.sql("INSERT INTO patients (id, patient_code) VALUES (:p, :c) ON CONFLICT DO NOTHING",
                     p=patient_id, c=f"P-{patient_id[:8]}")
        self.sql("INSERT INTO reports (id, patient_id, report_type, status, risk_score, analysis_result, "
                 "parsed_data, celery_task_id, created_at, completed_at, uncertainty_flag) VALUES (:id, :p, 'lab', "
                 "'COMPLETED', 91.0, CAST(:a AS json), CAST(:pd AS json), :j, now(), now(), false)",
                 id=report_id, p=patient_id, a=json.dumps(result),
                 pd=json.dumps({"lab_values": result["lab_values"]}), j=job_id)
        if signed:
            self.sql("INSERT INTO sign_offs (id, job_id, clinician_id, model_versions, signed_at) "
                     "VALUES (:id, :j, :u, 'legacy', now())", id=str(uuid.uuid4()), j=job_id, u=owner)
        return job_id, report_id

    # ── the review API over HTTP (T13); report tasks run inline through the dispatch seam ──────────────────
    @staticmethod
    def pdf_bytes(lines) -> bytes:
        import io

        canvas = pytest.importorskip("reportlab.pdfgen.canvas")
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        for i, line in enumerate(lines):
            c.drawString(60, 780 - 16 * i, line)
        c.save()
        return buf.getvalue()

    def upload(self, uid: str, lines=None, *, csv: str | None = None, filename: str | None = None,
               content: bytes | None = None, sex="male", age=45, patient_id=None):
        from app.workers import dispatch

        if content is None:
            content = csv.encode() if csv is not None else self.pdf_bytes(lines or N1)
        filename = filename or ("r.csv" if csv is not None else "r.pdf")
        data = {k: str(v) for k, v in (("gender", sex), ("age", age), ("patient_id", patient_id)) if v is not None}
        with dispatch.inline():
            return self.api.post("/api/v1/analyze/report/lab", headers=self.h(uid), data=data,
                                 files={"file": (filename, content, "application/octet-stream")})

    def uploaded(self, uid: str, lines=None, **kw) -> str:
        r = self.upload(uid, lines, **kw)
        assert r.status_code == 202, r.text
        return r.json()["job_id"]

    def extraction(self, job_id: str, uid: str) -> dict:
        r = self.api.get(f"/api/v1/jobs/{job_id}/extraction", headers=self.h(uid))
        assert r.status_code == 200, r.text
        return r.json()

    def row(self, job_id: str, uid: str, name_prefix: str) -> dict:
        return next(r for r in self.extraction(job_id, uid)["rows"] if r["name_raw"].startswith(name_prefix))

    def patch(self, job_id: str, row: dict, uid: str, **fields):
        return self.api.patch(f"/api/v1/jobs/{job_id}/extraction/rows/{row['row_id']}",
                              json={"version": row["version"], **fields}, headers=self.h(uid))

    def add_row(self, job_id: str, uid: str, **fields):
        return self.api.post(f"/api/v1/jobs/{job_id}/extraction/rows", json=fields, headers=self.h(uid))

    def confirm_api(self, job_id: str, uid: str, revision: int | None = None):
        from app.workers import dispatch

        rev = self.extraction(job_id, uid)["revision"] if revision is None else revision
        with dispatch.inline():
            return self.api.post(f"/api/v1/jobs/{job_id}/extraction/confirm", json={"revision": rev},
                                 headers=self.h(uid))

    def reopen_api(self, job_id: str, uid: str):
        return self.api.post(f"/api/v1/jobs/{job_id}/extraction/reopen", headers=self.h(uid))

    def result(self, job_id: str, uid: str) -> dict:
        r = self.api.get(f"/api/v1/analyze/report/report/result/{job_id}", headers=self.h(uid))
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def flow(api, pg, tmp_path, offline):
    return Flow(api, pg, tmp_path)


ENVELOPE = {"medical_disclaimer", "request_id", "timestamp"}       # added to every JSON body by the API middleware


def _body(response) -> dict:
    return {k: v for k, v in response.json().items() if k not in ENVELOPE}


def _text(response) -> str:
    """The response body as text without the volatile envelope (timestamps and ids contain digit runs)."""
    try:
        body = response.json()
    except ValueError:
        return response.text
    body = {k: v for k, v in body.items() if k not in ENVELOPE}
    if isinstance(body.get("error"), dict):
        body["error"] = {k: v for k, v in body["error"].items() if k not in ENVELOPE}
    return json.dumps(body)


def _code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def patch_value(flow: Flow, job_id: str, name_prefix: str, value_raw: str, uid: str) -> str:
    """PATCH ``value_raw`` of the row whose name starts with ``name_prefix`` through the review API; returns the
    row id. (Replaces T11's ``_stand_in_edit``, which wrote the same merge, audit row and version/revision bump
    directly in SQL until the route existed.)"""
    row = flow.row(job_id, uid, name_prefix)
    r = flow.patch(job_id, row, uid, value_raw=value_raw)
    assert r.status_code == 200, r.text
    return row["row_id"]


def _gated_reads(flow: Flow, job_id: str, uid: str) -> dict:
    """Every authenticated result read of one job: name -> response."""
    h = flow.h(uid)
    return {
        "result": flow.api.get(f"/api/v1/analyze/report/report/result/{job_id}", headers=h),
        "pdf": flow.api.get(f"/api/v1/report/{job_id}/pdf", headers=h),
        "sign_off": flow.sign(job_id, uid),
        "qr": flow.api.get(f"/reports/{job_id}/qr", headers=h),
    }


# ── AC-1.1: nothing is a result before confirm ─────────────────────────────────────────────────────────────

def test_ac11a_extraction_stores_rows_awaits_review_and_writes_no_result(flow):
    a = flow.user()
    job = flow.new_job(a, N1)
    summary = flow.extract(job)
    assert flow.status(job) == "awaiting_review"
    assert flow.reports(job) == []                                    # section 5.2: only scoring writes reports
    # The status-only summary the extraction task hands to Celery (decision 27): counts, never values.
    assert set(summary) == {"job_id", "status", "rows", "needs_review"}
    assert summary == {"job_id": job, "status": "awaiting_review", "rows": 7, "needs_review": 2}
    rows = flow.rows(job)
    assert [r["status"] for r in rows] == ["pending"] * 7
    flagged = {r["name_raw"]: r["review_codes"] for r in rows if r["needs_review"]}
    assert set(flagged) == {"Platelet Count", "Total Leucocyte Count"}
    assert "NR-CRITICAL" in flagged["Platelet Count"] and "NR-UNIT" in flagged["Total Leucocyte Count"]


def test_ac11b_before_confirm_every_result_read_is_409_and_status_reads_carry_no_values(flow):
    a = flow.user()
    job = flow.new_job(a, N1)
    flow.extract(job)
    for name, r in _gated_reads(flow, job, a).items():
        assert r.status_code == 409, (name, r.status_code, r.text)
        assert _code(r) == "EXTRACTION_NOT_CONFIRMED", name
    h = flow.h(a)
    combined = flow.api.get(f"/api/v1/analyze/report/{job}", headers=h)
    assert combined.status_code == 200 and _body(combined) == {"status": "awaiting_review", "task_id": job, "id": job}
    status = flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()
    assert status["status"] == "awaiting_review" and status["progress"] == 0.5 and status["result"] is None
    for path in (f"/api/v1/analyze/report/status/{job}", f"/api/v1/analyze/report/report/status/{job}"):
        body = flow.api.get(path, headers=h).json()
        assert body["status"] == "awaiting_review" and body["result_url"] is None and body["progress_pct"] == 50
    for r in (combined, flow.api.get(f"/api/v1/jobs/{job}", headers=h)):
        body = r.json()
        assert not (RESULT_KEYS - {"result"}) & set(body) and body.get("result") is None
        assert not any(v in _text(r) for v in ("12000", "CRITICAL"))
    assert flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"] == 0
    assert flow.reports(job) == []


def test_ac11c_a_qr_token_for_an_unconfirmed_job_shows_nothing_and_is_not_spent(flow):
    a = flow.user()
    job = flow.new_job(a, N1)
    flow.extract(job)
    token = flow.qr_token(job)
    for path in ("/reports/preview", "/reports/download"):
        r = flow.api.get(path, params={"token": token})
        assert r.status_code == 403 and _code(r) == "NOT_AVAILABLE", (path, r.text)
        assert not any(v in _text(r) for v in N1_VALUES)
    assert flow.token_active(token)                                   # not burned
    denied = flow.sql("SELECT action FROM qr_audit_logs WHERE report_id = :j", j=job)
    assert {d["action"] for d in denied} == {"preview_denied", "download_denied"}


def test_ac11d_after_confirm_and_scoring_qr_needs_sign_off_then_works(flow):
    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.extract(job)
    assert flow.confirm(job, a)["status"] == "scoring"
    assert flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=flow.h(a)).status_code == 409
    result = flow.score(job)
    assert flow.status(job) == "completed" and result["confirmed"] is True
    flags = {v["test"]: v["flag"] for v in result["lab_values"]}
    assert flags == {"Haemoglobin": "NORMAL", "Serum Sodium": "NORMAL", "Serum Potassium": "NORMAL",
                     "Serum Creatinine": "NORMAL", "Glucose Fasting": "NORMAL"}
    h = flow.h(a)
    r = flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h)
    assert r.status_code == 200 and {v["test"] for v in r.json()["lab_values"]} == set(flags)
    pdf = flow.api.get(f"/api/v1/report/{job}/pdf", headers=h)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["x-signed-off"] == "false"

    unsigned = flow.api.get(f"/reports/{job}/qr", headers=h)
    assert unsigned.status_code == 403 and _code(unsigned) == "NOT_SIGNED_OFF"
    report_id = str(flow.reports(job)[0]["id"])
    early = flow.qr_token(report_id)                       # a token that exists before sign-off still shows nothing
    assert flow.api.get("/reports/preview", params={"token": early}).status_code == 403
    assert flow.sign(job, a).status_code == 201
    qr = flow.api.get(f"/reports/{job}/qr", headers=h)
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/png"
    preview = flow.api.get("/reports/preview", params={"token": early})
    assert preview.status_code == 200 and preview.json()["report_id"] == report_id
    download = flow.api.get("/reports/download", params={"token": early})
    assert download.status_code == 200 and download.headers["content-type"] == "application/pdf"


# ── S1-3: WebSocket ────────────────────────────────────────────────────────────────────────────────────────

def _ws_messages(flow: Flow, job_id: str, uid: str) -> list[dict]:
    from starlette.websockets import WebSocketDisconnect

    out = []
    with flow.api.websocket_connect(f"/ws/{job_id}", subprotocols=["vaidya.bearer", flow.token(uid)]) as ws:
        try:
            while True:
                out.append(ws.receive_json())
        except WebSocketDisconnect:
            pass
    return out


def test_s1_3_websocket_on_an_awaiting_job_sends_status_only_and_closes(flow):
    a = flow.user()
    job = flow.new_job(a, N1)
    flow.extract(job)
    msgs = _ws_messages(flow, job, a)
    assert msgs == [{"job_id": job, "status": "awaiting_review", "progress": 0.5, "step": "Waiting for review"}]


def test_s1_3_websocket_polls_the_database_never_celery(flow, monkeypatch):
    import app.routes.websocket_routes as ws_mod

    def no_celery(*a, **k):
        raise AssertionError("a report job's WebSocket must not read Celery")

    monkeypatch.setattr(ws_mod, "AsyncResult", no_celery)
    monkeypatch.setattr(ws_mod, "POLL_SECONDS", 0.05)
    a = flow.user()
    job = flow.new_job(a, N1)
    seen = []
    real = ws_mod.report_job_message

    async def spy(job_id):
        payload, final = await real(job_id)
        seen.append(payload["status"])
        if len(seen) == 2:                                  # the worker finishes extracting between two polls
            flow.extract(job)
        return payload, final

    monkeypatch.setattr(ws_mod, "report_job_message", spy)
    msgs = _ws_messages(flow, job, a)
    assert [m["status"] for m in msgs][-1] == "awaiting_review" and msgs[0]["status"] == "queued"
    assert all(set(m) == {"job_id", "status", "progress", "step"} for m in msgs)


def test_s1_3_websocket_result_only_for_a_confirmed_completed_job(flow):
    a = flow.user()
    job = flow.completed(a)
    (msg,) = _ws_messages(flow, job, a)
    assert msg["status"] == "completed" and msg["result"]["confirmed"] is True
    legacy, _ = flow.legacy_job(a)
    (msg,) = _ws_messages(flow, legacy, a)
    assert msg["status"] == "completed" and "result" not in msg
    assert msg["result_unavailable"]["code"] == "LEGACY_UNCONFIRMED" and "6.9" not in json.dumps(msg)


def test_websocket_errors_are_generic(flow, monkeypatch):
    import app.routes.websocket_routes as ws_mod

    async def boom(job_id):
        raise RuntimeError("psycopg2.OperationalError: password authentication failed for user vaidya")

    monkeypatch.setattr(ws_mod, "report_job_message", boom)
    a = flow.user()
    job = flow.new_job(a, N1)
    (msg,) = _ws_messages(flow, job, a)
    assert msg["status"] == "ERROR" and msg["error"] == GENERIC_FAILURE
    assert "password" not in json.dumps(msg) and "psycopg2" not in json.dumps(msg)


# ── S1-4: legacy (pre-P2) completed jobs are not results; nothing is deleted ────────────────────────────────

def test_s1_4_legacy_completed_job_is_not_a_result_anywhere(flow):
    from app.services.review import store

    a = flow.user()
    patient = str(uuid.uuid4())
    job, report_id = flow.legacy_job(a, patient_id=patient, signed=True)
    token = flow.qr_token(report_id)                     # a share link minted before P2
    h = flow.h(a)
    reads = {
        "result": flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h),
        "combined": flow.api.get(f"/api/v1/analyze/report/{job}", headers=h),
        "pdf": flow.api.get(f"/api/v1/report/{job}/pdf", headers=h),
        "qr_by_job": flow.api.get(f"/reports/{job}/qr", headers=h),
        "qr_by_report": flow.api.get(f"/reports/{report_id}/qr", headers=h),
    }
    for name, r in reads.items():
        assert r.status_code == 409 and _code(r) == "LEGACY_UNCONFIRMED", (name, r.status_code, r.text)
        assert "6.9" not in _text(r) and "Hyperkal" not in _text(r)
    # Unsigned legacy jobs cannot be signed off now either.
    unsigned, _ = flow.legacy_job(a)
    r = flow.sign(unsigned, a)
    assert r.status_code == 409 and _code(r) == "LEGACY_UNCONFIRMED"
    for path in ("/reports/preview", "/reports/download"):
        r = flow.api.get(path, params={"token": token})
        assert r.status_code == 403 and _code(r) == "NOT_AVAILABLE" and "6.9" not in _text(r)
    assert flow.token_active(token)
    status = flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()
    assert status["status"] == "completed" and status["result"] is None
    assert status["result_unavailable"]["code"] == "LEGACY_UNCONFIRMED"
    body = flow.api.get(f"/api/v1/analyze/report/status/{job}", headers=h).json()
    assert body["result_url"] is None and body["error"]
    with pytest.raises(store.ReviewError) as exc:          # the store the review API wraps ...
        flow.run(lambda db: store.load_extraction(db, job))
    assert exc.value.code == "NO_EXTRACTION" and exc.value.status_code == 409
    for name, call in _review_calls(flow, job, str(uuid.uuid4()), h).items():       # ... and every review route
        r = call()
        assert r.status_code == 409 and _code(r) == "NO_EXTRACTION", (name, r.status_code, r.text)
        assert "6.9" not in _text(r) and "Hyperkal" not in _text(r), name
    assert flow.api.get(f"/patients/{patient}/history", headers=h).status_code == 404
    assert flow.api.get(f"/patients/{patient}/latest", headers=h).status_code == 404
    assert flow.api.get(f"/patients/{patient}/trend/Serum Potassium", headers=h).json()["points"] == []
    # Nothing deleted.
    assert [r["status"] for r in flow.reports(job)] == ["COMPLETED"]
    assert flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"] == 1


# ── S1-5: POST /api/text is gone ───────────────────────────────────────────────────────────────────────────

def test_s1_5_direct_text_pipeline_is_unregistered(flow):
    a = flow.user()
    r = flow.api.post("/api/text", json={"query": "Serum Potassium 6.9 mmol/L"}, headers=flow.h(a))
    assert r.status_code == 404
    assert flow.api.post("/api/text", json={"query": "x"}).status_code == 404


# ── S1-6: a CSV with every row certain still waits for a confirm ────────────────────────────────────────────

def test_s1_6_certain_csv_waits_for_confirm_and_scores_nothing_before(flow):
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, csv=CERTAIN_CSV)
    summary = flow.extract(job)
    assert summary["status"] == "awaiting_review" and summary["needs_review"] == 0
    assert flow.reports(job) == [] and flow.status(job) == "awaiting_review"   # no auto-skip to scoring

    async def state(db):
        job_row = await store.lock_job(db, job)
        ext = await store.load_extraction(db, job)
        rows = await store.load_rows(db, job)
        return store.extraction_counts(rows), store.review_state(job_row.status, ext.confirmed_at, rows)

    counts, review = flow.run(state)
    assert counts["rows"] == 3 and counts["pending_review"] == 0 and review == "ready_to_confirm"
    for name, r in _gated_reads(flow, job, a).items():
        assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_CONFIRMED", name
    flow.confirm(job, a)
    result = flow.score(job)
    assert {v["test"]: v["flag"] for v in result["lab_values"]} == {
        "Haemoglobin": "NORMAL", "Serum Potassium": "NORMAL", "Serum Sodium": "NORMAL"}
    assert all(v["origin"] == "csv" and v["source_page"] is None for v in result["lab_values"])


# ── S1-7 / S1-8: reopen ────────────────────────────────────────────────────────────────────────────────────

def test_s1_7_reopen_before_sign_off_supersedes_the_result_and_reconfirm_replaces_it(flow):
    """Reopen, the K edit and both confirms go through the review API (T13); scoring runs inline."""
    a = flow.user()
    patient = str(uuid.uuid4())
    job = flow.completed(a, patient_id=patient)
    h = flow.h(a)
    (before,) = flow.reports(job)
    assert flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h).status_code == 200
    assert flow.api.get(f"/patients/{patient}/latest", headers=h).status_code == 200

    r = flow.reopen_api(job, a)
    assert r.status_code == 200, r.text
    reopened = _body(r)
    assert reopened == {"job_id": job, "status": "awaiting_review", "revision": 1}       # T11: reopen bumps it
    assert flow.status(job) == "awaiting_review"
    assert [r["status"] for r in flow.reports(job)] == ["SUPERSEDED"]
    assert flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]["confirmed_at"] is None
    for name, r in _gated_reads(flow, job, a).items():
        assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_CONFIRMED", name
    assert flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()["result"] is None
    assert flow.api.get(f"/patients/{patient}/latest", headers=h).status_code == 404   # superseded: not history
    audit = flow.sql("SELECT action FROM audit_logs WHERE resource_id = :j AND action LIKE 'report.extraction.%' "
                     "ORDER BY timestamp", j=job)
    assert [x["action"] for x in audit] == ["report.extraction.confirm", "report.extraction.reopen"]

    k_row = patch_value(flow, job, "Serum Potassium", "6.9", a)          # the clinician fixes K: 4.2 -> 6.9
    stale = flow.confirm_api(job, a, revision=reopened["revision"])    # what they saw before the edit
    assert stale.status_code == 409 and _code(stale) == "REVIEW_CHANGED"
    assert flow.status(job) == "awaiting_review"
    r = flow.confirm_api(job, a)
    assert r.status_code == 202 and _body(r)["status"] == "scoring", r.text
    assert flow.status(job) == "completed"
    result = flow.result(job, a)
    (after,) = flow.reports(job)
    assert after["id"] == before["id"] and after["status"] == "COMPLETED"          # replaced, not duplicated
    k = next(v for v in result["lab_values"] if v["test"] == "Serum Potassium")
    assert (k["flag"], k["result"], k["review_status"], k["row_id"]) == ("CRITICAL_HIGH", 6.9, "edited", k_row)
    assert str(result["risk_label"]).lower() == "critical"
    served = flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h).json()
    assert next(v for v in served["lab_values"] if v["test"] == "Serum Potassium")["result"] == 6.9
    assert flow.sign(job, a).status_code == 201


def test_s1_8_reopen_after_sign_off_is_refused_and_changes_nothing(flow):
    from app.services.review import store

    a = flow.user()
    job = flow.completed(a)
    assert flow.sign(job, a).status_code == 201
    revision, rows_before = flow.revision(job), flow.rows(job)
    with pytest.raises(store.ReviewError) as exc:
        flow.reopen(job, a)
    assert exc.value.code == "ALREADY_SIGNED_OFF" and exc.value.status_code == 409
    r = flow.reopen_api(job, a)                                         # the HTTP half (T13)
    assert r.status_code == 409 and _code(r) == "ALREADY_SIGNED_OFF", r.text
    k = next(row for row in rows_before if row["name_raw"] == "Serum Potassium")
    r = flow.patch(job, {"row_id": str(k["id"]), "version": k["version"]}, a, value_raw="6.9")
    assert r.status_code == 409 and _code(r) == "EXTRACTION_LOCKED"   # a signed report is immutable
    assert flow.status(job) == "completed" and [r["status"] for r in flow.reports(job)] == ["COMPLETED"]
    assert flow.revision(job) == revision and flow.rows(job) == rows_before
    assert flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]["confirmed_at"]
    assert flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=flow.h(a)).status_code == 200


def test_reopen_is_allowed_after_a_scoring_failure_and_refused_elsewhere(flow):
    from app.services.review import store

    a = flow.user()
    awaiting = flow.new_job(a, N1_CERTAIN)
    flow.extract(awaiting)
    with pytest.raises(store.ReviewError) as exc:
        flow.reopen(awaiting, a)
    assert exc.value.code == "REOPEN_NOT_ALLOWED" and flow.status(awaiting) == "awaiting_review"
    flow.confirm(awaiting, a)
    assert store.fail_scoring(awaiting) is True and flow.status(awaiting) == "failed"
    r = flow.api.get(f"/api/v1/jobs/{awaiting}", headers=flow.h(a)).json()
    assert r["status"] == "failed" and r["error"] == GENERIC_FAILURE and r["result"] is None
    assert flow.reopen(awaiting, a)["status"] == "awaiting_review"
    assert sum(1 for row in flow.rows(awaiting) if row["status"] == "accepted") == 5      # rows and edits kept


# ── ownership and auth probes on every gated read ──────────────────────────────────────────────────────────

def test_other_users_admins_and_anonymous_callers_get_404_or_401_on_every_gated_read(flow):
    from starlette.websockets import WebSocketDisconnect

    a, b = flow.user(), flow.user()
    admin = flow.user("admin")
    job = flow.completed(a)
    report_id = str(flow.reports(job)[0]["id"])
    gets = [f"/api/v1/jobs/{job}", f"/api/v1/analyze/report/{job}", f"/api/v1/analyze/report/status/{job}",
            f"/api/v1/analyze/report/report/status/{job}", f"/api/v1/analyze/report/report/result/{job}",
            f"/api/v1/report/{job}/pdf", f"/reports/{job}/qr", f"/reports/{report_id}/qr"]
    for who, headers in (("other user", flow.h(b)), ("admin, not owner", flow.h(admin, "admin"))):
        for path in gets:
            r = flow.api.get(path, headers=headers)
            assert r.status_code == 404, (who, path, r.status_code)
            assert "Serum" not in r.text, (who, path)
    assert flow.sign(job, b).status_code == 404
    for path in gets:
        assert flow.api.get(path).status_code == 401, path
    assert flow.api.post(f"/api/v1/jobs/{job}/sign-off", json={"model_versions": "x"}).status_code == 401
    for protocols, code in ((["vaidya.bearer", flow.token(b)], 4404), (["vaidya.bearer", "garbage"], 4401)):
        with pytest.raises(WebSocketDisconnect) as exc:
            with flow.api.websocket_connect(f"/ws/{job}", subprotocols=protocols) as ws:
                ws.receive_json()
        assert exc.value.code == code
    assert flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"] == 0
    assert [r["status"] for r in flow.reports(job)] == ["COMPLETED"]


def test_admin_sign_off_still_needs_a_confirmed_completed_report(flow):
    a = flow.user()
    admin = flow.user("admin")
    awaiting = flow.new_job(a, N1)
    flow.extract(awaiting)
    r = flow.api.post(f"/api/v1/jobs/{awaiting}/sign-off", json={"model_versions": "x"}, headers=flow.h(admin, "admin"))
    assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_CONFIRMED"
    done = flow.completed(a)
    r = flow.api.post(f"/api/v1/jobs/{done}/sign-off", json={"model_versions": "x"}, headers=flow.h(admin, "admin"))
    assert r.status_code == 201                                              # the existing admin rule (F4)


# ── sign-off on report jobs: DB truth, failed jobs, and the unique-constraint race ──────────────────────────

@pytest.mark.parametrize("stored", ["failed", "low_quality"])
def test_report_sign_off_of_a_failed_job_is_job_not_complete(flow, stored):
    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.sql("UPDATE async_jobs SET status = :s WHERE id = :j", s=stored, j=job)
    r = flow.sign(job, a)
    assert r.status_code == 409 and _code(r) == "JOB_NOT_COMPLETE"


def test_report_sign_off_never_reads_celery(flow, monkeypatch):
    import app.api.v1.routes.signoff as signoff_mod

    class _Success:                                         # Celery claiming success must not matter
        state, result = "SUCCESS", {"status": "completed"}

    monkeypatch.setattr(signoff_mod, "AsyncResult", lambda *a, **k: _Success())
    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.extract(job)
    r = flow.sign(job, a)
    assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_CONFIRMED"


def test_concurrent_duplicate_sign_off_hits_the_unique_constraint_and_is_409(flow, monkeypatch):
    """The fast-path pre-check is blinded (as if a concurrent sign-off committed just after it ran): the INSERT
    meets uq_sign_offs_job_id and the route answers 409 ALREADY_SIGNED_OFF, leaving one row and one audit entry."""
    import sqlalchemy

    import app.api.v1.routes.signoff as signoff_mod
    from app.models.sign_off import SignOff

    a = flow.user()
    job = flow.completed(a)
    assert flow.sign(job, a).status_code == 201

    def blind_select(*entities):
        stmt = sqlalchemy.select(*entities)
        return stmt.where(sqlalchemy.false()) if entities == (SignOff,) else stmt

    monkeypatch.setattr(signoff_mod, "select", blind_select)
    r = flow.sign(job, a)
    assert r.status_code == 409 and _code(r) == "ALREADY_SIGNED_OFF"
    assert flow.sql("SELECT count(*) AS n FROM sign_offs WHERE job_id = :j", j=job)[0]["n"] == 1
    audits = flow.sql("SELECT count(*) AS n FROM audit_logs WHERE resource_id = :j AND action = 'report.sign_off'",
                      j=job)
    assert audits[0]["n"] == 1


# ── job status, list and the review queue on DB truth ──────────────────────────────────────────────────────

def test_report_job_reads_never_consult_celery(flow, monkeypatch):
    import app.api.v1.routes.jobs as jobs_mod
    import app.api.v1.routes.reports as reports_mod

    def no_celery(*a, **k):
        raise AssertionError("report jobs must not read Celery")

    for mod in (jobs_mod, reports_mod):
        monkeypatch.setattr(mod, "AsyncResult", no_celery)
    monkeypatch.setattr(jobs_mod, "_live_states", lambda ids: no_celery() if ids else {})
    a = flow.user()
    queued = flow.new_job(a, N1)
    done = flow.completed(a)
    h = flow.h(a)
    expected = {queued: ("queued", 0.0), done: ("completed", 1.0)}
    for job, (status, progress) in expected.items():
        body = flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()
        assert (body["status"], body["progress"]) == (status, progress)
    assert flow.api.get(f"/api/v1/jobs/{done}", headers=h).json()["result"]["confirmed"] is True
    done_status = flow.api.get(f"/api/v1/analyze/report/status/{done}", headers=h).json()
    assert done_status["status"] == "completed" and done_status["result_url"].endswith(done)
    assert flow.api.get(f"/api/v1/analyze/report/{done}", headers=h).json()["confirmed"] is True
    listed = {j["job_id"]: j["status"] for j in flow.api.get("/api/v1/jobs?limit=50", headers=h).json()["jobs"]}
    assert listed == {queued: "queued", done: "completed"}
    flow.sql("UPDATE async_jobs SET status = 'failed' WHERE id = :j", j=queued)
    combined = _body(flow.api.get(f"/api/v1/analyze/report/{queued}", headers=h))
    assert combined == {"status": "failed", "task_id": queued, "id": queued, "error": GENERIC_FAILURE}


def test_job_list_review_queue_is_the_callers_awaiting_report_jobs(flow):
    a, b = flow.user(), flow.user()
    mine = flow.new_job(a, N1)
    flow.extract(mine)
    flow.new_job(a, N1)                                     # queued: not in the queue
    theirs = flow.new_job(b, N1)
    flow.extract(theirs)
    body = flow.api.get("/api/v1/jobs?limit=50", headers=flow.h(a)).json()
    assert [j["job_id"] for j in body["review_queue"]] == [mine] and body["review_queue_total"] == 1
    assert body["review_queue"][0]["status"] == "awaiting_review" and body["total"] == 2


# ── patient history: confirmed results only (S1, SR-08) ────────────────────────────────────────────────────

def test_patient_history_trend_and_compare_show_confirmed_results_only(flow):
    a = flow.user()
    patient = str(uuid.uuid4())
    confirmed = flow.completed(a, patient_id=patient)
    awaiting = flow.new_job(a, N1, patient_id=patient)
    flow.extract(awaiting)
    _legacy, legacy_report = flow.legacy_job(a, patient_id=patient)
    h = flow.h(a)
    history = flow.api.get(f"/patients/{patient}/history", headers=h).json()["history"]
    confirmed_report = str(flow.reports(confirmed)[0]["id"])
    assert [x["report_id"] for x in history] == [confirmed_report]
    trend = flow.api.get(f"/patients/{patient}/trend/Serum Potassium", headers=h).json()
    assert [p["value"] for p in trend["points"]] == [4.2]                  # never the legacy 6.9
    r = flow.api.get(f"/patients/{patient}/compare", params={"current_id": confirmed_report,
                                                              "previous_id": legacy_report}, headers=h)
    assert r.status_code == 404
    admin = flow.user("admin")
    admin_history = flow.api.get(f"/patients/{patient}/history", headers=flow.h(admin, "admin")).json()["history"]
    assert [x["report_id"] for x in admin_history] == [confirmed_report]   # admins see confirmed results only too


def test_sr08_history_reader_returns_only_confirmed_completed_non_superseded_reports_of_the_owner(flow):
    from app.services.review import store

    a, b = flow.user(), flow.user()
    patient = str(uuid.uuid4())
    kept = flow.completed(a, patient_id=patient)
    superseded = flow.completed(a, patient_id=patient)
    flow.reopen(superseded, a)
    flow.legacy_job(a, patient_id=patient)
    flow.completed(b, patient_id=patient)                     # another clinician's confirmed report
    current = flow.new_job(a, N1_CERTAIN, patient_id=patient)
    rows = store.history_reader(patient, current)
    assert [x["report_id"] for x in rows] == [str(flow.reports(kept)[0]["id"])]
    assert store.history_reader(patient, kept) == []        # never the job itself
    assert store.history_reader(patient, None) == []


def test_gate_and_list_predicate_agree_on_every_job_state(flow):
    """``require_confirmed_result`` (async and sync) and ``confirmed_report_clause`` / ``CONFIRMED_REPORT_SQL``
    say the same thing about each report row (the single definition of "a confirmed result")."""
    import psycopg2
    import psycopg2.extras
    from sqlalchemy import select

    from app.core.config import settings
    from app.models.async_job import AsyncJobRecord
    from app.models.report import Report
    from app.services.review import gate

    a = flow.user()
    cases = {"confirmed": flow.completed(a)}
    cases["superseded"] = flow.completed(a)
    flow.reopen(cases["superseded"], a)
    cases["legacy"], _ = flow.legacy_job(a)
    # States the product never writes, seeded to prove the predicate is not looser than the gate.
    cases["scoring_with_row"] = flow.completed(a)
    flow.sql("UPDATE async_jobs SET status = 'scoring' WHERE id = :j", j=cases["scoring_with_row"])
    cases["unstamped"] = flow.completed(a)
    flow.sql("UPDATE report_extractions SET confirmed_at = NULL, confirmed_by = NULL WHERE job_id = :j",
             j=cases["unstamped"])
    cases["completed_superseded_row"] = flow.completed(a)              # gate step 5: the row itself must be COMPLETED
    flow.sql("UPDATE reports SET status = 'SUPERSEDED' WHERE celery_task_id = :j", j=cases["completed_superseded_row"])
    expected = {"confirmed": True, "superseded": False, "legacy": False, "scoring_with_row": False,
                "unstamped": False, "completed_superseded_row": False}

    async def via_async(db):
        out = {}
        for name, job_id in cases.items():
            job = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job_id))).scalar_one()
            try:
                await gate.require_confirmed_result(db, job)
                gated = True
            except gate.GateRefusal:
                gated = False
            listed = (await db.execute(select(Report.id).where(Report.celery_task_id == job_id,
                                                               gate.confirmed_report_clause()))).first()
            out[name] = (gated, listed is not None)
        return out

    async_view = flow.run(via_async)
    with psycopg2.connect(settings.SYNC_DATABASE_URL) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            for name, job_id in cases.items():
                try:
                    gate.require_confirmed_result_sync(cur, job_id)
                    sync_gated = True
                except gate.GateRefusal:
                    sync_gated = False
                cur.execute(f"SELECT 1 FROM reports r WHERE r.celery_task_id = %s AND {gate.CONFIRMED_REPORT_SQL}",
                            (job_id,))
                sql_listed = cur.fetchone() is not None
                assert async_view[name] == (expected[name], expected[name]), name
                assert (sync_gated, sql_listed) == (expected[name], expected[name]), name


# ── store transitions (CAS under the row lock) ─────────────────────────────────────────────────────────────

def test_store_extraction_transitions_are_idempotent_and_never_overwrite(flow):
    from app.services.review import store
    from app.services.review.extract import ExtractionOutput

    a = flow.user()
    job = flow.new_job(a, N1)
    flow.extract(job)
    ids = [r["id"] for r in flow.rows(job)]
    with pytest.raises(store.InvalidTransition):
        store.begin_extraction(job)                                    # past extraction: the task leaves it alone
    again = store.persist_extraction(job, ExtractionOutput(rows=[]))   # a late retry: rows are not replaced
    assert again["status"] == "awaiting_review" and [r["id"] for r in flow.rows(job)] == ids
    assert store.fail_extraction(job) is False and flow.status(job) == "awaiting_review"

    failed = flow.new_job(a, N1)
    store.begin_extraction(failed)
    store.begin_extraction(failed)                                     # a Celery retry restarts cleanly
    out = store.persist_extraction(failed, ExtractionOutput(status="failed", error_code="FILE_INVALID",
                                                            warnings=["The file is not a valid report."]))
    assert out["status"] == "failed" and flow.rows(failed) == [] and flow.reports(failed) == []


def test_store_scoring_refuses_unconfirmed_stale_or_non_confirmed_results(flow):
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.extract(job)
    good = {"status": "completed", "confirmed": True, "lab_values": [], "risk_label": "low"}
    with pytest.raises(store.InvalidTransition):
        store.complete_scoring(job, good)                              # awaiting_review: not confirmed
    with pytest.raises(store.InvalidTransition):
        store.load_scoring_input(job)
    flow.confirm(job, a)
    with pytest.raises(ValueError):
        store.complete_scoring(job, {**good, "confirmed": False})     # only score_confirmed_rows output
    with pytest.raises(ValueError):
        store.complete_scoring(job, {**good, "status": "failed"})
    with pytest.raises(store.InvalidTransition):
        store.complete_scoring(job, good, expected_revision=flow.revision(job) + 1)   # a stale scoring task
    assert flow.reports(job) == [] and flow.status(job) == "scoring"
    inp = store.load_scoring_input(job)
    assert [r.name_raw for r in inp.rows] == ["Haemoglobin", "Serum Sodium", "Serum Potassium", "Serum Creatinine",
                                              "Glucose Fasting"]
    assert all(r.status == "accepted" and r.row_id for r in inp.rows)


def test_store_scoring_input_excludes_deleted_pending_and_unread_rows(flow):
    """Section 7.6: the only entry point to scoring selects kind=row with status accepted/edited/added. The
    pending row and the 'accepted' unread line below are states the product never writes, seeded to prove the
    filter, not the workflow, keeps them out."""
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.extract(job)
    flow.sql("UPDATE extracted_rows SET status = 'deleted' WHERE job_id = :j AND name_raw = 'Serum Sodium'", j=job)
    flow.confirm(job, a)
    flow.sql("UPDATE extracted_rows SET status = 'pending' WHERE job_id = :j AND name_raw = 'Haemoglobin'", j=job)
    flow.sql("INSERT INTO extracted_rows (id, job_id, row_index, kind, name_raw, specimen, confidence, needs_review, "
             "review_reason, review_codes, origin, status, version, source_text) VALUES (:id, :j, 99, 'unread_line', "
             "'', 'unknown', 1.0, true, 'Line could not be read', CAST('[\"NR-UNREAD\"]' AS json), 'text', "
             "'accepted', 1, 'Serum Calcium 15.1 mg/dL')", id=str(uuid.uuid4()), j=job)
    names = [r.name_raw for r in store.load_scoring_input(job).rows]
    assert names == ["Serum Potassium", "Serum Creatinine", "Glucose Fasting"]


def test_store_confirm_refusals(flow):
    from app.services.review import store

    a = flow.user()
    queued = flow.new_job(a, N1)
    with pytest.raises(store.ReviewError) as exc:
        flow.confirm(queued, a)
    assert exc.value.code == "JOB_NOT_AWAITING_REVIEW"

    n1 = flow.new_job(a, N1)
    flow.extract(n1)
    with pytest.raises(store.ReviewError) as exc:
        flow.confirm(n1, a)
    review_ids = {str(r["id"]) for r in flow.rows(n1) if r["needs_review"]}
    assert exc.value.code == "REVIEW_INCOMPLETE" and exc.value.status_code == 409
    assert exc.value.extra["pending_review"] == 2 and set(exc.value.extra["row_ids"]) == review_ids
    with pytest.raises(store.ReviewError) as exc:
        flow.confirm(n1, a, revision=flow.revision(n1) + 1)
    assert exc.value.code == "REVIEW_CHANGED"
    assert flow.status(n1) == "awaiting_review" and all(r["status"] == "pending" for r in flow.rows(n1))

    empty = flow.new_job(a, N1_CERTAIN)
    flow.extract(empty)
    flow.sql("UPDATE extracted_rows SET status = 'deleted' WHERE job_id = :j", j=empty)
    with pytest.raises(store.ReviewError) as exc:
        flow.confirm(empty, a)
    assert exc.value.code == "NOTHING_TO_CONFIRM"

    legacy, _ = flow.legacy_job(a)
    with pytest.raises(store.ReviewError) as exc:
        flow.confirm(legacy, a, revision=0)
    assert exc.value.code == "NO_EXTRACTION"


def test_store_confirm_audits_implicit_accepts_and_a_failed_dispatch_reverts(flow):
    from app.services.review import store

    a, confirmer = flow.user(), flow.user()
    job = flow.new_job(a, N1_CERTAIN)
    flow.extract(job)
    rev = flow.revision(job)
    assert flow.confirm(job, confirmer) == {"job_id": job, "status": "scoring", "revision": rev}
    ext = flow.sql("SELECT confirmed_by, confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]
    assert str(ext["confirmed_by"]) == confirmer and ext["confirmed_at"] is not None
    edits = flow.sql("SELECT row_id, user_id, field, old_value, new_value FROM extraction_edits WHERE job_id = :j",
                     j=job)
    assert len(edits) == 5 and {str(e["row_id"]) for e in edits} == {str(r["id"]) for r in flow.rows(job)}
    assert {(str(e["user_id"]), e["field"], e["old_value"], e["new_value"]) for e in edits} == {
        (confirmer, "status", '"pending"', '"accepted"')}
    assert all(r["status"] == "accepted" and r["version"] == 2 for r in flow.rows(job))

    flow.run(lambda db: store.revert_confirmation(db, job, confirmer))   # the scoring dispatch raised
    assert flow.status(job) == "awaiting_review"
    assert flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]["confirmed_at"] is None
    assert flow.confirm(job, confirmer, revision=rev)["status"] == "scoring"   # the retry quotes the same revision


def test_review_state_and_counts(flow):
    from app.services.review import store

    a = flow.user()
    job = flow.new_job(a, N1)

    async def snapshot(db):
        j = await store.lock_job(db, job)
        e = await store.load_extraction(db, job)
        rows = await store.load_rows(db, job)
        return store.review_state(j.status, e.confirmed_at, rows), store.extraction_counts(rows)

    assert flow.run(snapshot)[0] == "not_ready"
    flow.extract(job)
    state, counts = flow.run(snapshot)
    assert state == "needs_review"
    assert counts == {"rows": 7, "unread_lines": 0, "needs_review": 2, "pending_review": 2, "accepted": 0,
                      "edited": 0, "added": 0, "deleted": 0}
    flow.sql("UPDATE extracted_rows SET status = 'deleted' WHERE job_id = :j AND needs_review", j=job)
    state, counts = flow.run(snapshot)
    assert state == "ready_to_confirm" and counts["pending_review"] == 0 and counts["deleted"] == 2
    flow.confirm(job, a)
    assert flow.run(snapshot)[0] == "confirmed"


def test_store_async_cas_refuses_a_lost_race_and_a_forbidden_transition(flow):
    from sqlalchemy import select

    from app.models.async_job import AsyncJobRecord
    from app.services.review import states, store

    a = flow.user()
    job = flow.new_job(a, N1_CERTAIN)                  # queued in the database

    async def lost_race(db):
        rec = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job))).scalar_one()
        await store._cas(db, rec, (states.AWAITING_REVIEW,), states.SCORING)    # the row is not awaiting_review

    with pytest.raises(store.ReviewError) as exc:
        flow.run(lost_race)
    assert exc.value.code == "INVALID_TRANSITION" and flow.status(job) == "queued"

    async def forbidden(db):
        rec = (await db.execute(select(AsyncJobRecord).where(AsyncJobRecord.id == job))).scalar_one()
        await store._cas(db, rec, (states.QUEUED,), states.COMPLETED)

    with pytest.raises(states.InvalidTransition):
        flow.run(forbidden)
    assert flow.status(job) == "queued"


# ═════════════════════════════════════════════════════════════════════════════════════════════════════════════
# T13: the review API over HTTP (plans/P2.md sections 4.2-4.8): AC-1.2..AC-1.5, AC-1.7, S1-2, S9, ST-*, PG-*.
#
# Uploads go through POST /api/v1/analyze/report/lab and the extraction and scoring tasks run inline through the
# dispatch seam, so every step below is the product's own path. Clinical expectations (adult male 45) as above,
# plus: TLC 7.2 x10^3/uL is inside 4.0-11.0 (normal); serum calcium 9.1 mg/dL is inside 8.5-10.5 (normal);
# serum calcium 15.1 mg/dL is above every institutional calcium critical limit (typically 12-14 mg/dL).
# ═════════════════════════════════════════════════════════════════════════════════════════════════════════════

EXTRACTION_KEYS = {"job_id", "status", "review_state", "revision", "file_kind", "page_count", "pages", "patient",
                   "warnings", "notes", "counts", "unread_lines", "review_all", "rows", "confirmed_at",
                   "confirmed_by"}
ROW_KEYS = {"row_id", "row_index", "kind", "status", "version", "name_raw", "analyte_key", "analyte_display",
            "value_raw", "value_num", "qualifier", "text_value", "unit_raw", "ref_low", "ref_high", "ref_text",
            "printed_flag", "specimen", "confidence", "needs_review", "review_codes", "review_reason", "origin",
            "source_page", "source_bbox", "source_text", "edits"}
EDIT_KEYS = {"field", "old_value", "new_value", "at", "user_id", "username"}
WRITE_KEYS = {"job_id", "row", "revision", "review_state", "counts", "warnings"}
# Never in a pre-confirm response (S1-2): the engine's preliminary verdict and anything computed from it.
PRE_CONFIRM_FORBIDDEN = {"prelim_flag", "flag", "risk_label", "risk_score", "anomalies", "critical_alerts",
                         "explanation", "plain_language_summary", "shap_values", "result", "lab_values"}
UNREAD_CALCIUM = "Serum Calcium 9,1 mg/dL 8.5 - 10.5"           # a decimal comma: the tokenizer cannot read it
_VOLATILE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}"
                       r"|\d{4}-\d{2}-\d{2}[T ][0-9:.+Z-]+", re.I)


@pytest.fixture
def review(flow, monkeypatch, tmp_path):
    """``flow`` with uploads and page renders kept in this test's tmp_path."""
    import app.api.v1.routes.reports as reports_mod
    from app.services.review import pages

    monkeypatch.setattr(reports_mod, "UPLOAD_ROOT", tmp_path / "uploads")
    monkeypatch.setattr(pages, "CACHE_ROOT", tmp_path / "pages")
    return flow


def _scrub(text: str) -> str:
    """Drop ids, digests and timestamps: their digit runs are not results."""
    return _VOLATILE.sub("", text)


def _keys_everywhere(obj) -> set:
    if isinstance(obj, dict):
        return set(obj) | set().union(*(_keys_everywhere(v) for v in obj.values()))
    if isinstance(obj, list):
        return set().union(*(_keys_everywhere(v) for v in obj)) if obj else set()
    return set()


def _review_calls(flow: Flow, job_id: str, row_id: str, headers: dict) -> dict:
    """Every new review endpoint, called with a body that would succeed for the owner of an awaiting job."""
    from app.workers import dispatch

    base = f"/api/v1/jobs/{job_id}"

    def confirm():
        with dispatch.inline():
            return flow.api.post(f"{base}/extraction/confirm", json={"revision": 0}, headers=headers)

    return {
        "GET extraction": lambda: flow.api.get(f"{base}/extraction", headers=headers),
        "GET page": lambda: flow.api.get(f"{base}/pages/1.png", headers=headers),
        "PATCH row": lambda: flow.api.patch(f"{base}/extraction/rows/{row_id}",
                                            json={"version": 1, "value_raw": "6.9"}, headers=headers),
        "POST row": lambda: flow.api.post(f"{base}/extraction/rows", headers=headers,
                                          json={"name_raw": "Serum Calcium", "value_raw": "15.1",
                                                "unit_raw": "mg/dL", "specimen": "serum"}),
        "confirm": confirm,
        "reopen": lambda: flow.api.post(f"{base}/extraction/reopen", headers=headers),
    }


def _snapshot(flow: Flow, job_id: str) -> tuple:
    rows = [(str(r["id"]), r["status"], r["version"], r["value_raw"]) for r in flow.rows(job_id)]
    edits = flow.sql("SELECT count(*) AS n FROM extraction_edits WHERE job_id = :j", j=job_id)[0]["n"]
    ext = flow.sql("SELECT revision, confirmed_at FROM report_extractions WHERE job_id = :j", j=job_id)[0]
    return flow.status(job_id), rows, edits, ext["revision"], ext["confirmed_at"], len(flow.reports(job_id))


def _n1_reviewed(flow: Flow, uid: str, *, k_value: str | None = None, patient_id: str | None = None) -> str:
    """Upload N1, delete the platelet row (critical as read), give TLC its unit, optionally edit K, confirm."""
    job = flow.uploaded(uid, N1, patient_id=patient_id)
    assert flow.patch(job, flow.row(job, uid, "Platelet"), uid, status="deleted").status_code == 200
    assert flow.patch(job, flow.row(job, uid, "Total Leucocyte"), uid, unit_raw="x10^3/uL").status_code == 200
    if k_value is not None:
        patch_value(flow, job, "Serum Potassium", k_value, uid)
    r = flow.confirm_api(job, uid)
    assert r.status_code == 202, r.text
    assert flow.status(job) == "completed"
    return job


def _shared_texts(flow: Flow, job_id: str, uid: str) -> dict:
    """Everything a result reaches after confirm: the result JSON, reports.parsed_data, the PDF text and the QR
    preview JSON (after sign-off)."""
    import fitz

    result = flow.result(job_id, uid)
    (rep,) = flow.sql("SELECT id, parsed_data, explanation FROM reports WHERE celery_task_id = :j", j=job_id)
    pdf = flow.api.get(f"/api/v1/report/{job_id}/pdf", headers=flow.h(uid))
    assert pdf.status_code == 200
    with fitz.open(stream=pdf.content, filetype="pdf") as doc:
        pdf_text = "\n".join(page.get_text() for page in doc)
    assert flow.sign(job_id, uid).status_code == 201
    preview = flow.api.get("/reports/preview", params={"token": flow.qr_token(str(rep["id"]))})
    assert preview.status_code == 200, preview.text
    return {"result": json.dumps(result), "explanation": str(result.get("explanation") or ""),
            "summary": str(result.get("plain_language_summary") or ""),
            "parsed_data": json.dumps(rep["parsed_data"]), "pdf": pdf_text, "qr_preview": json.dumps(preview.json())}


# ── AC-1.2: confirm waits for every review row; S6 at accept ───────────────────────────────────────────────

def test_ac12_confirm_is_refused_until_every_review_row_is_resolved_and_a_unitless_count_cannot_be_accepted(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1)
    ext = f.extraction(job, a)
    assert (ext["status"], ext["review_state"], ext["file_kind"], ext["page_count"]) == (
        "awaiting_review", "needs_review", "pdf", 1)
    by = {r["name_raw"]: r for r in ext["rows"]}
    assert {n for n, r in by.items() if r["needs_review"]} == {"Platelet Count", "Total Leucocyte Count"}
    plt, tlc = by["Platelet Count"], by["Total Leucocyte Count"]
    assert "NR-CRITICAL" in plt["review_codes"] and "NR-UNIT" in tlc["review_codes"]

    # AC-1.2-a: both review rows pending
    r = f.confirm_api(job, a)
    assert r.status_code == 409 and _code(r) == "REVIEW_INCOMPLETE", r.text
    assert r.json()["error"]["pending_review"] == 2
    assert set(r.json()["error"]["row_ids"]) == {plt["row_id"], tlc["row_id"]}

    # AC-1.2-b: one left
    r = f.patch(job, plt, a, status="accepted")
    assert r.status_code == 200 and r.json()["row"]["status"] == "accepted" and r.json()["counts"]["pending_review"] == 1
    r = f.confirm_api(job, a)
    assert r.status_code == 409 and r.json()["error"]["pending_review"] == 1
    assert r.json()["error"]["row_ids"] == [tlc["row_id"]]

    # AC-1.2-c (S6): 7.2 is normal in x10^3/uL and impossible in /uL, so it is never accepted on an assumed unit,
    # neither by "accept" nor by re-typing the value without one.
    r = f.patch(job, tlc, a, status="accepted")
    assert r.status_code == 422 and _code(r) == "UNIT_REQUIRED", r.text
    r = f.patch(job, tlc, a, value_raw="7.20")
    assert r.status_code == 422 and _code(r) == "UNIT_REQUIRED", r.text
    still = f.row(job, a, "Total Leucocyte")
    assert (still["status"], still["version"], still["unit_raw"], still["edits"]) == ("pending", tlc["version"], None, [])

    # AC-1.2-d: the unit makes it reviewable; confirm is accepted and the confirmed rows are scored
    r = f.patch(job, tlc, a, unit_raw="x10^3/uL")
    assert r.status_code == 200, r.text
    body = _body(r)
    assert set(body) == WRITE_KEYS and body["row"]["status"] == "edited" and body["row"]["unit_raw"] == "x10^3/uL"
    assert body["review_state"] == "ready_to_confirm" and body["counts"]["pending_review"] == 0
    r = f.confirm_api(job, a)
    assert r.status_code == 202, r.text
    assert _body(r) == {"job_id": job, "status": "scoring", "revision": body["revision"],
                        "poll_url": f"/api/v1/jobs/{job}"}
    assert f.status(job) == "completed"
    flags = {v["test"]: v["flag"] for v in f.result(job, a)["lab_values"]}
    assert flags["Total Leucocyte Count"] == "NORMAL"              # 7.2 x10^3/uL inside 4.0-11.0
    assert flags["Platelet Count"] == "CRITICAL_LOW"               # accepted as read: 12 x10^3/uL is critical
    assert f.extraction(job, a)["review_state"] == "confirmed"


def test_ac12e_an_unread_line_blocks_confirm_until_it_is_dismissed(review):
    from app.services.lab_engine.tokenizer import parse_report_text_traced

    lines = N1_CERTAIN + [UNREAD_CALCIUM]
    assert [u.text for u in parse_report_text_traced("\n".join(lines)).unread] == [UNREAD_CALCIUM]   # precondition
    f = review
    a = f.user()
    job = f.uploaded(a, lines)
    ext = f.extraction(job, a)
    (line,) = [r for r in ext["rows"] if r["kind"] == "unread_line"]
    assert ext["unread_lines"] == [line["row_id"]] and ext["counts"]["pending_review"] == 1
    assert (line["review_codes"], line["source_text"], line["source_page"]) == (["NR-UNREAD"], UNREAD_CALCIUM, 1)
    r = f.confirm_api(job, a)
    assert r.status_code == 409 and _code(r) == "REVIEW_INCOMPLETE" and r.json()["error"]["row_ids"] == [line["row_id"]]
    r = f.patch(job, line, a, status="accepted")                  # an unread line is converted or dismissed
    assert r.status_code == 422 and _code(r) == "INVALID_TRANSITION"
    r = f.patch(job, line, a, status="deleted")
    assert r.status_code == 200 and r.json()["row"]["status"] == "deleted"
    r = f.confirm_api(job, a)
    assert r.status_code == 202, r.text
    assert all("alcium" not in v["test"] for v in f.result(job, a)["lab_values"])


def test_an_unread_line_converted_into_a_row_keeps_its_provenance_and_is_scored(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN + [UNREAD_CALCIUM])
    line = next(r for r in f.extraction(job, a)["rows"] if r["kind"] == "unread_line")
    r = f.patch(job, line, a, name_raw="Serum Calcium", specimen="serum")
    assert r.status_code == 422 and _code(r) == "VALUE_REQUIRED"          # a converted line needs a value ...
    r = f.patch(job, line, a, name_raw="Serum Calcium", value_raw="9.1", unit_raw="mg/dL")
    assert r.status_code == 422 and _code(r) == "SPECIMEN_REQUIRED"       # ... and a specimen (S5)
    r = f.patch(job, line, a, name_raw="Serum Calcium", value_raw="9.1", unit_raw="mg/dL", ref_text="8.5 - 10.5",
                specimen="serum")
    assert r.status_code == 200, r.text
    row = r.json()["row"]
    assert (row["kind"], row["status"], row["value_num"], row["ref_low"], row["ref_high"]) == (
        "row", "edited", 9.1, 8.5, 10.5)
    assert row["analyte_key"] is not None and r.json()["warnings"] == []
    for k in ("source_page", "source_bbox", "source_text", "origin", "confidence", "review_codes"):
        assert row[k] == line[k], k                                      # provenance kept (S9)
    assert {e["field"] for e in row["edits"]} == {"kind", "name_raw", "value_raw", "unit_raw", "ref_low",
                                                  "ref_high", "ref_text", "specimen"}
    kind_edit = next(e for e in row["edits"] if e["field"] == "kind")
    assert (kind_edit["old_value"], kind_edit["new_value"]) == ("unread_line", "row")
    assert r.json()["review_state"] == "ready_to_confirm"
    assert f.confirm_api(job, a).status_code == 202
    ca = next(v for v in f.result(job, a)["lab_values"] if v["test"] == "Serum Calcium")
    assert (ca["result"], ca["flag"], ca["review_status"], ca["row_id"]) == (9.1, "NORMAL", "edited", line["row_id"])
    assert ca["source_text"] == UNREAD_CALCIUM and ca["source_page"] == 1


def test_h2_unitless_count_cannot_be_added_or_converted_without_a_unit(review):
    """T20 H2 (S6). Total Leucocyte Count 7.2 with no unit is a normal count read as x10^3/uL and an impossible one
    read as /uL; the engine assumes /uL for a unit-less count and raises "severe leukopenia". So the result must not
    be added, or an unread line converted into it, without a unit; with the unit it is scored NORMAL (registry
    4.0-11.0 x10^3/uL) and the all-normal N1 subset raises no alert."""
    from app.services.lab_engine import analyze_lab_rows
    from app.services.lab_engine.models import ParsedRow

    pre = analyze_lab_rows([ParsedRow(name="Total Leucocyte Count", value=7.2, specimen="serum")], "male", 45).rows[0]
    assert pre.flag == "CRITICAL_LOW" and "assumed" in pre.note           # precondition: the assumed unit
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN + [UNREAD_CALCIUM])
    revision = f.extraction(job, a)["revision"]
    r = f.add_row(job, a, name_raw="Total Leucocyte Count", value_raw="7.2", specimen="serum")
    assert r.status_code == 422 and _code(r) == "UNIT_REQUIRED", r.text
    assert f.extraction(job, a)["revision"] == revision and len(f.rows(job)) == 6     # nothing was written
    line = next(r for r in f.extraction(job, a)["rows"] if r["kind"] == "unread_line")
    r = f.patch(job, line, a, name_raw="Total Leucocyte Count", value_raw="7.2", specimen="serum")
    assert r.status_code == 422 and _code(r) == "UNIT_REQUIRED", r.text
    potassium = next(r for r in f.extraction(job, a)["rows"] if r["name_raw"] == "Serum Potassium")
    r = f.patch(job, potassium, a, unit_raw="")                            # clearing a printed unit is refused too
    assert r.status_code == 422 and _code(r) == "UNIT_REQUIRED", r.text
    r = f.patch(job, line, a, name_raw="Total Leucocyte Count", value_raw="7.2", unit_raw="x10^3/uL",
                specimen="serum")
    assert r.status_code == 200, r.text
    assert f.confirm_api(job, a).status_code == 202
    result = f.result(job, a)
    tlc = next(v for v in result["lab_values"] if v["test"] == "Total Leucocyte Count")
    assert tlc["flag"] == "NORMAL" and result["critical_alerts"] == []


def test_m1_a_value_typed_with_its_unit_is_refused_and_the_row_is_unchanged(review):
    """T20 M1. "6.9 mmol/L" in the value field used to become a word result: K scored UNKNOWN and no alert, although
    6.9 mmol/L is above Table C's 6.0-6.5 guard band. The refusal names the field to use; the row is untouched."""
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    k = next(r for r in f.extraction(job, a)["rows"] if r["name_raw"] == "Serum Potassium")
    r = f.patch(job, k, a, value_raw="6.9 mmol/L")
    assert r.status_code == 422 and _code(r) == "INVALID_VALUE", r.text
    assert "number only" in r.json()["error"]["message"]
    after = next(r for r in f.extraction(job, a)["rows"] if r["row_id"] == k["row_id"])
    assert (after["value_raw"], after["version"], after["status"], after["edits"]) == ("4.2", k["version"], "pending", [])


# ── AC-1.3: an edit changes the result ─────────────────────────────────────────────────────────────────────

def test_ac13a_control_potassium_as_read_is_normal_and_nothing_is_critical(review):
    f = review
    a = f.user()
    result = f.result(_n1_reviewed(f, a), a)
    k = next(v for v in result["lab_values"] if v["test"] == "Serum Potassium")
    assert (k["result"], k["flag"], k["review_status"]) == (4.2, "NORMAL", "accepted")   # 4.2 in 3.5-5.1
    assert result["critical_alerts"] == [] and str(result["risk_label"]).lower() != "critical"


def test_ac13b_editing_potassium_to_a_critical_value_makes_the_result_critical(review):
    f = review
    a = f.user()
    result = f.result(_n1_reviewed(f, a, k_value="6.9"), a)
    k = next(v for v in result["lab_values"] if v["test"] == "Serum Potassium")
    assert (k["result"], k["flag"], k["review_status"]) == (6.9, "CRITICAL_HIGH", "edited")   # above 6.0-6.5
    assert any("otassium" in a_["test"] for a_ in result["critical_alerts"])
    assert str(result["risk_label"]).lower() == "critical"
    assert all(v["result"] != 4.2 for v in result["lab_values"] if "otassium" in v["test"])


# ── AC-1.4: deleted rows reach nothing ─────────────────────────────────────────────────────────────────────

def test_ac14ac_a_deleted_critical_row_is_absent_from_every_output_history_and_trend(review):
    f = review
    a = f.user()
    patient = str(uuid.uuid4())
    job = _n1_reviewed(f, a, patient_id=patient)
    result = f.result(job, a)
    assert not any("latelet" in v["test"] for v in result["lab_values"])
    assert not any("latelet" in str(x) for x in result.get("anomalies") or [])
    assert result["critical_alerts"] == [] and str(result["risk_label"]).lower() != "critical"   # only critical gone
    for name, text in _shared_texts(f, job, a).items():
        clean = _scrub(text)
        assert "12000" not in clean and "12,000" not in clean, name
        assert "latelet" not in clean, name
    # AC-1.4-c
    history = f.api.get(f"/patients/{patient}/history", headers=f.h(a)).json()["history"]
    assert history and "latelet" not in json.dumps(history)
    for name in ("Platelet Count", "platelets"):
        assert f.api.get(f"/patients/{patient}/trend/{name}", headers=f.h(a)).json()["points"] == []


def test_ac14b_a_manual_row_added_then_deleted_never_reaches_the_result(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    r = f.add_row(job, a, name_raw="Serum Calcium", value_raw="15.1", unit_raw="mg/dL", specimen="serum")
    assert r.status_code == 201, r.text
    body = _body(r)
    added = body["row"]
    assert set(body) == WRITE_KEYS and set(added) == ROW_KEYS and body["warnings"] == []
    assert (added["kind"], added["origin"], added["status"], added["confidence"], added["needs_review"]) == (
        "row", "manual", "added", 1.0, False)
    assert added["source_page"] is None and added["source_bbox"] is None and added["source_text"] is None
    assert added["row_index"] == 5 and added["analyte_key"] is not None
    assert {(e["field"], e["old_value"], e["new_value"]) for e in added["edits"]} == {
        ("name_raw", None, "Serum Calcium"), ("value_raw", None, "15.1"), ("unit_raw", None, "mg/dL"),
        ("specimen", None, "serum"), ("status", None, "added")}
    r = f.patch(job, added, a, status="deleted")
    assert r.status_code == 200 and r.json()["row"]["status"] == "deleted"
    assert f.confirm_api(job, a).status_code == 202
    result = f.result(job, a)
    seen = {v.get("row_id") for v in result["lab_values"]} | {m for v in result["lab_values"]
                                                              for m in v.get("merged_row_ids") or []}
    assert added["row_id"] not in seen and len(result["lab_values"]) == 5
    assert str(result["risk_label"]).lower() != "critical" and result["critical_alerts"] == []
    for name, text in _shared_texts(f, job, a).items():
        assert "alcium" not in text and "15.1" not in _scrub(text), name


def test_manual_rows_need_a_specimen_and_a_value_and_restore_to_added(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    revision = f.extraction(job, a)["revision"]
    for fields, code in (({"name_raw": "Urine Sodium", "value_raw": "38", "unit_raw": "mmol/L"}, "SPECIMEN_REQUIRED"),
                         ({"name_raw": "Serum Calcium", "value_raw": "9.1", "specimen": "unknown"}, "SPECIMEN_REQUIRED"),
                         ({"name_raw": "Serum Calcium", "specimen": "serum"}, "VALUE_REQUIRED"),
                         ({"value_raw": "9.1", "specimen": "serum"}, "NAME_REQUIRED"),
                         ({"name_raw": "Serum Calcium", "value_raw": "9,1", "specimen": "serum"}, "INVALID_VALUE"),
                         ({"name_raw": "Serum Calcium", "value_raw": "9.1", "specimen": "serum", "ref_low": 10.5,
                           "ref_high": 8.5}, "INVALID_RANGE"),
                         ({"name_raw": "Serum Calcium", "value_raw": "9.1", "specimen": "serum",
                           "analyte_key": "calcium"}, "VALIDATION_ERROR")):
        r = f.add_row(job, a, **fields)
        assert r.status_code == 422 and _code(r) == code, (fields, r.text)
    assert f.extraction(job, a)["revision"] == revision and len(f.rows(job)) == 5
    r = f.add_row(job, a, name_raw="Xyloquant Index", value_raw="85", unit_raw="ug/dL", ref_text="60 - 120",
                  specimen="serum")
    assert r.status_code == 201 and r.json()["warnings"] == [
        "Test name not recognised; it will be scored only against the range you enter."]
    row = r.json()["row"]
    assert (row["analyte_key"], row["ref_low"], row["ref_high"]) == (None, 60.0, 120.0)
    deleted = f.patch(job, row, a, status="deleted").json()["row"]
    restored = f.patch(job, deleted, a, status="pending")
    assert restored.status_code == 200 and restored.json()["row"]["status"] == "added"


def test_a_range_typed_as_text_is_scored_from_the_text_even_when_the_form_posts_null_bounds(review):
    """A form posts ref_low/ref_high/ref_text together. "null bounds + a range text" must not leave a row that
    shows "3.5 - 4.5" but is scored without a numeric range."""
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    k = f.row(job, a, "Serum Potassium")
    r = f.patch(job, k, a, ref_low=None, ref_high=None, ref_text="3.5 - 4.0")
    assert r.status_code == 200, r.text
    assert (r.json()["row"]["ref_low"], r.json()["row"]["ref_high"], r.json()["row"]["ref_text"]) == (
        3.5, 4.0, "3.5 - 4.0")
    r = f.add_row(job, a, name_raw="Serum Calcium", value_raw="11.2", unit_raw="mg/dL", ref_low=None,
                  ref_high=None, ref_text="8.5 - 10.5", specimen="serum")
    assert r.status_code == 201 and (r.json()["row"]["ref_low"], r.json()["row"]["ref_high"]) == (8.5, 10.5)
    r = f.add_row(job, a, name_raw="Serum Magnesium", value_raw="2.0", unit_raw="mg/dL", ref_low=1.7, ref_high=2.2,
                  specimen="serum")
    assert r.status_code == 201 and r.json()["row"]["ref_text"]                # text formatted from the bounds
    assert f.confirm_api(job, a).status_code == 202
    flags = {v["test"]: v["flag"] for v in f.result(job, a)["lab_values"]}
    assert flags["Serum Potassium"] == "HIGH"           # 4.2 above the edited 3.5-4.0, far from any critical limit
    assert flags["Serum Calcium"] == "HIGH"             # 11.2 above 8.5-10.5, below every calcium critical limit
    assert flags["Serum Magnesium"] == "NORMAL"         # 2.0 inside 1.7-2.2


# ── AC-1.5 / S9: the audit trail ───────────────────────────────────────────────────────────────────────────

def test_ac15a_a_value_edit_is_one_audit_row_with_user_and_time(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    k = f.row(job, a, "Serum Potassium")
    revision = f.extraction(job, a)["revision"]
    t = datetime.now(timezone.utc)
    r = f.patch(job, k, a, value_raw="6.9")
    assert r.status_code == 200, r.text
    edits = f.sql("SELECT row_id, user_id, field, old_value, new_value, at FROM extraction_edits WHERE job_id = :j",
                  j=job)
    assert len(edits) == 1
    (e,) = edits
    assert (str(e["row_id"]), str(e["user_id"]), e["field"], e["old_value"], e["new_value"]) == (
        k["row_id"], a, "value_raw", '"4.2"', '"6.9"')                  # JSON-encoded scalars (T11 decision)
    assert t - timedelta(seconds=5) <= e["at"] <= t + timedelta(seconds=5)
    shown = f.row(job, a, "Serum Potassium")
    assert (shown["status"], shown["version"], shown["value_num"]) == ("edited", k["version"] + 1, 6.9)
    (edit,) = shown["edits"]
    assert set(edit) == EDIT_KEYS
    assert (edit["field"], edit["old_value"], edit["new_value"], edit["user_id"], edit["username"]) == (
        "value_raw", "4.2", "6.9", a, f"t11_{uuid.UUID(a).hex[:12]}")
    assert f.extraction(job, a)["revision"] == revision + 1
    again = f.patch(job, shown, a, value_raw="6.9")                     # no change: nothing written
    assert again.status_code == 200 and again.json()["row"]["version"] == shown["version"]
    assert f.extraction(job, a)["revision"] == revision + 1 and len(f.sql(
        "SELECT id FROM extraction_edits WHERE job_id = :j", j=job)) == 1


def test_ac15b_each_field_and_status_change_is_audited_and_confirm_audits_its_implicit_accepts(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    start = f.extraction(job, a)["revision"]

    def edits_of(row_id):
        return [(e["field"], e["old_value"], e["new_value"]) for e in f.sql(
            "SELECT field, old_value, new_value FROM extraction_edits WHERE row_id = :r ORDER BY at, field",
            r=row_id)]

    glu = f.row(job, a, "Glucose")
    r = f.patch(job, glu, a, name_raw="Fasting Glucose", unit_raw="mg/dl")              # two fields, one PATCH
    assert r.status_code == 200 and r.json()["row"]["status"] == "edited"
    assert edits_of(glu["row_id"]) == [("name_raw", '"Glucose Fasting"', '"Fasting Glucose"'),
                                       ("unit_raw", '"mg/dL"', '"mg/dl"')]
    hb = f.row(job, a, "Haemoglobin")
    hb = f.patch(job, hb, a, status="accepted").json()["row"]
    hb = f.patch(job, hb, a, status="pending").json()["row"]                            # undo an accept
    assert hb["status"] == "pending"
    assert edits_of(hb["row_id"]) == [("status", '"pending"', '"accepted"'), ("status", '"accepted"', '"pending"')]
    na = f.row(job, a, "Serum Sodium")
    na = f.patch(job, na, a, status="deleted").json()["row"]
    na = f.patch(job, na, a, status="pending").json()["row"]                            # restore
    assert na["status"] == "pending"
    glu = f.row(job, a, "Fasting Glucose")
    glu = f.patch(job, glu, a, status="deleted").json()["row"]
    glu = f.patch(job, glu, a, status="pending").json()["row"]
    assert glu["status"] == "edited"                                                    # it has field edits
    r = f.patch(job, glu, a, status="accepted")                                         # edited -> accepted: no
    assert r.status_code == 422 and _code(r) == "INVALID_TRANSITION"
    r = f.patch(job, hb, a, status="pending")                                           # pending -> pending: no
    assert r.status_code == 422 and _code(r) == "INVALID_TRANSITION"
    r = f.patch(job, glu, a, status="maybe")
    assert r.status_code == 422 and _code(r) == "INVALID_TRANSITION"
    assert f.extraction(job, a)["revision"] == start + 7                                 # one per accepted write

    before = {str(e["id"]) for e in f.sql("SELECT id FROM extraction_edits WHERE job_id = :j", j=job)}
    assert f.confirm_api(job, a).status_code == 202
    implicit = [e for e in f.sql("SELECT id, row_id, user_id, field, old_value, new_value FROM extraction_edits "
                                 "WHERE job_id = :j", j=job) if str(e["id"]) not in before]
    names = {str(r["id"]): r["name_raw"] for r in f.rows(job)}
    assert {names[str(e["row_id"])] for e in implicit} == {"Haemoglobin", "Serum Sodium", "Serum Potassium",
                                                           "Serum Creatinine"}            # the rows still pending
    assert {(str(e["user_id"]), e["field"], e["old_value"], e["new_value"]) for e in implicit} == {
        (a, "status", '"pending"', '"accepted"')}


def test_ac15c_no_code_path_updates_or_deletes_an_audit_row():
    pattern = re.compile(r"\bupdate\s*\(\s*ExtractionEdit\b|\bdelete\s*\(\s*ExtractionEdit\b"
                         r"|\bupdate\s+extraction_edits\b|\bdelete\s+from\s+extraction_edits\b", re.I)
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text()
        if pattern.search(text):
            offenders.append(str(path))
        if ("ExtractionEdit" in text or "extraction_edits" in text) and re.search(r"\.delete\s*\(", text):
            offenders.append(f"{path} (.delete)")
    assert offenders == []
    writers = {str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*.py")
               if re.search(r"(?<!class )\bExtractionEdit\(", p.read_text())}
    assert writers == {"app/services/review/store.py"}                 # the scan sees the only writer


# ── AC-1.7 / S11: ownership and auth on every new endpoint ─────────────────────────────────────────────────

def test_ac17acd_other_users_admins_and_anonymous_callers_cannot_touch_a_review(review):
    f = review
    a, b = f.user(), f.user()
    admin = f.user("admin")
    awaiting = f.uploaded(a, N1_CERTAIN)
    done = f.completed(a)
    for job in (awaiting, done):
        row_id = f.row(job, a, "Serum Potassium")["row_id"]
        before = _snapshot(f, job)
        for who, headers, expected in (("other user", f.h(b), 404), ("admin, not owner", f.h(admin, "admin"), 404),
                                       ("anonymous", {}, 401)):
            for name, call in _review_calls(f, job, row_id, headers).items():
                r = call()
                assert r.status_code == expected, (who, name, r.status_code, r.text)
                assert "Serum" not in r.text and "4.2" not in _scrub(r.text), (who, name)
                assert r.headers.get("cache-control") == "no-store", (who, name)
        assert _snapshot(f, job) == before                                  # nothing changed
    # The owner's identical calls do work (the probes above are not vacuous).
    owner = _review_calls(f, awaiting, f.row(awaiting, a, "Serum Potassium")["row_id"], f.h(a))
    assert owner["GET extraction"]().status_code == 200 and owner["GET page"]().status_code == 200
    assert owner["PATCH row"]().status_code == 200 and owner["POST row"]().status_code == 201
    assert _review_calls(f, done, "x", f.h(a))["reopen"]().status_code == 200


def test_ac17b_a_row_of_another_job_is_404_even_on_the_callers_own_job(review):
    f = review
    a, b = f.user(), f.user()
    theirs = f.uploaded(a, N1_CERTAIN)
    mine = f.uploaded(b, N1_CERTAIN)
    k = f.row(theirs, a, "Serum Potassium")
    before = _snapshot(f, theirs)
    for row_id in (k["row_id"], str(uuid.uuid4()), "not-a-row-id"):
        r = f.api.patch(f"/api/v1/jobs/{mine}/extraction/rows/{row_id}", json={"version": 1, "value_raw": "6.9"},
                        headers=f.h(b))
        assert r.status_code == 404 and _code(r) == "ROW_NOT_FOUND", (row_id, r.text)
    assert _snapshot(f, theirs) == before


def test_ac17e_image_and_claim_jobs_are_404_on_the_review_endpoints(review):
    f = review
    a = f.user()
    for pipeline_ in ("image", "claim"):
        job = str(uuid.uuid4())
        f.sql("INSERT INTO async_jobs (id, user_id, org_id, pipeline, status, created_at) "
              "VALUES (:j, :u, :u, :p, 'completed', now())", j=job, u=a, p=pipeline_)
        unknown = _review_calls(f, str(uuid.uuid4()), str(uuid.uuid4()), f.h(a))
        for name, call in _review_calls(f, job, str(uuid.uuid4()), f.h(a)).items():
            r, missing = call(), unknown[name]()
            assert r.status_code == 404 == missing.status_code, (pipeline_, name, r.status_code, r.text)
            # indistinguishable from a job that does not exist
            assert r.json()["error"]["message"] == missing.json()["error"]["message"] == "Job not found", name


# ── S1-2: nothing computed leaves before confirm ───────────────────────────────────────────────────────────

def test_s1_2_review_responses_carry_only_allowlisted_keys_and_never_the_preliminary_flag(review):
    f = review
    a = f.user()
    up = f.upload(a, N1)
    assert up.status_code == 202
    job = up.json()["job_id"]
    prelim = {r["name_raw"]: r["prelim_flag"] for r in f.rows(job)}
    assert prelim["Platelet Count"] == "CRITICAL_LOW"          # the database holds the engine's verdict (12 x10^3/uL)
    plt = f.row(job, a, "Platelet")
    responses = {"upload": up, "GET extraction": f.api.get(f"/api/v1/jobs/{job}/extraction", headers=f.h(a)),
                 "PATCH": f.patch(job, plt, a, status="accepted"),
                 "POST": f.add_row(job, a, name_raw="Serum Calcium", value_raw="9.1", unit_raw="mg/dL",
                                   specimen="serum"),
                 "confirm 409": f.confirm_api(job, a)}
    assert responses["confirm 409"].status_code == 409
    ext = _body(f.api.get(f"/api/v1/jobs/{job}/extraction", headers=f.h(a)))
    assert set(ext) == EXTRACTION_KEYS
    assert all(set(r) == ROW_KEYS for r in ext["rows"]) and len(ext["rows"]) == 8
    assert all(set(e) == EDIT_KEYS for r in ext["rows"] for e in r["edits"]) and any(r["edits"] for r in ext["rows"])
    assert set(_body(responses["PATCH"])) == WRITE_KEYS == set(_body(responses["POST"]))
    for name, r in responses.items():
        body = r.json()
        assert not (_keys_everywhere(body) & PRE_CONFIRM_FORBIDDEN), (name, _keys_everywhere(body) & PRE_CONFIRM_FORBIDDEN)
        assert "CRITICAL_" not in r.text and "prelim" not in r.text.lower(), name
        if name != "upload":                                    # the review router never lets a cache keep it
            assert r.headers.get("cache-control") == "no-store", name
    reason = next(r for r in ext["rows"] if r["name_raw"] == "Platelet Count")["review_reason"]
    assert "critical" in reason.lower()                       # FR-1.6: the review reason is the only signal


# ── states, versions and revisions ─────────────────────────────────────────────────────────────────────────

def test_st01_rows_are_writable_only_while_awaiting_review(review):
    f = review
    a = f.user()
    queued = f.new_job(a, N1_CERTAIN)
    r = f.add_row(queued, a, name_raw="Serum Calcium", value_raw="9.1", unit_raw="mg/dL", specimen="serum")
    assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_READY"
    job = f.new_job(a, N1_CERTAIN)
    f.extract(job)
    k = next(r for r in f.rows(job) if r["name_raw"] == "Serum Potassium")
    k = {"row_id": str(k["id"]), "version": k["version"]}
    f.confirm(job, a)                                               # scoring, not yet scored
    for state in ("scoring", "completed"):
        if state == "completed":
            f.score(job)
        assert f.status(job) == state
        before = _snapshot(f, job)
        r = f.patch(job, {**k, "version": 2}, a, value_raw="6.9")
        assert r.status_code == 409 and _code(r) == "EXTRACTION_LOCKED", (state, r.text)
        r = f.add_row(job, a, name_raw="Serum Calcium", value_raw="15.1", unit_raw="mg/dL", specimen="serum")
        assert r.status_code == 409 and _code(r) == "EXTRACTION_LOCKED", state
        r = f.confirm_api(job, a)
        assert r.status_code == 409 and _code(r) == "JOB_NOT_AWAITING_REVIEW", state
        assert _snapshot(f, job) == before


def test_st02_a_stale_row_version_and_a_stale_revision_are_refused(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    k = f.row(job, a, "Serum Potassium")
    seen = f.extraction(job, a)["revision"]
    for key, value in (("analyte_key", "sodium"), ("prelim_flag", "NORMAL"), ("kind", "row"), ("needs_review", False),
                       ("confidence", 1.0), ("origin", "manual")):                # server-side only (4.4)
        r = f.patch(job, k, a, **{key: value})
        assert r.status_code == 422 and _code(r) == "VALIDATION_ERROR", key
    r = f.api.patch(f"/api/v1/jobs/{job}/extraction/rows/{k['row_id']}", json={"value_raw": "6.9"}, headers=f.h(a))
    assert r.status_code == 422                                      # the row version is required
    assert f.patch(job, k, a, value_raw="6.9").status_code == 200
    r = f.patch(job, k, a, value_raw="5.0")                          # the version the client loaded is gone
    assert r.status_code == 409 and _code(r) == "ROW_VERSION_CONFLICT" and r.json()["error"]["version"] == 2
    assert f.row(job, a, "Serum Potassium")["value_raw"] == "6.9"
    r = f.confirm_api(job, a, revision=seen)
    assert r.status_code == 409 and _code(r) == "REVIEW_CHANGED" and f.status(job) == "awaiting_review"
    assert f.confirm_api(job, a).status_code == 202


def test_st03_a_failed_scoring_dispatch_undoes_the_confirmation_and_answers_503(review, monkeypatch):
    from app.workers import dispatch

    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    seen = f.extraction(job, a)["revision"]
    real = dispatch.dispatch_scoring

    def broker_down(job_id, revision):
        raise ConnectionError("broker unreachable: redis://secret-host:6379")

    monkeypatch.setattr(dispatch, "dispatch_scoring", broker_down)
    r = f.confirm_api(job, a, revision=seen)
    assert r.status_code == 503 and _code(r) == "SCORING_UNAVAILABLE", r.text
    assert "secret-host" not in r.text and "redis" not in r.text.lower()
    assert f.status(job) == "awaiting_review"
    ext = f.sql("SELECT confirmed_at, confirmed_by FROM report_extractions WHERE job_id = :j", j=job)[0]
    assert ext["confirmed_at"] is None and ext["confirmed_by"] is None
    monkeypatch.setattr(dispatch, "dispatch_scoring", real)
    r = f.confirm_api(job, a, revision=seen)                         # the retry quotes the same revision
    assert r.status_code == 202 and f.status(job) == "completed"


def test_st04_extraction_and_scoring_failures_answer_only_generic_messages(review, monkeypatch, caplog):
    import logging

    from app.services.review import extract as extract_mod
    from app.services.review import scoring as scoring_mod

    f = review
    a = f.user()
    secret = "Serum Potassium 4.2 mmol/L at /srv/secret/MRN-ST04"

    def explode(*args, **kwargs):
        raise RuntimeError(secret)

    caplog.set_level(logging.DEBUG)
    with monkeypatch.context() as m:
        m.setattr(extract_mod, "_extract", explode)
        job = f.uploaded(a, N1)
    assert f.status(job) == "failed"
    status = f.api.get(f"/api/v1/jobs/{job}", headers=f.h(a))
    ext = f.api.get(f"/api/v1/jobs/{job}/extraction", headers=f.h(a))
    assert status.json()["error"] == GENERIC_FAILURE and ext.json()["status"] == "failed"
    assert ext.json()["rows"] == [] and ext.json()["review_state"] == "not_ready"

    done = f.uploaded(a, N1_CERTAIN)
    with monkeypatch.context() as m:
        m.setattr(scoring_mod, "score_confirmed_rows", explode)
        assert f.confirm_api(done, a).status_code == 202
    assert f.status(done) == "failed"
    failed = f.api.get(f"/api/v1/jobs/{done}", headers=f.h(a))
    assert failed.json()["error"] == GENERIC_FAILURE and failed.json()["result"] is None
    for r in (status, ext, failed):
        assert "secret" not in r.text and "Potassium" not in r.text and "MRN" not in r.text
    # Lines written by product code (Celery's own eager tracer logs the exception it was handed; not P2 code).
    logged = "\n".join(rec.getMessage() for rec in caplog.records if rec.name.startswith("app"))
    assert "Extraction failed (RuntimeError)" in logged                 # the check sees the product's lines
    assert "MRN-ST04" not in logged and "/srv/secret" not in logged and "4.2 mmol" not in logged
    assert f.reopen_api(done, a).status_code == 200                     # rows kept; the review can go on


# ── the upload route (section 4.8) ─────────────────────────────────────────────────────────────────────────

def _png_bytes(size=(300, 200)) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


def test_st05_upload_content_must_match_the_extension(review):
    f = review
    a = f.user()
    pdf = f.pdf_bytes(N1_CERTAIN)
    for filename, content, status, code in (
            ("r.pdf", _png_bytes(), 415, "FILE_CONTENT_MISMATCH"),          # ST-05: a PNG named .pdf
            ("r.png", pdf, 415, "FILE_CONTENT_MISMATCH"),
            ("r.jpg", _png_bytes(), 415, "FILE_CONTENT_MISMATCH"),
            ("r.csv", b"Test,Result\x00\x01\x02\nK,4.2\n", 415, "FILE_CONTENT_MISMATCH"),
            ("r.csv", "Test,Result\nH\xe9moglobine,14.2\n".encode("latin-1"), 415, "FILE_CONTENT_MISMATCH"),
            ("r.txt", b"Serum Potassium 4.2 mmol/L", 415, "FILE_FORMAT_UNSUPPORTED"),
            ("r.csv", b"", 400, "FILE_EMPTY")):
        r = f.upload(a, content=content, filename=filename)
        assert r.status_code == status and _code(r) == code, (filename, r.status_code, r.text)
    assert f.sql("SELECT count(*) AS n FROM async_jobs WHERE user_id = :u", u=a)[0]["n"] == 0   # nothing created


def test_upload_accepts_pdf_csv_and_images_commits_then_extracts_and_answers_ids_only(review):
    f = review
    a = f.user()
    for filename, content, kind in (("r.pdf", f.pdf_bytes(N1_CERTAIN), "pdf"),
                                    ("r.csv", CERTAIN_CSV.encode(), "csv"),
                                    ("scan.PNG", _png_bytes((1200, 900)), "image"),
                                    ("photo.jpeg", _jpeg_bytes(), "image"),
                                    ("photo.jpg", _jpeg_bytes(), "image")):
        r = f.upload(a, content=content, filename=filename, patient_id="MRN-UP-1")
        assert r.status_code == 202, (filename, r.text)
        body = _body(r)
        job = body["job_id"]
        assert body == {"job_id": job, "task_id": job, "id": job, "status": "queued", "report_type": "lab",
                        "file_kind": kind, "poll_url": f"/api/v1/jobs/{job}",
                        "review_url": f"/api/v1/jobs/{job}/extraction", "estimated_seconds": 15}
        assert "MRN" not in r.text and filename not in r.text and "uploads" not in r.text
        assert f.status(job) == "awaiting_review"
        ext = f.extraction(job, a)
        assert ext["file_kind"] == kind and ext["patient"] == {"sex": "male", "age": 45}
        assert ext["page_count"] == (0 if kind == "csv" else 1)


# ── the page image route (section 4.3) ─────────────────────────────────────────────────────────────────────

def _jpeg_bytes(size=(300, 200), orientation: int | None = None, gps: bool = False) -> bytes:
    import io

    from PIL import ExifTags, Image

    img = Image.new("RGB", size, "white")
    img.paste((220, 0, 0), (0, 0, 40, 40))                         # a red block at the stored top-left
    exif = Image.Exif()
    if orientation:
        exif[ExifTags.Base.Orientation] = orientation
    if gps:
        info = exif.get_ifd(ExifTags.IFD.GPSInfo)
        info[ExifTags.GPS.GPSLatitudeRef] = "N"
        info[ExifTags.GPS.GPSLatitude] = (12.0, 34.0, 56.0)
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif, quality=95)
    return buf.getvalue()


def test_pg01_page_png_is_privately_cached_with_an_etag_and_answers_304(review):
    import io

    from PIL import Image

    from app.services.review import pages

    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    page = f.extraction(job, a)["pages"][0]
    assert page["unit"] == "pt" and page["n"] == 1
    url = f"/api/v1/jobs/{job}/pages/1.png"
    r = f.api.get(url, headers=f.h(a))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, max-age=3600" and r.headers["x-content-type-options"] == "nosniff"
    etag = r.headers["etag"]
    img = Image.open(io.BytesIO(r.content))
    assert abs(img.width - page["width"] * 1.5) <= 1 and abs(img.height - page["height"] * 1.5) <= 1   # default
    assert (pages.CACHE_ROOT / job / "p1@1.50.png").is_file()
    again = f.api.get(url, headers={**f.h(a), "If-None-Match": etag})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
    tags = {etag}
    for asked, used in (("1", 1.0), ("10", 3.0), ("0.6", 0.5), ("1.2", 1.25), ("0.1", 0.5)):
        r = f.api.get(url, params={"scale": asked}, headers=f.h(a))
        img = Image.open(io.BytesIO(r.content))
        assert abs(img.width - page["width"] * used) <= 1 and abs(img.height - page["height"] * used) <= 1, asked
        tags.add(r.headers["etag"])
    assert len(tags) == 5                                            # 1.5, 1.0, 3.0, 0.5, 1.25
    r = f.api.get(url, params={"scale": "0.6"}, headers={**f.h(a), "If-None-Match": f'W/{etag}, "x"'})
    assert r.status_code == 200                                      # another scale, another tag


def test_pg02_missing_pages_csv_jobs_and_missing_sources_are_404(review):
    import os

    f = review
    a = f.user()
    job = f.uploaded(a, N1_CERTAIN)
    for n in (0, 2):
        r = f.api.get(f"/api/v1/jobs/{job}/pages/{n}.png", headers=f.h(a))
        assert r.status_code == 404 and _code(r) == "PAGE_NOT_FOUND", n
        assert r.headers["cache-control"] == "no-store"
    assert f.api.get(f"/api/v1/jobs/{job}/pages/-1.png", headers=f.h(a)).status_code == 404
    csv = f.uploaded(a, csv=CERTAIN_CSV)
    r = f.api.get(f"/api/v1/jobs/{csv}/pages/1.png", headers=f.h(a))
    assert r.status_code == 404 and _code(r) == "PAGE_NOT_FOUND"
    path = f.sql("SELECT file_path FROM report_extractions WHERE job_id = :j", j=job)[0]["file_path"]
    os.remove(path)
    r = f.api.get(f"/api/v1/jobs/{job}/pages/1.png", headers=f.h(a))
    assert r.status_code == 404 and _code(r) == "SOURCE_FILE_UNAVAILABLE" and path not in r.text


def test_pg03_jpeg_pages_are_transposed_and_carry_no_exif_or_gps(review):
    import io

    from PIL import Image

    f = review
    a = f.user()
    raw = _jpeg_bytes((300, 200), orientation=6, gps=True)
    assert Image.open(io.BytesIO(raw)).getexif().get_ifd(0x8825)            # precondition: GPS is in the upload
    job = f.uploaded(a, content=raw, filename="photo.jpg")
    ext = f.extraction(job, a)
    assert ext["pages"][0]["width"] == 200 and ext["pages"][0]["height"] == 300   # OCR saw the transposed image
    r = f.api.get(f"/api/v1/jobs/{job}/pages/1.png", headers=f.h(a))
    assert r.status_code == 200
    png = Image.open(io.BytesIO(r.content))
    assert png.size == (200, 300)                                    # orientation 6 applied; scale 1.0 for images
    assert "exif" not in png.info and len(png.getexif()) == 0
    assert b"eXIf" not in r.content and b"Exif" not in r.content and b"GPS" not in r.content
    rgb = png.convert("RGB")
    red, white = rgb.getpixel((200 - 10, 10)), rgb.getpixel((10, 10))  # rotated 90 deg clockwise for display
    assert red[0] > 180 and red[1] < 80 and white[1] > 200, (red, white)


# ── the state machine itself (no database) ─────────────────────────────────────────────────────────────────

def test_report_state_machine_allows_exactly_the_plan_transitions():
    from app.services.review import states

    allowed = {(f, t) for f, targets in states.ALLOWED_TRANSITIONS.items() for t in targets}
    assert allowed == {                                   # plans/P2.md section 3.5, row by row
        ("queued", "extracting"), ("queued", "failed"), ("extracting", "extracting"),
        ("extracting", "awaiting_review"), ("extracting", "failed"), ("awaiting_review", "scoring"),
        ("scoring", "awaiting_review"), ("scoring", "completed"), ("scoring", "failed"),
        ("completed", "awaiting_review"), ("failed", "awaiting_review"),
        ("awaiting_review", "failed"),                    # cancel (P2 review F4); the stamp is cleared there
    }
    for f, t in (("awaiting_review", "completed"), ("queued", "completed"), ("completed", "scoring"),
                 ("low_quality", "awaiting_review"), (None, "completed")):
        with pytest.raises(states.InvalidTransition):
            states.check_transition(f, t)
    assert states.normalize(None) == states.normalize("") == "queued"           # never "completed"
    assert [states.progress(s) for s in ("queued", "extracting", "awaiting_review", "scoring", "completed",
                                         "failed")] == [0.0, 0.25, 0.5, 0.75, 1.0, 1.0]
    assert set(states.PRE_CONFIRM_STATES) == {"queued", "extracting", "awaiting_review", "scoring"}


# ── T14: provenance in the PDF and the QR payload (FR-7.2, S9) ────────────────────────────────────────────

def _pdf_text(report_data: dict) -> str:
    from app.services.pdf_report import generate_report_pdf

    with fitz.open(stream=generate_report_pdf(report_data), filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


def _scored(test, result, unit, flag, **prov):
    return {"field": test, "test": test, "result": result, "unit": unit, "reference": "1 - 9", "flag": flag, **prov}


def test_pv07_pdf_source_column_shows_page_confidence_edited_and_added():
    """A page-1 accepted row, a page-2 edited row, a manual row, a low-confidence scan row and a CSV row."""
    text = _pdf_text({"risk_label": "low", "lab_values": [
        _scored("Haemoglobin", 14.2, "g/dL", "NORMAL", source_page=1, confidence=1.0, review_status="accepted"),
        _scored("Serum Potassium", 6.9, "mmol/L", "CRITICAL_HIGH", source_page=2, confidence=1.0,
                review_status="edited"),
        _scored("Serum Calcium", 9.1, "mg/dL", "NORMAL", source_page=None, confidence=1.0, review_status="added",
                origin="manual"),
        _scored("Serum Sodium", 139, "mmol/L", "NORMAL", source_page=3, confidence=0.85, review_status="accepted"),
        _scored("Glucose", 92, "mg/dL", "NORMAL", source_page=None, confidence=1.0, review_status="accepted",
                origin="csv", row_index=3),
    ]})
    flat = re.sub(r"\s*\n\s*", " ", text)
    assert "Source" in text
    assert "p. 1" in flat and "p. 2 · edited" in flat and "added" in flat
    assert "p. 3 · 85 %" in flat and "CSV row 4" in flat
    # a perfectly read row carries no confidence figure; the flag keeps its text next to the colour
    assert "p. 1 · 100" not in flat
    assert "CRITICAL HIGH" in flat and "6.9" in flat


def test_pv07_a_result_without_provenance_still_renders_with_an_empty_source_cell():
    text = _pdf_text({"lab_values": [_scored("Haemoglobin", 14.2, "g/dL", "NORMAL")]})
    assert "Source" in text and "Haemoglobin" in text and "14.2" in text and "p. " not in text


def test_qr_payload_passes_provenance_and_review_state_through_without_raw_text_or_boxes():
    from app.services.qr_service import _normalize_lab_values

    (row,) = _normalize_lab_values([_scored("Serum Potassium", 6.9, "mmol/L", "CRITICAL_HIGH", source_page=2,
                                            confidence=0.85, review_status="edited", source_bbox=[1, 2, 3, 4],
                                            source_text="Serum Potassium 6.9", row_id="r1")])
    assert (row["source_page"], row["confidence"], row["review_status"]) == (2, 0.85, "edited")
    assert "source_bbox" not in row and "source_text" not in row


def test_s9_1_every_scored_row_carries_the_extracted_rows_provenance_and_edits_keep_it(review):
    f = review
    a = f.user()
    job = f.uploaded(a, N1)
    before = {r["row_id"]: r for r in f.extraction(job, a)["rows"]}
    assert f.patch(job, f.row(job, a, "Platelet"), a, status="deleted").status_code == 200
    assert f.patch(job, f.row(job, a, "Total Leucocyte"), a, unit_raw="x10^3/uL").status_code == 200
    k_id = patch_value(f, job, "Serum Potassium", "6.9", a)
    added = f.add_row(job, a, name_raw="Serum Calcium", value_raw="9.1", unit_raw="mg/dL", specimen="serum")
    assert added.status_code in (200, 201), added.text
    assert f.confirm_api(job, a).status_code == 202
    assert f.status(job) == "completed"
    result = f.result(job, a)
    scored = result["lab_values"]
    assert scored and all(v.get("row_id") for v in scored)
    seen = set()
    for v in scored:
        seen.add(v["row_id"])
        if v["row_id"] in before:                                  # an extracted row: provenance is the extraction's
            src = before[v["row_id"]]
            for key in ("source_page", "source_bbox", "source_text", "confidence"):
                assert v[key] == src[key], (v["test"], key)
        else:                                                      # the manual row has none of its own
            assert v["review_status"] == "added" and v["source_page"] is None
    assert k_id in seen
    k = next(v for v in scored if v["row_id"] == k_id)
    assert (k["review_status"], k["source_page"], k["source_text"]) == (
        "edited", before[k_id]["source_page"], before[k_id]["source_text"])
    assert before[k_id]["source_page"] == 1 and "4.2" in k["source_text"]       # the ORIGINAL printed line
    # AC-1.4 in the PDF: the deleted row never appears, the edited value and the labels do
    pdf = f.api.get(f"/api/v1/report/{job}/pdf", headers=f.h(a))
    assert pdf.status_code == 200
    with fitz.open(stream=pdf.content, filetype="pdf") as doc:
        flat = re.sub(r"\s*\n\s*", " ", "\n".join(p.get_text() for p in doc))
    assert "latelet" not in flat and "12000" not in flat and "12,000" not in flat
    assert "6.9" in flat and "p. 1 · edited" in flat and "added" in flat
