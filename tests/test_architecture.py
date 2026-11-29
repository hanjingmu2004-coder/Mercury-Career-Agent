"""Regression checks for the module and deployment boundaries."""

import ast

from fastapi.testclient import TestClient

from mercury.api.app import STATIC, create_app
from mercury.execution.config import ROOT, Settings


def test_static_urls_and_default_database(tmp_path):
    assert Settings().database == ROOT / "data" / "mercury.sqlite3"
    app = create_app(Settings(database=tmp_path / "test.sqlite3", memory_backend="lexical"))
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        for name in STATIC:
            assert (ROOT / "frontend" / name).is_file()
            assert client.get("/" + name).status_code == 200
        for name in (
            "mercury/api/app.py",
            "mercury/execution/config.py",
            "legacy/backend.js",
            "scripts/run_fastapi.js",
            "docs/ARCHITECTURE.md",
            "frontend/assets/build_cockpit.py",
        ):
            assert client.get("/" + name).status_code == 404


def test_domain_layers_do_not_depend_on_http():
    for layer in (
        "execution",
        "tooling",
        "context",
        "lifecycle",
        "observability",
        "verification",
        "governance",
        "skills",
    ):
        for path in (ROOT / "mercury" / layer).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                else:
                    continue
                assert not any(
                    module == "fastapi"
                    or module.startswith("fastapi.")
                    or module == "mercury.api"
                    or module.startswith("mercury.api.")
                    for module in modules
                ), path
