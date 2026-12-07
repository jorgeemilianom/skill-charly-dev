#!/usr/bin/env python3
"""Envía avisos del harness usando la configuración privada de config.sh.

Uso público: scripts/notify.sh --project N --status success|failure --message TEXTO
             scripts/notify.sh --project N --message-file ARCHIVO --to 549XXXXXXXXXX   (a un número, no al grupo)
             scripts/notify.sh --project N --message-file ARCHIVO [--dry-run]
             scripts/notify.sh --payload-file JSON [--dry-run]

Modos:
- `webhook` (default si solo está HARNESS_NOTIFY_WEBHOOK): POST del JSON tal cual
  (project/status/commit/actor/message).
- `evolution-bot`: entrega el texto a un bot de WhatsApp montado en n8n sobre Evolution API, con el
  mismo payload que usa un backoffice para "enviar mensaje inmediato": un evento `messages.upsert` cuyo
  `remoteJid` es el destinatario y `message.conversation` el texto, con `Authorization: Bearer <token>`.
  Requiere HARNESS_NOTIFY_BOT_ENDPOINT, HARNESS_NOTIFY_BOT_TOKEN, HARNESS_NOTIFY_PHONE; opcionales
  HARNESS_NOTIFY_BOT_INSTANCE, HARNESS_NOTIFY_BOT_SERVER_URL e HARNESS_NOTIFY_BOT_TEMPLATE (ruta a una plantilla
  JSON privada con el payload exacto que el flujo del bot ya acepta — ver bot_payload()).

- `mcp-whatsapp`: llama por JSON-RPC (`tools/call`) a una herramienta MCP que agenda un WhatsApp
  (`phone_number`, `message`, `bot_id`, `scheduled_date`), autenticada con `Authorization: Bearer <api_key>`.
  La entrega la hace el propio backend (su cron de mensajes programados), así que puede demorar unos
  minutos. Requiere HARNESS_NOTIFY_MCP_URL, HARNESS_NOTIFY_MCP_KEY, HARNESS_NOTIFY_BOT_ID, HARNESS_NOTIFY_PHONE;
  opcional HARNESS_NOTIFY_MCP_TOOL (default whatsapp_send_message).

Nunca imprime la URL, el token ni la API key: solo el código HTTP o el error que devuelve el servidor.
"""
import json
import argparse
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def post(url, payload, headers):
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          # El UA por defecto (Python-urllib) lo bloquea el WAF de Cloudflare con 403.
                                          "User-Agent": "harness-notify/1.0", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:  # red caída, DNS, timeout
        return f"error ({type(e).__name__})"


def evolution_payload(text, env):
    # Réplica fiel del payload de "enviar mensaje inmediato" del backoffice: los flujos n8n de los
    # bots leen campos de todo el evento (no solo key/message), y con una versión recortada fallan (500).
    phone = env["HARNESS_NOTIFY_PHONE"]
    jid = f"{phone}@s.whatsapp.net"
    endpoint = env["HARNESS_NOTIFY_BOT_ENDPOINT"]
    server = env.get("HARNESS_NOTIFY_BOT_SERVER_URL", "")
    host = server.split("://", 1)[-1].split("/", 1)[0]
    now = int(time.time())
    return [{
        "headers": {"host": host, "content-type": "application/json", "accept": "application/json, text/plain, */*",
                    "x-forwarded-host": host, "x-forwarded-port": "443", "x-forwarded-proto": "https"},
        "params": {},
        "query": {},
        "body": {
            "event": "messages.upsert",
            "instance": env.get("HARNESS_NOTIFY_BOT_INSTANCE") or "m-infra-clean",
            "data": {
                "key": {"remoteJid": jid, "fromMe": False, "id": uuid.uuid4().hex[:22].upper(),
                        "senderLid": ""},
                "pushName": "BusinessHubCorp User",
                "status": "DELIVERY_ACK",
                "message": {
                    "messageContextInfo": {
                        "deviceListMetadata": {"senderAccountType": "E2EE", "receiverAccountType": "E2EE",
                                               "senderTimestamp": str(now), "recipientTimestamp": str(now)},
                        "deviceListMetadataVersion": 2,
                    },
                    "conversation": text,
                },
                "contextInfo": {"ephemeralSettingTimestamp": str(now),
                                "disappearingMode": {"initiator": "CHANGED_IN_CHAT", "trigger": "CHAT_SETTING",
                                                     "initiatedByMe": True}},
                "messageType": "conversation",
                "messageTimestamp": now,
                "instanceId": str(uuid.uuid4()),
                "source": "web",
            },
            "destination": endpoint,
            "date_time": datetime.now(timezone.utc).isoformat(),
            "sender": jid,
            "server_url": server,
            "apikey": env["HARNESS_NOTIFY_BOT_TOKEN"],
        },
        "webhookUrl": endpoint,
        "executionMode": "production",
    }]


