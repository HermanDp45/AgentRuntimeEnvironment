# Развёртывание на VPS с нуля

Инструкция для человека, у которого есть только репозиторий: подготовить Linux-сервер, один раз
запустить на нём харнес и подключиться к нему окном чата с Mac. Клиент и папка остаются на Mac,
gateway, харнес, LLM-прокси, менеджер сандбоксов и сандбоксы работают на сервере
([ADR-0015](adr/0015-remote-workdir.md)).

На сервере заранее делают четыре вещи: ставят пакеты (шаг 1), кладут копию проекта и помощников
для папки (шаг 2), ключи моделей и токен клиента (шаг 3), запускают стек (шаг 4). Дальше стек
работает до перезагрузки сервера, клиент только подключается по SSH (шаг 5).

## Что нужно

- Сервер: Ubuntu 24.04, 1 vCPU, 2 ГБ RAM, от 10 ГБ свободного диска (на проверенном хосте 30 ГБ,
  шесть сборок разных стеков заняли 11 ГБ), доступ по SSH под root. Наружу открыт только SSH:
  стек слушает loopback.
- Mac: Git и Make (`xcode-select --install`), uv (`brew install uv`). Docker на Mac не нужен.
- Ключи моделей: ключ шлюза курса для DeepSeek и токен AIRI для Qwen. Их получает владелец
  развёртывания, в репозитории их нет. Токен AIRI действует 30 дней.

Пути `/opt/are-checkpoint/bin`, `/opt/are-checkpoint/client-token` и `/run/are-workdirs` зашиты
в `client/remote.py`, `ssh_mount.py` и `compose.remote.yml`; права — как в командах ниже.
Работа под другим пользователем не проверялась.

## Подключение к серверу

Шаги 1–4 выполняют на сервере под root. Подключитесь к нему с Mac:

```sh
ssh root@<адрес VPS>
```

SSH спросит пароль root. При первом подключении он показывает отпечаток ключа хоста — сверьте
его с данными хостинга и ответьте `yes`.

Чтобы не вводить пароль при каждом подключении, один раз скопируйте на сервер ключ Mac.
Если ключа ещё нет, сначала создайте его:

```sh
ssh-keygen -t ed25519
ssh-copy-id root@<адрес VPS>
```

Если хостинг выдал файл ключа вместо пароля, подключайтесь командой
`ssh -i <файл ключа> root@<адрес VPS>`, а для клиента опишите сервер в `~/.ssh/config`:

```
Host <имя>
    HostName <адрес VPS>
    User root
    IdentityFile <файл ключа>
```

## Шаг 1. Пакеты

```sh
apt-get update && apt-get install -y docker.io docker-compose-v2 fuse3 git python3
systemctl enable --now docker
docker compose version                  # Docker Compose version 2.40.3 …
ls -l /dev/fuse                         # crw-rw-rw- … /dev/fuse
fusermount3 --version                   # fusermount3 version: 3.14.0
findmnt -n -o TARGET,PROPAGATION /run   # /run shared
```

Docker и Compose — пакеты Ubuntu из репозитория `universe`; на проверенном хосте он включён
в стандартных источниках. Если apt не находит пакеты, выполните
`add-apt-repository universe && apt-get update`. FUSE нужен, чтобы подключать папку Mac:
без `/dev/fuse` она не откроется в сандбоксе.

## Шаг 2. Копия проекта и помощники

```sh
git clone https://github.com/HermanDp45/AgentRuntimeEnvironment.git /opt/are-checkpoint/src
cd /opt/are-checkpoint/src
install -d -m 700 /opt/are-checkpoint/bin /run/are-workdirs
install -m 755 services/sandbox-manager/ssh_mount.py /opt/are-checkpoint/bin/ssh_mount.py
image=rclone/rclone:1.75.2@sha256:2687085f718d3c628f7fdfb77c52a1d344332aed543110bb88088f2c70d43eb5
docker pull "$image"
cid=$(docker create "$image" version)
docker cp "$cid:/usr/local/bin/rclone" /opt/are-checkpoint/bin/rclone
docker rm "$cid"
```

