# Блок-схема и разбор компонентов

Схемы описывают реализацию, проверенную 4 декабря на стенде Mac → VPS: все показанные блоки
работают. Планируемое — восстановление сессии после перезапуска харнеса — на схемах
отсутствует. Числа лимитов — из [конфигурации харнеса](../services/harness/config.toml),
[конфигурации менеджера](../services/sandbox-manager/config.toml) и [Compose](../docker-compose.yml).

## Основная схема

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 420, "nodeSpacing": 36, "rankSpacing": 50}}}%%
flowchart TB
    subgraph mac["Машина клиента — macOS"]
        gui["Qt-клиент<br/>client/gui.py, client/remote.py"]
        exp["Экспорт папки: WebDAV на 127.0.0.1,<br/>случайный порт, токен сессии<br/>client/workdir.py"]
        dir[("Выбранная папка")]
        gui -- "путь папки, токен экспорта" --> exp
        exp <--> dir
    end

    subgraph server["Сервер — Ubuntu, Docker Compose"]
        gw["gateway<br/>проверка токена клиента"]
        h["харнес<br/>цикл, история, события, подтверждения"]
        hermes["Hermes v0.23.4<br/>отдельный контейнер, без сети"]
        proxy["LLM-прокси<br/>ключи провайдеров, профиль модели"]
        mgr["sandbox-manager<br/>сессии, лимиты, Docker API"]
        fuse["rclone FUSE<br/>/run/are-workdirs/"]
        box["Контейнер сессии<br/>/work только чтение, сеть off"]
        sock[("docker.sock")]
        traces[("/runs/*.jsonl в харнесе<br/>/state/operations.jsonl в менеджере")]
        mgr --- sock
        sock == "create · exec · kill · rm" ==> box
        box -- "bind mount, ro" --> fuse
    end

    model["API модели — внешний HTTPS"]

    gui <== "HTTP/JSON + SSE<br/>через SSH -L" ==> gw
    gw <--> h
    h <== "Unix-сокет /bridge" ==> hermes
    h -- "POST /v1/chat/completions, SSE" --> proxy
    proxy -- "HTTPS, Bearer — ключ провайдера" --> model
    h -- "provision · exec · cancel · collect · release" --> mgr
    mgr <== "WebDAV: PROPFIND, GET, PUT<br/>через сокет обратного SSH -R" ==> exp
    h -. "метаданные событий, без текстов" .-> traces
    mgr -. "метаданные операций" .-> traces
```

Папка не покидает клиент: на сервер её содержимое приходит только по запросу через SSH-канал.
Hermes подключается дополнительным Compose-файлом и заменяет лишь агентный цикл; подтверждения,
прокси и сандбокс общие ([ADR-0016](adr/0016-hermes-wrapper.md)). Без него блок Hermes отсутствует.

## Агентный цикл

Один шаг — одно обращение к модели. Цикл останавливается текстом без вызовов инструментов,
ошибкой или отменой; каждый исход даёт ровно один `run.result`.

```mermaid
flowchart TB
    msg["Сообщение: history += user"] --> guard{"Шагов модели меньше 20,<br/>контекст до 1 МиБ,<br/>активное время до 600 с?"}
    guard -- "нет" --> limit["limit: model_call_limit, context_limit<br/>timeout: active_deadline"]
    guard -- "да" --> model["Вызов модели через прокси<br/>до 150 с, ответ до 8192 токенов"]
    model -- "сбой транспорта" --> transport["transport: llm_unavailable"]
    model -- "ответ не прошёл проверку" --> invalid["model: invalid_model_reply"]
    model --> reply{"Есть вызовы инструментов?"}
    reply -- "нет, текст" --> ok["ok: message, model_calls, usage"]
    reply -- "да" --> parse["Аргументы проверяются по схеме контракта"]
    parse -- "ошибка" --> feed
    parse -- "верно" --> kind{"Операция"}
    kind -- "read_file" --> exec
    kind -- "write_file" --> preview["Чтение файла для diff,<br/>сверка SHA-256 с ожидаемым"]
    preview -- "SHA иной" --> conflict["write_conflict"]
    conflict --> feed
    preview -- "SHA совпал" --> approve["approval_required:<br/>решение клиента, ожидание до 300 с"]
    kind -- "run_command" --> approve
    approve -- "отказ" --> denied["approval_denied"]
    denied --> feed
    approve -- "разрешено" --> exec["Операция в сандбоксе через менеджера<br/>до 120 с, поток stdout и stderr"]
    exec -- "ok" --> feed["Результат в history с role=tool"]
    exec -- "код выхода не 0 или sandbox" --> feed
    exec -- "таймаут" --> deadline["timeout: deadline_exceeded"]
    exec -- "исход неизвестен" --> unknown["transport: sandbox_outcome_unknown<br/>сессия блокируется до закрытия"]
    feed --> guard
