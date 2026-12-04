import json

import httpx2
import pytest

from baf import runner
from baf.runner import TASKS, executed, run_task, signature, validate_code
from contracts.v0 import FileData


def hidden_sandbox(monkeypatch, on_provision, junit=None):
    """Менеджер сандбоксов, который отвечает на запросы скрытой проверки."""
    state = {}
    junit = junit or (
        '<testsuites><testsuite><testcase name="test_slug" classname="test_hidden"/>'
        "</testsuite></testsuites>"
    )

    def handle(request):
        path = request.url.path
        if path == "/v0/provision":
            return on_provision(json.loads(request.content), state)
        if path == "/v0/exec":
            state["report"] = json.loads(request.content)["operation"]["command"].split("=")[-1]
            return httpx2.Response(202, json={"state": "running"})
        if path == "/v0/collect":
            return httpx2.Response(
                200,
                json={
                    "version": "0",
                    "type": "collection",
                    "session_id": json.loads(request.content)["session_id"],
                    "files": {state["report"]: {"content": junit, "sha256": "a" * 64}},
                },
            )
        if path.startswith("/v0/operations/"):
            return httpx2.Response(200, json={"state": "finished", "result": {"status": "ok"}})
        return httpx2.Response(200, json={})

    factory = httpx2.Client
    monkeypatch.setattr(
        httpx2, "Client", lambda **kw: factory(transport=httpx2.MockTransport(handle), **kw)
    )
    monkeypatch.setattr("baf.runner.time.sleep", lambda seconds: None)


def test_hidden_validation_waits_for_a_free_session_slot(monkeypatch, tmp_path):
    """Занятые агентами слоты не превращают скрытую проверку в HTTP 409."""
    attempts = []

    def busy_then_free(body, state):
        attempts.append(body["session_id"])
        if len(attempts) < 3:
            return httpx2.Response(409, json={"error": {"code": "session_limit"}})
        return httpx2.Response(200, json={})

    hidden_sandbox(monkeypatch, busy_then_free)
    tests = tmp_path / "hidden_tests.py"
    tests.write_text("def test_slug():\n    assert True\n")
    code = {"slug.py": FileData(content="def slugify(text): ...\n", sha256="b" * 64)}

    assert validate_code(code, tests) == (None, 2)
    assert len(attempts) == 3 and len(set(attempts)) == 1


def test_hidden_validation_names_the_failed_check(monkeypatch, tmp_path):
    """Отказ скрытых проверок объясним: в причине — какие именно проверки упали."""
    hidden_sandbox(
        monkeypatch,
        lambda body, state: httpx2.Response(200, json={}),
        junit=(
            "<testsuites><testsuite>"
            '<testcase name="test_order" classname="test_hidden"/>'
            '<testcase name="test_rejects_broken" classname="test_hidden">'
            "<failure>assert 0 == 1</failure></testcase>"
            "</testsuite></testsuites>"
        ),
    )
    tests = tmp_path / "hidden_tests.py"
    tests.write_text("def test_order(): ...\n\n\ndef test_rejects_broken(): ...\n")

    detail, _ = validate_code({"unique.py": FileData(content="x\n", sha256="b" * 64)}, tests)

    assert detail == "упали test_rejects_broken"


def test_slow_hidden_validation_is_not_cut_short(monkeypatch, tmp_path):
    """На нагруженном стенде скрытая проверка идёт дольше 10 с: нагрузка — не отказ пары."""
    hidden_sandbox(monkeypatch, lambda body, state: httpx2.Response(200, json={}))
    clock = iter((0.0, 20.0))
    monkeypatch.setattr("baf.runner.time.monotonic", lambda: next(clock, 30.0))
    tests = tmp_path / "hidden_tests.py"
    tests.write_text("def test_slug():\n    assert True\n")

    assert validate_code({"slug.py": FileData(content="x\n", sha256="b" * 64)}, tests) == (None, 0)


def test_hidden_validation_gives_up_when_no_slot_is_freed(monkeypatch, tmp_path):
    monkeypatch.setattr("baf.runner.HIDDEN_SLOT_WAIT_S", 0)
    hidden_sandbox(
        monkeypatch,
        lambda body, state: httpx2.Response(409, json={"error": {"code": "session_limit"}}),
    )
    tests = tmp_path / "hidden_tests.py"
    tests.write_text("def test_slug():\n    assert True\n")

    with pytest.raises(httpx2.HTTPStatusError):
        validate_code({"slug.py": FileData(content="x\n", sha256="b" * 64)}, tests)


def test_hidden_validation_does_not_wait_on_other_conflicts(monkeypatch, tmp_path):
    hidden_sandbox(
        monkeypatch,
        lambda body, state: httpx2.Response(409, json={"error": {"code": "session_conflict"}}),
    )
    tests = tmp_path / "hidden_tests.py"
    tests.write_text("def test_slug():\n    assert True\n")

    with pytest.raises(httpx2.HTTPStatusError):
        validate_code({"slug.py": FileData(content="x\n", sha256="b" * 64)}, tests)


