"""Задача через gateway демо-стека: длинный ответ модели при новых лимитах.

Запуск на сервере; токен клиента скрипт читает из файла и не выводит:

    python3 - deepseek|qwen < results/2026-12-07-limits/server_task.py

Просит таблицу умножения 25×25 построчно: ответ выходит за прежний лимит 2048 токена
и остаётся внутри нового. Печатает время событий, итог задачи, расход токенов и конец ответа.
"""

import json
import sys
import time
import urllib.request
import uuid

BASE = "http://127.0.0.1:18080"
PROMPT = "Выпиши таблицу умножения от 1×1 до 25×25 построчно, в формате «a×b = c», без пропусков."

profile = sys.argv[1]
with open("/opt/are-checkpoint/client-token") as token_file:
    token = token_file.read().strip()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
session, run = uuid.uuid4(), uuid.uuid4()


def call(method, path, body=None):
    request = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    return opener.open(request, timeout=200)


call(
    "POST",
    "/v0/sessions",
    {
        "version": "0",
        "type": "session.fixture",
        "session_id": str(session),
        "files": {"note.txt": "original"},
        "model_profile": profile,
    },
)
began = time.monotonic()
call(
    "POST",
    "/v0/tasks",
    {
        "version": "0",
        "type": "task",
        "session_id": str(session),
        "run_id": str(run),
        "message": PROMPT,
    },
)
print(f"профиль: {profile} | задача принята")
first, text = None, ""
with call("GET", f"/v0/runs/{run}/events") as stream:
    for raw in stream:
        line = raw.decode().strip()
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        moment = time.monotonic() - began
        if event["type"] == "model_delta":
            first = first or moment
            text += event["data"]["text"]
            continue
        data = json.dumps(event.get("data") or event.get("result") or {}, ensure_ascii=False)
        print(f"{moment:6.1f} с  {event['type']}: {data[:300]}")
lines = text.strip().splitlines()
print(f"первый фрагмент: {first:.1f} с | строк ответа: {len(lines)}" if first else "ответа нет")
print("конец ответа:", repr(lines[-1] if lines else "пусто"))
with call(
    "POST", "/v0/close", {"version": "0", "type": "session.close", "session_id": str(session)}
) as released:
    print("сессия закрыта:", released.status)
