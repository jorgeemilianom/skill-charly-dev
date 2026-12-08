#!/usr/bin/env python3
"""Delegar una tarea acotada a otro agente (Codex o Claude) en modo no interactivo.

El agente que delega (normalmente Claude) escribe un brief; este script lo envuelve con el contrato del
harness, corre el otro agente en un directorio aislado (idealmente un worktree propio), le exige una
respuesta con schema fijo y devuelve un reporte compacto (estado, validación, diffstat) para que el
delegante gaste pocos tokens revisando. Todo queda en memory/delegations/<id>/ para medir qué conviene
delegar.

Uso:
  delegate.py run --repo projects/X [--base origin/develop] --brief brief.md [--agent codex|claude]
                  [--context handoff.md]
  delegate.py run --dir <worktree existente> --brief - [--mode read]       (brief por stdin)
  delegate.py run ... --validate "npm test"  # el script corre la validación él mismo al terminar
  delegate.py ask "¿dónde se calcula X?" [--dir projects/X]   # investigación read-only barata, sin worktree
  delegate.py followup <id> --brief -        # misma sesión del agente: corrige sin recargar contexto
  delegate.py show <id> [--diff]             # reporte (y diff completo) de una corrida
  delegate.py review <id> --verdict accepted|reworked|rejected [--note "..."]
  delegate.py stats                          # tasa de aceptación, duración y tokens por agente
  delegate.py cleanup <id>                   # tras review e integración verificada; --discard para rechazo
                                             # (review accepted ya lo hace solo; review --discard al rechazar)

Modos: `write` (default) puede editar archivos dentro del directorio; `read` es análisis/investigación y
el script verifica que el árbol quedó intacto. Nunca commitea, pushea ni toca estado externo: integrar
es trabajo del delegante, después de revisar el diff.
"""
import argparse
import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_policy  # noqa: E402
import worktree_gc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(HERE)
# Overrides para tests (y para correr el orquestador contra un sandbox): no tocar memory/ real.
LOGS = os.environ.get("DELEGATE_LOGS_DIR") or os.path.join(WS, "memory", "delegations")
WORKTREES = os.environ.get("DELEGATE_WORKTREES_DIR") or os.path.join(WS, "worktrees")

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["status", "summary", "findings", "files_changed", "validation", "open_questions"],
    "properties": {
        "status": {"type": "string", "enum": ["done", "partial", "blocked"]},
        "summary": {"type": "string", "description": "Qué se hizo o se encontró, máximo 3 oraciones"},
        "findings": {"type": "array", "items": {"type": "string"},
                     "description": "Hallazgos concretos 'ruta:línea — qué', máximo 12; vacío si no aplica"},
        "files_changed": {"type": "array", "items": {"type": "string"}},
        "validation": {
            "type": "object",
            "additionalProperties": False,
            "required": ["command", "passed", "output_tail"],
            "properties": {
                "command": {"type": "string"},
                "passed": {"type": ["boolean", "null"]},
                "output_tail": {"type": "string", "description": "Últimas líneas relevantes, máximo 15"},
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
    },
}

CONTRACT = """Sos un agente al que otro agente del harness le delega una tarea acotada. Reglas:
- Trabajá SOLO dentro del directorio de trabajo actual. No leas ni escribas fuera salvo lo que el brief pida leer.
- No hagas commit, push, merge, cambios de rama, ni operaciones sobre tickets, GitHub, SSH, bases de producción o
  servicios externos. No leas archivos credentials.md, .env ni secretos. No escribas en memory/ del harness.
- No preguntes: si algo bloquea o es ambiguo, resolvé lo razonable y anotalo en open_questions; si no se puede
  avanzar, status=blocked con el motivo.
- Respetá las convenciones del repo (su CLAUDE.md / AGENTS.md) y el alcance del brief: nada de refactors extra.
- Si el brief trae un comando de validación, correlo y reportá el resultado real; nunca lo inventes.
- En findings, cada hallazgo con su `ruta:línea`: el delegante va a leer solo esas líneas, no el repo entero.
- El contexto del delegante es un resumen de decisiones y restricciones de esta sesión; si contradice
  archivos actuales del repo, verificá y señalá la discrepancia en open_questions.
- Respuesta final: solo el JSON del schema, en español, breve.
{mode_rule}
"""
MODE_RULES = {
    "write": "- Modo escritura: podés editar y crear archivos dentro del directorio de trabajo.",
    "read": "- Modo lectura: NO modifiques ningún archivo. Solo investigá y reportá (files_changed vacío).",
}
MAX_CONTEXT_CHARS = 12000


def read_context(path):
    if not path:
        return ""
    if path == "-":
        context = sys.stdin.read()
    else:
        with open(path, encoding="utf-8") as f:
            context = f.read()
    context = context.strip()
    if not context:
        sys.exit("contexto vacío")
    if len(context) > MAX_CONTEXT_CHARS:
        sys.exit(f"contexto demasiado largo ({len(context)} caracteres; máximo {MAX_CONTEXT_CHARS})")
    return context


def initial_prompt(mode, brief, context=""):
    prompt = CONTRACT.format(mode_rule=MODE_RULES[mode])
    if context:
        prompt += "\n--- CONTEXTO DEL DELEGANTE ---\n" + context + "\n"
    return prompt + "\n--- BRIEF ---\n" + brief


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def output_tokens(meta):
    """Correct old Codex totals that added reasoning tokens twice."""
    total = (meta.get("usage") or {}).get("output", 0)
    if meta.get("agent") != "codex" or meta.get("usage_schema", 1) >= 2:
        return total
    overcount = 0
    d = run_dir(meta["id"])
    for name in os.listdir(d):
        if not name.startswith("events-") or not name.endswith(".jsonl"):
            continue
        with open(os.path.join(d, name)) as f:
            for line in f:
                if '"turn.completed"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "turn.completed":
                    overcount += (event.get("usage") or {}).get("reasoning_output_tokens", 0)
    return max(0, total - overcount)


def sh(args, cwd=None, check=False):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"error: {' '.join(args)}\n{r.stderr.strip()}")
    return r


