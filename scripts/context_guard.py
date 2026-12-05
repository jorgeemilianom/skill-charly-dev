#!/usr/bin/env python3
"""Claude Code hook (UserPromptSubmit): avisa cuando el contexto de la sesión se agranda.

Cada turno re-lee todo el contexto acumulado (cacheado, pero se paga): en este workspace eso es ~70% del
costo, y dos sesiones de 400+ turnos explicaron la mitad del consumo de 40. Este hook lee el tamaño de
contexto del último turno en el transcript y, la primera vez que cruza cada umbral, muestra un aviso al
usuario y le pide al agente que cree un checkpoint local del ticket antes de continuar cuando pasa 110k.
El corte de sesión queda para una pausa natural: /clear + /m-dev-resume, o /compact sin ticket.

Umbrales: CONTEXT_GUARD_STEPS (tokens, default "120000,180000,250000") y después uno cada
CONTEXT_GUARD_REPEAT (default 100000). Red de seguridad de CLAUDE_CODE_AUTO_COMPACT_WINDOW (.claude/settings.json),
que compacta solo cerca de 250k aunque el modelo tenga ventana de 1M. Nunca bloquea: ante cualquier
error sale 0 sin output.
"""
import json
import os
import sys
import tempfile

STEPS = [int(x) for x in os.environ.get("CONTEXT_GUARD_STEPS", "120000,180000,250000").split(",")]
REPEAT = int(os.environ.get("CONTEXT_GUARD_REPEAT", "100000"))
TAIL_BYTES = 400_000


def state_path(sid):
    d = os.path.join(tempfile.gettempdir(), f"skill-charly-dev-hooks-{os.getuid()}")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, f"{sid or 'nosession'}.guard.json")


def reset_state(sid):
    try:
        os.unlink(state_path(sid))
    except OSError:
        pass


def advice(step):
    if step < 110000:
        return "Prepará un corte en la próxima pausa natural: /clear si cambia la tarea; /compact si continúa sin ticket."
    return ("Si hay ticket y hubo avances desde el último checkpoint, guardá uno local "
            "(/m-dev-reflect <ID> checkpoint). "
            "Al terminar la fase actual, proponé /clear + /m-dev-resume <ID>; sin ticket, /compact. "
            "No interrumpas una acción en curso.")


def last_context(transcript):
    with open(transcript, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL_BYTES))
        lines = f.read().decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        if '"usage"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        u = (e.get("message") or {}).get("usage") if isinstance(e.get("message"), dict) else None
        if e.get("type") == "assistant" and u:
            return u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
    return 0


def main():
    data = json.load(sys.stdin)
    transcript, sid = data.get("transcript_path"), data.get("session_id") or "nosession"
    if not transcript or not os.path.exists(transcript):
        return
    ctx = last_context(transcript)
    # Pasado el último umbral, seguir avisando cada REPEAT tokens: sin esto una sesión de 1M quedaba muda tras 250k.
    steps = STEPS + list(range(STEPS[-1] + REPEAT, max(ctx, STEPS[-1]) + 1, REPEAT))
    crossed = [s for s in steps if ctx >= s]
    if not crossed:
        return
    sp = state_path(sid)
    try:
        warned = json.load(open(sp))
    except Exception:
        warned = []
    step = crossed[-1]
    if step in warned:
        return
    json.dump(warned + [step], open(sp, "w"))
    k = ctx // 1000
    print(json.dumps({
        "systemMessage": f"Contexto ~{k}k tokens. {advice(step)}",
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": f"[context_guard] {advice(step)} Avisá al usuario en una línea al cerrar la fase.",
        },
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
