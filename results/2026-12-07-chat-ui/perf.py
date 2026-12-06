"""Время перерисовки ответа агента на один фрагмент: длинные рассуждения и таблица.

Запуск из корня репозитория — без модели, Docker и экрана:

    QT_QPA_PLATFORM=offscreen uv run --frozen --offline --group gui \
        python results/2026-12-07-chat-ui/perf.py
"""

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from client.gui import ChatWindow, Turn  # noqa: E402

app = QApplication.instance() or QApplication([])


def feed(window, kind, data, count):
    """Подать count событий в обработчик ленты; время на одно событие, мс."""
    spent = []
    for _ in range(count):
        started = time.perf_counter()
        window.on_event({"type": "run.event", "event": kind, "data": data})
        app.processEvents()
        spent.append((time.perf_counter() - started) * 1000)
    spent.sort()
    return (
        f"медиана {spent[len(spent) // 2]:.1f} мс, "
        f"p95 {spent[int(len(spent) * 0.95)]:.1f} мс, максимум {spent[-1]:.1f} мс"
    )


def measure(width):
    window = ChatWindow(token="x")
    window.resize(width, 780)
    window.show()
    app.processEvents()
    window.session, window.run_id = "session", "run"
    window.append_message("Вы", "задача")
    window.turn, window.turn_start = Turn(), None
    window.thread.append(window.turn)
    window.show_turn()
    print(f"Ширина окна {width}:")
    thought = "Подумаю ещё раз и проверю граничные случаи. " * 2
    print(
        "  300 фрагментов рассуждения по 60 знаков:",
        feed(
            window,
            "model_delta",
            {"model_call": 1, "channel": "reasoning_content", "text": thought},
            300,
        ),
    )
    print("  длина рассуждения:", len(window.turn.items[0]["text"]))
    window.on_event(
        {
            "type": "run.event",
            "event": "status",
            "data": {"phase": "model_reply", "model_call": 1, "duration_s": 1.0},
        }
    )
    row = "| note.txt | original | changed | достаточно длинная ячейка таблицы |\n"
    print(
        "  200 фрагментов ответа — строки таблицы:",
        feed(window, "model_delta", {"model_call": 2, "channel": "content", "text": row}, 200),
    )
    print("  длина ответа:", len(window.turn.items[-1]["text"]))
    window.close()


def main():
    with tempfile.TemporaryDirectory() as history:
        os.environ["ARE_HISTORY_DIR"] = history
        for width in (720, 1120):
            measure(width)


if __name__ == "__main__":
    main()
