"""Push the dashboards and alert rules in `infra/grafana/` to Grafana Cloud (spec section 12).

- Dashboards: every `dashboards/*.json` is saved with `overwrite: true` into the folder `triage`.
- Alert rules: every `alerts/*.yaml` is expanded into Grafana-managed rules (one instant
  PromQL query per entry in `queries`, plus a math expression `condition`), upserted by UID, and
  the rule group's evaluation interval is set. Every rule gets the labels `severity`, `service`
  and `triage="true"`; the alert poller only takes alerts with `triage="true"`.
- Rules are pushed with `X-Disable-Provenance: true`, so they stay editable in the Grafana UI;
  the next push overwrites UI edits.

Needs `GRAFANA_API_URL` and `GRAFANA_SA_TOKEN` (a service account with dashboards and alerting
write). The Prometheus data source is the stack's default one unless `--prom-uid` is given.

Usage:
  uv run python infra/grafana/push.py [--env-file .env] [--dry-run] [--prom-uid UID]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import yaml

HERE = Path(__file__).resolve().parent
DASHBOARDS = HERE / "dashboards"
ALERTS = HERE / "alerts"
FOLDER_UID = "triage"
FOLDER_TITLE = "Triage"
OWN_LABEL = {"triage": "true"}
QUERY_WINDOW_S = 600
SEVERITIES = {"critical", "warning", "info"}
_DURATION = re.compile(r"^\d+[smh]$")


@dataclass(frozen=True)
class Rule:
    uid: str
    title: str
    group: str
    folder: str
    for_: str
    severity: str
    service: str
    summary: str
    queries: dict[str, str]
    condition: str


@dataclass(frozen=True)
class Group:
    folder: str
    name: str
    interval_s: int
    rules: list[Rule]


def seconds(duration: str) -> int:
    if not _DURATION.match(duration):
        raise ValueError(f"bad duration {duration!r} (use e.g. 30s, 1m, 2h)")
    return int(duration[:-1]) * {"s": 1, "m": 60, "h": 3600}[duration[-1]]


def load_groups(path: Path = ALERTS) -> list[Group]:
    groups: list[Group] = []
    for file in sorted(path.glob("*.yaml")):
        raw = cast(dict[str, Any], yaml.safe_load(file.read_text(encoding="utf-8")))
        folder, name = str(raw["folder"]), str(raw["group"])
        rules: list[Rule] = []
        for r in cast(list[dict[str, Any]], raw["rules"]):
            queries = {
                str(k): " ".join(str(v).split()) for k, v in cast(dict[str, Any], r["queries"]).items()
            }
            rule = Rule(
                uid=str(r["uid"]),
                title=str(r["title"]),
                group=name,
                folder=folder,
                for_=str(r["for"]),
                severity=str(r["severity"]),
                service=str(r["service"]),
                summary=str(r["summary"]),
                queries=queries,
                condition=str(r["condition"]),
            )
            check_rule(rule, file.name)
            rules.append(rule)
        groups.append(Group(folder, name, seconds(str(raw.get("interval", "1m"))), rules))
    uids = [r.uid for g in groups for r in g.rules]
    if len(uids) != len(set(uids)):
        raise ValueError("duplicate alert rule uid")
    return groups


def check_rule(rule: Rule, file: str) -> None:
    where = f"{file}:{rule.title}"
    if rule.severity not in SEVERITIES:
        raise ValueError(f"{where}: severity must be one of {sorted(SEVERITIES)}")
    seconds(rule.for_)
    if not rule.queries or not all(re.fullmatch(r"[A-Z]", k) for k in rule.queries):
        raise ValueError(f"{where}: queries need single capital-letter ref IDs")
    used = set(re.findall(r"\$([A-Z])\b", rule.condition))
    if not used or not used <= set(rule.queries):
        raise ValueError(f"{where}: condition must use only the rule's queries ($A, $B, ...)")
    if len(rule.uid) > 40:
        raise ValueError(f"{where}: uid longer than 40 characters")


def rule_payload(rule: Rule, prom_uid: str) -> dict[str, Any]:
    data: list[dict[str, Any]] = [
        {
            "refId": ref,
            "queryType": "",
            "relativeTimeRange": {"from": QUERY_WINDOW_S, "to": 0},
            "datasourceUid": prom_uid,
            "model": {
                "refId": ref,
                "expr": expr,
                "instant": True,
                "range": False,
                "intervalMs": 60_000,
                "maxDataPoints": 43_200,
            },
        }
        for ref, expr in rule.queries.items()
    ]
    data.append(
        {
            "refId": "COND",
            "queryType": "",
            "relativeTimeRange": {"from": 0, "to": 0},
            "datasourceUid": "__expr__",
            "model": {
                "refId": "COND",
                "type": "math",
                "expression": rule.condition,
                "datasource": {"type": "__expr__", "uid": "__expr__"},
            },
        }
    )
    return {
        "uid": rule.uid,
        "title": rule.title,
        "folderUID": rule.folder,
        "ruleGroup": rule.group,
        "condition": "COND",
        "data": data,
        "for": rule.for_,
        "noDataState": "OK",
        "execErrState": "Error",
        "isPaused": False,
        "labels": {"severity": rule.severity, "service": rule.service, **OWN_LABEL},
        "annotations": {"summary": rule.summary},
    }


def load_dashboards(path: Path = DASHBOARDS) -> list[dict[str, Any]]:
    boards = [
        cast(dict[str, Any], json.loads(f.read_text(encoding="utf-8"))) for f in sorted(path.glob("*.json"))
    ]
    uids = [str(b["uid"]) for b in boards]
    if len(uids) != len(set(uids)):
        raise ValueError("duplicate dashboard uid")
    return boards


def panel_queries(board: dict[str, Any]) -> list[tuple[str, str]]:
    """(panel title, expr) for every query in the dashboard."""
    return [
        (str(p.get("title")), str(t["expr"]))
        for p in cast(list[dict[str, Any]], board.get("panels", []))
        for t in cast(list[dict[str, Any]], p.get("targets", []))
        if "expr" in t
    ]


# ------------------------------------------------------------------ Grafana API
class Grafana:
    def __init__(self, base_url: str, token: str, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "X-Disable-Provenance": "true"},
            timeout=30,
        )

    def _call(self, method: str, path: str, body: Any = None, ok_404: bool = False) -> Any:
        resp = self._http.request(method, path, json=body)
        if ok_404 and resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise RuntimeError(f"{method} {path}: HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.content else None

    def default_prometheus_uid(self) -> str:
        sources = cast(list[dict[str, Any]], self._call("GET", "/api/datasources"))
        prom = [s for s in sources if s.get("type") == "prometheus"]
        if not prom:
            raise RuntimeError("no Prometheus data source in this Grafana stack")
        chosen = next((s for s in prom if s.get("isDefault")), None) or next(
            (s for s in prom if str(s.get("uid", "")).startswith("grafanacloud-")), prom[0]
        )
        return str(chosen["uid"])

    def ensure_folder(self, uid: str, title: str) -> None:
        if self._call("GET", f"/api/folders/{uid}", ok_404=True) is None:
            self._call("POST", "/api/folders", {"uid": uid, "title": title})

    def save_dashboard(self, board: dict[str, Any], folder_uid: str) -> str:
        body = {
            "dashboard": {**board, "id": None},
            "folderUid": folder_uid,
            "overwrite": True,
            "message": "infra/grafana/push.py",
        }
        return str(self._call("POST", "/api/dashboards/db", body).get("url", ""))

    def upsert_rule(self, payload: dict[str, Any]) -> str:
        path = f"/api/v1/provisioning/alert-rules/{payload['uid']}"
        if self._call("GET", path, ok_404=True) is None:
            self._call("POST", "/api/v1/provisioning/alert-rules", payload)
            return "created"
        self._call("PUT", path, payload)
        return "updated"

    def set_group_interval(self, folder_uid: str, group: str, interval_s: int) -> None:
        path = f"/api/v1/provisioning/folder/{folder_uid}/rule-groups/{group}"
        current = cast(dict[str, Any], self._call("GET", path))
        if int(current.get("interval", 0)) != interval_s:
            self._call("PUT", path, {**current, "interval": interval_s})


def load_env_file(path: str) -> None:
    """KEY=VALUE lines into os.environ, without overriding values already set."""
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Push dashboards and alert rules to Grafana Cloud.")
    parser.add_argument("--env-file", action="append", default=[], help="KEY=VALUE file (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="validate the files; call no API")
    parser.add_argument("--prom-uid", help="Prometheus data source UID (default: the stack's default)")
    args = parser.parse_args(argv)
    for path in args.env_file:
        load_env_file(path)

    groups = load_groups()
    boards = load_dashboards()
    rules = [r for g in groups for r in g.rules]
    print(f"{len(boards)} dashboards, {len(rules)} alert rules in {len(groups)} groups")
    if args.dry_run:
        for r in rules:
            rule_payload(r, args.prom_uid or "prometheus")
        return 0

    url, token = os.environ.get("GRAFANA_API_URL"), os.environ.get("GRAFANA_SA_TOKEN")
    if not url or not token:
        print("GRAFANA_API_URL and GRAFANA_SA_TOKEN must be set", file=sys.stderr)
        return 2
    api = Grafana(url, token)
    prom_uid = args.prom_uid or api.default_prometheus_uid()
    api.ensure_folder(FOLDER_UID, FOLDER_TITLE)
    for board in boards:
        print(f"dashboard {board['uid']}: {api.save_dashboard(board, FOLDER_UID)}")
    for folder in {g.folder for g in groups}:
        api.ensure_folder(folder, FOLDER_TITLE if folder == FOLDER_UID else folder)
    for group in groups:
        for rule in group.rules:
            print(f"rule {rule.title}: {api.upsert_rule(rule_payload(rule, prom_uid))}")
        api.set_group_interval(group.folder, group.name, group.interval_s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
