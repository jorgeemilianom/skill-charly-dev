#!/usr/bin/env python3
"""Auditoría mecánica de sesiones: lo que una revisión "a mano" con IA buscaría, sin gastar tokens.

Lee los transcripts de Claude Code de este workspace (~/.claude/projects/<ws>/*.jsonl, sin los de
delegación) y reporta:

- Errores de herramientas agrupados por clase. Las clases conocidas traen su remedio ya existente
  (KNOWN): si una sigue apareciendo, el remedio no se está usando o no alcanza → convertirlo en hook.
- Pausas evitables: mensajes del usuario de una palabra ("sí", "avanza", "seguí") que responden a una
  pregunta del agente, y pedidos explícitos de "no dejes pendientes" / "hasta prod" (y cuántas veces se
  repiten en la misma sesión: repetición = regla que no funciona).
- Candidatos a script: prefijos de comandos Bash que se repiten en muchas sesiones (procedimientos que
  el agente reconstruye cada vez) y los comandos con salidas más grandes (costo de contexto).
- Reanudaciones ("Orca restarted", "continued from a previous conversation") y sesiones más pesadas.

Solo lectura de transcripts; con --save escribe memory/evidence/session_audit/<fecha>.md y una línea
de resumen en stdout (para nightly_learning.sh). No imprime textos largos del usuario ni credenciales.
Con --session <prefijo-de-id> hace el drill-down de UNA sesión (pedidos del usuario, errores, compactaciones,
salidas más grandes, cierre): lo que cada corrida de aprendizaje volvía a escribir como script ad hoc.
Uso: session_audit.py [--days 7] [--save] [--json] | --session <id> [--top 12]
"""
import argparse
import collections
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from live_ws import live_ws  # noqa: E402

WS = live_ws()
OUT_DIR = os.path.join(WS, "memory", "evidence", "session_audit")

# clase de error → (regex sobre el mensaje de error, remedio que ya existe)
KNOWN = {
    "git-credenciales": (r"could not read Username for 'https://github.com'",
                         "env GIT_CONFIG_COUNT/KEY_0/VALUE_0 = credential.helper '!gh auth git-credential' en "
                         ".claude/settings.local.json; o scripts/local/git-gh.sh"),
    "git-lock-ref": (r"cannot lock ref|unable to create '.*\.lock'|Permission denied.*logs/refs",
                     "reflogs con dueño ajeno: copiar+mover el archivo (memoria CloudHubCorp), no chown"),
    "workspace-env-sin-WS": (r"/config\.sh: No such file|cannot access 'config\.sh'",
                             "worktree sin datos: workspace-env.sh, notify.sh, projects.py y memory_* usan live_ws (fix 2026-12-07)"),
    "flag-inexistente": (r"error: unrecognized arguments|invalid choice:",
                         "mirar `<script> <sub> -h` una vez; projects.py get acepta --json y varias keys (2026-12-07)"),
    "chrome-no-encontrado": (r"No Chrome|no Chrome found|found none: No Chrome",
                             "CHROME_PATH en .claude/settings.local.json (chromium de ~/.cache/ms-playwright)"),
    "sleep-bloqueado": (r"Blocked: sleep", "usar Monitor / run_in_background, no sleep en foreground"),
    "gmail-to-me": (r"Invalid email address\. Please provide a raw email",
                    "Gmail MCP no acepta 'me': usar communication.self_email del digest (fix 2026-12-08)"),
    "secret-guard": (r"credentials\.md no se lee en crudo",
                     "bloqueo esperado de secret_guard.py: usar scripts/access.py (find/exec/pwfile)"),
    "archivo-no-leido": (r"File has not been read yet", "Read antes de Write/Edit"),
    "permiso-denegado": (r"Permission for this command was denied|permission denied", "revisar permisos/allowlist"),
    "modulo-python": (r"ModuleNotFoundError|ERR_MODULE_NOT_FOUND", "uv run --with <pkg> / dependencias del script"),
    "timeout": (r"timed out|Terminated|Command timed out", "Monitor o run_in_background para esperas largas"),
    "interrumpido": (r"Tool call interrupted|session ended before", "reanudación: revisar estado antes de repetir"),
    "ssh-rechazado": (r"Permission denied \(publickey", "scripts/access.py find <ip|cliente> y access.py exec: no probar claves a ciegas"),
    "schema-no-cargado": (r"schema was not sent to the API", "ToolSearch select:<Tool> antes de usar una herramienta diferida (Monitor, etc.)"),
    "regex-enmascarado": (r"exceeds complexity limits", "no enmascarar secretos con grep/sed: `| python3 scripts/access.py redact`"),
    "projects-usuario": (r"Usuario not found|requiere un usuario en sesi",
                          "verificar `projects.py metadata` una vez; si `users` está vacío y la API rechaza email e id, "
                          "registrar fallo del backend y no seguir probando variantes de `--assignee`"),
}
BARE_YES = re.compile(r"^\s*(s[ií]+|sisi|dale|ok|okay|avanz[aá]|avancemos|seg[uú]i|continu[aá]|listo|perfecto|"
                      r"adelante|hacelo)\b[\s,.!]*(\S+\s*){0,6}$", re.I)
