"""Обратный SSH-канал для экспорта одной папки на Linux."""

import selectors
import subprocess

from client.workdir import Workdir


class RemoteWorkdir(Workdir):
    def __init__(self, folder, session, host, control=None):
        super().__init__(folder)
        self.ssh = None
        try:
            remote = "/run/are-workdirs/" + session.hex + ".sock"
            self.ssh = subprocess.Popen(
                [
                    "ssh",
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-o",
                    "ConnectTimeout=8",
                    "-o",
                    "ServerAliveInterval=10",
                    "-o",
                    "ServerAliveCountMax=2",
                    *(["-S", control] if control else []),
                    "-R",
                    f"{remote}:127.0.0.1:{self.server_port}",
                    "--",
                    host,
                    "python3",
                    "/opt/are-checkpoint/bin/ssh_mount.py",
                    session.hex,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            self.ssh.stdin.write((self.token + "\n").encode())
            self.ssh.stdin.flush()
            with selectors.DefaultSelector() as waiter:
                waiter.register(self.ssh.stdout, selectors.EVENT_READ)
                if not waiter.select(30) or self.ssh.stdout.readline() != b"READY\n":
                    raise OSError("Сервер не подтвердил SSH-монтирование папки.")
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            if self.ssh:
                self.ssh.stdin.close()
                try:
                    self.ssh.wait(10)
                except subprocess.TimeoutExpired:
                    self.ssh.kill()
                    self.ssh.wait()
                self.ssh.stdout.close()
        finally:
            super().close()


def main():
    import argparse
    import os
    import socket
    import sys
    import tempfile
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Открыть Qt-чат через SSH")
    parser.add_argument("host", help="Пользователь и адрес настроенного VPS")
    parser.add_argument("--model", choices=("deepseek", "qwen"), default="deepseek")
    parser.add_argument("--gateway-port", type=int, default=18080)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="are-ssh-") as directory:
        control = str(Path(directory) / "master")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ssh = ["ssh", "-S", control]
        subprocess.run(
            [
                *ssh,
                "-M",
                "-fNT",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "ServerAliveInterval=10",
                "-o",
                "ServerAliveCountMax=2",
                "-L",
                f"127.0.0.1:{port}:127.0.0.1:{args.gateway_port}",
                "--",
                args.host,
            ],
            check=True,
        )
        try:
            token = subprocess.check_output(
                [
                    *ssh,
                    "-o",
                    "BatchMode=yes",
                    "--",
                    args.host,
                    "cat /opt/are-checkpoint/client-token",
                ],
                text=True,
            ).strip()
            return subprocess.call(
                [
                    sys.executable,
                    "-m",
                    "client.gui",
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--ssh",
                    args.host,
                    "--ssh-control",
                    control,
                    "--model",
                    args.model,
                ],
                env={**os.environ, "CLIENT_TOKEN": token},
            )
        finally:
            subprocess.run([*ssh, "-O", "exit", "--", args.host], check=False)


if __name__ == "__main__":
    raise SystemExit(main())
