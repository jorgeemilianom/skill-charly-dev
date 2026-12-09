#!/usr/bin/env python3
"""Dividir una tarea larga en subtareas y correrlas en paralelo repartidas entre Codex y Claude.

El agente que orquesta (Claude o Codex) escribe un plan JSON: subtareas chicas, con dependencias y
alcance de archivos. Este script valida el plan, asigna agente a las subtareas `auto` balanceando la
carga entre Codex y Claude (con el historial de veredictos de memory/delegations como ajuste), corre
cada subtarea con `delegate.py run` en su propio worktree, en paralelo respetando dependencias, e
integra cada resultado aceptable en una rama de integración propia (`orch/<id>`, worktree
`worktrees/orch-<id>`). Al final corre la validación global y, si el plan lo pide, una revisión
cruzada en modo lectura hecha por el agente que menos código escribió.

Nunca pushea ni toca la rama del ticket: llevar `orch/<id>` al ticket (merge --squash) es trabajo del
orquestador después de revisar el diff completo, igual que con una delegación suelta.

Uso:
  orchestrate.py check plan.json                 # valida, asigna agentes y muestra el reparto
  orchestrate.py run plan.json [--parallel 4] [--per-agent 2]
  orchestrate.py status <oid>
  orchestrate.py resume <oid> [--accept T] [--retry T [--agent codex|claude] [--tier X] [--note "..."]] [--skip T]
  orchestrate.py review <oid> --integrated-in <checkout> [--verdict accepted]   # cierra las delegaciones
                                                 # y borra sus worktrees + orch-<id> si es seguro

Plan (JSON):
  {"title": "...", "ticket": "MSOF-1", "repo": "projects/X", "base": "origin/develop",
   "context_file": "handoff.md", "validation": "npm test", "max_task_minutes": 30, "cross_review": true,
   "tasks": [{"id": "api", "title": "...", "brief": "..." | "brief_file": "...", "agent": "auto",
              "mode": "write", "kind": "implementation", "deps": [], "scope": ["src/api/"],
              "validation": "npm test -- api", "estimated_minutes": 20, "tier": "auto"}]}

Reglas del plan (las hace cumplir `check`):
- Ninguna subtarea estimada por encima de max_task_minutes (default 30): hay que dividirla.
- Subtareas de escritura sin relación de dependencia no pueden tener alcances solapados (corren en
  paralelo y sus patches tienen que aplicar limpios).
- Cada subtarea corre en un nivel de modelo (`"tier"`: auto|light|standard|heavy, ver model_policy.py):
  auto elige el más barato que alcanza según tipo, tamaño, validación y riesgo. Si una subtarea en
  light/standard falla su validación o no termina, se reintenta una vez sola con el nivel siguiente.
- Con 2+ subtareas, ningún agente puede quedarse con todo el trabajo estimado salvo `"balance": false`
  explícito en el plan (con motivo en `"balance_reason"`).
"""
import argparse
import fnmatch
import json
import os
import re
import secrets
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(HERE)
LOGS = os.environ.get("ORCH_LOGS_DIR") or os.path.join(WS, "memory", "orchestrations")
DELEGATIONS = os.environ.get("DELEGATE_LOGS_DIR") or os.path.join(WS, "memory", "delegations")
WORKTREES = os.environ.get("DELEGATE_WORKTREES_DIR") or os.path.join(WS, "worktrees")
DELEGATE = os.path.join(HERE, "delegate.py")
sys.path.insert(0, HERE)
import model_policy  # noqa: E402
AGENTS = ("codex", "claude")
KINDS = ("investigation", "implementation", "tests", "review", "mechanical", "other")
DEFAULT_MAX_MINUTES = 30
DEFAULT_MINUTES = 15
LAUNCH_GAP_S = float(os.environ.get("ORCH_LAUNCH_GAP_S", "3"))  # estimación asumida para balancear subtareas sin estimated_minutes
# Estados terminales de una subtarea. "integrated"/"done"/"skipped" satisfacen dependencias.
SATISFIED = {"integrated", "done", "skipped"}
STUCK = {"needs_review", "failed", "blocked"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sh(args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


# ---------------------------------------------------------------- plan ---

class PlanError(Exception):
    pass


def load_plan(path):
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    plan["_dir"] = os.path.dirname(os.path.abspath(path))
    return plan


def task_brief(plan, t):
    if t.get("brief"):
        return t["brief"]
    if t.get("brief_file"):
        p = t["brief_file"]
        p = p if os.path.isabs(p) else os.path.join(plan.get("_dir", "."), p)
        with open(p, encoding="utf-8") as f:
            return f.read()
    return ""


def scope_prefix(pattern):
    """Parte literal de un patrón de alcance (hasta el primer comodín), normalizada."""
    m = re.search(r"[*?\[]", pattern)
    lit = pattern[:m.start()] if m else pattern
    return lit.lstrip("./")


def scopes_overlap(a, b):
    for pa in a:
        for pb in b:
            x, y = scope_prefix(pa), scope_prefix(pb)
            if not x or not y or x.startswith(y) or y.startswith(x):
                return True
    return False


def in_scope(path, scope):
    for pat in scope:
        if any(c in pat for c in "*?["):
            if fnmatch.fnmatch(path, pat) or path.startswith(scope_prefix(pat)) and pat.endswith("**"):
                return True
        else:
            p = pat.lstrip("./")
            if path == p.rstrip("/") or path.startswith(p if p.endswith("/") else p + "/"):
                return True
    return False


def ancestors(tasks):
    """id -> conjunto de ids de los que depende (transitivo). Lanza PlanError ante ciclos."""
    by_id = {t["id"]: t for t in tasks}
    memo, visiting = {}, set()

    def go(tid):
        if tid in memo:
            return memo[tid]
        if tid in visiting:
            raise PlanError(f"ciclo de dependencias en {tid}")
        visiting.add(tid)
        out = set()
        for d in by_id[tid].get("deps") or []:
            out |= {d} | go(d)
        visiting.discard(tid)
        memo[tid] = out
        return out

    for t in tasks:
        go(t["id"])
    return memo


def history_penalty(history, agent, kind):
    """Minutos extra de 'carga' para un agente con retrabajo repetido en este tipo de tarea."""
    rel = [h for h in history if h["agent"] == agent and h["kind"] == kind]
    if len(rel) < 3:
        return 0
    rate = sum(h["verdict"] == "accepted" for h in rel) / len(rel)
    return 0 if rate >= 0.6 else round((0.6 - rate) * 100)


def delegation_history():
    out = []
    if not os.path.isdir(DELEGATIONS):
        return out
    for rid in os.listdir(DELEGATIONS):
        try:
            with open(os.path.join(DELEGATIONS, rid, "meta.json")) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        v = (meta.get("verdict") or {}).get("value")
        if v in ("accepted", "reworked", "rejected"):
            out.append({"agent": meta.get("agent"), "kind": meta.get("task_kind") or "other", "verdict": v,
                        "tier": meta.get("tier")})
    return out


def assign_agents(tasks, history):
    """Asigna las subtareas 'auto' al agente con menos carga estimada (minutos + penalidad por historial)."""
    load = {a: 0 for a in AGENTS}
    for t in tasks:
        if t.get("agent", "auto") in AGENTS:
            load[t["agent"]] += t.get("estimated_minutes") or DEFAULT_MINUTES
    auto = [t for t in tasks if t.get("agent", "auto") == "auto"]
    auto.sort(key=lambda t: -(t.get("estimated_minutes") or DEFAULT_MINUTES))
    for t in auto:
        mins = t.get("estimated_minutes") or DEFAULT_MINUTES
        kind = t.get("kind", "other")
        agent = min(AGENTS, key=lambda a: (load[a] + mins + history_penalty(history, a, kind), a != "codex"))
        t["agent"] = agent
        t["agent_reason"] = "auto: balance de carga" + (
            f" (penalidad historial {kind})" if any(history_penalty(history, a, kind) for a in AGENTS) else "")
        load[agent] += mins
    return load


def validate(plan, history=None):
    """Valida el plan, resuelve agentes 'auto' y devuelve (load, warnings). Lanza PlanError."""
    tasks = plan.get("tasks") or []
    if not tasks:
        raise PlanError("el plan no tiene tasks")
    if not plan.get("repo"):
        raise PlanError("falta repo")
    if not os.path.isdir(os.path.join(WS, plan["repo"]) if not os.path.isabs(plan["repo"]) else plan["repo"]):
        raise PlanError(f"no existe el repo {plan['repo']}")
    max_min = plan.get("max_task_minutes", DEFAULT_MAX_MINUTES)
    ids = [t.get("id") for t in tasks]
    if any(not i or not re.fullmatch(r"[A-Za-z0-9_-]+", str(i)) for i in ids):
        raise PlanError("cada task necesita un id alfanumérico (A-Za-z0-9_-)")
    if len(set(ids)) != len(ids):
        raise PlanError("ids de task repetidos")
    warnings = []
    for t in tasks:
        for d in t.get("deps") or []:
            if d not in ids:
                raise PlanError(f"{t['id']}: depende de {d}, que no existe")
        t.setdefault("mode", "write")
        t.setdefault("kind", "implementation" if t["mode"] == "write" else "investigation")
        t.setdefault("agent", "auto")
        if t["mode"] not in ("write", "read"):
            raise PlanError(f"{t['id']}: mode inválido")
        if t["kind"] not in KINDS:
            raise PlanError(f"{t['id']}: kind inválido ({'|'.join(KINDS)})")
        if t["agent"] not in AGENTS + ("auto",):
            raise PlanError(f"{t['id']}: agent debe ser codex|claude|auto")
        if not task_brief(plan, t).strip():
            raise PlanError(f"{t['id']}: brief vacío")
        if t["mode"] == "write" and not t.get("scope"):
            raise PlanError(f"{t['id']}: una task de escritura necesita scope (rutas que puede tocar)")
        est = t.get("estimated_minutes")
        if est is None:
            warnings.append(f"{t['id']}: sin estimated_minutes (se asumen {DEFAULT_MINUTES} para balancear)")
        elif est > max_min:
            raise PlanError(f"{t['id']}: estimada en {est} min > {max_min}; dividirla en subtareas más chicas")
        if t["mode"] == "write" and not (t.get("validation") or plan.get("validation")):
            warnings.append(f"{t['id']}: sin validación (ni propia ni global): revisar el diff a mano")
    anc = ancestors(tasks)
    writes = [t for t in tasks if t["mode"] == "write"]
    for i, a in enumerate(writes):
        for b in writes[i + 1:]:
            if a["id"] in anc[b["id"]] or b["id"] in anc[a["id"]]:
                continue
            if scopes_overlap(a["scope"], b["scope"]):
                raise PlanError(f"{a['id']} y {b['id']} corren en paralelo con alcances solapados: "
                                "separar los archivos o agregar una dependencia")
    history = delegation_history() if history is None else history
    load = assign_agents(tasks, history)
    for t in tasks:
        tier = t.get("tier", "auto")
        if t.get("model"):
            t["tier"], t["tier_reason"] = None, "modelo explícito"
        elif tier == "auto":
            t["tier"], t["tier_reason"] = model_policy.choose_tier(
                t["kind"], t["mode"], t.get("estimated_minutes"), t.get("risk", "low"),
                bool(t.get("validation") or plan.get("validation")), t["agent"], history)
        elif tier not in model_policy.TIERS:
            raise PlanError(f"{t['id']}: tier inválido {tier}")
    if len(tasks) > 1 and plan.get("balance", True) and min(load.values()) == 0:
        only = max(load, key=load.get)
        raise PlanError(f"todo el trabajo quedó en {only}: repartir (agent auto) o declarar "
                        "\"balance\": false con \"balance_reason\"")
    if plan.get("balance") is False and not plan.get("balance_reason"):
        raise PlanError("balance false requiere balance_reason")
    return load, warnings


def print_plan(plan, load, warnings):
    print(f"plan: {plan.get('title', '(sin título)')} · repo {plan['repo']} · base {plan.get('base', 'HEAD')}")
    for t in plan["tasks"]:
        deps = ",".join(t.get("deps") or []) or "-"
        print(f"  {t['id']:<14} {t['agent']:<6} {t.get('tier') or t.get('model'):<8} {t['mode']:<5} {t['kind']:<14} "
              f"{t.get('estimated_minutes', '?'):>3} min  deps={deps}  scope={','.join(t.get('scope') or []) or '-'}")
    total = sum(load.values()) or 1
    print("reparto: " + " · ".join(f"{a} {m} min ({100 * m // total}%)" for a, m in load.items()))
    for w in warnings:
        print(f"aviso: {w}")


# --------------------------------------------------------------- state ---

def state_path(oid):
    return os.path.join(LOGS, oid, "state.json")


def load_state(oid):
    p = state_path(oid)
    if not os.path.exists(p):
        sys.exit(f"no existe la orquestación {oid}")
    with open(p) as f:
        return json.load(f)


def save_state(st):
    d = os.path.join(LOGS, st["id"])
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".state.{os.getpid()}.tmp")
    with open(tmp, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, state_path(st["id"]))


def log(st, msg):
    line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(os.path.join(LOGS, st["id"], "events.log"), "a") as f:
        f.write(line + "\n")


def delegation_meta(rid):
    try:
        with open(os.path.join(DELEGATIONS, rid, "meta.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def delegation_result(rid):
    d = os.path.join(DELEGATIONS, rid)
    try:
        rs = sorted(f for f in os.listdir(d) if f.startswith("result-"))
    except OSError:
        return {}
    if not rs:
        return {}
    try:
        with open(os.path.join(d, rs[-1])) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ----------------------------------------------------------- execution ---

def full_brief(plan, t):
    parts = [task_brief(plan, t).strip()]
    if plan.get("title"):
        parts.insert(0, f"Esta subtarea es parte de: {plan['title']}. Otras subtareas trabajan en paralelo "
                        "sobre otros archivos; no toques nada fuera de tu alcance.")
    if t["mode"] == "write":
        parts.append("Alcance (solo podés modificar/crear archivos dentro de): " + ", ".join(t["scope"]))
    if t.get("validation"):
        parts.append(f"Validación: {t['validation']}")
    if t.get("retry_note"):
        parts.append(f"Nota del orquestador para este reintento: {t['retry_note']}")
    return "\n\n".join(parts) + "\n"


def launch(st, plan, t):
    """Corre delegate.py run para la task (bloqueante, en un thread). Devuelve (rid, stdout)."""
    d = os.path.join(LOGS, st["id"])
    attempt = len(t.get("attempts") or []) + 1
    brief_f = os.path.join(d, f"brief-{t['id']}-{attempt}.md")
    with open(brief_f, "w") as f:
        f.write(full_brief(plan, t))
    cmd = [sys.executable, DELEGATE, "run", "--brief", brief_f, "--agent", t["agent"], "--mode", t["mode"],
           "--task-kind", t["kind"], "--title", f"[{st['id']}/{t['id']}] {t.get('title') or t['id']}"[:100],
           "--timeout", str(t.get("timeout") or max(900, (t.get("estimated_minutes") or DEFAULT_MINUTES) * 120))]
    # Siempre en worktree propio (también las de lectura): la integración recibe commits mientras corren.
    cmd += ["--repo", st["repo"], "--base", st["branch"]]
    for k, flag in (("effort", "--effort"), ("model", "--model")):
        if t.get(k):
            cmd += [flag, t[k]]
    if t.get("tier") and not t.get("model"):
        cmd += ["--tier", t["tier"]]
    if plan.get("ticket"):
        cmd += ["--ticket", plan["ticket"]]
    if st.get("context_file"):
        cmd += ["--context", st["context_file"]]
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    m = re.search(r"^\[(d-[0-9]{8}-[0-9]{6}-[0-9a-f]+)\]", r.stdout, re.M)
    out = (r.stdout + ("\n" + r.stderr if r.returncode else "")).strip()
    return (m.group(1) if m else None), out


def changed_files(patch):
    files = []
    for line in open(patch, errors="replace"):
        m = re.match(r"^diff --git a/(\S+) b/(\S+)", line)
        if m:
            files += [m.group(1), m.group(2)]
    return sorted(set(files))


def integrate(st, t, rid):
    """Aplica el patch de la delegación en la rama de integración y commitea. Devuelve (ok, motivo)."""
    patch = os.path.join(DELEGATIONS, rid, "diff.patch")
    if not os.path.isfile(patch) or not open(patch, errors="replace").read().strip():
        return True, "sin cambios"
    outside = [f for f in changed_files(patch) if not in_scope(f, t["scope"])]
    if outside:
        return False, "tocó archivos fuera de su alcance: " + ", ".join(outside[:6])
    wt = st["integration"]
    r = sh(["git", "-C", wt, "apply", "--index", "--3way", patch])
    if r.returncode != 0:
        sh(["git", "-C", wt, "reset", "--hard", "-q", "HEAD"])
        return False, "el patch no aplica sobre la integración: " + r.stderr.strip()[:200]
    msg = f"orch {st['id']}/{t['id']}: {t.get('title') or t['id']} ({t['agent']}, {rid})"
    r = sh(["git", "-C", wt, "commit", "-q", "--no-verify", "-m", msg])
    if r.returncode != 0:
        sh(["git", "-C", wt, "reset", "--hard", "-q", "HEAD"])
        return False, "commit en la integración falló: " + (r.stderr or r.stdout).strip()[:200]
    return True, sh(["git", "-C", wt, "rev-parse", "--short", "HEAD"]).stdout.strip()


def other(agent):
    return "claude" if agent == "codex" else "codex"


def settle(st, plan, t, rid, out):
    """Clasifica el resultado de una corrida y actualiza la task. Devuelve True si hay que reintentar."""
    meta = delegation_meta(rid) if rid else {}
    res = delegation_result(rid) if rid else {}
    attempt = {"agent": t["agent"], "delegation": rid, "status": meta.get("status", "error"),
               "error": meta.get("error") or (None if rid else out[-300:]), "finished_at": now(),
               "duration_s": meta.get("duration_s"), "usage": meta.get("usage")}
    t.setdefault("attempts", []).append(attempt)
    t["delegation"] = rid
    attempt["tier"] = t.get("tier")
    status = attempt["status"]
    if status == "error" and len(t["attempts"]) == 1 and not t.get("pinned_agent"):
        # Falla de infraestructura del agente (timeout, crash, sin respuesta): reintentar con el otro.
        log(st, f"{t['id']}: {t['agent']} falló ({(attempt['error'] or '')[:120]}); reintento con {other(t['agent'])}")
        t["agent"] = other(t["agent"])
        t["status"] = "pending"
        return True
    v = (res.get("validation") or {})
    weak = status not in ("done", "error") or (t["mode"] == "write" and v.get("passed") is False)
    if weak and t.get("tier") in ("light", "standard") and not t.get("escalated"):
        # El nivel barato no alcanzó: un reintento con el siguiente nivel, mismo agente.
        new = model_policy.escalate(t["tier"])
        log(st, f"{t['id']}: {t['tier']} no alcanzó ({status}); reintento en {new}")
        t["tier"], t["escalated"], t["status"] = new, True, "pending"
        t["tier_reason"] = (t.get("tier_reason") or "") + f"; escalado desde {attempt['tier']}"
        return True
    if status != "done":
        t["status"] = "failed" if status == "error" else "needs_review"
        t["reason"] = attempt["error"] or f"status {status}: " + "; ".join(res.get("open_questions") or [])[:300]
        return False
    if t["mode"] == "write" and v.get("passed") is False:
        t["status"], t["reason"] = "needs_review", f"validación en falla: {v.get('command')}"
        return False
    if t["mode"] == "read":
        t["status"] = "done"
        t["summary"] = res.get("summary")
        t["findings"] = len(res.get("findings") or [])
        return False
    ok, why = integrate(st, t, rid)
    t["status"] = "integrated" if ok else "needs_review"
    t["commit" if ok else "reason"] = why
    t["summary"] = res.get("summary")
    return False


def block_dependents(st):
    by_id = {t["id"]: t for t in st["plan"]["tasks"]}
    changed = True
    while changed:
        changed = False
        for t in st["plan"]["tasks"]:
            if t["status"] != "pending":
                continue
            bad = [d for d in t.get("deps") or [] if by_id[d]["status"] in STUCK]
            if bad:
                t["status"], t["reason"] = "blocked", "depende de " + ",".join(bad)
                changed = True


def ready(st):
    by_id = {t["id"]: t for t in st["plan"]["tasks"]}
    return [t for t in st["plan"]["tasks"] if t["status"] == "pending"
            and all(by_id[d]["status"] in SATISFIED for d in t.get("deps") or [])]


def schedule(st, parallel, per_agent):
    plan = st["plan"]
    running = {}
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        while True:
            block_dependents(st)
            busy = {a: sum(1 for t in running.values() if t["agent"] == a) for a in AGENTS}
            for t in ready(st):
                if len(running) >= parallel:
                    break
                if busy[t["agent"]] >= per_agent:
                    # Si el agente asignado está saturado y la task es 'auto', pasarla al libre.
                    alt = other(t["agent"])
                    if t.get("pinned_agent") or busy[alt] >= per_agent:
                        continue
                    t["agent"], t["agent_reason"] = alt, "reasignada: el otro agente estaba saturado"
                t["status"], t["started_at"] = "running", now()
                busy[t["agent"]] += 1
                log(st, f"{t['id']}: arranca con {t['agent']} ({t['mode']})")
                running[pool.submit(launch, st, plan, t)] = t
                time.sleep(LAUNCH_GAP_S)  # escalonar `git worktree add` sobre el mismo repo
            save_state(st)
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in done:
                t = running.pop(fut)
                try:
                    rid, out = fut.result()
                except Exception as e:  # noqa: BLE001 — un fallo del thread no debe tumbar la orquestación
                    rid, out = None, f"excepción: {e}"
                settle(st, plan, t, rid, out)
                log(st, f"{t['id']}: {t['status']} · {t.get('agent')} · {rid or '-'}"
                        + (f" · {t.get('reason')}" if t.get("reason") and t["status"] != "integrated" else "")
                        + (f" · commit {t['commit']}" if t.get("commit") else ""))
            save_state(st)


def final_steps(st):
    plan = st["plan"]
    tasks = plan["tasks"]
    pending = [t["id"] for t in tasks if t["status"] not in SATISFIED]
    if pending:
        st["status"] = "needs_review"
        return
    if plan.get("validation"):
        log(st, f"validación global: {plan['validation']}")
        r = subprocess.run(plan["validation"], shell=True, cwd=st["integration"], capture_output=True, text=True,
                           timeout=plan.get("validation_timeout", 1800))
        tail = (r.stdout + r.stderr).strip().splitlines()[-15:]
        st["validation"] = {"command": plan["validation"], "passed": r.returncode == 0, "tail": tail}
        log(st, "validación global " + ("OK" if r.returncode == 0 else "FALLA:\n  " + "\n  ".join(tail[-8:])))
    diff = sh(["git", "-C", st["integration"], "diff", "--stat", f"{st['base_sha']}..HEAD"]).stdout.strip()
    if plan.get("cross_review") and diff and not st.get("cross_review"):
        written = {a: 0 for a in AGENTS}
        for t in tasks:
            if t["status"] == "integrated":
                written[t["agent"]] += t.get("estimated_minutes") or DEFAULT_MINUTES
        reviewer = min(AGENTS, key=lambda a: (written[a], a != "codex"))
        brief = (f"Revisá el cambio combinado de `git diff {st['base_sha']}..HEAD` en este directorio "
                 f"({plan.get('title', '')}). Lo escribieron varias subtareas en paralelo: buscá bugs, "
                 "inconsistencias entre partes (contratos, nombres, tipos), casos borde y tests faltantes. "
                 "Reportá findings con archivo, línea, evidencia y confianza. No modifiques nada.")
        rt = {"id": "cross-review", "title": "revisión cruzada", "brief": brief, "mode": "read",
              "kind": "review", "agent": reviewer, "pinned_agent": True, "estimated_minutes": 10,
              "tier": "standard"}
        log(st, f"revisión cruzada con {reviewer}")
        rid, out = launch(st, plan, rt)
        res = delegation_result(rid) if rid else {}
        st["cross_review"] = {"agent": reviewer, "delegation": rid, "summary": res.get("summary"),
                              "findings": res.get("findings") or [], "error": None if rid else out[-300:]}
    ok = (st.get("validation") or {}).get("passed", True)
    st["status"] = "done" if ok else "needs_review"


def report(st):
    tasks = st["plan"]["tasks"]
    print(f"\n[{st['id']}] {st['status']} · {st['plan'].get('title', '')}")
    print(f"integración: {st['integration']} (rama {st['branch']}, base {st['base_sha'][:10]})")
    mins = {a: 0 for a in AGENTS}
    for t in tasks:
        att = t.get("attempts") or []
        dur = sum(a.get("duration_s") or 0 for a in att)
        if t["status"] in SATISFIED | {"needs_review"}:
            mins[t["agent"]] += dur
        extra = t.get("commit") or t.get("reason") or (f"{t['findings']} hallazgos" if t.get("findings") else "")
        print(f"  {t['id']:<14} {t.get('agent', '-'):<6} {t.get('tier') or '-':<8} {t['status']:<12} {dur:>5} s  "
              f"{t.get('delegation') or '-'}  {extra or ''}"[:200])
    total = sum(mins.values()) or 1
    print("tiempo de agente: " + " · ".join(f"{a} {s} s ({100 * s // total}%)" for a, s in mins.items()))
    v = st.get("validation")
    if v:
        print(f"validación global: {v['command']} → {'OK' if v['passed'] else 'FALLA'}")
    cr = st.get("cross_review")
    if cr:
        print(f"revisión cruzada ({cr['agent']}, {cr.get('delegation')}): {cr.get('summary') or cr.get('error')}")
        for f in cr.get("findings", [])[:8]:
            where = f.get("file", "") + (f":{f['line']}" if f.get("line") else "")
            print(f"  hallazgo: {where} · {f.get('claim', '')} (conf {f.get('confidence', 0):.2f})")
    stuck = [t["id"] for t in tasks if t["status"] in STUCK]
    if stuck:
        print(f"pendiente de decisión: {', '.join(stuck)} → `orchestrate.py resume {st['id']} --accept|--retry|--skip <task>`")
    elif st["status"] == "done":
        print(f"siguiente: revisar `git -C {st['integration']} diff {st['base_sha'][:10]}..HEAD`, llevarlo a la rama "
              f"del ticket (`git merge --squash {st['branch']}`) y cerrar con "
              f"`orchestrate.py review {st['id']} --integrated-in <checkout del ticket>`")


def cmd_check(a):
    plan = load_plan(a.plan)
    try:
        load, warnings = validate(plan)
    except PlanError as e:
        sys.exit(f"plan inválido: {e}")
    print_plan(plan, load, warnings)


def cmd_run(a):
    plan = load_plan(a.plan)
    try:
        load, warnings = validate(plan)
    except PlanError as e:
        sys.exit(f"plan inválido: {e}")
    print_plan(plan, load, warnings)
    repo = plan["repo"] if os.path.isabs(plan["repo"]) else os.path.join(WS, plan["repo"])
    repo = os.path.abspath(repo)
    base = plan.get("base", "HEAD")
    base_sha = sh(["git", "-C", repo, "rev-parse", "--verify", base + "^{commit}"]).stdout.strip()
    if not base_sha:
        sys.exit(f"no se resuelve la base {base} en {repo}")
    oid = datetime.now().strftime("o-%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    branch, path = f"orch/{oid}", os.path.join(WORKTREES, f"orch-{oid}")
    r = sh(["git", "-C", repo, "worktree", "add", "-q", "-b", branch, path, base_sha])
    if r.returncode != 0:
        sys.exit("no se pudo crear el worktree de integración: " + r.stderr.strip())
    os.makedirs(os.path.join(LOGS, oid), exist_ok=True)
    ctx = None
    if plan.get("context_file"):
        src = plan["context_file"] if os.path.isabs(plan["context_file"]) else os.path.join(plan["_dir"], plan["context_file"])
        ctx = os.path.join(LOGS, oid, "context.md")
        with open(src, encoding="utf-8") as f, open(ctx, "w") as g:
            g.write(f.read())
        os.chmod(ctx, 0o600)
    for t in plan["tasks"]:
        t["status"] = "pending"
        if t.get("agent_reason") is None:
            t["pinned_agent"] = True  # agente elegido explícitamente en el plan
    st = {"id": oid, "created_at": now(), "status": "running", "repo": repo, "branch": branch,
          "integration": path, "base": base, "base_sha": base_sha, "context_file": ctx, "plan": plan,
          "parallel": a.parallel, "per_agent": a.per_agent}
    save_state(st)
    log(st, f"orquestación {oid}: {len(plan['tasks'])} subtareas, paralelo {a.parallel} (máx {a.per_agent} por agente)")
    schedule(st, a.parallel, a.per_agent)
    final_steps(st)
    st["finished_at"] = now()
    save_state(st)
    report(st)


def cmd_status(a):
    report(load_state(a.oid))


def cmd_resume(a):
    st = load_state(a.oid)
    by_id = {t["id"]: t for t in st["plan"]["tasks"]}
    for tid in (a.accept or []) + (a.retry or []) + (a.skip or []):
        if tid not in by_id:
            sys.exit(f"no existe la task {tid}")
    for tid in a.accept or []:
        t = by_id[tid]
        if t["mode"] == "write" and t.get("delegation") and t["status"] != "integrated":
            # El orquestador ya revisó el diff; se omite el chequeo de alcance pero no el de aplicación.
            t["scope"] = t.get("scope", []) + ["*"]
            ok, why = integrate(st, t, t["delegation"])
            if not ok:
                sys.exit(f"{tid}: {why} — integrarlo a mano en {st['integration']} y volver a correr --skip {tid}")
            t["commit"] = why
        t["status"], t["reason"] = ("integrated" if t["mode"] == "write" else "done"), None
        t["accepted_manually"] = True
    for tid in a.retry or []:
        t = by_id[tid]
        t["status"], t["reason"] = "pending", None
        if a.agent:
            t["agent"], t["pinned_agent"] = a.agent, True
        if a.tier:
            t["tier"] = a.tier
        elif t.get("tier"):
            t["tier"] = model_policy.escalate(t["tier"])  # lo que no salió, se reintenta un nivel arriba
        if a.note:
            t["retry_note"] = a.note
    for tid in a.skip or []:
        by_id[tid]["status"], by_id[tid]["reason"] = "skipped", "omitida por el orquestador"
    for t in st["plan"]["tasks"]:
        if t["status"] == "blocked":
            t["status"], t["reason"] = "pending", None
        if t["status"] == "running":  # una corrida interrumpida (proceso muerto) se reintenta
            t["status"] = "pending"
    st["status"] = "running"
    save_state(st)
    schedule(st, a.parallel or st.get("parallel", 4), a.per_agent or st.get("per_agent", 2))
    final_steps(st)
    st["finished_at"] = now()
    save_state(st)
    report(st)


def cmd_review(a):
    st = load_state(a.oid)
    for t in st["plan"]["tasks"]:
        rid = t.get("delegation")
        if not rid or t["status"] not in ("integrated", "done"):
            continue
        verdict = "reworked" if t.get("accepted_manually") or len(t.get("attempts") or []) > 1 else a.verdict
        cmd = [sys.executable, DELEGATE, "review", rid, "--verdict", verdict,
               "--note", f"orquestación {st['id']}/{t['id']}" + (f": {a.note}" if a.note else "")]
        if t["mode"] == "write" and verdict == "accepted":
            cmd += ["--integrated-in", a.integrated_in]
        if verdict != "accepted" and not a.keep_worktrees:
            cmd.append("--discard")  # lo útil ya está en orch/<id>: el worktree de la subtarea sobra
        if a.keep_worktrees:
            cmd.append("--keep-worktree")
        r = sh(cmd)
        print((r.stdout or r.stderr).strip())
    if not a.keep_worktrees:
        print(remove_integration(st, a.integrated_in))


def remove_integration(st, integrated_in):
    """Borra worktrees/orch-<id> y la rama orch/<id> si su diff ya está aplicado en el checkout del ticket."""
    wt = st["integration"]
    if st.get("integration_removed_at"):
        return f"integración {wt} ya borrada"
    if not os.path.isdir(wt):
        return f"integración {wt} no existe"
    dirty = sh(["git", "-C", wt, "status", "--porcelain"]).stdout.strip()
    if dirty:
        return f"integración conservada: {wt} tiene cambios sin commitear"
    patch = sh(["git", "-C", wt, "diff", "--binary", f"{st['base_sha']}..HEAD"]).stdout
    if patch.strip():
        check = subprocess.run(["git", "-C", integrated_in, "apply", "--reverse", "--check", "-"],
                               input=patch, capture_output=True, text=True)
        if check.returncode != 0:
            return f"integración conservada: el diff de {st['branch']} no aparece aplicado en {integrated_in}"
    r = sh(["git", "-C", st["repo"], "worktree", "remove", "--force", wt])
    if r.returncode != 0:
        return f"integración conservada: {r.stderr.strip()}"
    sh(["git", "-C", st["repo"], "branch", "-D", st["branch"]])
    st["integration_removed_at"] = now()
    save_state(st)
    return f"integración {wt} y rama {st['branch']} eliminadas"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("plan")
    c.set_defaults(fn=cmd_check)
    r = sub.add_parser("run")
    r.add_argument("plan")
    r.add_argument("--parallel", type=int, default=4, help="subtareas simultáneas en total")
    r.add_argument("--per-agent", type=int, default=2, help="máximo simultáneo por agente")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("status")
    s.add_argument("oid")
    s.set_defaults(fn=cmd_status)
    u = sub.add_parser("resume")
    u.add_argument("oid")
    u.add_argument("--accept", action="append", help="task revisada a mano: integrarla igual")
    u.add_argument("--retry", action="append", help="volver a correr la task")
    u.add_argument("--agent", choices=AGENTS, help="agente para --retry")
    u.add_argument("--note", help="indicación extra para --retry")
    u.add_argument("--tier", choices=model_policy.TIERS, help="nivel para --retry (default: uno arriba del anterior)")
    u.add_argument("--skip", action="append", help="omitir la task (sus dependientes siguen)")
    u.add_argument("--parallel", type=int)
    u.add_argument("--per-agent", type=int)
    u.set_defaults(fn=cmd_resume)
    v = sub.add_parser("review")
    v.add_argument("oid")
    v.add_argument("--integrated-in", required=True, help="checkout del ticket donde se integró orch/<id>")
    v.add_argument("--verdict", choices=["accepted", "reworked", "rejected"], default="accepted")
    v.add_argument("--note")
    v.add_argument("--keep-worktrees", action="store_true",
                   help="no borrar worktrees de subtareas ni el de integración (por defecto se borran si es seguro)")
    v.set_defaults(fn=cmd_review)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