AUTONOMY = re.compile(r"no (me )?dejes pendientes|no qu?i+u?ero que dejes|avanz\w* con todo|hasta (prod|deploy|despleg)|"
                      r"todo hasta|no te bloquees", re.I)
# cierre de una corrida que no hizo nada (prompt recurrente/autónomo que redescubre el mismo estado)
NOOP = re.compile(r"^(No (tomé|hay|deployé|hice)|Nada (que|para)|Sin (cambios|tickets))|NADA ACCIONABLE|no hay (ning[uú]n )?ticket para", re.I | re.M)
DID = re.compile(r"pero s[ií]|(?<!no )(?<!ni )(instal[eé]|deploy[eé]\b|desplegu[eé]|merge[eé]|levant[eé] (el )?ticket|cre[eé] (el )?ticket)", re.I)
RESTART = re.compile(r"^(Orca restarted|Your response above was cut off)")
COMPACT = re.compile(r"^This session is being continued")
# lectura de código fuente (Read o cat/sed de archivos de código): lo que CLAUDE.md manda a `delegate.py ask`
SRC = re.compile(r"\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
SRC_CMD = re.compile(r"(^|[;&|]\s*|\s)(cat|sed -n|head|tail|nl)\s[^|;&]*\.(php|tsx?|jsx?|py|vue|go|rb|java|cs|sql)\b")
NOISE = re.compile(r"^(<|Base directory for this skill|Name this chat|Sos un agente|\[Image|Stop hook feedback|Caveat:)")


def project_dirs(ws=WS, worktrees=True):
    """Carpetas de transcripts del workspace y, con worktrees=True, de los worktrees hermanos (las corridas
    autónomas corren en worktrees y antes quedaban fuera de la auditoría). Excluye los de delegación."""
    base = os.path.expanduser("~/.claude/projects/")
    dirs = {base + ws.replace("/", "-")}
    if worktrees:
        try:
            out = subprocess.run(["git", "-C", ws, "worktree", "list", "--porcelain"], capture_output=True,
                                 text=True, timeout=5).stdout
            parents = {os.path.dirname(l[9:]) for l in out.splitlines() if l.startswith("worktree ")}
        except (OSError, subprocess.SubprocessError):
            parents = set()
        for par in parents:
            if par.rstrip("/") != os.path.dirname(ws.rstrip("/")):
                dirs |= set(glob.glob(base + par.replace("/", "-") + "-*"))
    return sorted(d for d in dirs if os.path.isdir(d) and "worktrees-delegate" not in d)


def transcripts(days, ws=WS, worktrees=True):
    cutoff = time.time() - days * 86400
    return sorted((p for d in project_dirs(ws, worktrees) for p in glob.glob(os.path.join(d, "*.jsonl"))
                   if os.path.getmtime(p) >= cutoff), key=os.path.getmtime)


def user_text(content):
    if isinstance(content, str):
        return content
    if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content or []):
        return None
    return " ".join(x.get("text", "") for x in content or [] if isinstance(x, dict) and x.get("type") == "text")


def cmd_key(cmd):
    """Prefijo estable de un comando Bash: ignora cd/export/asignaciones y paths de scratchpad."""
    for seg in re.split(r"&&|;|\|\||\n", cmd):
        s = seg.strip()
        if not s or re.match(r"^(cd|export|source|set|umask|echo|printf)\b|^[A-Z_][A-Z0-9_]*=", s):
            continue
        s = re.sub(r"/tmp/\S+", "TMP", s)
        w = s.split()
        n = 3 if w[0] in ("uv", "python3", "git", "gh", "ssh", "docker", "npm", "npx", "node", "bash", "make", "curl") else 1
        if w[0] == "git" and len(w) > 2 and w[1] == "-c":
            return "git -c credential.helper=… (manual)"
        return " ".join(w[:n])[:80]
    return None


