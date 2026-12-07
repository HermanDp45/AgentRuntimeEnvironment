"""Настоящие Qt-виджеты против управляемого HTTP/SSE-транспорта без модели."""

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

import httpx2
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6", reason="Install GUI dependencies: make setup-gui")
from PySide6.QtCore import Qt, QUrl  # noqa: E402
from PySide6.QtGui import QTextCursor, QTextDocument  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402

from client import api  # noqa: E402
from client.appearance import DARK, LIGHT  # noqa: E402
from client.gui import ChatWindow  # noqa: E402


class EventStream(httpx2.SyncByteStream):
    def __init__(self, server):
        self.server = server

    def __iter__(self):
        while True:
            with self.server.condition:
                self.server.condition.wait_for(lambda: self.server.queue, timeout=0.05)
                event = self.server.queue.popleft() if self.server.queue else None
            if event is None:
                yield b": keepalive\n\n"
            else:
                yield ("data: " + json.dumps(event) + "\n\n").encode()
                if event["type"] == "run.result":
                    return


class Server:
    def __init__(self):
        self.condition = threading.Condition()
        self.queue = deque()
        self.requests = []
        self.sequence = 0
        self.files = {"note.txt": {"content": "original", "sha256": "fixture"}}
        self.closed = False
        self.messages = []
        self.interrupt_once = False
        self.resumes = []

    def emit(self, kind, data):
        self.sequence += 1
        event = {"type": "run.event", "sequence": self.sequence, "event": kind, "data": data}
        with self.condition:
            self.queue.append(event)
            self.condition.notify_all()

    def finish(self, status="ok"):
        self.sequence += 1
        with self.condition:
            self.queue.append(
                {
                    "type": "run.result",
                    "sequence": self.sequence,
                    "result": {"status": status, "value": {}},
                }
            )
            self.condition.notify_all()

    def handle(self, request):
        assert request.headers["Authorization"] == "Bearer test-client-token"
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, path, body))
        if path.endswith("/events"):
            self.resumes.append(int(request.url.params["after"]))
            if self.interrupt_once:
                self.interrupt_once = False
                return httpx2.Response(
                    200,
                    text='data: {"type":"run.event","sequence":1,'
                    '"event":"message","data":{"text":"Первый ответ"}}\n\n',
                )
            return httpx2.Response(200, stream=EventStream(self))
        if path == "/v0/tasks":
            self.messages.append(body["message"])
            self.sequence = 0
            if body["message"] == "history":
                self.emit("message", {"text": " | ".join(self.messages)})
                self.finish()
            elif body["message"] == "quiet":
                pass  # сервер молчит: в ленте видна только заглушка ответа
            elif body["message"] == "reconnect":
                self.interrupt_once = True
                self.sequence = 1
                self.finish()
            elif body["message"] == "tools":
                # Порядок событий харнеса: чтение для diff идёт без события requested.
                self.emit(
                    "status",
                    {
                        "phase": "model_reply",
                        "model_call": 1,
                        "duration_s": 0.1,
                        "model": "scripted-model",
                    },
                )
                self.emit(
                    "tool",
                    {
                        "phase": "requested",
                        "operation_id": "r1",
                        "kind": "ReadFile",
                        "path": "note.txt",
                    },
                )
                self.emit(
                    "tool",
                    {
                        "phase": "executed",
                        "operation_id": "r1",
                        "kind": "ReadFile",
                        "path": "note.txt",
                        "duration_s": 0.1,
                        "status": "ok",
                    },
                )
                self.emit(
                    "tool",
                    {
                        "phase": "requested",
                        "operation_id": "w1",
                        "kind": "WriteFile",
                        "path": "note.txt",
                    },
                )
                self.emit(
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
                self.emit(
                    "approval_required",
                    {
                        "operation_id": "w1",
                        "operation": {"kind": "WriteFile", "path": "note.txt"},
                        "diff": "--- note.txt\n+++ note.txt\n-original\n+changed",
                    },
                )
            elif body["message"] == "legacy":
                # Сервер прежней сборки: в событиях инструмента нет пути к файлу.
                self.emit(
                    "tool",
                    {"phase": "requested", "operation_id": "r1", "kind": "ReadFile"},
                )
                for identifier in ("r1", "r2"):
                    self.emit(
                        "tool",
                        {
                            "phase": "executed",
                            "operation_id": identifier,
                            "kind": "ReadFile",
                            "duration_s": 0.1,
                            "status": "ok",
                        },
                    )
                self.emit(
                    "approval_required",
                    {
                        "operation_id": "op1",
                        "operation": {"kind": "WriteFile", "path": "note.txt"},
                        "diff": "--- note.txt\n+++ note.txt\n-original\n+changed",
                    },
                )
            else:
                self.emit("status", {"phase": "model_reply", "model_call": 1, "duration_s": 0.1})
                self.emit(
                    "approval_required",
                    {
                        "operation_id": "op1",
                        "operation": {"kind": "WriteFile", "path": "note.txt"},
                        "diff": "--- note.txt\n+++ note.txt\n-original\n+changed",
                    },
                )
            return httpx2.Response(202, json={})
        if path == "/v0/approvals":
            if body["approved"]:
                self.files["note.txt"]["content"] = "changed"
            if body["operation_id"] == "w1" and body["approved"]:
                self.emit(
                    "tool",
                    {
                        "phase": "executed",
                        "operation_id": "w1",
                        "kind": "WriteFile",
                        "path": "note.txt",
                        "duration_s": 0.2,
                        "status": "ok",
                    },
                )
                self.emit(
                    "tool", {"phase": "requested", "operation_id": "c1", "kind": "RunCommand"}
                )
                self.emit(
                    "approval_required",
                    {
                        "operation_id": "c1",
                        "operation": {"kind": "RunCommand", "command": "cat note.txt"},
                    },
                )
                return httpx2.Response(202, json={})
            if body["operation_id"] == "c1" and body["approved"]:
                self.emit("tool", {"phase": "stdout", "operation_id": "c1", "text": "changed"})
                self.emit(
                    "tool",
                    {
                        "phase": "executed",
                        "operation_id": "c1",
                        "kind": "RunCommand",
                        "duration_s": 0.3,
                        "status": "ok",
                        "exit_code": 0,
                    },
                )
            self.emit("message", {"text": "Готово"})
            self.finish()
        if path == "/v0/cancel":
            self.finish("cancelled")
            return httpx2.Response(
                200, json={"state": "finished", "result": {"status": "cancelled"}}
            )
        if path == "/v0/close":
            self.closed = True
            self.finish("cancelled")
            return httpx2.Response(200, json={**body, "type": "released"})
        if path.endswith("/files"):
            return httpx2.Response(200, json={"files": self.files})
        return httpx2.Response(200, json={})


@pytest.fixture(scope="session")
def qt_app():
    return QApplication.instance() or QApplication([])


def wait(qt_app, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qt_app.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    assert predicate(), "GUI did not reach expected state"


@pytest.fixture
def chat(qt_app, monkeypatch):
    server = Server()
    monkeypatch.setattr(
        api,
        "connect",
        lambda url, token: httpx2.Client(
            base_url=url,
            headers={"Authorization": "Bearer " + token},
            transport=httpx2.MockTransport(lambda request: server.handle(request)),
        ),
    )
    window = ChatWindow(token="test-client-token")
    window.show()
    yield window, server
    window.close()
    wait(qt_app, lambda: not window.isVisible() and not window.jobs and not window.stream)
    assert server.closed or window.client is None


def connect(qt_app, window):
    QTest.mouseClick(window.connect_button, Qt.MouseButton.LeftButton)
    wait(qt_app, window.send_button.isEnabled, timeout=40 if window.ssh_host else 5)


def send(window, message):
    window.message.setPlainText(message)
    QTest.mouseClick(window.send_button, Qt.MouseButton.LeftButton)


def lines(window):
    return window.chat.toPlainText().splitlines()


def click_text(window, text):
    # Клик в середину текста: рамка выделения — 1 px у правого края, на Linux клик по нему
    # попадает мимо ссылки.
    window.chat.verticalScrollBar().setValue(0)
    end = window.chat.document().find(text)
    assert not end.isNull(), f"{text!r} нет в ленте"
    start = QTextCursor(end)
    start.setPosition(end.anchor())
    end.setPosition(end.position())
    rect = window.chat.cursorRect(start) | window.chat.cursorRect(end)
    QTest.mouseClick(
        window.chat.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        rect.center(),
    )


@pytest.mark.parametrize("approved", [True, False])
def test_preview_approval_history_and_cleanup(qt_app, chat, approved):
    window, server = chat
    if not approved:
        window.resize(window.minimumSize())
    connect(qt_app, window)
    assert window.file_content.toPlainText() == "original"
    send(window, "edit")
    wait(qt_app, window.approval.isVisible)
    assert window.preview.geometry().bottom() < window.deny.geometry().top()
    assert window.approval.rect().contains(window.deny.geometry())
    assert "-original" in window.preview.toPlainText()
    assert server.files["note.txt"]["content"] == "original"
    assert not window.send_button.isEnabled()
    assert "Ответ модели" in window.activity.toPlainText()
    QTest.mouseClick(window.allow if approved else window.deny, Qt.MouseButton.LeftButton)
    wait(qt_app, window.send_button.isEnabled)
    assert window.chat.toPlainText().count("Готово") == 1
    assert window.file_content.toPlainText() == ("changed" if approved else "original")
    assert ("Разрешено" if approved else "Отклонено") in window.activity.toPlainText()
    assert sum(path == "/v0/approvals" for _, path, _ in server.requests) == 1
    session = window.session
    send(window, "history")
    wait(qt_app, window.send_button.isEnabled)
    assert window.session == session and "edit | history" in window.chat.toPlainText()


def saved_events(window):
    path = Path(window.history.directory) / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_activity_log_names_files_and_commands_and_keeps_history(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "tools")
    wait(qt_app, window.approval.isVisible)
    QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
    wait(qt_app, lambda: window.pending == "c1")
    QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
    wait(qt_app, window.send_button.isEnabled)
    assert window.activity.toPlainText().split("\n", 1)[1].splitlines() == [
        "Ответ модели #1 · scripted-model · 0.10 с",
        "Чтение файла: note.txt",
        "Результат: ok · 0.10 с",
        "Запись файла: note.txt",
        "Чтение файла: note.txt · для diff · ok · 0.05 с",
        "Запись файла: note.txt — ждёт разрешения",
        "Разрешено",
        "Результат: ok · 0.20 с",
        "Команда: cat note.txt — ждёт разрешения",
        "Разрешено",
        "changed",
        "Результат: ok · 0.30 с · exit 0",
    ]
    saved = (Path(window.history.directory) / "chat.md").read_text(encoding="utf-8")
    events = saved_events(window)
    assert "```diff\n--- note.txt\n+++ note.txt\n-original\n+changed\n```" in saved
    assert "Команда: cat note.txt — ждёт разрешения" in saved and "Разрешено" in saved
    kept = [event for event in events if event["type"] in ("user", "assistant", "result")]
    assert [(event["type"], event.get("text")) for event in kept] == [
        ("user", "tools"),
        ("assistant", "Готово"),
        ("result", None),
    ]
    decisions = [event["approved"] for event in events if event["type"] == "decision"]
    assert decisions == [True, True]
    assert "test-client-token" not in saved + json.dumps(events)
    # Те же действия — строками в ответе агента; вывод команды остаётся в журнале.
    assert lines(window) == [
        "Вы",
        "tools",
        "Агент",
        "Чтение файла: note.txt",
        "Результат: ok · 0.10 с",
        "Запись файла: note.txt",
        "Чтение файла: note.txt · для diff · ok · 0.05 с",
        "Запись файла: note.txt — ждёт разрешения",
        "Разрешено",
        "Результат: ok · 0.20 с",
        "Команда: cat note.txt — ждёт разрешения",
        "Разрешено",
        "Результат: ok · 0.30 с · exit 0",
        "Готово",
    ]


def test_server_without_file_paths_keeps_plain_tool_lines(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "legacy")
    wait(qt_app, window.approval.isVisible)
    assert window.activity.toPlainText().splitlines()[1:] == [
        "Чтение файла",
        "Результат: ok · 0.10 с",
        "Результат: ok · 0.10 с",
        "Запись файла: note.txt — ждёт разрешения",
    ]


def test_history_is_exported_by_the_button_and_saved_on_close(qt_app, chat, tmp_path, monkeypatch):
    window, server = chat
    connect(qt_app, window)
    target = tmp_path / "export" / "chat.md"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args: (str(target), "Markdown (*.md)")
    )
    QTest.mouseClick(window.save_history_button, Qt.MouseButton.LeftButton)
    assert "Не удалось сохранить историю" in window.status.text()
    target.parent.mkdir()
    send(window, "history")
    wait(qt_app, window.send_button.isEnabled)
    QTest.mouseClick(window.save_history_button, Qt.MouseButton.LeftButton)
    exported = target.read_text(encoding="utf-8")
    assert "- Сервер: http://127.0.0.1:8080\n" in exported and "## Вы — " in exported
    assert "history" in exported and "test-client-token" not in exported
    window.close()
    wait(qt_app, lambda: not window.isVisible())
    saved = Path(window.history.directory) / "chat.md"
    assert saved.read_text(encoding="utf-8") == exported


def test_cancel_waiting_and_close_active(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "edit")
    wait(qt_app, window.approval.isVisible)
    QTest.mouseClick(window.cancel_button, Qt.MouseButton.LeftButton)
    wait(qt_app, window.send_button.isEnabled)
    assert "отменена" in window.status.text()
    assert "Задача отменена" in lines(window)
    assert server.files["note.txt"]["content"] == "original"
    send(window, "edit")
    wait(qt_app, window.approval.isVisible)
    window.close()
    wait(qt_app, lambda: not window.isVisible())
    assert server.closed and not window.jobs and not window.stream


def test_stream_reconnect_resumes_without_reposting(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "reconnect")
    wait(qt_app, window.send_button.isEnabled)
    assert server.resumes == [0, 1]
    assert window.chat.toPlainText().count("Первый ответ") == 1
    assert sum(path == "/v0/tasks" for _, path, _ in server.requests) == 1


def test_model_selection_is_bound_to_chat(qt_app, chat):
    window, server = chat
    window.model_picker.setCurrentIndex(window.model_picker.findData("qwen"))
    connect(qt_app, window)
    assert server.requests[0][2]["model_profile"] == "qwen"
    assert not window.model_picker.isEnabled()


def test_http_error_does_not_display_token(qt_app, chat, monkeypatch):
    window, server = chat
    original = server.handle
    monkeypatch.setattr(
        server,
        "handle",
        lambda request: (
            original(request)
            if request.url.path == "/v0/close"
            else httpx2.Response(
                401,
                json={"detail": "test-client-token"},
                request=request,
            )
        ),
    )
    QTest.mouseClick(window.connect_button, Qt.MouseButton.LeftButton)
    wait(qt_app, lambda: "отклонил" in window.status.text())
    assert "test-client-token" not in window.status.text() + window.activity.toPlainText()
    assert not window.send_button.isEnabled()
    assert window.client is None and window.connect_button.isEnabled()
    monkeypatch.setattr(server, "handle", original)
    connect(qt_app, window)


def test_close_failure_keeps_window_until_retry(qt_app, chat, monkeypatch):
    window, server = chat
    connect(qt_app, window)
    original = server.handle
    failed = False

    def handle(request):
        nonlocal failed
        if request.url.path == "/v0/close" and not failed:
            failed = True
            return httpx2.Response(503)
        return original(request)

    monkeypatch.setattr(server, "handle", handle)
    window.close()
    wait(qt_app, lambda: "не подтверждено" in window.status.text())
    assert window.isVisible() and not server.closed
    window.close()
    wait(qt_app, lambda: not window.isVisible())
    assert server.closed


def test_lost_close_response_closes_window_with_one_click(qt_app, chat, monkeypatch):
    window, server = chat
    connect(qt_app, window)
    original = server.handle

    def lose_reply(request):
        result = original(request)
        if request.url.path == "/v0/close":
            raise httpx2.ReadTimeout("lost reply", request=request)
        return result

    fresh = httpx2.Client(transport=httpx2.MockTransport(original))
    monkeypatch.setattr(server, "handle", lose_reply)
    monkeypatch.setattr(httpx2, "Client", lambda **kwargs: fresh)
    window.close()
    wait(qt_app, lambda: not window.isVisible())
    closes = [body["session_id"] for _, path, body in server.requests if path == "/v0/close"]
    assert closes == [window.session, window.session]
    assert fresh.is_closed


def test_lost_task_response_observes_same_run(qt_app, chat, monkeypatch):
    window, server = chat
    connect(qt_app, window)
    original = server.handle

    def handle(request):
        response = original(request)
        if request.url.path == "/v0/tasks":
            raise httpx2.ReadTimeout("lost response", request=request)
        return response

    monkeypatch.setattr(server, "handle", handle)
    send(window, "edit")
    wait(qt_app, window.approval.isVisible)
    assert sum(path == "/v0/tasks" for _, path, _ in server.requests) == 1
    assert server.files["note.txt"]["content"] == "original"
    QTest.mouseClick(window.deny, Qt.MouseButton.LeftButton)
    wait(qt_app, window.send_button.isEnabled)


@pytest.mark.docker
@pytest.mark.skipif(not os.getenv("HARNESS_TEST_URL"), reason="Use make up-test")
def test_gui_over_http_with_real_sandbox(qt_app):
    window = ChatWindow(os.environ["HARNESS_TEST_URL"], "fixture-client-token")
    window.show()
    try:
        connect(qt_app, window)
        send(window, "test:edit")
        wait(qt_app, window.approval.isVisible, timeout=20)
        assert "-original" in window.preview.toPlainText()
        assert window.file_content.toPlainText() == "original"
        first_operation = window.pending
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, lambda: window.pending and window.pending != first_operation, timeout=20)
        assert "exit 1" in window.preview.toPlainText()
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, window.send_button.isEnabled, timeout=20)
        assert window.file_content.toPlainText() == "changed"
        assert "кодом 1" in window.chat.toPlainText()
        journal = window.activity.toPlainText()
        assert "output" in journal
        # Путь к файлу и текст команды доходят от настоящего харнеса до журнала.
        for line in (
            "Чтение файла: note.txt",
            "Чтение файла: note.txt · для diff · ok",
            "Запись файла: note.txt — ждёт разрешения",
            "Команда: echo output; echo failure >&2; exit 1 — ждёт разрешения",
            "Разрешено",
        ):
            assert line in journal
        saved = Path(window.history.directory, "chat.md").read_text(encoding="utf-8")
        assert "```diff" in saved and "+changed" in saved
        output = os.getenv("GUI_SCREENSHOT")
        if output:
            assert window.grab().save(output)
    finally:
        window.close()
        wait(
            qt_app,
            lambda: not window.isVisible() and not window.jobs and not window.stream,
            timeout=25,
        )


