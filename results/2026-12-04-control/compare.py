"""Матрица «БАФ × пара» по сериям одного стенда: успехи, разброс, время, токены и отказы.

    python3 results/2026-12-04-control/compare.py results/2026-12-04-control [--tree]

Серии должны быть собраны summarize.py (full.jsonl и summary.json в каталоге пары).
Результат: matrix.md со таблицами для отчёта и matrix.json с теми же числами.
Входы серий сверяются с ревизией, на которой серии шли: рабочее дерево меняется позже
серии, и его отличие не отменяет числа. --tree сверяет с рабочим деревом.
"""

import argparse
import hashlib
import io
import json
import math
import statistics
import subprocess
import tarfile
from collections import Counter
from pathlib import Path

REVISION = "dbbf7e7"
REPO = Path(__file__).resolve().parents[2]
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
            f"{stats['median_s']:.1f} / {stats['p95_s']:.1f} | "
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
        prefix = {"Б": "B", "С": "C"}[group[0]] + group[1:]
        wanted = [task for task in tasks if task.split(".")[0] == prefix]
        cells = [
            cell([row for task in wanted for row in series[name]["by_task"].get(task, [])])
            for name, _ in PAIRS
            if name in series
        ]
        label = group + (f" ({DECOMPOSITION[group]})" if group in DECOMPOSITION else "")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return lines


OUTCOME = {
    "check_failed": "чекер",
    "timeout": "таймаут",
    "model": "ответ модели",
    "transport": "транспорт",
    "http_error": "HTTP",
    "runner_error": "раннер",
    "stream_incomplete": "поток",
    "cleanup_error": "очистка",
}


def rate(rows, prefix):
    """Успехи и число попыток группы задач, например B2."""
    group = [row for row in rows if row["task_id"].split(".")[0] == prefix]
    return sum(row["pass"] for row in group), len(group)


def rus(task_id):
    """B2.2 → Б2.2: в таблицах идентификаторы задач пишутся по-русски."""
    return task_id.replace("B", "Б", 1)


def link_faults(rows, prefix):
    """Отказы звена: задачи с отказом чекера и задачи, оборванные до чекера."""
    failed = [row for row in rows if row["task_id"].split(".")[0] == prefix and not row["pass"]]
    checker = sorted({row["task_id"] for row in failed if row["outcome"] == "check_failed"})
    before = sorted(
        {
            (row["task_id"], OUTCOME.get(row["outcome"], row["outcome"]))
            for row in failed
            if row["outcome"] != "check_failed"
        }
    )
    return checker, before


