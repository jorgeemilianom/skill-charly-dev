#!/usr/bin/env python3
"""Registra hallazgos altos nuevos de VPS mantenidas en el sprint activo del gestor de proyectos
(m_projects del backoffice, vía scripts/projects.py)."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def new_high_by_host(root):
    inventory = json.loads((root / "memory/infra/inventory.json").read_text())
    last = json.loads((root / "memory/infra/last-run.json").read_text())
    run_at = datetime.fromisoformat(last["run_at"].replace("Z", "+00:00"))
    if (datetime.now(timezone.utc) - run_at).total_seconds() > 36 * 3600:
        raise ValueError("el relevamiento de VPS está vencido")
    stale = {name.split(" (", 1)[0] for name in last.get("stale", [])}
    result = {}
    for host in inventory["hosts"]:
        alias = host["alias"]
        if host.get("scope") != "maintained" or alias in stale or alias not in last.get("hosts", {}):
            continue
        files = sorted((root / "memory/infra/runs" / alias).glob("*.json"))
        if len(files) < 2:
            continue  # primera corrida: falta una base para distinguir novedades
        previous, current = (json.loads(path.read_text()) for path in files[-2:])
        high = lambda data: {item["finding"] for item in data.get("findings", [])
                             if item.get("severity") == "alta" and item.get("finding")}
        current_high = high(current)
        if current_high != set(last["hosts"][alias].get("alta", [])):
            continue  # el archivo nuevo no corresponde al resumen que vamos a enviar
        findings = sorted(current_high - high(previous))
        if findings:
            result[alias] = (findings, files[-1])
    return result


def save_status(root, today, keys, created):
    path = root / "memory/infra/daily-tickets.json"
    try:
        old = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        old = {}
    all_keys = sorted(set(old.get("tickets", [])) | set(keys))
    already_created = old.get("created_today", []) if old.get("date") == today else []
    data = {"date": today, "tickets": all_keys,
            "created_today": sorted(set(already_created) | set(created))}
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream)
    os.replace(tmp, path)


def sync(root, dry_run=False):
    findings = new_high_by_host(root)
    print(f"VPS mantenidas con hallazgos altos nuevos: {len(findings)}")
    if not findings:
        return
    from projects import call_tool, resolve_sprint, setting

    project = setting("PROJECT_KEY", "MSOF")
    sprint_id = resolve_sprint("active", project)
    today = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()
    keys, created = [], []
    for alias, (new_findings, evidence) in findings.items():
        existing = call_tool("projects_issue_search", {"project": project, "text": alias, "limit": 200})["issues"]
        existing = [i for i in existing if i.get("state_category") != "done"]
        for finding in new_findings:
            summary = f"[Tech debt] {alias} — {finding}"
            matched = [i for i in existing if (i.get("summary") or "").casefold() == summary.casefold()]
            if matched:
                key = matched[0]["issue_key"]
                if not dry_run:
                    call_tool("projects_issue_update", {"issue_key": key, "sprint_id": sprint_id})
                    keys.append(key)
                    save_status(root, today, keys, created)
                print(f"{alias}: ticket abierto existente {key} en sprint {sprint_id}")
                continue
            description = (f"Relevamiento de solo lectura del {today}. Hallazgo alto nuevo: {finding}.\n\n"
                           f"Evidencia evaluada: {evidence.relative_to(root)}. "
                           "Validar antes de modificar producción. Para SSH/firewall, planificar consola del proveedor y rollback.")
            if dry_run:
                print(f"{alias}: se crearía ticket en sprint {sprint_id}: {finding}")
                continue
            issue = call_tool("projects_issue_create", {
                "project_key": project, "summary": summary, "type": "task", "priority": "high",
                "labels": ["infra", "harness-monitor"], "description": description, "sprint_id": sprint_id})
            key = issue["issue_key"]
            keys.append(key)
            created.append(key)
            save_status(root, today, keys, created)
            print(f"{alias}: {key} asignado al sprint {sprint_id}")
    if not dry_run and keys:
        save_status(root, today, keys, created)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sync(ROOT, args.dry_run)
