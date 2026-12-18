"""Supplementary tests: the provided tests/test_api.py is unchanged."""
import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from aiapi import security
from aiapi.config import Settings
from aiapi.db import get_session
from aiapi.errors import AppError
from aiapi.main import create_app, RequestContextMiddleware
from aiapi.models import Job
from aiapi.providers import AzureProvider
from aiapi.repo import Repo
from aiapi.retrieval import Passage
from aiapi.routers.deps import get_provider
from aiapi.services import call_provider

READER = {"X-API-Key": "demo-key-123"}  # public instructor fixtures, not real keys
EDITOR = {"X-API-Key": "demo-key-456"}
ADMIN = {"X-API-Key": "demo-key-789"}


def settings(tmp_path, **overrides):
    values = dict(database_url="sqlite://", upload_dir=tmp_path / "uploads",
                  report_delay_seconds=0, provider_timeout_seconds=.1, provider_retries=2)
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(settings(tmp_path))) as c:
        yield c


def test_ready_failure_is_503(client):
    class BrokenSession:
        def exec(self, *args):
            raise RuntimeError("confidential connection detail")
    client.app.dependency_overrides[get_session] = lambda: BrokenSession()
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["database"] is False
    assert "confidential" not in response.text


def test_errors_have_matching_request_id(client):
    response = client.get("/v1/questions", headers={"X-API-Key": "invalid"})
    assert response.status_code == 401
    assert response.headers["X-Request-ID"] == response.json()["error"]["request_id"]
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["Cache-Control"] == "no-store"


def test_missing_jwt_claim_is_401(client):
    secret = client.app.state.settings.jwt_secret
    token = jwt.encode({"sub": "demo-admin", "role": "admin"}, secret, algorithm="HS256")
    response = client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_role_change_revokes_token(client):
    token = client.post("/v1/auth/token", headers=EDITOR).json()["access_token"]
    client.app.state.settings.api_roles["demo-editor"] = "reader"
    response = client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_bearer_cannot_mint_further_token(client):
    token = client.post("/v1/auth/token", headers=EDITOR).json()["access_token"]
    assert client.post("/v1/auth/token", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_rate_limit_window_and_thread_safety(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(security, "time", SimpleNamespace(monotonic=lambda: now[0]))
    limiter = security.RateLimiter(3)
    def hit(_):
        try:
            limiter.check("a")
            return 200
        except AppError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=8) as executor:
        outcomes = list(executor.map(hit, range(8)))
    assert outcomes.count(200) == 3
    assert outcomes.count(429) == 5
    limiter.check("different-caller")
    now[0] += 61
    limiter.check("a")


def test_rate_limit_shared_by_key_and_jwt(tmp_path):
    with TestClient(create_app(settings(tmp_path, rate_limit_per_minute=2))) as c:
        token = c.post("/v1/auth/token", headers=READER).json()["access_token"]
        assert c.get("/v1/questions", headers=READER).status_code == 200
        response = c.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) >= 1
        assert c.get("/v1/documents", headers=EDITOR).status_code == 200


def test_provider_retries_until_success(client):
    class Flaky:
        name = "flaky"
        calls = 0
        def complete(self, question, passages):
            self.calls += 1
            if self.calls == 1:
                time.sleep(.2)
            return "A recovered answer"
    provider = Flaky()
    client.app.dependency_overrides[get_provider] = lambda: provider
    response = client.post("/v1/questions", headers=READER, json={"text": "leave policy"})
    assert response.status_code == 201
    assert provider.calls == 2 and response.json()["answer"] == "A recovered answer"


def test_provider_crash_not_retried(tmp_path):
    class Broken:
        calls = 0
        def complete(self, question, passages):
            self.calls += 1
            raise RuntimeError("internal credential")
    provider = Broken()
    with pytest.raises(AppError) as error:
        call_provider(settings(tmp_path), provider, "leave", [])
    assert error.value.status == 502 and provider.calls == 1
    assert "credential" not in str(error.value)


def test_azure_adapter_contract_with_mock_transport(tmp_path):
    captured = []
    def handle(request):
        captured.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Grounded [leave.md]"}}]})
    cfg = settings(tmp_path, llm_provider="azure", azure_openai_endpoint="https://example.invalid/openai/v1",
                   azure_openai_api_key="test-fixture", azure_openai_deployment="test-model")
    provider = AzureProvider(cfg, transport=httpx.MockTransport(handle))
    answer = provider.complete("leave?", [Passage("leave.md", "Annual leave policy")])
    assert answer == "Grounded [leave.md]"
    assert captured[0].url.path == "/openai/v1/chat/completions"
    payload = json.loads(captured[0].content)
    assert payload["model"] == "test-model"
    assert "Annual leave policy" in payload["messages"][1]["content"]


def test_binary_and_whitespace_uploads_rejected(client):
    for data in [b"\x00random", b"\xff", b"  \n"]:
        assert client.post("/v1/documents", files={"file": ("bad.txt", data)}, headers=EDITOR).status_code == 422


