"""A-3.6: задержки файловой системы через монтирование относительно tmpfs сандбокса."""

import argparse
import base64
import json
import os
import platform
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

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
open(f"{root}/large.bin", "wb").write(bytes(range(256)) * (2 * 1024 * 1024 // 256))
open(f"{root}/note.txt", "w").write("original\\n")
"""

# Ошибка ввода-вывода (EIO у soft-NFS под нагрузкой) повторяется и учитывается отдельно.
PROBE = """
import json, os, sys, time
root = sys.argv[1]
out = {"errors": {}}
def timed(call):
    for attempt in range(4):
        started = time.perf_counter()
        try:
            call()
            return (time.perf_counter() - started) * 1000
        except OSError as error:
            key = type(error).__name__ + str(error.errno)
            out["errors"][key] = out["errors"].get(key, 0) + 1
            if attempt == 3:
                raise
def samples(call, repeat):
    return [timed(call) for _ in range(repeat)]
out["stat"] = samples(lambda: os.stat(root + "/note.txt"), 50)
def walk():
    for _, _, files in os.walk(root + "/tree"):
        pass
out["walk"] = samples(walk, 20)
out["read_small"] = []
for _ in range(2):
    for name in sorted(os.listdir(root + "/small")):
        out["read_small"].append(timed(lambda: open(root + "/small/" + name, "rb").read()))
def read(path):
    with open(path, "rb") as stream:
        while stream.read(65536):
            pass
names = sorted(name for name in os.listdir(root) if name.startswith("large"))
if len(names) > 1:
    files = iter(names)  # каждый новый файл читается один раз: холодное чтение
    out["read_large"] = samples(lambda: read(root + "/" + next(files)), len(names))
else:
    out["read_large"] = samples(lambda: read(root + "/" + names[0]), 10)
if not out["errors"]:
    out.pop("errors")
print(json.dumps(out))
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


def measure(args):
    samples, retries = {}, 0
    with (
        tempfile.TemporaryDirectory(prefix="are-bench-fs-") as folder,
        httpx2.Client(
            base_url=args.manager, timeout=30, trust_env=False, follow_redirects=False
        ) as client,
        common.export(Path(folder), uuid4(), args.ssh, args.ssh_control) as mount,
    ):
        common.make_workdir(folder)
        session = str(uuid4())
        started = time.perf_counter()
        common.provision(
            client,
            session,
            "provision.mount",
            port=mount["port"],
            export_token=mount["export_token"],
        )
        provision_ms = (time.perf_counter() - started) * 1000
        try:
            common.retry(
                lambda: common.command(client, session, python(SEED, "/tmp/base"), timeout_s=60)
            )

            def probe(root):
                return common.command(client, session, python(PROBE, root), timeout_s=120)

            for label, root in (("mount", "/work"), ("tmpfs", "/tmp/base")):
                output, retried = common.retry(lambda root=root: probe(root))
                retries += retried
                samples[label] = json.loads(output["stdout"])
            expected = "missing"
            for size in WRITE_SIZES:
                latencies = []
                for index in range(args.repeat):
                    content = f"{index:06d}".ljust(size, "w")
                    _, ms = common.write(client, session, "bench-write.txt", content, expected)
                    latencies.append(ms)
                    expected = common.sha256(content)
                samples[f"write_{size}"] = latencies
            latencies = []
            for _ in range(args.repeat):
                _, ms = common.execute(
                    client, session, {"kind": "ReadFile", "path": "bench-write.txt"}, timeout_s=30
                )
                latencies.append(ms)
            samples["read_api_61440"] = latencies
            # Путь записи проверен, если на диске клиента лежит последнее отправленное содержимое.
            written = (Path(folder) / "bench-write.txt").read_text()
            if len(written) != WRITE_SIZES[-1] or not written.startswith(f"{args.repeat - 1:06d}"):
                raise RuntimeError("written file does not match the last write")
        finally:
            common.release(client, session)
    return {
        "kind": "fs",
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "manager": args.manager,
        "transport": "ssh" if args.ssh else "local",
        "platform": platform.system() + " " + platform.machine(),
        "repeat": args.repeat,
        "provision_mount_ms": round(provision_ms, 3),
        "command_retries": retries,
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
