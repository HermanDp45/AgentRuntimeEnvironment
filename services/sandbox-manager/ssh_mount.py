"""Хост Linux. Жизнь read-only FUSE-mount ограничена одним SSH-каналом."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID


def main():
    root = Path("/run/are-workdirs")
    name = UUID(sys.argv[1]).hex
    folder = root / name
    socket = root / (name + ".sock")
    token = sys.stdin.buffer.readline(256).decode().strip()
    if not socket.is_socket() or not token:
        raise SystemExit("Missing export")
    folder.mkdir(mode=0o700)
    process = None
    try:
        process = subprocess.Popen(
            [
                "/opt/are-checkpoint/bin/rclone",
                "mount",
                "folder:",
                str(folder),
                "--config",
                "/dev/null",
                "--read-only",
                "--allow-other",
                "--default-permissions",
                "--uid",
                "10001",
                "--gid",
                "10001",
                "--file-perms",
                "0400",
                "--dir-perms",
                "0500",
                "--vfs-cache-mode",
                "off",
                "--dir-cache-time",
                "0s",
                "--attr-timeout",
                "0s",
                "--poll-interval",
                "0",
                "--contimeout",
                "2s",
                "--timeout",
                "5s",
                "--retries",
                "1",
                "--low-level-retries",
                "1",
            ],
            stdin=subprocess.DEVNULL,
            env={
                "PATH": "/usr/bin:/bin",
                "RCLONE_CONFIG_FOLDER_TYPE": "webdav",
                "RCLONE_CONFIG_FOLDER_URL": "http://localhost/",
                "RCLONE_CONFIG_FOLDER_VENDOR": "other",
                "RCLONE_CONFIG_FOLDER_UNIX_SOCKET": str(socket),
                "RCLONE_CONFIG_FOLDER_BEARER_TOKEN": token,
            },
        )
        for _ in range(100):
            if process.poll() is not None:
                raise SystemExit("rclone failed")
            if os.path.ismount(folder):
                break
            time.sleep(0.1)
        else:
            raise SystemExit("Mount timed out")
        print("READY", flush=True)
        sys.stdin.buffer.read(1)
    finally:
        if process and process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if os.path.ismount(folder):
            subprocess.run(["fusermount3", "-uz", str(folder)], check=True)
        folder.rmdir()
        socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
