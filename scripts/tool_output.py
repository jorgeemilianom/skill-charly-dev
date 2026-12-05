#!/usr/bin/env python3
"""Run a noisy command and bound its displayed output without masking its exit code.

Usage: python3 scripts/tool_output.py --max-chars 12000 -- npm test
On truncation, keep the beginning, end and diagnostic lines. Raise the limit or
run a focused command when the omitted portion matters.
"""
import argparse
import re
import subprocess
import sys

DIAGNOSTIC = re.compile(r"\b(error|failed|failure|fatal|panic|exception|traceback|warning)\b", re.I)


def trim(output, max_chars):
    if len(output) <= max_chars:
        return output
    line_limit = min(2000, max_chars // 3)
    lines = [line if len(line) <= line_limit else line[:line_limit - 23] + " [... línea recortada]\n"
             for line in output.splitlines(keepends=True)]
    selected = set()
    budget = max_chars - 110
    if budget <= 0:
        raise ValueError("max_chars must be at least 200")
    used = 0
    # Keep an overview and final result, then fill the gap with diagnostic lines.
    for indices, quota in ((range(len(lines)), budget * 45 // 100),
                           (range(len(lines) - 1, -1, -1), budget * 35 // 100),
                           ((i for i, line in enumerate(lines) if DIAGNOSTIC.search(line)), budget)):
        section = 0
        for i in indices:
            if i in selected:
                continue
            line = lines[i]
            if len(line) > budget - used or len(line) > quota - section:
                if section:
                    break
                continue
            selected.add(i)
            used += len(line)
            section += len(line)
            if section >= quota or used >= budget:
                break
    chunks = []
    last = -1
    for i in sorted(selected):
        if i > last + 1:
            chunks.append(f"\n[... {i - last - 1} líneas omitidas ...]\n")
        chunks.append(lines[i])
        last = i
    if last < len(lines) - 1:
        chunks.append(f"\n[... {len(lines) - 1 - last} líneas omitidas ...]\n")
    result = "".join(chunks)
    if len(result) > max_chars:
        result = result[:max_chars - 24] + "\n[... salida recortada ...]\n"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-chars", type=int, default=12000)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.max_chars < 200 or not command:
        parser.error("provide a command after -- and --max-chars >= 200")
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", check=False)
    except OSError as exc:
        print(f"No se pudo ejecutar {command[0]}: {exc}", file=sys.stderr)
        return 127
    sys.stdout.write(trim(result.stdout, args.max_chars))
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
