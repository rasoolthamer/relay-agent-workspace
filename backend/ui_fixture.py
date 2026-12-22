"""Serve only a disposable demo database for the browser regression suite."""

import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config


def main():
    with tempfile.TemporaryDirectory() as scratch, socket.socket() as sock:
        os.environ.update(
            DATABASE_URL="sqlite:///" + Path(scratch, "ui.db").as_posix(),
            RELAY_MODEL_MODE="demo",
            RELAY_SECURE_COOKIE="0",
            RELAY_STATIC_DIR="../frontend/dist",
        )
        for key in ("COMPOSIO_API_KEY", "RELAY_SANDBOX_URL", "RELAY_MCP_SERVERS"):
            os.environ.pop(key, None)
        command.upgrade(Config("alembic.ini"), "head")
        from relay.api import create_app
        from relay.db import make_engine
        from relay.worker import Worker

        engine = make_engine()
        worker = Worker(engine)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(engine), log_level="error"))

        def control():
            for command_line in sys.stdin:
                if command_line.strip() == "tick":
                    worker.tick()
            server.should_exit = True

        threading.Thread(target=control, daemon=True).start()
        print(sock.getsockname()[1], flush=True)
        server.run(sockets=[sock])
        engine.dispose()


if __name__ == "__main__":
    main()
