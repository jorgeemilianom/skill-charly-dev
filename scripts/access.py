#!/usr/bin/env python3
"""Resolver de accesos: encuentra cómo entrar a un host/cliente y lo usa SIN mostrar el secreto.

Por qué existe (sesiones 2026-12-03/05):
- run-1 proactiva: un `sed` de enmascarado no matcheó (la contraseña está en la línea siguiente al
  `ssh user@host`, sin etiqueta) y la contraseña de una VPS de prod quedó en el transcript.
- run-2 proactiva dijo "falta la contraseña SSH del dev"; run-4 la encontró en credentials.md. La regla
  en prosa "agotar las fuentes antes de decir que no hay acceso" (SESSION-2026-12-04-r1) ya existía.
- Tres sesiones distintas reconstruyeron a mano cómo entrar al n8n; dos concluyeron "no tengo acceso".
- Filtros de enmascarado hechos a mano rompían ugrep ("exceeds complexity limits").

Fuentes: Business/**/credentials.md, Business/INFRA.md, Business/**/Agent.md, ~/.ssh/config,
~/.ssh/<clave> y memory/infra/keys/. Formatos reconocidos: `ssh [-i key] [-p N] user@host` con la
contraseña en la línea siguiente (con o sin etiqueta "Contraseña:"), y bloques `IP:/Usuario:/Contraseña:`.

Subcomandos (ninguno imprime secretos):
  find <texto>            candidatos: cliente, archivo:línea, user@host:port, tipo de auth, largo del secreto
  exec <texto> -- <cmd>   corre el comando remoto (password vía paramiko, clave vía ssh -i)
  get|put <texto> <src> <dst>
  pwfile <texto> [--dir D]  escribe el secreto en un archivo 0600 y solo imprime su ruta (para ssh-pw)
  redact                  stdin → stdout reemplazando todo secreto conocido por «secreto»
  scan <archivos...>      cuenta apariciones de secretos conocidos (detector de fugas en transcripts)
<texto> matchea cliente, host/IP, usuario o el título de la sección (sin acentos ni mayúsculas); con
varios candidatos, `exec` exige afinar o usar el id `cliente#n` que muestra `find`.
"""
import argparse
import glob
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from live_ws import live_ws  # noqa: E402

WS = live_ws()
SSH_RX = re.compile(r"\bssh\s+(?P<opts>(?:-[a-zA-Z]\s*(?:\"[^\"]*\"|'[^']*'|\S+)\s+)*)"
                    r"(?P<user>[\w.$-]+)@(?P<host>[\w.-]+\w)(?:\s+-p\s*(?P<port2>\d+))?")
LABEL_PW = re.compile(r"^\s*[-*]?\s*(?:contrase[ñn]a|password|passwd|pass|clave|pw)\s*[:=]\s*`?(?P<v>[^\s`]+)`?\s*$", re.I)
LABEL_USER = re.compile(r"^\s*[-*]?\s*(?:usuario|user|username|login)\s*[:=]\s*`?(?P<v>[\w.@$-]+)`?\s*$", re.I)
LABEL_HOST = re.compile(r"^\s*[-*]?\s*(?:ip|host|servidor|server)\s*[:=]\s*`?(?:\w+://)?(?P<v>[\w.-]+\w)(?::(?P<p>\d+))?`?", re.I)
LABEL_PORT = re.compile(r"^\s*[-*]?\s*(?:puerto|port)\s*[:=]\s*`?(?P<v>\d+)", re.I)
# secretos etiquetados en cualquier parte (solo para redact/scan, no para conectar)
LABEL_ANY = re.compile(r"(?:contrase[ñn]a|password|passwd|clave|token|api[ _-]?key|secret|pass)\s*[:=]\s*`?(?P<v>[^\s`]{6,})", re.I)
HEADER = re.compile(r"^\s*#{1,6}\s+(.*)$")


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9.@]+", " ", s.lower()).strip()


def looks_secret(v):
    """Filtro para secretos etiquetados sueltos: descarta palabras ('required'), placeholders y nombres
    de variables, que darían cientos de falsos positivos en redact/scan."""
    if re.match(r"^(\$|<|\{|%|https?://)|^[A-Z][A-Z0-9_]+$|^\*+$", v):
        return False
    return (len(v) >= 6 and bool(re.search(r"[\d\W_]", v)) and bool(re.search(r"[A-Za-z]", v))) or len(v) >= 20


