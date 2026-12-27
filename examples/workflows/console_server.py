"""Run the offline console sample on a literal loopback address.

This file is intentionally an explicit embedding example.  Replace
``FixtureSessionAdapter`` with an already-authenticated Ashnazg session adapter
owned by the caller before using it with a real local session.  It never
discovers devices, imports a user module, or opens a non-loopback socket.
"""

from __future__ import annotations

import json
from pathlib import Path
import secrets
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.workflows.console import FixtureSessionAdapter, ConsoleController, create_server


def main() -> int:
    fixture = json.loads((ROOT / "examples" / "workflows" / "console-session.json").read_text(encoding="utf-8"))
    adapter = FixtureSessionAdapter(fixture)
    controller = ConsoleController(adapter)
    controller.snapshot()
    token = secrets.token_urlsafe(32)
    server = create_server(controller, host="127.0.0.1", port=0, token=token)
    host, port = server.server_address[:2]
    print(f"Open http://{host}:{port}/ in a browser on this machine.")
    print("Choose Connect in the blank page and enter this bearer token: " + token)
    print("Stop with Ctrl-C; this is an offline fixture, not device evidence.")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
