"""Мост между циклом Hermes и существующей политикой выполнения инструментов."""

import asyncio
import json
from contextlib import asynccontextmanager

from agent_harness.loop import Stop
from agent_harness.tools import failure

SOCKET = "/bridge/hermes.sock"


def bind_tool_calls(calls, dispatched):
    """Hermes нормализует ID группы. Имя, аргументы и порядок определяют операции."""
    if not calls or len(calls) != len(dispatched):
        return False
    for provider, hermes in zip(calls, dispatched, strict=True):
        function = provider["function"]
        if (function["name"], function["arguments"]) != (hermes["name"], hermes["arguments"]):
            return False
    for batch in (calls, dispatched):
        ids = [call["id"] for call in batch]
        if not all(isinstance(value, str) and value for value in ids) or len(set(ids)) != len(ids):
            return False
    for provider, hermes in zip(calls, dispatched, strict=True):
        provider["id"] = hermes["id"]
    return True


@asynccontextmanager
async def hermes_run(model, config):
    try:
        reader, writer = await asyncio.open_unix_connection(SOCKET, limit=2 * 1024 * 1024)
    except OSError:
        raise Stop(failure("transport", "hermes_unavailable")) from None
    try:
        yield HermesTurn(model, config, reader, writer)
    finally:
        writer.close()
        await writer.wait_closed()


class HermesTurn:
    def __init__(self, model, config, reader, writer):
        self.model, self.config = model, config
        self.reader, self.writer = reader, writer
        self.pending = 0

    async def send(self, body):
        self.writer.write(json.dumps(body, ensure_ascii=False).encode() + b"\n")
        await self.writer.drain()

    async def complete(self, history, tools, max_tokens, model_profile, publish):
        if self.pending:
            await self.send(history[-self.pending :])
        else:
            await self.send(
                {
                    "history": history,
                    "tools": tools,
                    "max_tokens": max_tokens,
                    "max_iterations": self.config["max_model_calls"],
                }
            )
        completion = None
        while line := await self.reader.readline():
            event = json.loads(line)
            if event["type"] == "model" and completion is None:
                messages = event["messages"]
                if len(json.dumps(messages).encode()) > self.config["max_context_bytes"]:
                    raise Stop(failure("limit", "context_limit"))
                completion = await self.model.complete(
                    messages, tools, max_tokens, model_profile, publish
                )
                await self.send(completion)
            elif completion is not None and event["type"] in ("tools", "final"):
                choice = completion["choices"][0]
                if event["type"] == "tools":
                    calls = choice["message"].get("tool_calls") or []
                    if not bind_tool_calls(calls, event["calls"]):
                        raise Stop(failure("model", "hermes_tool_calls_mismatch"))
                    self.pending = len(calls)
                    return completion
                elif not choice["message"].get("tool_calls") and event["text"]:
                    choice["message"]["content"] = event["text"]
                    return completion
                break
            else:
                break
        raise Stop(failure("model", "hermes_incomplete"))
