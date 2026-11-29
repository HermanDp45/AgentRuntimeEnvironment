"""Один процесс Hermes на запуск. Единственный транспорт — сокет харнесса."""

import json
import os
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
from pathlib import Path


def conversation(pipe, request):
    import httpx
    from openai import OpenAI
    from run_agent import AIAgent

    def exchange(body):
        pipe.write(json.dumps(body, ensure_ascii=False).encode() + b"\n")
        pipe.flush()
        raw = pipe.readline(4 * 1024 * 1024)
        if not raw.endswith(b"\n"):
            raise EOFError("Harness disconnected")
        return json.loads(raw)

    class Transport(httpx.BaseTransport):
        def handle_request(self, sdk_request):
            payload = json.loads(sdk_request.content)
            body = exchange({"type": "model", "messages": payload["messages"]})
            choice = body["choices"][0]
            fields = {"id": "chatcmpl-are", "created": 0, "model": body.get("model") or "are"}
            if not payload.get("stream"):
                return httpx.Response(200, json={**fields, **body, "object": "chat.completion"})
            delta = dict(choice["message"])
            if calls := delta.get("tool_calls"):
                delta["tool_calls"] = [dict(c, index=i) for i, c in enumerate(calls)]
            chunk = dict(fields, object="chat.completion.chunk")
            frames = [
                dict(chunk, choices=[dict(index=0, delta=delta, finish_reason=None)]),
                dict(
                    chunk, choices=[dict(index=0, delta={}, finish_reason=choice["finish_reason"])]
                ),
                dict(chunk, choices=[], usage=body.get("usage", {})),
            ]
            data = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=data + "data: [DONE]\n\n",
            )

    class SandboxAgent(AIAgent):
        def _create_openai_client(self, kwargs, **_):
            return OpenAI(
                api_key="local",
                base_url="http://localhost/v1",
                max_retries=0,
                http_client=httpx.Client(transport=Transport(), trust_env=False),
            )

        def _execute_tool_calls(
            self, assistant_message, messages, effective_task_id, api_call_count=0
        ):
            calls = [
                {"id": call.id, "name": call.function.name, "arguments": call.function.arguments}
                for call in assistant_message.tool_calls
            ]
            results = exchange({"type": "tools", "calls": calls})
            if [x.get("tool_call_id") for x in results] != [call["id"] for call in calls]:
                raise ValueError("Unexpected tool results")
            messages.extend(results)

    history = request["history"]
    agent = SandboxAgent(
        model="are",
        base_url="http://localhost/v1",
        api_key="local",
        provider="custom",
        api_mode="chat_completions",
        enabled_toolsets=[],
        quiet_mode=True,
        skip_memory=True,
        skip_context_files=True,
        skip_background_review=True,
        max_iterations=request["max_iterations"],
        max_tokens=request["max_tokens"],
        ephemeral_system_prompt=history[0]["content"],
    )
    try:
        agent.tools = request["tools"]
        agent.valid_tool_names = {tool["function"]["name"] for tool in agent.tools}
        result = agent.run_conversation(history[-1]["content"], conversation_history=history[1:-1])
        if result.get("error") or not result.get("completed"):
            return
        pipe.write(json.dumps({"type": "final", "text": result["final_response"]}).encode() + b"\n")
        pipe.flush()
    finally:
        agent.close()


class Worker(socketserver.BaseRequestHandler):
    def handle(self):
        # Hermes может ждать повтора запроса после отмены задачи и закрытия сокета.
        watcher = select.poll()
        watcher.register(self.request, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
        with (
            tempfile.TemporaryDirectory() as home,
            subprocess.Popen(
                [sys.executable, __file__, "--conversation", str(self.request.fileno())],
                cwd=home,
                env={**os.environ, "HERMES_HOME": home, "HOME": home, "XDG_CACHE_HOME": home},
                pass_fds=(self.request.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as worker,
        ):
            try:
                while worker.poll() is None and not watcher.poll(250):
                    pass
            finally:
                if worker.poll() is None:
                    worker.kill()


def serve():
    path = Path("/bridge/hermes.sock")
    path.unlink(missing_ok=True)
    with socketserver.ForkingUnixStreamServer(str(path), Worker) as server:
        server.max_children = 4
        path.chmod(0o600)
        server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--conversation"]:
        with (
            socket.socket(fileno=int(sys.argv[2])) as connection,
            connection.makefile("rwb") as pipe,
        ):
            raw = pipe.readline(2 * 1024 * 1024)
            if raw.endswith(b"\n"):
                try:
                    conversation(pipe, json.loads(raw))
                except Exception:
                    pipe.write(b'{"type":"error"}\n')
    else:
        serve()