def read_key(name, inp):
    """Clave de una lectura de código fuente (para medirla y detectar relecturas), o None."""
    if name == "Read":
        fp = inp.get("file_path", "")
        if SRC.search(fp) and "/tool-results/" not in fp:
            return "R:" + fp + f":{inp.get('offset', '')}"
        if "/tool-results/" in fp:
            return "R:" + fp  # salida persistida de una herramienta, releída
    elif name == "Bash" and SRC_CMD.search(inp.get("command", "")):
        return "B:" + inp["command"].strip()
    return None


def known_secrets():
    """Secretos de Business/ vía access.py (solo para contar fugas; nunca se imprimen)."""
    try:
        import access
        return access.all_secrets()
    except Exception:  # sin Business/ o parser roto: la auditoría sigue sin este chequeo
        return []


def secret_holders():
    """Fuentes de access.py que no son credentials.md pero tienen secretos (INFRA.md, Agent.md): el
    vector real de las fugas de 2026-12-07/09. Solo rutas relativas, nunca el secreto."""
    try:
        import access
        sec = access.all_secrets()
        out = []
        for f in access.sources():
            if f.endswith("credentials.md"):
                continue
            body = open(f, errors="replace").read()
            if any(x in body for x in sec):
                out.append(os.path.relpath(f, access.WS))
        return out
    except Exception:
        return []


def result_body(c):
    """(texto, n_imágenes) de un tool_result. Las imágenes van en base64: medirlas en chars inflaba
    «salidas más grandes» (~300k por captura) aunque su costo real en tokens depende de los píxeles
    (≤ ~1.6k tokens c/u tras el resize de la API). Se cuentan aparte."""
    body = c.get("content")
    if isinstance(body, str):
        return body, 0
    if isinstance(body, list):
        imgs = sum(1 for x in body if isinstance(x, dict) and x.get("type") == "image")
        txt = "\n".join(x.get("text", "") for x in body if isinstance(x, dict) and x.get("type") == "text")
        return txt, imgs
    return json.dumps(body, ensure_ascii=False), 0


def in_window(row, cutoff):
    """Filtra eventos, no solo el mtime del transcript (una sesión puede durar días)."""
    stamp = row.get("timestamp")
    if not stamp:
        return True  # transcripts sintéticos/antiguos sin timestamp
    try:
        return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() >= cutoff
    except (TypeError, ValueError):
        return False


def is_noop(final_text):
    """Solo clasificar como cierre sin acción si el comienzo lo dice; un reporte puede incluir «No hay…»."""
    first = final_text[:600].lstrip(" *#\n")
    return bool(first and NOOP.match(first) and not DID.search(first))


