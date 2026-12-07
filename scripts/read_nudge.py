#!/usr/bin/env python3
"""PostToolUse hook (Read|Bash): recuerda UNA vez por sesión la regla «investigación read-only → Codex».

Por qué: CLAUDE.md pide `delegate.py ask` antes de explorar un repo leyendo muchos archivos, pero en las
sesiones del 04-07/12 se leyeron ~1M chars de código (Read / cat / sed -n de .php/.ts/.py…) y `ask` se
usó 2 veces; 5 sesiones pasaron de 60k chars sin consultarlo. Una regla siempre cargada que no se cumple
→ recordatorio en el momento en que se viola, no más texto en CLAUDE.md.

Suma por sesión los chars de salida de lecturas de código; al cruzar THRESHOLD sin ningún `delegate.py ask`
inyecta un aviso. No bloquea nada. Fuera de juego en worktrees de delegación (ahí el agente delegado
sí debe leer); Codex no corre hooks de Claude. Estado en el tmp del sistema, por session_id.
"""
import json
import os
import re
import sys
import tempfile

THRESHOLD = 40000
SRC = re.compile(r"\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
SRC_CMD = re.compile(r"(^|[;&|]\s*|\s)(cat|sed -n|head|tail|nl)\s[^|;&]*\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
STATE_DIR = os.path.join(tempfile.gettempdir(), f"charly-read-nudge-{os.getuid()}")
MSG = ("[read_nudge] Llevás ~{n}k chars de código leídos en esta sesión sin `delegate.py ask`. Regla de CLAUDE.md: "
       "para ubicar código («¿dónde se calcula X?», «¿quién llama a Y?») usar "
       "`python3 scripts/delegate.py ask \"<pregunta>\" --dir projects/<repo>` (~20 s, cuota de OpenAI) y leer solo "
       "las líneas ruta:línea que devuelve (`scripts/code_slice.py <archivo> --line N`). Seguí leyendo directo solo "
       "si ya sabés exactamente qué archivo y rango necesitás.")


def is_source_read(tool, inp):
    if tool == "Read":
        fp = inp.get("file_path", "")
        return bool(SRC.search(fp)) and "/tool-results/" not in fp
    return tool == "Bash" and bool(SRC_CMD.search(inp.get("command", "")))


def step(data, state):
    """Actualiza el estado y devuelve el aviso a inyectar (o None)."""
    tool, inp = data.get("tool_name", ""), data.get("tool_input") or {}
    if "delegate.py ask" in inp.get("command", ""):
        state["asked"] = True
    if state.get("asked") or state.get("nudged") or not is_source_read(tool, inp):
        return None
    resp = data.get("tool_response")
    state["chars"] = state.get("chars", 0) + len(resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False))
    if state["chars"] >= THRESHOLD:
        state["nudged"] = True
        return MSG.format(n=state["chars"] // 1000)
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    if "/worktrees/delegate-" in cwd:
        return 0
    os.makedirs(STATE_DIR, exist_ok=True)
    path = os.path.join(STATE_DIR, (data.get("session_id") or "nosession") + ".json")
    try:
        state = json.load(open(path))
    except (OSError, ValueError):
        state = {}
    msg = step(data, state)
    try:
        json.dump(state, open(path, "w"))
    except OSError:
        pass
    if msg:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
