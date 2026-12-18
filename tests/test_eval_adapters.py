"""P1 T11 + P2 T17: the adapter layer (plans/P1.md 6.2-6.4, 6.12; tests HA-01..HA-04 of section 11; plans/P2.md 9.1-9.2,
tests EV-01..EV-03, EV-08, EV-09).

HA-01..HA-04 were written for ``pipeline_v0``. Since P2 T10 ``run_report_pipeline`` is extract + score, which v0's
fidelity guard refuses by design (two engine passes), so T17 re-pointed them at ``extracted_rows``, the adapter that
observes the product's extraction function itself. Every clinical expectation is kept; where the P2 product answers
with a different review code (NR-* for NR0-*) or shows a row differently (unread lines are rows, legacy urine rows are
engine-scored and always reviewed), the assertion states the P2 behaviour and is at least as strict (docs/DECISIONS.md).

Expectations come from the plan and the GT clinical rules (``tools.eval.clinical``, Table C), never from adapter
output. HA-02 compares the adapter with an independent ``run_report_pipeline`` call on the same file; its reports
are built directly with the T05/T07 layout kit and the T09 native writer (the T10 golden files are not required).

Native PDFs here run with the Paddle boxes stubbed to ``[]`` (as HA-01 specifies), so the pipeline keeps the
native text layer; HA-04 runs real PaddleOCR on a scan rendering.
"""

from __future__ import annotations

import ast
import collections
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import time
import types

import pytest

pytest.importorskip("fitz")

from tools.eval import clinical as cl  # noqa: E402
from tools.eval import render  # noqa: E402
from tools.eval import scenarios as sc  # noqa: E402
from tools.eval.adapters import ADAPTERS, DEFAULT_ADAPTER, DEFAULT_SCORER, SCORERS, get_scorer  # noqa: E402
from tools.eval.adapters import base  # noqa: E402
from tools.eval.adapters import pipeline_v0 as v0mod  # noqa: E402
from tools.eval.adapters.base import ConfirmedRow, EvalJob, ExtractedRow, ScoreResult  # noqa: E402
from tools.eval.adapters.extracted_rows import ConfirmedV1Scorer, ExtractedRowsAdapter  # noqa: E402
from tools.eval.adapters.pipeline_v0 import EngineFloorScorerV0, PipelineV0Adapter  # noqa: E402
from tools.eval.catalogue import CATALOGUE  # noqa: E402
from tools.eval.clinical import PrintedRange as PR  # noqa: E402
from tools.eval.layouts import generic, templates  # noqa: E402
from tools.eval.ocr_cache import OcrCache, compute_fingerprint, fingerprint_parts  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[1]

# The plan's label table (6.3.2 step 8), written out independently of the adapter's mapping function.
PLAN_LABEL_TABLE = {"critical": "critical", "high": "abnormal", "moderate": "abnormal", "medium": "abnormal",
                    "low": "normal", "normal": "normal", "unknown": "unknown"}


def _plan_headline(label) -> str:
    return PLAN_LABEL_TABLE.get(str(label).lower(), "unknown") if label is not None else "unknown"


def _no_boxes(image):
    """Paddle stub: no boxes, so every native page keeps its text layer (HA-01)."""
    return []


def _tiny_pdf(path: pathlib.Path, lines: list[str], size=(420.0, 90.0)) -> str:
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=size, invariant=1)
    c.setFont("Helvetica", 10)
    y = size[1] - 24
    for line in lines:
        c.drawString(20, y, line)
        y -= 14
    c.showPage()
    c.save()
    return str(path)


def _job(path: str, *, sex=None, age=None, rendering="native", pages=(1,), rid="T900") -> EvalJob:
    return EvalJob(job_id=f"{rid}:{rendering}", report_id=rid, split="dev", rendering=rendering, files=(path,),
                   pages=pages, sex=sex, age=age)


def _codes(row: ExtractedRow) -> set[str]:
    return {code for code, _ in row.review_reasons}


@pytest.fixture
def v0():
    adapter = PipelineV0Adapter(ocr_cache=None)
    try:
        yield adapter
    finally:
        adapter.close()


@pytest.fixture
def no_ocr_boxes(monkeypatch):
    import app.services.ocr_service as ocr_service

    monkeypatch.setattr(ocr_service, "ocr_image", _no_boxes)


@pytest.fixture
def ext():
    adapter = ExtractedRowsAdapter(ocr_cache=None)
    try:
        yield adapter
    finally:
        adapter.close()


# ======================================================================== HA-01: v0 rules on real engine output

def test_ha01_review_rules_on_real_engine_output(ext, no_ocr_boxes, tmp_path):
    k69 = cl.derive_row("potassium", value=6.9, unit="mmol/L", printed_range=PR("two_sided", 3.5, 5.1))
    na = cl.derive_row("sodium", value=139, unit="mmol/L", printed_range=PR("two_sided", 135, 145))
    k42h = cl.derive_row("potassium", value=4.2, unit="mmol/L", printed_range=PR("two_sided", 3.5, 5.1),
                         printed_flag="H")
    assert k69.flag == "CRITICAL_HIGH" and k69.is_critical  # Table C: K > 6.5
    assert na.flag == "NORMAL" and not na.ambiguity
    assert k42h.flag == "NORMAL" and "AMB_PRINTED_FLAG_CONFLICT" in k42h.ambiguity  # a lab error to review
    assert "zinc" not in CATALOGUE  # no clinical interpretation exists for it in this corpus

    cases = {
        "k69": "Potassium 6.9 mmol/L 3.5-5.1",
        "hb": "Hemoglobin 13.0 g/dL",
        "na": "Sodium 139 mmol/L 135-145",
        "zinc": "Zinc 85 µg/dL 60-120",
        "k42h": "Potassium 4.2 H mmol/L 3.5-5.1",
    }
    out = {}
    for key, line in cases.items():
        res = ext.extract(_job(_tiny_pdf(tmp_path / f"{key}.pdf", [line])))
        assert res.status == "ok", (key, res.meta)
        assert len(res.extracted) == 1, (key, [r.name_raw for r in res.extracted])
        assert res.unread_lines == [], key
        assert not any(t.startswith("Patient ") for _, t in res.report_review_items), key  # sex/age note
        out[key] = res.extracted[0]

    r = out["k69"]  # the flag is the preliminary (internal) flag; the clinician never sees it before confirming (S1)
    assert r.analyte_key == "potassium" and r.flag == k69.flag
    assert r.needs_review and "NR-CRITICAL" in _codes(r)
    assert (r.value_num, r.unit_raw, r.ref_low, r.ref_high) == (6.9, "mmol/L", 3.5, 5.1)
    assert r.specimen == "serum" and r.source_page == 1 and r.source_bbox is not None and r.confidence == 1.0

    # No printed range, no sex, no age: the product never assumes a sex (plan HA-01) -> not assessed, for review.
    r = out["hb"]
    assert r.flag == "UNKNOWN" and r.needs_review and "NR-NORANGE" in _codes(r)
    assert (r.ref_low, r.ref_high) == (None, None)

    r = out["na"]
    assert r.flag == na.flag and not r.needs_review and r.review_reasons == []

    r = out["zinc"]
    assert r.analyte_key is None and r.needs_review and "NR-UNKNOWN-TEST" in _codes(r)

    r = out["k42h"]
    assert r.printed_flag == "H" and r.needs_review and "NR-FLAG" in _codes(r)


