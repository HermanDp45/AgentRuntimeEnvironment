"""Матрица «БАФ × пара» по сериям одного стенда: успехи, разброс, время, токены и отказы.

    python3 results/2026-12-04-control/compare.py results/2026-12-04-control

Серии должны быть собраны summarize.py (full.jsonl и summary.json в каталоге пары).
Результат: matrix.md со таблицами для отчёта и matrix.json с теми же числами.
"""

import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

PAIRS = [
    ("native-deepseek", "Свой + DeepSeek"),
    ("native-qwen27b", "Свой + Qwen3.8-27B"),
    ("hermes-deepseek", "Hermes + DeepSeek"),
    ("hermes-qwen27b", "Hermes + Qwen3.8-27B"),
]
DECOMPOSITION = {
    "C1": "Б2 → Б1 → Б7 → Б4 → Б5",
    "C2": "Б2 → Б8 → Б7 → Б3",
    "C3": "Б1 → Б6 → Б5 → Б4",
    "C4": "Б1 → Б9 → Б7 → Б3",
}


def percentile(values, share):
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = int(position)
    return ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (
        position - low
    )


def wilson(passed, total, z=1.96):
    """95% доверительный интервал доли успехов (Вильсон)."""
    share = passed / total
    centre = share + z**2 / (2 * total)
    half = z * math.sqrt(share * (1 - share) / total + z**2 / (4 * total**2))
    low, high = (centre - half) / (1 + z**2 / total), (centre + half) / (1 + z**2 / total)
    return round(100 * low, 1), round(100 * high, 1)


def task_key(task):
    head, _, tail = task.partition(".")
    return head, int(tail) if tail.isdigit() else 0, task


def load(root, name):
    folder = root / name
    path = folder / "full.jsonl"
    if not path.exists():
        return None
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    tasks = json.loads((folder / "round-1.manifest.json").read_text())["tasks"]
    by_task = {}
    for row in rows:
        by_task.setdefault(row["task_id"], []).append(row)
    return {"rows": rows, "tasks": tasks, "by_task": by_task}


def cell(rows):
    return f"{sum(row['pass'] for row in rows)}/{len(rows)}"


def denied_command(row):
    return any(a["kind"] == "RunCommand" and not a["approved"] for a in row["approvals"])


def thousands(number):
    return f"{number:,}".replace(",", " ")


HEADER = (
    "| Пара | Успехи по проходам, из 39 | Всего | Доля и 95% интервал | "
    "Время попытки, медиана / p95, с | Токены, вход / выход | Отказы в командах | "
    "Транспортных сбоев | Доля без них |"
)


def overview(root, series):
    lines = [HEADER, "|---|---|---:|---|---|---|---:|---:|---|"]
    numbers = {}
    for name, label in PAIRS:
        data = series.get(name)
        if data is None:
            continue
        rows = data["rows"]
        passed = sum(row["pass"] for row in rows)
        by_round = [sum(r["pass"] for r in rows if r["repeat"] == n) for n in (1, 2, 3)]
        seconds = [row["seconds"] for row in rows]
        denied = sum(denied_command(row) for row in rows)
        low, high = wilson(passed, len(rows))
        # Канал клиента обрывает часть попыток до чекера; доля без них показывает,
        # что измерялось бы при устойчивом канале, и приводится рядом с основной.
        transport = sum(row["outcome"] == "transport" for row in rows)
        reached = len(rows) - transport
        numbers[name] = {
            "passed": passed,
            "n": len(rows),
            "by_round": by_round,
            "share": round(100 * passed / len(rows), 1),
            "wilson95": [low, high],
            "transport_attempts": transport,
            "share_without_transport": round(100 * passed / reached, 1),
            "wilson95_without_transport": wilson(passed, reached),
            "median_s": round(statistics.median(seconds), 3),
            "p95_s": round(percentile(seconds, 0.95), 3),
            "tokens_in": sum(row["tokens_in"] for row in rows),
            "tokens_out": sum(row["tokens_out"] for row in rows),
            "outcomes": dict(Counter(row["outcome"] for row in rows)),
            "denied_command_attempts": denied,
            "hidden_wait_attempts": sum("hidden_waits" in row for row in rows),
            "session_wait_attempts": sum("session_wait_s" in row for row in rows),
            "models": sorted({row["model"] for row in rows if row.get("model")}),
            "harnesses": sorted({row["harness"] for row in rows if row.get("harness")}),
        }
        stats = numbers[name]
        lines.append(
            f"| {label} | {' / '.join(map(str, by_round))} | {passed}/{len(rows)} | "
            f"{stats['share']}% ({low}–{high}) | "
            f"{stats['median_s']:.3f} / {stats['p95_s']:.3f} | "
            f"{thousands(stats['tokens_in'])} / {thousands(stats['tokens_out'])} | {denied} | "
            f"{stats['transport_attempts']} | {stats['share_without_transport']}% "
            f"({stats['wilson95_without_transport'][0]}–{stats['wilson95_without_transport'][1]}) |"
        )
    return numbers, lines


