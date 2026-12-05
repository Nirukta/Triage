#!/usr/bin/env bash
# SEC-02 (spec section 17): agent, MCP and Slack modules cannot import the executor or its settings.
#   1. the import-linter contracts (static: every import, direct or indirect);
#   2. a runtime check: import every module under those packages in a fresh interpreter and fail if
#      anything under app.triage.executor (or app.wiring, which builds it) was loaded, which also
#      catches importlib and other dynamic imports the static check cannot see.
set -euo pipefail
cd "$(dirname "$0")/../.."

uv run lint-imports

uv run python - <<'PY'
import importlib
import pkgutil
import sys

PACKAGES = ("app.triage.agents", "app.mcp", "app.triage.slack_bot")
FORBIDDEN = ("app.triage.executor", "app.wiring")

loaded = []
for name in PACKAGES:
    pkg = importlib.import_module(name)
    loaded.append(name)
    for info in pkgutil.walk_packages(pkg.__path__, prefix=f"{name}."):
        importlib.import_module(info.name)
        loaded.append(info.name)

leaks = sorted(m for m in sys.modules if m.startswith(FORBIDDEN))
print(f"netcheck: imported {len(loaded)} modules from {', '.join(PACKAGES)}")
if leaks:
    print("netcheck: FAILED, the executor was loaded:", ", ".join(leaks))
    sys.exit(1)
print("netcheck: ok, no executor module loaded")
PY
