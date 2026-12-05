"""История сессии на клиенте: что уходит на диск и что остаётся только в памяти."""

import json

from client.history import History


def opened(tmp_path, monkeypatch, **session):
    monkeypatch.setenv("ARE_HISTORY_DIR", str(tmp_path / "history"))
    history = History()
    history.start(
        "http://127.0.0.1:18080",
        session.get("profile", "deepseek"),
        session.get("folder", "learning"),
    )
    return history


def records(history):
    path = history.directory / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_each_record_is_on_disk_before_the_task_ends(tmp_path, monkeypatch):
    history = opened(tmp_path, monkeypatch)
    history.add("user", text="Прочитай note.txt")
    history.assistant("Читаю")
    assert [record["type"] for record in records(history)] == ["session", "user", "assistant"]
    assert records(history)[1]["text"] == "Прочитай note.txt"
    assert records(history)[0]["url"] == "http://127.0.0.1:18080"


def test_markdown_follows_the_conversation_and_keeps_decisions_not_reasoning(tmp_path, monkeypatch):
    history = opened(tmp_path, monkeypatch)
    history.model = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    history.add("user", text="Замени original на changed")
    history.reasoning = "Сначала прочитаю файл"
    history.reasoned(1)
    history.add("activity", text="Чтение файла: note.txt")
    history.add("activity", text="Запись файла: note.txt — ждёт разрешения")
    history.add(
        "approval", operation={"kind": "WriteFile", "path": "note.txt"}, diff="-original\n+changed"
    )
    history.add("decision", approved=True)
    history.add("activity", text="Результат: ok · 0.41 с")
    history.answer = "Гото"
    history.assistant("Готово")
    history.finished({"status": "ok", "value": {}})
    text = (history.directory / "chat.md").read_text(encoding="utf-8")
    order = [
        "## Вы — ",
        "Замени original на changed",
        "```diff",
        "Разрешено",
        "## Модель — ",
        "Итог — ",
        "Задача завершена",
    ]
    positions = [text.index(step) for step in order]
    assert positions == sorted(positions)
    assert text.count("Готово") == 1
    assert "Сначала прочитаю файл" not in text
    assert "```text\nЧтение файла: note.txt\nЗапись файла: note.txt — ждёт разрешения\n```" in text
    assert "```diff\n-original\n+changed\n```" in text
    assert "- Сервер: http://127.0.0.1:18080\n- Модель: deepseek\n- Папка: learning\n" in text
    assert [record["type"] for record in records(history)].count("reasoning") == 1


def test_interrupted_answer_is_kept_as_partial(tmp_path, monkeypatch):
    history = opened(tmp_path, monkeypatch)
    history.answer, history.reasoning = "Начало ответа", "думаю"
    history.finished({"status": "error", "error": {"code": "deadline_exceeded"}})
    text = (history.directory / "chat.md").read_text(encoding="utf-8")
    assert "## Модель — " in text and "Начало ответа" in text and "неполный ответ" in text
    assert "Задача завершилась с ошибкой: deadline_exceeded" in text
    assert "думаю" not in text
    assert [record["type"] for record in records(history)] == [
        "session",
        "reasoning",
        "assistant",
        "result",
    ]


def test_unwritable_location_keeps_history_in_memory(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("не каталог")
    monkeypatch.setenv("ARE_HISTORY_DIR", str(blocker / "history"))
    history = History()
    history.start("http://127.0.0.1:18080", None, None)
    assert history.directory is None and history.error
    history.add("user", text="Привет")
    history.save()
    kept = [(record["type"], record.get("text")) for record in history.records]
    assert kept == [("session", None), ("user", "Привет")]
    target = tmp_path / "copy.md"
    history.export(target)
    assert "Привет" in target.read_text(encoding="utf-8")
    assert "- Модель: по настройкам сервера\n- Папка: учебная фикстура\n" in target.read_text(
        encoding="utf-8"
    )


def test_history_is_readable_by_the_owner_only(tmp_path, monkeypatch):
    history = opened(tmp_path, monkeypatch)
    history.add("user", text="Привет")
    history.save()
    modes = {path.name: path.stat().st_mode & 0o777 for path in history.directory.iterdir()}
    assert modes == {"events.jsonl": 0o600, "chat.md": 0o600}
    assert history.directory.stat().st_mode & 0o777 == 0o700
