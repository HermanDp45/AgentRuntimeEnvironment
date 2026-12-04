# Один реальный запрос: события и трейс

[native-deepseek/](native-deepseek/) — запрос через gateway на удалённом стенде: свой
харнес и DeepSeek V4.1 Flash 1017, папка на Mac, сервисы и сандбокс на VPS, ревизия
`89b2284`. 4 декабря 2026, 01:41 МСК.

Сообщение: «Прочитай note.txt, покажи его содержимое командой `cat note.txt`, затем замени
original на changed.» В папке один файл `note.txt` со строкой `original`. Оба подтверждения
выданы скриптом с паузой 1 с.

## Диаграмма

Путь запроса по участникам. Чтение и команда идут в контейнер и дальше — в папку на Mac;
запись в контейнер не заходит: менеджер публикует файл в экспорт клиента и сверяет SHA-256.

```mermaid
sequenceDiagram
    autonumber
    participant Mac as Mac: Qt-клиент и экспорт папки
    participant G as Gateway
    participant H as Харнес
    participant P as LLM-прокси
    participant L as API модели
    participant M as Менеджер сандбоксов
    participant D as Контейнер сессии, /work ro
    Mac->>G: session.create: порт WebDAV, export_token
    G->>H: сессия
    H->>M: provision.mount
    Note over Mac,D: до сессии: SSH -R связал rclone FUSE на сервере с экспортом папки
    M->>D: контейнер сессии: /work — точка монтирования, ro
    Mac->>G: задача: сообщение, run_id, затем SSE
    G->>H: запуск
    H->>P: запрос №1
    P->>L: chat.completions с инструментами
    L-->>H: tool_call ReadFile
    H->>M: exec ReadFile
    M->>D: чтение /work/note.txt
    D->>Mac: файл и SHA-256 через FUSE и канал
    M-->>H: ok
    H-->>Mac: approval_required: RunCommand cat note.txt
    Mac->>G: approval: разрешить
    H->>M: exec RunCommand
    M->>D: cat /work/note.txt
    M-->>H: stdout original, код 0
    H->>P: запрос №2
    L-->>H: tool_call WriteFile
    H->>M: exec ReadFile для diff
    M-->>H: текущий текст и SHA-256
    H-->>Mac: approval_required: diff -original / +changed
    Mac->>G: approval: разрешить
    H->>M: exec WriteFile с ожидаемым SHA
    M->>Mac: PUT в экспорт, проверка SHA до и после записи
    M-->>H: ok, новый SHA-256
    H->>P: запрос №3
    L-->>H: текст ответа
    H-->>Mac: message, run.result: ok
```

## Хронология

Время — от отправки сообщения до получения события клиентом. Шаги диаграммы — в том же порядке.

| Время | Кто → кто | Событие |
|---|---:|---|
| 0,72 с | харнес → клиент | запуск, харнес `native` |
| 2,58 с | прокси → харнес | ответ модели №1 за 1,97 с, 942 / 77 токенов |
| 4,12 с | менеджер → харнес | `ReadFile note.txt` за 1,53 с: `original`, SHA-256 `25718360…` |
| 4,12 с | харнес → клиент | подтверждение команды `cat note.txt`, разрешено |
| 6,54 с | менеджер → харнес | `RunCommand` за 1,29 с, код 0, вывод `original` |
| 9,46 с | прокси → харнес | ответ модели №2 за 2,83 с, 1120 / 117 токенов |
| 11,49 с | менеджер → харнес | чтение `note.txt` для diff, 2,13 с |
| 11,50 с | харнес → клиент | подтверждение записи `note.txt`: `-original`, `+changed`; разрешено |
| 12,80 с | менеджер → харнес | `WriteFile` за 0,17 с, новый SHA-256 `7f8b1dfc…`, 8 байт |
| 15,82 с | прокси → харнес | ответ модели №3 за 3,02 с, 1301 / 95 токенов |
| 15,85 с | харнес → клиент | текст ответа, `run.result: ok` |

Всего 38 событий за 19,7 с. Три вызова модели заняли 7,8 с из 15,1 с между запуском и
итогом; четыре инструмента — 5,1 с; паузы на подтверждение — около 2 с. После запроса в
`note.txt` на Mac лежит `changed`.

## Файлы

- `events.jsonl` — SSE-события клиента с временем получения, включая дельты ответа модели.
- `trace.jsonl` — трейс сессии с сервера, `GET /v0/sessions/{id}/trace`: 21 запись без дельт.
- `result.json` — итог, решения о подтверждении и содержимое файла после запроса.
- `steps.md` — хронология в виде таблицы.

## Воспроизведение

```sh
PYTHONPATH=. uv run --frozen --offline python results/2026-12-04-trace/capture.py \
  http://127.0.0.1:19890 results/2026-12-04-trace/native-deepseek
```

Скрипту нужны `ARE_BAF_HOST`, `ARE_BAF_CONTROL`, `CLIENT_TOKEN` и профиль `ARE_BAF_MODEL`.
Для стенда со сценариевой моделью задайте `ARE_TRACE_MESSAGE=test:edit`. Время в новой
хронологии будет другим — оно зависит от модели и канала.
