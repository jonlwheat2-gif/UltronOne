"""Create a verified source-only backup ZIP, excluding runtime data and secrets."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT.parent / "ultron-one-source-2026-12-18.zip"
EXCLUDED_DIRS = {
    ".git", ".venv", ".arena", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "__pycache__", "node_modules", "dist", "build", "target", "binaries", "gen",
    "data", "coverage", ".next", ".svelte-kit", ".turbo", ".vite",
}
EXCLUDED_FILES = {
    ".env", ".env.local", ".env.development", ".env.production", ".master.key",
    ".DS_Store", "Thumbs.db", ".netrc", ".npmrc", ".git-credentials",
    "credentials.json", "token.json", "service-account.json", "id_rsa", "id_ed25519",
}
EXCLUDED_SUFFIXES = {
    ".pyc", ".pyo", ".db", ".db-shm", ".db-wal", ".sqlite", ".sqlite3",
    ".key", ".pem", ".p12", ".pfx", ".exe", ".msi", ".dll", ".so", ".dylib",
    ".log", ".tmp", ".swp",
}
WORKSPACE_SOURCE_FILES = {".gitkeep", "README.md"}


def excluded(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    if any(part in EXCLUDED_DIRS for part in relative.parts[:-1]):
        return True
    if relative.parts[0] == "workspace" and path.name not in WORKSPACE_SOURCE_FILES:
        return True
    if path.name.startswith(".env") and path.name != ".env.example":
        return True
    return path.name in EXCLUDED_FILES or path.suffix.lower() in EXCLUDED_SUFFIXES


def main() -> None:
    files: list[Path] = []
    for directory, dirnames, filenames in os.walk(ROOT, followlinks=False):
        current = Path(directory)
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in EXCLUDED_DIRS and not (current / name).is_symlink()
        )
        if current == ROOT / "workspace":
            dirnames[:] = []
        for name in sorted(filenames):
            path = current / name
            if path.is_symlink() or excluded(path):
                continue
            files.append(path)

    entries = []
    private_key_header = b"-----BEGIN " + b"PRIVATE KEY-----"
    rsa_private_key_header = b"-----BEGIN " + b"RSA PRIVATE KEY-----"
    for path in files:
        data = path.read_bytes()
        if private_key_header in data or rsa_private_key_header in data:
            raise RuntimeError(f"Private-key material detected; refusing to archive {path}")
        entries.append({
            "path": path.relative_to(ROOT).as_posix(),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })

    # Import only the static registry; do not open or copy the runtime database.
    sys.path.insert(0, str(ROOT))
    from backend.desktop.catalog import FEATURES
    counts = Counter(feature["status"] for feature in FEATURES)
    manifest = {
        "product": "ULTRON ONE",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "archive_root": "ultron-one/",
        "source_file_count": len(entries),
        "capability_counts": {
            "ready": counts["ready"],
            "partial": counts["partial"],
            "planned": counts["planned"],
            "total": len(FEATURES),
        },
        "validation": "See docs/VALIDATION.md; native Windows build and hardware validation are incomplete.",
        "excluded": {
            "directories": sorted(EXCLUDED_DIRS),
            "files": sorted(EXCLUDED_FILES),
            "suffixes": sorted(EXCLUDED_SUFFIXES),
            "workspace": "Only workspace/README.md and workspace/.gitkeep are included.",
        },
        "files": entries,
    }

    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.write(path, f"ultron-one/{path.relative_to(ROOT).as_posix()}")
        archive.writestr(
            "ultron-one/BACKUP-MANIFEST.json",
            json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"),
        )

    with zipfile.ZipFile(OUTPUT) as archive:
        corrupt = archive.testzip()
        if corrupt:
            raise RuntimeError(f"ZIP CRC validation failed for {corrupt}")
        names = archive.namelist()
        forbidden_parts = EXCLUDED_DIRS - {"gen", "build", "dist", "target"}
        for name in names:
            parts = Path(name).parts
            if any(part in forbidden_parts for part in parts[1:-1]):
                raise RuntimeError(f"Excluded directory slipped into archive: {name}")
            if name.endswith("/.env") or "/data/" in name or "/node_modules/" in name or "/target/" in name:
                raise RuntimeError(f"Sensitive/generated content slipped into archive: {name}")
        for entry in entries:
            data = archive.read(f"ultron-one/{entry['path']}")
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise RuntimeError(f"Archive hash mismatch: {entry['path']}")

    data = OUTPUT.read_bytes()
    print(json.dumps({
        "archive": str(OUTPUT),
        "bytes": len(data),
        "source_files": len(files),
        "sha256": hashlib.sha256(data).hexdigest(),
        "md5": hashlib.md5(data).hexdigest(),
        "capabilities": manifest["capability_counts"],
        "crc_and_file_hashes_verified": True,
    }, indent=2))


if __name__ == "__main__":
    main()
