"""Прогон сценария демо Mac → VPS без окна: шаги 2–7 из docs/demo.md через тот же gateway.

    PYTHONPATH=. uv run --frozen --offline python results/2026-12-04-demo/check.py \\
        http://127.0.0.1:18080 results/2026-12-04-demo

Нужны открытый SSH ControlMaster (ARE_BAF_HOST, ARE_BAF_CONTROL), CLIENT_TOKEN и профиль
ARE_BAF_MODEL. Подтверждения выдаёт скрипт с паузой 1 с; состояние сервера проверяется
через SSH и docker. Окно Qt этим прогоном не проверяется.
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx2

from client import api
from client.remote import RemoteWorkdir

PROJECT = "are-checkpoint"
PAUSE_S = 1
EDIT = (
    "Прочитай notes.txt, покажи его содержимое командой `cat notes.txt`, "
    "затем замени original на changed."
)
READ = "Прочитай notes.txt и приведи его содержимое точно, построчно."
NETWORK = (
    'Выполни команду python -c "import socket; '
    "socket.create_connection(('1.1.1.1', 53), timeout=3)\" и приведи текст ошибки."
)
LONG = "Выполни команду sleep 60 и сообщи код возврата."
PROBE = "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"
# Первый аргумент командной строки равен sleep: сама проверка в ответ не попадает.
SLEEPING = (
    "import glob\n"
    "for path in glob.glob('/proc/[0-9]*/cmdline'):\n"
    "    if open(path, 'rb').read().split(b'\\0')[0] == b'sleep':\n"
    "        print(path)\n"
)
MARKER = "added on mac"
UNREACHABLE = ("Network is unreachable", "Errno 101", "No route to host", "Errno 113")
FLAGS = "none true 1073741824 1000000000 128"


def remote(*args, check=True):
    """Команда на сервере; аргументы экранируются, ssh передаёт ему одну строку."""
    command = [
        "ssh",
        "-S",
        os.environ["ARE_BAF_CONTROL"],
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "--",
        os.environ["ARE_BAF_HOST"],
        shlex.join(args),
    ]
    return subprocess.run(command, check=check, capture_output=True, text=True, timeout=90)


def ssh(*args):
    return remote(*args).stdout.strip()


def running_container():
    return ssh("docker", "ps", "--filter", f"name=are-{PROJECT}", "--format", "{{.Names}}")


def containers():
    """Контейнеры проекта после закрытия — по имени и по метке владельца."""
    return {
        "by_name": ssh(
            "docker", "ps", "-a", "--filter", f"name=are-{PROJECT}", "--format", "{{.Names}}"
        ),
        "by_label": ssh(
            "docker", "ps", "-a", "--filter", f"label=are.owner={PROJECT}", "--format", "{{.Names}}"
        ),
    }


def run_task(client, session, message, cancel=False):
    """Одна задача: события SSE, подтверждения и при необходимости отмена после первого."""
    run = uuid4()
    api.post(client, "/v0/tasks", "task", session_id=str(session), run_id=str(run), message=message)
    events, result, approved = [], None, 0
    with closing(api.events(client, str(run))) as stream:
        for event in stream:
            events.append(event)
            name, data = event.get("event", event["type"]), event.get("data") or {}
            if name == "approval_required":
                time.sleep(PAUSE_S)
                api.post(
                    client,
                    "/v0/approvals",
                    "approval",
                    session_id=str(session),
                    run_id=str(run),
                    operation_id=data["operation_id"],
                    approved=True,
                )
                approved += 1
                if cancel:
                    api.post(
                        client, "/v0/cancel", "run.cancel", session_id=str(session), run_id=str(run)
                    )
            if event["type"] == "run.result":
                result = event["result"]
    return {
        "message": message,
        "run_id": str(run),
        "approved": approved,
        "result": result,
        "events": events,
    }


def texts(task, name, phases=(None,)):
    return "\n".join(
        event["data"].get("text", "")
        for event in task["events"]
        if event.get("event") == name and event["data"].get("phase") in phases
    )


def status(task):
    return task["result"]["status"] if task["result"] else None


def main(url, out):
    for name in ("ARE_BAF_HOST", "ARE_BAF_CONTROL", "CLIENT_TOKEN"):
        os.environ[name]
    out.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="are-demo-"))
    (folder / "notes.txt").write_text("original\n", encoding="utf-8")
    session = uuid4()
    export = RemoteWorkdir(
        folder, session, os.environ["ARE_BAF_HOST"], os.environ["ARE_BAF_CONTROL"]
    )
    checks, tasks = {}, {}
    hex_ = session.hex

    try:
        with httpx2.Client(
            base_url=url,
            headers={"Authorization": "Bearer " + os.environ["CLIENT_TOKEN"]},
            timeout=30,
            trust_env=False,
        ) as client:

            def go(key, message, cancel=False):
                tasks[key] = run_task(client, session, message, cancel)
                return tasks[key]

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
            try:
                name = running_container()
                checks["session_container"] = name
                checks["session_mount"] = ssh("sh", "-c", f"mount | grep {hex_} || true")

                # Шаг 3: чтение, команда и подтверждённая запись; файл меняется на Mac.
                edit = go("edit", EDIT)
                on_mac = (folder / "notes.txt").read_text(encoding="utf-8")
                in_work = ssh("docker", "exec", name, "cat", "/work/notes.txt")
                checks["file_on_mac"] = on_mac.strip()
                checks["file_in_work"] = in_work.strip()
                checks["edit"] = (
                    status(edit) == "ok" and "changed" in on_mac and "changed" in in_work
                )

                # Шаг 5: флаги контейнера и запрет сети — напрямую и командой агента.
                flags = ssh(
                    "docker",
                    "inspect",
                    name,
                    "--format",
                    "{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} "
                    "{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}}",
                )
                checks["container_flags"] = flags
                checks["flags"] = flags == FLAGS
                probe = remote("docker", "exec", name, "python", "-c", PROBE, check=False)
                checks["network_probe_exit"] = probe.returncode
                checks["network_probe_error"] = probe.stderr.strip().splitlines()[-1:]
                checks["network_direct"] = probe.returncode != 0 and any(
                    text in probe.stderr for text in UNREACHABLE
                )
                net = go("network", NETWORK)
                checks["network_agent"] = status(net) == "ok" and any(
                    text in texts(net, "tool", ("stdout", "stderr")) for text in UNREACHABLE
                )

                # Шаг 4: правка на Mac видна агенту при следующем чтении.
                with (folder / "notes.txt").open("a", encoding="utf-8") as file:
                    file.write(MARKER + "\n")
                read = go("read", READ)
                checks["two_ways"] = status(read) == "ok" and MARKER in texts(read, "message")

                # Шаг 6: отмена останавливает команду, сессия живёт.
                long = go("cancel", LONG, cancel=True)
                slept = ""
                for _ in range(20):
                    slept = ssh("docker", "exec", name, "python", "-c", SLEEPING)
                    if not slept:
                        break
                    time.sleep(0.5)
                checks["cancel_status"] = status(long)
                checks["sleep_left"] = slept
                checks["cancel"] = (
                    status(long) == "cancelled" and not slept and running_container() == name
                )

                response = client.get(f"/v0/sessions/{session}/trace")
                response.raise_for_status()
                (out / "trace.jsonl").write_text(response.text, encoding="utf-8")
            except BaseException:
                # При сбое проверки сессия всё равно закрывается, иначе контейнер ждёт очистки.
                try:
                    api.close_session(client, str(session))
                except Exception:
                    pass
                raise
            api.close_session(client, str(session))
    finally:
        export.close()
    time.sleep(3)
    # Шаг 7: после закрытия контейнер и точка монтирования сессии удалены, файлы остались на Mac.
    checks["containers_after_close"] = containers()
    checks["mount_after_close"] = ssh("sh", "-c", f"mount | grep {hex_} || true")
    checks["close"] = (
        not any(checks["containers_after_close"].values()) and not checks["mount_after_close"]
    )
    checks["files_kept"] = (folder / "notes.txt").read_text(encoding="utf-8").strip().splitlines()

    wanted = ("edit", "flags", "network_direct", "network_agent", "two_ways", "cancel", "close")
    summary = {
        "url": url,
        "model_profile": os.getenv("ARE_BAF_MODEL"),
        "checks": checks,
        "tasks": {
            key: {
                "message": task["message"],
                "run_id": task["run_id"],
                "approved": task["approved"],
                "result": task["result"],
                "answer": texts(task, "message")[:400],
                "tool_output": texts(task, "tool", ("stdout", "stderr"))[:400],
            }
            for key, task in tasks.items()
        },
        "events": {key: task["events"] for key, task in tasks.items()},
        "passed": all(checks[key] for key in wanted),
    }
    (out / "result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {key: checks[key] for key in wanted} | {"passed": summary["passed"]}, ensure_ascii=False
        )
    )
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], Path(sys.argv[2])))
