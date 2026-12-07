"""Снимки формул в ленте ответа агента: строчные, отдельные, в таблице и в списке, обе темы.

Запуск из корня репозитория — без модели, Docker и экрана:

    QT_QPA_PLATFORM=offscreen uv run --frozen --offline --group gui \
        python results/2026-12-07-chat-ui/formula-shots.py

Сервер заменён управляемым транспортом из tests/ui/test_chat.py, фрагменты ответа
отправляет сценарий ниже. Скрипт перезаписывает formula-light.png и formula-dark.png
в этом каталоге и печатает время первой отрисовки и перерисовки ответа с формулами.
"""

import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx2  # noqa: E402
from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from client import api, formulas  # noqa: E402
from client.gui import ChatWindow  # noqa: E402

spec = importlib.util.spec_from_file_location("test_chat", ROOT / "tests/ui/test_chat.py")
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)
app = QApplication.instance() or QApplication([])
HERE = Path(__file__).resolve().parent

ANSWER = r"""Пусть \(R_i\) — среднее расстояние планеты от Солнца,
тогда $S_k = \sum_{i=1}^{k-1} \Delta R_i$ — путь.

$$
x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a} \le 0, \quad \Delta \ge 0
$$

- В списке: \(a \to 0\), \(f(x) = \left( \frac{a}{b} \right)^{2}\)
- Формула на своей строке внутри пункта:

  \(\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2} \approx 0{,}79\)

| № | Формула | Значение |
|---|---|---|
| 1 | \(\Delta R_i = R_{i+1} - R_i\) | 50 |
| 2 | \(S_{\text{весь}} = \sum_{i=1}^{7} \Delta R_i \approx 4 300\ \text{млн км}\) | — |

\[
\begin{aligned}
a^2 + b^2 &= c^2 \\
(a+b)^2 &= a^2 + 2ab + b^2
\end{aligned}
\]

Не умеет: \(A = \begin{pmatrix} a & b \\ c & d \end{pmatrix}\) — остается исходником.
Зато `\(x\)` в коде и цена $5, а не $10 — не формулы."""


def shot(window, name):
    """Лента в двойном разрешении, чтобы видеть качество картинок-формул."""
    window.chat.verticalScrollBar().setValue(0)
    app.processEvents()
    corner = window.chat.mapTo(window, QPoint(0, 0))
    size = window.chat.viewport().size()
    image = QImage(size.width() * 2, size.height() * 2, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(2)
    image.fill(Qt.GlobalColor.transparent)
    window.render(image, QPoint(0, 0), QRect(corner, size))
    assert image.save(str(HERE / f"{name}.png"))


def main():
    server = t.Server()
    api.connect = lambda url, token: httpx2.Client(
        base_url=url,
        headers={"Authorization": "Bearer " + token},
        transport=httpx2.MockTransport(lambda request: server.handle(request)),
    )
    with tempfile.TemporaryDirectory() as history:
        os.environ["ARE_HISTORY_DIR"] = history
        window = ChatWindow(token="test-client-token")
        window.show()
        window.resize(1120, 1120)
        t.connect(app, window)
        t.send(window, "quiet")
        t.wait(app, lambda: server.resumes)
        for start in range(0, len(ANSWER), 48):
            server.emit(
                "model_delta",
                {"model_call": 1, "channel": "content", "text": ANSWER[start : start + 48]},
            )
            reached = min(start + 48, len(ANSWER))
            t.wait(app, lambda size=reached: len(window.history.answer) >= size)
        server.emit("message", {"text": ANSWER})
        server.finish()
        t.wait(app, window.send_button.isEnabled)
        for scheme, name in (
            (Qt.ColorScheme.Light, "formula-light"),
            (Qt.ColorScheme.Dark, "formula-dark"),
        ):
            window.set_theme(scheme)
            QTest.qWait(50)
            shot(window, name)
        for label, fresh in (("первая отрисовка", True), ("перерисовка из кэша", False)):
            moments = []
            for _ in range(30):
                if fresh:
                    formulas.render.cache_clear()
                began = time.perf_counter()
                window.show_turn()
                moments.append((time.perf_counter() - began) * 1000)
            moments.sort()
            print(
                f"{label} ответа с десятью формулами: медиана {moments[15]:.1f} мс, "
                f"p95 {moments[28]:.1f} мс"
            )
        window.close()
        t.wait(app, lambda: not window.isVisible() and not window.jobs and not window.stream)


main()