def run_dir(rid):
    return os.path.join(LOGS, rid)


def load_meta(rid):
    p = os.path.join(run_dir(rid), "meta.json")
    if not os.path.exists(p):
        sys.exit(f"no existe la delegación {rid}")
    with open(p) as f:
        return json.load(f)


def save_meta(meta):
    d = run_dir(meta["id"])
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".meta.{os.getpid()}.tmp")
    with open(tmp, "w") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(d, "meta.json"))


def git_state(d):
    """Stable tree fingerprint, including content of non-ignored untracked files."""
    r = sh(["git", "-C", d, "status", "--porcelain", "--untracked-files=all"])
    if r.returncode != 0:
        return None
    h = hashlib.sha256()
    h.update(r.stdout.encode())
    h.update(sh(["git", "-C", d, "diff", "HEAD"]).stdout.encode())
    paths = subprocess.run(["git", "-C", d, "ls-files", "--others", "--exclude-standard", "-z"],
                           capture_output=True, check=True).stdout
    for raw in paths.split(b"\0"):
        if not raw:
            continue
        path = os.path.join(d, os.fsdecode(raw))
        h.update(raw + b"\0")
        if os.path.islink(path):
            h.update(os.fsencode(os.readlink(path)))
        else:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
    return h.hexdigest()


def diff_report(d, outfile, own=False):
    if sh(["git", "-C", d, "rev-parse", "--git-dir"]).returncode != 0:
        return "(no es un repo git: sin diff)"
    if own:
        # Worktree propio: intent-to-add para que los archivos nuevos entren al patch y `git apply` lo aplique entero.
        sh(["git", "-C", d, "add", "-A", "-N"], check=True)
    stat = sh(["git", "-C", d, "diff", "HEAD", "--stat"], check=True).stdout.strip()
    untracked = [u for u in sh(["git", "-C", d, "ls-files", "--others", "--exclude-standard"], check=True).stdout.splitlines() if u]
    with open(outfile, "w") as f:
        f.write(sh(["git", "-C", d, "diff", "HEAD"], check=True).stdout)
        for u in untracked:
            f.write(f"\n=== archivo nuevo: {u}\n")
            try:
                with open(os.path.join(d, u), errors="replace") as source:
                    f.write(source.read())
            except OSError:
                pass
    lines = stat.splitlines()[-1:] if stat else []
    if untracked:
        lines.append(f"{len(untracked)} archivo(s) nuevo(s): {', '.join(untracked[:6])}{' …' if len(untracked) > 6 else ''}")
    return "\n".join(lines) or "sin cambios"