def fill(node, values):
    """Reemplaza {{CLAVE}} en todos los strings; un string que es solo "{{TS}}" pasa a entero."""
    if isinstance(node, dict):
        return {k: fill(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [fill(v, values) for v in node]
    if isinstance(node, str):
        if node == "{{TS}}":
            return values["TS"]
        for k, v in values.items():
            node = node.replace("{{" + k + "}}", str(v))
    return node


def bot_payload(text, env):
    """Si HARNESS_NOTIFY_BOT_TEMPLATE apunta a un JSON, usa esa plantilla (copia exacta del payload que el
    flujo del bot ya acepta, con {{PHONE}} {{TEXT}} {{TS}} {{DATE}} {{ENDPOINT}} {{TOKEN}} {{INSTANCE}});
    si no, el payload genérico de evolution_payload()."""
    tpl = env.get("HARNESS_NOTIFY_BOT_TEMPLATE")
    if not tpl:
        return evolution_payload(text, env)
    return fill(json.load(open(tpl, encoding="utf-8")), {
        "PHONE": env["HARNESS_NOTIFY_PHONE"], "TEXT": text, "TS": int(time.time()),
        "DATE": datetime.now().astimezone().isoformat(timespec="seconds"),
        "ENDPOINT": env["HARNESS_NOTIFY_BOT_ENDPOINT"], "TOKEN": env["HARNESS_NOTIFY_BOT_TOKEN"],
        "INSTANCE": env.get("HARNESS_NOTIFY_BOT_INSTANCE") or "m-infra-clean",
    })


def mcp_call(text, env):
    # scheduled_date en hora argentina (UTC-3): queda en el pasado o en el presente para cualquier servidor
    # en UTC-3 o más al este, así que el cron de mensajes programados lo toma en su próxima pasada.
    when = datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%d %H:%M:%S")
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": env.get("HARNESS_NOTIFY_MCP_TOOL") or "whatsapp_send_message",
        "arguments": {"phone_number": env["HARNESS_NOTIFY_PHONE"], "message": text,
                      "bot_id": int(env["HARNESS_NOTIFY_BOT_ID"]), "scheduled_date": when}}}
    req = urllib.request.Request(env["HARNESS_NOTIFY_MCP_URL"], data=json.dumps(rpc, ensure_ascii=False).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json",
                                                         "Accept": "application/json, text/event-stream",
                                                         "User-Agent": "harness-notify/1.0",
                                                         "Authorization": "Bearer " + env["HARNESS_NOTIFY_MCP_KEY"]})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return f"error ({type(e).__name__})"
    # Respuesta JSON-RPC (puede venir como evento SSE `data: {...}`): error del protocolo o de la herramienta.
    raw = next((l[5:].strip() for l in body.splitlines() if l.startswith("data:")), body)
    try:
        res = json.loads(raw)
    except ValueError:
        return "respuesta MCP ilegible"
    if "error" in res:
        return "error MCP"
    result = res.get("result", {})
    if result.get("isError"):
        return "error de la herramienta MCP"
    return 200