def test_windows_traversal_and_committed_source(client):
    response = client.post("/v1/documents", files={
        "file": ("..\\..\\parking.txt", b"Unicorn parking is available in lot cobalt.")
    }, headers=EDITOR)
    assert response.status_code == 201 and response.json()["original_name"] == "parking.txt"
    files = list(client.app.state.settings.upload_dir.iterdir())
    assert len(files) == 1 and files[0].name != "parking.txt"
    result = client.post("/v1/questions", headers=READER, json={"text": "Unicorn cobalt parking"})
    assert "parking.txt" in result.json()["sources"]


def test_long_filename_rejected(client):
    response = client.post("/v1/documents", files={"file": ("a" * 101 + ".txt", b"hello")}, headers=EDITOR)
    assert response.status_code == 422


def test_chunked_body_limit():
    # Exercise the ASGI boundary directly: no Content-Length and multiple chunks.
    async def exercise():
        sent = []
        messages = iter([
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"67890", "more_body": False},
        ])
        async def receive():
            return next(messages)
        async def send(message):
            sent.append(message)
        async def inner(*args):
            pytest.fail("oversized body must never reach the router")
        scope = {"type": "http", "method": "POST", "path": "/v1/questions", "headers": []}
        await RequestContextMiddleware(inner, max_body_bytes=9)(scope, receive, send)
        assert sent[0]["status"] == 413
        assert json.loads(sent[1]["body"])["error"]["code"] == "BODY_TOO_LARGE"
    asyncio.run(exercise())


def test_idempotency_conflict_and_scope(client):
    key = {"Idempotency-Key": "report"}
    first = client.post("/v1/reports", headers={**EDITOR, **key}, json={"topic": "leave"})
    repeat = client.post("/v1/reports", headers={**EDITOR, **key}, json={"topic": "leave"})
    conflict = client.post("/v1/reports", headers={**EDITOR, **key}, json={"topic": "expenses"})
    separate = client.post("/v1/reports", headers={**ADMIN, **key}, json={"topic": "leave"})
    assert first.status_code == repeat.status_code == separate.status_code == 202
    assert first.json()["id"] == repeat.json()["id"]
    assert conflict.status_code == 409
    assert first.json()["id"] != separate.json()["id"]


def test_job_cleanup_is_admin_only(client):
    job = client.post("/v1/reports", headers=EDITOR, json={"topic": "leave"}).json()
    assert client.post("/v1/admin/cleanup", headers=EDITOR).status_code == 403
    assert client.post("/v1/admin/cleanup", headers=ADMIN).json()["deleted_jobs"] == 1
    assert client.get(f"/v1/jobs/{job['id']}", headers=READER).status_code == 404


def test_persistence_and_restart_recovery(tmp_path):
    cfg = settings(tmp_path, database_url=f"sqlite:///{tmp_path / 'persist.db'}")
    app = create_app(cfg)
    with TestClient(app) as first:
        question = first.post("/v1/questions", headers=READER, json={"text": "leave policy"}).json()
        first.post("/v1/documents", headers=EDITOR, files={"file": ("persist.txt", b"Persistent text.")})
        report = first.post("/v1/reports", headers={**EDITOR, "Idempotency-Key": "restart"},
                            json={"topic": "leave"}).json()
        # Simulate a process that was interrupted before its queued job ran.
        with Session(app.state.engine) as session:
            stale_id = Repo(session).add_job("report", "expenses", "demo-editor", None).id
    with TestClient(create_app(cfg)) as second:
        assert second.get(f"/v1/questions/{question['id']}", headers=READER).status_code == 200
        assert second.get("/v1/documents", headers=READER).json()[0]["original_name"] == "persist.txt"
        repeat = second.post("/v1/reports", headers={**EDITOR, "Idempotency-Key": "restart"},
                             json={"topic": "leave"}).json()
        assert repeat["id"] == report["id"] and repeat["status"] == "complete"
        assert second.get(f"/v1/jobs/{stale_id}", headers=READER).json()["status"] == "failed"


def test_production_rejects_public_demo_credentials(tmp_path):
    with pytest.raises(ValueError):
        settings(tmp_path, app_env="production")


def test_swagger_and_security_schemes(client):
    schema = client.get("/openapi.json").json()
    assert set(schema["components"]["securitySchemes"]) == {"ApiKey", "BearerAuth"}
    assert schema["paths"]["/v1/questions"]["get"]["security"] == [{"ApiKey": []}, {"BearerAuth": []}]
    assert client.get("/docs").status_code == 200
    assert client.get("/static/swagger/swagger-ui-bundle.js").status_code == 200


def test_grounded_relevance_and_abstention(client):
    response = client.post("/v1/questions", headers=READER,
                           json={"text": "How many days of annual leave?"})
    assert response.status_code == 201
    assert "24 days" in response.json()["answer"]
    assert "leave_policy.md" in response.json()["sources"]
    unknown = client.post("/v1/questions", headers=READER,
                          json={"text": "What is the quasar zephyr?"}).json()
    assert "I do not know" in unknown["answer"] and unknown["sources"] == []
