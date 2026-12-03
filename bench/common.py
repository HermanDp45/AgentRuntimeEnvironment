"""Общие части замеров среды: статистика, операции менеджера, синтетическая папка."""

import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from client import api

TREE_DIRS, TREE_FILES, SMALL_FILES = 20, 10, 100
LARGE_BYTES, LARGE_FILES = 2 * 1024 * 1024, 10  # новые файлы дают холодное чтение
TREE_TEXT, SMALL_TEXT = "x" * 240, "y" * 100


def percentile(values, share):
    """Персентиль линейной интерполяцией по отсортированной выборке."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summary(values, unit="ms"):
    """Медиана и p95 по всем повторам; исходные значения остаются в выборке."""
    return {
        "n": len(values),
        "unit": unit,
        "median": round(percentile(values, 0.5), 3),
        "p95": round(percentile(values, 0.95), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
        "mean": round(sum(values) / len(values), 3),
    }


def make_workdir(root):
    """Синтетическая папка замера: дерево из 200 файлов, 100 мелких и один крупный файл."""
    for directory in range(TREE_DIRS):
        folder = Path(root) / "tree" / f"d{directory:02d}"
        folder.mkdir(parents=True)
        for file in range(TREE_FILES):
            (folder / f"f{file:02d}.txt").write_text(TREE_TEXT)
    small = Path(root) / "small"
    small.mkdir()
    for index in range(SMALL_FILES):
        (small / f"f{index:03d}.txt").write_text(SMALL_TEXT)
    for index in range(LARGE_FILES):
        (Path(root) / f"large-{index:02d}.bin").write_bytes(
            bytes(range(256)) * (LARGE_BYTES // 256)
        )
    (Path(root) / "note.txt").write_text("original\n")


@contextmanager
def export(folder, session, ssh_host=None, ssh_control=None):
    """Экспорт папки клиента для provision.mount — тот же WebDAV, что в чате и БАФ."""
    from client.remote import RemoteWorkdir
    from client.workdir import Workdir

    exporter = (
        RemoteWorkdir(folder, session, ssh_host, ssh_control) if ssh_host else Workdir(folder)
    )
    try:
        yield {"port": exporter.server_port, "export_token": exporter.token}
    finally:
        exporter.close()


def provision(client, session, kind="provision", **extra):
    """Как в чате: read_only=False — shell видит /work только на чтение, WriteFile разрешён."""
    if kind == "provision":
        extra.setdefault("files", {})
    return api.post(client, "/v0/provision", kind, session_id=session, read_only=False, **extra)


def release(client, session):
    return api.post(client, "/v0/release", "release", session_id=session)


@contextmanager
def mounted(client, folder, ssh=None, ssh_control=None):
    """Сессия с папкой клиента в /work (export + provision.mount, как в чате).

    Отдаёт идентификатор сессии и время provision в мс. Операции сессии ограничены
    контрактом, поэтому длинные ряды запускаются в отдельных сессиях.
    """
    session = uuid4()  # одно и то же UUID у экспорта папки и у сессии менеджера
    with export(folder, session, ssh, ssh_control) as mount:
        started = time.perf_counter()
        provision(
            client,
            str(session),
            "provision.mount",
            port=mount["port"],
            export_token=mount["export_token"],
        )
        provision_ms = (time.perf_counter() - started) * 1000
        try:
            yield str(session), provision_ms
        finally:
            release(client, str(session))


def finished(client, operation):
    """Ожидает результат операции и возвращает (результат, время ожидания в мс)."""
    deadline = time.monotonic() + 130
    while time.monotonic() < deadline:
        response = client.get(f"/v0/operations/{operation}")
        response.raise_for_status()
        state = response.json()
        if state["state"] == "finished":
            return state["result"]
        time.sleep(0.02)
    raise TimeoutError("operation did not finish")


def execute(client, session, operation, timeout_s=60):
    started = time.perf_counter()
    identifier = str(uuid4())
    api.post(
        client,
        "/v0/exec",
        "exec",
        session_id=session,
        operation_id=identifier,
        timeout_s=timeout_s,
        operation=operation,
    )
    result = finished(client, identifier)
    if result["status"] != "ok":
        raise RuntimeError(result["error"]["code"])
    return result["value"], (time.perf_counter() - started) * 1000


def command(client, session, text, timeout_s=60):
    """RunCommand с событиями: задержка до started, общее время и stdout."""
    started = time.perf_counter()
    identifier = str(uuid4())
    api.post(
        client,
        "/v0/exec",
        "exec",
        session_id=session,
        operation_id=identifier,
        timeout_s=timeout_s,
        operation={"kind": "RunCommand", "command": text},
    )
    accepted = time.perf_counter()
    first, output, result = None, [], None
    with client.stream("GET", f"/v0/operations/{identifier}/events") as stream:
        stream.raise_for_status()
        for line in stream.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            first = first or time.perf_counter()
            if event["type"] == "stdout":
                output.append(event["text"])
            elif event["type"] == "result":
                result = event["result"]
    if result is None or result["status"] != "ok":
        raise RuntimeError(f"command failed: {result}")
    now = time.perf_counter()
    return {
        "stdout": "".join(output),
        "accept_ms": (accepted - started) * 1000,
        "started_ms": (first - started) * 1000,
        "total_ms": (now - started) * 1000,
    }


def write(client, session, path, content, expected):
    """WriteFile через монтирование: менеджер отправляет PUT экспорту клиента."""
    value, ms = execute(
        client,
        session,
        {
            "kind": "WriteFile",
            "path": path,
            "content": content,
            "expected_sha256": expected,
        },
        timeout_s=30,
    )
    return value, ms


def retry(call, attempts=3, errors=("transport",)):
    """Сбой стенда повторяем; возвращаем значение и число повторов."""
    for attempt in range(attempts):
        try:
            return call(), attempt
        except RuntimeError as error:
            if not any(word in str(error) for word in errors) or attempt == attempts - 1:
                raise
            time.sleep(2)


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()
