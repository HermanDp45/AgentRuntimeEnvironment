"""Проверить освобождение процесса после разрыва моста внутри Linux-контейнера Hermes."""

import json
import socket
import time
from pathlib import Path


def main():
    children = Path("/proc/1/task/1/children")
    assert not children.read_text().split(), "Проверка требует свободного экспериментального стека"
    request = {
        "history": [
            {"role": "system", "content": "Run a test."},
            {"role": "user", "content": "Return 7."},
        ],
        "tools": [],
        "max_iterations": 2,
        "max_tokens": 32,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(60)
        sock.connect("/bridge/hermes.sock")
        sock.sendall(json.dumps(request).encode() + b"\n")
        with sock.makefile("rb") as stream:
            assert json.loads(stream.readline())["type"] == "model"
        assert children.read_text().split()
    start = time.monotonic()
    while children.read_text().split() and time.monotonic() - start < 5:
        time.sleep(0.05)
    assert not children.read_text().split(), "Обработчик разорванного соединения остался активен"
    print(json.dumps({"released": True, "seconds_after_close": round(time.monotonic() - start, 3)}))


if __name__ == "__main__":
    main()