def bare_secret(line):
    """Línea suelta que parece contraseña: un solo token, sin URL ni forma de user@host/comando."""
    t = line.strip().strip("`")
    if not t or " " in t or len(t) < 6 or len(t) > 128:
        return None
    if re.match(r"^(https?://|ssh\b|#|[-*>|]|\d{1,3}(\.\d{1,3}){3}(:\d+)?$)", t):
        return None
    if re.match(r"^[\w.-]+@[\w.-]+\.\w+$", t) or re.match(r"^[\w.-]+\.(com|net|org|ar|do|cloud|io|md|sh|py|pem)$", t, re.I):
        return None
    if t.endswith(":"):
        return None
    return t


def sources():
    biz = os.path.join(WS, "Business")
    files = sorted(set(glob.glob(os.path.join(biz, "**", "credentials.md"), recursive=True)
                       + glob.glob(os.path.join(biz, "INFRA.md"))
                       + glob.glob(os.path.join(biz, "**", "Agent.md"), recursive=True)))
    return [f for f in files if "/remote/" not in f]


def client_of(path):
    rel = os.path.relpath(path, os.path.join(WS, "Business"))
    return rel.split(os.sep)[0] if os.sep in rel else "(general)"


def parse_file(path):
    """→ (entradas de acceso, secretos sueltos para redact)."""
    try:
        with open(path, errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return [], set()
    entries, secrets, section = [], set(), ""
    client = client_of(path)
    for i, line in enumerate(lines):
        h = HEADER.match(line)
        if h:
            section = h.group(1).strip()
        for m in LABEL_ANY.finditer(line):
            for v in (m.group("v"), m.group("v").rstrip(".,;)")):
                if looks_secret(v):
                    secrets.add(v)
        m = SSH_RX.search(line)
        if m:
            opts = m.group("opts") or ""
            key = re.search(r"-i\s*[\"']?([^\"'\s]+)", opts)
            port = re.search(r"-p\s*(\d+)", opts)
            e = {"client": client, "file": path, "line": i + 1, "section": section, "user": m.group("user"),
                 "host": m.group("host"), "port": int(port.group(1) if port else (m.group("port2") or 22)),
                 "port_explicit": bool(port or m.group("port2")),
                 "key": key.group(1) if key else None, "secret": None}
            for j in range(i + 1, min(i + 4, len(lines))):
                nxt = lines[j]
                if not nxt.strip():
                    continue
                if SSH_RX.search(nxt) or HEADER.match(nxt):
                    break
                lp = LABEL_PW.match(nxt)
                if lp:
                    e["secret"] = lp.group("v").strip("`")
                    break
                b = bare_secret(nxt)
                if b:
                    e["secret"] = b
                    break
            if e["secret"]:
                secrets.add(e["secret"])
            entries.append(e)
            continue
        hm = LABEL_HOST.match(line)
        if hm and re.search(r"\d|\.", hm.group("v")):
            e = {"client": client, "file": path, "line": i + 1, "section": section, "user": None,
                 "host": hm.group("v"), "port": int(hm.group("p") or 22), "port_explicit": bool(hm.group("p")),
                 "key": None, "secret": None}
            start = max(0, i - 3)
            for j in range(i - 1, start - 1, -1):  # no mirar más arriba del título de la sección
                if HEADER.match(lines[j]) or SSH_RX.search(lines[j]):
                    start = j + 1
                    break
            for j in range(start, min(i + 5, len(lines))):
                if j == i:
                    continue
                if j > i and (HEADER.match(lines[j]) or SSH_RX.search(lines[j]) or LABEL_HOST.match(lines[j])):
                    break
                if (u := LABEL_USER.match(lines[j])) and not e["user"]:
                    e["user"] = u.group("v")
                if (p := LABEL_PW.match(lines[j])) and not e["secret"]:
                    e["secret"] = p.group("v").strip("`")
                if (pt := LABEL_PORT.match(lines[j])):
                    e["port"], e["port_explicit"] = int(pt.group("v")), True
            if e["user"] or e["secret"]:
                if e["secret"]:
                    secrets.add(e["secret"])
                entries.append(e)
    return entries, {s for s in secrets if len(s) >= 6}


def ssh_config_entries():
    out, cur = [], None
    cfg = os.path.expanduser("~/.ssh/config")
    if os.path.isfile(cfg):
        for line in open(cfg, errors="replace"):
            k, _, v = line.strip().partition(" ")
            k = k.lower()
            if k == "host":
                cur = {"client": "(ssh config)", "file": cfg, "line": 0, "section": v.strip(), "user": None,
                       "host": v.strip(), "port": 22, "key": None, "secret": None, "alias": v.strip()}
                out.append(cur)
            elif cur and k == "hostname":
                cur["host"] = v.strip()
            elif cur and k == "user":
                cur["user"] = v.strip()
            elif cur and k == "port":
                cur["port"], cur["port_explicit"] = int(v.strip()), True
            elif cur and k == "identityfile":
                cur["key"] = os.path.expanduser(v.strip())
    return out


def merge(entries):
    """Une las menciones del mismo user@host repartidas entre credentials.md, Agent.md e INFRA.md:
    el secreto de una, la clave de otra y el puerto explícito (p. ej. 2222 solo en Agent.md)."""
    out, by = [], {}
    for e in entries:
        k = ((e["user"] or "").lower(), e["host"].lower())
        if k not in by:
            e["also"] = []
            by[k] = e
            out.append(e)
            continue
        b = by[k]
        b["also"].append(f"{os.path.relpath(e['file'], WS) if e['file'].startswith(WS) else e['file']}:{e['line']}")
        b["secret"] = b["secret"] or e["secret"]
        b["key"] = b["key"] or e["key"]
        if e.get("port_explicit") and not b.get("port_explicit"):
            b["port"], b["port_explicit"] = e["port"], True
        if b["client"] == "(general)" and e["client"] != "(general)":
            b["client"] = e["client"]
    return out


def load():
    entries, secrets = [], set()
    for f in sources():
        e, s = parse_file(f)
        entries += e
        secrets |= s
    # primero los credentials.md (fuente del secreto), después Agent.md/INFRA.md
    entries.sort(key=lambda e: (not e["file"].endswith("credentials.md"), e["file"], e["line"]))
    entries = merge(entries + ssh_config_entries())
    counter = {}
    for e in entries:
        counter[e["client"]] = counter.get(e["client"], 0) + 1
        e["id"] = f"{e['client']}#{counter[e['client']]}"
    return entries, secrets


def matches(e, q):
    if q == e["id"]:
        return True
    qn = norm(q)
    hay = norm(" ".join(str(x) for x in (e["client"], e["host"], e["user"], e["section"], e.get("alias")) if x))
    return all(tok in hay for tok in qn.split())


def key_candidates(e):
    """Claves locales que podrían servir para un host sin secreto ni -i (por nombre de cliente/host)."""
    names = {norm(e["client"]).replace(" ", ""), norm(e["host"]).split(".")[0]}
    found = []
    for d in (os.path.expanduser("~/.ssh"), os.path.join(WS, "memory", "infra", "keys")):
        for p in glob.glob(os.path.join(d, "*")):
            b = os.path.basename(p).lower()
            if b.endswith((".pub", "known_hosts", "known_hosts.old", "config")) or not os.path.isfile(p):
                continue
            if any(n and len(n) > 3 and n in b.replace("-", "").replace("_", "") for n in names):
                found.append(p)
    return found


def describe(e):
    auth = ("password(%d)" % len(e["secret"])) if e["secret"] else (f"key {e['key']}" if e["key"] else "sin secreto")
    rel = os.path.relpath(e["file"], WS) if e["file"].startswith(WS) else e["file"]
    s = f"{e['id']:<22} {(e['user'] or '?')}@{e['host']}:{e['port']}  {auth}  ← {rel}:{e['line']}"
    if e["section"]:
        s += f"  [{e['section'][:40]}]"
    if e.get("also"):
        s += f"  (+{len(e['also'])} menciones)"
    if not e["secret"] and not e["key"]:
        kc = key_candidates(e)
        if kc:
            s += "  claves posibles: " + ", ".join(kc)
    return s


def pick(q, entries):
    c = [e for e in entries if matches(e, q)]
    usable = [e for e in c if e["secret"] or e["key"]]
    if len(usable) == 1:
        return usable[0]
    if not c:
        sys.exit(f"access: nada matchea «{q}». Probá `access.py find <ip|dominio|cliente>`; si no aparece, "
                 "buscar en scripts/local/MANIFEST.json y transcripts previos antes de decir que no hay acceso.")
    sys.exit("access: varios candidatos, afiná o usá el id:\n" + "\n".join("  " + describe(e) for e in c))


def write_pw(secret, d=None):
    d = d or tempfile.gettempdir()
    fd, p = tempfile.mkstemp(prefix=".acc-", dir=d)
    os.write(fd, secret.encode())
    os.close(fd)
    os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)
    return p