def exec_agent(meta, prompt, resume=None):
    """Corre el agente; devuelve (result_dict|None, error|None) y completa usage/session en meta."""
    d = run_dir(meta["id"])
    n = meta.get("turns", 0) + 1
    events = os.path.join(d, f"events-{n}.jsonl")
    errf = os.path.join(d, f"stderr-{n}.txt")
    schema_f = os.path.join(d, "schema.json")
    json.dump(SCHEMA, open(schema_f, "w"))
    if meta["agent"] == "codex":
        last = os.path.join(d, f"last-{n}.json")
        # Sandbox de Codex: escritura solo dentro del directorio de trabajo, con red (instalar deps / correr tests).
        # Requiere el perfil AppArmor /etc/apparmor.d/codex-bwrap (kernel.apparmor_restrict_unprivileged_userns=1).
        sandbox = os.environ.get("DELEGATE_CODEX_SANDBOX", "workspace-write")
        common = ["--json", "--output-schema", schema_f, "-o", last, "--skip-git-repo-check",
                  "-c", "sandbox_workspace_write.network_access=true"]
        if meta.get("model"):
            common += ["-m", meta["model"]]
        if meta.get("effort"):
            common += ["-c", f'model_reasoning_effort="{meta["effort"]}"']
        if resume:
            cmd = ["codex", "exec", "resume", resume] + common + ["-c", f'sandbox_mode="{sandbox}"', prompt]
        else:
            cmd = ["codex", "exec", "-s", sandbox, "-C", meta["dir"]] + common + [prompt]
    else:
        cmd = ["claude", "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
               "--permission-mode", "bypassPermissions"]
        if meta.get("model"):
            cmd += ["--model", meta["model"]]
        if meta.get("effort"):
            cmd += ["--effort", meta["effort"]]
        if resume:
            cmd += ["--resume", resume]
    t0 = time.time()
    with open(events, "w") as out, open(errf, "w") as err:
        p = subprocess.Popen(cmd, cwd=meta["dir"], stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                             start_new_session=True)
        try:
            rc = p.wait(timeout=meta["timeout"])
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait()
            rc = "timeout"
    meta["duration_s"] = meta.get("duration_s", 0) + round(time.time() - t0)
    meta["turns"] = n
    usage = meta.setdefault("usage", {"input": 0, "cached_input": 0, "output": 0})
    result, error = None, None
    if meta["agent"] == "codex":
        for line in open(events):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "thread.started":
                meta["session"] = e.get("thread_id")
            elif e.get("type") == "turn.completed":
                u = e.get("usage", {})
                usage["input"] += u.get("input_tokens", 0)
                usage["cached_input"] += u.get("cached_input_tokens", 0)
                usage["output"] += u.get("output_tokens", 0)
                usage["reasoning_output"] = usage.get("reasoning_output", 0) + u.get("reasoning_output_tokens", 0)
            elif e.get("type") in ("error", "turn.failed"):
                error = json.dumps(e, ensure_ascii=False)[:300]
        try:
            result = json.load(open(last))
        except (OSError, ValueError):
            pass
    else:
        try:
            out = json.load(open(events))
            meta["session"] = out.get("session_id")
            u = out.get("usage", {})
            usage["input"] += u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            usage["cached_input"] += u.get("cache_read_input_tokens", 0)
            usage["output"] += u.get("output_tokens", 0)
            if out.get("total_cost_usd") is not None:
                meta["cost_usd"] = round(meta.get("cost_usd", 0) + out["total_cost_usd"], 4)
            result = out.get("structured_output")
            if result is None and isinstance(out.get("result"), str):
                try:
                    result = json.loads(out["result"])
                except ValueError:
                    pass
            if out.get("is_error"):
                error = str(out.get("result"))[:300]
        except (OSError, ValueError):
            pass
    if rc == "timeout":
        error = f"timeout tras {meta['timeout']} s"
    elif rc != 0 and not error:
        tail = open(errf).read().strip().splitlines()[-3:]
        error = f"exit {rc}: " + " | ".join(tail)
    if result is not None:
        json.dump(result, open(os.path.join(d, f"result-{n}.json"), "w"), ensure_ascii=False, indent=2)
    return result, error


def run_validation(meta):
    """Corre --validate en el directorio de trabajo: el reporte del agente es un dato, esto es la prueba."""
    cmd = meta.get("validate")
    if not cmd:
        return
    try:
        r = subprocess.run(cmd, shell=True, cwd=meta["dir"], capture_output=True, text=True,
                           timeout=meta.get("validate_timeout", 600))
        tail = (r.stdout + r.stderr).strip().splitlines()[-10:]
        meta["checked"] = {"command": cmd, "passed": r.returncode == 0, "tail": "\n".join(tail), "at": now()}
    except subprocess.TimeoutExpired:
        meta["checked"] = {"command": cmd, "passed": False, "tail": "timeout", "at": now()}


def finish(meta, result, error, before):
    d = run_dir(meta["id"])
    meta["status"] = (result or {}).get("status") or "error"
    meta["error"] = error
    meta["finished_at"] = now()
    if meta["mode"] == "write":
        run_validation(meta)
    if meta["mode"] == "read" and before is not None and git_state(meta["dir"]) != before:
        meta["read_violation"] = True
        meta["status"] = "error"
        meta["error"] = error or "modo read modificó el árbol de trabajo"
    meta["diffstat"] = diff_report(meta["dir"], os.path.join(d, "diff.patch"),
                                   own=bool(meta.get("worktree")) and meta["mode"] == "write")
    save_meta(meta)
    report(meta, result)


