#!/usr/bin/env python3
"""Vendoriza skills de terceros en el harness con revisión previa.

Esquema del harness: una sola copia en skills/<name>/, UPSTREAM.md con repo y commit
fijados, y symlinks desde los directorios de skills de cada agente.

  scripts/skill_vendor.py review <repo> [--skill NAME] [--ref SHA]   # solo reporte
  scripts/skill_vendor.py add    <repo> [--skill NAME] [--ref SHA] --yes
  scripts/skill_vendor.py check  [NAME...]                           # ¿hay commit nuevo?
  scripts/skill_vendor.py update NAME [--ref SHA] [--yes]            # diff y, con --yes, reemplaza

Para buscar candidatos: `npx skills find <tema>` (no instala nada). Nunca usar
`npx skills add/update` para skills del harness: instalan sin revisión y fuera de este esquema.
"""
from __future__ import annotations

import argparse
import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(os.environ.get("SKILL_VENDOR_ROOT", Path(__file__).resolve().parents[1]))
ALIASES = (".claude/skills", ".agent/skills", ".agents/skills", ".codex/skills")
SCRIPT_EXT = {".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".py", ".rb", ".pl", ".ps1"}
RISKY = {
    "proceso": re.compile(r"child_process|subprocess|os\.system|execSync|spawn\(|exec\("),
    "eval": re.compile(r"\beval\(|new Function\("),
    "descarga": re.compile(r"curl |wget |fetch\(|urlopen|requests\.(get|post)"),
    "secretos": re.compile(r"\.ssh/|\.aws/|\.git-credentials|credentials\.(md|json)|\b[A-Z_]*(API_KEY|SECRET|TOKEN)\b"),
    "persistencia": re.compile(r"crontab|systemctl|\.bashrc|\.profile|/etc/"),
}
URL = re.compile(r"https?://([a-zA-Z0-9.-]+)")


def git(*args, cwd=None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True,
                          capture_output=True).stdout.strip()


def normalize_repo(repo: str) -> str:
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return f"https://github.com/{repo}"
    m = re.match(r"(https://github\.com/[\w.-]+/[\w.-]+?)(?:\.git)?(?:/tree/.*)?/?$", repo)
    return m.group(1) if m else repo


def fetch(repo: str, ref: str | None, dest: Path) -> str:
    if ref:
        git("init", "-q", str(dest))
        git("fetch", "-q", "--depth", "1", repo, ref, cwd=dest)
        git("checkout", "-q", "FETCH_HEAD", cwd=dest)
    else:
        git("clone", "-q", "--depth", "1", repo, str(dest))
    return git("rev-parse", "HEAD", cwd=dest)


def frontmatter(skill_md: Path) -> str:
    parts = skill_md.read_text(errors="replace").split("---", 2)
    return parts[1] if len(parts) == 3 else ""


def skill_name(skill_md: Path) -> str | None:
    m = re.search(r"^name:\s*['\"]?([\w.-]+)", frontmatter(skill_md), re.M)
    return m.group(1) if m else None


def locate(checkout: Path, wanted: str | None) -> Path:
    found = {}
    for md in checkout.rglob("SKILL.md"):
        if ".git" not in md.parts and (name := skill_name(md)):
            found.setdefault(name, md.parent)
    if wanted:
        if wanted in found:
            return found[wanted]
        raise SystemExit(f"skill '{wanted}' no está en el repo; disponibles: {', '.join(sorted(found))}")
    if len(found) == 1:
        return next(iter(found.values()))
    raise SystemExit(f"el repo tiene {len(found)} skills, elegí con --skill: {', '.join(sorted(found))}")


def fm_license(fm: str) -> str | None:
    m = re.search(r"^license:\s*['\"]?([^'\"\n]+)", fm, re.M)
    return f"{m.group(1).strip()} (declarada en el frontmatter, sin archivo LICENSE)" if m else None


def find_license(skill_dir: Path, checkout: Path) -> Path | None:
    for base in (skill_dir, checkout):
        for p in sorted(base.glob("LICEN[CS]E*")) + sorted(base.glob("COPYING*")):
            if p.is_file():
                return p
    return None


def review(skill_dir: Path, checkout: Path) -> dict:
    fm = frontmatter(skill_dir / "SKILL.md")
    files = [p for p in skill_dir.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    lic = find_license(skill_dir, checkout)
    scripts, hosts, flags = [], {}, {}
    for p in files:
        if p.suffix in SCRIPT_EXT or os.access(p, os.X_OK):
            scripts.append(str(p.relative_to(skill_dir)))
        if p.stat().st_size > 2_000_000:
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for h in URL.findall(text):
            hosts[h] = hosts.get(h, 0) + 1
        if p.suffix in SCRIPT_EXT or p.name == "SKILL.md":
            for label, rx in RISKY.items():
                if rx.search(text):
                    flags.setdefault(label, []).append(str(p.relative_to(skill_dir)))
    return {
        "files": len(files), "size_mb": round(size / 1e6, 1),
        "license": (lic.read_text(errors="replace").splitlines()[0].strip() if lic
                    else fm_license(fm)),
        "hooks_in_frontmatter": bool(re.search(r"^hooks:", fm, re.M)),
        "description_bytes": len(fm.encode()),
        "scripts": sorted(scripts), "risk_flags": flags,
        "hosts": sorted(hosts, key=hosts.get, reverse=True)[:15],
    }


def print_review(name: str, repo: str, sha: str, r: dict) -> None:
    print(f"# Revisión de {name}  ({repo} @ {sha[:12]})")
    print(f"- Archivos: {r['files']} · {r['size_mb']} MB")
    print(f"- Licencia: {r['license'] or 'NO ENCONTRADA — no instalar sin aclararla'}")
    print(f"- Hooks en el frontmatter: {'SÍ — leer el comando completo' if r['hooks_in_frontmatter'] else 'no'}")
    print(f"- Frontmatter: {r['description_bytes']} bytes (presupuesto total de descripciones: 4500)")
    print(f"- Scripts ({len(r['scripts'])}): {', '.join(r['scripts'][:20]) or '—'}")
    for label, paths in sorted(r["risk_flags"].items()):
        print(f"- Patrón '{label}' en: {', '.join(sorted(set(paths))[:10])}")
    print(f"- Hosts referenciados: {', '.join(r['hosts']) or '—'}")
    print("Leer SKILL.md y los scripts marcados antes de `add --yes`.")


def write_upstream(dest: Path, name: str, repo: str, source: str, sha: str, version: str | None) -> None:
    lines = [f"# {name} upstream", "",
             f"- Repository: {repo}",
             f"- Source: `{source}` at commit `{sha}`",
             f"- Install name: `{name}`",
             f"- Vendored: {date.today().isoformat()} via `scripts/skill_vendor.py`"]
    if version:
        lines.append(f"- Version: `{version}`")
    lines += ["", "Copia única compartida por Claude Code y Codex; los directorios de skills de cada",
              "agente la enlazan por symlink. Actualizar con `scripts/skill_vendor.py update "
              f"{name}`, nunca con `npx skills update`.", ""]
    (dest / "UPSTREAM.md").write_text("\n".join(lines))


def read_upstream(name: str) -> tuple[str, str, str]:
    path = ROOT / "skills" / name / "UPSTREAM.md"
    if not path.is_file():
        raise SystemExit(f"{name}: sin UPSTREAM.md, no es una skill vendorizada")
    text = path.read_text()
    repo = re.search(r"Repository:\s*(\S+)", text)
    src = re.search(r"Source:\s*`([^`]+)`\s*at commit\s*`([0-9a-f]{7,40})`", text)
    if not (repo and src):
        raise SystemExit(f"{name}: UPSTREAM.md sin Repository/Source parseables")
    return repo.group(1), src.group(1), src.group(2)


def version_of(skill_dir: Path) -> str | None:
    m = re.search(r"^version:\s*['\"]?([\w.-]+)", frontmatter(skill_dir / "SKILL.md"), re.M)
    return m.group(1) if m else None


def link_aliases(name: str) -> None:
    for alias in ALIASES:
        d = ROOT / alias
        d.mkdir(parents=True, exist_ok=True)
        link = d / name
        if link.is_symlink() or link.exists():
            if link.is_symlink() and link.resolve() == (ROOT / "skills" / name).resolve():
                continue
            raise SystemExit(f"{link} ya existe y no apunta a skills/{name}; resolverlo a mano")
        link.symlink_to(Path("../../skills") / name)


def install(skill_dir: Path, checkout: Path, dest: Path, keep: list[Path]) -> None:
    shutil.copytree(skill_dir, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    lic = find_license(skill_dir, checkout)
    if lic and not (dest / lic.name).exists():
        shutil.copy2(lic, dest / lic.name)
    for p in keep:
        if not (dest / p.name).exists():
            shutil.copy2(p, dest / p.name)


def tree_diff(old: Path, new: Path) -> tuple[list, list, list]:
    added, removed, changed = [], [], []

    def walk(cmp: filecmp.dircmp, prefix: str) -> None:
        added.extend(prefix + n for n in cmp.right_only)
        removed.extend(prefix + n for n in cmp.left_only)
        changed.extend(prefix + n for n in cmp.diff_files)
        for sub, c in cmp.subdirs.items():
            walk(c, f"{prefix}{sub}/")
    walk(filecmp.dircmp(old, new, ignore=[".git", "UPSTREAM.md"]), "")
    return added, removed, changed


def cmd_review_or_add(a, do_install: bool) -> None:
    repo = normalize_repo(a.repo)
    with tempfile.TemporaryDirectory() as tmp:
        co = Path(tmp) / "src"
        sha = fetch(repo, a.ref, co)
        skill_dir = locate(co, a.skill)
        name = skill_name(skill_dir / "SKILL.md")
        r = review(skill_dir, co)
        print_review(name, repo, sha, r)
        if not do_install:
            return
        if not a.yes:
            raise SystemExit("falta --yes: revisar el reporte y el código antes de instalar")
        if not r["license"]:
            raise SystemExit("sin licencia: no se vendoriza")
        dest = ROOT / "skills" / name
        if dest.exists():
            raise SystemExit(f"skills/{name} ya existe; usar `update {name}`")
        install(skill_dir, co, dest, [])
        write_upstream(dest, name, repo, str(skill_dir.relative_to(co)), sha, version_of(skill_dir))
        link_aliases(name)
        print(f"\nInstalada en skills/{name} con symlinks en {', '.join(ALIASES)}.")
        print("Pendiente a mano: fila en README.md y agent-context.md, y test en tests/.")


def cmd_check(a) -> None:
    names = a.names or sorted(p.parent.name for p in (ROOT / "skills").glob("*/UPSTREAM.md"))
    for name in names:
        repo, _, sha = read_upstream(name)
        try:
            head = git("ls-remote", repo, "HEAD").split()[0]
        except (subprocess.CalledProcessError, IndexError):
            print(f"{name}: no se pudo consultar {repo}")
            continue
        state = "al día" if head.startswith(sha) or sha.startswith(head) else f"hay commit nuevo {head[:12]}"
        print(f"{name}: fijada {sha[:12]} · {state}")


def cmd_update(a) -> None:
    name = a.name
    repo, source, old_sha = read_upstream(name)
    dest = ROOT / "skills" / name
    with tempfile.TemporaryDirectory() as tmp:
        co = Path(tmp) / "src"
        sha = fetch(repo, a.ref, co)
        if sha.startswith(old_sha):
            print(f"{name}: ya está en {sha[:12]}")
            return
        skill_dir = co / source
        if not (skill_dir / "SKILL.md").is_file():
            skill_dir = locate(co, name)
        print_review(name, repo, sha, review(skill_dir, co))
        added, removed, changed = tree_diff(dest, skill_dir)
        print(f"\nCambios {old_sha[:12]} → {sha[:12]}: +{len(added)} −{len(removed)} ~{len(changed)}")
        for label, items in (("+", added), ("−", removed), ("~", changed)):
            for item in items[:25]:
                print(f"  {label} {item}")
        print(f"Diff completo: git -C <checkout> diff {old_sha} {sha} -- {source}")
        if not a.yes:
            print("Sin --yes: no se modificó nada.")
            return
        staging = Path(tmp) / "new"
        keep = [p for p in dest.iterdir() if p.is_file() and p.name in {"LICENSE", "NOTICE.md"}]
        install(skill_dir, co, staging, keep)
        write_upstream(staging, name, repo, str(skill_dir.relative_to(co)), sha, version_of(skill_dir))
        backup = Path(tmp) / "old"
        shutil.move(str(dest), backup)
        shutil.move(str(staging), dest)
        link_aliases(name)
        print(f"\nskills/{name} actualizada a {sha[:12]}; correr los tests del harness.")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("review", "add"):
        s = sub.add_parser(cmd)
        s.add_argument("repo")
        s.add_argument("--skill")
        s.add_argument("--ref")
        s.add_argument("--yes", action="store_true")
    s = sub.add_parser("check")
    s.add_argument("names", nargs="*")
    s = sub.add_parser("update")
    s.add_argument("name")
    s.add_argument("--ref")
    s.add_argument("--yes", action="store_true")
    a = p.parse_args(argv)
    if a.cmd in ("review", "add"):
        cmd_review_or_add(a, a.cmd == "add")
    elif a.cmd == "check":
        cmd_check(a)
    else:
        cmd_update(a)


if __name__ == "__main__":
    main(sys.argv[1:])
