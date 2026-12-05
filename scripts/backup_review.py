#!/usr/bin/env python3
"""Revisa dumps diarios y conserva las 10 copias automáticas más recientes cada tres días."""
import argparse
import gzip
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
ART = ZoneInfo("America/Argentina/Buenos_Aires")
SETS_FILE = ROOT / "scripts" / "local" / "backup_sets.json"


def load_sets(path=SETS_FILE):
    """Sets a revisar, fuera del repo (privados): {"nombre": ["dir relativo al workspace", "regex del dump"]}."""
    try:
        return {name: tuple(spec) for name, spec in json.loads(path.read_text()).items()}
    except (OSError, ValueError):
        return {}


SETS = load_sets()


def valid_dump(path):
    try:
        tail = b""
        with gzip.open(path, "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                tail = (tail + chunk)[-256:]
        return b"-- Dump completed" in tail
    except (OSError, EOFError):
        return False


def review(root, delete=False):
    results = []
    for name, (relative, pattern) in SETS.items():
        directory = root / relative
        files = sorted((p for p in directory.glob("*.sql.gz") if re.fullmatch(pattern, p.name)),
                       key=lambda p: p.name, reverse=True)
        newest_ok = bool(files) and valid_dump(files[0])
        old = files[10:] if newest_ok else []
        if delete:
            for path in old:
                path.unlink()
        results.append({"name": name, "copies": len(files) - len(old) if delete else len(files),
                        "newest_ok": newest_ok, "rotated": len(old), "status": "ok" if newest_ok else "error"})
    return results


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".backup-review-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="aplica la rotación si pasaron tres días ART")
    parser.add_argument("--force", action="store_true", help="aplica ahora, aunque no hayan pasado tres días")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    state = args.root / "memory/infra/backup-review.json"
    now = datetime.now(timezone.utc)
    if args.run and not args.force and state.exists():
        try:
            previous = json.loads(state.read_text(encoding="utf-8"))
            at = datetime.fromisoformat(previous["checked_at"])
            days = (now.astimezone(ART).date() - at.astimezone(ART).date()).days
            if previous.get("status") == "ok" and days < 3:
                print("revisión de backups: aún no corresponde")
                return 0
        except (ValueError, KeyError, TypeError):
            pass
    results = review(args.root, delete=args.run)
    status = "ok" if all(r["newest_ok"] for r in results) else "error"
    report = {"checked_at": now.isoformat(), "status": status, "applied": args.run, "sets": results}
    if args.run:
        atomic_json(state, report)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
