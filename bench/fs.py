"""A-3.6: задержки файловой системы через монтирование относительно tmpfs сандбокса."""

import argparse
import base64
import json
import os
import platform
import sys
import tempfile
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from statistics import median

import httpx2

from bench import common

SEED = """
import os, sys
root = sys.argv[1]
for directory in range(20):
    os.makedirs(f"{root}/tree/d{directory:02d}")
    for file in range(10):
        open(f"{root}/tree/d{directory:02d}/f{file:02d}.txt", "w").write("x" * 240)
os.makedirs(f"{root}/small")
for index in range(100):
    open(f"{root}/small/f{index:03d}.txt", "w").write("y" * 100)
open(f"{root}/large-00.bin", "wb").write(bytes(range(256)) * (2 * 1024 * 1024 // 256))
open(f"{root}/note.txt", "w").write("original\\n")
"""  # один крупный файл: tmpfs сандбокса ограничен 16 МиБ

# На удалённом стенде одно обращение к файлу стоит секунды, поэтому группа идёт
# командами по CHUNK повторов. Всего повторов: stat и мелкие файлы — repeat,
# обход и крупные файлы — repeat // 6 (не меньше пяти).
GROUPS = ("stat", "walk", "read_small", "read_large")
CHUNK = {"stat": 10, "walk": 1, "read_small": 5, "read_large": 1}
PROBE = {
    "stat": """
def call():
    started = time.perf_counter()
    os.stat(root + "/note.txt")
    return (time.perf_counter() - started) * 1000
""",
    "walk": """
def call():
    started = time.perf_counter()
    for _, _, files in os.walk(root + "/tree"):
        pass
    return (time.perf_counter() - started) * 1000
""",
    "read_small": """
names = sorted(os.listdir(root + "/small"))
def call():
    name = names[(offset + len(out)) % len(names)]
    started = time.perf_counter()
    with open(root + "/small/" + name, "rb") as stream:
        stream.read()
    return (time.perf_counter() - started) * 1000
""",
    "read_large": """
names = sorted(name for name in os.listdir(root) if name.startswith("large"))
def call():
    # десять крупных файлов папки читаются по одному: до repeat=60 чтение холодное
    name = names[(offset + len(out)) % len(names)]
    started = time.perf_counter()
    with open(root + "/" + name, "rb") as stream:
        while stream.read(65536):
            pass
    return (time.perf_counter() - started) * 1000
""",
}


def probe(group, root, count, offset=0):
    """Код пробы одного куска группы; печатает JSON со значениями и числом ошибок ввода-вывода."""
    return f"""
import json, os, time
root = {root!r}
offset = {offset}
out, errors = [], {{}}
def timed(call):
    for attempt in range(4):
        try:
            return call()
        except OSError as error:  # EIO у soft-NFS под нагрузкой повторяется и учитывается
            key = type(error).__name__ + str(error.errno)
            errors[key] = errors.get(key, 0) + 1
            if attempt == 3:
                raise
{PROBE[group]}count = {count}
out.extend(timed(call) for _ in range(count))
print(json.dumps({{"values": out, "errors": errors}}))
"""


WRITE_SIZES = (1024, 16384, 61440)
LABELS = {
    "mount.stat": "stat одного файла, /work",
    "mount.walk": "обход дерева из 200 файлов, /work",
    "mount.read_small": "чтение мелкого файла (100 Б), /work",
    "mount.read_large": "холодное чтение нового файла 2 МиБ, /work",
    "tmpfs.stat": "stat, tmpfs сандбокса",
    "tmpfs.walk": "обход дерева, tmpfs сандбокса",
    "tmpfs.read_small": "чтение мелкого файла, tmpfs сандбокса",
    "tmpfs.read_large": "чтение файла 2 МиБ, tmpfs сандбокса",
    "read_api_61440": "ReadFile 60 КиБ через менеджер",
}


def python(code, *args):
    """Команда для сандбокса; код в base64 не требует экранирования в sh."""
    encoded = base64.b64encode(code.encode()).decode()
    return f"python -c \"import base64,sys;exec(base64.b64decode('{encoded}'))\" {' '.join(args)}"


