"""The poller only takes alerts from this app's own rules (label triage="true")."""

from __future__ import annotations

from app.triage.api.alerts.poller import is_ours


def test_own_rule_is_taken() -> None:
    assert is_ours({"alertname": "QuillHighErrorRate", "triage": "true", "service": "quill-api"})


def test_stock_grafana_alert_is_skipped() -> None:
    assert not is_ours({"alertname": "asserts_up"})


def test_datasource_errors_are_skipped_even_with_label() -> None:
    assert not is_ours({"alertname": "DatasourceError", "triage": "true"})