def matrix(tasks, series):
    lines = [
        "| Задача | " + " | ".join(label for name, label in PAIRS if name in series) + " |",
        "|---|" + "---:|" * len(series),
    ]
    for task in sorted(tasks, key=task_key):
        cells = [
            cell(series[name]["by_task"][task])
            for name, _ in PAIRS
            if name in series and task in series[name]["by_task"]
        ]
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    return lines


def groups(tasks, series):
    lines = [
        "| Группа | " + " | ".join(label for name, label in PAIRS if name in series) + " |",
        "|---|" + "---:|" * len(series),
    ]
    names = ("Б1", "Б2", "Б3", "Б4", "Б5", "Б6", "Б7", "Б8", "Б9", "С1", "С2", "С3", "С4")
    for group in names:
        prefix = "B" + group[1:] if group[0] == "Б" else group
        wanted = [task for task in tasks if task.split(".")[0] == prefix]
        cells = [
            cell([row for task in wanted for row in series[name]["by_task"].get(task, [])])
            for name, _ in PAIRS
            if name in series
        ]
        label = group + (f" ({DECOMPOSITION[group]})" if group in DECOMPOSITION else "")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return lines


def rate(rows, prefix):
    """Успехи и число попыток группы задач, например B2."""
    group = [row for row in rows if row["task_id"].split(".")[0] == prefix]
    return sum(row["pass"] for row in group), len(group)


def composites(series):
    """Составные задачи: наблюдение против произведения долей звеньев и причины отказов."""
    lines = [
        "| Пара | Задача | Доли успехов звеньев цепи | Произведение | Наблюдение | "
        "Причины отказов |",
        "|---|---|---|---:|---:|---|",
    ]
    numbers = {}
    for name, label in PAIRS:
        if name not in series:
            continue
        rows = series[name]["rows"]
        numbers[name] = {}
        for task, chain in DECOMPOSITION.items():
            observed = [row for row in rows if row["task_id"] == task]
            if not observed:
                continue
            links, expected = [], 100.0
            for link in chain.split(" → "):
                passed, total = rate(rows, "B" + link[1:])
                expected *= passed / total
                links.append(f"{link} {passed}/{total}")
            done = sum(row["pass"] for row in observed)
            reasons = Counter(row["reason"][:70] for row in observed if not row["pass"])
            numbers[name][task] = {
                "links": links,
                "expected_pct": round(expected, 1),
                "observed": f"{done}/{len(observed)}",
                "reasons": dict(reasons),
            }
            why = "; ".join(f"{reason} ×{count}" for reason, count in reasons.most_common(2))
            lines.append(
                f"| {label} | {task} | {' → '.join(links)} | {expected:.0f}% | "
                f"{done}/{len(observed)} | {why or '—'} |"
            )
    return numbers, lines


def failures(series):
    """Причины отказов по парам: исход и первые слова причины."""
    lines = ["| Пара | Исход | Число попыток | Частые причины |", "|---|---|---:|---|"]
    for name, label in PAIRS:
        if name not in series:
            continue
        failed = [row for row in series[name]["rows"] if not row["pass"]]
        for outcome, count in Counter(row["outcome"] for row in failed).most_common():
            reasons = Counter(row["reason"][:70] for row in failed if row["outcome"] == outcome)
            top = "; ".join(f"{reason} ×{times}" for reason, times in reasons.most_common(3))
            lines.append(f"| {label} | {outcome} | {count} | {top} |")
    return lines


def main(root):
    root = Path(root)
    series = {name: load(root, name) for name, _ in PAIRS}
    series = {name: data for name, data in series.items() if data}
    if not series:
        raise SystemExit("Нет собранных серий: сначала summarize.py для каждой пары")
    tasks = next(iter(series.values()))["tasks"]
    numbers, table = overview(root, series)
    basis, composite_table = composites(series)
    lines = [
        "# Матрица «БАФ × пара» на одном стенде",
        "",
        "В ячейках — успешные попытки из трёх. Стенд один: папка и клиент на Mac, "
        "сервисы и сандбоксы на VPS.",
        "",
        *table,
        "",
        "## Группы задач",
        "",
        *groups(tasks, series),
        "",
        "## Составные задачи и звенья цепи",
        "",
        "Произведение — ожидаемая доля успехов, если звенья независимы. Причины отказов — "
        "первые слова вердикта чекера или код исхода.",
        "",
        *composite_table,
        "",
        "## Все задачи",
        "",
        *matrix(tasks, series),
        "",
        "## Причины отказов",
        "",
        *failures(series),
        "",
    ]
    (root / "matrix.md").write_text("\n".join(lines), encoding="utf-8")
    (root / "matrix.json").write_text(
        json.dumps(
            {
                "pairs": numbers,
                "composites": basis,
                "tasks": {
                    task: {
                        name: cell(series[name]["by_task"][task])
                        for name in series
                        if task in series[name]["by_task"]
                    }
                    for task in tasks
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print("\n".join(table))


if __name__ == "__main__":
    main(sys.argv[1])
