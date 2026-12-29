"""Guard the HTTP, application and persistence boundaries without importing the app."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import docwatcher

ROOT = Path(docwatcher.__file__).parent


def imports(path: Path, tree: ast.Module) -> set[str]:
    package = ".".join(("docwatcher", *path.relative_to(ROOT).parent.parts))
    result: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.update(item.name for item in node.names)
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            result.update(f"{module}.{item.name}" for item in node.names)
    return result


def methods(tree: ast.Module) -> set[str]:
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }


def test_http_layer_has_no_database_operations() -> None:
    for folder in ("api", "dependencies"):
        for path in (ROOT / folder).rglob("*.py"):
            tree = ast.parse(path.read_text())
            for name in imports(path, tree):
                assert not (name + ".").startswith(
                    ("sqlalchemy.", "asyncpg.", "docwatcher.models.", "docwatcher.database.")
                ), (path, name)
                if folder == "api":
                    assert "repository" not in name.split("."), (path, name)
            assert not methods(tree) & {
                "scalar",
                "scalars",
                "commit",
                "rollback",
                "flush",
                "begin",
                "transaction",
            }, path


def test_application_and_repositories_do_not_import_http_contracts() -> None:
    for path in ROOT.rglob("*.py"):
        if path.relative_to(ROOT).parts[0] not in {
            "auth",
            "access",
            "administration",
            "audit",
            "documents",
            "rag",
            "health",
            "agents",
        }:
            continue
        tree = ast.parse(path.read_text())
        for name in imports(path, tree):
            assert not (name + ".").startswith(
                (
                    "fastapi.",
                    "starlette.",
                    "docwatcher.api.",
                    "docwatcher.schemas.",
                    "docwatcher.dependencies.",
                )
            ), (path, name)
            if path.name in {"use_cases.py", "service.py"}:
                assert not (name + ".").startswith(("sqlalchemy.", "asyncpg.")), (path, name)
        if path.name == "repository.py":
            assert not methods(tree) & {"commit", "rollback", "begin"}, path
        if path.parent.name == "agents":
            assert "transaction" not in methods(tree), path
