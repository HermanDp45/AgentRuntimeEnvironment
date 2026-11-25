# Стриминг, удалённая папка и пилот Hermes

25 ноября 2026. Проверял агент. Клиент на macOS, удалённый хост Ubuntu 24.04 x86_64 с FUSE, Docker 29.1.3 и Compose 2.40.3. На сервере около 2 ГБ RAM. Для файловых проверок создавались временные каталоги с синтетическим текстом.

| Проверка | Свидетельство |
|---|---|
| Ранний вызов DeepSeek | [Первая ошибка](deepseek.json). После finish_reason шлюз передал usage с пустой delta. Исправленный парсер собрал фрагменты инструмента и сохранил статистику. [Повтор](deepseek-tool.json) |
| Модели на VPS | [DeepSeek](deepseek-round-trip.json) и [Qwen](qwen-round-trip.json). Команда просит выполнить искусственный get_number(7), передаёт результат модели и получает финальный текст. В данных сохраняются канал, число символов и время получения фрагмента |
| Смена Qwen | Старый профиль 235B вернул [ошибку](vps-qwen.json). AIRI ответил HTTP 200 на список моделей, прежний ID отсутствовал. Для VPS отдельно задан Qwen/Qwen3.8-27B. DeepSeek передаёт рассуждения в reasoning_content, AIRI — в reasoning |
| Mac → удалённый сандбокс | [Два Qt-теста](remote-ui.txt) на mock LLM. Чтение, diff, одобренная запись, запрет записи shell, защита .git, обновление списка после переименования |
| Обрыв при открытой сессии | [Результат](disconnect.json). После отключения экспорта чтение завершилось ошибкой, исходник сохранился. Новый чат увидел локальную правку. После закрытия обе точки монтирования и оба сокета удалены |
| Hermes | [Пилот B1.1](hermes-final.jsonl), [манифест](hermes-final.manifest.json), [инфраструктурные тесты](hermes-infra.txt). Официальный Hermes v0.23.4, mock LLM, настоящий сандбокс. Это проверка совместимости, кампания качества остаётся в C3-02 |
| Общая регрессия | [Лог make test-ci](test-ci.txt). В этой команде live-тесты GUI требуют отдельного HARNESS_TEST_URL. Два теста выбранной папки дополнительно запущены против VPS |

## Подготовка отдельного Linux-хоста

Нужны Docker Engine, Compose v2, /dev/fuse и fusermount3. На проверенном хосте /run имеет shared propagation. Из корня серверной копии проекта выполните:

```sh
install -d -m 700 /opt/are-checkpoint/bin /run/are-workdirs
install -m 755 services/sandbox-manager/ssh_mount.py /opt/are-checkpoint/bin/ssh_mount.py
image=rclone/rclone:1.75.2@sha256:2687085f718d3c628f7fdfb77c52a1d344332aed543110bb88088f2c70d43eb5
docker pull "$image"
cid=$(docker create "$image" version)
docker cp "$cid:/usr/local/bin/rclone" /opt/are-checkpoint/bin/rclone
docker rm "$cid"
```

На VPS ключи и клиентский токен хранятся в /opt/are-checkpoint/runtime.env с правами 0600. Поля DEEPSEEK_API_KEY и QWEN_API_KEY относятся к разным провайдерам. QWEN_MODEL задаёт ID на AIRI. Для запуска без явного профиля используются LLM_PROVIDER_URL, LLM_MODEL и LLM_API_KEY. CLIENT_TOKENS содержит сгенерированный токен. Для SSH-клиента то же значение лежит отдельной строкой в /opt/are-checkpoint/client-token с правами 0600. Установлены GATEWAY_PORT=18080 и SANDBOX_MANAGER_PORT=18081. После перезагрузки перед запуском снова создайте /run/are-workdirs с правами 0700.

```sh
docker compose --env-file /opt/are-checkpoint/runtime.env -p are-checkpoint \
  -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml \
  up --build --wait
```

Чат открывается на Mac командой из [инструкции клиента](../../client/README.md). Ключи провайдеров в Qt не передаются. Для отдельного тестового запуска на синтетических данных добавьте `-f tests/infra/compose.yml` и используйте тестовый токен.

## Воспроизведение проверок

В рабочем каталоге проекта `make test-ci` запускает базовый стек. Для интеграции Hermes выполните отдельно:

```sh
export GATEWAY_PORT=19882 SANDBOX_MANAGER_PORT=19883
docker compose -p are-hermes-pilot -f docker-compose.yml -f tests/infra/compose.yml \
  -f services/harness/hermes/compose.yml up --build --wait
export HARNESS_TEST_URL=http://127.0.0.1:19882 SANDBOX_TEST_URL=http://127.0.0.1:19883
uv run --frozen pytest -q tests/infra/test_harness.py
CLIENT_TOKEN=fixture-client-token uv run --frozen python -m baf.runner \
  --url "$HARNESS_TEST_URL" --task B1.1 --output /tmp/hermes-pilot.jsonl
docker compose -p are-hermes-pilot -f docker-compose.yml -f tests/infra/compose.yml \
  -f services/harness/hermes/compose.yml down -v
```

Раннер создаёт новый файл результата. Для повторной команды используйте свободный путь. Для пилота с реальной моделью исключите тестовый Compose-файл и укажите серверную конфигурацию провайдера. При запуске такого пилота модель получит постановку задачи и prompt Hermes.

Для сквозного теста на VPS откройте SSH master и локальный проброс до порта 18080. Переменные ниже задают SSH-назначение и сокет этого соединения.

```sh
ssh -M -S "$ARE_TEST_SSH_CONTROL" -fNT -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:19886:127.0.0.1:18080 "$ARE_TEST_SSH_HOST"
export HARNESS_TEST_URL=http://127.0.0.1:19886 QT_QPA_PLATFORM=offscreen
export ARE_TEST_SSH_CONTROL ARE_TEST_SSH_HOST
# Тестовый стек с mock LLM и fixture-client-token
uv run --frozen --group gui pytest -q tests/ui/test_chat.py -k 'selected_folder_is_live or tracks_new_and_renamed'
# Штатный стек с закрытым client-token; модель для проверки обрыва не вызывается
PYTHONPATH=. uv run --frozen python results/2026-11-25-stream/disconnect.py \
  "$ARE_TEST_SSH_HOST" "$ARE_TEST_SSH_CONTROL" "$HARNESS_TEST_URL"
ssh -S "$ARE_TEST_SSH_CONTROL" -O exit "$ARE_TEST_SSH_HOST"
```

Для проверки живой модели из корня локального репозитория:

```sh
ssh "$ARE_TEST_SSH_HOST" 'docker exec -i are-checkpoint-harness-1 python - deepseek --round-trip' \
  < results/2026-11-25-stream/provider_probe.py
```

Для второго провайдера замените deepseek на qwen. Обе пробы используют синтетический инструмент. Полный GUI с данными выбранной папки проверялся на отдельном серверном стеке с mock LLM.
