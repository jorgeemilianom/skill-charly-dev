#!/usr/bin/env python3
"""Claude Code hook (PreToolUse Read|Bash): no volcar credentials.md al contexto.

Evidencia (auditoría 2026-12-05): secretos de Business/ visibles en 6 transcripts de 2 días. Salen por
`cat`/`sed -n`/`grep -A` de credentials.md, o por un `sed` de enmascarado que no matchea (la contraseña
va en la línea siguiente a `ssh user@host`, sin etiqueta). Los regex de enmascarado hechos a mano además
rompen ugrep ("exceeds complexity limits"). Una regla en prosa no alcanzó: esto lo hace mecánico.

Bloquea: Read de un credentials.md, y Bash que muestre uno con cat/sed/grep/head/tail/awk/less/more/bat
salvo que el comando pase por `access.py` (redact/find/…) o solo liste nombres (grep -l/-L/-c/-q, ls,
test, wc). Escribir o editar el archivo no se bloquea. Desactivar: SECRET_GUARD=off.

Auditoría 2026-12-09 (run-6): los 5 transcripts con secretos de los últimos 2 días NO salieron de un
credentials.md sino de `cat Business/SoftControl/Agent.md` y de un `grep` sobre `Business/INFRA.md`: esos
archivos también tienen contraseñas (access.py los usa como fuente). Por eso también se bloquea mostrar o
leer cualquier archivo de Business/ o scripts/local/ que contenga un secreto conocido (access.all_secrets).
Ante cualquier error sale 0 sin output (nunca rompe la sesión).
"""
import json
import glob
import os
import re
import shlex
import sys

MSG = ("credentials.md no se lee en crudo (los secretos quedan en el transcript). Usá "
       "`python3 scripts/access.py find <ip|cliente|servicio>` para ver accesos sin secretos, "
       "`access.py exec|get|put <query> -- …` para usarlos, `access.py pwfile <query>` si una herramienta pide "
       "archivo de contraseña, o `… | python3 scripts/access.py redact` para leer el resto del archivo.")
DISPLAY = re.compile(r"(^|[\s|;&(])(cat|sed|grep|egrep|rg|ugrep|head|tail|awk|less|more|bat|nl|cut)\b")
MSG_FILE = ("{f} contiene un secreto conocido (no solo credentials.md tiene contraseñas): leerlo en crudo lo deja "
            "en el transcript. Leelo con `cat {f} | python3 scripts/access.py redact` (o `sed -n A,Bp … | … redact`); "
            "para usar el acceso: `python3 scripts/access.py find|exec …`.")
SENSITIVE = ("/Business/", "/scripts/local/")
SAFE = re.compile(r"access\.py|(^|\s)(grep|rg|ugrep)\s+(-\w*[lLcq]\w*\s)|(^|[\s;&|])(ls|test|wc|stat)\b")


def reads_creds(part):
    """¿El tramo recibe un credentials.md como archivo? En grep/rg/sed/awk el primer argumento no-opción
    es el patrón o el script (buscar el texto "credentials.md" en docs no es leer el archivo)."""
    return any(x.endswith("credentials.md") for x in file_args(part))


def file_args(part):
    """Argumentos de archivo de un tramo que muestra contenido (cat/sed/grep/…)."""
    try:
        toks = shlex.split(part)
    except ValueError:
        toks = part.split()
    while toks and not DISPLAY.search(" " + toks[0]):
        toks = toks[1:]
    if not toks:
        return []
    cmd, args = os.path.basename(toks[0]), toks[1:]
    if cmd in ("grep", "egrep", "rg", "ugrep", "sed", "awk"):
        rest, pattern_taken = [], any(x in ("-e", "-f", "--regexp") for x in args)
        for x in args:
            if x.startswith("-"):
                continue
            if not pattern_taken:
                pattern_taken = True
                continue
            rest.append(x)
        args = rest
    return [x for x in args if not x.startswith("-")]


_SECRETS = None


def secrets():
    global _SECRETS
    if _SECRETS is None:
        try:
            import access
            _SECRETS = access.all_secrets()
        except Exception:
            _SECRETS = []
    return _SECRETS


def has_secret(path):
    """¿Archivo de Business/ o scripts/local/ (no credentials.md: ese se bloquea siempre) con un secreto?"""
    ap = os.path.abspath(path)
    if not any(d in ap + ("/" if os.path.isdir(ap) else "") for d in SENSITIVE) or not os.path.isfile(ap):
        return False
    try:
        if os.path.getsize(ap) > 2_000_000:
            return False
        with open(ap, errors="replace") as fh:
            body = fh.read()
    except OSError:
        return False
    return any(x in body for x in secrets())


def split_pipes(seg):
    """Parte en `|` fuera de comillas (`grep -E 'a|b' f` es un solo tramo)."""
    parts, cur, q = [], "", None
    for ch in seg:
        if q:
            q = None if ch == q else q
        elif ch in "'\"":
            q = ch
        elif ch == "|":
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    return parts + [cur]


def resolve(arg, cwd):
    arg = os.path.expanduser(arg)
    return arg if os.path.isabs(arg) else os.path.join(cwd, arg)


def live_root():
    try:
        from live_ws import live_ws
        return live_ws()
    except Exception:
        return None


def risky(arg, cwd):
    """Relativo al cwd, o al workspace vivo (los worktrees de corrida leen Business/ de ahí)."""
    def matches(path):
        # Un comando como `head Business/Cliente/*.md` expande el glob en Bash.
        # Evaluar el patrón literal dejaba pasar Agent.md con contraseñas.
        return any(has_secret(p) for p in (glob.glob(path) if glob.has_magic(path) else [path]))

    if matches(resolve(arg, cwd)):
        return True
    root = None if os.path.isabs(arg) else live_root()
    return bool(root) and matches(os.path.join(root, arg))


def verdict(tool, inp, cwd=None):
    """→ motivo del bloqueo (str no vacío) o "" si se permite."""
    cwd = cwd or os.getcwd()
    if tool == "Read":
        p = str(inp.get("file_path", ""))
        if os.path.basename(p) == "credentials.md":
            return MSG
        return MSG_FILE.format(f=p) if risky(p, cwd) else ""
    if tool == "Bash":
        cmd = str(inp.get("command", ""))
        sensitive = "credentials.md" in cmd or any(d.strip("/") in cmd for d in SENSITIVE)
        if not sensitive:
            return ""
        for seg in re.split(r"&&|\|\||;|\n", cmd):
            st = seg.strip()
            if st.startswith("cd "):
                try:
                    cwd = resolve(shlex.split(st)[1], cwd)
                except (ValueError, IndexError):
                    pass
                continue
            if SAFE.search(seg):
                continue  # el pipeline completo pasa por access.py, o solo lista nombres
            for part in split_pipes(seg):
                if not DISPLAY.search(part):
                    continue
                for f in file_args(part):
                    if f.endswith("credentials.md"):
                        return MSG
                    if risky(f, cwd):
                        return MSG_FILE.format(f=f)
    return ""


def main():
    if os.environ.get("SECRET_GUARD") == "off":
        return
    try:
        ev = json.load(sys.stdin)
        why = verdict(ev.get("tool_name"), ev.get("tool_input") or {}, ev.get("cwd"))
        if why:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": why}}, ensure_ascii=False))
    except Exception:
        return


if __name__ == "__main__":
    main()