def report(meta, result=None):
    if result is None:
        rs = sorted(f for f in os.listdir(run_dir(meta["id"])) if f.startswith("result-"))
        if rs:
            with open(os.path.join(run_dir(meta["id"]), rs[-1])) as f:
                result = json.load(f)
        else:
            result = {}
    u = meta.get("usage", {})
    tok = f"{u.get('input', 0) // 1000}k in ({u.get('cached_input', 0) // 1000}k cache) / {output_tokens(meta) // 1000}k out"
    print(f"[{meta['id']}] {meta['agent']} · {meta['status']} · {meta.get('duration_s', 0)} s · {tok}"
          + (f" · ${meta['cost_usd']}" if meta.get("cost_usd") else "")
          + (f" · {meta.get('tier') or 'modelo'} {meta.get('model') or 'default'}"
             + (f"/{meta['effort']}" if meta.get("effort") else "")))
    print(f"dir: {meta['dir']}")
    if meta.get("error"):
        print(f"ERROR: {meta['error']}")
    if meta.get("read_violation"):
        print("ALERTA: modo read pero el árbol cambió — revisar el diff antes de cualquier otra cosa")
    if result.get("summary"):
        print(f"resumen: {result['summary']}")
    for h in result.get("findings") or []:
        print(f"- {h}")
    c = meta.get("checked")
    if c:
        print(f"validación (script): {c['command']} → {'OK' if c['passed'] else 'FALLA'}")
        if not c["passed"] and c.get("tail"):
            print("  " + "\n  ".join(c["tail"].splitlines()[-8:]))
    v = result.get("validation") or {}
    if v.get("command") and not c and meta["mode"] == "write":
        ok = {True: "OK", False: "FALLA", None: "sin correr"}[v.get("passed")]
        print(f"validación: {v['command']} → {ok}")
        if v.get("passed") is False and v.get("output_tail"):
            print("  " + "\n  ".join(v["output_tail"].splitlines()[-8:]))
    for q in result.get("open_questions") or []:
        print(f"pregunta: {q}")
    if meta["mode"] == "write" or meta.get("read_violation"):
        print(f"cambios: {meta.get('diffstat', '')}")
        print(f"diff completo: {os.path.join(run_dir(meta['id']), 'diff.patch')}")


def tier_history():
    """Veredictos previos con su nivel de modelo, para subir de nivel donde hay retrabajo."""
    out = []
    for rid in os.listdir(LOGS) if os.path.isdir(LOGS) else []:
        try:
            with open(os.path.join(LOGS, rid, "meta.json")) as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        v = (m.get("verdict") or {}).get("value")
        if v and m.get("tier"):
            out.append({"agent": m["agent"], "kind": m.get("task_kind") or "other", "tier": m["tier"], "verdict": v})
    return out


def pick_tier(a):
    """(tier, motivo). Con --model explícito y tier auto no se elige nivel (decisión manual)."""
    tier = getattr(a, "tier", "auto") or "auto"
    if tier == "auto" and a.model:
        return None, "modelo explícito"
    if tier != "auto":
        return tier, "explícito"
    return model_policy.choose_tier(a.task_kind, a.mode, getattr(a, "estimated_minutes", None),
                                    getattr(a, "risk", "low"), getattr(a, "has_validation", None),
                                    a.agent, tier_history())


