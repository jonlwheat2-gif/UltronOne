"""Generate original ULTRON ONE icons using only the Python standard library."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src-tauri" / "icons"


def png(size: int) -> bytes:
    rows = []
    center = (size - 1) / 2
    for y in range(size):
        row = bytearray([0])  # PNG filter: None
        for x in range(size):
            dx, dy = x - center, y - center
            radius = math.hypot(dx, dy) / (size / 2)
            angle = math.atan2(dy, dx)
            # Dark rounded-square field with a subtle radial glow.
            glow = max(0.0, 1.0 - radius)
            base = (7 + int(7 * glow), 9 + int(8 * glow), 14 + int(12 * glow), 255)
            color = base
            outer = abs(radius - 0.68) < 0.025
            inner = abs(radius - 0.36) < 0.035
            core = radius < 0.12
            ticks = 0.82 < radius < 0.98 and min(
                abs(math.sin(angle)), abs(math.cos(angle))
            ) < 0.055
            if outer or ticks:
                color = (255, 90 + int(35 * glow), 73, 255)
            elif inner:
                color = (103, 232, 249, 255)
            elif core:
                color = (255, 116, 101, 255)
            row.extend(color)
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")


def ico(images: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    directory = []
    payloads = []
    for size, data in images:
        directory.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        payloads.append(data)
        offset += len(data)
    return header + b"".join(directory) + b"".join(payloads)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    images = {size: png(size) for size in (16, 32, 48, 64, 128, 256, 512, 1024)}
    (OUT / "icon.png").write_bytes(images[1024])
    (OUT / "32x32.png").write_bytes(images[32])
    (OUT / "128x128.png").write_bytes(images[128])
    (OUT / "128x128@2x.png").write_bytes(images[256])
    (OUT / "icon.ico").write_bytes(ico([(size, images[size]) for size in (16, 32, 48, 256)]))
    (OUT / "icon.svg").write_text("""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#08090d"/><circle cx="32" cy="32" r="22" fill="none" stroke="#ff5a49" stroke-width="2"/><circle cx="32" cy="32" r="12" fill="none" stroke="#67e8f9" stroke-width="2"/><circle cx="32" cy="32" r="4" fill="#ff7465"/><path d="M32 3v8M32 53v8M3 32h8M53 32h8" stroke="#ff5a49" stroke-width="2"/></svg>""", encoding="utf-8")
    print(f"Generated original icons in {OUT}")


if __name__ == "__main__":
    main()