def test_ha01_value_type_rule_unread_lines_and_report_items(ext, no_ocr_boxes, tmp_path):
    """NR-UNIT (unconvertible unit), NR-MULTI (two unlabelled values) and the unread line as a review row."""
    multi = cl.derive_row("sodium", value=141, unit="mmol/L", printed_range=PR("two_sided", 135, 145),
                          unlabelled_multivalue=True, input_sex="male", input_age=40)
    assert multi.flag == "UNKNOWN" and "AMB_UNLABELLED_MULTIVALUE" in multi.ambiguity  # must be reviewed
    assert "g/dL" not in (CATALOGUE["potassium"].unit, *CATALOGUE["potassium"].unit_spellings)
    pdf = _tiny_pdf(tmp_path / "vt.pdf", ["Potassium 4.2 g/dL 3.5-5.1", "Sodium 139 141 mmol/L 135-145",
                                          "Chloride 101 mmol/L 98-107", "Glucose 12.0.4 mg/dL"],
                    size=(420.0, 120.0))
    res = ext.extract(_job(pdf, sex="male", age=40))
    rows = {r.name_raw: r for r in res.extracted}
    assert set(rows) == {"Potassium", "Sodium", "Chloride"}, list(rows)
    assert rows["Potassium"].needs_review and "NR-UNIT" in _codes(rows["Potassium"])
    sodium = rows["Sodium"]
    assert sodium.needs_review and "NR-MULTI" in _codes(sodium) and sodium.flag == "UNKNOWN"
    assert sodium.value_num is None  # which of 139 / 141 is the result is the clinician's call
    assert sorted(sodium.payload.parsed_payload["candidates"]) == [139.0, 141.0]
    assert not rows["Chloride"].needs_review
    # the unreadable glucose line is now a row of its own (P2): shown, flagged, with its text and place on the page
    assert len(res.unread_lines) == 1
    unread = res.unread_lines[0]
    assert unread.needs_review and _codes(unread) == {"NR-UNREAD"} and "Glucose 12.0.4" in unread.source_text
    assert unread.source_page == 1 and unread.source_bbox is not None
    assert res.meta["unread_count"] == 1
    # report items are product warnings that no displayed row owns; the unread count is not repeated there
    for code, text in res.report_review_items:
        assert code == "NR-REPORT"
        assert not any(text.startswith(f"{n}:") for n in rows)
        assert "numeric line(s) could not be read" not in text
        assert not text.startswith("Patient ")


# ======================================================================== HA-02: fidelity

def _adult(pts, *, sex_known=True):
    return [p for p in pts if (p.input_sex is not None) == sex_known and p.input_age is not None
            and not p.is_paediatric]


HA02_CASES = (  # (family, builder module, index, scenario class, pages, sex known)
    ("IN-A", templates, 0, "critical", 2, True),   # method column, two pages, a critical
    ("G08", generic, 1, "mild", 2, True),          # blood + urine routine: merged legacy branch
    ("G08", generic, 4, "normal", 1, True),        # urine routine + spot electrolytes
    ("US-A", templates, 2, "severe", 1, False),    # flag column; sex not entered
)


def _assert_fidelity(ext, path: str, sex, age, n_pages: int):
    import app.pipeline as pipeline

    # independent run of the product function (extract + score as shown), same offline configuration, no spies
    direct = pipeline.run_report_pipeline(path, report_type="lab", gender=sex, age=age)
    assert direct.status == "completed", direct.error
    shown = {d["row_index"]: d for d in direct.lab_values}
    assert len(shown) == len(direct.lab_values)

    res = ext.extract(_job(path, sex=sex, age=age, pages=tuple(range(1, n_pages + 1))))
    assert res.status == ("ok" if direct.lab_values else "empty")
    assert res.pre_review_headline == _plan_headline(direct.risk_label)
    assert res.product_label == direct.risk_label
    assert [r.row_index for r in res.rows] == list(range(len(res.rows)))
    # every extracted row is shown by the product (row_index is the join key) unless an identical duplicate was
    # merged into a survivor; the merged ids are reported on the survivor
    merged = sum(len(d["merged_row_ids"]) for d in direct.lab_values)
    assert len(res.extracted) == len(direct.lab_values) + merged
    for row in res.extracted:
        assert row.needs_review == bool(row.review_reasons) and row.confidence is not None
        d = shown.get(row.row_index)
        if d is not None:
            assert (d["test"], d["flag"], d["origin"]) == (row.name_raw, row.flag, row.origin)
            # the response shows the engine's value in its canonical unit (6.1 x10³/µL is 6100 /µL); the value is
            # compared where the unit is unchanged, the flag always
            if row.origin != "legacy_urine" and d["unit"] == row.unit_raw:
                if row.value_num is not None:
                    assert d["result"] == row.value_num
                elif row.text_value is not None:
                    assert d["result"] == row.text_value
        if row.origin == "legacy_urine":
            # the urinalysis reader only proposes; the clinician must look at each row, and the engine scores it
            # as urine (S5): never a blood critical, and the qualitative class decides the direction
            assert row.needs_review and "NR-LEGACY-URINE" in _codes(row) and row.specimen == "urine"
            assert not row.flag.startswith("CRITICAL")
            try:
                cls_ = cl.qualitative_class(row.value_raw)
            except ValueError:
                continue
            assert row.flag != ("POSITIVE" if cls_ == "NEGATIVE" else "NEGATIVE")
        else:
            assert row.origin in ("text", "column")  # native text layer kept on every page; a column row stands in for an unread one (P3 T06)
            assert row.source_page in range(1, n_pages + 1)
    return res


