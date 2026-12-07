#!/usr/bin/env python3
"""UserPromptSubmit hook: corre el pre-chequeo mecánico de una corrida programada ANTES del primer turno.

Por qué: sprint_triage.py existe desde 2026-12-05, pero cada corrida proactiva igual gastaba 3-7 llamadas
en descubrirlo (`sprint_triage.py -h` aparece en 7 de 7 corridas, más leer agent-context.md y
CLAUDE.local.md) para terminar en "nada accionable" (22 de 29 corridas del 05-07/12). Con este hook el
resultado ya está en el contexto cuando el agente lee el pedido: si el código es 3, cierra en 1 turno.

PRECHECKS: (regex sobre el prompt, comando, qué hacer según código de salida). Agregar una fila por cada
corrida programada que tenga un pre-chequeo mecánico. Nunca bloquea ni falla la sesión.
"""
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

PRECHECKS = [
    (re.compile(r"tickets? en sprint activo.*por hacer", re.I | re.S),
     [sys.executable, os.path.join(HERE, "sprint_triage.py")],
     {3: "NADA ACCIONABLE. Cerrá en este turno con un resumen de 2-4 líneas basado solo en esta salida: "
         "sin leer agent-context.md/CLAUDE.local.md, sin correr más comandos ni comentar tickets.",
      0: "Hay algo accionable: trabajá solo sobre lo listado arriba (no repetir el triage ni `-h`). "
         "Para varios tickets: `projects.py get K1 K2 …` en una sola llamada.",
      2: "El gestor de proyectos falló: reintentá una vez `python3 scripts/sprint_triage.py`; si sigue, "
         "informá el error y cerrá."}),
]


def run(prompt):
    for rx, cmd, advice in PRECHECKS:
        if not rx.search(prompt or ""):
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
            out, code = (r.stdout.strip() or r.stderr.strip())[-3000:], r.returncode
        except (OSError, subprocess.SubprocessError) as e:
            out, code = f"no se pudo correr: {e}", 2
        name = os.path.basename(cmd[-1])
        return (f"[run_precheck] `{name}` ya corrió (exit {code}):\n{out}\n→ "
                + advice.get(code, "Interpretá la salida; no vuelvas a correr el pre-chequeo."))
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    ctx = run(data.get("prompt", ""))
    if ctx:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
