"""Ключ и адрес провайдера известны только этому сервису."""

import json
import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx2
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from contracts.models import MODEL_IDS, ModelProfile


class Chat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_profile: ModelProfile | None = None
    messages: list[dict[str, JsonValue]] = Field(min_length=1, max_length=512)
    tools: list[dict[str, JsonValue]] = Field(max_length=16)
    stream: bool = False
    tool_choice: str = "auto"
    max_tokens: int = Field(default=1024, ge=1, le=8192)
    temperature: float = Field(default=0, ge=0, le=2)


def error(status, code):
    return JSONResponse(
        status_code=status,
        content={
            "version": "0",
            "type": "error",
            "error": {"kind": "transport", "code": code, "message": code.replace("_", " ")},
        },
    )


def redact_deltas(choice, secret, tails):
    # Ключ может пересекать границу двух токенов. Задерживаем только его возможный префикс.
    delta = choice.get("delta") or {}
    fields = {}
    for name in ("content", "reasoning", "reasoning_content"):
        if isinstance(delta.get(name), str):
            fields[(None, name)] = delta
    parts = {}
    for call in delta.get("tool_calls") or []:
        index = call["index"]
        parts[index] = call
        for name in ("id", "name", "arguments"):
            target = call if name == "id" else call.get("function") or {}
            if isinstance(target.get(name), str):
                fields[(index, name)] = target
    if choice.get("finish_reason"):
        for index, name in tails.keys() - fields.keys():
            target = delta
            if index is not None:
                if index not in parts:
                    parts[index] = {"index": index}
                    delta.setdefault("tool_calls", []).append(parts[index])
                target = parts[index]
                if name != "id":
                    target = target.setdefault("function", {})
            fields[(index, name)] = target
    for field, target in fields.items():
        name = field[1]
        value = (tails.pop(field, "") + (target.get(name) or "")).replace(secret, "REDACTED")
        if not choice.get("finish_reason"):
            for n in range(min(len(value), len(secret) - 1), 0, -1):
                if value.endswith(secret[:n]):
                    tails[field], value = value[-n:], value[:-n]
                    break
        target[name] = value
    if delta:
        choice["delta"] = delta


async def stream_frames(response, api_key):
    # Ограничиваем поток до разбора строк, включая ответ без перевода строки.
    tails = {}
    pending = bytearray()
    received = 0
    try:
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > 4 * 1024 * 1024:
                break
            pending.extend(chunk)
            lines = pending.split(b"\n")
            pending = lines.pop()
            for line in lines:
                if not line.startswith(b"data:"):
                    continue
                value = line[5:].strip()
                if value == b"[DONE]":
                    yield b"data: [DONE]\n\n"
                    return
                frame = json.loads(value)
                if not isinstance(frame, dict) or "error" in frame:
                    raise ValueError("Invalid provider event")
                for choice in frame.get("choices", []):
                    if choice.get("index", 0) != 0:
                        raise ValueError("Unexpected choice")
                    redact_deltas(choice, api_key, tails)
                safe = {k: frame[k] for k in ("choices", "model", "usage") if k in frame}
                yield (
                    "data: "
                    + json.dumps(safe, ensure_ascii=False).replace(api_key, "REDACTED")
                    + "\n\n"
                )
    except (AttributeError, KeyError, TypeError, ValueError, httpx2.HTTPError):
        pass
    finally:
        await response.aclose()
    yield 'data: {"error":"provider_stream_incomplete"}\n\n'


def create_app(client=None):
    provider = os.getenv("LLM_PROVIDER_URL", "https://inference.airi.net").rstrip("/")
    model = os.getenv("LLM_MODEL", "Qwen/Qwen3-235B-A22B-Instruct-2507")
    key = os.getenv("LLM_API_KEY", "")

    profiles = {
        "deepseek": ("https://litellm-backend.deeppavlov.ai", os.getenv("DEEPSEEK_API_KEY")),
        "qwen": ("https://inference.airi.net", os.getenv("QWEN_API_KEY")),
    }

    @asynccontextmanager
    async def lifespan(app):
        url = urlsplit(provider)
        if (
            url.username
            or url.password
            or not url.netloc
            or not (
                url.scheme == "https"
                or url.scheme == "http"
                and url.hostname in ("mock-llm", "127.0.0.1", "localhost")
            )
        ):
            raise ValueError("HTTPS provider URL required")
        # Не меньше model_timeout_s харнеса: провайдер может молчать до конца генерации.
        async with httpx2.AsyncClient(timeout=150, follow_redirects=False, trust_env=False) as http:
            app.state.http = client or http
            yield

    app = FastAPI(title="LLM proxy", version="0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        return error(422, "invalid_request")

    @app.get("/health")
    async def health():
        return {"status": "ok", "configured": bool(key)}

    @app.post("/v1/chat/completions")
    async def chat(body: Chat):
        endpoint, model_id, api_key = provider, model, key
        if profile := body.model_profile:
            endpoint, profile_key = profiles[profile]
            model_id = (
                (os.getenv("QWEN_MODEL") or MODEL_IDS[profile])
                if profile == "qwen"
                else MODEL_IDS[profile]
            )
            api_key = profile_key or (key if provider == endpoint else "")
        if not api_key:
            return error(503, "api_key_missing")
        payload = {**body.model_dump(exclude={"model_profile"}), "model": model_id}
        if body.stream:
            payload["stream_options"] = {"include_usage": True}
        first = payload["messages"][0]
        if (
            body.model_profile
            and first.get("role") == "system"
            and isinstance(first.get("content"), str)
        ):
            first["content"] += f"\nYour configured model ID is {model_id}."
        if len(json.dumps(payload).encode()) > 2 * 1024 * 1024:
            return error(413, "context_too_large")
        request = app.state.http.build_request(
            "POST",
            endpoint + "/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        try:
            response = await app.state.http.send(request, stream=True)
        except httpx2.HTTPError:
            return error(502, "provider_unavailable")
        if not response.is_success:
            await response.aclose()
            return error(502, "provider_unavailable")
        if body.stream and response.headers.get("content-type", "").startswith("text/event-stream"):
            return StreamingResponse(
                stream_frames(response, api_key), media_type="text/event-stream"
            )
        try:
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    return error(502, "provider_reply_too_large")
            return json.loads(data.decode().replace(api_key, "REDACTED"))
        except (httpx2.HTTPError, ValueError):
            return error(502, "provider_unavailable")
        finally:
            await response.aclose()

    return app


app = create_app()