@pytest.mark.parametrize("family,mod,index,cls,pages,sex_known", HA02_CASES,
                         ids=[f"{c[0]}-{c[2]}" for c in HA02_CASES])
def test_ha02_fidelity_with_run_report_pipeline(ext, no_ocr_boxes, tmp_path, family, mod, index, cls, pages,
                                                 sex_known):
    pt = _adult(sc.build_patients(80, random.Random(7)), sex_known=sex_known)[index]
    rep = mod.build_report(family, split="dev", index=index, patient=pt, scenario_class=cls, target_pages=pages)
    path = str(tmp_path / f"{family}.pdf")
    render.native_pdf(rep, path)
    assert rep.n_pages == pages
    res = _assert_fidelity(ext, path, pt.input_sex, pt.input_age, rep.n_pages)
    if family == "G08" and index == 1:  # blood + urine routine: the legacy urine rows are appended (merged branch)
        origins = {r.origin for r in res.extracted}
        assert origins <= {"text", "column", "legacy_urine"} and {"text", "legacy_urine"} <= origins


GOLDEN = REPO / "tests" / "fixtures" / "eval_golden"


@pytest.mark.parametrize("gt_path", sorted(GOLDEN.glob("*.gt.json")), ids=lambda p: p.name.split(".")[0])
def test_ha02_fidelity_on_golden_reports(ext, no_ocr_boxes, gt_path):
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    pdf = gt_path.with_name(gt_path.name.replace(".gt.json", ".native.pdf"))
    patient = gt["patient"]
    _assert_fidelity(ext, str(pdf), patient["input_sex"], patient["input_age"], len(gt["pages"]))


# ======================================================================== HA-03: hermetic environment

def test_ha03_hermetic_env_and_fast_urine_report(monkeypatch, no_ocr_boxes, tmp_path):
    import app.pipeline as pipeline
    import app.services.clinical_ner_service as ner
    import app.services.ingest_urinalysis_kb as kb
    import app.services.review.extract as extract_mod
    import app.utils.retry as retry

    monkeypatch.setenv("GROQ_API_KEY", "dummy-not-a-real-key")
    sleeps: list[float] = []
    real_sleep = time.sleep
    monkeypatch.setattr(retry, "time", types.SimpleNamespace(sleep=lambda s: (sleeps.append(s), real_sleep(s))))
    seen: list[tuple] = []
    original_extract = extract_mod.extract_report

    def watched_extract(*args, **kwargs):
        seen.append((os.environ.get("GROQ_API_KEY"), os.environ.get("HF_HUB_OFFLINE"),
                     os.environ.get("TRANSFORMERS_OFFLINE"), os.environ.get("OCR_ENGINE"),
                     ner._call_groq, kb.query_urinalysis_kb, pipeline._rag_service()))
        return original_extract(*args, **kwargs)

    monkeypatch.setattr(extract_mod, "extract_report", watched_extract)
    urine = _tiny_pdf(tmp_path / "urine.pdf", [
        "URINE ROUTINE EXAMINATION", "Specific Gravity 1.020", "pH 6.0", "Protein Nil", "Glucose Nil",
        "Ketones Negative", "Nitrite Negative", "Leukocyte Esterase Negative",
    ], size=(420.0, 160.0))
    warm = _tiny_pdf(tmp_path / "warm.pdf", ["Sodium 139 mmol/L 135-145"])

    with ExtractedRowsAdapter(ocr_cache=None) as adapter:
        assert "GROQ_API_KEY" not in os.environ
        adapter.extract(_job(warm))  # first job of a process pays one-off model loading; not what HA-03 times
        t0 = time.perf_counter()
        res = adapter.extract(_job(urine, sex="female", age=34))
        elapsed = time.perf_counter() - t0

    # the run saw no key, the offline settings, and the three stubs
    assert seen and all(s[0] is None for s in seen)
    assert all(s[1:4] == ("1", "1", "paddle") for s in seen)
    assert all(s[4] is v0mod._groq_disabled and s[5] is v0mod._no_urinalysis_kb and s[6] is None for s in seen)
    assert sleeps == []  # no retry back-off (2 s + 4 s without the stub)
    assert elapsed < 2.0, elapsed
    # the urinalysis branch ran: legacy rows replace the engine rows (the pre-P2 branch rule is kept), and the
    # legacy reader only proposes: each of its rows is for the clinician to check
    assert res.status == "ok" and res.rows and res.unread_lines == []
    assert all(r.origin == "legacy_urine" and r.specimen == "urine" and r.needs_review
               and "NR-LEGACY-URINE" in _codes(r) for r in res.rows)
    by_name = {r.name_raw.lower(): r for r in res.rows}
    for name in ("protein", "glucose", "ketones", "nitrite", "leukocyte esterase"):
        # Nil / Negative is NEGATIVE under the clinical rules (CL-29)
        assert cl.qualitative_class(by_name[name].value_raw) == "NEGATIVE"
        assert by_name[name].flag == "NEGATIVE", name
    # closing restored the environment the test set up
    assert os.environ.get("GROQ_API_KEY") == "dummy-not-a-real-key"
    assert ner._call_groq is not v0mod._groq_disabled and pipeline._rag_service is not v0mod._no_rag


