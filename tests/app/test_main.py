"""app/main.py: health, readiness, frontend serving with SPA fallback."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.common.settings import ServiceSettings
from app.main import create_app


def client_for(static_dir: Path) -> httpx.AsyncClient:
    app = create_app(ServiceSettings(env="test", deploy_sha="abc123def456789"), static_dir=static_dir)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    for name in ("triage", "quill"):
        (tmp_path / name / "assets").mkdir(parents=True)
        (tmp_path / name / "index.html").write_text(f"<html>{name} index</html>")
        (tmp_path / name / "assets" / "app.js").write_text(f"// {name} js")
    (tmp_path / "secret.txt").write_text("outside")
    return tmp_path


async def test_health_reports_sha_memory_and_db(tmp_path: Path) -> None:
    async with client_for(tmp_path) as client:
        resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["deploy_sha"] == "abc123def456789"
    assert "memory_mb" in body
    assert body["db"] == "not_configured"


async def test_ready_is_503_without_database(tmp_path: Path) -> None:
    async with client_for(tmp_path) as client:
        resp = await client.get("/api/ready")
    assert resp.status_code == 503
    assert resp.json() == {"status": "unavailable", "db": "not_configured"}


async def test_frontends_served_with_spa_fallback(static_dir: Path) -> None:
    async with client_for(static_dir) as client:
        assert "triage index" in (await client.get("/")).text
        assert "triage index" in (await client.get("/incidents/123")).text
        assert (await client.get("/assets/app.js")).text == "// triage js"
        assert "quill index" in (await client.get("/quill")).text
        assert "quill index" in (await client.get("/quill/documents/7")).text
        assert (await client.get("/quill/assets/app.js")).text == "// quill js"


async def test_unknown_api_routes_are_json_404(static_dir: Path) -> None:
    async with client_for(static_dir) as client:
        for path in ("/api/nope", "/quill/api/nope", "/quill/ops/nope"):
            resp = await client.get(path)
            assert resp.status_code == 404, path
            assert resp.json()["error"]["code"] == "not_found"


async def test_no_path_traversal(static_dir: Path) -> None:
    async with client_for(static_dir) as client:
        resp = await client.get("/..%2Fsecret.txt")
    assert "outside" not in resp.text


async def test_placeholder_when_frontend_not_built(tmp_path: Path) -> None:
    async with client_for(tmp_path) as client:
        triage = await client.get("/")
        quill = await client.get("/quill/")
    assert triage.status_code == 200 and "<h1>Triage</h1>" in triage.text
    assert quill.status_code == 200 and "<h1>Quill</h1>" in quill.text


def test_otlp_settings_use_the_spec_variable_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://otlp.example/otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Basic abc")
    settings = ServiceSettings()
    assert settings.otel_exporter_otlp_endpoint == "https://otlp.example/otlp"
    assert settings.otel_exporter_otlp_headers is not None
    assert settings.otel_exporter_otlp_headers.get_secret_value() == "Authorization=Basic abc"
