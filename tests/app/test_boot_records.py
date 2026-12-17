"""Why the service started: settings snapshots, their differences and the recorded reason."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from app.quill_ops.boot import (
    PRESENCE_SETTINGS,
    SET,
    VALUE_SETTINGS,
    SettingChange,
    diff_settings,
    settings_snapshot,
    start_reason,
)

# Render settings left out on purpose: the failure-injection switches must stay invisible to the
# agents, write credentials are read only by the executor, and the rest are sign-in and Slack.
NOT_RECORDED = {
    "QUILL_OPS_CHAOS_TOKEN_SHA256",
    "CHAOS_RUNNER_URL",
    "CHAOS_RUNNER_TOKEN",
    "EVAL_RECORD",
    "GITHUB_DEPLOY_TOKEN",
    "RENDER_API_KEY",
    "RENDER_SERVICE_ID",
    "QUILL_OPS_READ_TOKEN",
    "QUILL_OPS_WRITE_TOKEN",
    "QUILL_ADMIN_TOKEN",
    "ALERT_INTAKE_TOKEN",
    "QUILL_GITHUB_CLIENT_ID",
    "QUILL_GITHUB_CLIENT_SECRET",
    "TRIAGE_GITHUB_CLIENT_ID",
    "TRIAGE_GITHUB_CLIENT_SECRET",
    "SESSION_SECRET_QUILL",
    "SESSION_SECRET_TRIAGE",
    "TRIAGE_ADMIN_GITHUB_LOGIN",
    "SLACK_BOT_TOKEN",
    "SLACK_APP_TOKEN",
    "SLACK_SIGNING_SECRET",
    "SLACK_INCIDENTS_CHANNEL",
}


def test_every_render_setting_is_recorded_or_left_out_on_purpose() -> None:
    render = yaml.safe_load(Path("render.yaml").read_text(encoding="utf-8"))
    keys = {v["key"] for v in render["services"][0]["envVars"]}
    recorded = {*VALUE_SETTINGS, *PRESENCE_SETTINGS}
    assert not recorded & NOT_RECORDED
    assert keys <= recorded | NOT_RECORDED


def test_values_are_stored_only_for_settings_safe_to_show() -> None:
    words = ("KEY", "TOKEN", "SECRET", "URL", "HEADERS", "USER", "PASSWORD")
    for name in VALUE_SETTINGS:
        assert name == "INCIDENT_TOKEN_BUDGET" or not any(w in name for w in words), name
    snap = settings_snapshot(
        {"NVIDIA_API_KEY": "nvapi-private", "LLM_MODEL_STRONG": " m1 ", "GROQ_API_KEY": "", "OTHER": "x"}
    )
    assert snap == {"NVIDIA_API_KEY": SET, "LLM_MODEL_STRONG": "m1"}


def test_diff_lists_changed_added_and_removed_settings() -> None:
    old = {"LLM_MODEL_STRONG": "m1", "DEMO_MODE": "true", "ENV": "prod"}
    new = {"LLM_MODEL_STRONG": "m2", "GROQ_API_KEY": SET, "ENV": "prod"}
    assert diff_settings(old, new) == [
        SettingChange("DEMO_MODE", "true", None),
        SettingChange("GROQ_API_KEY", None, SET),
        SettingChange("LLM_MODEL_STRONG", "m1", "m2"),
    ]
    assert diff_settings(None, new) == []  # a start from before snapshots existed


def reason(previous: dict[str, Any] | None, **kw: Any) -> str:
    args: dict[str, Any] = {"deploy_sha": "b", "instance": "i1", "changes": [], "previous_stopped": False}
    return start_reason(previous, **{**args, **kw})


def test_start_reason() -> None:
    prev = {"deploy_sha": "b", "instance": "i1", "settings": {}}
    change = [SettingChange("LLM_MODEL_STRONG", "m1", "m2")]
    assert reason(None) == "first recorded start"
    assert reason({**prev, "deploy_sha": "a"}) == "a new version was deployed"
    assert reason(prev, changes=change) == "settings were changed on the host (LLM_MODEL_STRONG)"
    both = reason({**prev, "deploy_sha": "a"}, changes=change)
    assert "new version" in both and "LLM_MODEL_STRONG" in both
    assert "crashed or was killed" in reason(prev)
    assert "clean stop" in reason(prev, previous_stopped=True)
    assert "new instance" in reason(prev, instance="i2")
    assert "did not record its settings" in reason({"deploy_sha": "b"}, instance="i2")
