#!/usr/bin/env python3
"""Limpieza de worktrees viejos del harness (MSOF-814).

Recorre `worktrees/` del workspace vivo (delegaciones, orquestaciones y worktrees de tickets) y
borra solo los que no pueden perder trabajo:

* sin actividad hace más de --days días (default 7: commit de HEAD, index, HEAD y reflog del worktree);
* árbol limpio: sin cambios ni archivos sin trackear (las delegaciones cuentan como limpias si sus
  cambios son exactamente el diff.patch guardado en memory/delegations/<id>/);
* archivos ignorados solo regenerables (node_modules, vendor, dist, caches…); un .env u otro
  ignorado desconocido lo deja en la lista;
* rama sin commits propios (alcanzables desde otra rama o remoto) o con PR mergeado en GitHub;
* no bloqueado (`git worktree lock`) y sin procesos con cwd adentro.

Los demás se listan con el motivo y no se tocan. La rama local se borra solo si no tiene commits
propios; con PR mergeado (squash) se conserva. Por defecto es dry-run: `--apply` para borrar.

  worktree_gc.py                 # lista candidatos y conservados, con tamaño
  worktree_gc.py --apply         # borra los candidatos
  worktree_gc.py --days 14 --no-gh --root /otra/carpeta/worktrees
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from live_ws import live_ws  # noqa: E402

WS = live_ws()
DEFAULT_ROOT = os.environ.get("DELEGATE_WORKTREES_DIR") or os.path.join(WS, "worktrees")
DELEGATIONS = os.environ.get("DELEGATE_LOGS_DIR") or os.path.join(WS, "memory", "delegations")

# Ignorados que se regeneran con un install/build: borrarlos no pierde trabajo.
REGENERABLE_DIRS = {
    "node_modules", "vendor", "dist", "build", ".vite", ".next", ".nuxt", ".cache", "coverage",
    "__pycache__", ".pytest_cache", ".phpunit.cache", ".mypy_cache", ".ruff_cache", ".turbo",
    ".parcel-cache", ".angular", ".svelte-kit", ".astro", "logs", "Logs",
}
# Caches de paquetes/compilación: aunque aparezcan como cambios (una delegación les hizo `git add -N`) no son
# trabajo. Subconjunto estricto: build/dist/vendor pueden estar trackeados con fuentes reales.
CACHE_DIRS = {"node_modules", ".npm-cache", ".npm", ".cache", ".vite", "__pycache__", ".pytest_cache"}
REGENERABLE_DIRS |= CACHE_DIRS
REGENERABLE_PATHS = ("var/cache/", "var/log/", "var/logs/", "storage/framework/", "storage/logs/", "public/build/")
REGENERABLE_FILES = re.compile(r"(\.pyc|\.log|\.phpunit\.result\.cache|\.DS_Store|\.eslintcache|\.tsbuildinfo"
                               r"|package-lock\.json|hook\.cache\.json)$")


def git(path, *args, timeout=60):
    return subprocess.run(["git", "--no-optional-locks", "-C", path, *args],
                          capture_output=True, text=True, timeout=timeout)


def regenerable(rel):
    if rel.startswith('"'):  # git entrecomilla rutas con caracteres raros: no arriesgar
        return False
    if any(p in REGENERABLE_DIRS for p in rel.strip("/").split("/")):
        return True
    if any(("/" + p) in ("/" + rel.rstrip("/") + "/") for p in REGENERABLE_PATHS):
        return True
    return bool(REGENERABLE_FILES.search(rel.rstrip("/")))


def same_as_main(path, repo, rel):
    """Un ignorado (típico: .env) copiado del checkout principal y sin cambios no es trabajo propio."""
    if not repo or rel.endswith("/"):
        return False
    a, b = os.path.join(path, rel), os.path.join(repo, rel)
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def status_entries(path, repo=None):
    """(cambios, ignorados no regenerables) según git status --porcelain --ignored."""
    r = git(path, "status", "--porcelain", "--ignored", "--untracked-files=normal")
    if r.returncode != 0:
        return None, None
    changes, blockers = [], []
    for line in r.stdout.splitlines():
        code, rel = line[:2], line[3:]
        if code == "!!":
            if not regenerable(rel) and not same_as_main(path, repo, rel):
                blockers.append(rel)
        elif not any(p in CACHE_DIRS for p in rel.split(" -> ")[-1].strip("/").split("/")):
            changes.append(line)
    return changes, blockers


def last_activity(path, gitdir):
    stamps = []
    for name in ("HEAD", "index", "logs/HEAD", "ORIG_HEAD", "FETCH_HEAD"):
        p = os.path.join(gitdir, name)
        if os.path.exists(p):
            stamps.append(os.path.getmtime(p))
    ct = git(path, "log", "-1", "--format=%ct").stdout.strip()
    if ct.isdigit():
        stamps.append(int(ct))
    return max(stamps) if stamps else os.path.getmtime(path)


def delegation_meta(name):
    if not name.startswith("delegate-"):
        return None
    p = os.path.join(DELEGATIONS, name[len("delegate-"):], "meta.json")
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def delegation_preserved(path, meta):
    """True si los cambios sin commitear del worktree son exactamente los del diff.patch guardado."""
    patch_path = os.path.join(DELEGATIONS, meta["id"], "diff.patch")
    try:
        with open(patch_path, errors="replace") as f:
            patch = f.read()
    except OSError:
        return False
    if not patch.strip():
        return False
    # Leer el diff con tope: un worktree con miles de archivos intent-to-add (caches) no debe cargarse entero.
    limit = len(patch.encode()) + 1
    proc = subprocess.Popen(["git", "--no-optional-locks", "-C", path, "diff", "HEAD"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    diff = proc.stdout.read(limit)
    proc.kill()
    proc.wait()
    if len(diff) >= limit or not patch.encode().startswith(diff):
        return False
    untracked = [u for u in git(path, "ls-files", "--others", "--exclude-standard").stdout.splitlines() if u]
    for u in untracked:
        try:
            with open(os.path.join(path, u), errors="replace") as f:
                content = f.read()
        except OSError:
            return False
        if f"\n=== archivo nuevo: {u}\n{content}" not in patch:
            return False
    return True


def own_commits(path, branch):
    args = ["rev-list", "--count", "HEAD", "--not"]
    if branch:
        args.append(f"--exclude={branch}")  # con --branches el patrón va sin refs/heads/
    args += ["--branches", "--remotes", "--tags"]
    r = git(path, *args)
    return int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None


LONG_LIVED = re.compile(r"^(main|master|develop|dev|staging|production|release/.*|hotfix/.*)$")


def pr_merged(path, branch):
    """PR mergeado cuyo head es exactamente el HEAD local (un commit posterior al merge es trabajo nuevo).
    Nunca para ramas largas: develop tiene PRs mergeados a master y aun así puede tener commits sin pushear."""
    if not branch or LONG_LIVED.match(branch) or not shutil.which("gh"):
        return False
    head = git(path, "rev-parse", "HEAD").stdout.strip()
    try:
        r = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "merged", "--json", "headRefOid",
                            "--limit", "20"], cwd=path, capture_output=True, text=True, timeout=30)
        prs = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return bool(head) and any(pr.get("headRefOid") == head for pr in prs)


def busy_paths():
    """cwd de procesos visibles (los de otros usuarios pueden no ser legibles: best effort)."""
    out = set()
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if pid.isdigit():
            try:
                out.add(os.readlink(f"/proc/{pid}/cwd"))
            except OSError:
                pass
    return out


def referenced_text():
    """Texto de crontabs y montajes de contenedores docker: un worktree nombrado ahí está en uso."""
    chunks = []
    try:
        chunks.append(subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    for d in ("/etc/cron.d",):
        for name in (os.listdir(d) if os.path.isdir(d) else []):
            try:
                with open(os.path.join(d, name), errors="replace") as f:
                    chunks.append(f.read())
            except OSError:
                pass
    if shutil.which("docker"):
        try:
            ids = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True, timeout=30).stdout.split()
            if ids:
                chunks.append(subprocess.run(["docker", "inspect", "--format", "{{range .Mounts}}{{.Source}}\n{{end}}", *ids],
                                             capture_output=True, text=True, timeout=60).stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    return "\n".join(chunks)


def referenced(path, text):
    real = os.path.realpath(path)
    return any(re.search(re.escape(p) + r"(?:/|\s|$|['\"])", text) for p in {path.rstrip("/"), real})


def in_use(path, cwds):
    real = os.path.realpath(path)
    return any(c == real or c.startswith(real + "/") for c in cwds)


def du(path):
    r = subprocess.run(["du", "-sxk", path], capture_output=True, text=True)
    try:
        return int(r.stdout.split()[0]) * 1024
    except (IndexError, ValueError):
        return 0


def human(n):
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.1f}{unit}" if unit == "G" else f"{n:.0f}{unit}"
        n /= 1024


def assess(path, days, use_gh, cwds, now=None, refs=""):
    """Devuelve dict con decision ('remove'|'keep'), motivo, repo y rama."""
    now = now or time.time()
    info = {"path": path, "name": os.path.basename(path), "decision": "keep", "reason": "",
            "repo": None, "branch": None, "delete_branch": False}
    top = git(path, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or os.path.realpath(top.stdout.strip()) != os.path.realpath(path):
        info["reason"] = "no es un worktree git (revisar a mano)"
        return info
    gitdir = git(path, "rev-parse", "--path-format=absolute", "--git-dir").stdout.strip()
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    if os.path.realpath(gitdir) == os.path.realpath(common):
        info["reason"] = "es un checkout principal, no un worktree"
        return info
    info["repo"] = os.path.dirname(common) if common.endswith("/.git") else common
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() or None
    info["branch"] = branch
    if os.path.exists(os.path.join(gitdir, "locked")):
        info["reason"] = "bloqueado (git worktree lock)"
        return info
    idle_days = (now - last_activity(path, gitdir)) / 86400
    info["idle_days"] = round(idle_days, 1)
    if idle_days < days:
        info["reason"] = f"activo hace {idle_days:.1f} días"
        return info
    if in_use(path, cwds):
        info["reason"] = "hay un proceso con cwd adentro"
        return info
    if referenced(path, refs):
        info["reason"] = "lo usa un cron o un contenedor docker"
        return info
    changes, blockers = status_entries(path, info["repo"])
    if changes is None:
        info["reason"] = "git status falló"
        return info
    if changes:
        meta = delegation_meta(info["name"])
        if not (meta and delegation_preserved(path, meta)):
            info["reason"] = f"{len(changes)} cambio(s) sin commitear"
            return info
    if blockers:
        info["reason"] = "ignorados no regenerables: " + ", ".join(blockers[:4]) + (" …" if len(blockers) > 4 else "")
        return info
    own = own_commits(path, branch)
    if own is None:
        info["reason"] = "no se pudo calcular commits propios"
        return info
    if own == 0:
        info.update(decision="remove", reason="sin commits propios" + (" (cambios guardados en diff.patch)" if changes else ""),
                    delete_branch=bool(branch) and not LONG_LIVED.match(branch))
        return info
    if use_gh and pr_merged(path, branch):
        info.update(decision="remove", reason=f"PR de {branch} mergeado; rama local conservada")
        return info
    info["reason"] = f"{own} commit(s) sin integrar en {branch or 'HEAD detached'}"
    return info


def remove(info):
    r = subprocess.run(["git", "-C", info["repo"], "worktree", "remove", "--force", info["path"]],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return False, r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "git worktree remove falló"
    if info["delete_branch"]:
        subprocess.run(["git", "-C", info["repo"], "branch", "-D", info["branch"]], capture_output=True, text=True)
    return True, "borrado" + (f" + rama {info['branch']}" if info["delete_branch"] else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", action="append", help=f"carpeta de worktrees (repetible; default {DEFAULT_ROOT})")
    ap.add_argument("--days", type=float, default=7, help="días sin actividad para considerarlo viejo (default 7)")
    ap.add_argument("--apply", action="store_true", help="borrar los candidatos (sin esto, solo lista)")
    ap.add_argument("--no-gh", action="store_true", help="no consultar GitHub por PRs mergeados")
    ap.add_argument("--no-size", action="store_true", help="no calcular tamaños (más rápido)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    roots = a.root or [DEFAULT_ROOT]
    cwds = busy_paths()
    refs = referenced_text()
    results = []
    repos = set()
    for root in roots:
        if not os.path.isdir(root):
            print(f"no existe {root}", file=sys.stderr)
            continue
        for name in sorted(os.listdir(root)):
            path = os.path.join(root, name)
            if not os.path.isdir(path) or os.path.islink(path):
                continue
            info = assess(path, a.days, not a.no_gh, cwds, refs=refs)
            if info["decision"] == "remove" and not a.no_size:
                info["bytes"] = du(path)
            if info["decision"] == "remove" and a.apply:
                ok, msg = remove(info)
                info["result"] = msg
                if not ok:
                    info["decision"] = "keep"
                    info["reason"] = f"falló el borrado: {msg}"
                else:
                    repos.add(info["repo"])
            results.append(info)
    for repo in repos:
        subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True)
    if a.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0
    gone = [r for r in results if r["decision"] == "remove"]
    kept = [r for r in results if r["decision"] == "keep"]
    verb = "borrados" if a.apply else "candidatos a borrar (dry-run, usar --apply)"
    total = sum(r.get("bytes", 0) for r in gone)
    print(f"{len(gone)} {verb} · {human(total)} · {len(kept)} conservados")
    for r in gone:
        print(f"  - {r['name']} [{human(r.get('bytes', 0))}] {r['reason']}" + (f" → {r['result']}" if r.get("result") else ""))
    stale_kept = [r for r in kept if not r["reason"].startswith("activo")]
    if stale_kept:
        print("conservados con trabajo o a revisar:")
        for r in stale_kept:
            print(f"  · {r['name']}: {r['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
