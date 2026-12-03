#!/usr/bin/env python3
"""Resumen diario del mantenimiento local; --send lo entrega por el canal del harness."""
import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]


def latest_section(path, marker, today):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    starts = [i for i, line in enumerate(lines) if line.startswith("== ") and today in line and marker in line]
    if not starts:
        return None
    start = starts[-1]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("== ")), len(lines))
    return lines[start + 1:end]


def build_summary(root, today):
    lines = ["*Mantenimiento diario*"]
    failures = False
    backup = latest_section(root / "infra/backups/check-backups.log", "chequeo de backups", today)
    if backup is None:
        lines.append("🔴 *Backups:* sin chequeo de hoy")
        failures = True
    else:
        ok = sum(line.startswith("OK ") for line in backup)
        bad = [line.strip() for line in backup if line.startswith(("VIEJO", "FALTA", "ERROR"))]
        lines.append(f"{'🔴' if bad or not ok else '🟢'} *Backups:* {ok} {'correcto' if ok == 1 else 'correctos'}"
                     + (f" · {len(bad)} alerta{'s' if len(bad) != 1 else ''}" if bad else ""))
        lines.extend("  • " + line[:180] for line in bad[:5])
        failures |= bool(bad) or ok == 0
    review_path = root / "memory/infra/backup-review.json"
    if review_path.exists():
        try:
            review = json.loads(review_path.read_text(encoding="utf-8"))
            age = datetime.now(timezone.utc) - datetime.fromisoformat(review["checked_at"])
            ok = review.get("status") == "ok" and age.total_seconds() < 4 * 86400
            rotated = sum(item["rotated"] for item in review["sets"])
            lines.append(f"{'🟢' if ok else '🔴'} *Rotación DB (cada 3 días):* "
                         f"{len(review['sets'])} bases revisadas · {rotated} copias antiguas retiradas"
                         + (" · revisión vencida o fallida" if not ok else ""))
            failures |= not ok
        except (OSError, ValueError, KeyError, TypeError):
            lines.append("🔴 *Rotación DB:* resultado ilegible")
            failures = True
    else:
        lines.append("🔴 *Rotación DB:* sin primera revisión")
        failures = True
    infra_path = root / "memory/infra/last-run.json"
    if infra_path.exists():
        try:
            infra = json.loads(infra_path.read_text(encoding="utf-8"))
            stale = infra.get("stale", [])
            stale_names = {item.split(" (", 1)[0] for item in stale}
            fresh_high = sum(h.get("counts", {}).get("alta", 0)
                             for name, h in infra.get("hosts", {}).items() if name not in stale_names)
            stale_high = sum(h.get("counts", {}).get("alta", 0)
                             for name, h in infra.get("hosts", {}).items() if name in stale_names)
            errors = len(infra.get("errors", []))
            at = datetime.fromisoformat(infra["run_at"].replace("Z", "+00:00")).astimezone(
                ZoneInfo("America/Argentina/Buenos_Aires"))
            inventory_path = root / "memory/infra/inventory.json"
            inventory = json.loads(inventory_path.read_text(encoding="utf-8")) if inventory_path.exists() else {}
            expected = {h["alias"] for h in inventory.get("hosts", [])
                        if h.get("scope") != "excluded" and h.get("os", "linux") == "linux"}
            scopes = {h["alias"]: h.get("scope") for h in inventory.get("hosts", [])}
            missing = expected - set(infra.get("hosts", {}))
            covered = len(set(infra.get("hosts", {})) - stale_names)
            age = datetime.now(timezone.utc) - at.astimezone(timezone.utc)
            if age.total_seconds() > 36 * 3600:
                lines.append("🔴 *Salud y anomalías:* relevamiento diario pendiente")
                failures = True
            else:
                lines.append(f"{'🔴' if fresh_high or errors else '🟢'} *Salud y anomalías:* "
                             f"{covered}/{len(expected) or len(infra.get('hosts', {}))} VPS al día · "
                             f"{fresh_high} hallazgos altos recientes"
                             + (f" · {errors} errores" if errors else ""))
                failures |= bool(fresh_high or errors)
                for alias, host in sorted(infra.get("hosts", {}).items(),
                                          key=lambda item: (scopes.get(item[0]) != "maintained", item[0])):
                    findings = host.get("alta", [])
                    if alias in stale_names or not findings:
                        continue
                    scope = "mantenimiento" if scopes.get(alias) == "maintained" else "auditoría"
                    preview = "; ".join(findings[:2])
                    remainder = f"; +{len(findings) - 2} más" if len(findings) > 2 else ""
                    lines.append(f"  • {alias} ({scope}): {preview}{remainder}")
            if stale:
                label = "relevamiento vencido" if len(stale) == 1 else "relevamientos vencidos"
                lines.append(f"  • {len(stale)} {label}; {stale_high} hallazgos altos históricos sin confirmar")
            if missing:
                lines.append(f"  • {len(missing)} VPS sin relevamiento automático: {', '.join(sorted(missing))}")
            failures |= bool(stale or missing)
            lines.append(f"Última corrida: {at:%d/%m %H:%M} ART")
        except (OSError, ValueError, KeyError, TypeError):
            lines.append("🔴 *Infraestructura:* resumen ilegible")
            failures = True
    else:
        lines.append("🔴 *Salud y anomalías:* sin primer relevamiento")
        failures = True
    vuln_path = root / "memory/infra/vulnerability-watch.json"
    if vuln_path.exists():
        try:
            vuln = json.loads(vuln_path.read_text(encoding="utf-8"))
            age = datetime.now(timezone.utc) - datetime.fromisoformat(vuln["checked_at"])
            ok = vuln.get("status") == "ok" and age.total_seconds() < 36 * 3600
            kev = vuln.get("known_exploited", 0)
            lines.append(f"{'🔴' if not ok or kev else '🟡'} *Vulnerabilidades (OSV/CISA):* "
                         + (f"{vuln.get('packages_checked', 0)} paquetes del host revisados · "
                            f"{vuln.get('matches', 0)} coincidencias por validar · "
                            f"{kev} en catálogo de explotación conocida" if ok else "consulta pendiente o fallida"))
            lines.append("  • Cobertura: paquetes Ubuntu críticos de esta VPS; contenedores y otras VPS pendientes")
            failures |= not ok or bool(kev)
        except (OSError, ValueError, KeyError, TypeError):
            lines.append("🔴 *Vulnerabilidades:* resultado ilegible")
            failures = True
    else:
        lines.append("🔴 *Vulnerabilidades:* sin primera consulta")
        failures = True
    lines.append("*Seguimiento:* el reporte no crea tickets ni modifica las VPS")
    return "\n".join(lines), "failure" if failures else "success"


