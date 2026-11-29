"""Запуск штатного раннера с записью последовательности операций без содержимого файлов."""

import json
import sys
from pathlib import Path

from baf import runner
from client import api


def main():
    trace = Path(sys.argv.pop(1))
    events = api.events

    def observe(client, run, **kwargs):
        with trace.open("a", encoding="utf-8") as output:
            for event in events(client, run, **kwargs):
                data = event.get("data", {})
                if data.get("phase") in ("model_reply", "requested", "executed"):
                    row = {
                        k: data[k]
                        for k in ("phase", "model_call", "operation_id", "kind", "status")
                        if k in data
                    }
                    print(json.dumps({"run_id": run, **row}), file=output)
                yield event

    api.events = observe
    return runner.main()


if __name__ == "__main__":
    raise SystemExit(main())
