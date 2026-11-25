import asyncio
import json

import httpx2
import pytest

from agent_harness.clients import ModelClient
from agent_harness.loop import Stop


def frame(delta, finish=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return ("data: " + json.dumps({"choices": [choice]}) + "\n\n").encode()


@pytest.mark.parametrize("reasoning_key", ["reasoning_content", "reasoning"])
def test_stream_publishes_before_finish_and_assembles_tools_by_index(reasoning_key):
    published = []

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield frame({reasoning_key: "Сверяю"})
            assert published == [("reasoning_content", "Сверяю")]
            yield frame({"content": "Ответ"})
            yield frame(
                {
                    "tool_calls": [
                        {
                            "index": 1,
                            "id": "b",
                            "function": {"name": "write_file", "arguments": '{"p"'},
                        },
                        {"index": 0, "id": "a", "function": {"name": "read_", "arguments": "{}"}},
                    ]
                }
            )
            yield frame(
                {
                    "tool_calls": [
                        {"index": 0, "function": {"name": "file"}},
                        {"index": 1, "function": {"arguments": ":1}"}},
                    ]
                },
                "tool_calls",
            )
            yield b'data: {"choices":[{"index":0,"delta":{}}],"usage":{"total_tokens":8}}\n\n'
            yield b"data: [DONE]\n\n"

    def provider(request):
        assert json.loads(request.content)["stream"]
        return httpx2.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Stream())

    async def run():
        async with httpx2.AsyncClient(
            base_url="http://llm", transport=httpx2.MockTransport(provider)
        ) as http:
            return await ModelClient(http, {"max_reply_bytes": 512}).complete(
                [], [], 100, None, lambda *args: published.append(args)
            )

    result = asyncio.run(run())
    message = result["choices"][0]["message"]
    assert message["content"] == "Ответ"
    assert message[reasoning_key] == "Сверяю"
    assert published == [("reasoning_content", "Сверяю"), ("content", "Ответ")]
    assert [call["id"] for call in message["tool_calls"]] == ["a", "b"]
    assert [call["function"] for call in message["tool_calls"]] == [
        {"name": "read_file", "arguments": "{}"},
        {"name": "write_file", "arguments": '{"p":1}'},
    ]
    assert result["usage"] == {"total_tokens": 8}


@pytest.mark.parametrize("suffix", [b"", b"data: [DONE]\n\n", frame({}, "stop")])
def test_incomplete_tool_stream_cannot_return_an_executable_reply(suffix):
    partial = frame({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "run_command"}}]})

    async def run():
        response = httpx2.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=partial + suffix
        )
        async with httpx2.AsyncClient(
            base_url="http://llm", transport=httpx2.MockTransport(lambda _: response)
        ) as http:
            await ModelClient(http, {"max_reply_bytes": 128}).complete(
                [], [], 100, None, lambda *_: None
            )

    with pytest.raises(Stop) as error:
        asyncio.run(run())
    assert error.value.result.error.code == "invalid_model_reply"
