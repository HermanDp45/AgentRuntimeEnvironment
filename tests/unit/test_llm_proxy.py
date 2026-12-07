import asyncio
import json
import tomllib
from pathlib import Path

import httpx2
from fastapi.testclient import TestClient

from llm_proxy.app import create_app


def test_only_proxy_sends_key_and_error_body_is_not_forwarded(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "private-provider-key")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider.test")
    received = []

    def provider(request):
        received.append(request)
        return httpx2.Response(401, json={"detail": "private-provider-key and private input"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    with TestClient(create_app(client)) as app:
        response = app.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "task"}], "tools": []},
        )
    asyncio.run(client.aclose())
    assert response.status_code == 502
    assert received[0].headers["Authorization"] == "Bearer private-provider-key"
    assert "private-provider-key" not in response.text and "private input" not in response.text


def test_missing_key_never_contacts_provider(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with TestClient(create_app()) as app:
        response = app.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "task"}], "tools": []},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "api_key_missing"


def test_chat_profiles_isolate_keys_and_pin_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://inference.airi.net")
    monkeypatch.setenv("LLM_API_KEY", "airi-key")
    monkeypatch.delenv("QWEN_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "course-key")
    monkeypatch.setenv("QWEN_MODEL", "Qwen/Qwen3.8-27B")
    received = []

    def provider(request):
        body = json.loads(request.content)
        received.append((request.url.host, request.headers["Authorization"], body["model"]))
        assert "model_profile" not in body
        return httpx2.Response(200, json={"model": body["model"]})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    body = {"messages": [{"role": "user", "content": "test"}], "tools": []}
    with TestClient(create_app(client)) as app:
        for profile in ("deepseek", "qwen"):
            assert app.post(
                "/v1/chat/completions", json={**body, "model_profile": profile}
            ).is_success
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with TestClient(create_app(client)) as app:
        assert (
            app.post("/v1/chat/completions", json={**body, "model_profile": "deepseek"}).status_code
            == 503
        )
    asyncio.run(client.aclose())
    assert received == [
        (
            "litellm-backend.deeppavlov.ai",
            "Bearer course-key",
            "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        ),
        ("inference.airi.net", "Bearer airi-key", "Qwen/Qwen3.8-27B"),
    ]


def test_key_split_over_stream_frames_is_redacted_and_prefix_is_flushed():
    from llm_proxy.app import redact_deltas

    tails = {}
    chunks = []
    for piece in ["safe-se", "cret-data-se", ""]:
        choice = {"delta": {"content": piece}, "finish_reason": None if piece else "stop"}
        redact_deltas(choice, "secret", tails)
        chunks.append(choice["delta"]["content"])
    assert "".join(chunks) == "safe-REDACTED-data-se"
    assert not tails


def test_harness_reply_limit_fits_the_proxy_ceiling(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider.test")
    sent = []

    def provider(request):
        sent.append(json.loads(request.content)["max_tokens"])
        return httpx2.Response(200, json={"choices": []})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    config = Path(__file__).resolve().parents[2] / "services/harness/config.toml"
    limit = tomllib.loads(config.read_text())["max_tokens"]
    with TestClient(create_app(client)) as app:
        statuses = [
            app.post(
                "/v1/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "task"}],
                    "tools": [],
                    "max_tokens": tokens,
                },
            ).status_code
            for tokens in (limit, limit + 1)
        ]
    asyncio.run(client.aclose())
    assert statuses == [200, 422] and sent == [limit]