@pytest.mark.docker
@pytest.mark.skipif(not os.getenv("HARNESS_TEST_URL"), reason="Use make up-test")
def test_selected_folder_is_live_and_changes_stay_after_close(qt_app, tmp_path, monkeypatch):
    note = tmp_path / "note.txt"
    note.write_text("original")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("private")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    window = ChatWindow(os.environ["HARNESS_TEST_URL"], "fixture-client-token")
    window.ssh_host = os.getenv("ARE_TEST_SSH_HOST")
    window.ssh_control = os.getenv("ARE_TEST_SSH_CONTROL")
    window.show()
    try:
        QTest.mouseClick(window.folder_button, Qt.MouseButton.LeftButton)
        assert window.folder_path.text() == str(tmp_path)
        connect(qt_app, window)
        assert window.file_content.toPlainText() == "original"
        assert ".git/config" not in window.last_files
        send(window, "test:edit")
        wait(qt_app, window.approval.isVisible, timeout=20)
        assert note.read_text() == "original"
        operation = window.pending
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, lambda: window.pending and window.pending != operation, timeout=20)
        assert note.read_text() == "changed"
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, window.send_button.isEnabled, timeout=20)
        assert window.file_content.toPlainText() == "changed"
        note.write_text("edited-on-client")
        QTest.mouseClick(window.refresh_files, Qt.MouseButton.LeftButton)
        wait(qt_app, lambda: window.file_content.toPlainText() == "edited-on-client")
        wait(qt_app, window.send_button.isEnabled)
        send(window, "test:deny")
        wait(qt_app, window.approval.isVisible, timeout=20)
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, window.send_button.isEnabled, timeout=20)
        assert not (tmp_path / "forbidden.txt").exists()
    finally:
        window.close()
        wait(
            qt_app,
            lambda: not window.isVisible() and not window.jobs and not window.stream,
            timeout=25,
        )
    assert note.read_text() == "edited-on-client"
    assert (tmp_path / ".git" / "config").read_text() == "private"


