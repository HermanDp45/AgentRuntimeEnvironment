"""Три инструмента: схема для модели, проверка вызова и подготовка diff."""

import difflib
import json

from contracts.v0 import Failed, ReadFile, RunCommand, WriteFile

SPECS = {
    "read_file": (
        ReadFile,
        "Read a text file (utf-8 by default, or explicit cp1251) "
        "relative to /work; returns content and SHA-256.",
    ),
    "write_file": (
        WriteFile,
        "Write a text file with the original encoding (utf-8 or cp1251) "
        "after approval. Use its SHA-256 or missing for a new file.",
    ),
    "run_command": (
        RunCommand,
        "Run a shell command in /work after approval; returns exit code and output.",
    ),
}


def failure(kind, code):
    return Failed(
        status="error", error={"kind": kind, "code": code, "message": code.replace("_", " ")}
    )


def schemas():
    tools = []
    for name, (model, description) in SPECS.items():
        parameters = model.model_json_schema()
        parameters["properties"].pop("kind")
        parameters["required"].remove("kind")
        parameters.pop("title", None)
        tools.append(
            {
                "type": "function",
                "function": {"name": name, "description": description, "parameters": parameters},
            }
        )
    return tools


def parse(call):
    model, _ = SPECS[call["function"]["name"]]
    arguments = json.loads(call["function"]["arguments"])
    if not isinstance(arguments, dict) or "kind" in arguments:
        raise ValueError("Expected tool arguments without kind")
    return model.model_validate({**arguments, "kind": model.__name__})


def target(operation):
    """Поле события инструмента о том, над чем работа: путь к файлу; у команды только вид."""
    return {"path": operation.path} if isinstance(operation, (ReadFile, WriteFile)) else {}


async def preview(operation, execute):
    data = {"operation": operation.model_dump()}
    if isinstance(operation, WriteFile):
        old = await execute(
            ReadFile(kind="ReadFile", path=operation.path, encoding=operation.encoding)
        )
        if old.status == "error":
            if old.error.code != "not_found" or operation.expected_sha256 != "missing":
                return old, None
            content, sha = "", "missing"
        elif old.status == "ok":
            content, sha = old.value["content"], old.value["sha256"]
        else:
            return old, None
        if sha != operation.expected_sha256:
            return failure("sandbox", "write_conflict"), None
        data["diff"] = "\n".join(
            difflib.unified_diff(
                content.splitlines(),
                operation.content.splitlines(),
                fromfile=operation.path,
                tofile=operation.path,
                lineterm="",
            )
        )
    return None, data
