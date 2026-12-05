"""Database backup and restore (spec section 16, "Backups"). Supabase's free plan has no
automatic backups, so these run from a laptop (or a manual workflow).

    uv run python infra/scripts/backup.py backup              # pg_dump -Fc into $BACKUP_DIR, keep newest 7
    uv run python infra/scripts/backup.py restore FILE        # pg_restore --clean into DATABASE_URL

Needs the PostgreSQL client tools (`pg_dump`, `pg_restore`, version >= the server's) on PATH.
The password is passed through PGPASSWORD, never on the command line.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import URL

KEEP = 7
ROOT = Path(__file__).resolve().parents[2]


def target(url: URL) -> tuple[list[str], dict[str, str]]:
    """libpq arguments and environment for `url` (password only in the environment)."""
    args = [
        "--host",
        url.host or "localhost",
        "--port",
        str(url.port or 5432),
        "--username",
        url.username or "postgres",
    ]
    env = {**os.environ, "PGSSLMODE": os.environ.get("PGSSLMODE", "require")}
    if url.password:
        env["PGPASSWORD"] = str(url.password)
    return [*args, "--dbname", url.database or "postgres"], env


def tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(
            f"{name} not found: install the PostgreSQL client tools (same major version as the server)"
        )
    return found


def prune(directory: Path, keep: int = KEEP) -> list[Path]:
    dumps = sorted(directory.glob("triage-*.dump"))
    old = dumps[:-keep] if len(dumps) > keep else []
    for p in old:
        p.unlink()
    return old


def backup(url: URL, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"triage-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.dump"
    args, env = target(url)
    subprocess.run(
        [tool("pg_dump"), "-Fc", "--no-owner", "--no-privileges", *args, "--file", str(out)],
        env=env,
        check=True,
    )
    for p in prune(directory):
        print(f"removed old backup {p.name}")
    return out


def restore(url: URL, file: Path) -> None:
    if not file.is_file():
        raise SystemExit(f"no such backup: {file}")
    args, env = target(url)
    subprocess.run(
        [tool("pg_restore"), "--clean", "--if-exists", "--no-owner", "--no-privileges", *args, str(file)],
        env=env,
        check=True,
    )


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT))
    from app.common.db import database_url
    from app.common.settings import DatabaseSettings

    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("backup")
    r = sub.add_parser("restore")
    r.add_argument("file", type=Path)
    a = p.parse_args(argv)
    url = database_url(DatabaseSettings()).set(drivername="postgresql")
    if a.command == "backup":
        out = backup(url, Path(os.environ.get("BACKUP_DIR", ROOT / "backups")))
        print(f"backup written: {out}")
    else:
        restore(url, a.file)
        print(f"restored {a.file} into {url.host}/{url.database}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