def address_as():
    """Mismo criterio que notify.address_as (env HARNESS_ADDRESS_AS o user_profile.json)."""
    value = os.environ.get("HARNESS_ADDRESS_AS")
    if value is None:
        try:
            profile = json.loads((Path(__file__).resolve().parents[1] / "memory" / "user_profile.json").read_text())
            value = profile.get("communication", {}).get("address_as", "")
        except (OSError, ValueError):
            value = ""
    return value.strip()


def brief_message(detailed, status, tickets=(), tracked=()):
    """Texto corto para WhatsApp; solo afirma tickets confirmados por el gestor de proyectos."""
    match = re.search(r"(\d+)/(\d+) VPS al día", detailed)
    coverage = f"{match.group(1)}/{match.group(2)} VPS" if match else "las VPS"
    name = address_as()
    opening = (f"Hola{' ' + name if name else ''}, ya revisé {coverage}, accesos, logs, backups y vulnerabilidades. ")
    if status == "success":
        return opening + "No vi anomalías que requieran atención."
    high_match = re.search(r"(\d+) hallazgos altos recientes", detailed)
    finding = "Vi hallazgos que requieren atención" if high_match and int(high_match.group(1)) else "Vi controles pendientes o fallidos"
    if tickets:
        keys = ", ".join(tickets)
        return opening + f"{finding}; registré el accionable en {keys}, en el sprint actual."
    if tracked:
        return opening + f"{finding}. Seguimiento registrado: {', '.join(tracked)}."
    return opening + f"{finding}. Aún no hay un ticket confirmado en el sprint actual."


def confirmed_tickets(root, today):
    """Devuelve tickets verificados hoy y tickets de seguimiento anteriores."""
    try:
        data = json.loads((root / "memory/infra/daily-tickets.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return [], []
    keys = [key for key in data.get("tickets", []) if isinstance(key, str) and re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key)]
    created = [key for key in data.get("created_today", keys) if key in keys] if data.get("date") == today else []
    return created, [key for key in keys if key not in created]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="envía el resumen por WhatsApp/webhook")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    today = datetime.now().astimezone().date().isoformat()
    detailed, status = build_summary(args.root, today)
    print(detailed)
    if args.send:
        tickets, tracked = confirmed_tickets(args.root, today)
        message = brief_message(detailed, status, tickets, tracked)
        return subprocess.call([str(ROOT / "scripts/notify.sh"), "--project", "Harness", "--status", status,
                                "--message", message, "--actor", "daily-summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