def run_password(e, action, args):
    try:
        import paramiko  # noqa: F401
    except ImportError:
        if os.environ.get("ACCESS_NO_UV") or not shutil_which("uv"):
            sys.exit("access: falta paramiko (pip install paramiko o instalar uv)")
        os.environ["ACCESS_NO_UV"] = "1"
        os.execvp("uv", ["uv", "run", "-q", "--with", "paramiko", "python3", os.path.abspath(__file__)] + sys.argv[1:])
    import paramiko
    last = None
    for pw in dict.fromkeys([e["secret"], e["secret"].rstrip(".")]):  # "Contraseña: X." ambiguo
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            c.connect(e["host"], port=e["port"], username=e["user"], password=pw, timeout=20,
                      allow_agent=False, look_for_keys=False)
        except paramiko.AuthenticationException as ex:
            last = ex
            continue
        try:
            if action == "exec":
                _, out, err = c.exec_command(" ".join(args), timeout=600)
                for chunk in iter(lambda: out.read(65536), b""):
                    sys.stdout.write(redact_text(chunk.decode(errors="replace")))
                sys.stderr.write(redact_text(err.read().decode(errors="replace")))
                return out.channel.recv_exit_status()
            sftp = c.open_sftp()
            (sftp.get if action == "get" else sftp.put)(args[0], args[1])
            return 0
        finally:
            c.close()
    sys.exit(f"access: autenticación rechazada para {e['user']}@{e['host']} ({type(last).__name__})")