```

Ошибки инструмента обычного рода — ненулевой код, отказ, конфликт записи, неверные аргументы —
возвращаются модели как результат шага. Ошибка транспорта останавливает задачу: исход операции
в сандбоксе неизвестен, повтор мог бы выполнить запись дважды. [Цикл](../services/harness/src/agent_harness/loop.py) ·
[Транспорт к менеджеру](../services/harness/src/agent_harness/clients.py) ·
[unit-тесты цикла](../tests/unit/test_harness_loop.py)

## Жизненный цикл сессии

```mermaid
sequenceDiagram
    autonumber
    participant C as Клиент
    participant H as Харнес
    participant M as Менеджер
    participant F as rclone FUSE на сервере
    participant E as Экспорт на клиенте
    C->>F: SSH -R: сокет на сервере ведёт к экспорту папки
    C->>H: POST /v0/sessions — ID сессии, порт, токен экспорта
    H->>M: /v0/provision — provision.mount
    M->>E: проба экспорта через сокет, до 3 попыток
    M->>M: контейнер сессии, /work — точка монтирования, ro
    H-->>C: session
    C->>H: POST /v0/tasks — ID запуска, сообщение
    H-->>C: SSE: run.event, ровно один run.result
    C->>H: GET /v0/sessions/{id}/trace — метаданные до закрытия
    C->>H: POST /v0/close
    H->>M: /v0/release
    M->>M: удалить контейнер, освободить слот
    C->>F: закрыть канал SSH
    F->>F: размонтировать, удалить каталог и сокет
    C->>E: остановить экспорт
