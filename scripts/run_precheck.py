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
    (re.compile(r"ingreses a backoffice.*MasajesEnSantaFe.*turnos.*hoy.*whatsapp", re.I | re.S),
     [sys.executable, os.path.join(HERE, "masajes_today.py"), "--prepare"],
     {0: "El reporte y la ruta del archivo privado ya están arriba. Enviá el archivo por WhatsApp en "
         "una llamada: `scripts/notify.sh --project MasajesSantaFe --message-file <ruta indicada> "
         "--test-personal`; después informá el resultado. No vuelvas a consultar la agenda ni "
         "reconstruyas el envío leyendo notify.py o notifications.md.",
      2: "La consulta de agenda falló. Investigá el error antes de enviar un reporte; no inventes turnos."}),
    # La corrida periódica de aprendizaje releía auditorías solapadas y redescubría
    # los mismos comandos. Entregar primero la ventana reciente, ya resumida.
    (re.compile(r"(?:analiz\w*|analic\w*) (?:las )?sesiones recientes.*(?:aprendizaje|harness)", re.I | re.S),
     [sys.executable, os.path.join(HERE, "session_audit.py"), "--days", "2"],
     {0: "Auditoría reciente disponible arriba. Usala como punto de partida; verificá evidencia nueva "
         "antes de escribir memoria o código. No repitas la auditoría de siete días salvo que falte contexto.",
      2: "La auditoría falló; investigá el error antes de registrar aprendizajes."}),
    (re.compile(r"tickets? en sprint activo.*por hacer", re.I | re.S),
     [sys.executable, os.path.join(HERE, "sprint_triage.py")],
     {3: "NADA ACCIONABLE. Cerrá en este turno con un resumen de 2-4 líneas basado solo en esta salida: "
         "sin leer agent-context.md/CLAUDE.local.md, sin correr más comandos ni comentar tickets.",
      0: "Hay algo accionable: trabajá solo sobre lo listado arriba (no repetir el triage ni `-h`). "
         "Para varios tickets: `projects.py get K1 K2 …` en una sola llamada.",
      2: "El gestor de proyectos falló: reintentá una vez `python3 scripts/sprint_triage.py`; si sigue, "
         "informá el error y cerrá."}),
    # Mensaje de cliente pegado sin decir de quién es (2026-12-07, ecbfe00b: se atribuyó a Carballo y era
    # SoftControl). Solo si el prompt no nombra ya un cliente de Business/; el texto va por stdin.
    (re.compile(r"mensaje (de|del) (un )?cliente|(me escribi[oó]|escribi[oó]) (el|un) cliente", re.I),
     [sys.executable, os.path.join(HERE, "client_match.py")],
     {0: "Cliente probable arriba: nombralo en la primera respuesta para que el usuario pueda corregirlo "
         "antes de crear ticket o entrar a su VPS.",
      3: "AMBIGUO: preguntá de qué cliente es (ofreciendo los 2-3 de arriba) ANTES de crear ticket, "
         "entrar a una VPS o redactar respuesta.",
      2: "Sin Business/ legible: preguntá de qué cliente es."}),
]
STDIN_PROMPT = {"client_match.py"}  # pre-chequeos que reciben el prompt por stdin


def compact_output(value, limit=3000):
    value = value.strip()
    if len(value) <= limit:
        return value
    head = 700
    return value[:head].rstrip() + "\n[… salida intermedia omitida …]\n" + value[-(limit - head - 35):].lstrip()


def run(prompt):
    for rx, cmd, advice in PRECHECKS:
        if not rx.search(prompt or ""):
            continue
        try:
            script = os.path.basename(cmd[1])
            feed = prompt if script in STDIN_PROMPT else None
            r = subprocess.run(cmd, input=feed, capture_output=True, text=True, timeout=25)
            out, code = compact_output(r.stdout or r.stderr), r.returncode
        except (OSError, subprocess.SubprocessError) as e:
            out, code = f"no se pudo correr: {e}", 2
        name = os.path.basename(cmd[1])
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