def acknowledged(request):
    if request.url.path == "/v0/close":
        body = json.loads(request.content)
        return httpx2.Response(200, json={**body, "type": "released"})
    return httpx2.Response(200, json={})


@pytest.mark.parametrize("command_ran, expected", [(True, "passed"), (False, "check_failed")])
def test_baf_requires_both_checked_file_and_successful_command(command_ran, expected):
    decisions = {}
    requests = []

    def handle(request):
        path = request.url.path
        requests.append(path)
        if path == "/v0/approvals":
            approval = json.loads(request.content)
            decisions[approval["operation_id"]] = approval["approved"]
        elif path.endswith("/events"):
            events = [
                {
                    "type": "run.event",
                    "event": "approval_required",
                    "data": {"operation_id": identifier, "operation": operation},
                }
                for identifier, operation in (
                    ("other-command", {"kind": "RunCommand", "command": "touch unrelated.txt"}),
                    ("other-write", {"kind": "WriteFile", "path": "stats.py"}),
                    (
                        "expected-command",
                        {"kind": "RunCommand", "command": "python stats.py data.csv"},
                    ),
                    ("expected-write", {"kind": "WriteFile", "path": "answer.txt"}),
                )
            ]
            if command_ran:
                events.append(
                    {
                        "type": "run.event",
                        "event": "tool",
                        "data": {
                            "phase": "executed",
                            "operation_id": "expected-command",
                            "status": "ok",
                            "exit_code": 0,
                        },
                    }
                )
            events.append({"type": "run.result", "result": {"status": "ok"}})
            return httpx2.Response(
                200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events)
            )
        elif path.endswith("/files"):
            return httpx2.Response(
                200,
                json={
                    "version": "0",
                    "type": "collection",
                    "session_id": path.split("/")[3],
                    "files": {"answer.txt": {"content": "17\n", "sha256": "a" * 64}},
                },
            )
        return acknowledged(request)

    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        row = run_task(client, TASKS["B5.1"])

    assert decisions == {
        "other-command": True,
        "other-write": False,
        "expected-command": True,
        "expected-write": True,
    }
    assert row["outcome"] == expected
    assert row["pass"] is command_ran
    assert requests[-1] == "/v0/close"


@pytest.mark.parametrize(
    "command, required, exit_code, expected_code, expected",
    [
        ("python stats.py data.csv", "python stats.py data.csv", 0, 0, True),
        ("python stats.py data.csv", "python stats.py data.csv", 1, 0, False),
        ("cd /work && python3 stats.py data.csv", "python stats.py data.csv", 0, 0, True),
        ("python stats.py data.csv 2>/dev/null", "python stats.py data.csv", 0, 0, True),
        ("cd /work; sh build.sh; echo done", "sh build.sh", 0, 1, True),
        ("./build.sh", "sh build.sh", 1, 1, True),
        ("python -m pytest test_sample.py -q", "python -m pytest -q test_sample.py", 1, 1, True),
        (
            'cd /work && python -m pytest -q test_sample.py 2>&1 | tail -30; echo "EXIT=$?"',
            "python -m pytest -q test_sample.py",
            0,
            1,
            True,
        ),
        ("grep -rl 'def parse_date(' src", "grep -R -l 'def parse_date(' src", 0, 0, True),
        (
            "grep -R -l 'os.environ[\"DB_URL\"]' src",
            "grep -R -l 'os.environ\\[\"DB_URL\"\\]' src",
            0,
            0,
            True,
        ),
        ("python stats.py other.csv", "python stats.py data.csv", 0, 0, False),
        ("python -m pytest -q", "python -m pytest -q test_sample.py", 1, 1, False),
        ("cat stats.py", "python stats.py data.csv", 0, 0, False),
        ("find . -type f", "find src -type f", 0, 0, False),
        ("ls -la", "find src -type f", 0, 0, False),
    ],
)
def test_required_command_matches_by_significant_words(
    command, required, exit_code, expected_code, expected
):
    assert executed(command, signature(required), exit_code, expected_code) is expected


def test_lost_task_response_does_not_repost_and_closes_session():
    requests = []

    def handle(request):
        requests.append(request.url.path)
        if request.url.path == "/v0/tasks":
            raise httpx2.ReadTimeout("lost response", request=request)
        return acknowledged(request)

    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        row = run_task(client, TASKS["B1.1"])

    assert row["pass"] is False and row["outcome"] == "transport"
    assert requests == ["/v0/sessions", "/v0/tasks", "/v0/close"]


