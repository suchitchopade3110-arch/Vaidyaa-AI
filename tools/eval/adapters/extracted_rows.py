"""ExtractedRowsAdapter and ConfirmedV1Scorer for the eval harness (E5; plans/P2.md section 9).

``ExtractedRowsAdapter`` calls the product's own extraction function, ``app.services.review.extract.extract_report``
(the function the Celery extraction task calls), and maps each ``RowData`` 1:1 onto ``ExtractedRow``. Nothing is
re-implemented and nothing is spied on: the rows the harness measures are the rows the Review screen shows. The
hermetic environment, the three stubs and the OCR cache are v0's (imported from ``pipeline_v0``, which stays unchanged).

``ConfirmedV1Scorer`` scores a simulated clinician's confirmed rows with the product's own ``score_confirmed_rows``,
after turning edits and additions into engine input with ``rows.apply_row_edit`` / ``rows.build_manual_row`` (the
PATCH path), so what the eval measures is what the product scores on Confirm.

``pre_review_headline`` ("the headline the report would get if confirmed as shown", used by M6 and M5-pre only) is
computed here, in the adapter, by scoring the rows as shown; the product never computes a result before a clinician
confirms (S1).

``app`` is imported only lazily, inside adapter / scorer construction (plan 2.2).
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re
import time
from collections import Counter
from collections.abc import MutableMapping
from typing import Any, Sequence

from tools.eval.adapters.base import (
    EvalJob,
    ExtractedRow,
    ExtractionResult,
    Reason,
    ScoreResult,
    headline_from_label,
)
from tools.eval.adapters.pipeline_v0 import (
    PipelineV0Adapter,
    _Patches,
    _groq_disabled,
    _no_rag,
    _no_urinalysis_kb,
    prepare_hermetic_env,
    restore_env,
)

ADAPTER_NAME = "extracted_rows"
ADAPTER_VERSION = "1"
SCORER_NAME = "confirmed_v1"
SCORER_VERSION = "1"

NR_REPORT = "NR-REPORT"
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
_RANGE_TEXT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$")


def _reasons(row: Any) -> list[Reason]:
    """``(code, text)`` per review code. The product joins the texts with "; " in code order; when that split does
    not line up with the codes, every code carries the whole sentence."""
    codes = list(row.review_codes or [])
    if not codes:
        return []
    whole = row.review_reason or ""
    parts = whole.split("; ")
    if len(parts) == len(codes):
        return [Reason(c, t) for c, t in zip(codes, parts)]
    return [Reason(c, whole) for c in codes]


class ExtractedRowsAdapter:
    """The review-flow extraction, observed (plans/P2.md 9.1). Context manager, or call ``close()``."""

    name = ADAPTER_NAME
    version = ADAPTER_VERSION

    def __init__(self, *, ocr_cache: Any = "default", environ: MutableMapping[str, str] | None = None,
                 dotenv_path: str | os.PathLike | None = None) -> None:
        import sys

        self._environ = os.environ if environ is None else environ
        self.app_preimported = "app" in sys.modules
        self._env_previous = prepare_hermetic_env(self._environ, dotenv_path)
        self._stubs = _Patches()
        self._closed = True
        try:
            import app.pipeline as pipeline  # lazy: only after the hermetic env is in place
            import app.services.clinical_ner_service as ner
            import app.services.ingest_urinalysis_kb as kb
            import app.services.ocr_service as ocr_service
            import app.services.review.extract as extract_mod
            import app.services.review.scoring as scoring

            self._pipeline = pipeline
            self._ocr_service = ocr_service
            self._extract = extract_mod
            self._scoring = scoring
            self._stubs.set(pipeline, "_rag_service", _no_rag)
            self._stubs.set(ner, "_call_groq", _groq_disabled)
            self._stubs.set(kb, "query_urinalysis_kb", _no_urinalysis_kb)
            self.cache = PipelineV0Adapter._make_cache(ocr_cache)
        except BaseException:
            self.close()
            raise
        self._closed = False

    # -- lifecycle
    def close(self) -> None:
        self._stubs.restore()
        if getattr(self, "_env_previous", None) is not None:
            restore_env(self._env_previous, self._environ)
            self._env_previous = None
        self._closed = True

    def __enter__(self) -> "ExtractedRowsAdapter":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- extraction
    def extract(self, job: EvalJob) -> ExtractionResult:
        if self._closed:
            raise RuntimeError("ExtractedRowsAdapter is closed")
        if len(job.files) != 1:
            raise ValueError(f"{job.job_id}: a job has exactly one input file, got {len(job.files)}")
        self._environ.pop("GROQ_API_KEY", None)  # stays hermetic even if something re-inserted it
        h0, m0 = (self.cache.hits, self.cache.misses) if self.cache is not None else (0, 0)
        t0 = time.perf_counter()
        patches = _Patches()
        try:
            if self.cache is not None:
                patches.set(self._ocr_service, "ocr_image", self.cache.wrap(self._ocr_service.ocr_image))
            out = self._extract.extract_report(job.files[0], "lab", job.sex, job.age)
        finally:
            patches.restore()
        result = self._build_result(job, out)
        result.timing = {"extract_s": round(time.perf_counter() - t0, 4)}
        if self.cache is not None:
            result.timing["ocr_cache"] = {"hits": self.cache.hits - h0, "misses": self.cache.misses - m0}
        return result

    def _build_result(self, job: EvalJob, out: Any) -> ExtractionResult:
        is_image = pathlib.Path(job.files[0]).suffix.lower() in _IMAGE_SUFFIXES
        photo_page = job.pages[0] if (is_image and len(job.pages) == 1) else None
        failed = out.status != "ok"
        rows = [self._row(i, r, photo_page) for i, r in enumerate(out.rows)] if not failed else []
        has_row = any(r.kind == "row" for r in rows)
        status = "failed" if failed else ("ok" if has_row else "empty")
        review_all = bool(failed or out.review_all)
        items = [Reason(NR_REPORT, str(w)) for w in out.warnings] if not failed else []

        pre_headline, label = "unknown", None
        if status == "ok":
            shown = self._scoring.accept_as_shown(out.rows)
            unread = sum(1 for r in out.rows if r.kind == "unread_line")
            scored = self._scoring.score_confirmed_rows(shown, sex=job.sex, age=job.age, unread_line_count=unread)
            label = getattr(scored.response, "risk_label", None)
            pre_headline = headline_from_label(label)

        codes = Counter(c for r in rows for c, _ in r.review_reasons)
        meta: dict[str, Any] = {
            "ocr_methods": [str(p.get("method", "")) for p in out.pages],
            "page_count": len(out.pages),
            "ocr_confidence": out.ocr_confidence,
            "file_kind": out.file_kind,
            "extractor_version": out.extractor_version,
            "unread_count": out.unread_count,
            "review_code_counts": dict(sorted(codes.items())),
            # P3 T02 passthrough: read with getattr, so the adapter works before the product sets these
            "template_id": self._passthrough(out, "template_id"),
            "template_confidence": self._passthrough(out, "template_confidence"),
            "content_rotation": self._passthrough(out, "content_rotation"),
        }
        if failed:
            meta["error"] = str(out.error_code or "failed")
        return ExtractionResult(
            job_id=job.job_id, status=status, rows=rows, report_review_items=items, review_all=review_all,
            pre_review_headline=pre_headline, product_label=label, raw_text=out.raw_text, adapter=self.name,
            adapter_version=self.version, meta=meta, payload={"output": out},
        )

    @staticmethod
    def _evidence(r: Any) -> dict[str, Any] | None:
        """The row's ``evidence`` (P3 ``RowEvidence``) as a plain dict, or None when the product has none."""
        ev = getattr(r, "evidence", None)
        if ev is None:
            return None
        if dataclasses.is_dataclass(ev) and not isinstance(ev, type):
            ev = dataclasses.asdict(ev)
        if not isinstance(ev, dict):
            return {"value": str(ev)}
        return {str(k): ev[k] for k in sorted(ev, key=str)}

    @staticmethod
    def _passthrough(out: Any, name: str) -> Any:
        """``out.<name>``, else the first page meta that carries it (the product stores template and rotation in
        ``pages[*]``), else None. Plain values only (str, number, list of them)."""
        v = getattr(out, name, None)
        if v is None:
            pages = [p for p in (getattr(out, "pages", None) or []) if isinstance(p, dict) and p.get(name) is not None]
            if pages:
                v = pages[0][name] if name != "content_rotation" else [p[name] for p in pages]
        if isinstance(v, (str, int, float, bool)) or v is None:
            return v
        if isinstance(v, (list, tuple)) and all(isinstance(x, (str, int, float, bool)) for x in v):
            return list(v)
        return str(v)

    @staticmethod
    def _row(index: int, r: Any, photo_page: int | None) -> ExtractedRow:
        page = photo_page if (photo_page is not None and r.source_page is not None) else r.source_page
        return ExtractedRow(
            row_index=index, kind=r.kind, name_raw=r.name_raw or "", analyte_key=r.analyte_key,
            value_raw=r.value_raw or "", value_num=r.value_num, qualifier=r.qualifier, text_value=r.text_value,
            unit_raw=r.unit_raw or "", ref_low=r.ref_low, ref_high=r.ref_high, ref_text=r.ref_text,
            printed_flag=r.printed_flag, specimen=r.specimen or "unknown", flag=r.prelim_flag or "UNKNOWN",
            needs_review=bool(r.needs_review), review_reasons=_reasons(r), confidence=r.confidence, origin=r.origin,
            source_page=page, source_text=r.source_text or "",
            source_bbox=list(r.source_bbox) if r.source_bbox else None,
            evidence=ExtractedRowsAdapter._evidence(r), payload=r,
        )


