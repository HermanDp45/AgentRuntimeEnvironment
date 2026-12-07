"""Харнес → прокси → провайдер, который молчит DELAY секунд и присылает весь поток разом.

Запуск из корня репозитория, порты 18190–18199 должны быть свободны:

    .venv/bin/python results/2026-12-07-limits/slow_chain.py 70
    .venv/bin/python results/2026-12-07-limits/slow_chain.py 70 <каталог src> proxy|harness

Харнес и прокси запускаются uvicorn из репозитория с рабочей config.toml. Каталог исходников
нужен для контроля — копия src одного сервиса с уменьшенным таймаутом. Печатаются события
задачи с временем от её отправки; фрагменты ответа обозначаются первым вхождением.
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx2

ROOT = Path.cwd()
PYTHON = ROOT / ".venv/bin/python"
HERE = Path(__file__).resolve().parent
DELAY = float(sys.argv[1])
SANDBOX, PROVIDER, PROXY, HARNESS = 18199, 18191, 18190, 18192


async def read_request(reader):
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = await reader.read(65536)
        if not chunk:
            return False
        head += chunk
    length = int(re.search(rb"content-length: (\d+)", head, re.I)[1])
    body = head.split(b"\r\n\r\n", 1)[1]
    while len(body) < length:
        body += await reader.read(65536)
    return True


async def reply(writer, body, content_type):
    head = (
        f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    writer.write(head.encode() + body)
    await writer.drain()
    writer.close()


async def silent(reader, writer):
    if not await read_request(reader):
        return
    print(f"провайдер: запрос получен, шлю ответ через {DELAY:.0f} с", flush=True)
    await asyncio.sleep(DELAY)
    frames = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "Долго думал."},
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 3, "total_tokens": 4},
        },
    ]
    body = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames)
    await reply(writer, (body + "data: [DONE]\n\n").encode(), "text/event-stream")


async def sandbox(reader, writer):
    if await read_request(reader):
        await reply(writer, b"{}", "application/json")


async def service(module, port, settings, pythonpath):
    env = {**os.environ, "PYTHONPATH": pythonpath, **settings}
    process = await asyncio.create_subprocess_exec(
        PYTHON,
        "-m",
        "uvicorn",
        module,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
        env=env,
    )
    async with httpx2.AsyncClient(timeout=1) as probe:
        for _ in range(200):
            try:
                if (await probe.get(f"http://127.0.0.1:{port}/health")).is_success:
                    return process
            except httpx2.HTTPError:
                pass
            await asyncio.sleep(0.1)
    raise RuntimeError(f"{module} не поднялся")


async def main():
    await asyncio.start_server(silent, "127.0.0.1", PROVIDER)
    await asyncio.start_server(sandbox, "127.0.0.1", SANDBOX)
    sources = {"proxy": ROOT / "services/llm-proxy/src", "harness": ROOT / "services/harness/src"}
    if len(sys.argv) > 3:
        sources[sys.argv[3]] = Path(sys.argv[2]).resolve()
    print("исходники:", {name: str(path.relative_to(ROOT)) for name, path in sources.items()})
    proxy = await service(
        "llm_proxy.app:app",
        PROXY,
        {
            "LLM_PROVIDER_URL": f"http://127.0.0.1:{PROVIDER}",
            "LLM_API_KEY": "probe-key",
            "LLM_MODEL": "probe-model",
        },
        f"{ROOT}:{sources['proxy']}",
    )
    runs = tempfile.mkdtemp(prefix="are-limits-")
    harness = await service(
        "agent_harness.app:app",
        HARNESS,
        {
            "LLM_URL": f"http://127.0.0.1:{PROXY}",
            "SANDBOX_URL": f"http://127.0.0.1:{SANDBOX}",
            "HARNESS_CONFIG": str(ROOT / "services/harness/config.toml"),
            "HARNESS_TRACES": runs,
        },
        f"{ROOT}:{sources['harness']}",
    )
    session, run = uuid.uuid4(), uuid.uuid4()
    try:
        async with httpx2.AsyncClient(
            base_url=f"http://127.0.0.1:{HARNESS}", timeout=None
        ) as client:
            opened = await client.post(
                "/v0/sessions",
                json={"version": "0", "type": "session.fixture", "session_id": str(session)},
            )
            opened.raise_for_status()
            began = time.monotonic()
            accepted = await client.post(
                "/v0/tasks",
                json={
                    "version": "0",
                    "type": "task",
                    "session_id": str(session),
                    "run_id": str(run),
                    "message": "Привет",
                },
            )
            print(f"{time.monotonic() - began:6.1f} с  задача принята: {accepted.status_code}")
            seen = set()
            async with client.stream("GET", f"/v0/runs/{run}/events") as events:
                async for line in events.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    event = json.loads(line[6:])
                    if event["type"] == "model_delta" and event["type"] not in seen:
                        print(f"{time.monotonic() - began:6.1f} с  первый фрагмент ответа")
                    seen.add(event["type"])
                    if event["type"] == "model_delta":
                        continue
                    print(
                        f"{time.monotonic() - began:6.1f} с",
                        json.dumps(event, ensure_ascii=False),
                    )
    finally:
        # Прокси с запросом в полёте ждёт провайдера и по сигналу: его снимаем принудительно.
        for process in (harness, proxy):
            process.terminate()
        await asyncio.sleep(2)
        for process in (harness, proxy):
            if process.returncode is None:
                process.kill()
        shutil.rmtree(runs, ignore_errors=True)


asyncio.run(main())