_FRESH_PROCESS = r"""
import json, os, sys
from tools.eval.adapters import get_adapter
from tools.eval.adapters.base import EvalJob
adapter = get_adapter("extracted_rows", ocr_cache=None)  # sets the hermetic env, then imports app
import app.services.ocr_service as ocr_service
import app.services.review.extract as extract_mod
ocr_service.ocr_image = lambda image: []
seen = []
original = extract_mod.extract_report
def watched(*a, **k):
    seen.append(os.environ.get("GROQ_API_KEY"))
    return original(*a, **k)
extract_mod.extract_report = watched
res = adapter.extract(EvalJob("T901:native", "T901", "dev", "native", (sys.argv[1],), (1,), "male", 40))
print(json.dumps({"preimported": adapter.app_preimported, "seen": seen, "flags": [r.flag for r in res.rows]}))
"""


def test_ha03_fresh_process_inherits_key_but_run_sees_none(tmp_path):
    pdf = _tiny_pdf(tmp_path / "k.pdf", ["Potassium 6.9 mmol/L 3.5-5.1"])
    env = {**os.environ, "GROQ_API_KEY": "dummy-not-a-real-key", "PYTHONPATH": str(REPO)}
    out = subprocess.run([sys.executable, "-c", _FRESH_PROCESS, pdf], cwd=REPO, env=env, capture_output=True,
                         text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["preimported"] is False  # the env was set before app was imported
    assert got["seen"] == [None]
    assert got["flags"] == ["CRITICAL_HIGH"]  # Table C: K 6.9 > 6.5


def test_ha03_missing_settings_is_a_config_error(tmp_path):
    env = {"GROQ_API_KEY": "x"}
    with pytest.raises(v0mod.HarnessConfigError) as err:
        v0mod.prepare_hermetic_env(env, dotenv_path=tmp_path / "absent.env")
    assert err.value.exit_code == 2 and "SECRET_KEY" in str(err.value) and "POSTGRES_PASSWORD" in str(err.value)
    assert env == {"GROQ_API_KEY": "x"}  # nothing changed

    dotenv = tmp_path / ".env"
    dotenv.write_text("SECRET_KEY=throwaway\nPOSTGRES_PASSWORD=throwaway\n")
    previous = v0mod.prepare_hermetic_env(env, dotenv_path=dotenv)
    assert "GROQ_API_KEY" not in env
    assert env == {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "WHO_MULTIMODAL_STARTUP_INGEST": "false",
                   "OCR_ENGINE": "paddle"}
    v0mod.restore_env(previous, env)
    assert env == {"GROQ_API_KEY": "x"}


# ======================================================================== HA-04: OCR cache

def test_ha04_ocr_cache_second_run_makes_no_paddle_calls(monkeypatch, tmp_path):
    pytest.importorskip("paddleocr")
    import app.services.ocr_service as ocr_service

    pt = _adult(sc.build_patients(80, random.Random(7)), sex_known=True)[2]
    rep = templates.build_report("US-A", split="dev", index=2, patient=pt, scenario_class="severe", target_pages=1)
    native = str(tmp_path / "native.pdf")
    scan = str(tmp_path / "scan.pdf")
    render.native_pdf(rep, native)
    render.render_scan(native, scan, seed=20261119)
    job = _job(scan, sex=pt.input_sex, age=pt.input_age, rendering="scan")

    paddle_calls: list[tuple] = []
    real_ocr_image = ocr_service.ocr_image

    def counting_ocr_image(image):
        paddle_calls.append(image.shape)
        return real_ocr_image(image)

    monkeypatch.setattr(ocr_service, "ocr_image", counting_ocr_image)
    cache = OcrCache(tmp_path / "ocr")
    with ExtractedRowsAdapter(ocr_cache=cache) as adapter:
        first = adapter.extract(job)
        assert len(paddle_calls) == rep.n_pages == 1
        assert first.timing["ocr_cache"] == {"hits": 0, "misses": 1}
        assert first.meta["ocr_methods"] == ["ocr"]  # a scan has no text layer
        assert first.status == "ok" and first.extracted, "Paddle read nothing from the scan"

        second = adapter.extract(job)
        assert len(paddle_calls) == 1  # 0 Paddle calls on the second run
        assert second.timing["ocr_cache"] == {"hits": 1, "misses": 0}
        assert second == first and second.to_dict() == first.to_dict()
        assert [r.payload for r in second.rows] == [r.payload for r in first.rows]
    entries = list((tmp_path / "ocr").rglob("*.json"))
    assert len(entries) == 1 and entries[0].parent.name == entries[0].stem[:2]

    # a change to ocr_service.py moves the fingerprint, so the cache misses
    changed = tmp_path / "ocr_service.py"
    changed.write_text((REPO / "app" / "services" / "ocr_service.py").read_text() + "\n# changed\n")
    moved = compute_fingerprint(service_file=changed)
    assert moved != cache.fingerprint
    with ExtractedRowsAdapter(ocr_cache=OcrCache(tmp_path / "ocr", fingerprint=moved)) as adapter:
        third = adapter.extract(job)
    assert len(paddle_calls) == 2 and third.timing["ocr_cache"] == {"hits": 0, "misses": 1}


def test_ha04_fingerprint_covers_models_versions_and_salt(tmp_path):
    models = tmp_path / "paddleocr"
    shutil.copytree(REPO / "data" / "paddleocr", models)
    base_fp = compute_fingerprint(model_root=models)
    assert base_fp == compute_fingerprint(model_root=models)  # stable
    assert compute_fingerprint() == compute_fingerprint(model_root=REPO / "data" / "paddleocr")
    first = sorted(p for p in models.rglob("*") if p.is_file())[0]
    first.write_bytes(first.read_bytes() + b"\0")
    assert compute_fingerprint(model_root=models) != base_fp  # weights changed
    assert compute_fingerprint(salt="vaidya-eval-ocr-cache/2") != compute_fingerprint()
    parts = fingerprint_parts()
    assert {"version:paddleocr", "version:paddlepaddle", "ocr_service", "models", "salt"} <= set(parts)


def test_ha04_cache_keys_on_preprocessed_image_and_wrapped_callable(tmp_path):
    np = pytest.importorskip("numpy")
    cache = OcrCache(tmp_path / "c", fingerprint="f" * 64)
    calls = []

    def fake_paddle(image):
        calls.append(1)
        return [{"text": "Potassium", "confidence": np.float32(0.5), "bbox": ((1.0, 2.0), (3.0, 2.0))}]

    wrapped = cache.wrap(fake_paddle)
    img = np.zeros((4, 5, 3), dtype=np.uint8)
    a = wrapped(img)
    b = wrapped(img.copy())
    assert calls == [1] and a == b == [{"text": "Potassium", "confidence": 0.5, "bbox": [[1.0, 2.0], [3.0, 2.0]]}]
    img2 = img.copy()
    img2[0, 0, 0] = 1
    wrapped(img2)
    wrapped(img.astype(np.uint16))
    assert len(calls) == 3  # pixel and dtype changes miss

    def other_engine(image):  # e.g. a test stub: its own key space, never served the real engine's entries
        calls.append(2)
        return []

    assert cache.wrap(other_engine)(img) == [] and calls[-1] == 2
    assert cache.stats() == {"hits": 1, "misses": 4}


# ======================================================================== scorer, registries, contracts

def _confirmed(key, value, unit, lo, hi, *, name=None, specimen="serum", text=None):
    return ConfirmedRow(name_raw=name or CATALOGUE[key].display, analyte_key=key, value_num=value, text_value=text,
                        unit_raw=unit, ref_low=lo, ref_high=hi, specimen=specimen, origin="edited",
                        value_raw="" if value is None else str(value))


def test_engine_floor_scorer_v0_headlines_match_clinical_rules():
    scorer = get_scorer("engine_floor_v0")
    oracle = cl.ClinicalRulesScorer()
    sets = {
        "critical": [_confirmed("potassium", 6.8, "mmol/L", 3.5, 5.1), _confirmed("sodium", 139, "mmol/L", 135, 145)],
        "abnormal": [_confirmed("alt", 85, "U/L", 7, 56)],
        "normal": [_confirmed("sodium", 139, "mmol/L", 135, 145), _confirmed("potassium", 4.2, "mmol/L", 3.5, 5.1)],
        "urine": [_confirmed("urine_protein", None, "", None, None, name="Protein", specimen="urine", text="Trace")],
    }
    expected = {"critical": "critical", "abnormal": "abnormal", "normal": "normal", "urine": "abnormal"}  # CL-28/29
    for name, rows in sets.items():
        want = oracle.score(rows, "male", 40).headline
        assert want == expected[name], name
        got = scorer.score(rows, "male", 40)
        assert isinstance(got, ScoreResult) and got.headline == want, (name, got)
        assert len(got.row_flags) == len(rows)
    assert scorer.score(sets["critical"], "male", 40).row_flags[0] == "CRITICAL_HIGH"


def test_engine_floor_scorer_uses_payload_for_accepted_rows_and_aligns_flags():
    from app.services.lab_engine import parse_report_text

    (k,), _, _ = parse_report_text("Potassium 6.9 mmol/L 3.5-5.1")
    extracted = ExtractedRow(row_index=0, name_raw="Potassium", analyte_key="potassium", value_raw="6.9",
                             value_num=6.9, unit_raw="mmol/L", ref_low=3.5, ref_high=5.1, specimen="serum",
                             flag="CRITICAL_HIGH", payload=k)
    accepted = ConfirmedRow.from_extracted(extracted)
    assert accepted.origin == "accepted" and accepted.payload is k and accepted.extracted_index == 0
    duplicate = ConfirmedRow.from_extracted(extracted)
    legacy = ConfirmedRow(name_raw="Protein", analyte_key="urine_protein", value_raw="nil", text_value="nil",
                          specimen="urine", payload={"test": "protein", "section": "dipstick"})
    res = EngineFloorScorerV0().score([accepted, duplicate, legacy], None, None)
    assert res.headline == "critical"  # Table C: K 6.9 > 6.5
    assert res.row_flags == ["CRITICAL_HIGH", "CRITICAL_HIGH", "NEGATIVE"]  # the merged duplicate takes the survivor
    assert k.value == 6.9 and k.printed_flag is None  # the payload itself was not mutated


def test_score_result_reconciles_with_oracle_score_structurally():
    import dataclasses

    assert [f.name for f in dataclasses.fields(cl.OracleScore)] == [f.name for f in dataclasses.fields(ScoreResult)]
    oracle = cl.ClinicalRulesScorer()
    out = oracle.score([_confirmed("potassium", 6.8, "mmol/L", 3.5, 5.1)])
    assert isinstance(out, base.ScoreResultLike)
    coerced = ScoreResult.coerce(out)
    assert (coerced.headline, coerced.row_flags, coerced.label_raw) == (out.headline, out.row_flags, out.label_raw)
    assert isinstance(oracle, base.Scorer) and isinstance(EngineFloorScorerV0(), base.Scorer)
    with pytest.raises(TypeError):
        ScoreResult.coerce(object())
    assert "clinical_rules" not in SCORERS  # oracle: metric tests and M5-oracle only (plan 6.4)


def test_registries_and_protocols(v0):
    assert DEFAULT_ADAPTER == "extracted_rows" and set(ADAPTERS) == {"pipeline_v0", "extracted_rows"}
    assert DEFAULT_SCORER == "confirmed_v1" and set(SCORERS) == {"engine_floor_v0", "confirmed_v1"}
    assert isinstance(v0, base.ExtractionAdapter)
    assert (v0.name, v0.version) == ("pipeline_v0", "1")
    with pytest.raises(KeyError):
        get_scorer("nope")


def test_label_mapping_matches_the_plan_table():
    for label, want in PLAN_LABEL_TABLE.items():
        assert base.headline_from_label(label) == want
        assert base.headline_from_label(label.upper()) == want
    assert base.headline_from_label(None) == "unknown"
    assert base.headline_from_label("uncertain") == "unknown"  # never read an unrecognised label as normal


def test_legacy_urine_key_map_is_the_plan_map():
    plan = {"ph": "urine_ph", "specific_gravity": "specific_gravity", "protein": "urine_protein",
            "glucose": "urine_glucose", "ketones": "urine_ketones", "blood": "urine_blood",
            "nitrite": "urine_nitrite", "leukocyte_esterase": "urine_leukocyte_esterase",
            "bilirubin": "urine_bilirubin", "urobilinogen": "urine_urobilinogen", "wbc": "urine_pus_cells",
            "rbc": "urine_rbc", "epithelial_cells": "urine_epithelial", "rbc_casts": "urine_casts",
            "granular_casts": "urine_casts", "bacteria": "urine_bacteria"}
    for test, key in plan.items():
        assert v0mod.legacy_analyte_key(test) == key, test
        assert key in CATALOGUE, key  # every target is a GT key
    assert v0mod.legacy_analyte_key("colour") is None
    assert v0mod.legacy_flag("ABNORMAL", "urine_protein", None) == "POSITIVE"
    assert v0mod.legacy_flag("NORMAL", "urine_nitrite", None) == "NEGATIVE"
    assert v0mod.legacy_flag("ABNORMAL", "urine_pus_cells", None) == "ABNORMAL"  # never HIGH or LOW
    assert v0mod.legacy_flag("NORMAL", "specific_gravity", 1.02) == "NORMAL"


def test_eval_job_and_result_serialisation():
    job = EvalJob("D001:photo:p2", "D001", "dev", "photo", [pathlib.Path("x.png")], [2], "female", 30)
    assert job.files == ("x.png",) and job.pages == (2,)
    with pytest.raises(ValueError):
        EvalJob("j", "r", "dev", "native", ("a.pdf",), (1,), "F", None)
    row = ExtractedRow(row_index=0, name_raw="K", review_reasons=[base.Reason("NR0-CRITICAL", "x")], payload=object())
    res = base.ExtractionResult(job_id="j", status="ok", rows=[row], timing={"pipeline_s": 1.0}, payload=object())
    d = res.to_dict()
    assert "payload" not in d and "timing" not in d and "payload" not in d["rows"][0]
    assert d["rows"][0]["review_reasons"] == [["NR0-CRITICAL", "x"]]
    assert "timing" in res.to_dict(include_timing=True)


# ======================================================================== import boundary (plan 2.2, GN-11)

ADAPTER_SIDE = {"tools/eval/adapters/__init__.py", "tools/eval/adapters/base.py",
                "tools/eval/adapters/pipeline_v0.py", "tools/eval/adapters/extracted_rows.py",
                "tools/eval/ocr_cache.py"}
PRODUCT = ("app", "clinical_reference")
ADAPTER_PKGS = ("tools.eval.adapters", "tools.eval.ocr_cache")


def _module_name(path: pathlib.Path) -> str:
    rel = path.relative_to(REPO).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: pathlib.Path) -> list[tuple[str, bool]]:
    """(absolute module, imported at module level) for every import statement in the file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pkg = _module_name(path).split(".")
    if path.name != "__init__.py":
        pkg = pkg[:-1]
    out: list[tuple[str, bool]] = []

    def visit(node: ast.AST, top: bool) -> None:
        for child in ast.iter_child_nodes(node):
            inner = top and not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if isinstance(child, ast.Import):
                out.extend((a.name, top) for a in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    stem = pkg[: len(pkg) - child.level + 1]
                    mod = ".".join(stem + ([child.module] if child.module else []))
                else:
                    mod = child.module or ""
                out.append((mod, top))
                out.extend((f"{mod}.{a.name}", top) for a in child.names)
            visit(child, inner)

    visit(tree, True)
    return out


def _hits(mod: str, prefixes: tuple[str, ...]) -> bool:
    return any(mod == p or mod.startswith(p + ".") for p in prefixes)


def test_judge_and_gt_side_never_import_app_or_adapters():
    files = sorted((REPO / "tools" / "eval").rglob("*.py"))
    assert files
    bad = []
    for f in files:
        rel = f.relative_to(REPO).as_posix()
        if rel in ADAPTER_SIDE:
            continue
        forbidden = PRODUCT if rel == "tools/eval/run.py" else PRODUCT + ADAPTER_PKGS  # run.py uses the registry
        bad += [(rel, m) for m, _ in _imports(f) if _hits(m, forbidden)]
    assert not bad, bad


def test_adapter_side_imports_app_only_lazily():
    bad = []
    for rel in sorted(ADAPTER_SIDE):
        bad += [(rel, m) for m, top in _imports(REPO / rel) if top and _hits(m, PRODUCT)]
    assert not bad, bad
    # and importing the whole adapter layer in a fresh interpreter loads no product module
    code = ("import sys, tools.eval.adapters, tools.eval.adapters.base, tools.eval.adapters.pipeline_v0, "
            "tools.eval.adapters.extracted_rows, tools.eval.ocr_cache; print(sorted(m for m in sys.modules if m == 'app' or m.startswith('app.') "
            "or m == 'clinical_reference'))")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


# ======================================================================== P2 T17: extracted_rows and confirmed_v1

def _row_fields(r) -> dict:
    """The review fields of one RowData, in ExtractedRow vocabulary (hand-listed from plans/P2.md 9.1)."""
    reasons = [] if not r.review_codes else None
    return dict(
        kind=r.kind, name_raw=r.name_raw or "", analyte_key=r.analyte_key, value_raw=r.value_raw or "",
        value_num=r.value_num, qualifier=r.qualifier, text_value=r.text_value, unit_raw=r.unit_raw or "",
        ref_low=r.ref_low, ref_high=r.ref_high, ref_text=r.ref_text, printed_flag=r.printed_flag,
        specimen=r.specimen, flag=r.prelim_flag or "UNKNOWN", needs_review=r.needs_review,
        codes=list(r.review_codes), confidence=r.confidence, origin=r.origin, source_page=r.source_page,
        source_text=r.source_text or "", source_bbox=r.source_bbox, reasons=reasons)


@pytest.mark.parametrize("gt_path", sorted(GOLDEN.glob("*.gt.json")), ids=lambda p: p.name.split(".")[0])
def test_ev01_adapter_rows_equal_extract_report_rows_field_by_field(ext, no_ocr_boxes, gt_path):
    from app.services.review.extract import extract_report

    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    pdf = str(gt_path.with_name(gt_path.name.replace(".gt.json", ".native.pdf")))
    patient = gt["patient"]
    direct = extract_report(pdf, "lab", patient["input_sex"], patient["input_age"])
    res = ext.extract(_job(pdf, sex=patient["input_sex"], age=patient["input_age"],
                           pages=tuple(range(1, len(gt["pages"]) + 1))))
    assert direct.status == "ok" and res.status == "ok" and len(direct.rows) > 5
    assert len(res.rows) == len(direct.rows) and [r.row_index for r in res.rows] == list(range(len(res.rows)))
    for got, want in zip(res.rows, direct.rows):
        assert got.payload is not None and got.payload == want  # the product's own RowData, unchanged
        exp = _row_fields(want)
        assert dict(kind=got.kind, name_raw=got.name_raw, analyte_key=got.analyte_key, value_raw=got.value_raw,
                    value_num=got.value_num, qualifier=got.qualifier, text_value=got.text_value,
                    unit_raw=got.unit_raw, ref_low=got.ref_low, ref_high=got.ref_high, ref_text=got.ref_text,
                    printed_flag=got.printed_flag, specimen=got.specimen, flag=got.flag,
                    needs_review=got.needs_review, codes=[c for c, _ in got.review_reasons],
                    confidence=got.confidence, origin=got.origin, source_page=got.source_page,
                    source_text=got.source_text, source_bbox=got.source_bbox,
                    reasons=None if got.review_reasons else []) == exp
        assert got.needs_review == bool(got.review_reasons)
        assert all(text for _, text in got.review_reasons)
    assert res.raw_text == direct.raw_text
    assert [(c, w) for c, w in res.report_review_items] == [("NR-REPORT", w) for w in direct.warnings]
    assert res.review_all == direct.review_all
    assert res.meta["page_count"] == len(gt["pages"]) and res.meta["extractor_version"] == direct.extractor_version
    assert sum(res.meta["review_code_counts"].values()) == sum(len(r.review_reasons) for r in res.rows)


def test_ev01_status_and_review_all_semantics(ext, no_ocr_boxes, tmp_path):
    empty = ext.extract(_job(_tiny_pdf(tmp_path / "e.pdf", ["Report of nothing in particular"])))
    assert empty.status == "empty" and empty.review_all and empty.extracted == []
    assert empty.pre_review_headline == "unknown"  # nothing to confirm
    failed = ext.extract(_job(str(tmp_path / "missing.pdf")))
    assert failed.status == "failed" and failed.review_all and failed.rows == [] and failed.meta["error"]
    assert failed.pre_review_headline == "unknown"
    ok = ext.extract(_job(_tiny_pdf(tmp_path / "k.pdf", ["Potassium 6.9 mmol/L 3.5-5.1"])))
    # the headline the report gets if confirmed as shown: Table C, K 6.9 > 6.5 (computed in the adapter, S1)
    assert ok.status == "ok" and not ok.review_all and ok.pre_review_headline == "critical"


def test_ev01_photo_job_maps_page_one_to_the_gt_page(ext, no_ocr_boxes, tmp_path, monkeypatch):
    """A photo job is one page of a longer report: the image's page 1 is page ``job.pages[0]``."""
    from PIL import Image

    import app.services.ocr_service as ocr_service

    img = tmp_path / "p2.png"
    Image.new("RGB", (400, 100), "white").save(img)
    box = [[10, 10], [200, 10], [200, 30], [10, 30]]
    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [
        {"text": "Potassium 6.9 mmol/L 3.5-5.1", "confidence": 0.97, "bbox": box}])
    res = ext.extract(_job(str(img), rendering="photo", pages=(2,)))
    assert res.status == "ok" and len(res.extracted) == 1
    assert res.extracted[0].source_page == 2 and res.extracted[0].origin == "ocr"
    assert res.extracted[0].analyte_key == "potassium" and res.meta["ocr_methods"] == ["ocr"]