class ConfirmedV1Scorer:
    """Scores confirmed rows with the product's ``score_confirmed_rows`` (plans/P2.md 9.2).

    ``accepted`` with a ``RowData`` payload: that row as is. ``edited``: ``apply_row_edit`` on the payload (a blank
    row without one) with every value field of the row and ``printed_flag=None``, the PATCH path. ``added``:
    ``build_manual_row``. Structured values are passed directly, so a decimal-comma GT text is never re-parsed."""

    name = SCORER_NAME
    version = SCORER_VERSION

    def __init__(self) -> None:
        from app.services.lab_engine.models import ParsedRow
        from app.services.review import rows as rows_mod
        from app.services.review import scoring

        self._ParsedRow = ParsedRow
        self._rows = rows_mod
        self._scoring = scoring

    def _value(self, row: Any) -> Any:
        """The row's result as a structured ``ValueInput`` (a microscopy range text is read as the product does)."""
        rows_mod = self._rows
        num = getattr(row, "value_num", None)
        text = getattr(row, "text_value", None)
        qualifier = getattr(row, "qualifier", None) or None
        raw = str(getattr(row, "value_raw", "") or "")
        if num is None and text is not None and _RANGE_TEXT_RE.match(str(text)):
            return rows_mod.parse_value_input(str(text))
        return rows_mod.ValueInput(raw or (str(text) if text is not None else ""), value_num=num,
                                   qualifier=qualifier, text_value=None if num is not None else text)

    def _fields(self, row: Any) -> dict[str, Any]:
        return dict(
            name_raw=getattr(row, "name_raw", "") or "", value=self._value(row),
            unit_raw=getattr(row, "unit_raw", "") or "", ref_low=getattr(row, "ref_low", None),
            ref_high=getattr(row, "ref_high", None), ref_text=getattr(row, "ref_text", None), printed_flag=None,
            specimen=getattr(row, "specimen", None) or "unknown",
        )

    def confirmed_row(self, row: Any) -> Any:
        """One ``scoring.ConfirmedRow`` for a simulated-clinician row (duck-typed ``SimRow`` / ``ConfirmedRow``)."""
        origin = str(getattr(row, "origin", "accepted") or "accepted")
        payload = getattr(row, "payload", None)
        RowData = self._rows.RowData
        if origin == "accepted" and isinstance(payload, RowData):
            c = self._scoring.to_confirmed(payload)
            c.review_status = "accepted"
            return c
        fields = self._fields(row)
        if origin == "added":
            parsed = self._rows.build_manual_row(**fields)
            status = "added"
        else:  # edited, or an accepted row that carries no product payload (read as a full correction)
            base = payload if isinstance(payload, self._ParsedRow) else None
            if base is None and isinstance(payload, RowData) and payload.parsed_payload is not None:
                base = self._rows.deserialize_parsed(payload.parsed_payload)
            parsed = self._rows.apply_row_edit(base, **fields)
            status = "edited"
        return self._scoring.ConfirmedRow(
            parsed=parsed, review_status=status, origin=origin, specimen=parsed.specimen,
            source_page=getattr(payload, "source_page", None), source_text=getattr(payload, "source_text", None))

    def score(self, rows: Sequence[Any], sex: str | None = None, age: int | None = None) -> ScoreResult:
        confirmed = [self.confirmed_row(r) for r in rows]
        out = self._scoring.score_confirmed_rows(confirmed, sex=sex, age=age)
        label = getattr(out.response, "risk_label", None)
        return ScoreResult(headline_from_label(label), [str(f) for f in out.row_flags], str(label or ""))


__all__ = ["ADAPTER_NAME", "ADAPTER_VERSION", "NR_REPORT", "SCORER_NAME", "SCORER_VERSION", "ConfirmedV1Scorer",
           "ExtractedRowsAdapter"]
