# Проверка к финалу · 1 декабря

Ревизия `3c1b12f`, macOS arm64, Docker Desktop. Проверял агент. Использовались синтетические данные и mock LLM тестового Compose-проекта. [Выводы по заданию](../../docs/final-review.md).

| Прогон | Результат и исходные данные |
|---|---|
| `make test-ci` | 107 unit, 16 infra, 10 Qt, 3 пропуска Qt, 11/11 smoke, проверка SIGKILL и очистки. [Журнал](test-ci.log), [попытки](smoke.jsonl), [манифест](smoke.manifest.json). Два файла smoke перенесены сюда из каталога, указанного в журнале. |
| Qt с реальным Docker | Все 13 сценариев прошли. [Журнал](live-ui.log) |
| `make bench-fs`, `make bench-sandbox` | Каждая цель вернула код 2 и сообщение «ещё не реализовано». [Рецепты](../../Makefile#L90) |

Команды из корня проекта после подготовки зависимостей и образов:

```sh
make test-ci
(make up-test && HARNESS_TEST_URL=http://127.0.0.1:18080 make test-ui)
make down-test
```

Пересчёт четырёх кампаний без обращения к модели, из корня репозитория:

```sh
for series in results/2026-11-18-deepseek-full results/2026-11-29-hermes-vps results/2026-11-29-hermes-batch results/2026-11-29-hermes-close-rerun; do
  out=$(mktemp -d)
  cp "$series"/round-[123].jsonl "$series"/round-[123].manifest.json "$out/"
  python3 results/2026-11-18-deepseek-full/summarize.py "$out" &&
    cmp "$series/summary.json" "$out/summary.json" &&
    cmp "$series/full.jsonl" "$out/full.jsonl" || exit 1
done
```

Все восемь сравнений совпали. В порядке команд получены 90, 36, 45 и 71 успешная попытка из 117.