def test_ev02_scorer_calls_the_product_functions(monkeypatch):
    import app.services.review.rows as rows_mod
    import app.services.review.scoring as scoring

    calls = {"score": [], "edit": [], "manual": []}
    real_score, real_edit, real_manual = scoring.score_confirmed_rows, rows_mod.apply_row_edit, rows_mod.build_manual_row

    def spy_score(rows, **kw):
        calls["score"].append((len(rows), kw))
        return real_score(rows, **kw)

    def spy_edit(parsed, **kw):
        calls["edit"].append(sorted(kw))
        return real_edit(parsed, **kw)

    def spy_manual(**kw):
        calls["manual"].append(sorted(kw))
        return real_manual(**kw)

    monkeypatch.setattr(scoring, "score_confirmed_rows", spy_score)
    monkeypatch.setattr(rows_mod, "apply_row_edit", spy_edit)
    monkeypatch.setattr(rows_mod, "build_manual_row", spy_manual)
    scorer = get_scorer("confirmed_v1")
    assert isinstance(scorer, ConfirmedV1Scorer) and (scorer.name, scorer.version) == ("confirmed_v1", "1")
    assert isinstance(scorer, base.Scorer)
    edited = _confirmed("potassium", 6.9, "mmol/L", 3.5, 5.1)
    added = ConfirmedRow(name_raw="Sodium", analyte_key="sodium", value_raw="139", value_num=139.0,
                         unit_raw="mmol/L", ref_low=135.0, ref_high=145.0, specimen="serum", origin="added")
    res = scorer.score([edited, added], "male", 40)
    assert isinstance(res, ScoreResult)
    assert calls["score"] == [(2, {"sex": "male", "age": 40})]  # the one product scorer, no patient id or history
    assert len(calls["manual"]) == 1 and len(calls["edit"]) == 2  # build_manual_row itself applies the edit policy
    # an edit passes every value field and clears the printed flag (the PATCH path, plans/P2.md 7.2)
    assert calls["edit"][0] == sorted(["name_raw", "value", "unit_raw", "ref_low", "ref_high", "ref_text",
                                       "printed_flag", "specimen"])


