#!/usr/bin/env python3
"""Read a bounded, numbered source range after locating it with rg -n.

Usage: python3 scripts/code_slice.py projects/repo/path.py --line 80 --radius 25
"""
import argparse
from pathlib import Path
import sys

SENSITIVE = {"credentials.md", ".env", ".env.local", "id_rsa", "id_ed25519"}


def render(path, line, radius, max_chars):
    source = Path(path)
    name = source.resolve().name.lower()
    if name in SENSITIVE or name.startswith(".env."):
        raise ValueError("No mostrar archivos de credenciales con code_slice")
    if line < 1 or radius < 0 or max_chars < 200:
        raise ValueError("line >= 1, radius >= 0 y max_chars >= 200")
    start, end = max(1, line - radius), line + radius
    result = []
    used = 0
    with source.open(encoding="utf-8", errors="replace") as stream:
        for index, raw in enumerate(stream, 1):
            if index < start:
                continue
            if index > end:
                break
            item = f"{index}: {raw.rstrip()}\n"
            if used + len(item) > max_chars:
                result.append(f"[recortado en línea {index}; reducir --radius o ampliar --max-chars]\n")
                break
            result.append(item)
            used += len(item)
    return "".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--line", type=int, required=True)
    parser.add_argument("--radius", type=int, default=25)
    parser.add_argument("--max-chars", type=int, default=8000)
    args = parser.parse_args()
    try:
        print(render(args.path, args.line, args.radius, args.max_chars), end="")
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
