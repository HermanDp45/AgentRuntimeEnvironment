#!/bin/sh
# Один проход полного набора на удалённом стенде: папка и раннер — на клиенте,
# gateway, харнес, прокси и сандбоксы — на сервере. Пара задаётся адресом стенда
# (свой харнес или Hermes) и профилем модели.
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
