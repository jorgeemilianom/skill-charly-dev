#!/usr/bin/env python3
"""Pre-chequeo mecánico de la corrida proactiva ("tomá un ticket por hacer del sprint activo y dejalo listo").

Por qué: de 8 corridas cada 2 h (2026-12-04 21:00 → 12-05 11:00), 5 no hicieron nada y llegaron a la
misma conclusión: el único "por hacer" (MSOF-779) no tiene descripción y ya tiene el comentario de falta
de contexto; ningún ticket tiene autorización de deploy pendiente. Cada una gastó 15-20 turnos y ~1-1,4M
tokens de cache para redescubrirlo. Este script hace esa lectura sin IA y deja una huella del estado; si
nada cambió desde la corrida anterior, sale con código 3 y la corrida termina en 1 turno.

Clasificación (sin interpretar código, solo datos del gestor de proyectos vía scripts/projects.py):
- todo bloqueado: el último comentario interno dice "falta contexto" y después no hubo cambios del
  usuario (comentarios o changelog con autor humano), sin importar el largo de la descripción
  (MSOF-865: tickets con descripción larga pero sin definición se re-tomaban en cada corrida).
- todo sin contexto: descripción vacía/corta y todavía sin ese comentario → acción: comentar.
- todo candidato: tiene descripción → acción: desarrollar.
- deploy autorizado: comentario interno con OK explícito ("se puede deployar", "ok deploy", "aprobado
  para prod", "deployalo") sin un comentario posterior de "desplegado/instalado/en producción".
- deploy sugerido: comentario "listo para deployar/instalar" (lo escribe el propio agente): NO es
  autorización; se lista aparte para que el humano decida (run-3 y run-4 lo interpretaron distinto).
- sprint vencido: el sprint activo pasó su end_date.

Uso: sprint_triage.py [--json] [--no-save]
Salida: 0 = hay algo accionable · 3 = nada accionable (y `sin cambios` si la huella es igual a la
anterior), incluido «sin sprint activo» (ningún sprint en estado active: p. ej. el siguiente quedó
`planned`) · 2 = error consultando el gestor. Huella en memory/evidence/sprint_triage/last.json.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from live_ws import live_ws  # noqa: E402

WS = live_ws()
PROJECTS = os.path.join(WS, "scripts", "projects.py")
STATE = os.path.join(WS, "memory", "evidence", "sprint_triage", "last.json")
NO_CONTEXT = re.compile(r"falta(n)? (de )?contexto|sin descripci[oó]n|no se tom[oó] para desarrollo", re.I)
DEPLOY_OK = re.compile(r"se puede deploy|pod[eé]s deploy|ok (para )?(el )?deploy|deploy(a|á)lo|aprobado para (prod|deploy)|"
                       r"autorizad\w* (a|para) deploy|luz verde", re.I)
DEPLOY_HINT = re.compile(r"listo para (deploy|instalar|subir|prod)", re.I)
DEPLOYED = re.compile(r"desplegad|deployad|instalad[oa] en|en producci[oó]n \(|subido a prod", re.I)
MIN_DESC = 40
PLANNING_FIELDS = {"sprint_id", "assignee_user_id", "priority", "sort_order", "position", "status"}


def pm(*args):
    r = subprocess.run([sys.executable, PROJECTS, *args], capture_output=True, text=True, timeout=90, cwd=WS)
    if r.returncode:
        raise RuntimeError(f"projects.py {' '.join(args)}: {(r.stderr or r.stdout).strip()[-300:]}")
    return json.loads(r.stdout)


def internal(issue):
    return sorted((c for c in issue.get("comments") or [] if c.get("visibility") == "internal"),
                  key=lambda c: c.get("created_at", ""))


def user_changes_after(issue, ts):
    """¿Hubo algo del humano después de ts? changelog o comentario con autor. Los comentarios del
    agente (vía MCP) no traen autor: no cuentan como contexto nuevo."""
    def human(x):
        return x.get("created_at", "") > ts and bool(x.get("author_name") or x.get("author_user_id") or x.get("user_id"))
    if any(human(c) for c in issue.get("comments") or []):
        return True
    # Mover de sprint, reasignar o repriorizar es planificación, no contexto (MSOF-804 seguía en TOMAR).
    return any(human(ch) and ch.get("field") not in PLANNING_FIELDS for ch in issue.get("changelog") or [])


def classify(todo, active):
    R = {"blocked": [], "needs_context": [], "candidates": [], "deploy_ok": [], "deploy_hint": []}
    for i in todo:
        desc = (i.get("description") or "").strip()
        nc = [c for c in internal(i) if NO_CONTEXT.search(c.get("body", ""))]
        if nc and not user_changes_after(i, nc[-1]["created_at"]):
            R["blocked"].append({"key": i["issue_key"], "summary": i["summary"], "since": nc[-1]["created_at"]})
        elif len(desc) < MIN_DESC:
            R["needs_context"].append({"key": i["issue_key"], "summary": i["summary"]})
        else:
            R["candidates"].append({"key": i["issue_key"], "summary": i["summary"], "priority": i.get("priority"),
                                    "client": i.get("client_name") or i.get("parent_summary")})
    for i in active:
        if i.get("state_category") == "done":
            continue
        com = internal(i)
        for kind, rx in (("deploy_ok", DEPLOY_OK), ("deploy_hint", DEPLOY_HINT)):
            hits = [c for c in com if rx.search(c.get("body", ""))]
            if not hits:
                continue
            after = [c for c in com if c["created_at"] > hits[-1]["created_at"] and DEPLOYED.search(c.get("body", ""))]
            if not after:
                R[kind].append({"key": i["issue_key"], "state": i.get("state_name"), "summary": i["summary"],
                                "comment_at": hits[-1]["created_at"],
                                "excerpt": hits[-1]["body"].strip().splitlines()[0][:140]})
                break
    return R


def issues_of(resp):
    """`search` omite la clave `issues` cuando no hay resultados (`{"total": 0}`)."""
    return (resp or {}).get("issues") or []


def fingerprint(issues):
    rows = sorted((i["issue_key"], i.get("state_name"), i.get("updated_at"), len(i.get("comments") or []),
                   len(i.get("changelog") or [])) for i in issues)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def no_active_sprint(a):
    """Sin sprint activo no hay nada que tomar: sale con 3 (nada accionable), sin excepción."""
    R = {"sprint": None, "no_active_sprint": True, "actionable": False, "fingerprint": "no-active-sprint",
         "blocked": [], "needs_context": [], "candidates": [], "deploy_ok": [], "deploy_hint": [], "in_progress": []}
    prev = {}
    try:
        prev = json.load(open(STATE))
    except (OSError, ValueError):
        pass
    R["unchanged_since"] = prev.get("at") if prev.get("fingerprint") == R["fingerprint"] else None
    if not a.no_save:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        keep_at = R["unchanged_since"] or dt.datetime.now().isoformat(timespec="minutes")
        json.dump({"fingerprint": R["fingerprint"], "at": keep_at, "actionable": False}, open(STATE, "w"))
    if a.json:
        print(json.dumps(R, ensure_ascii=False, indent=1))
    else:
        print("SIN SPRINT ACTIVO — ningún sprint en estado active (activar el siguiente es tarea del humano). "
              "NADA ACCIONABLE" + (f" — sin cambios desde {R['unchanged_since']}" if R["unchanged_since"] else ""))
    return 3


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-save", action="store_true")
    a = ap.parse_args()
    if not os.path.isfile(PROJECTS):
        print(f"sprint_triage: no encuentro {PROJECTS} (¿MSOFTIA_WS?)", file=sys.stderr)
        return 2
    try:
        sprint = next((s for s in pm("sprints", "--status", "active", "--json")), None)
        lst = issues_of(pm("search", "--sprint", "active", "--limit", "200", "--json"))
        open_ = [i for i in lst if i.get("state_category") != "done"]
        full = {i["issue_key"]: pm("get", i["issue_key"], "--full") for i in open_}
    except (RuntimeError, ValueError, subprocess.SubprocessError) as e:
        print(f"sprint_triage: {e}", file=sys.stderr)
        return 2
    if sprint is None and not lst:
        return no_active_sprint(a)
    todo = [full[i["issue_key"]] for i in open_ if i.get("state_category") == "todo"]
    R = classify(todo, list(full.values()))
    R["sprint"] = {k: sprint.get(k) for k in ("name", "start_date", "end_date")} if sprint else None
    today = dt.date.today().isoformat()
    R["sprint_overdue"] = bool(sprint and sprint.get("end_date") and sprint["end_date"] < today)
    R["in_progress"] = [{"key": k, "state": v.get("state_name"), "summary": v["summary"]}
                        for k, v in full.items() if v.get("state_category") == "in_progress"]
    R["fingerprint"] = fingerprint(list(full.values()))
    prev = {}
    try:
        prev = json.load(open(STATE))
    except (OSError, ValueError):
        pass
    R["unchanged_since"] = prev.get("at") if prev.get("fingerprint") == R["fingerprint"] else None
    actionable = bool(R["candidates"] or R["needs_context"] or R["deploy_ok"])
    R["actionable"] = actionable
    if not a.no_save:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        keep_at = R["unchanged_since"] or dt.datetime.now().isoformat(timespec="minutes")
        json.dump({"fingerprint": R["fingerprint"], "at": keep_at, "actionable": actionable}, open(STATE, "w"))
    if a.json:
        print(json.dumps(R, ensure_ascii=False, indent=1))
        return 0 if actionable else 3
    s = R["sprint"] or {}
    L = [f"Sprint activo: {s.get('name', '—')} ({s.get('start_date', '?')} → {s.get('end_date', '?')})"
         + ("  ⚠ vencido: cerrarlo y abrir el siguiente es tarea del humano" if R["sprint_overdue"] else "")]
    for c in R["candidates"]:
        L.append(f"  TOMAR      {c['key']} [{c['priority']}] {c['summary']}")
    for c in R["needs_context"]:
        L.append(f"  COMENTAR   {c['key']} sin descripción y sin comentario de falta de contexto — {c['summary']}")
    for c in R["deploy_ok"]:
        L.append(f"  DEPLOYAR   {c['key']} ({c['state']}) OK del {c['comment_at']}: «{c['excerpt']}»")
    for c in R["blocked"]:
        L.append(f"  bloqueado  {c['key']} falta contexto desde {c['since']}, sin cambios del usuario — {c['summary']}")
    for c in R["deploy_hint"]:
        L.append(f"  sugerido   {c['key']} ({c['state']}) «{c['excerpt'][:90]}» — no es autorización de deploy")
    if R["in_progress"]:
        L.append("  en curso:  " + ", ".join(f"{c['key']} ({c['state']})" for c in R["in_progress"]))
    if not actionable:
        L.append("NADA ACCIONABLE" + (f" — sin cambios desde {R['unchanged_since']}: no repetir comentarios ni el análisis"
                                      if R["unchanged_since"] else ""))
    print("\n".join(L))
    return 0 if actionable else 3


if __name__ == "__main__":
    sys.exit(main())
