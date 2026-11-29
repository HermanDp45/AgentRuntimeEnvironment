"""Проверка закрытия на изолированном VPS с лимитом в четыре сессии."""

import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx2
from PySide6.QtWidgets import QApplication

from baf.runner import TASKS, run_task
from client import api
from client.gui import ChatWindow


def wait(app, ready):
    deadline = time.monotonic() + 40
    while not ready():
        if time.monotonic() >= deadline:
            raise TimeoutError("Qt не завершил операцию")
        app.processEvents()
        time.sleep(0.005)


def main(mode):
    url, token = os.environ["HARNESS_TEST_URL"], os.environ["CLIENT_TOKEN"]
    host, control = os.environ["ARE_BAF_HOST"], os.environ["ARE_BAF_CONTROL"]
    ssh = ["ssh", "-S", control, "-o", "BatchMode=yes", host]
    app = QApplication([]) if mode == "ui" else None

    def containers():
        lines = subprocess.check_output(
            [*ssh, 'docker ps -a --filter label=are.owner=are-hermes-batch --format "{{.Names}}"'],
            text=True,
        ).splitlines()
        return sorted(lines)

    with api.connect(url, token) as admin, ExitStack() as cleanup:

        def reserve(sid):
            api.post(admin, "/v0/sessions", "session.fixture", session_id=sid, files={})

        for _ in range(3):
            sid = str(uuid4())
            cleanup.callback(api.close_session, admin, sid)
            reserve(sid)

        # Через SSH момент истечения keep-alive зависит от фактической задержки сети.
        def trial(gap):
            candidate = str(uuid4())
            record = {"client": mode, "idle_seconds": gap, "attempts": []}
            send = httpx2.Client.send
            first_client = None

            def observe(client, request, **kwargs):
                nonlocal first_client
                if request.url.path != "/v0/close":
                    return send(client, request, **kwargs)
                target = json.loads(request.content)["session_id"]
                if first_client is None:
                    first_client = client
                    cleanup.callback(api.close_session, admin, target)
                    record["target"] = target
                    record["before"] = containers()
                    assert len(record["before"]) == 4
                    assert any(name.endswith(target.replace("-", "")) for name in record["before"])
                    cleanup.callback(api.close_session, admin, candidate)
                    try:
                        reserve(candidate)
                    except httpx2.HTTPStatusError as exc:
                        record["full"] = [
                            exc.response.status_code,
                            exc.response.json()["error"]["code"],
                        ]
                    assert record.get("full") == [409, "session_limit"]
                    client.get("/health").raise_for_status()
                    time.sleep(gap)
                attempt = {"same_client": client is first_client, "session_id": target}
                record["attempts"].append(attempt)
                try:
                    response = send(client, request, **kwargs)
                except httpx2.TransportError as exc:
                    attempt["error"] = type(exc).__name__
                    raise
                attempt["response"] = response.json()
                return response

            with patch.object(httpx2.Client, "send", observe):
                if mode == "ui":
                    with tempfile.TemporaryDirectory() as folder:
                        window = ChatWindow(url, token)
                        window.folder = Path(folder)
                        window.ssh_host, window.ssh_control = host, control
                        window.show()
                        window.connect_chat()
                        wait(app, window.send_button.isEnabled)
                        window.close()
                        wait(app, lambda: not window.isVisible() and not window.jobs)
                else:
                    with api.connect(url, token) as client:
                        row = run_task(
                            client,
                            TASKS["B2.4"],
                            mount=True,
                            ssh_host=host,
                            ssh_control=control,
                            model="deepseek",
                        )
                    record["task_outcome"] = row["outcome"]
                    assert row["outcome"] != "cleanup_error"

            record["after_close"] = containers()
            assert len(record["after_close"]) == 3
            assert not any(
                n.endswith(record["target"].replace("-", "")) for n in record["after_close"]
            )
            reserve(candidate)
            record["replacement"] = candidate
            record["after_replacement"] = containers()
            assert len(record["after_replacement"]) == 4
            assert any(n.endswith(candidate.replace("-", "")) for n in record["after_replacement"])
            api.close_session(admin, candidate)
            print(json.dumps(record), flush=True)
            if len(record["attempts"]) == 2:
                first, second = record["attempts"]
                assert first["error"] == "RemoteProtocolError" and not second["same_client"]
                assert (
                    first["session_id"] == second["session_id"] == second["response"]["session_id"]
                )
                assert second["response"]["type"] == "released"
                return True
            return False

        for gap in (4.965, 4.975, 4.95, 4.98, 4.94, 4.96):
            if trial(gap):
                return
        raise RuntimeError("Обе стороны успели закрыть соединение без гонки во всех попытках")


if __name__ == "__main__":
    main(sys.argv[1])
