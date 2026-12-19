"""Static S1 enforcement tests (plans/P2.md section 12.3).

S1-ST-03 lands with T11 (the route removal); S1-ST-04 with T13 (the extraction router). S1-ST-01 and -02 arrive
with the task that makes them true (T12 moved the report task off ``run_report_pipeline``).
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _included_routers(path: Path) -> set[str]:
    """Dotted names passed to ``app.include_router(...)`` in a module (e.g. ``text_routes.router``)."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router":
            if node.args:
                names.add(ast.unparse(node.args[0]))
    return names


def _imported_names(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            names.update(a.name for a in node.names)
            names.add(node.module or "")
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
    return names


def test_s1_st_03_text_routes_is_not_included_in_main():
    main = ROOT / "app" / "main.py"
    included = _included_routers(main)
    assert included, "the parser found no include_router calls; the check would be vacuous"
    assert "api_router" in included
    assert not any("text_routes" in name for name in included)
    assert not any("text_routes" in name for name in _imported_names(main))


def test_s1_st_03_no_router_module_registers_the_text_route():
    """No other router mounts the direct text pipeline (the S1 hole of plans/P2.md F3) under another prefix."""
    for path in (ROOT / "app").rglob("*.py"):
        if path.name == "text_routes.py":
            continue
        assert not any("text_routes" in name for name in _included_routers(path)), path
        assert "app.routes.text_routes" not in _imported_names(path), path


# Fields that carry a computed assessment; none may exist in a review (pre-confirm) response model.
SCORE_FIELDS = {"prelim_flag", "flag", "risk_label", "risk_score", "risk_level", "anomalies", "critical_alerts",
                "explanation", "plain_language_summary", "shap_values", "result", "lab_values", "confidence_score",
                "differential", "summary"}


def _model_field_names(model, seen=None) -> set[str]:
    """Every field name of a pydantic model, nested models included."""
    import typing

    from pydantic import BaseModel

    seen = set() if seen is None else seen
    if model in seen:
        return set()
    seen.add(model)
    names = set(model.model_fields)
    stack = [f.annotation for f in model.model_fields.values()]
    while stack:
        tp = stack.pop()
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            names |= _model_field_names(tp, seen)
        stack.extend(typing.get_args(tp))
    return names


def test_s1_st_04_the_review_router_returns_only_allowlisted_models_without_score_fields():
    from app.api.v1.routes import extraction

    routes = [r for r in extraction.router.routes if hasattr(r, "response_model")]
    assert len(routes) == 6, [r.path for r in routes]
    for route in routes:
        if route.path.endswith(".png"):
            assert route.response_model is None                       # the page image is bytes, not data
            continue
        assert route.response_model is not None, route.path           # FastAPI drops every key not in the model
        fields = _model_field_names(route.response_model)
        assert "row_id" in fields or "job_id" in fields               # the walk sees the models
        assert not fields & SCORE_FIELDS, (route.path, fields & SCORE_FIELDS)


def test_s1_st_04_the_review_router_never_reads_the_preliminary_flag():
    source = (ROOT / "app" / "api" / "v1" / "routes" / "extraction.py").read_text()
    attrs = {n.attr for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Attribute)}
    strings = {n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and len(n.value) < 40}
    assert "prelim_flag" not in attrs and "prelim_flag" not in strings


# ── S1-ST-01 / S1-ST-02: who may call the pipeline composition and the scorer ─────────────────────────────────

def _references(path: Path, names: set[str]) -> set[str]:
    """Names of ``names`` that a module imports, reads, or reaches as an attribute or a string (``getattr``,
    Celery task names). Definitions are not references. Names imported from ``app.image_pipeline`` modules are a
    different function of the same name (the segmentation runner) and are skipped."""
    tree = ast.parse(path.read_text())
    in_image_pipeline = "image_pipeline" in path.parts

    def image_import(node: ast.ImportFrom) -> bool:
        # ``from .segmentor import run_pipeline`` inside app/image_pipeline is the segmentation runner too
        return "image_pipeline" in (node.module or "") or (in_image_pipeline and node.level > 0)

    foreign = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and image_import(node):
            foreign.update(a.asname or a.name for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and in_image_pipeline:
            foreign.add(node.name)                       # the segmentation module calling its own run_pipeline
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not image_import(node):
            found.update(a.name for a in node.names if a.name in names)
        elif isinstance(node, ast.Name) and node.id in names and node.id not in foreign:
            found.add(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in names:
            found.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names:
            found.add(node.value)
    return found


def test_s1_st_01_no_route_worker_or_service_calls_the_report_pipeline_composition():
    """``run_report_pipeline`` (extract, accept as shown, score) is for tests and the eval harness: a production
    path that called it would score an extraction nobody reviewed."""
    names = {"run_report_pipeline", "run_pipeline"}
    app = ROOT / "app"
    # every module of the product except the composition's own module (T20 L6: core, db, rag, ml, utils, schemas,
    # models and image_pipeline were not scanned before)
    scanned = [p for p in app.rglob("*.py") if p != app / "pipeline.py"]
    for sub in ("api", "routes", "workers", "services", "core", "db", "rag", "ml", "utils"):
        assert any(app / sub in p.parents for p in scanned), sub
    assert app / "main.py" in scanned
    assert len(scanned) > 40, "the scan must see the whole app (a vacuous walk proves nothing)"
    offenders = {str(p.relative_to(ROOT)): sorted(_references(p, names)) for p in scanned if _references(p, names)}
    assert not offenders, offenders


def test_s1_st_01_the_scan_detects_a_reference_when_there_is_one(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("from app.pipeline import run_report_pipeline\nx = pipeline.run_pipeline\ny = getattr(m, 'run_pipeline')\n")
    assert _references(bad, {"run_report_pipeline", "run_pipeline"}) == {"run_report_pipeline", "run_pipeline"}
    ok = tmp_path / "ok.py"
    ok.write_text("from app.image_pipeline.segmentor import run_pipeline\nrun_pipeline(1)\n")
    assert _references(ok, {"run_pipeline"}) == set()
    seg = tmp_path / "image_pipeline" / "seg.py"
    seg.parent.mkdir()
    seg.write_text("from .segmentor import run_pipeline as r\ndef run_pipeline():\n    pass\nrun_pipeline()\n")
    assert _references(seg, {"run_pipeline"}) == set()
    seg.write_text("from app.pipeline import run_report_pipeline\n")          # still caught inside that package
    assert _references(seg, {"run_report_pipeline"}) == {"run_report_pipeline"}


def test_s1_st_02_score_confirmed_rows_is_called_only_by_the_scoring_task_and_the_composition():
    """The one function that produces results has two production-path callers: the Celery scoring task (on rows a
    clinician confirmed) and ``app.pipeline`` (the test/eval composition that accepts rows as shown)."""
    callers = {str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*.py") if _references(p, {"score_confirmed_rows"})}
    assert callers == {"app/workers/pipeline_tasks.py", "app/pipeline.py"}, callers