@pytest.mark.docker
@pytest.mark.skipif(not os.getenv("HARNESS_TEST_URL"), reason="Use make up-test")
def test_mounted_file_list_tracks_new_and_renamed_files(qt_app, tmp_path):
    subdir = tmp_path / "sub"
    subdir.mkdir()
    window = ChatWindow(os.environ["HARNESS_TEST_URL"], "fixture-client-token")
    window.ssh_host = os.getenv("ARE_TEST_SSH_HOST")
    window.ssh_control = os.getenv("ARE_TEST_SSH_CONTROL")
    window.set_folder(str(tmp_path))
    window.show()
    try:
        connect(qt_app, window)
        wait(qt_app, lambda: not window.jobs)
        assert window.file_list.count() == 0
        send(window, "test:create")
        wait(qt_app, window.approval.isVisible, timeout=20)
        QTest.mouseClick(window.allow, Qt.MouseButton.LeftButton)
        wait(qt_app, window.send_button.isEnabled, timeout=20)
        assert (tmp_path / "note.txt").read_text() == "created"
        assert window.file_list.item(0).text() == "note.txt"
        assert window.file_content.toPlainText() == "created"

        (tmp_path / "note.txt").rename(subdir / "renamed.txt")
        QTest.mouseClick(window.refresh_files, Qt.MouseButton.LeftButton)
        wait(qt_app, window.send_button.isEnabled, timeout=20)
        assert set(window.last_files) == {"sub/renamed.txt"}
    finally:
        window.close()
        wait(qt_app, lambda: not window.isVisible() and not window.jobs and not window.stream)