def test_ev02_accepted_row_is_scored_as_extracted_and_flags_align(ext, no_ocr_boxes, tmp_path):
    pdf = _tiny_pdf(tmp_path / "k.pdf", ["Potassium 6.9 mmol/L 3.5-5.1", "Sodium 139 mmol/L 135-145"])
    res = ext.extract(_job(pdf))
    assert len(res.extracted) == 2
    first, second = (ConfirmedRow.from_extracted(r) for r in res.extracted)
    rows = [first, second, ConfirmedRow.from_extracted(res.extracted[0])]
    assert all(isinstance(r.payload, __import__("app.services.review.rows", fromlist=["RowData"]).RowData)
               for r in rows)
    out = ConfirmedV1Scorer().score(rows, None, None)
    assert out.headline == "critical" and out.label_raw.lower() == "critical"  # Table C: K 6.9 > 6.5
    # row 3 is an identical duplicate of row 1 (the clinician accepted it twice): it takes the survivor's flag (the engine merges it)
    assert out.row_flags == ["CRITICAL_HIGH", "NORMAL", "CRITICAL_HIGH"]


def test_ev03_flagged_misread_is_corrected_by_the_simulated_clinician_and_scores_critical():
    from tests.test_eval_matching import ext_row, gt_row
    from tests.test_eval_metrics import job, report
    from tools.eval import metrics as me

    k_true = gt_row("potassium", 6.9, "mmol/L", 3.5, 5.1)
    assert k_true["is_critical"] and k_true["flag"] == "CRITICAL_HIGH"  # Table C: K > 6.5
    # the product read 4.2 (a digit error) and flagged the row for review (e.g. low OCR confidence)
    misread = ext_row(k_true, 0, value_raw="4.2", value_num=4.2, flag="NORMAL", needs_review=True,
                      review_reasons=[base.Reason("NR-OCR", "Hard to read on the scan")])
    gt = report([k_true])
    rec = me.job_record(job(gt["report_id"]), gt, _extraction([misread], pre="normal"), ConfirmedV1Scorer())
    c = rec.counts
    assert (c["pairs"], c["correct"], c["m1_wrong"]) == (1, 0, 0)  # a wrong value, but flagged: not silent
    assert c["m2_num"] == 1 and c["m2_post_num"] == 1  # flagged before review, CRITICAL after the edit
    assert rec.confirmed_headline == "critical" and rec.gt_headline == "critical"
    assert c["m4_post_num"] == 0 and c["m5_num"] == 1


