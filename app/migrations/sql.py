"""Helpers for plain-SQL migrations (asyncpg runs one statement per call)."""

from __future__ import annotations

from alembic import op


def split_statements(block: str) -> list[str]:
    """Split on `;` at line ends, keeping `$$ ... $$` bodies (DO blocks, functions) whole."""
    statements: list[str] = []
    current: list[str] = []
    in_dollar = False
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") and not in_dollar:
            continue
        current.append(line)
        if line.count("$$") % 2 == 1:
            in_dollar = not in_dollar
        if not in_dollar and stripped.endswith(";"):
            statement = "\n".join(current).strip().rstrip(";").strip()
            if statement:
                statements.append(statement)
            current = []
    tail = "\n".join(current).strip().rstrip(";").strip()
    if tail:
        statements.append(tail)
    return statements


def run(block: str) -> None:
    for statement in split_statements(block):
        op.execute(statement)