def evolution_direct(text, env, personal_test=False):
    """Envía por la instancia conectada y exige el ID de mensaje de Evolution API."""
    try:
        with open(env["HARNESS_NOTIFY_EVO_KEY_FILE"], encoding="utf-8") as key_file:
            key = key_file.read().strip()
    except OSError:
        return "archivo de API key ilegible"
    if not key:
        return "API key vacía"
    base = env["HARNESS_NOTIFY_EVO_URL"].rstrip("/")
    instance = urllib.parse.quote(env["HARNESS_NOTIFY_EVO_INSTANCE"], safe="")
    recipient = env["HARNESS_NOTIFY_PHONE"] if personal_test else env["HARNESS_NOTIFY_GROUP_JID"]
    if not personal_test:
        group_request = urllib.request.Request(base + "/group/fetchAllGroups/" + instance + "?getParticipants=false",
            headers={"apikey": key, "User-Agent": "harness-notify/1.0"})
        try:
            with urllib.request.urlopen(group_request, timeout=30) as response:
                groups = json.load(response)
        except (OSError, ValueError):
            return "no se pudo verificar el grupo de deploys"
        expected_subject = env["HARNESS_NOTIFY_GROUP_SUBJECT"]
        if not isinstance(groups, list) or sum(group.get("id") == recipient and
                                                group.get("subject") == expected_subject
                                                for group in groups if isinstance(group, dict)) != 1:
            return "el ID y nombre del grupo de deploys no coinciden"
    req = urllib.request.Request(base + "/message/sendText/" + instance,
        data=json.dumps({"number": recipient, "text": text}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "apikey": key, "User-Agent": "harness-notify/1.0"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            status = response.status
            result = json.loads(response.read(10000))
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, ValueError) as error:
        return f"error ({type(error).__name__})"
    if status not in (200, 201) or not isinstance(result, dict):
        return "respuesta de Evolution inválida"
    message_key = result.get("key") or {}
    if not message_key.get("id") or message_key.get("fromMe") is not True:
        return "Evolution no confirmó ID de mensaje saliente"
    expected_jid = recipient if recipient.endswith("@g.us") else f"{recipient}@s.whatsapp.net"
    if message_key.get("remoteJid") != expected_jid:
        return "Evolution confirmó un destinatario distinto al configurado"
    if str(result.get("status", "")).upper() in ("ERROR", "FAILED"):
        return "Evolution reportó error de envío"
    return status


def notification_env(source):
    """HARNESS_NOTIFY_* prevalece; la config de infra existente sigue funcionando."""
    env = dict(source)
    for key, value in source.items():
        if key.startswith("INFRA_NOTIFY_"):
            generic = "HARNESS_NOTIFY_" + key[len("INFRA_NOTIFY_"):]
            if not env.get(generic):
                env[generic] = value
    return env


def address_as():
    """Cómo dirigirse al usuario: HARNESS_ADDRESS_AS o communication.address_as de memory/user_profile.json."""
    value = os.environ.get("HARNESS_ADDRESS_AS")
    if value is None:
        try:
            profile = json.loads((Path(__file__).resolve().parents[1] / "memory" / "user_profile.json").read_text())
            value = profile.get("communication", {}).get("address_as", "")
        except (OSError, ValueError):
            value = ""
    return value.strip()


def format_report(payload, now=None):
    """Formato único de texto para los avisos de WhatsApp del harness."""
    if payload.get("actor") == "daily-summary":
        return "*Reporte del harness*\n" + payload["message"].strip()
    when = (now or datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))).astimezone(
        ZoneInfo("America/Argentina/Buenos_Aires"))
    status = "🔴 Requiere atención" if payload.get("status") == "failure" else "🟢 Correcto"
    project = str(payload.get("project") or "Harness").strip()
    greeting = address_as()
    return ("*Reporte del harness*\n" + (greeting + "\n\n" if greeting else "\n")
            + f"*Fecha:* {when:%d/%m/%Y %H:%M} ART\n"
            f"*Origen:* {project}\n"
            f"*Estado:* {status}\n\n"
            + payload["message"].strip())