def test_live_answer_keeps_reasoning_and_steps_in_the_transcript(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "quiet")
    # Заглушка ответа появляется сразу после отправки; индикатор под ней бежит.
    wait(qt_app, lambda: lines(window) == ["Вы", "quiet", "Агент", "●"])
    wait(qt_app, lambda: server.resumes)
    wait(qt_app, lambda: lines(window)[-1] == "● ●")
    server.emit(
        "model_delta", {"model_call": 1, "channel": "reasoning_content", "text": "Проверяю"}
    )
    wait(qt_app, lambda: lines(window)[-2:] == ["▾ Размышления", "Проверяю"])
    server.emit(
        "status", {"phase": "model_reply", "model_call": 1, "duration_s": 0.1, "model": "m"}
    )
    server.emit(
        "tool", {"phase": "requested", "operation_id": "r1", "kind": "ReadFile", "path": "note.txt"}
    )
    server.emit(
        "tool",
        {
            "phase": "executed",
            "operation_id": "r1",
            "kind": "ReadFile",
            "path": "note.txt",
            "duration_s": 0.1,
            "status": "ok",
        },
    )
    wait(qt_app, lambda: lines(window)[3:5] == ["▸ Размышления", "Чтение файла: note.txt"])
    # Конец вызова модели сворачивает рассуждение; клик по строке раскрывает его снова.
    assert "Проверяю" not in window.chat.toPlainText()
    click_text(window, "Размышления")
    assert lines(window)[3:5] == ["▾ Размышления", "Проверяю"]
    click_text(window, "Размышления")
    assert "Проверяю" not in window.chat.toPlainText()
    server.emit("model_delta", {"model_call": 2, "channel": "content", "text": "Первые "})
    wait(qt_app, lambda: window.chat.toPlainText().endswith("▍"))
    server.emit("model_delta", {"model_call": 2, "channel": "content", "text": "слова"})
    server.emit("message", {"text": "Первые слова"})
    server.finish()
    wait(qt_app, window.send_button.isEnabled)
    # Итог: каретка и точки ушли, рассуждение осталось свёрнутым.
    assert lines(window) == [
        "Вы",
        "quiet",
        "Агент",
        "▸ Размышления",
        "Чтение файла: note.txt",
        "Результат: ok · 0.10 с",
        "Первые слова",
    ]
    events = saved_events(window)
    answers = [event["text"] for event in events if event["type"] == "assistant"]
    thoughts = [event["text"] for event in events if event["type"] == "reasoning"]
    assert answers == ["Первые слова"] and thoughts == ["Проверяю"]
    saved = Path(window.history.directory) / "chat.md"
    assert "Первые слова" in saved.read_text(encoding="utf-8")
    assert "Проверяю" not in saved.read_text(encoding="utf-8")