def cmd_run(a):
    if a.brief == "-" and getattr(a, "context", None) == "-":
        sys.exit("--brief y --context no pueden usar stdin a la vez")
    brief = getattr(a, "brief_text", None) or (sys.stdin.read() if a.brief == "-" else open(a.brief).read())
    if not brief.strip():
        sys.exit("brief vacío")
    context = read_context(a.context)
    if a.claude_baseline_tokens is not None and a.claude_baseline_tokens < 0:
        sys.exit("--claude-baseline-tokens debe ser >= 0")
    rid = datetime.now().strftime("d-%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    tier, tier_reason = pick_tier(a)
    if tier:
        cfg = model_policy.resolve(a.agent, tier)
        a.model = a.model or cfg.get("model")
        a.effort = a.effort or cfg.get("effort")
    meta = {"id": rid, "agent": a.agent, "mode": a.mode, "created_at": now(), "timeout": a.timeout,
            "model": a.model, "effort": a.effort, "tier": tier, "tier_reason": tier_reason, "title": a.title or brief.strip().splitlines()[0][:100],
            "ticket": a.ticket, "task_kind": getattr(a, "task_kind", None), "route_id": getattr(a, "route_id", None),
            "claude_baseline_tokens": getattr(a, "claude_baseline_tokens", None), "usage_schema": 2,
            "worktree": None, "validate": getattr(a, "validate", None)}
    if a.mode == "write" and not meta["validate"] and "validaci" not in brief.lower():
        print("aviso: escritura sin comando de validación — las corridas sin validación son las que terminaron "
              "en retrabajo; pasar --validate \"<cmd>\" si existe uno", file=sys.stderr)
    if meta["validate"] and meta["validate"] not in brief:
        brief = brief.rstrip() + f"\n\nValidación (obligatoria, el delegante la vuelve a correr): {meta['validate']}\n"
    if a.repo:
        repo = os.path.abspath(a.repo)
        path = os.path.join(WORKTREES, f"delegate-{rid}")
        branch = f"delegate/{rid}"
        sh(["git", "-C", repo, "worktree", "add", "-b", branch, path, a.base], check=True)
        meta.update(dir=path, worktree={"repo": repo, "path": path, "branch": branch, "base": a.base})
    elif a.dir:
        meta["dir"] = os.path.abspath(a.dir)
        top = sh(["git", "-C", meta["dir"], "rev-parse", "--show-toplevel"]).stdout.strip()
        if not top:
            sys.exit("--dir debe apuntar a un repositorio Git para verificar los cambios")
        if a.mode == "write" and not a.allow_shared:
            # Un checkout compartido (projects/<repo>) puede tener trabajo de otras sesiones o ser prod.
            if top and os.path.realpath(top).startswith(os.path.realpath(os.path.join(WS, "projects")) + os.sep):
                sys.exit("--dir apunta a un checkout de projects/: usá --repo (worktree propio) o --allow-shared")
    else:
        sys.exit("falta --repo o --dir")
    os.makedirs(run_dir(rid), exist_ok=True)
    with open(os.path.join(run_dir(rid), "brief.md"), "w") as f:
        f.write(brief)
    if context:
        context_path = os.path.join(run_dir(rid), "context.md")
        with open(context_path, "w") as f:
            f.write(context + "\n")
        os.chmod(context_path, 0o600)
    save_meta(meta)
    before = git_state(meta["dir"])
    prompt = initial_prompt(a.mode, brief, context)
    result, error = exec_agent(meta, prompt)
    finish(meta, result, error, before)


ASK_BRIEF = """Objetivo: responder esta pregunta sobre el código del directorio actual, sin modificar nada.
Pregunta: {q}
Formato: summary = la respuesta directa (máx. 3 oraciones); findings = las ubicaciones que la sustentan
('ruta:línea — qué hay ahí'), las justas para que otro agente verifique sin explorar el repo.
Validación: ninguna (modo lectura).
"""


def cmd_ask(a):
    q = sys.stdin.read() if a.question == "-" else a.question
    if not q.strip():
        sys.exit("pregunta vacía")
    ns = argparse.Namespace(repo=None, dir=a.dir, base="HEAD", agent=a.agent, mode="read", timeout=a.timeout,
                            model=a.model, effort=a.effort, title=a.title or ("ask: " + q.strip()[:90]),
                            ticket=a.ticket, allow_shared=True, validate=None, brief_text=ASK_BRIEF.format(q=q.strip()))
    cmd_run(ns)


def cmd_followup(a):
    meta = load_meta(a.id)
    if not meta.get("session"):
        sys.exit("la corrida no registró sesión del agente: lanzar un `run` nuevo")
    if a.brief == "-" and a.context == "-":
        sys.exit("--brief y --context no pueden usar stdin a la vez")
    if a.brief == "-":
        brief = sys.stdin.read()
    else:
        with open(a.brief) as f:
            brief = f.read()
    if not brief.strip():
        sys.exit("brief vacío")
    context = read_context(a.context)
    with open(os.path.join(run_dir(a.id), f"followup-{meta.get('turns', 1) + 1}.md"), "w") as f:
        f.write(brief)
    if context:
        context_path = os.path.join(run_dir(a.id), f"context-{meta.get('turns', 1) + 1}.md")
        with open(context_path, "w") as f:
            f.write(context + "\n")
        os.chmod(context_path, 0o600)
    before = git_state(meta["dir"])
    prompt = "Corrección del delegante (mismas reglas y schema de antes):\n"
    if context:
        prompt += "--- CONTEXTO NUEVO ---\n" + context + "\n"
    result, error = exec_agent(meta, prompt + "--- BRIEF ---\n" + brief,
                               resume=meta["session"])
    finish(meta, result, error, before)


def cmd_show(a):
    meta = load_meta(a.id)
    report(meta)
    if a.diff:
        print(open(os.path.join(run_dir(a.id), "diff.patch")).read())


def cmd_review(a):
    meta = load_meta(a.id)
    if a.verdict == "accepted" and (meta.get("status") != "done" or meta.get("read_violation")):
        sys.exit("la corrida no terminó limpia; no se puede marcar accepted")
    patch = os.path.join(run_dir(a.id), "diff.patch")
    with open(patch, "rb") as f:
        patch_bytes = f.read()
    has_patch = bool(patch_bytes.strip())
    if a.integrated_in and not os.path.isdir(a.integrated_in):
        sys.exit("--integrated-in debe apuntar a un directorio existente")
    if a.verdict == "accepted" and meta["mode"] == "write" and has_patch:
        if not a.integrated_in:
            sys.exit("aceptada con cambios: indicar --integrated-in <checkout> para verificar la integración")
        check = sh(["git", "-C", a.integrated_in, "apply", "--reverse", "--check", patch])
        if check.returncode != 0:
            sys.exit("el patch no aparece aplicado en --integrated-in; revisar antes de aceptar")
    if a.review_minutes is not None and a.review_minutes < 0:
        sys.exit("--review-minutes debe ser >= 0")
    if a.claude_review_tokens is not None and a.claude_review_tokens < 0:
        sys.exit("--claude-review-tokens debe ser >= 0")
    meta["verdict"] = {"value": a.verdict, "note": a.note, "at": now(),
                       "integrated_in": os.path.abspath(a.integrated_in) if a.integrated_in else None,
                       "review_minutes": a.review_minutes,
                       "claude_review_tokens": a.claude_review_tokens}
    meta["review_state"] = git_state(meta["dir"])
    meta["review_patch_sha256"] = hashlib.sha256(patch_bytes).hexdigest()
    save_meta(meta)
    print(f"{a.id}: {a.verdict}")
    # Al integrar o descartar, el worktree ya no sirve: borrarlo acá evita que se acumulen (MSOF-814).
    discard = getattr(a, "discard", False)
    if meta.get("worktree") and not getattr(a, "keep_worktree", False) and (a.verdict == "accepted" or discard):
        try:
            print(do_cleanup(meta, discard=discard, reason=a.note or f"veredicto {a.verdict}"))
        except CleanupBlocked as e:
            print(f"worktree conservado: {e}")


class CleanupBlocked(Exception):
    pass


def do_cleanup(meta, discard=False, reason=None):
    """Borra el worktree propio de la delegación si no se pierde nada; si no, CleanupBlocked."""
    wt = meta.get("worktree")
    if not wt:
        raise CleanupBlocked("esta delegación no creó worktree")
    if wt.get("removed_at"):
        raise CleanupBlocked("el worktree ya se borró")
    verdict = (meta.get("verdict") or {}).get("value")
    if not verdict:
        raise CleanupBlocked("falta review: no se borra un worktree sin veredicto")
    if verdict == "accepted" and discard:
        raise CleanupBlocked("una delegación aceptada no se descarta; usar cleanup sin --discard")
    if meta.get("review_state") is None or git_state(wt["path"]) != meta["review_state"]:
        raise CleanupBlocked("el worktree cambió desde review; revisar otra vez antes de borrar")
    patch = os.path.join(run_dir(meta["id"]), "diff.patch")
    with open(patch, "rb") as f:
        patch_sha = hashlib.sha256(f.read()).hexdigest()
    if patch_sha != meta.get("review_patch_sha256"):
        raise CleanupBlocked("el patch cambió desde review; revisar otra vez antes de borrar")
    if verdict == "accepted":
        if os.path.isfile(patch) and os.path.getsize(patch) and not meta["verdict"].get("integrated_in"):
            raise CleanupBlocked("falta verificar la integración del patch antes de borrar")
        if os.path.isfile(patch) and os.path.getsize(patch):
            check = sh(["git", "-C", meta["verdict"]["integrated_in"], "apply", "--reverse", "--check", patch])
            if check.returncode != 0:
                raise CleanupBlocked("la integración ya no está presente; no se borra el worktree")
    elif not discard or not reason:
        raise CleanupBlocked("para descartar cambios rechazados o retrabajados, usar --discard --reason <motivo>")
    ignored = sh(["git", "-C", wt["path"], "status", "--porcelain", "--ignored",
                  "--untracked-files=normal"])
    if ignored.returncode != 0:
        raise CleanupBlocked("git status falló en el worktree")
    # Ignorados regenerables (node_modules, vendor, caches) o copias idénticas del checkout principal
    # (.env) no son trabajo: no frenan el borrado (MSOF-814).
    blockers = [line[3:] for line in ignored.stdout.splitlines() if line.startswith("!!")
                and not worktree_gc.regenerable(line[3:])
                and not worktree_gc.same_as_main(wt["path"], wt["repo"], line[3:])]
    if blockers:
        raise CleanupBlocked("hay archivos ignorados no regenerables en el worktree (" + ", ".join(blockers[:4])
                             + "); retirarlos o limpiarlos explícitamente antes de cleanup")
    sh(["git", "-C", wt["repo"], "worktree", "remove", "--force", wt["path"]], check=True)
    sh(["git", "-C", wt["repo"], "branch", "-D", wt["branch"]])
    meta["worktree"]["removed_at"] = now()
    if discard:
        meta["worktree"]["discard_reason"] = reason
    save_meta(meta)
    return f"worktree y rama {wt['branch']} eliminados"


def cmd_cleanup(a):
    meta = load_meta(a.id)
    try:
        print(do_cleanup(meta, a.discard, a.reason))
    except CleanupBlocked as e:
        sys.exit(str(e))


def cmd_stats(a):
    if not os.path.isdir(LOGS):
        print("sin delegaciones registradas")
        return
    agg = {}
    for rid in sorted(os.listdir(LOGS)):
        p = os.path.join(LOGS, rid, "meta.json")
        if not os.path.exists(p):
            continue
        with open(p) as f:
            m = json.load(f)
        s = agg.setdefault(m["agent"], {"n": 0, "done": 0, "accepted": 0, "reviewed": 0,
                                        "dur": 0, "out": 0, "inp": 0, "cached": 0,
                                        "review_minutes": 0, "measured_reviews": 0,
                                        "baseline_tokens": 0, "estimated_baselines": 0,
                                        "review_tokens": 0, "compared_runs": 0, "compared_baseline": 0,
                                        "kinds": {}, "tiers": {}})
        s["n"] += 1
        s["done"] += m.get("status") == "done"
        s["dur"] += m.get("duration_s", 0)
        s["inp"] += m.get("usage", {}).get("input", 0)
        s["cached"] += m.get("usage", {}).get("cached_input", 0)
        s["out"] += output_tokens(m)
        v = (m.get("verdict") or {}).get("value")
        kind = m.get("task_kind") or "other"
        by_kind = s["kinds"].setdefault(kind, {"runs": 0, "accepted": 0, "reviewed": 0})
        by_kind["runs"] += 1
        tier = s["tiers"].setdefault(m.get("tier") or "sin nivel", {"runs": 0, "accepted": 0, "reviewed": 0,
                                                                     "tokens": 0})
        tier["runs"] += 1
        tier["tokens"] += m.get("usage", {}).get("input", 0) - m.get("usage", {}).get("cached_input", 0) \
            + output_tokens(m)
        tier["reviewed"] += bool(v)
        tier["accepted"] += v == "accepted"
        if v:
            s["reviewed"] += 1
            s["accepted"] += v == "accepted"
            by_kind["reviewed"] += 1
            by_kind["accepted"] += v == "accepted"
        review = m.get("verdict") or {}
        if review.get("review_minutes") is not None:
            s["review_minutes"] += review["review_minutes"]
            s["measured_reviews"] += 1
        if m.get("claude_baseline_tokens") is not None:
            s["baseline_tokens"] += m["claude_baseline_tokens"]
            s["estimated_baselines"] += 1
            if v == "accepted" and review.get("claude_review_tokens") is not None:
                s["compared_baseline"] += m["claude_baseline_tokens"]
                s["review_tokens"] += review["claude_review_tokens"]
                s["compared_runs"] += 1
    for ag, s in agg.items():
        acc = f"{s['accepted']}/{s['reviewed']} aceptadas sin retrabajo" if s["reviewed"] else "sin veredictos"
        print(f"{ag}: {s['n']} corridas · {s['done']} done · {acc} · {s['dur'] // max(s['n'], 1)} s prom · "
              f"{(s['inp'] - s['cached']) // 1000}k in sin cache + {s['cached'] // 1000}k cache / "
              f"{s['out'] // 1000}k out totales")
        print("  por tipo: " + ", ".join(f"{kind} {v['accepted']}/{v['reviewed']} aceptadas ({v['runs']} corridas)"
                                         for kind, v in sorted(s["kinds"].items())))
        print("  por nivel: " + ", ".join(
            f"{t} {x['runs']} corridas · {x['accepted']}/{x['reviewed']} aceptadas · "
            f"{x['tokens'] // max(x['runs'], 1) // 1000}k tokens sin cache prom"
            for t, x in sorted(s["tiers"].items())))
        if s["measured_reviews"]:
            print(f"  revisión: {s['review_minutes']:.1f} min en {s['measured_reviews']} corrida(s)")
        if s["estimated_baselines"]:
            print(f"  baseline Claude declarada: {s['baseline_tokens'] // 1000}k tokens en "
                  f"{s['estimated_baselines']} corrida(s); estimación, no ahorro medido")
        if s["compared_runs"]:
            delta = s["compared_baseline"] - s["review_tokens"]
            print(f"  Claude: {s['review_tokens']} tokens de revisión vs "
                  f"{s['compared_baseline']} baseline estimada "
                  f"({delta:+} tokens estimados, {s['compared_runs']} corrida(s)); no incluye costo Codex")
    pending = []
    for rid in sorted(os.listdir(LOGS)):
        p = os.path.join(LOGS, rid, "meta.json")
        if os.path.isfile(p):
            with open(p) as f:
                if not json.load(f).get("verdict"):
                    pending.append(rid)
    if pending:
        print(f"sin veredicto: {', '.join(pending[-5:])}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--repo", help="repo git: crea worktree propio en worktrees/delegate-<id>")
    g.add_argument("--dir", help="directorio de trabajo existente (ej. el worktree del ticket)")
    r.add_argument("--base", default="HEAD", help="ref base del worktree (default HEAD del repo)")
    r.add_argument("--brief", required=True, help="archivo con el brief, o - para stdin")
    r.add_argument("--context", help="resumen de decisiones y restricciones del delegante, o - para stdin")
    r.add_argument("--agent", choices=["codex", "claude"], default="codex")
    r.add_argument("--mode", choices=["write", "read"], default="write")
    r.add_argument("--timeout", type=int, default=1200)
    r.add_argument("--model")
    r.add_argument("--effort", help="codex: low|medium|high · claude: low|medium|high|max")
    r.add_argument("--tier", choices=["auto", "light", "standard", "heavy"], default="auto",
                   help="nivel de modelo (scripts/model_policy.py); auto lo elige por tipo/tamaño/riesgo/historial")
    r.add_argument("--estimated-minutes", type=float, help="ayuda a elegir el nivel con --tier auto")
    r.add_argument("--risk", choices=["low", "medium", "high"], default="low")
    r.add_argument("--validation-cmd", dest="has_validation", action="store_const", const=True, default=None,
                   help="el brief trae un comando de validación ejecutable (habilita light en tareas chicas)")
    r.add_argument("--no-validation", dest="has_validation", action="store_const", const=False)
    r.add_argument("--title")
    r.add_argument("--ticket")
    r.add_argument("--route-id", help="id de la propuesta observada de route_task.py")
    r.add_argument("--task-kind", choices=["investigation", "implementation", "tests", "review", "mechanical", "other"],
                   default="other")
    r.add_argument("--claude-baseline-tokens", type=int,
                   help="estimación previa de tokens Claude para hacer esta tarea sin delegar")
    r.add_argument("--allow-shared", action="store_true", help="permitir --dir sobre un checkout de projects/")
    r.add_argument("--validate", help="comando de validación: va al brief y el script lo corre él mismo al terminar")
    r.set_defaults(fn=cmd_run)
    k = sub.add_parser("ask", help="pregunta read-only sobre un repo, sin worktree (Codex, effort low)")
    k.add_argument("question", help="la pregunta, o - para stdin")
    k.add_argument("--dir", default=".", help="directorio a investigar (default: el actual)")
    k.add_argument("--agent", choices=["codex", "claude"], default="codex")
    k.add_argument("--effort", default="low")
    k.add_argument("--model")
    k.add_argument("--timeout", type=int, default=600)
    k.add_argument("--title")
    k.add_argument("--ticket")
    k.set_defaults(fn=cmd_ask)
    f = sub.add_parser("followup")
    f.add_argument("id")
    f.add_argument("--brief", required=True)
    f.add_argument("--context", help="contexto nuevo desde el último turno, o - para stdin")
    f.set_defaults(fn=cmd_followup)
    s = sub.add_parser("show")
    s.add_argument("id")
    s.add_argument("--diff", action="store_true")
    s.set_defaults(fn=cmd_show)
    v = sub.add_parser("review")
    v.add_argument("id")
    v.add_argument("--verdict", required=True, choices=["accepted", "reworked", "rejected"])
    v.add_argument("--note")
    v.add_argument("--integrated-in", help="checkout donde ya está aplicado el patch; se verifica con git apply -R --check")
    v.add_argument("--review-minutes", type=float, help="tiempo real dedicado a revisar esta delegación")
    v.add_argument("--claude-review-tokens", type=int,
                   help="tokens Claude usados para revisar e integrar, si se conocen")
    v.add_argument("--discard", action="store_true",
                   help="rejected/reworked: borrar también el worktree (motivo = --note)")
    v.add_argument("--keep-worktree", action="store_true",
                   help="no borrar el worktree al aceptar (por defecto se borra si la integración se verifica)")
    v.set_defaults(fn=cmd_review)
    c = sub.add_parser("cleanup")
    c.add_argument("id")
    c.add_argument("--discard", action="store_true", help="descartar el worktree rechazado o retrabajado")
    c.add_argument("--reason", help="motivo explícito para --discard")
    c.set_defaults(fn=cmd_cleanup)
    st = sub.add_parser("stats")
    st.set_defaults(fn=cmd_stats)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
