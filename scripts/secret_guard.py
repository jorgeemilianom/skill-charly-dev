#!/usr/bin/env python3
"""Claude Code hook (PreToolUse Read|Bash): no volcar credentials.md al contexto.

Evidencia (auditoría 2026-12-05): secretos de Business/ visibles en 6 transcripts de 2 días. Salen por
`cat`/`sed -n`/`grep -A` de credentials.md, o por un `sed` de enmascarado que no matchea (la contraseña
va en la línea siguiente a `ssh user@host`, sin etiqueta). Los regex de enmascarado hechos a mano además
rompen ugrep ("exceeds complexity limits"). Una regla en prosa no alcanzó: esto lo hace mecánico.

Bloquea: Read de un credentials.md, y Bash que muestre uno con cat/sed/grep/head/tail/awk/less/more/bat
salvo que el comando pase por `access.py` (redact/find/…) o solo liste nombres (grep -l/-L/-c/-q, ls,
test, wc). Escribir o editar el archivo no se bloquea. Desactivar: SECRET_GUARD=off.
Ante cualquier error sale 0 sin output (nunca rompe la sesión).
"""
import json
import os
import re
import shlex
import sys

MSG = ("credentials.md no se lee en crudo (los secretos quedan en el transcript). Usá "
       "`python3 scripts/access.py find <ip|cliente|servicio>` para ver accesos sin secretos, "
       "`access.py exec|get|put <query> -- …` para usarlos, `access.py pwfile <query>` si una herramienta pide "
       "archivo de contraseña, o `… | python3 scripts/access.py redact` para leer el resto del archivo.")
DISPLAY = re.compile(r"(^|[\s|;&(])(cat|sed|grep|egrep|rg|ugrep|head|tail|awk|less|more|bat|nl|cut)\b")
SAFE = re.compile(r"access\.py|(^|\s)(grep|rg|ugrep)\s+(-\w*[lLcq]\w*\s)|(^|[\s;&|])(ls|test|wc|stat)\b")


def reads_creds(part):
    """¿El tramo recibe un credentials.md como archivo? En grep/rg/sed/awk el primer argumento no-opción
    es el patrón o el script (buscar el texto "credentials.md" en docs no es leer el archivo)."""
    try:
        toks = shlex.split(part)
    except ValueError:
        toks = part.split()
    while toks and not DISPLAY.search(" " + toks[0]):
        toks = toks[1:]
    if not toks:
        return False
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
    return any(x.endswith("credentials.md") for x in args)


def verdict(tool, inp):
    if tool == "Read":
        p = str(inp.get("file_path", ""))
        return os.path.basename(p) == "credentials.md"
    if tool == "Bash":
        cmd = str(inp.get("command", ""))
        if "credentials.md" not in cmd:
            return False
        for seg in re.split(r"&&|\|\||;|\n", cmd):
            if "credentials.md" not in seg or SAFE.search(seg):
                continue  # el pipeline completo pasa por access.py, o solo lista nombres
            for part in seg.split("|"):
                if DISPLAY.search(part) and reads_creds(part):
                    return True
    return False


def main():
    if os.environ.get("SECRET_GUARD") == "off":
        return
    try:
        ev = json.load(sys.stdin)
        if verdict(ev.get("tool_name"), ev.get("tool_input") or {}):
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": MSG}}, ensure_ascii=False))
    except Exception:
        return


if __name__ == "__main__":
    main()
