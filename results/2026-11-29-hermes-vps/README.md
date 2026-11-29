# Hermes и DeepSeek на удалённом сандбоксе

Клиент БАФ работает на Mac. Для каждой попытки он создаёт временную копию синтетической фикстуры, открывает её через тот же SSH/WebDAV-экспорт, что и Qt, и проверяет ответ в этой папке. Раннер одобряет только предусмотренные заданием пути записи и команды. Скрытые тесты сгенерированного кода исполняет отдельный сандбокс на том же VPS.

На Ubuntu 24.04 x86_64 запущен отдельный Compose-проект `are-hermes-baf`. В нём работают gateway, харнес с Python-обёрткой Hermes v0.23.4, LLM-прокси и менеджер сандбоксов. Профиль `deepseek` вызывает внешний API модели `deepseek-ai/DeepSeek-V4.1-Flash-1017`. На VPS около 2 ГБ RAM. Контрольные суммы 40 файлов серверных компонентов, контрактов, конфигурации и lock-файла совпали с рабочей копией на Mac.

[Пилот B1.1](pilot.jsonl) включал одобренную запись и проверку результата на Mac. Его данные хранятся отдельно от полной кампании. Для сопоставления результатов учитывайте, что первый полный прогон своего харнеса использовал Docker Desktop на Mac.

Первая параллельная серия остановлена из-за занятых обработчиков Hermes. Её 86 завершённых попыток сохранены в [interrupted](interrupted/) отдельно. После исправления обработчика опыт с закрытием Unix-сокета подтвердил освобождение слота за 0,313 с. В отдельном запуске настоящего окна Qt без вывода на экран пользовательский сценарий показал diff, принял одобрение записи и включил «Думаю». Запуск вернул `ok`, файл на Mac прошёл проверку после закрытия окна. При повторном запросе списка файлов Qt получил HTTP 503. [Освобождение процесса](release.json) · [Результат в Qt](qt-pilot.json)

## Итоговый прогон

Итоговая серия содержит 117 уникальных запусков на 39 задачах. В трёх проходах получено 11, 13 и 12 успехов, всего 36/117 (30,8%). Из остальных попыток 66 вернули `hermes_incomplete`, 3 — `invalid_model_reply`, в 11 чекер отклонил содержимое, у одной закрытие сессии не подтвердилось. Профиль DeepSeek задан всем сессиям. Идентификатор модели записан у 66 попыток, где раннер получил событие принятого ответа; для остальных 51 поле пусто. Учтено 531 417 входных и 22 802 выходных токена. Медианное время с учётом подключения и закрытия — 45,649 с. [Все попытки](full.jsonl) · [Сводка по БАФ](summary.json) · [Версии и хеши серверной сборки](server.json)

Перед остановкой Compose оставался один контейнер сессии, рабочие каталоги и SSH-сокеты уже были освобождены. После штатного завершения экспериментального стека на VPS осталось ноль его сессионных контейнеров и ноль записей в /run/are-workdirs. Основной gateway вернул HTTP 200.

## Воспроизведение

На [подготовленном VPS](../2026-11-25-stream/README.md) из каталога серверной копии проекта:

```sh
export GATEWAY_PORT=19896 SANDBOX_MANAGER_PORT=19897
docker compose -p are-hermes-baf --env-file /opt/are-checkpoint/runtime.env \
  -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml \
  -f services/harness/hermes/compose.yml up --build -d --wait
```

На Mac из корня проекта с окружением `.venv` задайте в `ARE_BAF_HOST` пользователя и адрес VPS. Указанные порты должны быть свободны на обеих машинах. Ноутбук и SSH-соединение должны оставаться активными до конца эксперимента.

```sh
export ARE_BAF_HOST=user@server
export ARE_BAF_CONTROL="$(mktemp -d)/master"
export HARNESS_TEST_URL=http://127.0.0.1:19896 SANDBOX_TEST_URL=http://127.0.0.1:19897
ssh -M -fNT -S "$ARE_BAF_CONTROL" -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
  -L 127.0.0.1:19896:127.0.0.1:19896 -L 127.0.0.1:19897:127.0.0.1:19897 "$ARE_BAF_HOST"
script=results/2026-11-29-hermes-vps/run.sh
out=$(mktemp -d)
sh "$script" --task B1.1 --output "$out/pilot.jsonl"
for round in 1 2 3; do
  sh "$script" --suite full --output "$out/round-$round.jsonl" > "$out/round-$round.log" 2>&1 &
done
wait
python3 results/2026-11-18-deepseek-full/summarize.py "$out"
ssh -S "$ARE_BAF_CONTROL" -O exit "$ARE_BAF_HOST"
```

Для остановки на VPS повторите команду Compose с теми же файлами и именем проекта, заменив `up --build -d --wait` на `down -v`.

Отдельные проверки выполняются на свободном стеке. На Mac с открытым SSH-соединением и заданными переменными из примера:

```sh
dir=results/2026-11-29-hermes-vps
ssh -S "$ARE_BAF_CONTROL" "$ARE_BAF_HOST" \
  'docker exec -i are-hermes-baf-hermes-1 /opt/hermes/.venv/bin/python -' < "$dir/check_release.py"
QT_QPA_PLATFORM=offscreen PYTHONPATH=. .venv/bin/python "$dir/qt_pilot.py"
```
