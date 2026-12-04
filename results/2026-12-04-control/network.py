"""Состояние канала клиент → VPS по периодам серий: потери и RTT из журнала ping.

    python3 results/2026-12-04-control/network.py results/2026-12-04-control/network.txt

Журнал пишет строку на 10 пакетов: «ЧЧ:ММ:СС loss=N rtt(min/avg/max/sd)=a b c d».
Маркеры «marker: <пара> started …» и «marker: <пара> ended» задают окна серий.
Результат — таблица Markdown и network.json с теми же числами.
"""

import json
import re
import statistics
import sys
from pathlib import Path

LINE = re.compile(
    r"(\d\d:\d\d:\d\d) loss=([\d.]+) rtt\(min/avg/max/sd\)=([\d.]+) ([\d.]+) ([\d.]+)"
)


def seconds(clock):
    hours, minutes, sec = map(int, clock.split(":"))
    return hours * 3600 + minutes * 60 + sec


def windows(path):
    """Окно серии — от маркера started до маркера ended; вне серий строки пропускаются.

    Повтор серии той же пары даёт второе окно: в сводку идёт последнее.
    """
    current, result = None, {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        clock, _, rest = line.partition(" ")
        if rest.startswith("marker:"):
            name = rest.removeprefix("marker:").split()[0]
            if " started" in rest:
                current = name
                result.setdefault(current, []).append([])
            else:
                current = None
            continue
        match = LINE.match(line)
        if match and current:
            loss = float(match[2])
            result[current][-1].append(
                {
                    "clock": clock,
                    "loss": loss,
                    "rtt_avg": float(match[4]),
                    "rtt_max": float(match[5]),
                }
            )
    return result


def summarize(samples):
    losses = [sample["loss"] for sample in samples]
    return {
        "samples": len(samples),
        "mean_loss_pct": round(statistics.fmean(losses), 1),
        "samples_with_loss": sum(loss > 0 for loss in losses),
        "max_loss_pct": max(losses),
        "median_rtt_ms": round(statistics.median(s["rtt_avg"] for s in samples), 1),
        "max_rtt_ms": round(max(s["rtt_max"] for s in samples), 1),
    }


def main(source):
    result = {}
    lines = [
        "| Серия | Замеров канала | Средняя потеря | Замеров с потерями | Максимум потери | "
        "Медиана RTT | Максимум RTT |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, runs in windows(source).items():
        stats = summarize(runs[-1])
        result[name] = stats
        lines.append(
            f"| {name} | {stats['samples']} | {stats['mean_loss_pct']}% | "
            f"{stats['samples_with_loss']} | {stats['max_loss_pct']:.0f}% | "
            f"{stats['median_rtt_ms']} мс | {stats['max_rtt_ms']} мс |"
        )
    target = Path(source).with_suffix("")
    target.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    target.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1])
