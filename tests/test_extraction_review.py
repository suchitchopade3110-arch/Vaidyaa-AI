"""Review flow tests: AC-1.1 to AC-1.7, S1, S9, PV-07, PG-* (plans/P2.md section 12.1).

The provenance tests AC-1.6-* need no database: they compare what ``extract_report`` reports with the generator's
ground-truth geometry, which is independent of product code. The database-backed tests (T11: AC-1.1, S1-3..S1-8,
the S1 gate on every read path, the store's transitions, SR-08 and ownership/auth probes) need PostgreSQL through
the ``pg`` fixture (skipped without it, failed when REQUIRE_DB_TESTS=1); the review API tests (AC-1.2..AC-1.7)
arrive with T13.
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
# wrap. Row edits through the API arrive with T13; until then S1-7 changes one value with `_stand_in_edit`,
# which applies the product's own merge policy (rows.apply_row_edit) the way PATCH will.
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


def _stand_in_edit(flow: Flow, job_id: str, name_prefix: str, value_raw: str, uid: str) -> str:
    """What PATCH value_raw (T13) does to one row: the product's merge policy, one audited edit, version and
    revision +1. Stands in for the route until T13 lands."""
    from app.services.review.rows import apply_row_edit, deserialize_parsed, serialize_parsed
    from app.services.review.store import encode_edit_value

    row = next(r for r in flow.rows(job_id) if r["name_raw"].startswith(name_prefix))
    parsed = apply_row_edit(deserialize_parsed(row["parsed_payload"]), value_raw=value_raw)
    flow.sql("UPDATE extracted_rows SET value_raw = :v, value_num = :n, parsed_payload = CAST(:p AS json), "
             "status = 'edited', version = version + 1 WHERE id = :id",
             v=value_raw, n=parsed.value, p=json.dumps(serialize_parsed(parsed)), id=str(row["id"]))
    flow.sql("INSERT INTO extraction_edits (id, row_id, job_id, user_id, field, old_value, new_value, at) "
             "VALUES (:id, :r, :j, :u, 'value_raw', :o, :n, now())", id=str(uuid.uuid4()), r=str(row["id"]),
             j=job_id, u=uid, o=encode_edit_value(row["value_raw"]), n=encode_edit_value(value_raw))
    flow.sql("UPDATE report_extractions SET revision = revision + 1 WHERE job_id = :j", j=job_id)
    return str(row["id"])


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
    with pytest.raises(store.ReviewError) as exc:          # the review API answers NO_EXTRACTION (T13 route)
        flow.run(lambda db: store.load_extraction(db, job))
    assert exc.value.code == "NO_EXTRACTION" and exc.value.status_code == 409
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
    from app.services.review import store

    a = flow.user()
    patient = str(uuid.uuid4())
    job = flow.completed(a, patient_id=patient)
    h = flow.h(a)
    (before,) = flow.reports(job)
    assert flow.api.get(f"/api/v1/analyze/report/report/result/{job}", headers=h).status_code == 200
    assert flow.api.get(f"/patients/{patient}/latest", headers=h).status_code == 200

    reopened = flow.reopen(job, a)
    assert reopened["status"] == "awaiting_review" and flow.status(job) == "awaiting_review"
    assert [r["status"] for r in flow.reports(job)] == ["SUPERSEDED"]
    assert flow.sql("SELECT confirmed_at FROM report_extractions WHERE job_id = :j", j=job)[0]["confirmed_at"] is None
    for name, r in _gated_reads(flow, job, a).items():
        assert r.status_code == 409 and _code(r) == "EXTRACTION_NOT_CONFIRMED", name
    assert flow.api.get(f"/api/v1/jobs/{job}", headers=h).json()["result"] is None
    assert flow.api.get(f"/patients/{patient}/latest", headers=h).status_code == 404   # superseded: not history
    audit = flow.sql("SELECT action FROM audit_logs WHERE resource_id = :j AND action LIKE 'report.extraction.%' "
                     "ORDER BY timestamp", j=job)
    assert [x["action"] for x in audit] == ["report.extraction.confirm", "report.extraction.reopen"]

    k_row = _stand_in_edit(flow, job, "Serum Potassium", "6.9", a)       # the clinician fixes K: 4.2 -> 6.9
    with pytest.raises(store.ReviewError) as stale:
        flow.confirm(job, a, revision=reopened["revision"])           # what they saw before the edit
    assert stale.value.code == "REVIEW_CHANGED"
    flow.confirm(job, a)
    result = flow.score(job)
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
    with pytest.raises(store.ReviewError) as exc:
        flow.reopen(job, a)
    assert exc.value.code == "ALREADY_SIGNED_OFF" and exc.value.status_code == 409
    assert flow.status(job) == "completed" and [r["status"] for r in flow.reports(job)] == ["COMPLETED"]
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


# ── the state machine itself (no database) ─────────────────────────────────────────────────────────────────

def test_report_state_machine_allows_exactly_the_plan_transitions():
    from app.services.review import states

    allowed = {(f, t) for f, targets in states.ALLOWED_TRANSITIONS.items() for t in targets}
    assert allowed == {                                   # plans/P2.md section 3.5, row by row
        ("queued", "extracting"), ("queued", "failed"), ("extracting", "extracting"),
        ("extracting", "awaiting_review"), ("extracting", "failed"), ("awaiting_review", "scoring"),
        ("scoring", "awaiting_review"), ("scoring", "completed"), ("scoring", "failed"),
        ("completed", "awaiting_review"), ("failed", "awaiting_review"),
    }
    for f, t in (("awaiting_review", "completed"), ("queued", "completed"), ("completed", "scoring"),
                 ("low_quality", "awaiting_review"), (None, "completed")):
        with pytest.raises(states.InvalidTransition):
            states.check_transition(f, t)
    assert states.normalize(None) == states.normalize("") == "queued"           # never "completed"
    assert [states.progress(s) for s in ("queued", "extracting", "awaiting_review", "scoring", "completed",
                                         "failed")] == [0.0, 0.25, 0.5, 0.75, 1.0, 1.0]
    assert set(states.PRE_CONFIRM_STATES) == {"queued", "extracting", "awaiting_review", "scoring"}
