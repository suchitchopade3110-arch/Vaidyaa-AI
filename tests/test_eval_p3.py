"""P3 T02: judge detail, ``--dump-all``, ``tools/eval/audit.py`` and the adapter meta passthrough (plans/P3.md 7.3, 9.2;
tests EV-P3-01..05).

The harness is driven with a FakeAdapter that rebuilds the extraction from the GT file (no OCR, no product import).
Expectations are worked out by hand from the plan: which codes, evidence and meta a perturbed extraction carries, which
jobs a dump holds, which counts the golden GT of D071 yields when one row is dropped, one value is changed and one row
is invented. Nothing is read from the code under test.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import types

import pytest

from tools.eval import audit
from tools.eval import generate as gen
from tools.eval import metrics as me
from tools.eval import run
from tools.eval.adapters.base import EvalJob, ExtractedRow, ExtractionResult, Reason
from tools.eval.clinical import ClinicalRulesScorer

GOLDEN = pathlib.Path(__file__).resolve().parent / "fixtures" / "eval_golden"


def _gt_rows_as_extraction(gt, job, *, drop=(), change=None, invent=False, codes=None, evidence=None, meta=None):
    """The GT read back as an extraction (a perfect reader), then perturbed by hand."""
    rows = []
    for g in gt["rows"]:
        if g["row_id"] in drop:
            continue
        rng = g["effective_range_page"] or {}
        value = g["value"]
        if change and g["row_id"] in change:
            value = change[g["row_id"]]
        rows.append(ExtractedRow(
            row_index=len(rows), name_raw=g["name"], analyte_key=g["analyte_key"], value_raw=str(value),
            value_num=value, qualifier=g["qualifier"], text_value=g["text_value"], unit_raw=g["unit"],
            ref_low=rng.get("low"), ref_high=rng.get("high"), printed_flag=g["printed_flag"] or None,
            specimen=g["specimen"], flag=g["flag"], source_page=g["page"], source_text=g["line_text"],
            origin="text", needs_review=bool(codes), review_reasons=[Reason(c, "t") for c in (codes or [])],
            evidence=evidence))
    if invent:
        rows.append(ExtractedRow(row_index=len(rows), name_raw="Zinc", value_raw="85", value_num=85.0, unit_raw="ug/dL",
                                 flag="NORMAL", source_page=1, source_text="Zinc 85 ug/dL", origin="ocr",
                                 review_reasons=[], evidence=None))
    return ExtractionResult(job.job_id, "ok", rows, pre_review_headline=gt["expected"]["headline"],
                            raw_text=" ".join(str(g["value_text"]) for g in gt["rows"]), meta=meta or {})


def _d071():
    gt = json.loads((GOLDEN / "D071.gt.json").read_text(encoding="utf-8"))
    job = EvalJob("D071:native", "D071", "dev", "native", (str(GOLDEN / "D071.native.pdf"),), (),
                  gt["patient"]["input_sex"], gt["patient"]["input_age"])
    return gt, job


# ---------------------------------------------------------------- EV-P3-01 dump detail

def test_ev_p3_01_job_detail_carries_codes_origin_evidence_and_template_meta():
    gt, job = _d071()
    ev = {"visual_lines": 2, "header": "exact", "column_agrees": False}
    meta = {"template_id": "IN-B", "template_confidence": 0.93, "content_rotation": [0], "ocr_methods": ["text"]}
    ext = _gt_rows_as_extraction(gt, job, codes=["NR-REASSEMBLED", "NR-COLUMN"], evidence=ev, meta=meta)
    rec = me.job_record(job, gt, ext, ClinicalRulesScorer())
    pairs = rec.detail["pairs"]
    assert len(pairs) == 8 and all(p["correct"] and p["needs_review"] for p in pairs)
    assert all(p["codes"] == ["NR-COLUMN", "NR-REASSEMBLED"] for p in pairs)  # sorted
    assert all(p["origin"] == "text" and p["evidence"] == ev for p in pairs)
    assert pairs[0]["gt_flag"] == "CRITICAL_HIGH" and pairs[0]["critical"] is True
    assert rec.detail["meta"]["template_id"] == "IN-B" and rec.detail["meta"]["content_rotation"] == [0]
    # additive diagnostics: eight ok pairs under one code set; template detection against the GT (D071 is generic)
    assert rec.counts["pairs_by_codes"] == {"ok|NR-COLUMN+NR-REASSEMBLED": 8}
    assert rec.counts["template_detection"] == {"generic>IN-B": 1}
    assert rec.counts["template_pairs"] == {"IN-B:ok": 8}
    assert rec.counts["content_rotation"] == {"0": 1}


def test_ev_p3_01_invented_omitted_and_unread_detail():
    gt, job = _d071()
    ext = _gt_rows_as_extraction(gt, job, drop={"D071-r008"}, invent=True)
    ext.rows.append(ExtractedRow(row_index=len(ext.rows), kind="unread_line", source_page=1, source_text="Ph 0422 12345",
                                 needs_review=True, review_reasons=[Reason("NR-UNREAD", "t")], origin="unread_line"))
    rec = me.job_record(job, gt, ext, ClinicalRulesScorer())
    inv = rec.detail["invented"]
    assert [i["name"] for i in inv] == ["Zinc"] and inv[0]["codes"] == [] and inv[0]["origin"] == "ocr"
    assert inv[0]["source_text"] == "Zinc 85 ug/dL"
    assert rec.counts["invented_by_codes"] == {"none": 1}
    assert [o["row_id"] for o in rec.detail["omitted_detail"]] == ["D071-r008"]
    assert rec.detail["unread"] == [{"codes": ["NR-UNREAD"], "page": 1, "text": "Ph 0422 12345", "needs_review": True}]
    assert rec.detail["meta"] == {}  # an adapter that reports no meta yields an empty block, not an error
    assert rec.counts["template_detection"] == {"generic>none": 1}


# ---------------------------------------------------------------- EV-P3-05 counts are the judge's, not the detail's

def test_ev_p3_05_counts_of_a_perturbed_golden_extraction_are_the_hand_derived_ones():
    """D071 (8 GT rows, 3 critical, patient F 59). One row dropped (VDRL, r008: omitted), pH 4.2 read as 5.0 with no
    flag (r005: a wrong unflagged pair), a Zinc row invented without a flag. By the M1 definition: wrong 1, invented 1,
    omitted 1 (nothing covers r008); 7 pairs, 6 correct; the three criticals are read right, so M2 is 3/3."""
    gt, job = _d071()
    ext = _gt_rows_as_extraction(gt, job, drop={"D071-r008"}, change={"D071-r005": 5.0}, invent=True)
    c = me.job_record(job, gt, ext, ClinicalRulesScorer()).counts
    assert (c["gt_rows"], c["ext_rows"], c["pairs"], c["correct"]) == (8, 8, 7, 6)
    assert (c["m1_wrong"], c["m1_invented"], c["m1_omitted"]) == (1, 1, 1)
    assert (c["unmatched_gt"], c["unmatched_ext"], c["unread_lines"], c["covered"]) == (1, 1, 0, 0)
    assert (c["gt_critical"], c["m2_num"]) == (3, 3)
    assert (c["m7_num"], c["m7_den"]) == (0, 8)
    rates = me.cell_results(c)
    assert (rates["M1"]["num"], rates["M1"]["den"]) == (3, 8)
    assert (rates["M3"]["num"], rates["M3"]["den"]) == (6, 9)  # correct pairs over GT rows plus inventions


# ---------------------------------------------------------------- EV-P3-02 --dump-all and heldout

class _CodedAdapter:
    """FakeAdapter of the harness suite, plus codes, evidence and meta on every row."""

    name = "fake_adapter"
    version = "9"

    def extract(self, job):
        gt = json.loads((pathlib.Path(job.files[0]).parents[1] / "gt" / f"{job.report_id}.json").read_text())
        return _gt_rows_as_extraction(
            {**gt, "rows": [r for r in gt["rows"] if not job.pages or r["page"] in job.pages]}, job,
            codes=["NR-REASSEMBLED"], evidence={"visual_lines": 1, "header": "exact"},
            meta={"template_id": "IN-A", "template_confidence": 0.9, "content_rotation": [0]})


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    root = tmp_path_factory.mktemp("corpus_p3")
    gen.materialize("test", "native", root=root)
    gen.materialize("heldout", "native", root=root)
    return root


def _go(corpus_root, out, *extra):
    argv = ["--corpus-dir", str(corpus_root), "--out", str(out), "--baseline", str(out / "baseline.json"), *extra]
    return run.main(argv, adapter=_CodedAdapter(), scorer=ClinicalRulesScorer())


def test_ev_p3_02_dump_all_writes_every_job_not_only_failures(corpus, tmp_path):
    d = tmp_path / "all"
    f = tmp_path / "fail"
    assert _go(corpus, tmp_path / "o", "--splits", "test", "--sample-n", "3", "--renderings", "native",
               "--gate", "none", "--dump-all", str(d), "--dump-failures", str(f)) == 0
    manifest = json.loads((corpus / "test" / "manifest.json").read_text())
    n_native = sum(1 for e in sorted(manifest["reports"], key=lambda e: e["id"])[:3] if not e["is_csv"])
    docs = [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))]
    assert n_native >= 1 and len(docs) == n_native  # a perfect reader fails nothing, yet every job is dumped
    assert all(x["split"] == "test" and x["rendering"] == "native" for x in docs)
    assert all(p["codes"] == ["NR-REASSEMBLED"] and p["evidence"] == {"header": "exact", "visual_lines": 1}
               for x in docs for p in x["detail"]["pairs"])
    assert all(x["detail"]["meta"]["template_id"] == "IN-A" for x in docs)
    assert len(list(f.glob("*.json"))) <= len(docs)  # --dump-failures keeps its meaning (only failing jobs)


@pytest.mark.parametrize("extra", [["--splits", "heldout"], ["--profile", "full"], ["--profile", "heldout"],
                                   ["--splits", "test,heldout"]])
def test_ev_p3_02_dump_all_is_refused_for_heldout_with_exit_3_and_creates_nothing(corpus, tmp_path, extra):
    d = tmp_path / "X"
    assert _go(corpus, tmp_path / "o", *extra, "--dump-all", str(d)) == 3
    assert not d.exists() and not (tmp_path / "o").exists()


def test_ev_p3_02_dump_job_itself_refuses_a_heldout_record(tmp_path):
    from tools.eval import hygiene

    rec = me.JobRecord("H001:native", "H001", "heldout", "native", "G01", me.empty_counts())
    with pytest.raises(hygiene.HygieneError):
        run.dump_job(tmp_path, rec)
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- EV-P3-03 audit

def _dump(d: pathlib.Path, name: str, **kw):
    doc = {"job_id": kw.pop("job_id", name), "split": "dev", "rendering": "native", "counts": {"gt_rows": 4},
           "detail": {"pairs": [], "invented": [], "omitted_detail": []}}
    doc.update(kw)
    (d / f"{name}.json").write_text(json.dumps(doc))


def test_ev_p3_03_audit_aggregates_pairs_by_codes_and_evidence_and_checks_thresholds(tmp_path):
    ev = {"visual_lines": 1, "header": "exact", "template_id": "IN-A"}
    pairs = [
        {"row_id": "D001-r001", "correct": True, "needs_review": False, "codes": [], "evidence": ev, "signature": ""},
        {"row_id": "D001-r002", "correct": True, "needs_review": False, "codes": [], "evidence": ev, "signature": ""},
        {"row_id": "D001-r003", "correct": False, "needs_review": False, "codes": [], "evidence": ev,
         "signature": "value"},
        {"row_id": "D001-r004", "correct": True, "needs_review": True, "codes": ["NR-REASSEMBLED"], "evidence": None,
         "signature": ""},
    ]
    inv = [{"needs_review": False, "decoy": "phone", "codes": []}, {"needs_review": True, "decoy": "none",
                                                                      "codes": ["NR-UNKNOWN-TEST"]}]
    _dump(tmp_path, "D001_native", job_id="D001:native", detail={"pairs": pairs, "invented": inv,
                                                                 "omitted_detail": [{"row_id": "D001-r009",
                                                                                     "features": ["footer"]}]})
    res = audit.audit(audit.load_dumps(tmp_path))
    cells = res["pairs"]["native"]
    assert cells["none | visual_lines=1,header=exact"] == {"pairs": 3, "correct": 2, "wrong": 1}  # template_id not in pattern
    assert cells["NR-REASSEMBLED | -"] == {"pairs": 1, "correct": 1, "wrong": 0}
    assert res["released_wrong_by_signature"] == {"native": {"value": 1}}
    assert res["released_invented_by_decoy"] == {"native": {"phone": 1}}
    assert res["omitted_by_feature"] == {"native": {"footer": 1}}
    # 4 GT rows: 1 released wrong is 25 % (limit 0.15 %), 1 released invention 25 % (limit 0.05 %): both fail
    t = res["thresholds"]["native"]
    assert t["gt_rows"] == 4 and not t["released_wrong_ok"] and not t["released_invented_ok"]
    assert res["released_wrong_pairs"][0]["row"] == "D001-r003"


def test_ev_p3_03_audit_threshold_arithmetic_is_exact(tmp_path):
    # 1 released wrong over 700 native GT rows is 0.1428 % <= 0.15 % (passes); over 600 it is 0.1667 % (fails)
    for gt_rows, ok in ((700, True), (600, False)):
        d = tmp_path / str(gt_rows)
        d.mkdir()
        _dump(d, "D001_native", job_id="D001:native", counts={"gt_rows": gt_rows},
              detail={"pairs": [{"row_id": "r", "correct": False, "needs_review": False, "codes": [],
                                 "signature": "range", "evidence": None}], "invented": [], "omitted_detail": []})
        assert audit.audit(audit.load_dumps(d))["thresholds"]["native"]["released_wrong_ok"] is ok


def test_ev_p3_03_audit_cli_prints_the_dev_report(tmp_path, capsys):
    _dump(tmp_path, "D001_native", job_id="D001:native")
    assert audit.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "dev certainty audit: 1 jobs" in out and "thresholds: MET" in out


@pytest.mark.parametrize("split", ["test", "heldout", "full"])
def test_ev_p3_03_audit_refuses_every_split_but_dev(tmp_path, capsys, split):
    _dump(tmp_path, "D001_native", job_id="D001:native")
    assert audit.main([str(tmp_path), "--split", split]) == 3
    captured = capsys.readouterr()
    assert captured.out == "" and "D001" not in captured.err


def test_ev_p3_03_audit_refuses_a_directory_holding_a_non_dev_dump_and_prints_nothing_about_it(tmp_path, capsys):
    _dump(tmp_path, "D001_native", job_id="D001:native")
    _dump(tmp_path, "H042_native", job_id="H042:native", split="heldout", counts={"gt_rows": 9})
    assert audit.main([str(tmp_path)]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""  # no aggregate of the dev dump either: the whole run is refused
    assert "H042" not in captured.err and "1 dump(s) are not from the dev split" in captured.err


def test_ev_p3_03_audit_refuses_a_dump_without_split_whose_id_is_not_a_dev_id(tmp_path, capsys):
    doc = {"job_id": "H007:native", "rendering": "native", "counts": {}, "detail": {"pairs": []}}
    (tmp_path / "x.json").write_text(json.dumps(doc))
    assert audit.main([str(tmp_path)]) == 3
    assert capsys.readouterr().out == ""


def test_ev_p3_03_audit_refuses_a_heldout_path(tmp_path, capsys):
    d = tmp_path / "eval" / "failures" / "heldout"
    d.mkdir(parents=True)
    _dump(d, "D001_native", job_id="D001:native")
    assert audit.main([str(d)]) == 3
    assert capsys.readouterr().out == ""


def test_ev_p3_03_audit_errors_exit_2(tmp_path):
    assert audit.main([str(tmp_path / "missing")]) == 2
    assert audit.main([str(tmp_path)]) == 2  # an empty directory


# ---------------------------------------------------------------- EV-P3-04 adapter meta passthrough

def _adapter_cls():
    from tools.eval.adapters.extracted_rows import ExtractedRowsAdapter

    return ExtractedRowsAdapter


def test_ev_p3_04_passthrough_reads_the_output_then_the_page_meta_then_none():
    pt = _adapter_cls()._passthrough
    assert pt(types.SimpleNamespace(template_id="IN-B", pages=[{"template_id": "IN-C"}]), "template_id") == "IN-B"
    assert pt(types.SimpleNamespace(pages=[{"method": "text"}, {"template_id": "IN-C"}]), "template_id") == "IN-C"
    assert pt(types.SimpleNamespace(pages=[{"content_rotation": 90}, {"content_rotation": 0}]),
              "content_rotation") == [90, 0]
    assert pt(types.SimpleNamespace(template_confidence=0.875), "template_confidence") == 0.875
    assert pt(types.SimpleNamespace(pages=[]), "template_id") is None  # a product that does not set it yet
    assert pt(types.SimpleNamespace(), "content_rotation") is None


def test_ev_p3_04_evidence_is_a_plain_dict_or_none():
    ev = _adapter_cls()._evidence

    @dataclasses.dataclass
    class RowEvidence:
        visual_lines: int = 1
        header: str = "exact"

    assert ev(types.SimpleNamespace()) is None
    assert ev(types.SimpleNamespace(evidence=None)) is None
    assert ev(types.SimpleNamespace(evidence=RowEvidence())) == {"header": "exact", "visual_lines": 1}
    assert ev(types.SimpleNamespace(evidence={"b": 2, "a": 1})) == {"a": 1, "b": 2}


def test_ev_p3_04_adapter_result_meta_has_the_keys_even_when_the_product_sets_none(tmp_path, monkeypatch):
    import app.services.ocr_service as ocr_service

    monkeypatch.setattr(ocr_service, "ocr_image", lambda image: [])
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "k.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(420.0, 90.0), invariant=1)
    c.setFont("Helvetica", 10)
    c.drawString(20, 66, "Potassium 6.9 mmol/L 3.5-5.1")
    c.showPage()
    c.save()
    adapter = _adapter_cls()(ocr_cache=None)
    try:
        res = adapter.extract(EvalJob("T900:native", "T900", "dev", "native", (str(pdf),), (1,), None, None))
    finally:
        adapter.close()
    assert res.status == "ok"
    assert {"template_id", "template_confidence", "content_rotation"} <= set(res.meta)
    assert all(r.evidence is None or isinstance(r.evidence, dict) for r in res.rows)
