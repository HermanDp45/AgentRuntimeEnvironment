"""Один реальный запрос через gateway: события SSE, решения о подтверждении и трейс сессии.

    python results/2026-12-04-trace/capture.py <gateway-url> <выходной каталог>

Синтетическая папка с note.txt подключается как /work. Модель читает файл, показывает
его командой, предлагает правку и завершает ответ. Все подтверждения выдаются с паузой 1 с.
Для удалённого стенда задайте ARE_BAF_HOST и ARE_BAF_CONTROL, CLIENT_TOKEN и ARE_BAF_MODEL.
"""

import json
import os
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx2

from client import api

MESSAGE = (
    "Прочитай note.txt, покажи его содержимое командой `cat note.txt`, "
    "затем замени original на changed."
)
# Для тестового стенда с mock LLM задайте ARE_TRACE_MESSAGE=test:edit.
MESSAGE = os.getenv("ARE_TRACE_MESSAGE") or MESSAGE
PAUSE_S = 1


def main(url, out):
    out.mkdir(parents=True, exist_ok=True)
    host, control = os.getenv("ARE_BAF_HOST"), os.getenv("ARE_BAF_CONTROL")
    folder = Path(tempfile.mkdtemp(prefix="are-trace-"))
    (folder / "note.txt").write_text("original\n")
    session, run = uuid4(), uuid4()
    if host:
        from client.remote import RemoteWorkdir as Export
    else:
        from client.workdir import Workdir as Export
    export = Export(folder, session, host, control) if host else Export(folder)
    decisions, started = [], time.monotonic()
    try:
        with httpx2.Client(
            base_url=url,
            headers={"Authorization": "Bearer " + os.environ["CLIENT_TOKEN"]},
            timeout=20,
            trust_env=False,
        ) as client:
            profile = (
                {"model_profile": os.environ["ARE_BAF_MODEL"]} if os.getenv("ARE_BAF_MODEL") else {}
            )
            api.post(
                client,
                "/v0/sessions",
                "session.create",
                session_id=str(session),
                port=export.server_port,
                export_token=export.token,
                **profile,
            )
            api.post(
                client,
                "/v0/tasks",
                "task",
                session_id=str(session),
                run_id=str(run),
                message=MESSAGE,
            )
            result, count = None, 0
            with closing(api.events(client, str(run))) as events:
                for event in events:
                    count += 1
                    with (out / "events.jsonl").open("a", encoding="utf-8") as file:
                        file.write(
                            json.dumps(
                                {
                                    **event,
                                    "received_ms": round((time.monotonic() - started) * 1000, 1),
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                    if event["type"] == "run.result":
                        result = event["result"]
                        break
                    data = event["data"]
                    if event["event"] == "approval_required":
                        time.sleep(PAUSE_S)
                        operation = data["operation_id"]
                        api.post(
                            client,
                            "/v0/approvals",
                            "approval",
                            session_id=str(session),
                            run_id=str(run),
                            operation_id=operation,
                            approved=True,
                        )
                        decisions.append({"operation_id": operation, **data["operation"]})
            response = client.get(f"/v0/sessions/{session}/trace")
            response.raise_for_status()
            (out / "trace.jsonl").write_text(response.text, encoding="utf-8")
            files = client.get(f"/v0/sessions/{session}/files")
            files.raise_for_status()
            api.close_session(client, str(session))
    finally:
        export.close()
    summary = {
        "message": MESSAGE,
        "session_id": str(session),
        "run_id": str(run),
        "events": count,
        "result": result,
        "decisions": decisions,
        "note_after": (folder / "note.txt").read_text(),
        "wall_s": round(time.monotonic() - started, 3),
    }
    (out / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    (out / "steps.md").write_text(steps(out), encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("events", "wall_s", "note_after")}))
    return 0 if result and result["status"] == "ok" and "changed" in summary["note_after"] else 1


def steps(out):
    """Хронология одного запроса по событиям клиента — материал для схемы на слайде."""
    lines = [
        "№ | Время, мс | Кто → кто | Что происходит | Детали",
        "---|---:|---|---|---|",
    ]
    actor = {
        "started": "gateway → клиент",
        "status": "харнес → клиент",
        "model_delta": "LLM-прокси → харнес → клиент",
        "message": "харнес → клиент",
        "tool": "менеджер → харнес → клиент",
        "approval_required": "харнес → клиент",
        "approval": "клиент → харнес",
    }
    for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        data = event.get("data", {})
        phase = data.get("phase", "")
        name = event.get("event", event["type"])
        detail = ""
        if phase == "requested":
            detail = f"запрошен инструмент `{data['kind']}`"
        elif phase == "finished":
            detail = f"`{data['kind']}`: {data['result']['status']}"
        elif phase == "executed":
            detail = f"`{data['kind']}` выполнен за {data['duration_s']:.3f} с"
        elif phase in ("stdout", "stderr"):
            detail = f"вывод команды: {data['text'].strip()[:60]!r}"
        elif phase == "model_reply":
            usage = data["usage"]
            detail = (
                f"ответ модели #{data['model_call']} за {data['duration_s']:.3f} с, "
                f"токены {usage.get('prompt_tokens')} / {usage.get('completion_tokens')}"
            )
        elif name == "approval_required":
            operation = data["operation"]
            detail = f"подтверждение `{operation['kind']}`: " + (
                f"```{operation.get('command')}```"
                if operation["kind"] == "RunCommand"
                else f"`{operation.get('path')}`"
            )
        elif name == "run.result":
            detail = f"итог: {event['result']['status']}"
        elif name == "message":
            detail = "текст ответа модели"
        elif phase == "started":
            detail = f"харнес `{data.get('harness')}`"
        if not detail:
            continue
        if name == "run.result":
            phase = ""
        lines.append(
            f"{len(lines) - 2} | {event['received_ms']:.0f} | {actor.get(name, '')} | "
            f"{name}{'/' + phase if phase else ''} | {detail} |"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], Path(sys.argv[2])))
