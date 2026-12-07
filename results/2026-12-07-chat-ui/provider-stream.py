"""Замер стриминга модели: когда реально приходят байты и фрагменты.

Запуск внутри контейнёров стека (ключ берётся из env контейнера):

    docker exec -i <llm-proxy> python - direct           # напрямую к провайдеру
    docker exec -i <harness> python - harness <profile>  # через прокси и харнес

Печатает только время, размеры и каналы; ключ не выводится.
"""

import asyncio
import http.client
import json
import os
import sys
import time
from urllib.parse import urlsplit

MAX_TOKENS = int(os.environ.get("PROBE_MAX_TOKENS", 900))
GAP = 0.2  # пауза, с, которая разделяет пачки
PROMPT = os.environ.get("PROBE_PROMPT") or (
    "Привет! Сначала рассуждение примерно в 60 слов, затем ответ примерно в 150 слов: "
    "что нужно сделать, чтобы посчитать расстояние между планетами, если идти по порядку?"
)


def bursts(rows):
    """Пачки строк (время, имя, размер): соседние ближе GAP попадают в одну."""
    result = []
    for t, name, size in sorted(rows):
        if result and t - result[-1]["end"] <= GAP:
            item = result[-1]
            item["end"], item["n"] = t, item["n"] + 1
        else:
            result.append({"start": t, "end": t, "n": 1, "by": {}})
        if name:
            result[-1]["by"][name] = result[-1]["by"].get(name, 0) + size
    return result


def report(rows, total):
    groups = bursts(rows)
    print(f"всего {len(rows)} строк, {len(groups)} пачек; конец через {total:.3f}s")
    for item in groups[:70]:
        print(f"  {item['start']:7.3f}–{item['end']:7.3f}s  n={item['n']:3d}  {item['by']}")
    if len(groups) > 70:
        print(f"  … ещё {len(groups) - 70} пачек")


def direct():
    provider = os.getenv("LLM_PROVIDER_URL", "https://inference.airi.net").rstrip("/")
    key = os.getenv("QWEN_API_KEY") or os.getenv("LLM_API_KEY", "")
    model = (
        os.getenv("QWEN_MODEL") or os.getenv("LLM_MODEL") or "Qwen/Qwen3-235B-A22B-Instruct-2507"
    )
    if not key:
        print("ключ не задан")
        return
    url = urlsplit(provider)
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": PROMPT}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": MAX_TOKENS,
            "temperature": 0,
        }
    ).encode()
    connection = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=150)
    started = time.monotonic()
    connection.request(
        "POST",
        "/v1/chat/completions",
        body=body,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
    )
    response = connection.getresponse()
    print(
        "model:",
        model,
        "| status",
        response.status,
        "| заголовки через",
        f"{time.monotonic() - started:.3f}s",
    )
    for name, value in response.getheaders():
        if name.lower() not in ("set-cookie", "authorization"):
            print("  ", name + ":", value[:140].replace(key, "REDACTED"))
    rows, pending, texts, finish, usage = [], b"", {}, None, None
    while chunk := response.read1(65536):
        t = time.monotonic() - started
        rows.append((t, "read", len(chunk)))
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if not line.startswith(b"data:"):
                continue
            value = line[5:].strip()
            if value == b"[DONE]":
                continue
            frame = json.loads(value)
            if frame.get("usage"):
                usage = frame["usage"]
            if not frame.get("choices"):
                continue
            choice = frame["choices"][0]
            delta = choice.get("delta") or {}
            for channel in ("reasoning", "reasoning_content", "content"):
                if piece := delta.get(channel):
                    rows.append((t, channel, len(piece)))
                    texts[channel] = texts.get(channel, "") + piece
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
                rows.append((t, "finish", 0))
    report(rows, time.monotonic() - started)
    print("finish:", finish, "| usage:", usage)
    for channel, text in texts.items():
        print(f"--- {channel}: {len(text)} знаков; начало: {text[:160]!r}")
        print(f"    конец: {text[-240:]!r}")


def harness(profile):
    import httpx2

    from agent_harness import tools
    from agent_harness.clients import ModelClient

    rows, started = [], time.monotonic()

    def publish(channel, text):
        rows.append((time.monotonic() - started, channel, len(text)))

    async def run():
        async with httpx2.AsyncClient(base_url="http://llm-proxy:8000", timeout=150) as http:
            model = ModelClient(http, {"max_reply_bytes": 262144})
            reply = await model.complete(
                [{"role": "user", "content": PROMPT}], tools.schemas(), MAX_TOKENS, profile, publish
            )
            print("model:", reply.get("model"), "| usage:", reply.get("usage"))

    asyncio.run(run())
    report(rows, time.monotonic() - started)


if sys.argv[1:] == ["direct"]:
    direct()
elif len(sys.argv) == 3 and sys.argv[1] == "harness":
    harness(sys.argv[2])
else:
    print(__doc__)
