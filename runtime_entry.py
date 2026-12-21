"""Packaged local runtime entry point for the Windows desktop sidecar."""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def resolve_listener(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve CLI-over-environment listener inputs before importing config."""
    host = args.host if args.host is not None else os.getenv("ULTRON_HOST", "127.0.0.1")
    port = args.port if args.port is not None else os.getenv("ULTRON_PORT", "8765")
    return host, str(port)


def main() -> None:
    parser = argparse.ArgumentParser(description="ULTRON ONE local runtime")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    # A packaged app must never write user data into Program Files or its temp
    # extraction directory. The native launcher supplies per-user paths.
    if getattr(__import__("sys"), "frozen", False):
        default_data = Path.home() / "AppData" / "Local" / "UltronOne"
        os.environ.setdefault("ULTRON_DATA_DIR", str(default_data))
        os.environ.setdefault("ULTRON_WORKSPACE_DIR", str(default_data / "workspace"))

    host, port = resolve_listener(args)
    # Config must validate the actual CLI listener, not a different environment
    # default. Explicit CLI values intentionally take precedence over the env.
    os.environ["ULTRON_HOST"] = host
    os.environ["ULTRON_PORT"] = port

    import uvicorn
    from backend.config import HOST, PORT
    from backend.main import app

    uvicorn.run(app, host=HOST, port=PORT, reload=False, log_level="info")


if __name__ == "__main__":
    main()
