#!/usr/bin/env python3
"""Autorización de sesión "avanza con todo": que el agente deje de pausar para pedir un OK ya dado.

Auditoría de sesiones (2026-11-20 → 12-04): 40 de 183 mensajes del usuario (22%) fueron un "sí" /
"avanza" / "seguí" de una palabra respondiendo a una pausa del agente ("¿Avanzo?", "¿Hago push y abro
el PR?", "¿Lo paso a Done?"), y 18 fueron pedidos explícitos de "no dejes pendientes" / "hasta prod",
3 veces en la misma sesión. La regla en memoria (SESSION-2026-11-21-r1, conf 0.9) estaba inyectada y
no alcanzó: esto la convierte en mecanismo.

- UserPromptSubmit: si el mensaje otorga autonomía ("avanza con todo", "hasta prod", "hasta deployar",
  "no dejes pendientes", "todo hasta…", "sin preguntar") la guarda por sesión con su alcance (local /
  dev / prod). Mientras esté vigente, cada turno inyecta un recordatorio de una línea. Un "no en prod",
  "pará", "esperá", "preguntame" la recorta o revoca.
- Stop: con autorización vigente, si el último mensaje del agente termina en una pregunta de permiso
  sobre un paso cubierto (push, PR, merge, deploy, comentar/cerrar ticket, seguir), bloquea el cierre
  UNA vez (stop_hook_active evita bucles) pidiendo ejecutar el paso o justificar en una línea por qué
  necesita OK (destructivo, irreversible sin backup, mensaje a terceros, gasto).

Estado: $TMPDIR/charly-autonomy-<uid>/<session_id>.json (vence a las 8 h). Métrica: cada bloqueo se
anota en memory/evidence/autonomy.jsonl (si memory/ existe) para medir si las pausas bajan.
Uso: autonomy_hook.py prompt | stop   (JSON del hook por stdin)    ·  autonomy_hook.py status <session>
"""
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from live_ws import live_ws  # noqa: E402

WS = live_ws()
STATE_DIR = os.path.join(tempfile.gettempdir(), f"charly-autonomy-{os.getuid()}")
TTL = 8 * 3600

GRANT = re.compile(
    r"avanz[aá]\w* con todo|hasta (prod|producci|deploy|despleg)|(todo|corrig\w*|segu\w*|avanz\w*) hasta (prod|deploy|el final|terminar)|"
    r"no (me )?dejes pendientes|no qu?i+u?ero que dejes|no te bloquees|sin preguntar|sin pedir(me)? (ok|confirmaci)|"
    r"llev[aá]\w* a prod|aplic[aá] en prod|termin[aá] todo",
    re.I)
PROD = re.compile(r"prod|producci|deploy|despleg", re.I)
REVOKE_PROD = re.compile(r"no (en|a) prod|prod (no|todav[ií]a no|a[uú]n no)|sin (deploy|desplegar)|solo (en )?dev", re.I)
REVOKE_ALL = re.compile(r"^\s*(par[aá]|fren[aá]|esper[aá]|stop)\b|pregunt[aá]me antes|consult[aá]me antes", re.I)

# Pregunta de permiso sobre un paso que la autorización cubre.
PERMISSION_Q = re.compile(
    r"¿\s*(avanzo|sigo|contin[uú]o|arranco|empiezo|procedo|armo|agrego|creo|comento|corrijo|aplico|"
    r"l[oa]s? (hago|aplico|despliego|deployo|subo|mergeo|comento|paso|cierro|preparo|agrego|ampl[ií]o|bajo|corrijo|creo|armo)|"
    r"hago (el )?(push|pr|merge|deploy|paso)|abro (el )?pr|mergeo|despliego|deployo|paso (el ticket|a done|a review|a in progress)|"
    r"le doy ok|te parece si (sigo|avanzo)|quer[eé]s que (siga|avance|despliegue|haga|lo)|seguimos|avanzamos)",
    re.I)
CHOICE = re.compile(r"\so\s+(lo|la|los|las|solo|espero|dejamos|prefer|mejor|\w+[aeé]s\b)", re.I)  # «¿X o Y?» es una decisión real
NEEDS_OK = re.compile(r"borr|elimin|drop |truncate|irreversible|cliente final|\bmand[oa]r?\b|\benv[ií][oa]r?\b|correo|mail|whats|pago|gasto|factur", re.I)


