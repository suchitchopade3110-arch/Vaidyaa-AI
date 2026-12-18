"""Dev certainty audit (P3 plan 6.4, T02): ``python -m tools.eval.audit DIR [--split dev]``.

Dev-only tooling. It reads the per-job dumps that ``python -m tools.eval.run --profile dev --dump-all DIR`` wrote and
reports, per ``(review-code set, evidence pattern)``: matched pairs, correct, wrong; the M1 components by cause (wrong
by error signature, invented by decoy kind, omitted by GT feature); and the plan 6.4 thresholds for rows that were
released from review (no code):

* released wrong pairs  <= 0.15 % of GT rows on native/csv, <= 0.5 % on scan/photo/rot90;
* released inventions   <= 0.05 % of GT rows.

Heldout hygiene (plan 6.11, FR-5.4): the audit refuses every split except ``dev`` (exit 3) and prints nothing about
a report it refuses. A dump directory with a ``heldout`` path component, a dump whose ``split`` is not ``dev``, or
a dump with no ``split`` whose job id is not a dev id is a refusal for the WHOLE run: no row, count, id or message
that comes from the offending dump is printed (only that a refusal happened).

Judge-side module: imports nothing from ``app`` or ``tools.eval.adapters`` (GN-11).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from collections import defaultdict
from typing import Any, Mapping, Sequence

from tools.eval import hygiene

EXIT_OK, EXIT_ERROR, EXIT_HYGIENE = 0, 2, 3
DEV = "dev"
_DEV_ID = re.compile(r"^D\d{3}\b")
_HELDOUT_ID = re.compile(r"^H\d{3}\b")
# plan 6.4 thresholds as exact fractions: wrong * den_pct <= gt_rows * num (0.15 % = 15/10000)
WRONG_LIMIT = {"native": (15, 10000), "csv": (15, 10000), "scan": (50, 10000), "photo": (50, 10000),
               "rot90": (50, 10000)}
INVENTED_LIMIT = (5, 10000)
# evidence keys in the pattern (plan 6.2); template_id is reported separately, per template
PATTERN_KEYS = ("visual_lines", "continuations", "form_complete", "header", "value_choice", "column_agrees",
                "column_doubt", "unit_source", "ocr_aligned")


class AuditRefused(RuntimeError):
    """The audit was asked for something other than the dev split (exit 3)."""


class AuditError(RuntimeError):
    """The dump directory cannot be read (exit 2)."""


# ---------------------------------------------------------------- loading

def _is_dev_doc(doc: Mapping[str, Any]) -> bool:
    split = doc.get("split")
    if split is not None:
        return split == DEV
    jid = str(doc.get("job_id") or "")
    return bool(_DEV_ID.match(jid)) and not _HELDOUT_ID.match(jid)


def load_dumps(directory: str | pathlib.Path, split: str = DEV) -> list[dict[str, Any]]:
    """The job dumps of ``directory``, sorted by job id. Raises ``AuditRefused`` before reading any file's content
    into the result when ``split`` is not dev, the path names heldout, or any dump is not a dev dump."""
    if split != DEV:
        raise AuditRefused(f"the audit is dev only; refused split {split!r}" if split != hygiene.HELDOUT
                           else "the audit is dev only; the heldout split is refused")
    root = pathlib.Path(directory)
    if any(part.lower() == hygiene.HELDOUT for part in root.parts):
        raise AuditRefused("the audit is dev only; a heldout path is refused")
    if not root.is_dir():
        raise AuditError("no such dump directory")
    docs: list[dict[str, Any]] = []
    refused = 0
    for path in sorted(root.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AuditError("a dump file is unreadable") from None
        if not isinstance(doc, dict) or "detail" not in doc or "job_id" not in doc:
            raise AuditError("a dump file is not a job dump")
        if not _is_dev_doc(doc):
            refused += 1
            continue
        docs.append(doc)
    if refused:  # nothing about the refused dumps is kept or printed
        raise AuditRefused(f"the audit is dev only; {refused} dump(s) are not from the dev split")
    if not docs:
        raise AuditError("the dump directory holds no job dumps")
    return sorted(docs, key=lambda d: str(d["job_id"]))


# ---------------------------------------------------------------- aggregation

def _value(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return "+".join(str(x) for x in v) or "-"
    return str(v)


def evidence_pattern(ev: Mapping[str, Any] | None) -> str:
    """A compact, stable pattern of the recorded evidence ('-' when the product recorded none)."""
    if not ev:
        return "-"
    return ",".join(f"{k}={_value(ev[k])}" for k in PATTERN_KEYS if k in ev) or "-"


def _codes(codes: Sequence[str]) -> str:
    return "+".join(sorted(codes)) or "none"


def audit(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate the dumps. Pure; the result is JSON-ready."""
    pairs: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"pairs": 0, "correct": 0,
                                                                                         "wrong": 0}))
    gt_rows: dict[str, int] = defaultdict(int)
    wrong_by_sig: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    invented_by_decoy: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    omitted_by_feature: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    released_wrong: dict[str, int] = defaultdict(int)
    released_invented: dict[str, int] = defaultdict(int)
    released_wrong_pairs: list[dict[str, Any]] = []
    for doc in docs:
        rendering = str(doc.get("rendering") or str(doc["job_id"]).split(":")[-1])
        det = doc["detail"]
        gt_rows[rendering] += int(doc.get("counts", {}).get("gt_rows", 0))
        for p in det.get("pairs", []):
            codes = p.get("codes")
            if codes is None:
                codes = ["?"] if p.get("needs_review") else []
            key = f"{_codes(codes)} | {evidence_pattern(p.get('evidence'))}"
            cell = pairs[rendering][key]
            cell["pairs"] += 1
            if p.get("correct", p.get("signature") in (None, "", "ok")):
                cell["correct"] += 1
            else:
                cell["wrong"] += 1
                if not p.get("needs_review"):
                    wrong_by_sig[rendering][str(p.get("signature"))] += 1
                    released_wrong[rendering] += 1
                    released_wrong_pairs.append({"job": doc["job_id"], "row": p.get("row_id"),
                                                 "signature": p.get("signature"), "codes": _codes(codes),
                                                 "evidence": evidence_pattern(p.get("evidence"))})
        for e in det.get("invented", []):
            if not e.get("needs_review"):
                invented_by_decoy[rendering][str(e.get("decoy", "none"))] += 1
                released_invented[rendering] += 1
        for o in det.get("omitted_detail", []):
            for feat in o.get("features") or ["none"]:
                omitted_by_feature[rendering][str(feat)] += 1
    thresholds = {}
    for rendering in sorted(gt_rows):
        n = gt_rows[rendering]
        wnum, wden = WRONG_LIMIT.get(rendering, WRONG_LIMIT["native"])
        inum, iden = INVENTED_LIMIT
        thresholds[rendering] = {
            "gt_rows": n, "released_wrong": released_wrong[rendering],
            "released_wrong_ok": released_wrong[rendering] * wden <= n * wnum,
            "released_invented": released_invented[rendering],
            "released_invented_ok": released_invented[rendering] * iden <= n * inum,
        }
    return {
        "jobs": len(docs), "gt_rows": dict(sorted(gt_rows.items())),
        "pairs": {r: {k: dict(v) for k, v in sorted(cells.items())} for r, cells in sorted(pairs.items())},
        "released_wrong_by_signature": {r: dict(sorted(v.items())) for r, v in sorted(wrong_by_sig.items())},
        "released_invented_by_decoy": {r: dict(sorted(v.items())) for r, v in sorted(invented_by_decoy.items())},
        "omitted_by_feature": {r: dict(sorted(v.items())) for r, v in sorted(omitted_by_feature.items())},
        "thresholds": thresholds,
        "released_wrong_pairs": released_wrong_pairs,
    }