def test_hidden_validation_transport_failure_cannot_pass(monkeypatch):
    def handle(request):
        if request.url.path.endswith("/events"):
            return httpx2.Response(
                200, text='data: {"type":"run.result","result":{"status":"ok"}}\n\n'
            )
        if request.url.path.endswith("/files"):
            return httpx2.Response(
                200,
                json={
                    "version": "0",
                    "type": "collection",
                    "session_id": request.url.path.split("/")[3],
                    "files": {
                        "slug.py": {
                            "content": "def slugify(text): return text\n",
                            "sha256": "a" * 64,
                        }
                    },
                },
            )
        return acknowledged(request)

    def unavailable(*args):
        raise httpx2.ReadTimeout("validation unavailable")

    monkeypatch.setattr("baf.runner.validate_code", unavailable)
    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        row = run_task(client, TASKS["B6.1"])
    assert row["outcome"] == "transport"
    assert row["pass"] is False


def test_failed_hidden_check_reaches_the_row_reason(monkeypatch):
    """Причина отказа из скрытых проверок попадает в строку результата без изменения вердикта."""

    def handle(request):
        if request.url.path.endswith("/events"):
            return httpx2.Response(
                200, text='data: {"type":"run.result","result":{"status":"ok"}}\n\n'
            )
        if request.url.path.endswith("/files"):
            return httpx2.Response(
                200,
                json={
                    "version": "0",
                    "type": "collection",
                    "session_id": request.url.path.split("/")[3],
                    "files": {
                        "slug.py": {
                            "content": "def slugify(text): return text\n",
                            "sha256": "a" * 64,
                        }
                    },
                },
            )
        return acknowledged(request)

    monkeypatch.setattr("baf.runner.validate_code", lambda files, tests: ("упали test_slug", 0))
    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        row = run_task(client, TASKS["B6.1"])
    assert row["outcome"] == "check_failed"
    assert row["pass"] is False
    assert row["reason"] == "Скрытые тесты не прошли: упали test_slug"


@pytest.mark.parametrize(
    "failure, reason, attempts",
    [
        ("malformed", "ValidationError", 1),
        ("other_session", "ValueError", 1),
        ("disconnected", "RemoteProtocolError", 2),
    ],
)
def test_unconfirmed_close_records_session_and_stops_export(
    monkeypatch, tmp_path, failure, reason, attempts
):
    from contextlib import contextmanager

    stopped, closes = [], []

    @contextmanager
    def workspace(source, session, ssh_host, ssh_control):
        try:
            yield tmp_path, {"port": 12345, "export_token": "x" * 43}
        finally:
            stopped.append(True)

    def handle(request):
        if request.url.path.endswith("/events"):
            return httpx2.Response(
                200, text='data: {"type":"run.result","result":{"status":"error"}}\n\n'
            )
        if request.url.path == "/v0/close":
            assert not stopped
            closes.append(json.loads(request.content)["session_id"])
            if failure == "disconnected":
                raise httpx2.RemoteProtocolError("disconnected", request=request)
            if failure == "other_session":
                return httpx2.Response(
                    200,
                    json={
                        "version": "0",
                        "type": "released",
                        "session_id": "00000000-0000-4000-8000-000000000000",
                    },
                )
            return httpx2.Response(200, text="broken JSON")
        return httpx2.Response(200, json={})

    monkeypatch.setattr("baf.runner.mounted_fixture", workspace)
    with httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)) as client:
        factory = httpx2.Client
        monkeypatch.setattr(
            httpx2, "Client", lambda **kw: factory(transport=httpx2.MockTransport(handle), **kw)
        )
        row = run_task(client, TASKS["B6.1"], mount=True)
    assert row["outcome"] == "cleanup_error" and row["pass"] is False
    assert closes == [row["session_id"]] * attempts
    assert reason in row["reason"]
    assert stopped == [True]


def gateway_with_slots(monkeypatch, statuses):
    """Gateway, который отвечает заданными кодами подряд; ожидание слота идёт без пауз."""
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    pending = list(statuses)

    def handle(request):
        return httpx2.Response(
            pending.pop(0), json={"version": "0", "type": "session.create", "session_id": "s"}
        )

    return httpx2.Client(base_url="http://test", transport=httpx2.MockTransport(handle)), pending


def test_session_opening_waits_for_a_free_session_slot(monkeypatch):
    """Песочница скрытых тестов соседней попытки занимает четвёртый слот: попытка не теряется."""
    client, pending = gateway_with_slots(monkeypatch, [503, 503, 200])
    with client:
        assert runner.open_session(client, "session.create", "s", files={}) == 2
    assert pending == []


def test_session_opening_gives_up_after_the_wait_limit(monkeypatch):
    monkeypatch.setattr(runner, "SESSION_WAIT_S", 0)
    client, pending = gateway_with_slots(monkeypatch, [503, 503, 200])
    with client, pytest.raises(httpx2.HTTPStatusError):
        runner.open_session(client, "session.create", "s", files={})
    assert pending == [503, 200]


def test_session_opening_does_not_wait_on_other_rejections(monkeypatch):
    client, pending = gateway_with_slots(monkeypatch, [409, 200])
    with client, pytest.raises(httpx2.HTTPStatusError):
        runner.open_session(client, "session.create", "s", files={})
    assert pending == [200]
