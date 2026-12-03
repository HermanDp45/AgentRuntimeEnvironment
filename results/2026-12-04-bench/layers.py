"""Слои задержки папки на удалённом стенде: клиент, SSH-туннель, монтирование в сандбоксе.

    PYTHONPATH=. uv run --frozen --offline python results/2026-12-04-bench/layers.py \
        --manager http://127.0.0.1:19891 --ssh root@server --ssh-control /tmp/master \
        --output results/2026-12-04-bench/vps-layers.json

Один и тот же запрос к папке клиента повторяется на трёх слоях: напрямую к rclone serve
на клиенте, с сервера через обратный SSH-канал (Unix-сокет сессии) и из сандбокса через
FUSE. Отдельно меряется пропускная способность самого SSH-соединения. Так видно, где
теряется время обращения к /work. Токен экспорта уходит в curl только через stdin.
"""

import argparse
import json
import os
import platform
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx2

from bench import common, fs

REMOTE = r"""
read -r token
sock=$1
auth="header = \"Authorization: Bearer $token\""
send() {
  label=$1
  shift
  printf '%s\n' "$auth" | curl -s -o /dev/null -w "$label %{time_total}\n" --config - \
    --unix-socket "$sock" "$@"
}
for i in 1 2 3 4 5 6; do
  send propfind -X PROPFIND -H "Depth: 1" http://localhost/tree/d00
  send small http://localhost/small/f000.txt
done
for name in large-08.bin large-07.bin; do send large http://localhost/$name; done
"""
SANDBOX = {
    "stat": """
import json, os, time
def stat():
    t = time.perf_counter(); os.stat('/work/note.txt'); return (time.perf_counter() - t) * 1000
print(json.dumps([round(stat(), 1) for _ in range(6)]))
""",
    "small": """
import json, time
v = []
for i in range(6):
    t = time.perf_counter()
    with open(f'/work/small/f{i:03d}.txt', 'rb') as f:
        f.read()
    v.append((time.perf_counter() - t) * 1000)
print(json.dumps([round(x, 1) for x in v]))
""",
}
CHANNEL_MIB = 8


def curl(url, token, extra=()):
    """Время запроса к экспорту клиента напрямую, в мс."""
    result = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{time_total}", "--config", "-", *extra, url],
        input=f'header = "Authorization: Bearer {token}"\n',
        capture_output=True,
        text=True,
        check=True,
    )
    return [round(float(value) * 1000, 1) for value in result.stdout.split()]


def by_label(text):
    values = {}
    for line in text.splitlines():
        label, *numbers = line.split()
        values.setdefault(label, []).append(round(float(numbers[0]) * 1000, 1))
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager", default=os.getenv("SANDBOX_TEST_URL", "http://127.0.0.1:8081"))
    parser.add_argument("--ssh", required=True, help="SSH-назначение сервера")
    parser.add_argument("--ssh-control", required=True, help="Сокет открытого SSH-соединения")
    parser.add_argument("--output", type=Path, help="JSON с исходными значениями")
    args = parser.parse_args()
    ssh = ["ssh", "-S", args.ssh_control, args.ssh]
    session = uuid4()
    with (
        tempfile.TemporaryDirectory(prefix="are-layers-") as folder,
        httpx2.Client(
            base_url=args.manager, timeout=30, trust_env=False, follow_redirects=False
        ) as client,
        common.export(Path(folder), session, args.ssh, args.ssh_control) as mount,
    ):
        common.make_workdir(folder)
        common.provision(
            client,
            str(session),
            "provision.mount",
            port=mount["port"],
            export_token=mount["export_token"],
        )
        try:
            url = f"http://127.0.0.1:{mount['port']}/"
            token = mount["export_token"]
            client_side = {
                "propfind": curl(url + "tree/d00", token, ("-X", "PROPFIND", "-H", "Depth: 1")),
                "small": curl(url + "small/f000.txt", token),
                "large": curl(url + "large-06.bin", token),
            }
            remote = REMOTE.replace("sock=$1", "sock=/run/are-workdirs/" + session.hex + ".sock")
            started = time.perf_counter()
            done = subprocess.run(
                [*ssh, "sh", "-c", remote, "sh"],
                input=token + "\n",
                capture_output=True,
                text=True,
                check=True,
            )
            tunnel = dict(by_label(done.stdout), seconds=round(time.perf_counter() - started, 1))
            sandbox = {
                name: json.loads(common.command(client, str(session), fs.python(code))["stdout"])
                for name, code in SANDBOX.items()
            }
        finally:
            common.release(client, str(session))
    channel = {}
    link = " ".join(ssh)
    size = CHANNEL_MIB * 1048576
    for name, command in (
        (
            "upload",
            f"dd if=/dev/zero bs=1m count={CHANNEL_MIB} 2>/dev/null | {link} 'cat > /dev/null'",
        ),
        ("download", f"{link} 'head -c {size} /dev/zero' | wc -c"),
    ):
        started = time.perf_counter()
        subprocess.run(["sh", "-c", command], check=True, capture_output=True)
        seconds = time.perf_counter() - started
        channel[name + "_mib_s"] = round(CHANNEL_MIB / seconds, 2)
    report = {
        "kind": "layers",
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": platform.system() + " " + platform.machine(),
        "client_serve_ms": client_side,
        "tunnel_ms": tunnel,
        "sandbox_ms": sandbox,
        "channel": channel,
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
