"""Статистика и разбор ответов замеров не требуют Docker."""

import base64
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import httpx2
import pytest

from bench import common, fs, sandbox


def test_percentile_interpolates_and_summary_keeps_all_repeats():
    assert common.percentile([1, 2, 3, 4], 0.5) == 2.5
    assert common.percentile([1, 2, 3, 4], 0.95) == pytest.approx(3.85)
    assert common.percentile([7], 0.95) == 7
    assert common.summary([5, 1, 3], "bytes") == {
        "n": 3,
        "unit": "bytes",
        "median": 3,
        "p95": 4.8,
        "min": 1,
        "max": 5,
        "mean": 3,
    }


def test_workdir_has_tree_small_and_large_files(tmp_path):
    common.make_workdir(tmp_path)
    tree = list((tmp_path / "tree").rglob("*.txt"))
    assert len(tree) == common.TREE_DIRS * common.TREE_FILES
    assert len(list((tmp_path / "small").iterdir())) == common.SMALL_FILES
    large = list(tmp_path.glob("large-*.bin"))
    assert len(large) == common.LARGE_FILES
    assert all(path.stat().st_size == common.LARGE_BYTES for path in large)


def files(root):
    return {
        path.relative_to(root).as_posix(): path.stat().st_size
        for path in root.rglob("*")
        if path.is_file() and not path.name.startswith("large-")
    }


def test_seed_matches_workdir(tmp_path, monkeypatch):
    """tmpfs-база должна мерить тот же набор файлов, что лежит в папке клиента."""
    reference = tmp_path.parent / (tmp_path.name + "-reference")
    reference.mkdir()
    common.make_workdir(reference)
    monkeypatch.setattr(sys, "argv", ["python", str(tmp_path)])
    exec(fs.SEED, {})
    assert files(tmp_path) == files(reference)


def local_command(monkeypatch, opened):
    """RunCommand без Docker: код пробы исполняется локально, открытые файлы запоминаются."""

    def command(client, session, text, timeout_s=60):
        code = base64.b64decode(text.split("'")[1]).decode()

        def record(path, *args, **kwargs):
            opened.append(str(path))
            return open(path, *args, **kwargs)

        with redirect_stdout(io.StringIO()) as stdout:
            exec(code, {"open": record})
        return {"stdout": stdout.getvalue()}

    monkeypatch.setattr(common, "command", command)


def test_probe_groups_report_requested_sample_counts_and_continue_cold_reads(tmp_path, monkeypatch):
    opened = []
    local_command(monkeypatch, opened)
    common.make_workdir(tmp_path)
    counts = {}
    for group in fs.GROUPS:
        values, errors, retries = fs.run_group(None, "session", group, str(tmp_path), 12)
        counts[group] = len(values)
        assert errors == {} and retries == 0 and min(values) >= 0
    assert counts == {"stat": 12, "walk": 5, "read_small": 12, "read_large": 5}
    # Куски продолжают ряд холодных файлов, а не начинают его заново.
    large = [Path(path).name for path in opened if "large-" in path]
    assert large == [f"large-{index:02d}.bin" for index in range(5)]


def test_command_collects_stdout_and_event_times():
    events = [
        {"type": "started"},
        {"type": "stdout", "text": '{"stat": [1]}'},
        {"type": "result", "result": {"status": "ok", "value": {"exit_code": 0}}},
    ]
    stream = ": keepalive\n\n" + "".join(f"data: {json.dumps(event)}\n\n" for event in events)

    def handle(request):
        if request.url.path.endswith("/events"):
            return httpx2.Response(200, text=stream)
        return httpx2.Response(202, json={})

    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        result = common.command(client, "session", "true")
    assert result["stdout"] == '{"stat": [1]}'
    assert 0 <= result["accept_ms"] <= result["started_ms"] <= result["total_ms"]


def test_python_command_carries_code_without_shell_escaping():
    command = fs.python("print('готово')\n", "/work")
    code = base64.b64decode(command.split("'")[1]).decode()
    assert code == "print('готово')\n" and command.endswith("/work")


def test_usage_parses_docker_stats(monkeypatch):
    monkeypatch.setattr(
        sandbox,
        "docker",
        lambda arguments, prefix: "are-x-1@41.2MiB / 1.962GiB\nare-x-2@900.5KiB / 1GiB\n",
    )
    assert sandbox.usage([], "are-x-1", "are-x-2") == {"are-x-1": 43201331, "are-x-2": 922112}
    assert (
        sandbox.usage(
            [],
        )
        == {}
    )
