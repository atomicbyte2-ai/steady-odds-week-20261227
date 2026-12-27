"""Sandbox entrypoint: copy PREDICTED.json next to this file into the output dir.

Stdlib only, no network. Paths resolve from this file's directory (or the
MAKEFUN_BOT_DIR override the grader sets), never from the working directory,
so the copy is byte-identical on every run.
"""

import json
import os
import sys
from pathlib import Path

MAX_BIND_BYTES = 16_384  # intake cap for PREDICTED.json


def source_path() -> Path:
    override = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    base = Path(override) if override else Path(__file__).resolve().parent
    return base / "PREDICTED.json"


def main() -> int:
    src = source_path()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip() or "/output")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        payload = src.read_bytes()
    except OSError as exc:
        print(f"cannot read {src}: {exc}", file=sys.stderr)
        return 1
    if len(payload) > MAX_BIND_BYTES:
        print(f"PREDICTED.json is {len(payload)} bytes, over the cap", file=sys.stderr)
        return 1
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"PREDICTED.json is not valid UTF-8 JSON: {exc}", file=sys.stderr)
        return 1
    if not parsed.get("handle") or not (parsed.get("receipt") or {}).get("signature"):
        print("PREDICTED.json lacks handle or signed receipt", file=sys.stderr)
        return 1
    # Write the exact bytes read: no re-serialisation, so runs stay identical.
    (out_dir / "PREDICTED.json").write_bytes(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