def send_payload(payload, source_env=None, dry_run=False, personal_test=False, to=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("message"), str) or not payload["message"].strip():
        raise ValueError("el aviso necesita un mensaje no vacío")
    env = notification_env(source_env if source_env is not None else os.environ)
    mode = env.get("HARNESS_NOTIFY_MODE") or ("webhook" if env.get("HARNESS_NOTIFY_WEBHOOK") else "")
    if mode not in ("webhook", "evolution-bot", "mcp-whatsapp", "evolution-direct"):
        raise ValueError("HARNESS_NOTIFY_MODE debe ser webhook, evolution-bot, mcp-whatsapp o evolution-direct")
    if to:
        # Destinatario explícito (p. ej. "mandámelo a mi WhatsApp 549…"): directo a ese número, nunca al grupo.
        digits = "".join(ch for ch in str(to) if ch.isdigit())
        if len(digits) < 10:
            raise ValueError("--to necesita un número con código de país, p. ej. 5493420000000")
        if mode == "webhook":
            raise ValueError("--to no aplica al modo webhook")
        env = dict(env, HARNESS_NOTIFY_PHONE=digits)
        personal_test = mode == "evolution-direct"
    if personal_test and mode != "evolution-direct":
        raise ValueError("--test-personal requiere HARNESS_NOTIFY_MODE=evolution-direct")
    needed = {"webhook": ("HARNESS_NOTIFY_WEBHOOK",),
              "evolution-bot": ("HARNESS_NOTIFY_BOT_ENDPOINT", "HARNESS_NOTIFY_BOT_TOKEN", "HARNESS_NOTIFY_PHONE"),
              "mcp-whatsapp": ("HARNESS_NOTIFY_MCP_URL", "HARNESS_NOTIFY_MCP_KEY", "HARNESS_NOTIFY_BOT_ID", "HARNESS_NOTIFY_PHONE"),
              "evolution-direct": ("HARNESS_NOTIFY_EVO_URL", "HARNESS_NOTIFY_EVO_KEY_FILE",
                                   "HARNESS_NOTIFY_EVO_INSTANCE", "HARNESS_NOTIFY_PHONE",
                                   "HARNESS_NOTIFY_GROUP_JID", "HARNESS_NOTIFY_GROUP_SUBJECT")}[mode]
    missing = [key for key in needed if not env.get(key)]
    if missing:
        raise ValueError("faltan " + ", ".join(missing) + " en config.sh")
    if mode == "evolution-direct" and not env["HARNESS_NOTIFY_GROUP_JID"].endswith("@g.us"):
        raise ValueError("HARNESS_NOTIFY_GROUP_JID debe ser un JID de grupo (@g.us)")
    message = format_report(payload) if mode != "webhook" else payload["message"]
    if dry_run:
        if to:
            print("destino: número " + env["HARNESS_NOTIFY_PHONE"])
        else:
            print("destino: " + ("personal" if personal_test else "grupo") if mode == "evolution-direct" else "destino: webhook/bot")
        print(json.dumps(payload, ensure_ascii=False, indent=2) if mode == "webhook" else message)
        return 0
    if mode == "evolution-bot":
        code = post(env["HARNESS_NOTIFY_BOT_ENDPOINT"], bot_payload(message, env),
                    {"Authorization": "Bearer " + env["HARNESS_NOTIFY_BOT_TOKEN"]})
    elif mode == "mcp-whatsapp":
        code = mcp_call(message, env)
    elif mode == "evolution-direct":
        code = evolution_direct(message, env, personal_test=personal_test)
    else:
        code = post(env["HARNESS_NOTIFY_WEBHOOK"], payload, {})
    suffix = " (aceptado; entrega pendiente)" if mode == "evolution-direct" and code in (200, 201) else ""
    detail = f"HTTP {code}" if isinstance(code, int) else str(code)
    print(f"aviso ({mode}): {detail}{suffix}")
    if mode == "evolution-direct" and not personal_test and code not in (200, 201):
        # Un fallo del grupo no puede quedar solo en el log: se avisa al número personal con el motivo.
        fallback = format_report({"project": "Harness", "status": "failure", "message":
                                  f"No pude enviar este aviso al grupo de WhatsApp ({detail}). Va por acá:\n\n"
                                  + payload["message"].strip()})
        backup = evolution_direct(fallback, env, personal_test=True)
        print("aviso personal de respaldo: " + (f"HTTP {backup}" if isinstance(backup, int) else str(backup)))
    return 0 if code in (200, 201) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project")
    parser.add_argument("--status", choices=("success", "failure"), default="success")
    parser.add_argument("--message")
    parser.add_argument("--message-file")
    parser.add_argument("--payload-file")
    parser.add_argument("--commit", default="")
    parser.add_argument("--actor", default="harness")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--test-personal", action="store_true", help="envía solo al número personal de prueba")
    parser.add_argument("--to", help="número de WhatsApp destino (solo dígitos con código de país); no va al grupo")
    args = parser.parse_args(argv)
    if args.payload_file:
        if args.message or args.message_file or args.project:
            parser.error("--payload-file no se combina con --project/--message")
        with open(args.payload_file, encoding="utf-8") as file:
            payload = json.load(file)
    else:
        if not args.project or bool(args.message) == bool(args.message_file):
            parser.error("indicar --project y exactamente uno de --message o --message-file")
        message = args.message
        if args.message_file:
            with open(args.message_file, encoding="utf-8") as file:
                message = file.read()
        payload = {"project": args.project, "status": args.status, "commit": args.commit,
                   "actor": args.actor, "message": message}
    try:
        return send_payload(payload, dry_run=args.dry_run, personal_test=args.test_personal, to=args.to)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
