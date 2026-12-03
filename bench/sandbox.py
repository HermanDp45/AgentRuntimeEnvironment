"""A-5.6: холодный старт сессии, задержка exec и расход памяти сандбокса."""

import argparse
import json
import os
import platform
import re
import shlex
import subprocess
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx2

from bench import common

IDLE, TRIVIAL = "true", "python -c pass"
UNITS = {"b": 1, "kib": 1024, "mib": 1024**2, "gib": 1024**3}


def docker(arguments, prefix):
    """Команда Docker на хосте менеджера; пустая строка, если хост недоступен."""
    try:
        return subprocess.run(
            [*prefix, "docker", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def usage(prefix, *names):
    """Память контейнеров в байтах по docker stats."""
    result = {}
    if not names:
        return result
    # Разделитель без пробелов: ssh передаёт аргументы удалённому shell одной строкой.
    output = docker(["stats", "--no-stream", "--format", "{{.Name}}@{{.MemUsage}}", *names], prefix)
    for line in output.splitlines():
        name, _, memory = line.partition("@")
        match = re.fullmatch(r"([\d.]+)([KMGT]?i?B)", memory.split(" / ")[0].strip())
        if match:
            result[name] = round(float(match[1]) * UNITS[match[2].lower()])
    return result


def mounted_session(client, args, stack):
    """Сессия с папкой клиента; для удалённого стенда экспорт занимает время сам по себе."""
    session = uuid4()
    started = time.perf_counter()
    payload = stack.enter_context(
        common.export(Path(args.folder), session, args.ssh, args.ssh_control)
    )
    export_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    common.provision(client, str(session), "provision.mount", **payload)
    return str(session), export_ms, (time.perf_counter() - started) * 1000


def cold_starts(client, args):
    """Последовательные сессии: создать и освободить."""
    samples = {"fixture_ms": [], "mount_provision_ms": [], "mount_export_ms": []}
    for kind in ("fixture", "mount"):
        for _ in range(args.repeat):
            with ExitStack() as stack:
                if kind == "fixture":
                    started = time.perf_counter()
                    session = str(uuid4())
                    common.provision(client, session, "provision", files={"note.txt": "x"})
                    samples[kind + "_ms"].append((time.perf_counter() - started) * 1000)
                else:
                    session, export_ms, provision_ms = mounted_session(client, args, stack)
                    samples["mount_export_ms"].append(export_ms)
                    samples["mount_provision_ms"].append(provision_ms)
                common.release(client, session)
    return samples


def exec_latency(client, args):
    samples = {"exec_started_ms": [], "exec_total_ms": [], "python_total_ms": []}
    with ExitStack() as stack:
        session, _, _ = mounted_session(client, args, stack)
        try:
            for _ in range(args.repeat):
                idle = common.command(client, session, IDLE)
                samples["exec_started_ms"].append(idle["started_ms"])
                samples["exec_total_ms"].append(idle["total_ms"])
                samples["python_total_ms"].append(
                    common.command(client, session, TRIVIAL)["total_ms"]
                )
        finally:
            common.release(client, session)
    return samples


def memory(client, args):
    """Память idle-сессии, сессии после команды и сервисов проекта — с хоста Docker."""
    prefix = shlex.split(args.docker_cmd)
    samples = {"idle_session_bytes": [], "after_exec_bytes": [], "services_bytes": {}}
    for _ in range(min(args.repeat, 10)):
        session = uuid4()
        common.provision(client, str(session), "provision", files={"note.txt": "x"})
        try:
            name = f"are-{args.namespace}-{session.hex}"
            time.sleep(2.5)
            samples["idle_session_bytes"].append(usage(prefix, name).get(name))
            common.command(client, str(session), TRIVIAL)
            time.sleep(1)
            samples["after_exec_bytes"].append(usage(prefix, name).get(name))
        finally:
            common.release(client, str(session))
    for key in ("idle_session_bytes", "after_exec_bytes"):
        samples[key] = [value for value in samples[key] if value is not None]
    names = docker(
        [
            "ps",
            "--filter",
            f"label=com.docker.compose.project={args.namespace}",
            "--format",
            "{{.Names}}",
        ],
        prefix,
    ).split()
    samples["services_bytes"] = usage(prefix, *names)
    return samples


LABELS = {
    "fixture_ms": "cold start, сессия без папки (tmpfs)",
    "mount_provision_ms": "cold start, provision с монтированием",
    "mount_export_ms": "cold start, экспорт папки клиента до provision",
    "exec_started_ms": "exec `true`: до события started",
    "exec_total_ms": "exec `true`: до результата",
    "python_total_ms": "exec `python -c pass`: до результата",
    "idle_session_bytes": "память idle-сессии сандбокса",
    "after_exec_bytes": "память сессии после команды",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager", default=os.getenv("SANDBOX_TEST_URL", "http://127.0.0.1:8081"))
    parser.add_argument(
        "--namespace", default="agentruntimeenvironment", help="Имя Compose-проекта"
    )
    parser.add_argument(
        "--docker-cmd",
        default="",
        help="Префикс команды docker без пробелов в аргументах, например 'ssh -S сокет user@host'",
    )
    parser.add_argument("--ssh", help="SSH-назначение сервера для удалённого монтирования")
    parser.add_argument("--ssh-control", help="Сокет открытого SSH-соединения")
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--output", type=Path, help="JSON с исходными значениями")
    args = parser.parse_args()
    if args.ssh_control and not args.ssh:
        parser.error("--ssh-control requires --ssh")
    with (
        tempfile.TemporaryDirectory(prefix="are-bench-sandbox-") as folder,
        httpx2.Client(
            base_url=args.manager, timeout=30, trust_env=False, follow_redirects=False
        ) as client,
    ):
        args.folder = folder
        common.make_workdir(folder)
        samples = {
            **cold_starts(client, args),
            **exec_latency(client, args),
            **memory(client, args),
        }
    report = {
        "kind": "sandbox",
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "manager": args.manager,
        "namespace": args.namespace,
        "transport": "ssh" if args.ssh else "local",
        "platform": platform.system() + " " + platform.machine(),
        "repeat": args.repeat,
        "samples": samples,
        "summary": {
            key: common.summary(values, "bytes" if key.endswith("bytes") else "ms")
            for key, values in samples.items()
            if isinstance(values, list) and values
        },
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    lines = ["| Показатель | n | median | p95 | min | max |", "|---|---:|---:|---:|---:|---:|"]
    for key, values in report["summary"].items():
        if values["unit"] == "bytes":
            cells = [f"{values[name] / 1048576:.1f} MiB" for name in ("median", "p95")]
            cells += [f"{values['min'] / 1048576:.1f}", f"{values['max'] / 1048576:.1f}"]
        else:
            cells = [f"{values[name]} ms" for name in ("median", "p95")] + [
                str(values["min"]),
                str(values["max"]),
            ]
        lines.append(f"| {LABELS.get(key, key)} | {values['n']} | " + " | ".join(cells) + " |")
    for name, value in sorted(samples["services_bytes"].items()):
        lines.append(f"| память сервиса {name} | 1 | {value / 1048576:.1f} MiB | — | — | — |")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
