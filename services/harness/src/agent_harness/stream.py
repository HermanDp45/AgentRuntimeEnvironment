"""Сборка одного ответа Chat Completions из событий провайдера."""

import json
import time


async def read_completion(response, limit, publish):
    message = {"role": "assistant", "content": None}
    calls = {}
    contents = {"content": [], "reasoning_content": [], "reasoning": []}
    pending = []
    channel = None
    last_publish = 0
    size = 0
    model, usage, finish = "", {}, None

    def flush():
        nonlocal last_publish
        if pending:
            publish(channel, "".join(pending))
            pending.clear()
            last_publish = time.monotonic()

    def fragment(value):
        nonlocal size
        if not isinstance(value, str):
            raise ValueError("Invalid delta")
        size += len(value.encode())
        if size > limit:
            raise ValueError("Model reply too large")
        return value

    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        value = line[5:].strip()
        if value == "[DONE]":
            if finish is None:
                break
            flush()
            for key, pieces in contents.items():
                if pieces:
                    message[key] = "".join(pieces)
            if calls:
                if set(calls) != set(range(len(calls))):
                    raise ValueError("Missing tool index")
                message["tool_calls"] = [calls[i] for i in range(len(calls))]
            return {
                "model": model,
                "usage": usage,
                "choices": [{"message": message, "finish_reason": finish}],
            }
        frame = json.loads(value)
        if frame.get("usage") is not None:
            if not isinstance(frame["usage"], dict):
                raise ValueError("Invalid usage")
            usage = frame["usage"]
        model = frame.get("model", model)
        if not (choices := frame["choices"]):
            continue
        choice = choices[0]
        if len(choices) != 1 or choice.get("index", 0) != 0:
            raise ValueError("Unexpected choice")
        delta = choice["delta"]
        if finish is not None:
            # LiteLLM завершает поток пустой delta с отдельной статистикой.
            if frame.get("usage") is not None and not delta and not choice.get("finish_reason"):
                continue
            raise ValueError("Data after finish")
        if delta.get("role", "assistant") != "assistant":
            raise ValueError("Invalid role")
        reasoning_key = "reasoning_content" if delta.get("reasoning_content") else "reasoning"
        for key in (reasoning_key, "content"):
            if piece := delta.get(key):
                fragment(piece)
                kind = "content" if key == "content" else "reasoning_content"
                if channel != kind:
                    flush()
                    channel = kind
                contents[key].append(piece)
                pending.append(piece)
                if time.monotonic() - last_publish >= 0.05:
                    flush()
        for part in delta.get("tool_calls") or []:
            i = part["index"]
            if type(i) is not int or not 0 <= i < 8 or part.get("type", "function") != "function":
                raise ValueError("Invalid tool delta")
            call = calls.setdefault(
                i,
                {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            call["id"] += fragment(part.get("id") or "")
            for key, piece in (part.get("function") or {}).items():
                if key in ("name", "arguments") and piece is not None:
                    call["function"][key] += fragment(piece)
        finish = choice.get("finish_reason")
    raise ValueError("Incomplete provider stream")