def composites(series):
    """Составные задачи: наблюдение против произведения долей звеньев и причины отказов."""
    lines = [
        "| Пара | Задача | Доли успехов звеньев цепи | Произведение | Наблюдение | "
        "Причины отказов | Вывод |",
        "|---|---|---|---:|---:|---|---|",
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
            links, expected, checker, before = [], 100.0, [], []
            for link in chain.split(" → "):
                passed, total = rate(rows, "B" + link[1:])
                expected *= passed / total
                faults, breaks = link_faults(rows, "B" + link[1:])
                notes = [rus(task_id) for task_id in faults]
                notes += [f"{rus(task_id)}: {why}" for task_id, why in breaks]
                tag = f" [{'; '.join(notes)}]" if notes else ""
                links.append(f"{link} {passed}/{total}" + tag)
                checker += [link] if faults else []
                before += [link] if breaks else []
            done = sum(row["pass"] for row in observed)
            reasons = Counter(row["reason"][:70] for row in observed if not row["pass"])
            # Свойство базиса. Задача, оборванная до чекера (таймаут, транспорт, ответ
            # модели), говорит о среде или задержке, а не о способности; отказ по чекеру
            # объясним звеном, если в этой же серии звено падало тоже по чекеру.
            fell = sorted(
                {OUTCOME.get(row["outcome"], row["outcome"]) for row in observed if not row["pass"]}
            )
            if done == len(observed):
                verdict = "звенья и задача пройдены"
                if checker or before:
                    verdict = "задача пройдена, звено падало: " + ", ".join(
                        (["чекер"] if checker else []) + (["до чекера"] if before else [])
                    )
            elif fell != ["чекер"]:
                verdict = "отказ задачи до чекера: " + ", ".join(fell)
                if checker:
                    verdict += "; звено падало по чекеру"
            elif checker:
                verdict = "отказ объясним звеном " + ", ".join(checker)
            else:
                verdict = "отказ не объяснён звеньями"
            numbers[name][task] = {
                "links": links,
                "expected_pct": round(expected, 1),
                "observed": f"{done}/{len(observed)}",
                "reasons": dict(reasons),
                "checker_links": checker,
                "interrupted_links": before,
                "verdict": verdict,
            }
            why = "; ".join(f"{reason} ×{count}" for reason, count in reasons.most_common(2))
            lines.append(
                f"| {label} | {task} | {' → '.join(links)} | {expected:.0f}% | "
                f"{done}/{len(observed)} | {why or '—'} | {verdict} |"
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


def revision_files(revision, repo=REPO):
    """SHA-256 файлов ревизии по git archive: рабочее дерево и индекс не читаются."""
    archive = subprocess.run(
        ["git", "archive", revision], cwd=repo, check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {
            member.name: hashlib.sha256(tar.extractfile(member).read()).hexdigest()
            for member in tar.getmembers()
            if member.isfile()
        }


def manifest_hashes(root, series):
    """inputs_sha256 всех манифестов серий: по одному на проход каждой пары."""
    return [
        json.loads(path.read_text(encoding="utf-8"))["inputs_sha256"]
        for name in series
        for path in sorted((root / name).glob("round-*.manifest.json"))
    ]


def inputs(hashes, files, revision):
    """Хеши входов во всех манифестах серий — между собой и против эталона files.

    files — путь → SHA-256 эталона; файла нет в эталоне — тоже отличие.
    """
    identical = all(hashes[0] == other for other in hashes)
    drift = sorted(path for path, digest in hashes[0].items() if files.get(path) != digest)
    if revision:
        same, differ = f"ревизией {revision}", f"ревизии {revision}"
    else:
        # С чем совпадают и от чего отличаются: падежи разные.
        same, differ = "рабочим деревом", "рабочего дерева"
    note = (
        f"Входы серий: {len(hashes[0])} файлов в {len(hashes)} манифестах; "
        + ("хеши во всех манифестах совпадают" if identical else "манифесты РАЗЛИЧАЮТСЯ")
        + (
            f" и совпадают с {same}."
            if not drift
            else f"; от {differ} отличаются: {', '.join(drift[:10])}."
        )
    )
    return {
        "revision": revision,
        "files": len(hashes[0]),
        "manifests": len(hashes),
        "identical": identical,
        "drift": drift,
    }, note


def main(root, use_tree=False):
    root = Path(root)
    series = {name: load(root, name) for name, _ in PAIRS}
    series = {name: data for name, data in series.items() if data}
    if not series:
        raise SystemExit("Нет собранных серий: сначала summarize.py для каждой пары")
    tasks = next(iter(series.values()))["tasks"]
    numbers, table = overview(root, series)
    hashes = manifest_hashes(root, series)
    if use_tree:
        files = {
            path: hashlib.sha256((REPO / path).read_bytes()).hexdigest()
            for path in hashes[0]
            if (REPO / path).is_file()
        }
        checked, note = inputs(hashes, files, None)
    else:
        checked, note = inputs(hashes, revision_files(REVISION), REVISION)
    basis, composite_table = composites(series)
    lines = [
        "# Матрица «БАФ × пара» на одном стенде",
        "",
        "В ячейках — успешные попытки из трёх. Стенд один: папка и клиент на Mac, "
        "сервисы и сандбоксы на VPS. " + note,
        "",
        *table,
        "",
        "## Группы задач",
        "",
        *groups(tasks, series),
        "",
        "## Составные задачи и звенья цепи",
        "",
        "Произведение — ожидаемая доля успехов, если звенья независимы. В квадратных скобках — "
        "задачи звена, падавшие в этой же серии, с исходом. Отказ составной задачи объясним "
        "звеном, только когда задача и звено в этой серии отказали по чекеру; обрыв до чекера "
        "(таймаут, транспорт, ответ модели) способностью пары не объясняется.",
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
                "inputs": checked,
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
    parser = argparse.ArgumentParser(description="Матрица «БАФ × пара» по сериям одного стенда")
    parser.add_argument("root", type=Path, help="каталог серий с full.jsonl по парам")
    parser.add_argument(
        "--tree", action="store_true", help="сверить входы с рабочим деревом, а не с ревизией серий"
    )
    args = parser.parse_args()
    main(args.root, args.tree)
