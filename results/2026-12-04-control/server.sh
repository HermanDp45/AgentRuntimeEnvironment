#!/bin/sh
# Состояние сервера после серии: счётчики gateway, образы стека и очистка сессий.
# Запускается на VPS из корневого каталога: server.sh <compose-проект> <порт gateway>
set -eu
project=$1
port=$2
echo '{"project": "'"$project"'", "date": "'"$(date -u +%Y-%m-%dT%H:%M:%SZ)"'"}'
echo '--- gateway counters ---'
docker logs "$project-gateway-1" 2>&1 | grep -oE '"(POST|GET) /v0/[a-z]+[^ "]* HTTP/[0-9.]+" [0-9]+' |
  sed -E 's#/v0/runs/[^ ]+ #/v0/runs/{id} #; s#/v0/sessions/[^ ]+ #/v0/sessions/{id} #' |
  sort | uniq -c | sort -rn
echo '--- manager 409 ---'
docker logs "$project-sandbox-manager-1" 2>&1 | grep -cE '"POST /v0/provision HTTP/[0-9.]+" 409' || true
echo '--- images ---'
docker images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}' | grep "^$project-" | sort
echo '--- containers ---'
docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.Names}} {{.Status}}'
echo "session containers: $(docker ps -a --filter label=are.owner="$project" --format '{{.Names}}' | grep -vc -- '-gateway-\|-harness-\|-llm-proxy-\|-sandbox-manager-\|-hermes-' || true)"
echo "workdir entries: $(ls /run/are-workdirs | wc -l)"
echo '--- listeners ---'
ss -ltnH | awk '{print $4}' | grep -E "[:.]($port|$((port + 1)))$" | sort -u
echo '--- host ---'
echo "cpu: $(nproc), kernel $(uname -r), $(. /etc/os-release; echo "$PRETTY_NAME")"
free -m | sed -n '2p'
