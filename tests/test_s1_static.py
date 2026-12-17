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