def audit(days, ws=WS, worktrees=True):
    R = {"sessions": 0, "user_msgs": 0, "bare_yes": 0, "autonomy_asks": 0, "autonomy_repeat_sessions": 0,
         "resumes": 0, "compactions": 0, "errors": collections.Counter(), "unknown_errors": collections.Counter(),
         "cmd": collections.Counter(), "cmd_sessions": collections.defaultdict(set),
         "out_chars": collections.Counter(), "heavy": [], "pause_samples": [],
         "recurring": collections.defaultdict(list), "leaks": [], "src": [], "asks": 0, "reread": [],
         "images": []}
    secrets = known_secrets()
    cutoff = time.time() - days * 86400
    for path in transcripts(days, ws, worktrees):
        sid = os.path.basename(path)[:8]
        active = False
        leak_count = 0
        last_asst, autonomy_here, tools, turns, cache = "", 0, {}, 0, 0
        first_prompt, final_text = None, ""
        src_chars, asks, compacted, seen_reads, reread, ncalls, nimg = 0, 0, 0, {}, 0, 0, 0
        for line in open(path, errors="replace"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not in_window(d, cutoff):
                continue
            active = True
            if secrets:
                leak_count += sum(line.count(x) for x in secrets)
            m = d.get("message") or {}
            if d.get("type") == "assistant":
                turns += 1
                cache += (m.get("usage") or {}).get("cache_read_input_tokens", 0)
                for c in m.get("content") or []:
                    if c.get("type") == "text" and c.get("text", "").strip():
                        last_asst = final_text = c["text"].strip()
                    elif c.get("type") == "tool_use":
                        tools[c["id"]] = (c["name"], c.get("input") or {})
                        ncalls += 1
                        if "delegate.py ask" in (c.get("input") or {}).get("command", ""):
                            asks += 1
                        if c["name"] == "Bash":
                            k = cmd_key(c["input"].get("command", ""))
                            if k:
                                R["cmd"][k] += 1
                                R["cmd_sessions"][k].add(sid)
            elif d.get("type") == "user":
                content = m.get("content")
                for c in content if isinstance(content, list) else []:
                    if not (isinstance(c, dict) and c.get("type") == "tool_result"):
                        continue
                    name, inp = tools.get(c.get("tool_use_id"), ("?", {}))
                    body, imgs = result_body(c)
                    nimg += imgs
                    if name == "Bash":
                        k = cmd_key(inp.get("command", ""))
                        if k:
                            R["out_chars"][k] += len(body)
                    rkey = read_key(name, inp)
                    if rkey and not c.get("is_error"):
                        src_chars += len(body)
                        if rkey in seen_reads and seen_reads[rkey] < compacted:
                            reread += len(body)  # mismo archivo/comando releído porque la compactación lo borró
                        seen_reads[rkey] = compacted
                    if c.get("is_error"):
                        cls = next((k for k, (rx, _) in KNOWN.items() if re.search(rx, body, re.I)), None)
                        if cls:
                            R["errors"][cls] += 1
                        else:
                            R["unknown_errors"][f"{name}: " + re.sub(r"\d+", "N", body.strip().splitlines()[-1] if body.strip() else "")[:90]] += 1
                t = user_text(content)
                if t is None:
                    continue
                t = t.strip()
                if RESTART.match(t):
                    R["resumes"] += 1
                    continue
                if COMPACT.match(t):
                    R["compactions"] += 1
                    compacted += 1
                    continue
                if not t or NOISE.match(t):
                    continue
                R["user_msgs"] += 1
                if first_prompt is None:
                    first_prompt = t
                if AUTONOMY.search(t):
                    R["autonomy_asks"] += 1
                    autonomy_here += 1
                if BARE_YES.match(t) and "?" in last_asst[-400:]:
                    R["bare_yes"] += 1
                    tail = last_asst[-400:]
                    tail = tail[:tail.rfind("?") + 1]
                    q = tail[tail.rfind("¿"):] if "¿" in tail else tail.splitlines()[-1]
                    R["pause_samples"].append(q[:100].replace("\n", " "))
                last_asst = ""
        if not active:
            continue
        R["sessions"] += 1
        if leak_count:
            R["leaks"].append((leak_count, sid))
        R["asks"] += asks
        if src_chars:
            R["src"].append((src_chars, asks, sid))
        if reread:
            R["reread"].append((reread, compacted, sid))
        if autonomy_here >= 2:
            R["autonomy_repeat_sessions"] += 1
        R["heavy"].append((cache, turns, sid))
        if nimg:
            R["images"].append((nimg, sid))
        if first_prompt:
            key = hashlib.sha1(first_prompt[:500].encode()).hexdigest()[:8]
            R["recurring"][key].append({"sid": sid, "cache": cache, "turns": turns,
                                        "incomplete": not bool(final_text),
                                        "noop": is_noop(final_text), "calls": ncalls,
                                        "prompt": first_prompt[:70].replace("\n", " ")})
    R["heavy"] = sorted(R["heavy"], reverse=True)[:5]
    R["recurring"] = {k: v for k, v in R["recurring"].items() if len(v) >= 3}
    return R


def session_view(prefix, ws=WS, top=12):
    """Drill-down de una sesión, solo registros reales (no `api-request-blob`, que repiten el request)."""
    paths = [p for d in project_dirs(ws, True) for p in glob.glob(os.path.join(d, prefix + "*.jsonl"))]
    if not paths:
        return f"sin transcript para {prefix}"
    path = paths[0]
    L = [f"# Sesión {os.path.basename(path)[:8]} — {os.path.basename(os.path.dirname(path))[-48:]}"]
    tools, outs, final, turns, cache, nimg = {}, [], "", 0, 0, 0
    for i, line in enumerate(open(path, errors="replace")):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m, typ = d.get("message") or {}, d.get("type")
        if typ == "assistant":
            turns += 1
            cache += (m.get("usage") or {}).get("cache_read_input_tokens", 0)
            for c in m.get("content") or []:
                if c.get("type") == "tool_use":
                    inp = c.get("input") or {}
                    tools[c["id"]] = c["name"] + ": " + (inp.get("command") or inp.get("file_path")
                                                         or json.dumps(inp, ensure_ascii=False))[:120].replace("\n", " ")
                elif c.get("type") == "text" and c.get("text", "").strip():
                    final = c["text"].strip()
        elif typ == "user":
            content = m.get("content")
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    body, imgs = result_body(c)
                    nimg += imgs
                    outs.append((len(body), tools.get(c.get("tool_use_id"), "?") + (f" [+{imgs} imagen]" if imgs else "")))
                    if c.get("is_error"):
                        L.append(f"[{i}] ERR {tools.get(c.get('tool_use_id'), '?')[:70]} → "
                                 + (body.strip().splitlines() or [""])[-1][:110])
            t = (user_text(content) or "").strip()
            if COMPACT.match(t):
                L.append(f"[{i}] ── compactación")
            elif RESTART.match(t):
                L.append(f"[{i}] ── reinicio/corte")
            elif t and not NOISE.match(t):
                L.append(f"[{i}] USER {t[:220]}".replace("\n", " "))
    L.insert(1, f"{turns} turnos · {cache/1e6:.1f}M tokens de cache · {len(outs)} resultados · "
                f"{sum(n for n, _ in outs):,} chars de texto de salida · {nimg} imagen(es) (~{nimg * 1.6:.0f}k tokens máx.)")
    L += ["", f"## Salidas más grandes (top {top})"] + [f"- {n:,} {t}" for n, t in sorted(outs, reverse=True)[:top]]
    L += ["", "## Cierre", final[:600]]
    return "\n".join(L)


def render(R, days):
    pct = 100 * R["bare_yes"] / max(1, R["user_msgs"])
    L = [f"# Auditoría de sesiones — últimos {days} días ({time.strftime('%Y-%m-%d')})", "",
         f"- Sesiones: {R['sessions']} · mensajes del usuario: {R['user_msgs']} · reinicios/cortes: {R['resumes']} · compactaciones: {R['compactions']}",
         f"- **Pausas evitables:** {R['bare_yes']} respuestas «sí/avanza» a una pregunta del agente ({pct:.0f}%); "
         f"{R['autonomy_asks']} pedidos de «no dejes pendientes / hasta prod», repetidos en {R['autonomy_repeat_sessions']} sesión(es)",
         "", "## Errores de herramientas por clase conocida (remedio existente)"]
    for k, v in R["errors"].most_common():
        L.append(f"- {v}× **{k}** → {KNOWN[k][1]}")
    if R["unknown_errors"]:
        L += ["", "## Errores sin clasificar (top 10)"]
        L += [f"- {v}× {k}" for k, v in R["unknown_errors"].most_common(10)]
    L += ["", "## Candidatos a script (comando repetido en ≥3 sesiones)"]
    rep = [(len(R["cmd_sessions"][k]), v, k) for k, v in R["cmd"].items() if len(R["cmd_sessions"][k]) >= 3]
    skip = {"grep", "sed", "cat", "ls", "head", "tail", "find", "wc", "mkdir", "for", "awk", "cp", "rm", "[", "do", "du",
            "timeout", "sleep", "date", "which", "ps", "free", "diff", "sudo", "until", "while", "if", "python3 - <<'EOF'",
            "python3 -c \"", "python3 -c \"import"}
    rep = [r for r in sorted(rep, reverse=True) if r[2] not in skip and not re.match(
        r"^[($]|^\w+=\$\(|^(?:import$|python3 - <<|f=|git status\b|git log\b|git branch --show-current$)", r[2])]
    L += [f"- {k} — {v} usos en {ns} sesiones" for ns, v, k in rep[:20]]
    if R["src"]:
        tot = sum(c for c, _, _ in R["src"])
        heavy = sorted((x for x in R["src"] if x[0] >= 60000 and x[1] == 0), reverse=True)
        L += ["", "## Lectura de código vs `delegate.py ask` (regla de CLAUDE.md)",
              f"- {tot:,} chars de código leídos en {len(R['src'])} sesiones; `delegate.py ask` usado {R['asks']} vez/veces. "
              f"{len(heavy)} sesión(es) leyeron ≥60k chars sin preguntarle a Codex primero."]
        L += [f"  - {sid}: {c:,} chars" for c, _, sid in heavy[:5]]
    if R["reread"]:
        tot = sum(c for c, _, _ in R["reread"])
        L += [f"- Relecturas tras compactación: {tot:,} chars en {len(R['reread'])} sesión(es) — leer rangos "
              "(`code_slice.py`, Read con offset/limit) y anotar en el resumen ruta:línea de lo ya visto."]
    L += ["", "## Comandos con más salida (costo de contexto, chars)"]
    L += [f"- {v:,} {k}" for k, v in R["out_chars"].most_common(8)]
    if R["leaks"]:
        L += ["", f"## ⚠ Secretos de Business/ visibles en {len(R['leaks'])} transcript(s)",
              "Salieron por cat/sed/grep de credentials.md o por un enmascarado que no matcheó. Remedio: "
              "`scripts/access.py` (find/exec/pwfile/redact); considerar rotar los afectados."]
        L += [f"- {sid}: {n} aparición(es)" for n, sid in sorted(R["leaks"], reverse=True)[:8]]
        hot = secret_holders()
        if hot:
            L += ["Archivos fuera de credentials.md con secretos (secret_guard.py los bloquea en crudo desde "
                  "run-6; mejor moverlos a credentials.md): " + ", ".join(hot)]
    if R["recurring"]:
        L += ["", "## Prompts recurrentes (corridas programadas)"]
        for k, runs in R["recurring"].items():
            incomplete = sum(r.get("incomplete", False) for r in runs)
            noop = [r for r in runs if r["noop"]]
            cheap = [r for r in noop if r.get("calls", 1) <= 1]   # cortadas por run_precheck: 0-1 llamadas
            costly = [r for r in noop if r not in cheap]
            waste = sum(r["cache"] for r in costly)
            line = (f"- «{runs[0]['prompt']}…» — {len(runs)} corridas, {len(noop)} sin acción, "
                    f"{incomplete} sin respuesta final: {len(cheap)} cortadas "
                    f"en ≤1 llamada (pre-chequeo OK), {len(costly)} con exploración ({waste/1e6:.1f}M tokens de cache).")
            if costly:
                line += (" Si hay pre-chequeo mecánico, sumarlo a PRECHECKS de scripts/run_precheck.py para que"
                         " la corrida corte en el primer turno.")
            L.append(line)
    L += ["", "## Sesiones más pesadas (cache read)"]
    L += [f"- {sid}: {c/1e6:.1f}M tokens en {t} turnos" for c, t, sid in R["heavy"]]
    if R["images"]:
        tot = sum(n for n, _ in R["images"])
        L += ["", f"## Imágenes leídas: {tot} en {len(R['images'])} sesión(es) (no cuentan en chars; ≤ ~1.6k tokens c/u)"]
        L += [f"- {sid}: {n}" for n, sid in sorted(R["images"], reverse=True)[:5]]
    if R["pause_samples"]:
        L += ["", "## Ejemplos de pausas (pregunta del agente → el usuario dijo «sí/avanza»)"]
        L += [f"- {q}" for q in R["pause_samples"][-8:]]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--workspace", default=WS, help="workspace cuyos transcripts leer (default: el vivo)")
    ap.add_argument("--no-worktrees", action="store_true", help="no sumar los worktrees hermanos (corridas autónomas)")
    ap.add_argument("--session", help="drill-down de una sesión (prefijo del id)")
    ap.add_argument("--top", type=int, default=12)
    a = ap.parse_args()
    if a.session:
        print(session_view(a.session, os.path.abspath(a.workspace), a.top))
        return
    R = audit(a.days, os.path.abspath(a.workspace), not a.no_worktrees)
    if a.json:
        R2 = {k: (dict(v) if isinstance(v, (collections.Counter, collections.defaultdict)) else v)
              for k, v in R.items() if k != "cmd_sessions"}
        print(json.dumps(R2, ensure_ascii=False, indent=1, default=list))
        return
    md = render(R, a.days)
    if not a.save:
        print(md)
        return
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, time.strftime("%Y-%m-%d") + ".md")
    with open(out, "w") as f:
        f.write(md)
    top = ", ".join(f"{k} {v}" for k, v in R["errors"].most_common(3)) or "sin errores conocidos"
    if R["leaks"]:
        top = f"⚠ secretos en {len(R['leaks'])} transcript(s) · " + top
    print(f"auditoría: {R['bare_yes']}/{R['user_msgs']} pausas evitables · {R['autonomy_asks']} «no dejes pendientes» · "
          f"errores: {top} → {os.path.relpath(out, WS)}")


if __name__ == "__main__":
    main()
