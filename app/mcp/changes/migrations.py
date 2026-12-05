"""Parse Alembic revision files into short operation strings for `list_migrations`.

Handles both `op.<operation>(...)` calls and raw SQL strings (this project's migrations run SQL
through `run()`), e.g. `drop_index chunks_document_id`, `create_table quill.config`.
"""

from __future__ import annotations

import re

REVISION = re.compile(r"^revision(?:\s*:\s*str)?\s*=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
DOWN_REVISION = re.compile(r"^down_revision(?:\s*:[^=]+)?\s*=\s*(?:['\"]([^'\"]+)['\"]|None)", re.MULTILINE)
OP_CALL = re.compile(r"\bop\.(\w+)\(\s*['\"]([^'\"]+)['\"]")
SQL_OPS = re.compile(
    r"\b(CREATE|DROP|ALTER)\s+(TABLE|INDEX|UNIQUE INDEX|EXTENSION|POLICY|ROLE|SCHEMA|VIEW|FUNCTION)"
    r"\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+|CONCURRENTLY\s+)?([\w.\"]+)",
    re.IGNORECASE,
)
SKIP_OPS = {"execute", "get_bind", "get_context"}
MAX_OPS = 40


def revision_ids(source: str) -> tuple[str | None, str | None]:
    rev = REVISION.search(source)
    down = DOWN_REVISION.search(source)
    return (rev.group(1) if rev else None, down.group(1) if down and down.group(1) else None)


def upgrade_section(source: str) -> str:
    start = source.find("def upgrade")
    end = source.find("def downgrade")
    if start < 0:
        return source
    return source[start:end] if end > start else source[start:]


def operations(source: str) -> list[str]:
    """Operations in the module's `upgrade()` (or in module-level SQL it runs)."""
    body = upgrade_section(source)
    ops: list[str] = []
    for name, arg in OP_CALL.findall(body):
        if name not in SKIP_OPS:
            ops.append(f"{name} {arg}")
    # SQL constants defined at module level and referenced from upgrade()
    sql_scope = (
        body
        if SQL_OPS.search(body)
        else source[: source.find("def downgrade")]
        if "def downgrade" in source
        else source
    )
    for verb, kind, target in SQL_OPS.findall(sql_scope):
        ops.append(f"{verb.lower()}_{kind.lower().replace(' ', '_')} {target.strip(chr(34))}")
    seen: set[str] = set()
    unique = [o for o in ops if not (o in seen or seen.add(o))]
    return unique[:MAX_OPS]


def chain(files: dict[str, str], head: str, stop_at: str | None) -> list[str]:
    """Revision IDs from `head` back to (not including) `stop_at`, oldest first."""
    by_rev: dict[str, str | None] = {}
    for src in files.values():
        rev, down = revision_ids(src)
        if rev:
            by_rev[rev] = down
    out: list[str] = []
    cur: str | None = head
    while cur and cur != stop_at and cur in by_rev and len(out) < 50:
        out.append(cur)
        cur = by_rev[cur]
    return list(reversed(out))
