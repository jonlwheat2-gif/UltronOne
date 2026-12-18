"""Packaged local runtime entry point for the Windows desktop sidecar."""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="ULTRON ONE local runtime")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    # A packaged app must never write user data into Program Files or its temp
    # extraction directory. The native launcher supplies per-user paths.
    if getattr(__import__("sys"), "frozen", False):
        default_data = Path.home() / "AppData" / "Local" / "UltronOne"
        os.environ.setdefault("ULTRON_DATA_DIR", str(default_data))
        os.environ.setdefault("ULTRON_WORKSPACE_DIR", str(default_data / "workspace"))

    import uvicorn
    from backend.main import app

    uvicorn.run(app, host=args.host, port=args.port, reload=False, log_level="info")


if __name__ == "__main__":
    main()
