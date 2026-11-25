"""Обрыв экспорта при живой сессии и новое подключение той же папки."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from client import api
from client.remote import RemoteWorkdir


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    parser.add_argument("control")
    parser.add_argument("url")
    args = parser.parse_args()
    ssh = ["ssh", "-S", args.control, "-o", "BatchMode=yes", "--", args.host]
    token = subprocess.check_output(
        [*ssh, "cat /opt/are-checkpoint/client-token"], text=True
    ).strip()
    checks = []
    with tempfile.TemporaryDirectory() as folder, api.connect(args.url, token) as client:
        note = Path(folder) / "note.txt"
        note.write_text("before")
        for text in ("before", "after"):
            session = uuid4()
            work = RemoteWorkdir(folder, session, args.host, args.control)
            try:
                api.post(
                    client,
                    "/v0/sessions",
                    "session.create",
                    session_id=str(session),
                    port=work.server_port,
                    export_token=work.token,
                )
                path = f"/v0/sessions/{session}/files"
                response = client.get(path)
                response.raise_for_status()
                assert response.json()["files"]["note.txt"]["content"] == text
                if text == "before":
                    work.close()
                    work = None
                    failed = client.get(path)
                    assert failed.is_error
                    checks.append({"export_disconnected_http": failed.status_code})
                    assert note.read_text() == "before"
                    note.write_text("after")
                else:
                    checks.append("new_session_reads_client_edit")
            finally:
                try:
                    api.post(client, "/v0/close", "session.close", session_id=str(session))
                finally:
                    if work:
                        work.close()
            name = "/run/are-workdirs/" + session.hex
            subprocess.run([*ssh, f"test ! -e {name} && test ! -e {name}.sock"], check=True)
            checks.append("mount_and_socket_removed")
    print(json.dumps({"passed": True, "checks": checks}))


if __name__ == "__main__":
    main()