def test_answer_is_markdown_and_user_text_stays_plain(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    question = "что значит **жирный** и | черта?"
    send(window, question)
    wait(qt_app, window.approval.isVisible)
    image = "data:image/png;base64,AAAA"
    answer = (
        f"**Готово**: [ссылка](http://example.invalid/x) ![x]({image})\n\n"
        "## Сводка\n\n| Файл | Было |\n|---|---|\n| note.txt | original |"
    )
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": answer[:30]})
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": answer[30:]})
    server.emit("message", {"text": answer})
    server.finish()
    wait(qt_app, window.send_button.isEnabled)
    html, text = window.chat.toHtml(), window.chat.toPlainText()
    # Таблица и выделение нарисованы, фрагменты не задвоились, ссылка читаема в тёмной теме.
    assert html.count("<table") == 1 and "| Файл |" not in text
    assert '<span style=" font-weight:700;">Готово</span>' in html
    assert "note.txt" in lines(window) and "original" in lines(window)
    assert f"color:{window.colors['accent'].lower()};" in html and "#0000ff" not in html
    # Текст пользователя не переформатируется.
    assert question in lines(window)
    # Картинка из ответа не показывается и не загружается, клик по ссылке ничего не открывает.
    assert "￼" not in text and "<img" not in html
    url = QUrl(image)
    assert window.chat.document().resource(QTextDocument.ResourceType.ImageResource, url) is None
    click_text(window, "ссылка")
    assert window.chat.source().isEmpty() and window.chat.toHtml() == html


def formula_names(markup):
    return re.findall(r'<img src="(formula:[0-9a-f]+)"', markup)


def formula_alignments(window):
    """Выравнивание абзацев, в которых стоят картинки-формулы."""
    alignments, block = [], window.chat.document().firstBlock()
    while block.isValid():
        for it in block:
            fmt = it.fragment().charFormat()
            if fmt.isImageFormat() and fmt.toImageFormat().name().startswith("formula:"):
                alignments.append(block.blockFormat().alignment())
        block = block.next()
    return alignments


def test_answer_formulas_are_pictures_that_follow_theme_and_width(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "quiet")
    wait(qt_app, lambda: server.resumes)
    head = "Пусть \\(R_i\\) — расстояние, а `\\(x\\)` — код.\n\n$$\n\\frac{a}{b} \\le 1\n"
    tail = (
        "$$\n\nНе вышло: \\(A = \\begin{pmatrix} a \\end{pmatrix}\\).\n\n"
        "| Ячейка |\n|---|\n| \\(x^2\\) |\n"
    )
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": head})
    # Пока закрывающего разделителя нет, формула остаётся текстом.
    wait(qt_app, lambda: "\\frac" in window.chat.toPlainText())
    assert len(formula_names(window.chat.toHtml())) == 1
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": tail})
    server.emit("message", {"text": head + tail})
    server.finish()
    wait(qt_app, window.send_button.isEnabled)
    html, text = window.chat.toHtml(), window.chat.toPlainText()
    # R_i, дробь и x^2 в таблице — картинки; код не тронут, матрицу mathtext не знает — исходник.
    assert len(formula_names(html)) == 3
    assert "\\frac" not in text and "\\begin{pmatrix}" in text and "\\(x\\)" in text
    assert Qt.AlignmentFlag.AlignHCenter in formula_alignments(window)
    # Смена темы перекрашивает формулы; после смены ширины лента перерисовывается под неё.
    other = Qt.ColorScheme.Dark if window.colors is LIGHT else Qt.ColorScheme.Light
    window.set_theme(other)
    assert formula_names(window.chat.toHtml()) != formula_names(html)
    wide = window.chat.viewport().width()
    window.resize(760, 780)
    wait(
        qt_app,
        lambda: (
            window.chat.viewport().width() < wide
            and window.shown_width == window.chat.viewport().width()
        ),
    )
    assert len(formula_names(window.chat.toHtml())) == 3


def test_transcript_follows_only_while_the_user_is_at_the_bottom(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "quiet")
    # Сервер принял задачу и открыл поток: события дальше не потеряются.
    wait(qt_app, lambda: server.resumes)
    bar = window.chat.verticalScrollBar()
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": "строка\n\n" * 30})
    wait(qt_app, lambda: bar.maximum() > 0 and bar.value() == bar.maximum())
    bar.setValue(0)
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": "ещё\n\n" * 5})
    wait(qt_app, lambda: window.chat.toPlainText().count("ещё") == 5)
    assert bar.value() == 0
    bar.setValue(bar.maximum())
    server.emit("model_delta", {"model_call": 1, "channel": "content", "text": "конец"})
    wait(
        qt_app,
        lambda: (
            window.chat.toPlainText().removesuffix("▍").endswith("конец")
            and bar.value() == bar.maximum()
        ),
    )
    server.finish()
    wait(qt_app, window.send_button.isEnabled)


def test_theme_change_repaints_the_whole_transcript(qt_app, chat):
    window, server = chat
    connect(qt_app, window)
    send(window, "quiet")
    wait(qt_app, lambda: server.resumes)
    server.emit("model_delta", {"model_call": 1, "channel": "reasoning_content", "text": "Думаю"})
    wait(qt_app, lambda: "Думаю" in window.chat.toPlainText())
    window.set_theme(Qt.ColorScheme.Dark)
    html = window.chat.toHtml()
    assert DARK["muted"].lower() in html and LIGHT["muted"].lower() not in html
    assert lines(window) == ["Вы", "quiet", "Агент", "▾ Размышления", "Думаю"]
    window.set_theme(Qt.ColorScheme.Light)
    assert LIGHT["muted"].lower() in window.chat.toHtml()