`git clone` создаёт и `src`, и недостающие каталоги выше, включая `/opt/are-checkpoint`,
с правами 0755. Существующий непустой каталог он не трогает и останавливается с ошибкой.

`ssh_mount.py` и rclone подключают папку Mac к сандбоксу, когда открывается чат. rclone достают
из закреплённого по digest образа. `/run/are-workdirs` лежит в tmpfs и после перезагрузки
исчезает — его создают заново.

## Шаг 3. Ключи моделей и токен клиента

```sh
(
  umask 077
  token=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
  printf '%s\n' "$token" > /opt/are-checkpoint/client-token
  cat > /opt/are-checkpoint/runtime.env <<EOF
GATEWAY_PORT=18080
SANDBOX_MANAGER_PORT=18081
LLM_PROVIDER_URL=https://litellm-backend.deeppavlov.ai
LLM_MODEL=deepseek-ai/DeepSeek-V4.1-Flash-1017
LLM_API_KEY=
DEEPSEEK_API_KEY=
QWEN_API_KEY=
QWEN_MODEL=Qwen/Qwen3.8-27B
CLIENT_TOKENS=$token
EOF
)
nano /opt/are-checkpoint/runtime.env
chmod 600 /opt/are-checkpoint/runtime.env
```

В редакторе заполните три значения. `CLIENT_TOKENS` уже содержит токен из `client-token`.

| Переменная | Что записать |
|---|---|
| `DEEPSEEK_API_KEY` | ключ шлюза курса `https://litellm-backend.deeppavlov.ai` — модель DeepSeek |
| `QWEN_API_KEY` | токен `https://inference.airi.net` — модель Qwen из `QWEN_MODEL` |
| `LLM_API_KEY` | тот же ключ шлюза курса: для сеанса без выбранного профиля, например `client.cli` |

Ключи остаются на сервере — их получает только контейнер LLM-прокси. Клиенту нужен лишь токен
из `client-token`.

## Шаг 4. Запуск стека

```sh
cd /opt/are-checkpoint/src
docker compose --env-file /opt/are-checkpoint/runtime.env -p are-checkpoint \
  -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml \
  up --build --wait
docker ps --format '{{.Names}}\t{{.Status}}'
curl -fsS http://127.0.0.1:18080/health
```

Команда собирает образы и ждёт готовности сервисов. В списке четыре сервиса `Up … (healthy)`
и `are-checkpoint-sandbox-image-1` со статусом `Exited (0)` — так и должно быть: этот контейнер
только собирает образ сандбокса. Порты 18080 и 18081 открыты на loopback сервера, `curl` печатает
ответ gateway.

Ключи проверяют одним вызовом модели через собранный стек, из корня копии проекта:

```sh
docker exec -i are-checkpoint-harness-1 python - deepseek --round-trip \
  < results/2026-11-25-stream/provider_probe.py
```

В ответе `"passed": true` и идентификатор модели. Для Qwen замените `deepseek` на `qwen`.
Если в ответе `"error": "llm_unavailable"`, провайдер отклонил запрос или недоступен: неверный
или истёкший ключ, сбой шлюза. LLM-прокси не передаёт ответ провайдера, поэтому причину смотрят
у провайдера. Пустой ключ прокси отмечает как `api_key_missing`.

## Шаг 5. Клиент на Mac

```sh
git clone https://github.com/HermanDp45/AgentRuntimeEnvironment.git
cd AgentRuntimeEnvironment
make setup-gui
uv run --frozen --group gui python -m client.remote root@<адрес VPS> --model deepseek
```

`make setup-gui` ставит Python 3.13 и Qt через uv. Приложение открывает SSH-туннель до gateway,
читает `client-token` по SSH и запускает окно; в нём выбирают папку и нажимают «Подключить чат».
Для Qwen укажите `--model qwen`.

Клиент подключается тем же SSH. Пароль root он спросит, если ключ не скопирован. Если это первое
подключение с этого Mac, он покажет отпечаток ключа хоста — сверьте его с выводом
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` на сервере. Для сервера из `~/.ssh/config`
укажите `<имя>` вместо `root@<адрес VPS>`.

Дальше: [сценарий проверки по шагам](demo.md) · [клиент и CLI](../client/README.md)

## Раннер БАФ на этом стеке

Стек должен работать. Раннер и папки задач остаются на Mac, на сервер идут только запросы.
Команды выполняют из корня репозитория на Mac; задачи и чекеры описаны в [docs/baf.md](baf.md).

```sh
# 1. SSH-мастер с пробросом портов стека
ssh -M -S "$PWD/artefacts/baf-master" -fNT -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18080:127.0.0.1:18080 -L 127.0.0.1:18081:127.0.0.1:18081 root@<адрес VPS>

