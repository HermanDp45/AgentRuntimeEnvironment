# AgentRuntimeEnvironment: среда исполнения агента

## Что это

Десктоп-клиент даёт агенту доступ к выбранной папке. Пользователь видит команды и diff в чате и решает, разрешить ли выполнение. Агент работает в отдельном Docker-контейнере. Проект разработан по [заданию A курса ИТМО × DeepPavlov](https://github.com/deeppavlov/agentic-course-itmo/blob/main/projects/A-agent-runtime.md).

| Состояние на 4 декабря | Что проверено |
|---|---|
| Клиент и сервер на двух машинах | Qt и папка на Mac, сервисы и сандбоксы на VPS. Файл читается из `/work`, после подтверждения меняется на Mac, правка на Mac видна агенту. [Трейс реального запроса](results/2026-12-04-trace/README.md) · [прогон сценария демо скриптом](results/2026-12-05-demo/README.md) |
| Изоляция и CI | У контейнера агента отключена сеть, ограничены CPU, память и процессы. CI проверяет ограничения, Qt-клиент, инфраструктуру, smoke-БАФ и очистку после сбоев. [Тесты](tests/infra/README.md) |
| Три пары «харнес + модель» на одном стенде | 39 задач × 3 повтора = 117 попыток на пару: свой харнес + DeepSeek — 110/117, Hermes + DeepSeek — 110/117, свой харнес + Qwen3.8-27B — 82/117 (модель ниже порога курса). [Матрица и условия](results/2026-12-04-control/README.md) |
| Замеры среды | Задержки файловой системы через канал клиента и на tmpfs, старт сандбокса, память; 30 повторов. [Замеры](results/2026-12-04-bench/README.md) |

Для продукта выбрана пара «собственный харнес + DeepSeek V4.1 Flash»; обоснование по качеству, разбросу, времени и токенам — в [ADR-0019](docs/adr/0019-pair-choice.md). [Отчёт](docs/report.md) · [Слайды](docs/final-defense.pptx) · [PDF](docs/final-defense.pdf) · [Сценарий демо](docs/demo.md)

## Архитектура

```mermaid
flowchart LR
    Client[Qt-клиент] <-->|HTTP/JSON + SSE| Gateway
    Client --- Export[Экспорт папки на клиенте]
    Export <--> Folder[("Выбранная папка")]
    Gateway <--> Harness[Харнес]
    Harness <-->|Unix-сокет /bridge| Hermes[Hermes — второй харнес]
    Harness <--> Proxy[LLM-прокси]
    Proxy <-->|ключ модели только в прокси| Model[API модели]
    Harness <--> Manager[Менеджер сандбоксов]
    Manager -->|Docker API| Sandbox[Контейнер сессии]
    Export <-->|WebDAV| Helper[rclone]
    Helper -->|Mac + Docker Desktop · NFS ro| Sandbox
    Helper -->|удалённый Linux · FUSE и bind ro| Sandbox
    Manager -->|подтверждённая запись через WebDAV| Export
```

Путь одной правки разобран [по исходникам](docs/project.md). Границы машин, агентный цикл, жизненный цикл сессии, путь файла, сбои и границы доступа — в [блок-схеме компонентов](docs/architecture.md). Hermes подключается дополнительным Compose-файлом и заменяет только агентный цикл; подтверждения, прокси и сандбокс у него общие с собственным харнесом ([ADR-0016](docs/adr/0016-hermes-wrapper.md)). Ограничения монтирования и причины выбора транспорта описаны в [ADR-0010](docs/adr/0010-local-workdir.md).

## Запуск с готовым VPS

```sh
uv run --frozen --group gui python -m client.remote user@server --model deepseek
```

Эта команда запускает Qt на Mac и подключает его к удалённому gateway через SSH. Папку выбирают в окне. [Клиент](client/README.md) · [Развёртывание на VPS с нуля](docs/deploy-vps.md)

## Локальный запуск

На Mac откройте Docker Desktop. В терминале из корня проекта выполните:

```bash
make start
```

Команда устанавливает зависимости окна через uv, поднимает сервер в Docker Compose и открывает чат. Docker запускает изолированные контейнеры для работы с файлами. Сама модель отвечает по API.

При первой установке нужны Git, Make, uv и Docker Compose v2. Скопируйте `.env.example` в `.env` и укажите в нём ключи `DEEPSEEK_API_KEY` и `QWEN_API_KEY` для нужных моделей. Ключи получает только llm-proxy. Для существующей настройки того же провайдера подходит его `LLM_API_KEY`.

## Клиент

1. В поле **«Модель чата»** выберите DeepSeek Flash или Qwen. Можно сразу открыть окно с выбранной моделью командой `make start MODEL=qwen` или `make start MODEL=deepseek`.
2. Нажмите **«Выбрать папку…»**, укажите папку и нажмите **«Подключить чат»**. Локальный клиентский токен заполняется автоматически (`local-dev-token` по умолчанию).
3. Для демонстрации создайте в выбранной папке `note.txt` с текстом `original` и попросите «Замени original на changed в note.txt». Разрешите запись и откройте файл на Mac.
4. Для смены модели нажмите **«Новый чат»**, выберите модель и подключитесь. Откроется пустая переписка с той же папкой. В журнале действий у каждого ответа указан идентификатор модели из API.

Журнал действий называет файлы и команды агента. Ответы агента показываются разметкой Markdown, формулы LaTeX — картинками; рассуждения модели и шаги инструментов — свёрнутыми блоками в ленте чата. История чата сохраняется на Mac в `~/.agent-runtime/history`, кнопка «Сохранить историю…» выгружает её в Markdown.

Закрытие окна завершает чат. После работы можно остановить локальный сервер командой `make down`.

Сборка приложения для macOS arm64 — `make build-client`. Результат — `dist/AgentRuntime.app`. [Клиент, CLI и headless-сценарий](client/README.md).

## Бенчмарк и сравнение пар

Набор — 39 задач: 24 курсовые атомарные, 3 курсовые составные, 8 своих вариантов, 3 задачи своей Б9 и своя составная C4. Каждая попытка идёт в новой папке и отдельной сессии. [Задачи и чекеры](docs/baf.md)

```sh
# С работающим обычным Compose: 39 задач × 3 повтора на выбранной модели, расходует API-бюджет
make baf BAF_ARGS="--model deepseek"

# Замеры среды с работающим Compose; исходные значения сохраняются в JSON
make bench-fs BENCH_ARGS="--repeat 30 --output results/fs.json"
make bench-sandbox BENCH_ARGS="--repeat 30 --output results/sandbox.json"

# Контрольная серия на удалённом стенде: один проход полного набора для одной пары.
# Нужны открытый SSH ControlMaster и проброс портов gateway и менеджера — порты стендов в README серии.
# Результат пишется в новый каталог: существующий файл раннер не перезаписывает.
ARE_BAF_HOST=user@server ARE_BAF_CONTROL=/tmp/master ARE_BAF_MODEL=deepseek \
HARNESS_TEST_URL=http://127.0.0.1:19890 SANDBOX_TEST_URL=http://127.0.0.1:19891 \
  sh results/2026-12-04-control/run.sh --suite full --output results/series-name/round-1.jsonl

# Сводка пары и матрица по всем собранным парам
python3 results/2026-11-18-deepseek-full/summarize.py results/2026-12-04-control/native-deepseek
python3 results/2026-12-04-control/compare.py results/2026-12-04-control
```

Условия контрольной серии — стенд, порядок пар, состояние канала и прогоны до исправления входов — в [README серии](results/2026-12-04-control/README.md). Серии до 3 декабря шли с другим правилом допусков и на других стендах; с контрольной они не сравниваются ([ADR-0017](docs/adr/0017-baf-approvals.md)).

## Тесты

| Команда из корня проекта | Что проверяет |
|---|---|
| `make test-unit` | Lock-файл, стиль и unit-тесты |
| `make test-ci` | Отдельный Compose с mock LLM, unit, инфраструктура, mock UI, 11 smoke-задач, аварийный перезапуск и очистка |
| `HARNESS_TEST_URL=http://127.0.0.1:18080 make test-ci` | На Mac дополнительно выполняет три Qt-теста с настоящим сандбоксом, включая выбранную папку |

Для тестов нужны зависимости из `make setup-gui`. CI использует сценарные ответы модели. [Прогоны CI на main](https://github.com/HermanDp45/AgentRuntimeEnvironment/actions/workflows/ci.yml)

## Структура

- [client/](client/) — интерфейс, транспорт, экспорт папки. [services/](services/) — gateway, харнес, LLM-прокси и менеджер сандбоксов.
- [contracts/](contracts/) — версии и схемы протоколов. [tests/](tests/) — тесты компонентов, интерфейса и инфраструктуры.
- [baf/](baf/) — задания, фикстуры, чекеры и раннер. [bench/](bench/) — замеры среды. [results/](results/) — исходные данные и воспроизведение.
- [TASKS.md](TASKS.md) — выполненное и открытое с доказательствами. [docs/adr/](docs/adr/) — архитектурные решения.

## Модели

Собственный харнес и Hermes v0.23.4 измерены с `deepseek-ai/DeepSeek-V4.1-Flash-1017`; третья пара — с `Qwen/Qwen3.8-27B`, которая ниже порога курса по индексу Artificial Analysis. [Версии, рейтинг с датой и задержка шлюза](results/2026-12-04-control/models.md)
