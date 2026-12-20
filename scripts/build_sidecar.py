"""Build and smoke-test the self-contained FastAPI sidecar for the current OS.

Run inside the project virtual environment after installing requirements-desktop.txt.
The generated binary is intentionally ignored by Git; Windows CI rebuilds it.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def smoke_test(binary: Path) -> None:
    port = free_port()
    token = "isolated-packaged-smoke-token"
    with tempfile.TemporaryDirectory(prefix="ultron-sidecar-smoke-") as temporary:
        temp = Path(temporary)
        log_path = temp / "runtime.log"
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env.update(
            ULTRON_DATA_DIR=str(temp / "data"),
            ULTRON_WORKSPACE_DIR=str(temp / "workspace"),
            ULTRON_API_TOKEN=token,
            ULTRON_NATIVE_SHELL="1",
            ULTRON_HOST="127.0.0.1",
            ULTRON_PORT=str(port),
            PYTHONUNBUFFERED="1",
        )
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [str(binary), "--host", "127.0.0.1", "--port", str(port)],
                cwd=temp,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 90
                last_error = "no response"
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Packaged runtime exited with code {process.returncode}")
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/health",
                        headers={"Authorization": f"Bearer {token}", "X-Ultron-Native": "1"},
                    )
                    try:
                        with urllib.request.urlopen(request, timeout=2) as response:
                            body = json.load(response)
                        if body.get("product") == "ULTRON ONE" and body.get("status") == "ok":
                            print(f"Packaged sidecar smoke passed on loopback port {port}.")
                            return
                        last_error = f"unexpected health payload: {body}"
                    except Exception as error:  # Startup connection retries are expected.
                        last_error = str(error)
                    time.sleep(0.25)
                raise RuntimeError(f"Packaged runtime did not become ready: {last_error}")
            finally:
                stop_process(process)
        if process.returncode not in (0, -15, 143, 1):
            print(log_path.read_text(encoding="utf-8", errors="replace")[-8000:])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-smoke-test", action="store_true")
    args = parser.parse_args()

    try:
        import PyInstaller  # noqa: F401
    except ImportError as error:
        raise SystemExit("PyInstaller is missing. Install requirements-desktop.txt in the active venv.") from error

    name = "ultron-runtime.exe" if os.name == "nt" else "ultron-runtime"
    output_dir = ROOT / "src-tauri" / "binaries"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / name

    with tempfile.TemporaryDirectory(prefix="ultron-pyinstaller-") as temporary:
        temp = Path(temporary)
        dist = temp / "dist"
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--name",
            Path(name).stem,
            "--distpath",
            str(dist),
            "--workpath",
            str(temp / "build"),
            "--specpath",
            str(temp),
            "--paths",
            str(ROOT),
            "--collect-submodules",
            "backend",
            "--collect-submodules",
            "uvicorn",
            "--collect-all",
            "tzdata",
            str(ROOT / "runtime_entry.py"),
        ]
        if os.name == "nt":
            # requirements-desktop.txt installs this Windows-only dependency.
            # Bundle it so the packaged opt-in can load UIA without asking a
            # user to install Python packages into a one-file executable.
            command[-1:-1] = [
                "--collect-all", "uiautomation",
                "--collect-all", "comtypes",
            ]
        print("Building the self-contained Python sidecar…", flush=True)
        subprocess.run(command, cwd=ROOT, check=True)
        built = dist / name
        if not built.is_file():
            raise RuntimeError(f"PyInstaller did not produce {built}")
        shutil.copy2(built, output)

    print(f"Sidecar written to {output} ({output.stat().st_size / 1024**2:.1f} MiB)")
    if not args.skip_smoke_test:
        smoke_test(output)


if __name__ == "__main__":
    main()