def _extraction(rows, pre="normal"):
    return base.ExtractionResult(job_id="j", status="ok", rows=list(rows), pre_review_headline=pre)


def test_ev08_decimal_comma_gt_row_scores_the_gt_number():
    # GT text "6,9" (a decimal-comma report) with the structured value 6.9: the scorer must pass the number, never
    # re-parse the text (the product refuses "6,9" from a typist: INVALID_VALUE)
    row = ConfirmedRow(name_raw="Potassium", analyte_key="potassium", value_raw="6,9", value_num=6.9,
                       unit_raw="mmol/L", ref_low=3.5, ref_high=5.1, specimen="serum", origin="edited")
    out = ConfirmedV1Scorer().score([row], "female", 50)
    assert out.row_flags == ["CRITICAL_HIGH"] and out.headline == "critical"  # Table C: K 6.9 > 6.5
    four_two = ConfirmedRow(name_raw="Potassium", analyte_key="potassium", value_raw="4,2", value_num=4.2,
                            unit_raw="mmol/L", ref_low=3.5, ref_high=5.1, specimen="serum", origin="added")
    out = ConfirmedV1Scorer().score([four_two], "female", 50)
    assert out.row_flags == ["NORMAL"] and out.headline == "normal"


def test_ev08_microscopy_range_text_is_read_as_the_product_reads_it():
    row = ConfirmedRow(name_raw="Pus cells", analyte_key="urine_pus_cells", value_raw="20-25", text_value="20-25",
                       unit_raw="/hpf", ref_low=0.0, ref_high=5.0, specimen="urine", origin="edited")
    out = ConfirmedV1Scorer().score([row], None, None)
    assert out.row_flags[0] not in ("NORMAL", "UNKNOWN") and not out.row_flags[0].startswith("CRITICAL")
    assert out.headline == "abnormal"  # 20-25 pus cells/hpf against 0-5 is abnormal, never a blood critical (S5)


def test_ev09_heldout_quiet_mode_the_adapter_writes_nothing(ext, no_ocr_boxes, tmp_path, capfd):
    from tools.eval import hygiene

    pdf = _tiny_pdf(tmp_path / "k.pdf", ["Potassium 6.9 mmol/L 3.5-5.1", "Glucose 12.0.4 mg/dL"])
    job = EvalJob("H900:native", "H900", "heldout", "native", (pdf,), (1,), "male", 40)
    capfd.readouterr()
    with hygiene.quiet():
        res = ext.extract(job)
    captured = capfd.readouterr()
    assert res.status == "ok" and (captured.out, captured.err) == ("", "")
    # and the module itself has no print or logging call that could carry a value
    tree = ast.parse((REPO / "tools/eval/adapters/extracted_rows.py").read_text())
    names = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    attrs = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "print" not in names and not ({"debug", "info", "warning", "error", "exception"} & attrs)