def run_key(e, action, args):
    base = ["-i", os.path.expanduser(e["key"]), "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    target = f"{e['user']}@{e['host']}" if e["user"] else e["host"]
    if action == "exec":
        cmd = ["ssh"] + base + ["-p", str(e["port"]), target, " ".join(args)]
    else:
        src, dst = (f"{target}:{args[0]}", args[1]) if action == "get" else (args[0], f"{target}:{args[1]}")
        cmd = ["scp"] + base + ["-P", str(e["port"]), src, dst]
    return subprocess.call(cmd)


def shutil_which(x):
    from shutil import which
    return which(x)


_SECRETS = None


def all_secrets():
    global _SECRETS
    if _SECRETS is None:
        _SECRETS = sorted(load()[1], key=len, reverse=True)
    return _SECRETS


def redact_text(t):
    for s in all_secrets():
        if s in t:
            t = t.replace(s, "«secreto»")
    return t


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("find").add_argument("query", nargs="*")
    for a in ("exec", "get", "put"):
        p = sp.add_parser(a)
        p.add_argument("query")
        p.add_argument("rest", nargs=argparse.REMAINDER)
    p = sp.add_parser("pwfile")
    p.add_argument("query")
    p.add_argument("--dir")
    sp.add_parser("redact")
    sp.add_parser("scan").add_argument("files", nargs="+")
    a = ap.parse_args()

    if a.cmd == "redact":
        for line in sys.stdin:
            sys.stdout.write(redact_text(line))
        return 0
    if a.cmd == "scan":
        secrets = all_secrets()
        total = 0
        for f in a.files:
            try:
                with open(f, errors="replace") as fh:
                    body = fh.read()
            except OSError:
                continue
            n = sum(body.count(s) for s in secrets)
            if n:
                total += n
                print(f"{n}\t{f}")
        return 1 if total else 0
    entries, _ = load()
    if a.cmd == "find":
        q = " ".join(a.query)
        c = [e for e in entries if matches(e, q)] if q else entries
        if not c:
            print(f"Nada matchea «{q}» en {len(sources())} archivos de Business/ ni ~/.ssh/config.")
            return 1
        print("\n".join(describe(e) for e in c))
        return 0
    e = pick(a.query, entries)
    if a.cmd == "pwfile":
        if not e["secret"]:
            sys.exit(f"access: {e['id']} usa clave ({e['key']}), no password")
        print(write_pw(e["secret"], a.dir))
        return 0
    rest = a.rest[1:] if a.rest[:1] == ["--"] else a.rest
    if a.cmd in ("get", "put") and len(rest) != 2:
        sys.exit(f"uso: access.py {a.cmd} <query> <origen> <destino>")
    if a.cmd == "exec" and not rest:
        sys.exit("uso: access.py exec <query> -- <comando>")
    if a.cmd == "exec" and len(rest) == 1:
        rest = [rest[0]]
    elif a.cmd == "exec":
        rest = [" ".join(shlex.quote(x) for x in rest)]
    return run_password(e, a.cmd, rest) if e["secret"] else run_key(e, a.cmd, rest)


if __name__ == "__main__":
    sys.exit(main() or 0)
