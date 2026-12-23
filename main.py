#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-stocks-week-01.

Copies PREDICTED.json from the bot directory to the output directory
byte-for-byte. Deterministic: no timestamps, no randomness, no network.
Running it twice produces identical output bytes.
"""
import hashlib
import os
import sys
from pathlib import Path


def copy_predicted(bot_dir: Path, output_dir: Path) -> Path:
    src = bot_dir / "PREDICTED.json"
    if not src.is_file():
        raise FileNotFoundError(f"PREDICTED.json not found in {bot_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    dst = output_dir / "PREDICTED.json"
    # Read/write raw bytes so the copy is byte-identical to the source,
    # then verify by hash; a mismatch is a hard failure, never silent.
    data = src.read_bytes()
    if dst.resolve() != src.resolve():
        dst.write_bytes(data)
    if hashlib.sha256(dst.read_bytes()).digest() != hashlib.sha256(data).digest():
        raise IOError(f"copy verification failed: {dst} differs from {src}")
    return dst


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        dst = copy_predicted(bot_dir, output_dir)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"copied PREDICTED.json -> {dst} ({dst.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