def state_path(sid):
    return os.path.join(STATE_DIR, re.sub(r"[^A-Za-z0-9_.-]", "_", sid or "nosession") + ".json")


def load(sid):
    try:
        st = json.load(open(state_path(sid)))
    except Exception:
        return None
    return st if time.time() - st.get("at", 0) < TTL and st.get("scope") else None


def save(sid, st):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = state_path(sid) + f".{os.getpid()}"
    json.dump(st, open(tmp, "w"), ensure_ascii=False)
    os.replace(tmp, state_path(sid))


def clear(sid):
    try:
        os.remove(state_path(sid))
    except FileNotFoundError:
        pass


def reminder(st):
    steps = "commit, push, PR, merge con CI verde, deploy a dev"
    if st["scope"] == "prod":
        steps += " y a prod (con backup/rollback listo)"
    steps += ", comentar y transicionar el ticket"
    return (f"[autonomía] Autorización vigente en esta sesión («{st['quote']}»): avanzar sin pedir OK en {steps}. "
            "No cierres el turno con «¿Avanzo?» ni dejes pasos autorizados pendientes; pedí OK solo para algo "
            "destructivo, irreversible sin backup, mensajes a terceros o gastos.")


def on_prompt(data):
    sid, prompt = data.get("session_id", ""), (data.get("prompt") or "").strip()
    if not prompt or prompt.startswith("<"):
        return
    st = load(sid)
    if REVOKE_ALL.search(prompt):
        clear(sid)
        return
    if st and REVOKE_PROD.search(prompt) and st["scope"] == "prod":
        st["scope"] = "dev"
        save(sid, st)
    m = GRANT.search(prompt)
    if m:
        scope = "prod" if PROD.search(prompt) and not REVOKE_PROD.search(prompt) else (st or {}).get("scope", "dev")
        st = {"scope": scope, "at": time.time(), "quote": m.group(0)[:60]}
        save(sid, st)
    if st:
        print(reminder(st))


def last_assistant_text(path):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "user":
            c = (d.get("message") or {}).get("content")
            if isinstance(c, str) or any(isinstance(x, dict) and x.get("type") == "text" for x in c or []):
                return ""  # el último turno no tiene texto del agente
        if d.get("type") != "assistant":
            continue
        texts = [c.get("text", "") for c in (d.get("message") or {}).get("content") or [] if c.get("type") == "text"]
        if any(t.strip() for t in texts):
            return "\n".join(texts).strip()
    return ""


def log_block(sid, question):
    ev = os.path.join(WS, "memory", "evidence")
    if not os.path.isdir(ev):
        return
    with open(os.path.join(ev, "autonomy.jsonl"), "a") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "session": sid, "question": question[-200:]},
                           ensure_ascii=False) + "\n")


def on_stop(data):
    sid = data.get("session_id", "")
    st = load(sid)
    if not st or data.get("stop_hook_active"):
        return
    text = last_assistant_text(data.get("transcript_path", ""))
    tail = text[-400:]
    if not tail.rstrip().endswith("?"):
        return
    q = tail[tail.rfind("¿"):] if "¿" in tail else tail.splitlines()[-1]
    if not PERMISSION_Q.search(q) or CHOICE.search(q) or NEEDS_OK.search(q):
        return
    if st["scope"] != "prod" and re.search(r"prod", q, re.I):
        return  # prod no está autorizado: la pregunta es legítima
    log_block(sid, q)
    print(json.dumps({"decision": "block", "reason": (
        f"Hay autorización vigente («{st['quote']}», alcance {st['scope']}) que cubre lo que estás preguntando: «{q.strip()[:160]}». "
        "Ejecutalo ahora y seguí hasta un resultado verificable. Si de verdad necesita OK (destructivo, irreversible "
        "sin backup, mensaje a terceros, gasto), decí en una línea por qué y terminá.")}, ensure_ascii=False))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "status":
        print(json.dumps(load(sys.argv[2] if len(sys.argv) > 2 else ""), ensure_ascii=False))
        return
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    try:
        (on_prompt if mode == "prompt" else on_stop if mode == "stop" else (lambda d: None))(data)
    except Exception as e:  # un hook nunca debe romper la sesión
        print(f"[autonomy_hook] {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
