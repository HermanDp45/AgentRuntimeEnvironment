import pytest

from agent_harness.hermes import bind_tool_calls


def parallel_reads():
    calls = [
        {"id": "provider-a", "function": {"name": "read_file", "arguments": '{"path":"a"}'}},
        {"id": "provider-b", "function": {"name": "read_file", "arguments": '{"path":"b"}'}},
    ]
    dispatched = [{"id": f"hermes-{index}", **call["function"]} for index, call in enumerate(calls)]
    return calls, dispatched


def test_parallel_reads_use_the_ids_expected_by_hermes():
    calls, dispatched = parallel_reads()
    assert bind_tool_calls(calls, dispatched)
    assert [(call["function"]["arguments"], call["id"]) for call in calls] == [
        ('{"path":"a"}', "hermes-0"),
        ('{"path":"b"}', "hermes-1"),
    ]


@pytest.mark.parametrize("change", ["reordered", "duplicate", "different_tool", "missing"])
def test_mismatched_batch_keeps_provider_calls_intact(change):
    calls, dispatched = parallel_reads()
    if change == "reordered":
        dispatched.reverse()
    elif change == "duplicate":
        dispatched[1]["id"] = dispatched[0]["id"]
    elif change == "different_tool":
        dispatched[1]["name"] = "write_file"
    else:
        dispatched.pop()
    assert not bind_tool_calls(calls, dispatched)
    assert [call["id"] for call in calls] == ["provider-a", "provider-b"]
