# Сценарий демо на сборке 5 декабря

5 декабря 2026, 20:32 UTC. Стек демо `are-checkpoint` на VPS пересобран из ревизии `4e915c2`:
в ней появились история чата на клиенте, путь к файлу в событиях инструмента и журнал действий
с командами. Скрипт [check.py](../2026-12-04-demo/check.py) проходит шаги 2–7
[сценария демо](../../docs/demo.md) через тот же gateway, что и окно Qt: папка на Mac подключена
обратным SSH-каналом, модель — DeepSeek V4.1 Flash, подтверждения выдаёт скрипт с паузой 1 с.
Проверял агент; окно Qt этим прогоном не проверяется — кнопки, журнал и файл истории остаются
для проверки студентом.

| Шаг сценария | Что проверено на сервере и на Mac | Итог |
|---|---|---|
| 2. Подключить папку | контейнер сессии `are-are-checkpoint-<hex>`; точка монтирования rclone FUSE с флагом `ro` | пройдено |
| 3. Прочитать, показать командой, заменить | задача завершена со статусом `ok`; на Mac и в `/work/notes.txt` — `changed` | пройдено |
| 4. Правка на Mac видна агенту | в файл дописана строка `added on mac`; следующий ответ агента приводит обе строки файла | пройдено |
| 5. Изоляция | `docker inspect`: `none true 1073741824 1000000000 128`; команда агента и прямой запуск из контейнера: `OSError: [Errno 101] Network is unreachable` | пройдено |
| 6. Отмена | `sleep 60` отменён после подтверждения: итог `cancelled`, процесса `sleep` в контейнере нет, контейнер сессии жив | пройдено |
| 7. Закрыть окно | контейнеров проекта нет — ни по имени, ни по метке владельца; точка монтирования удалена; файлы на Mac остались | пройдено |

Четыре задачи шли 28, 24, 17 и 7 с. События инструмента в [result.json](result.json) содержат
`path` у файловых операций — семь событий, включая чтение прежней версии файла для diff; в
прогоне 4 декабря этого поля не было. [trace.jsonl](trace.jsonl) — трейс сессии с сервера,
56 записей.

## Состояние сервера

Сервер перезагружен 5 декабря около 20:19 UTC. После перезагрузки не работал ни один стек, а
каталог `/run/are-workdirs` (tmpfs) отсутствовал — он пересоздан с правами 0700. Часовой пояс
сервера теперь Europe/Berlin, часы синхронизированы; контейнеры пишут время в UTC.

- Копия ревизии — `/opt/are-final-4e915c2`, 51 файл (`git archive`); стек собран командой из
  [подготовки VPS](../2026-11-25-stream/README.md). Прежняя копия `/opt/are-final-dbbf7e7`
  сохранена.
- [check_sources.py](check_sources.py): исходники в контейнерах gateway (2 файла), harness (17),
  sandbox-manager (14), llm-proxy (3) и в образе сандбокса (3) совпадают с ревизией по SHA-256 —
  39 из 39. Контроль против `dbbf7e7` отмечает ровно изменённые 5 декабря файлы: `loop.py`,
  `tools.py` и `contracts/README.md`.
- Стеки измерений `are-final-native` и `are-final-hermes` после перезагрузки не запускались.

## Воспроизведение

```sh
export ARE_BAF_HOST=user@server ARE_BAF_CONTROL=/path/to/master ARE_BAF_MODEL=deepseek
# порт 18080 демо-стека проброшен на Mac; CLIENT_TOKEN — клиентский токен gateway
PYTHONPATH=. uv run --frozen --offline python results/2026-12-04-demo/check.py \
  http://127.0.0.1:18080 results/2026-12-05-demo
PYTHONPATH=. uv run --frozen --offline python results/2026-12-05-demo/check_sources.py \
  4e915c2 are-checkpoint
```

Пересборка стека из другой ревизии — копия дерева на сервере и Compose:

```sh
# на Mac: точная копия ревизии, без лишних файлов рабочего дерева
git archive <ревизия> pyproject.toml uv.lock services contracts docker-compose.yml |
  ssh user@server 'install -d /opt/are-final-<ревизия> && tar -x -C /opt/are-final-<ревизия>'
# на сервере
install -d -m 700 /run/are-workdirs
cd /opt/are-final-<ревизия> && docker compose --env-file /opt/are-checkpoint/runtime.env \
  -p are-checkpoint -f docker-compose.yml -f services/sandbox-manager/compose.remote.yml \
  up -d --build --wait
```
