"""Manifests on the machine running the CLI (`chaos/manifests/`, gitignored), never in the app.

`active.json` names the runs injected since the last reset, so `chaos reset` knows what to undo.
"""

from __future__ import annotations

import json
from pathlib import Path

from chaos.models import Manifest

ACTIVE = "active.json"


def save(directory: Path, manifest: Manifest) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{manifest.run_id}.json"
    path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    return path


def load(directory: Path, run_id: str) -> Manifest:
    return Manifest.model_validate_json((directory / f"{run_id}.json").read_text(encoding="utf-8"))


def active_runs(directory: Path) -> list[str]:
    path = directory / ACTIVE
    if not path.is_file():
        return []
    return [str(r) for r in json.loads(path.read_text(encoding="utf-8"))]


def set_active(directory: Path, run_ids: list[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ACTIVE).write_text(json.dumps(run_ids), encoding="utf-8")


def add_active(directory: Path, run_id: str) -> None:
    runs = active_runs(directory)
    if run_id not in runs:
        set_active(directory, [*runs, run_id])