# ---------------------------------------------------------------- output

def _pct(num: int, den: int) -> str:
    return "n/a" if den <= 0 else f"{100.0 * num / den:.2f}%"


def format_audit(result: Mapping[str, Any], *, top: int = 25, examples: int = 20) -> list[str]:
    out = [f"dev certainty audit: {result['jobs']} jobs (dev split only)", ""]
    for rendering, cells in result["pairs"].items():
        out.append(f"[{rendering}] matched pairs by (review codes | evidence pattern); GT rows "
                   f"{result['gt_rows'].get(rendering, 0)}")
        out.append(f"  {'pairs':>6} {'correct':>7} {'wrong':>6} {'wrong%':>7}  codes | evidence")
        ranked = sorted(cells.items(), key=lambda kv: (-kv[1]["pairs"], kv[0]))
        for key, c in ranked[:top]:
            out.append(f"  {c['pairs']:>6} {c['correct']:>7} {c['wrong']:>6} {_pct(c['wrong'], c['pairs']):>7}  {key}")
        if len(ranked) > top:
            out.append(f"  ... {len(ranked) - top} more patterns")
        for title, key in (("released wrong pairs by signature", "released_wrong_by_signature"),
                           ("released inventions by decoy kind", "released_invented_by_decoy"),
                           ("omitted rows by GT feature", "omitted_by_feature")):
            d = result[key].get(rendering) or {}
            if d:
                out.append(f"  {title}: " + ", ".join(f"{k}={v}" for k, v in
                                                      sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))[:top]))
        out.append("")
    out.append("plan 6.4 thresholds for released rows (no review code)")
    ok = True
    for rendering, t in result["thresholds"].items():
        wnum, wden = WRONG_LIMIT.get(rendering, WRONG_LIMIT["native"])
        flag_w = "ok" if t["released_wrong_ok"] else "FAIL"
        flag_i = "ok" if t["released_invented_ok"] else "FAIL"
        ok = ok and t["released_wrong_ok"] and t["released_invented_ok"]
        out.append(f"  {rendering}: released wrong {t['released_wrong']} / {t['gt_rows']} GT rows "
                   f"({_pct(t['released_wrong'], t['gt_rows'])}, limit {100.0 * wnum / wden:.2f}%) {flag_w}; "
                   f"released invented {t['released_invented']} "
                   f"({_pct(t['released_invented'], t['gt_rows'])}, limit {100.0 * INVENTED_LIMIT[0] / INVENTED_LIMIT[1]:.2f}%)"
                   f" {flag_i}")
    out.append(f"  thresholds: {'MET' if ok else 'NOT MET'}")
    rw = result["released_wrong_pairs"]
    if rw:
        out += ["", f"released wrong pairs (first {min(examples, len(rw))} of {len(rw)}):"]
        out += [f"  {r['job']} {r['row']} {r['signature']} [{r['codes']} | {r['evidence']}]" for r in rw[:examples]]
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.eval.audit",
                                 description="dev certainty audit of --dump-all dumps (dev only)")
    ap.add_argument("dump_dir", help="directory written by `tools.eval.run --profile dev --dump-all DIR`")
    ap.add_argument("--split", default=DEV, help="must be dev; any other split is refused (exit 3)")
    ap.add_argument("--top", type=int, default=25, help="patterns shown per rendering")
    ap.add_argument("--examples", type=int, default=20, help="released wrong pairs listed")
    ap.add_argument("--json", dest="as_json", action="store_true", help="print the aggregate as JSON")
    args = ap.parse_args(list(argv) if argv is not None else None)
    try:
        docs = load_dumps(args.dump_dir, args.split)
        result = audit(docs)
    except AuditRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_HYGIENE
    except AuditError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.as_json:
        print(json.dumps(result, sort_keys=True, indent=2))
    else:
        print("\n".join(format_audit(result, top=args.top, examples=args.examples)))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
