"""Проверка SSE из контейнера харнесса на одном искусственном инструменте."""

import asyncio
import json
import sys
import time

import httpx2

from agent_harness.clients import ModelClient
from agent_harness.loop import Stop

TOOL = {
    "type": "function",
    "function": {
        "name": "get_number",
        "parameters": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
        },
    },
}


async def main(profile, round_trip):
    started = time.monotonic()
    events = []

    def publish(channel, text):
        events.append(
            {"channel": channel, "chars": len(text), "s": round(time.monotonic() - started, 3)}
        )

    async with httpx2.AsyncClient(base_url="http://llm-proxy:8000", timeout=60) as http:
        model = ModelClient(http, {"max_reply_bytes": 262144})
        try:
            history = [{"role": "user", "content": "Call get_number with n=7."}]
            reply = await model.complete(
                history,
                [TOOL],
                256,
                profile,
                publish,
            )
            calls = reply["choices"][0]["message"].get("tool_calls") or []
            passed = (
                len(calls) == 1
                and calls[0]["function"]["name"] == "get_number"
                and json.loads(calls[0]["function"]["arguments"]) == {"n": 7}
            )
            report = {"passed": passed, "model": reply["model"], "usage": reply["usage"]}
            if passed and round_trip:
                history.extend(
                    [
                        reply["choices"][0]["message"],
                        {"role": "tool", "tool_call_id": calls[0]["id"], "content": "7"},
                    ]
                )
                final = await model.complete(history, [TOOL], 512, profile, publish)
                answer = final["choices"][0]["message"]["content"] or ""
                report.update(
                    final=answer,
                    final_usage=final["usage"],
                    passed="7" in answer and any(x["channel"] == "content" for x in events),
                )
        except Stop as error:
            report = {"passed": False, "error": error.result.error.code}
    print(json.dumps({**report, "profile": profile, "events": events}, indent=2))


asyncio.run(main(sys.argv[1], "--round-trip" in sys.argv[2:]))
