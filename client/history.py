"""История сессии на клиенте: события в JSONL и читаемый Markdown.

Серверный трейс живёт, пока жива сессия. Здесь остаётся то, что видел пользователь:
переписка, решения о подтверждениях и журнал действий. Токен клиента сюда не передаётся.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

OUTCOME = {
    "ok": "Задача завершена",
    "error": "Задача завершилась с ошибкой",
    "cancelled": "Задача отменена; завершённые правки сохранены",
}


def write(path, text, append=False):
    """Файл доступен только владельцу: в истории тексты переписки и содержимое файлов."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "a" if append else "w", encoding="utf-8") as file:
        file.write(text)


def fenced(kind, lines):
    """Блок кода; ограждение длиннее, если три кляксы встречаются в самом тексте."""
    fence = "````" if any("```" in line for line in lines) else "```"
    return [fence + kind, *lines, fence, ""]


class History:
    """Пока сессия не открыта или диск недоступен — записи только в памяти."""

    def __init__(self):
        self.directory = self.error = self.model = None
        self.records = []
        self.answer = self.reasoning = ""

    def start(self, url, model_profile, folder):
        """Открыть каталог сессии; ошибка диска не мешает чату.

        folder — имя выбранной папки без домашнего пути либо None для учебной фикстуры.
        """
        base = Path(os.environ.get("ARE_HISTORY_DIR") or Path.home() / ".agent-runtime/history")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        try:
            self.directory = base / f"{stamp}-{uuid4().hex[:8]}"
            self.directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.directory.mkdir(mode=0o700)
        except OSError as error:
            self.directory, self.error = None, str(error)
        self.add("session", url=url, model_profile=model_profile, folder=folder)

    def add(self, kind, **fields):
        """Запись сразу уходит на диск: при обрыве теряется только последнее событие."""
        record = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}
        record.update(type=kind, **fields)
        self.records.append(record)
        if self.directory is not None and self.error is None:
            line = json.dumps(record, ensure_ascii=False) + "\n"
            try:
                write(self.directory / "events.jsonl", line, append=True)
            except OSError as error:
                self.error = str(error)
        return record

    def assistant(self, text):
        """Полный текст ответа заменяет накопленные фрагменты этого же ответа."""
        self.answer = ""
        return self.add("assistant", text=text, model=self.model)

    def reasoned(self, call):
        """Рассуждения одного вызова модели: в JSONL, но не в Markdown."""
        if self.reasoning:
            self.add("reasoning", text=self.reasoning, call=call)
        self.reasoning = ""

    def finished(self, result):
        """Итог задачи: обрывшиеся фрагменты сохраняются как неполный ответ, затем chat.md."""
        self.reasoned(None)
        if self.answer:
            self.add("assistant", text=self.answer, model=self.model, partial=True)
        self.answer = ""
        error = result.get("error") or {}
        self.add("result", status=result["status"], error=error.get("code"))
        self.save()

    def markdown(self):
        lines, actions = ["# История чата", ""], []

        def close_actions():
            nonlocal actions
            if actions:
                lines.extend(["Действия:", ""])
                lines.extend(fenced("text", actions))
                actions = []

        for record in self.records:
            kind, clock = record["type"], record["at"][11:19]
            if kind == "session":
                profile = record["model_profile"] or "по настройкам сервера"
                lines += [
                    f"- Начало: {record['at'][:10]} {clock}",
                    f"- Сервер: {record['url']}",
                    f"- Модель: {profile}",
                    "- Папка: " + (record["folder"] or "учебная фикстура"),
                    "",
                ]
            elif kind == "user":
                close_actions()
                lines += [f"## Вы — {clock}", "", record["text"], ""]
            elif kind == "assistant":
                close_actions()
                model = f" · {record['model']}" if record.get("model") else ""
                partial = " (неполный ответ)" if record.get("partial") else ""
                lines += [f"## Модель — {clock}{model}{partial}", "", record["text"], ""]
            elif kind == "activity":
                actions.append(record["text"])
            elif kind == "decision":
                actions.append("Разрешено" if record["approved"] else "Отклонено")
            elif kind == "approval" and record.get("diff"):
                close_actions()
                lines += [f"Изменение файла `{record['operation']['path']}`:", ""]
                lines.extend(fenced("diff", record["diff"].splitlines()))
            elif kind == "result":
                close_actions()
                outcome = OUTCOME.get(record["status"], record["status"])
                if record["error"]:
                    outcome += ": " + record["error"]
                lines += [f"Итог — {clock}: {outcome}", ""]
        close_actions()
        return "\n".join(lines)

    def save(self):
        """Обновить chat.md в каталоге сессии, если запись на диск возможна."""
        if self.directory is not None and self.error is None:
            try:
                write(self.directory / "chat.md", self.markdown())
            except OSError as error:
                self.error = str(error)

    def export(self, path):
        """Копия Markdown по выбору пользователя; ошибку диска показывает окно."""
        write(path, self.markdown())
