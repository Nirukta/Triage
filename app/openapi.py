"""Export the OpenAPI schemas (`make openapi`): `/api/**` -> triage.json, `/quill/api/**` ->
quill.json in web/packages/api-client/openapi/, for openapi-typescript."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "web" / "packages" / "api-client" / "openapi"


def split(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    paths: dict[str, Any] = schema.get("paths", {})
    groups = {
        "quill": {p: v for p, v in paths.items() if p.startswith("/quill/api")},
        "triage": {p: v for p, v in paths.items() if p.startswith("/api")},
    }
    return {
        name: {**schema, "info": {**schema["info"], "title": name}, "paths": ps}
        for name, ps in groups.items()
    }


def main(out: Path = OUT) -> int:
    from app.main import create_app

    schema = create_app().openapi()
    out.mkdir(parents=True, exist_ok=True)
    for name, part in split(schema).items():
        path = out / f"{name}.json"
        path.write_text(json.dumps(part, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{path}: {len(part['paths'])} paths")
    return 0


if __name__ == "__main__":
    sys.exit(main())
