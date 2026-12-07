"""Журнал событий клиента для одного реального запроса: только метаданные, без текстов.

    python3 results/2026-12-07-trace/export.py <каталог сессии> <время сообщения> \
        > results/2026-12-07-trace/steps.md

Каталог сессии — ~/.agent-runtime/history/<метка>-<id>. Отбираются события от сообщения
с указанным временем до итога: вид события, операция, имя файла или команда, время
получения события клиентом и серверная длительность (duration_s). Тексты сообщений и
рассуждений, содержимое файлов, diff и вывод команд не выводятся — остаётся только текст
самого запроса. Неразрывный дефис (U+2011) в именах файлов заменяется обычным.
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

MODEL = re.compile(r"Ответ модели #(\d+) · (\S+) · ([\d.]+) с$")
DIFF_READ = re.compile(r"Чтение файла: (.+?) · для diff · (\w+) · ([\d.]+) с$")
RESULT = re.compile(r"Результат: (\w+) · ([\d.]+) с(?: · exit (-?\d+))?$")
ANNOUNCED = re.compile(r"(Чтение файла|Запись файла): (.+)$")
TOOLS = {"Чтение файла": "ReadFile", "Запись файла": "WriteFile"}


def seconds(value):
    return f"{value.replace('.', ',')} с"


def export(events, start):
    begin = next(e for e in events if e["type"] == "user" and e["at"] == start)
    sent = datetime.fromisoformat(begin["at"])
    rows, operation, asked = [], None, None
    for event in events[events.index(begin) :]:
        kind, text = event["type"], event.get("text") or ""
        at = int((datetime.fromisoformat(event["at"]) - sent).total_seconds())
        if kind == "user":
            rows.append((at, "user", f"«{text}»", "—"))
        elif kind == "result":
            rows.append((at, "run.result", "итог", event["status"]))
            return rows
        elif kind == "approval":
            data = event["operation"]
            operation = (
                data["kind"],
                (data.get("command") or data.get("path")).replace("\u2011", "-"),
            )
            asked = at
            rows.append((at, "approval_required", f"`{operation[0]}` {operation[1]}", "—"))
        elif kind == "decision":
            verdict = "разрешено" if event["approved"] else "отклонено"
            rows.append((at, "decision", verdict, f"ждал {at - asked} с"))
        elif kind == "activity":
            if match := MODEL.match(text):
                rows.append((at, "model_reply", f"ответ модели №{match[1]}", seconds(match[3])))
            elif match := DIFF_READ.match(text):
                target = f"{match[1]} (для diff)".replace("\u2011", "-")
                details = f"{match[2]} · {seconds(match[3])}"
                rows.append((at, "tool/executed", f"`ReadFile` {target}", details))
            elif match := RESULT.match(text):
                details = f"{match[1]} · {seconds(match[2])}"
                if match[3] is not None:
                    details += f" · exit {match[3]}"
                rows.append((at, "tool/executed", f"`{operation[0]}` {operation[1]}", details))
            elif match := ANNOUNCED.match(text):
                if "ждёт разрешения" not in text:  # повторяет уже полученный запрос на разрешение
                    operation = (TOOLS[match[1]], match[2].replace("\u2011", "-"))
    raise SystemExit("в выбранном отрезке нет итога задачи")


def main(directory, start):
    lines = (Path(directory).expanduser() / "events.jsonl").read_text(encoding="utf-8")
    rows = export([json.loads(line) for line in lines.splitlines() if line.strip()], start)
    print("№ | Время, с | Событие | Операция | Детали\n---:|---:|---|---|---|")
    for number, (at, kind, operation, details) in enumerate(rows, 1):
        print(f"{number} | {at} | {kind} | {operation} | {details}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
