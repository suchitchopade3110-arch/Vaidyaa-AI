"""Static S1 enforcement tests (plans/P2.md section 12.3).

S1-ST-03 lands with T11 (the route removal); S1-ST-01, -02 and -04 arrive with the tasks that make them true
(T12 moves the report task off ``run_report_pipeline``; T13 adds the extraction router).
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
