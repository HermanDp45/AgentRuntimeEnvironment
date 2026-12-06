# Лента чата: Markdown, рассуждения и шаги — 2026-12-07

Среда: macOS 26.3 arm64, Python 3.13.15, PySide6 Essentials 6.10.1, uv 0.12.12,
Docker Desktop / Engine 27.3.1 / Compose 2.30.3. Исходная ревизия — `c5361af`, правки поверх неё.
Проверял агент; человеком не проверялось — отметка в `TASKS.md` не стоит.
Решение и альтернативы: [ADR-0021](../../docs/adr/0021-chat-transcript.md).

## Воспроизведение

```bash
QT_QPA_PLATFORM=offscreen uv run --frozen --offline --group gui \
    python results/2026-12-07-chat-ui/shots.py
QT_QPA_PLATFORM=offscreen uv run --frozen --offline --group gui \
    python results/2026-12-07-chat-ui/perf.py
make test-ci
make up-test
HARNESS_TEST_URL=http://127.0.0.1:18080 make test-ui
make down-test
```

Qt-тесты на платформе CI — Linux, offscreen, версии из `uv.lock`; репозиторий монтируется
только на чтение:

```bash
docker build -t are-qt-linux -f results/2026-12-07-chat-ui/linux.Dockerfile results/2026-12-07-chat-ui
docker run --rm -v "$PWD":/src:ro are-qt-linux \
    bash -c 'uv sync --frozen --group gui --group dev && uv run --frozen --no-sync pytest -q -p no:cacheprovider tests/ui'
```

Сервер заменён управляемым транспортом из `tests/ui/test_chat.py`: события модели и инструментов
отправляет сценарий в `shots.py`. Для снимков и замера не нужны модель, Docker и экран; история
сессии пишется во временную папку. Скрипт снимков перезаписывает PNG в этом каталоге.

## Снимки

| Файл | Что показано |
|---|---|
| [dark-thinking.png](dark-thinking.png) | ответ только начался: строка «Агент» на подложке, раскрытый блок «Размышления», текст рассуждения |
| [dark-streaming.png](dark-streaming.png) | шаги инструментов, свёрнутые рассуждения трёх вызовов модели, растущий текст ответа с кареткой |
| [dark-answer.png](dark-answer.png) | итоговый ответ: таблица, заголовок, список, блок кода на подложке, цитата, ссылка |
| [light-answer.png](light-answer.png) | тот же ответ в светлой теме |

На снимках тестовый токен замаскирован полем ввода; в журнале виден путь временной папки истории.

## Замер перерисовки

[perf.txt](perf.txt) — время обработки одного события `model_delta` вместе с перерисовкой
ответа агента, при ширине окна 720 и 1120:

- рассуждение из 300 фрагментов (26 400 знаков): медиана 6,0–6,2 мс, p95 10,2–10,3 мс;
- ответ-таблица из 200 фрагментов (14 000 знаков): медиана 3,7–4,0 мс, p95 6,0–6,1 мс.

Харнес передаёт фрагменты не чаще, чем раз в 50 мс.

## Регрессия

- [test-ci.txt](test-ci.txt): `make test-ci` — код 0: lock, Ruff и форматирование; 158 unit-тестов;
  16 инфраструктурных; 16 Qt (3 сквозных пропущены без `HARNESS_TEST_URL`); 11 smoke-задач;
  аварийный перезапуск с очисткой. Полный лог в репозиторий не кладу: сохранены итоговые строки.
- [ui-compose.txt](ui-compose.txt): 19 Qt-тестов на тестовом стеке — настоящий gateway, харнес,
  LLM-прокси и сандбокс с mock-моделью, которая отвечает потоком фрагментов.
- [ui-linux.txt](ui-linux.txt): Qt-тесты в контейнере Ubuntu 24.04. На GitHub CI ревизия
  `8a956c6` упала на одном тесте: помощник клика в `tests/ui/test_chat.py` попадал на крайний
  пиксель строки «Размышления» — `cursorRect()` выделенного текста возвращает рамку в 1 px
  у его правого края, на macOS клик ещё внутри ссылки, на Linux — уже снаружи. Помощник теперь
  кликает в середину текста; код окна не менялся.
- С живой моделью окно в этой правке не запускалось.
