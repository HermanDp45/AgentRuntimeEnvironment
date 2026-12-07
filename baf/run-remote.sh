#!/bin/sh
# Раннер БАФ на удалённом стенде: папка и раннер — на клиенте, gateway, харнес,
# прокси и сандбоксы — на сервере. Пара задаётся адресом стенда и профилем модели.
# Запуск из корня репозитория, переменные и проброс портов — в README раздела «Бенчмарк».
#   ARE_BAF_HOST=user@server ARE_BAF_CONTROL=/tmp/master ARE_BAF_MODEL=deepseek \
#   HARNESS_TEST_URL=http://127.0.0.1:19890 SANDBOX_TEST_URL=http://127.0.0.1:19891 \
#     sh baf/run-remote.sh --suite full --output results/series-name/round-1.jsonl
set -eu
: "${ARE_BAF_HOST:?SSH destination}"
: "${ARE_BAF_CONTROL:?SSH master socket}"
: "${HARNESS_TEST_URL:?Forwarded gateway URL}"
export SANDBOX_TEST_URL="${SANDBOX_TEST_URL:?Forwarded sandbox-manager URL}"
: "${ARE_BAF_MODEL:?deepseek or qwen}"
CLIENT_TOKEN=$(ssh -S "$ARE_BAF_CONTROL" -o BatchMode=yes -- "$ARE_BAF_HOST" \
  'cat /opt/are-checkpoint/client-token')
export CLIENT_TOKEN
exec .venv/bin/python -m baf.runner --url "$HARNESS_TEST_URL" \
  --ssh "$ARE_BAF_HOST" --ssh-control "$ARE_BAF_CONTROL" \
  --model "$ARE_BAF_MODEL" --mount "$@"
