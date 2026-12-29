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


def assert_no_session_access(path: Path, tree: ast.Module) -> None:
    # Also catch aliases such as "db = tx.users.db" with no SQLAlchemy import.
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"db", "_db", "session", "_session"}, (path, node.lineno)
        # CheckReadiness.execute() is an application operation with no statement.
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
        ):
            assert not node.args and not node.keywords, (path, node.lineno)
    assert not methods(tree) & {
        "session_factory",
        "scalar",
        "scalars",
        "commit",
        "rollback",
        "flush",
        "begin",
    }, path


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
            assert_no_session_access(path, tree)
            assert "transaction" not in methods(tree), path


def test_models_only_declare_schema() -> None:
    # Keep DDL expressions (func.now(), computed indexes) available to Alembic.
    statements = {"select", "insert", "update", "delete", "merge"}
    for path in (ROOT / "models").rglob("*.py"):
        tree = ast.parse(path.read_text())
        for name in imports(path, tree):
            if name.startswith("sqlalchemy."):
                assert name.split(".")[-1] not in statements | {"AsyncSession", "Session"}, (
                    path,
                    name,
                )
        assert not methods(tree) & (statements | {"execute", "scalar", "scalars"}), path
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in statements, (path, node.lineno)


def test_use_cases_and_services_cannot_bypass_repositories() -> None:
    for path in ROOT.rglob("*.py"):
        if path.name not in {"use_cases.py", "service.py", "access.py", "cleanup.py"}:
            continue
        tree = ast.parse(path.read_text())
        assert_no_session_access(path, tree)
        for name in imports(path, tree):
            assert not (name + ".").startswith(("sqlalchemy.", "asyncpg.")), (path, name)


def test_application_and_repositories_do_not_import_http_contracts() -> None:
    for path in ROOT.rglob("*.py"):
        if path.relative_to(ROOT).parts[0] not in {
            "auth",
            "access",
            "administration",
            "audit",
            "documents",
            "indexing",
            "ingestion",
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
        if path.parent.name == "agents":
            assert "transaction" not in methods(tree), path


def test_repositories_do_not_manage_transactions() -> None:
    for path in ROOT.rglob("repository.py"):
        tree = ast.parse(path.read_text())
        assert not methods(tree) & {"commit", "rollback", "begin"}, path
