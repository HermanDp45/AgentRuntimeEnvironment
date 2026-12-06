"""Снимки окна чата для проверки ленты ответа агента: тёмная и светлая тема.

Запуск из корня репозитория — без модели, Docker и экрана:

    QT_QPA_PLATFORM=offscreen uv run --frozen --offline --group gui \
        python results/2026-12-07-chat-ui/shots.py

Сервер заменён управляемым транспортом из tests/ui/test_chat.py,
события модели и инструментов отправляет сценарий ниже.
"""

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx2  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from client import api  # noqa: E402
from client.gui import ChatWindow  # noqa: E402

spec = importlib.util.spec_from_file_location("test_chat", ROOT / "tests/ui/test_chat.py")
chat_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chat_tests)
app = QApplication.instance() or QApplication([])

ANSWER = """Готово: заменил `original` на **changed** в `note.txt`.

| Файл | Было | Стало |
|---|---|---|
| note.txt | original | changed |

### Что сделано

1. Прочитал файл и сверил SHA-256.
2. Записал новый текст через `write_file`.

```bash
cat note.txt
```

> Проверка: `sha256sum` совпадает с ожидаемым.

Подробнее — в [документации](https://example.invalid/docs).
"""


class Quiet(chat_tests.Server):
    """Сервер без готового сценария: события отправляет только сценарий снимков."""

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/v0/tasks":
            self.requests.append((request.method, path, body))
            self.messages.append(body["message"])
            self.sequence = 0
            return httpx2.Response(202, json={})
        if path == "/v0/approvals":
            self.requests.append((request.method, path, body))
            if body["approved"]:
                self.emit(
                    "tool",
                    {
                        "phase": "executed",
                        "operation_id": body["operation_id"],
                        "kind": "WriteFile",
                        "path": "note.txt",
                        "duration_s": 0.38,
                        "status": "ok",
                    },
                )
            return httpx2.Response(202, json={})
        return super().handle(request)


def capture(scheme):
    server = Quiet()

    def connect(url, token):
        return httpx2.Client(
            base_url=url,
            headers={"Authorization": "Bearer " + token},
            transport=httpx2.MockTransport(server.handle),
        )

    api.connect = connect
    window = ChatWindow(token="test-client-token")
    window.show()
    chat_tests.connect(app, window)
    window.set_theme(scheme)
    theme = scheme.name.lower()

    def shot(name):
        QTest.qWait(60)
        assert window.grab().save(str(Path(__file__).with_name(f"{theme}-{name}.png")))

    def delta(call, channel, text):
        server.emit("model_delta", {"model_call": call, "channel": channel, "text": text})
        piece = text.strip()[-12:]
        chat_tests.wait(app, lambda: piece in window.chat.toPlainText())

    def reply_done(call, seconds):
        server.emit("status", {"phase": "model_reply", "model_call": call, "duration_s": seconds})

    chat_tests.send(window, "Замени original на changed в note.txt")
    chat_tests.wait(app, lambda: server.resumes)
    delta(1, "reasoning_content", "Пользователь просит заменить текст. ")
    delta(
        1,
        "reasoning_content",
        "Сначала прочитаю note.txt, чтобы узнать SHA-256, потом подготовлю запись.",
    )
    if scheme == Qt.ColorScheme.Dark:
        shot("thinking")
    reply_done(1, 3.2)
    server.emit(
        "tool",
        {"phase": "requested", "operation_id": "r1", "kind": "ReadFile", "path": "note.txt"},
    )
    server.emit(
        "tool",
        {
            "phase": "executed",
            "operation_id": "r1",
            "kind": "ReadFile",
            "path": "note.txt",
            "duration_s": 0.42,
            "status": "ok",
        },
    )
    delta(2, "reasoning_content", "Файл прочитан. Готовлю запись с ожидаемым хешем.")
    reply_done(2, 5.1)
    server.emit(
        "tool",
        {"phase": "requested", "operation_id": "w1", "kind": "WriteFile", "path": "note.txt"},
    )
    server.emit(
        "tool",
        {
            "phase": "executed",
            "operation_id": "r2",
            "kind": "ReadFile",
            "path": "note.txt",
            "duration_s": 0.05,
            "status": "ok",
        },
    )
    server.emit(
        "approval_required",
        {
            "operation_id": "w1",
            "operation": {"kind": "WriteFile", "path": "note.txt"},
            "diff": "--- note.txt\n+++ note.txt\n-original\n+changed",
        },
    )
    chat_tests.wait(app, window.approval.isVisible)
    QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
    chat_tests.wait(app, lambda: window.pending is None and not window.approval.isVisible())
    delta(3, "reasoning_content", "Запись выполнена, можно отвечать.")
    reply_done(3, 1.4)
    head, tail = ANSWER[:60], ANSWER[60:]
    server.emit("model_delta", {"model_call": 3, "channel": "content", "text": head})
    chat_tests.wait(app, lambda: "Готово" in window.chat.toPlainText())
    chat_tests.wait(app, lambda: window.chat.toPlainText().endswith("▍"))
    if scheme == Qt.ColorScheme.Dark:
        shot("streaming")
    server.emit("model_delta", {"model_call": 3, "channel": "content", "text": tail})
    server.emit("message", {"text": ANSWER})
    server.finish()
    chat_tests.wait(app, window.send_button.isEnabled)
    shot("answer")
    window.close()
    chat_tests.wait(app, lambda: not window.isVisible() and not window.jobs and not window.stream)


def main():
    with tempfile.TemporaryDirectory() as history:
        os.environ["ARE_HISTORY_DIR"] = history
        for scheme in (Qt.ColorScheme.Dark, Qt.ColorScheme.Light):
            capture(scheme)


if __name__ == "__main__":
    main()
