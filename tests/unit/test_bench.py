"""Статистика и разбор ответов замеров не требуют Docker."""

import base64
import json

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
        lambda arguments, prefix: "are-x-1\t41.2MiB / 1.962GiB\nare-x-2\t900.5KiB / 1GiB\n",
    )
    assert sandbox.usage([], "are-x-1", "are-x-2") == {"are-x-1": 43201331, "are-x-2": 922112}
    assert (
        sandbox.usage(
            [],
        )
        == {}
    )
