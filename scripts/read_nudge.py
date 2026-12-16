#!/usr/bin/env python3
"""PostToolUse hook (Read|Bash): recuerda cómo limitar lecturas de código y salidas grandes.

Por qué: CLAUDE.md pide `delegate.py ask` antes de explorar un repo leyendo muchos archivos, pero en las
sesiones del 04-07/12 se leyeron ~1M chars de código (Read / cat / sed -n de .php/.ts/.py…) y `ask` se
usó 2 veces; 5 sesiones pasaron de 60k chars sin consultarlo. Una regla siempre cargada que no se cumple
→ recordatorio en el momento en que se viola, no más texto en CLAUDE.md.

Suma por sesión los chars de salida de lecturas de código; al cruzar THRESHOLD sin ningún `delegate.py ask`
inyecta un aviso. También avisa una vez si una salida Bash supera OUTPUT_THRESHOLD, para que las
consultas siguientes sean acotadas. No bloquea nada. Fuera de juego en worktrees de delegación (ahí el agente delegado
sí debe leer); Codex no corre hooks de Claude. Estado en el tmp del sistema, por session_id.
"""
import json
import os
import re
import sys
import tempfile

THRESHOLD = 40000
OUTPUT_THRESHOLD = 20000
SRC = re.compile(r"\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
SRC_CMD = re.compile(r"(^|[;&|]\s*|\s)(cat|sed -n|head|tail|nl)\s[^|;&]*\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
STATE_DIR = os.path.join(tempfile.gettempdir(), f"charly-read-nudge-{os.getuid()}")
MSG = ("[read_nudge] Llevás ~{n}k chars de código leídos en esta sesión sin `delegate.py ask`. Regla de CLAUDE.md: "
       "para ubicar código («¿dónde se calcula X?», «¿quién llama a Y?») usar "
       "`python3 scripts/delegate.py ask \"<pregunta>\" --dir projects/<repo>` (~20 s, cuota de OpenAI) y leer solo "
       "las líneas ruta:línea que devuelve (`scripts/code_slice.py <archivo> --line N`). Seguí leyendo directo solo "
       "si ya sabés exactamente qué archivo y rango necesitás.")
OUTPUT_MSG = ("[read_nudge] Esta salida de Bash agregó ~{n}k chars al contexto. En la próxima consulta, "
              "acotá el resultado: `projects.py get <ticket> --brief`, `code_slice.py` para un rango, "
              "o `tool_output.py --max-chars 12000 -- <comando>` para salidas ruidosas. "
              "Si necesitás un dato omitido, consultá solo ese dato.")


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
    resp = data.get("tool_response")
    size = len(resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False))
    if tool == "Bash" and size >= OUTPUT_THRESHOLD and not state.get("output_nudged"):
        state["output_nudged"] = True
        output_msg = OUTPUT_MSG.format(n=size // 1000)
    else:
        output_msg = None
    if state.get("asked") or state.get("nudged") or not is_source_read(tool, inp):
        return output_msg
    state["chars"] = state.get("chars", 0) + size
    if state["chars"] >= THRESHOLD:
        state["nudged"] = True
        code_msg = MSG.format(n=state["chars"] // 1000)
        return f"{output_msg}\n{code_msg}" if output_msg else code_msg
    return output_msg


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