# 2. Переменные: профиль тот, в котором записана ваша модель
export ARE_BAF_HOST=root@<адрес VPS> ARE_BAF_CONTROL="$PWD/artefacts/baf-master"
export HARNESS_TEST_URL=http://127.0.0.1:18080 SANDBOX_TEST_URL=http://127.0.0.1:18081
export ARE_BAF_MODEL=deepseek

# 3. Запуск: одна задача, smoke из 11 задач или все 39 задач × 3 прохода
out="artefacts/baf/$(date +%Y%m%d-%H%M%S)"
sh baf/run-remote.sh --task B1.1 --output "$out/B1.1.jsonl"
sh baf/run-remote.sh --output "$out/smoke.jsonl"
for round in 1 2 3; do
  sh baf/run-remote.sh --suite full --output "$out/full/round-$round.jsonl" &
done; wait
python3 results/2026-11-18-deepseek-full/summarize.py "$out/full"

# 4. Закрыть мастер
ssh -S "$PWD/artefacts/baf-master" -O exit root@<адрес VPS>
```

Начните с одной задачи: при неверном ключе упадёт она, а не все 117 попыток. Каждая попытка
печатает вердикт. Результаты пишутся в `artefacts/` (вне git); существующий файл раннер
не перезаписывает. `summarize.py` ждёт три файла `round-1..3.jsonl` в одном каталоге и пишет
туда же `summary.json`. Mac и SSH-сессия должны работать до конца прогона, окно чата на это время
закройте. Три параллельных прохода заняли около 30 минут на DeepSeek и около часа на Qwen
([условия серии](../results/2026-12-04-control/README.md)).

## После перезагрузки сервера

Контейнеры не запускаются сами, а `/run/are-workdirs` исчезает:

```sh
install -d -m 700 /run/are-workdirs
cd /opt/are-checkpoint/src
docker compose --env-file /opt/are-checkpoint/runtime.env -p are-checkpoint \
  -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml up -d --wait
```

## Остановка

Закройте окно чата и выполните на сервере команду запуска с `down` вместо `up`:

```sh
cd /opt/are-checkpoint/src
docker compose --env-file /opt/are-checkpoint/runtime.env -p are-checkpoint \
  -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml down
```

`down` останавливает и удаляет контейнеры стека и его сеть; образы, ключи и копия проекта
остаются. Включить стек обратно можно командой из раздела «После перезагрузки сервера».

`stop` вместо `down` только останавливает контейнеры, не удаляя их; обратно — та же команда
с `start`.

Контейнеров сессий после закрытого окна не остаётся — команда ниже печатает пустой вывод:

```sh
docker ps -a --filter label=are.owner=are-checkpoint --format '{{.Names}}'
```

## Проверка инструкции

Стек на новом Ubuntu VPS развёрнут агентом 25 ноября
([запись](../results/2026-11-25-stream/README.md)); инструкция собрана из команд той настройки
и состояния хоста. 6 декабря шаги 1–4 сверены с этим хостом (только чтение): пакеты Ubuntu,
права файлов, ответы `/health`; сервер видит репозиторий на GitHub. На чистой машине инструкция
целиком не пройдена — отметки в [TASKS.md](../TASKS.md).

Остановка и повторный запуск (`down`, `stop`, `start`, команда после перезагрузки) проверены
6 декабря локально в Docker Desktop на том же `docker-compose.yml`, но с тестовым файлом Compose,
не с `compose.remote.yml`: после запуска все сервисы healthy, `/health` — 200, после `down`
контейнеров и сетей не остаётся, образы остаются.

Раздел «Раннер БАФ на этом стеке» собран из `baf/run-remote.sh`, флагов раннера и README серии;
на VPS из этой инструкции он не запускался.
