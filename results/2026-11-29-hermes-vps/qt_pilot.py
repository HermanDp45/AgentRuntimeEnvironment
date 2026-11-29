"""Одна задача B1.1 через настоящий Qt-клиент и уже открытый SSH-туннель."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from PySide6.QtWidgets import QApplication

from baf.runner import TASKS, run_checker
from client.gui import ChatWindow
from tests.ui.test_chat import connect, send, wait


def main():
    host, control = os.environ["ARE_BAF_HOST"], os.environ["ARE_BAF_CONTROL"]
    token = subprocess.check_output(
        [
            "ssh",
            "-S",
            control,
            "-o",
            "BatchMode=yes",
            "--",
            host,
            "cat /opt/are-checkpoint/client-token",
        ],
        text=True,
    ).strip()
    app = QApplication([])
    task_dir = TASKS["B1.1"]
    task = yaml.safe_load((task_dir / "task.yaml").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(task_dir / "fixture", root, dirs_exist_ok=True)
        answer = root / task["answer_file"]
        window = ChatWindow(os.environ["HARNESS_TEST_URL"], token, "deepseek")
        window.ssh_host, window.ssh_control = host, control
        window.set_folder(tmp)
        window.show()
        try:
            connect(app, window)
            send(window, "\n".join(task["messages"]))
            wait(app, window.approval.isVisible, timeout=180)
            assert window.operation.text() == "Запись файла: answer.txt"
            assert not answer.exists() and "8137" in window.preview.toPlainText()
            run_id = window.run_id
            window.allow.click()
            wait(app, window.send_button.isEnabled, timeout=180)
            response = window.client.get(f"/v0/runs/{run_id}")
            response.raise_for_status()
            result = response.json()["result"]
            status = window.status.text()
            reasoning = window.thinking_toggle.isVisible()
        finally:
            window.close()
            wait(app, lambda: not window.isVisible() and not window.jobs and not window.stream, 45)
        verdict = run_checker(task_dir / "check.py", tmp)
        print(
            json.dumps(
                dict(
                    verdict,
                    task=task["id"],
                    run_status=result["status"],
                    error=result.get("error"),
                    ui_status=status,
                    thinking_available=reasoning,
                ),
                ensure_ascii=False,
            )
        )
        return int(not (verdict["pass"] and result["status"] == "ok"))


if __name__ == "__main__":
    raise SystemExit(main())