```

| Ресурс | Кто создаёт | Кто удаляет | Где живёт |
|---|---|---|---|
| Контейнер сессии, метка `are.owner` | менеджер | менеджер по `/v0/release`, по простою 1800 с или при своём старте | Docker хоста |
| Точка FUSE и сокет `/run/are-workdirs/` | `ssh_mount.py` по SSH-каналу | тот же процесс при закрытии канала | хост сервера |
| Экспорт WebDAV | клиент | клиент после закрытия сессии | память процесса клиента |
| История, события и решения запуска | харнес | харнес при закрытии сессии; теряются при его перезапуске | память харнеса |
| Трейс сессии | харнес | харнес при закрытии сессии | tmpfs `/runs` |

Харнес закрывает сессию без активной задачи по простою 900 с (`idle_s`) и освобождает контейнер.
Простой 1800 с у менеджера — запасной предел для контейнеров, которые никто не освободил.

Повтор `/v0/sessions` и `/v0/tasks` с теми же телами возвращает прежнее состояние. Другое тело
с тем же идентификатором даёт 409. После закрытия идентификаторы забываются.
[Контракты](../contracts/README.md)

## Путь файла

**Чтение и команда.** Процесс в контейнере читает `/work` → bind mount только на чтение → rclone
FUSE без кеша → Unix-сокет → обратный SSH-канал → экспорт на клиенте. Экспорт проверяет
Bearer-токен и отказывает для `.git`, `.env`, симлинков, жёстких ссылок и файлов других
файловых систем.

**Запись.** Контейнер не участвует. Харнес передаёт менеджеру `WriteFile` с ожидаемым SHA-256;
менеджер отправляет `PUT` с заголовком `X-Workdir-Sha256` в экспорт. Экспорт берёт блокировку,
сверяет SHA-256, пишет временный файл до 64 КиБ, повторяет сверку и вызывает `os.replace` —
читатель никогда не видит половину файла. Если файл на Mac успел измениться, ответ 412 и модель
получает `write_conflict`. [Экспорт](../client/workdir.py) · [Монтирование](../services/sandbox-manager/src/sandbox_manager/workdir.py) ·
[Запись в tmpfs](../tests/unit/test_sandbox_worker.py)

На Docker Desktop вместо FUSE работает помощник rclone с NFS-томом —
[ADR-0010](adr/0010-local-workdir.md); для Linux-сервера выбран FUSE по обратному SSH —
[ADR-0015](adr/0015-remote-workdir.md). Цена выбора измерена в [замерах](../results/2026-12-04-bench/README.md):
запрос к файлу стоит 2 мс на клиенте и от 110 мс через канал.

## Сбои и гарантии

| Событие | Поведение | Проверка |
|---|---|---|
| Ненулевой код команды | `error/command`: код, stdout и stderr уходят модели следующим шагом | [test_harness](../tests/infra/test_harness.py) |
| Таймаут команды 120 с | менеджер останавливает дерево процессов, `timeout/deadline_exceeded`, задача завершается | [test_sandbox](../tests/infra/test_sandbox.py) |
| Отмена клиентом | задача снимается, менеджер получает `/v0/cancel`, результат `cancelled`; выполненные записи не откатываются | `test_cancel_kills_detached_descendants…`, `test_cancel_running_command_preserves_completed_file` |
| Обрыв SSE | задача идёт дальше; клиент дочитывает события по `Last-Event-ID`, до трёх повторов | [test_chat](../tests/ui/test_chat.py) |
| Потерян ответ `POST /v0/exec` | харнес запрашивает состояние того же `operation_id`, повторно не исполняет | [test_harness_transport](../tests/unit/test_harness_transport.py) |
| Docker или менеджер недоступны в операции | `transport/sandbox_outcome_unknown`, сессия отвечает 409 до закрытия | `test_failed_cancel_blocks_session…` |
| Падение харнеса | история запусков теряется: старая сессия даёт 404; контейнер удаляется по простою или при старте менеджера | [check_lifecycle](../tests/infra/check_lifecycle.py) |
| Обрыв экспорта папки | проба перед операцией отказывает, 503 `workdir_unavailable`, нужна новая сессия; файлы клиента не затронуты | [Опыт 25 ноября](../results/2026-11-25-stream/README.md), [проба](../tests/unit/test_mount_probe.py) |
| Не удалось подтвердить отмену за 15 с | 503 `cancel_pending`: состояние нужно запросить, новую команду не запускать | test_sandbox |

Повтор безопасен для запросов с тем же идентификатором и телом. Повтор исполнения с новым
идентификатором после неизвестного исхода запрещён блокировкой сессии.

## Границы доступа

| Компонент | Что хранит | Что доступно наружу |
|---|---|---|
| Gateway | список клиентских токенов | только `127.0.0.1:${GATEWAY_PORT}`; `/v0/*` без токена — 401, токен дальше не передаётся |
| Харнес | история и тексты в памяти | внутренняя сеть Compose; на диск — метаданные без текстов |
| LLM-прокси | ключи провайдеров | исходящий HTTPS к провайдеру; ключ вырезается из потока ответа |
| Менеджер | Docker socket | внутренняя сеть и `127.0.0.1:${SANDBOX_MANAGER_PORT}` без авторизации — только loopback |
| Контейнер сессии | ничего | сеть off, корень ro, UID 10001, без capabilities, seccomp; `/work` ro, `/tmp` 16 МиБ; 1 CPU, 1 ГиБ, 128 процессов |
| Экспорт клиента | путь папки, токен сессии | `127.0.0.1`, случайный порт, одноразовый токен; запись до 64 КиБ только с SHA |
| История клиента | переписка, решения, diff, вывод команд | `~/.agent-runtime/history/` на машине пользователя, права 0700 и 0600; токен клиента не записывается. [ADR-0020](adr/0020-client-history.md) |
| Контейнер Hermes | ничего | сеть off, Unix-сокет `/bridge`; без ключей и без папки |

Разграничения пользователей нет: все держатели клиентского токена считаются одним пользователем.
Менеджер доверенный: Docker socket равен root на хосте.
[ADR-0018](adr/0018-network-policy.md) · [canary и изоляция](../tests/infra/test_sandbox.py) ·
[прокси и токен](../tests/unit/test_llm_proxy.py), [gateway](../tests/unit/test_gateway.py)

## Компоненты

| Компонент | Назначение | Реализация | Версия | Решение |
|---|---|---|---|---|
| Qt-клиент | окно, поток, подтверждения, экспорт папки, картинки формул | `client/` | PySide6, matplotlib 3.11.2 и rclone 1.75.2 в [uv.lock](../uv.lock) | [ADR-0009](adr/0009-basic-chat.md), [0013](adr/0013-client-package.md), [0021](adr/0021-chat-transcript.md), [0022](adr/0022-formulas.md) |
| Gateway | токен, проксирование, SSE | `services/gateway` | FastAPI | [ADR-0008](adr/0008-harness-v0.md) |
| Харнес | цикл, история, подтверждения, трейс | `services/harness` | Python 3.13, asyncio | [ADR-0004](adr/0004-small-harness.md), [0012](adr/0012-text-encoding.md) |
| Hermes | второй агентный цикл | `services/harness/hermes` | Hermes Agent v0.23.4 по digest | [ADR-0016](adr/0016-hermes-wrapper.md) |
| LLM-прокси | ключи, профиль модели, поток | `services/llm-proxy` | FastAPI | [ADR-0008](adr/0008-harness-v0.md), [0014](adr/0014-chat-model.md) |
| Менеджер и сандбокс | контейнер на сессию, лимиты, очистка | `services/sandbox-manager` | Docker API, образ `sandbox:v0` | [ADR-0005](adr/0005-sandbox-session.md), [0007](adr/0007-sandbox-v0.md) |
| Монтирование | папка клиента в `/work` | `client/workdir.py`, `ssh_mount.py` | rclone 1.75.2 по digest, FUSE 3 | [ADR-0010](adr/0010-local-workdir.md), [0015](adr/0015-remote-workdir.md) |
| Протоколы | две схемы v0 | `contracts/v0.py` | Pydantic | [ADR-0006](adr/0006-http-sse.md) |

## Вопросы курса — где ответ

| Вопрос | Материал |
|---|---|
| Один запрос по трейсу; отмена и ошибка | [Трейс с диаграммой](../results/2026-12-04-trace/README.md); тесты отмены выше |
| Переподключение клиента | `test_stream_reconnect_resumes_without_reposting`; контракты: `Last-Event-ID` |
| Что остаётся после закрытия сессии | История на клиенте: [ADR-0020](adr/0020-client-history.md); сервер хранит только метаданные до закрытия |
| Контекст, лимиты шагов, некорректный вызов | Агентный цикл выше; `test_model_limit_and_truncated_reply_are_not_success` |
| Замена харнеса и модели | `HARNESS_BACKEND`, `--model deepseek\|qwen`; [метод сравнения](../results/2026-12-04-control/README.md) |
| Выбор монтирования и альтернативы | [ADR-0010](adr/0010-local-workdir.md), [ADR-0015](adr/0015-remote-workdir.md), [замеры](../results/2026-12-04-bench/README.md) |
| Двусторонние изменения, переименование, обрыв | `test_selected_folder_is_live…`, `test_mounted_file_list_tracks_new_and_renamed_files`, опыт 25 ноября |
| Лимиты и изоляция | [test_sandbox](../tests/infra/test_sandbox.py): CPU, память, процессы, canary, симлинки |
| Отличие ошибки команды, таймаута, сандбокса и транспорта | Таблица сбоев выше; классы ошибок в [контрактах](../contracts/README.md) |
| Провал: модель, харнес или среда | [Разбор отказов в матрице](../results/2026-12-04-control/matrix.md), `outcome` и `reason` в строках серий |
| CI без внешней сети | [Makefile](../Makefile): `make test-ci` — mock UI, инфраструктура с mock LLM, smoke-БАФ, lifecycle |
