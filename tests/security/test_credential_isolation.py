"""SEC-01: write credentials are read only by the executor's settings class (and the chaos CLI's own env).

The import-linter contract in `pyproject.toml` stops other modules importing the executor's
settings; this test closes the other door: no other settings class may declare a write-credential
field (pydantic-settings would read it straight from the environment), no code outside the allowed
places may touch one by attribute, and nothing reads the variables through `os.environ`.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRITE_FIELDS = frozenset(
    {"quill_ops_write_token", "quill_admin_token", "github_deploy_token", "render_api_key"}
)
WRITE_ENV = frozenset(f.upper() for f in WRITE_FIELDS)
# Declares the fields: the executor's settings, and the chaos CLI's (never set on Render).
DECLARE_OK = {"app/triage/executor/settings.py", "chaos/settings.py"}
# Reads them: the composition root hands them to the executor's clients; the chaos CLI wires its own.
READ_OK = DECLARE_OK | {"app/wiring.py", "chaos/context.py"}


def python_files() -> list[Path]:
    files: list[Path] = []
    for top in ("app", "chaos", "eval"):
        files += [p for p in (ROOT / top).rglob("*.py") if "__pycache__" not in p.parts]
    return files


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def is_settings_class(node: ast.ClassDef) -> bool:
    return any(isinstance(b, ast.Name) and b.id.endswith("Settings") for b in node.bases)


def test_the_scan_sees_the_code() -> None:
    names = {rel(p) for p in python_files()}
    assert "app/triage/executor/settings.py" in names
    assert "app/wiring.py" in names
    assert len(names) > 100


@pytest.mark.parametrize("path", python_files(), ids=rel)
def test_write_credentials_stay_in_the_executor(path: Path) -> None:
    name = rel(path)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=name)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and is_settings_class(node) and name not in DECLARE_OK:
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id in WRITE_FIELDS
                ):
                    problems.append(f"line {stmt.lineno}: {node.name} declares {stmt.target.id}")
        if isinstance(node, ast.Attribute) and node.attr in WRITE_FIELDS and name not in READ_OK:
            problems.append(f"line {node.lineno}: reads .{node.attr}")
        if isinstance(node, ast.Call):
            fn = ast.unparse(node.func)
            if fn in {"os.environ.get", "os.getenv", "environ.get", "getenv"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and arg.value in WRITE_ENV:
                    problems.append(f"line {node.lineno}: reads {arg.value} from the environment")
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) in {"os.environ", "environ"}:
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in WRITE_ENV:
                problems.append(f"line {node.lineno}: reads {key.value} from the environment")
    assert not problems, f"{name}: " + "; ".join(problems)


def test_executor_settings_hold_every_write_credential() -> None:
    from app.triage.executor.settings import ExecutorSettings

    assert set(ExecutorSettings.model_fields) >= WRITE_FIELDS
    for field in WRITE_FIELDS:
        assert "SecretStr" in str(ExecutorSettings.model_fields[field].annotation)


def test_other_settings_classes_ignore_write_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even with the variables set, no shared settings object exposes them (extra fields are ignored)."""
    from app.common.settings import DatabaseSettings, LLMSettings, ServiceSettings
    from app.quill.settings import QuillSettings
    from app.triage.settings import TriageSettings

    for env in WRITE_ENV:
        monkeypatch.setenv(env, "planted-write-credential")
    for cls in (ServiceSettings, DatabaseSettings, LLMSettings, QuillSettings, TriageSettings):
        dumped = repr(cls().model_dump())  # pyright: ignore[reportCallIssue]
        assert "planted-write-credential" not in dumped, cls.__name__