def run_group(client, session, group, root, repeat, label=""):
    """Группа меряется командами по CHUNK повторов и возвращает (значения, ошибки, повторы).

    Короткая команда укладывается в срок менеджера даже на плохом канале; скачок сети
    повторяется только для одного куска.
    """
    count = repeat if group in ("stat", "read_small") else max(5, repeat // 6)
    values, errors, retries = [], {}, 0
    for offset in range(0, count, CHUNK[group]):
        size = min(CHUNK[group], count - offset)

        def call(offset=offset, size=size):
            return common.command(
                client, session, python(probe(group, root, size, offset)), timeout_s=120
            )

        output, retried = common.retry(call, errors=("transport", "deadline_exceeded"))
        data = json.loads(output["stdout"])
        values += data["values"]
        for key, number in data["errors"].items():
            errors[key] = errors.get(key, 0) + number
        retries += retried
    if label:
        print(f"{label}.{group}: {len(values)} значений, повторов {retries}", file=sys.stderr)
    return values, errors, retries


def measure(args):
    samples, provisions = {}, []
    stats = {"command_retries": 0, "io_errors": 0}

    def retried(call):
        """Транспортный сбой стенда повторяется; повторы копятся в stats."""
        value, count = common.retry(call)
        stats["command_retries"] += count
        return value

    with (
        tempfile.TemporaryDirectory(prefix="are-bench-fs-") as folder,
        httpx2.Client(
            base_url=args.manager, timeout=30, trust_env=False, follow_redirects=False
        ) as client,
    ):
        common.make_workdir(folder)
        with common.mounted(client, folder, args.ssh, args.ssh_control) as (session, ms):
            provisions.append(ms)
            retried(
                lambda: common.command(client, session, python(SEED, "/tmp/base"), timeout_s=60)
            )
            for label, root in (("mount", "/work"), ("tmpfs", "/tmp/base")):
                samples[label] = {}
                for group in GROUPS:
                    values, errors, count = run_group(
                        client, session, group, root, args.repeat, label
                    )
                    stats["command_retries"] += count
                    samples[label][group] = values
                    stats["io_errors"] += sum(errors.values())
        with common.mounted(client, folder, args.ssh, args.ssh_control) as (session, ms):
            provisions.append(ms)
            expected = "missing"
            for size in WRITE_SIZES:
                latencies = []
                for index in range(args.repeat):
                    content = f"{index:06d}".ljust(size, "w")
                    write = partial(
                        common.write, client, session, "bench-write.txt", content, expected
                    )
                    _, latency = retried(write)
                    latencies.append(latency)
                    expected = common.sha256(content)
                samples[f"write_{size}"] = latencies
        with common.mounted(client, folder, args.ssh, args.ssh_control) as (session, ms):
            provisions.append(ms)
            read = partial(
                common.execute,
                client,
                session,
                {"kind": "ReadFile", "path": "bench-write.txt"},
                timeout_s=30,
            )
            samples["read_api_61440"] = [retried(read)[1] for _ in range(args.repeat)]
            # Путь записи проверен, если на диске клиента лежит последнее отправленное содержимое.
            written = (Path(folder) / "bench-write.txt").read_text()
            if len(written) != WRITE_SIZES[-1] or not written.startswith(f"{args.repeat - 1:06d}"):
                raise RuntimeError("written file does not match the last write")
    return {
        "kind": "fs",
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "manager": args.manager,
        "transport": "ssh" if args.ssh else "local",
        "platform": platform.system() + " " + platform.machine(),
        "repeat": args.repeat,
        "provisions_ms": [round(value, 3) for value in provisions],
        "provision_mount_ms": round(median(provisions), 3),
        "command_retries": stats["command_retries"],
        "io_errors": stats["io_errors"],
        "samples": samples,
    }


def summaries(samples):
    flat = {}
    for key, values in samples.items():
        if isinstance(values, dict):
            flat.update(
                {f"{key}.{name}": item for name, item in values.items() if isinstance(item, list)}
            )
        else:
            flat[key] = values
    return {key: common.summary(values) for key, values in flat.items()}


def table(report):
    lines = [
        "| Операция | n | median, ms | p95, ms | min | max |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, values in report["summary"].items():
        label = LABELS.get(key, f"WriteFile {key.removeprefix('write_')} Б через монтирование")
        lines.append(
            f"| {label} | {values['n']} | {values['median']} | {values['p95']} | "
            f"{values['min']} | {values['max']} |"
        )
    large = report["summary"].get("mount.read_large")
    if large:
        speed = common.LARGE_BYTES / 1048576 / (large["median"] / 1000)
        lines.append(
            f"\nХолодное чтение нового файла через монтирование по медиане: {speed:.1f} МиБ/с."
        )
    if report["io_errors"]:
        lines.append(f"Ошибки ввода-вывода, повторённые пробой: {report['io_errors']}.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager", default=os.getenv("SANDBOX_TEST_URL", "http://127.0.0.1:8081"))
    parser.add_argument("--ssh", help="SSH-назначение сервера для удалённого монтирования")
    parser.add_argument("--ssh-control", help="Сокет открытого SSH-соединения")
    parser.add_argument("--repeat", type=int, default=20, help="Повторы записи и чтения через API")
    parser.add_argument("--output", type=Path, help="JSON с исходными значениями")
    args = parser.parse_args()
    if args.ssh_control and not args.ssh:
        parser.error("--ssh-control requires --ssh")
    report = measure(args)
    report["summary"] = summaries(report["samples"])
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(table(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
