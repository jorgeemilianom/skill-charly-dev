#!/usr/bin/env python3
"""Reporte de la agenda de Masajes Santa Fe para la corrida diaria (solo lectura)."""
import datetime as dt
import argparse
import os
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

os.environ.setdefault("PROJECTS_MCP_KEY_FILE", "~/.env.masajes-mcp")
import projects  # noqa: E402


def report(day, events):
    if not isinstance(events, list) or any(not isinstance(e, dict) for e in events):
        raise ValueError("appointments_get_list no devolvió una lista de eventos")
    if len(events) >= 100:
        raise ValueError("La agenda alcanzó el límite de 100 eventos; el reporte podría estar incompleto")
    kinds = {e.get("type") for e in events}
    if kinds - {"appointment", "block"}:
        raise ValueError(f"Tipo de evento desconocido: {sorted(str(k) for k in kinds - {'appointment', 'block'})}")
    appointments = sorted((e for e in events if e.get("type") == "appointment" and
                           e.get("status") == "confirmed"), key=lambda e: e.get("start_time", ""))
    blocks = sorted((e for e in events if e.get("type") == "block" and
                     e.get("status") == "confirmed"), key=lambda e: e.get("start_time", ""))
    lines = [f"Agenda Masajes Santa Fe — {day:%d/%m/%Y}", "",
             f"Turnos confirmados: {len(appointments)}"]
    for event in appointments:
        client = event.get("client")
        if isinstance(client, dict):
            client = client.get("name") or client.get("full_name")
        label = client or event.get("title") or "Sin nombre"
        lines.append(f"- {hours(event)} · {label}")
    lines += ["", f"Bloqueos: {len(blocks)}"]
    for event in blocks:
        lines.append(f"- {hours(event)} · {event.get('title') or 'Sin título'}")
    other = [e for e in events if e.get("status") != "confirmed"]
    if other:
        lines += ["", f"Otros eventos (pendientes/cancelados): {len(other)}"]
    return "\n".join(lines)


def hours(event):
    try:
        start = dt.datetime.fromisoformat(event["start_time"])
        end = dt.datetime.fromisoformat(event["end_time"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Evento sin horario válido") from exc
    return f"{start:%H:%M}–{end:%H:%M}"


def prepare(text):
    """Deja el reporte listo para notify.sh sin exponer nombres en el comando de envío."""
    # La corrida es diaria: borrar reportes viejos propios para no acumular datos de agenda en /tmp.
    for entry in os.scandir(tempfile.gettempdir()):
        try:
            if (entry.name.startswith("masajes-agenda-") and entry.name.endswith(".txt")
                    and entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_uid == os.getuid()
                    and entry.stat(follow_symlinks=False).st_mtime < time.time() - 86400):
                os.unlink(entry.path)
        except OSError:
            pass
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="masajes-agenda-",
                                         suffix=".txt", delete=False) as out:
            path = out.name
            out.write(text + "\n")
        os.chmod(path, 0o600)
        return path
    except Exception:
        if path:
            os.unlink(path)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="crear archivo privado para notify.sh")
    args = parser.parse_args()
    day = dt.datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date()
    query = {"date_from": f"{day}T00:00:00", "date_to": f"{day}T23:59:59", "limit": 100}
    try:
        body = report(day, projects.call_tool("appointments_get_list", query))
        if args.prepare:
            print(f"Archivo privado para enviar: {prepare(body)}")
        print(body)
    except (projects.ConfigError, projects.ToolError, ValueError, OSError) as exc:
        print(f"Agenda no disponible: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
