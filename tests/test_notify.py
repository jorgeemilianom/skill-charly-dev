"""El transporte común conserva la config anterior y el resumen no envía por accidente."""
import importlib.util
import gzip
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


notify = module("notify")
daily = module("daily_summary")
daily_tickets = module("daily_tickets")
backup_review = module("backup_review")


_ENV = patch.dict(os.environ, {"HARNESS_ADDRESS_AS": "Señor Usuario"})


def setUpModule():
    _ENV.start()


def tearDownModule():
    _ENV.stop()


class NotifyTest(unittest.TestCase):
    def test_report_format_addresses_user(self):
        now = datetime(2026, 11, 22, 8, 30, tzinfo=timezone(timedelta(hours=-3)))
        report = notify.format_report({"project": "Harness", "status": "failure",
                                       "message": "*Mantenimiento diario*\n🔴 *Infra:* 1 alerta"}, now=now)
        self.assertEqual("*Reporte del harness*", report.splitlines()[0])
        self.assertIn("Señor Usuario", report)
        self.assertIn("*Estado:* 🔴 Requiere atención", report)
        self.assertIn("22/11/2026 08:30 ART", report)
        self.assertTrue(report.endswith("🔴 *Infra:* 1 alerta"))

    def test_daily_report_has_no_verbose_status_header(self):
        report = notify.format_report({"project": "Harness", "actor": "daily-summary",
                                       "status": "failure", "message": "Hola Señor Usuario, revisé las VPS."})
        self.assertEqual("*Reporte del harness*\nHola Señor Usuario, revisé las VPS.", report)

    def test_evolution_direct_routes_group_and_personal_test(self):
        class Response:
            status = 201

            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, *_):
                return json.dumps(self.payload).encode()

        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "apikey"
            key_file.write_text("private-key")
            env = {"HARNESS_NOTIFY_MODE": "evolution-direct", "HARNESS_NOTIFY_PHONE": "5493420000000",
                   "HARNESS_NOTIFY_GROUP_JID": "120363406280536831@g.us",
                   "HARNESS_NOTIFY_GROUP_SUBJECT": "Codigo y cosas",
                   "HARNESS_NOTIFY_EVO_URL": "https://example.test", "HARNESS_NOTIFY_EVO_INSTANCE": "bot",
                   "HARNESS_NOTIFY_EVO_KEY_FILE": str(key_file)}
            def reply(request, timeout=30):
                if "/group/fetchAllGroups/" in request.full_url:
                    return Response([{"id": env["HARNESS_NOTIFY_GROUP_JID"], "subject": "Codigo y cosas"}])
                recipient = json.loads(request.data)["number"]
                jid = recipient if recipient.endswith("@g.us") else recipient + "@s.whatsapp.net"
                return Response({"status": "PENDING", "key": {"id": "msg-1", "fromMe": True,
                                                               "remoteJid": jid}})

            with patch.object(notify.urllib.request, "urlopen", side_effect=reply) as open_url:
                self.assertEqual(0, notify.send_payload({"message": "Prueba"}, env))
                request = open_url.call_args.args[0]
                self.assertEqual("private-key", request.headers["Apikey"])
                group_body = json.loads(request.data)
                self.assertEqual("120363406280536831@g.us", group_body["number"])
                self.assertIn("*Reporte del harness*", group_body["text"])
                self.assertIn("Señor Usuario", group_body["text"])
                self.assertTrue(group_body["text"].endswith("Prueba"))

                self.assertEqual(0, notify.send_payload({"message": "Prueba personal"}, env, personal_test=True))
                request = open_url.call_args.args[0]
                personal_body = json.loads(request.data)
                self.assertEqual("5493420000000", personal_body["number"])
                self.assertTrue(personal_body["text"].endswith("Prueba personal"))

            class NoIdResponse(Response):
                def read(self, *_):
                    return json.dumps({"status": "PENDING", "key": {"fromMe": True}}).encode()

            with patch.object(notify.urllib.request, "urlopen", side_effect=lambda req,timeout=30:
                              reply(req,timeout) if "/group/fetchAllGroups/" in req.full_url else NoIdResponse(None)):
                self.assertEqual(1, notify.send_payload({"message": "Prueba"}, env))

            wrong = Response({"status": "PENDING", "key": {"id": "msg-1", "fromMe": True,
                                                       "remoteJid": "different@g.us"}})
            with patch.object(notify.urllib.request, "urlopen", side_effect=lambda req,timeout=30:
                              reply(req,timeout) if "/group/fetchAllGroups/" in req.full_url else wrong):
                self.assertEqual(1, notify.send_payload({"message": "Prueba"}, env))

            def renamed(request, timeout=30):
                if "/group/fetchAllGroups/" in request.full_url:
                    return Response([{"id": env["HARNESS_NOTIFY_GROUP_JID"], "subject": "Otro grupo"}])
                return reply(request, timeout)

            with patch.object(notify.urllib.request, "urlopen", side_effect=renamed) as open_url:
                self.assertEqual(1, notify.send_payload({"message": "Prueba"}, env))
                self.assertEqual(2, open_url.call_count)  # verificación del grupo + respaldo personal
                backup_body = json.loads(open_url.call_args.args[0].data)
                self.assertEqual("5493420000000", backup_body["number"])
                self.assertIn("No pude enviar este aviso al grupo", backup_body["text"])
                self.assertIn("no coinciden", backup_body["text"])
                self.assertTrue(backup_body["text"].endswith("Prueba"))

    def test_legacy_webhook_payload(self):
        payload = {"project": "Infra", "status": "failure", "message": "Alerta"}
        with patch.object(notify, "post", return_value=200) as post:
            self.assertEqual(0, notify.send_payload(payload, {"INFRA_NOTIFY_MODE": "webhook",
                                                      "INFRA_NOTIFY_WEBHOOK": "https://example.test/hook"}))
        post.assert_called_once_with("https://example.test/hook", payload, {})

    def test_generic_config_overrides_legacy(self):
        env = notify.notification_env({"INFRA_NOTIFY_MODE": "webhook", "INFRA_NOTIFY_WEBHOOK": "old",
                                       "HARNESS_NOTIFY_WEBHOOK": "new"})
        self.assertEqual("new", env["HARNESS_NOTIFY_WEBHOOK"])

    def test_dry_run_never_posts(self):
        with patch.object(notify, "post") as post:
            self.assertEqual(0, notify.send_payload({"message": "Prueba"},
                              {"INFRA_NOTIFY_MODE": "webhook", "INFRA_NOTIFY_WEBHOOK": "https://example.test"}, True))
        post.assert_not_called()

    def test_missing_config_fails_closed(self):
        with self.assertRaises(ValueError):
            notify.send_payload({"message": "Prueba"}, {})


class DailySummaryTest(unittest.TestCase):
    def test_stale_findings_are_not_reported_as_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory/infra").mkdir(parents=True)
            (root / "memory/infra/last-run.json").write_text(json.dumps({
                "run_at": "2026-11-21T01:25:32Z",
                "hosts": {"old-host": {"counts": {"alta": 2}},
                          "fresh-host": {"counts": {"alta": 0}}},
                "stale": ["old-host (8 días)"], "errors": []
            }))
            message, status = daily.build_summary(root, "2026-11-22")
            self.assertEqual("failure", status)
            self.assertNotIn("2 hallazgos altos recientes", message)
            self.assertIn("1 relevamiento vencido; 2 hallazgos altos históricos sin confirmar", message)

    def test_summarizes_today_and_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "infra/backups").mkdir(parents=True)
            (root / "memory/evidence").mkdir(parents=True)
            (root / "infra/backups/check-backups.log").write_text(
                "== 2026-11-22T12:00:00 chequeo de backups\nOK     DB a\nFALTA  DB b\n")
            (root / "memory/evidence/nightly.log").write_text(
                "== 2026-11-22T05:30:00+01:00\nevidencia: 10 ticket(s)\ncorrecciones: 0 nueva(s)\n")
            message, status = daily.build_summary(root, "2026-11-22")
            self.assertEqual("failure", status)
            self.assertIn("*Mantenimiento diario*", message)
            self.assertIn("1 correcto · 1 alerta", message)
            self.assertIn("FALTA  DB b", message)

    def test_whatsapp_summary_is_brief_and_truthful_about_tickets(self):
        detailed = "*Mantenimiento diario*\n🟢 *Backups:* 5 correctos\n🔴 *Salud y anomalías:* 7/7 VPS al día · 4 hallazgos altos recientes"
        short = daily.brief_message(detailed, "failure", tickets=[])
        self.assertTrue(short.startswith("Hola Señor Usuario,"))
        self.assertIn("revisé", short)
        self.assertIn("hallazgos", short)
        self.assertNotIn("levanté ticket", short)
        self.assertLess(len(short), 350)
        with_ticket = daily.brief_message(detailed, "failure", tickets=["MSOF-700"])
        self.assertIn("MSOF-700", with_ticket)
        self.assertIn("sprint actual", with_ticket)
        tracked = daily.brief_message(detailed, "failure", tracked=["MSOF-700"])
        self.assertIn("Seguimiento registrado: MSOF-700", tracked)
        self.assertNotIn("levanté", tracked)

    def test_ticket_candidates_only_new_high_on_maintained_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            infra = root / "memory/infra"
            infra.mkdir(parents=True)
            (infra / "inventory.json").write_text(json.dumps({"hosts": [
                {"alias": "own", "scope": "maintained"},
                {"alias": "client", "scope": "audit-only"}]}))
            (infra / "last-run.json").write_text(json.dumps({
                "run_at": datetime.now(timezone.utc).isoformat(), "hosts": {
                    "own": {"alta": ["nuevo", "anterior"]}, "client": {"alta": ["nuevo"]}}, "stale": []}))
            for alias in ("own", "client"):
                folder = infra / "runs" / alias
                folder.mkdir(parents=True)
                (folder / "01.json").write_text(json.dumps({"findings": [
                    {"severity": "alta", "finding": "anterior"}]}))
                findings = ["nuevo", "anterior"] if alias == "own" else ["nuevo"]
                (folder / "02.json").write_text(json.dumps({"findings": [
                    {"severity": "alta", "finding": value} for value in findings]}))
            self.assertEqual(["nuevo"], daily_tickets.new_high_by_host(root)["own"][0])
            self.assertNotIn("client", daily_tickets.new_high_by_host(root))

    def test_ticket_status_preserves_confirmed_creation_on_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory/infra").mkdir(parents=True)
            daily_tickets.save_status(root, "2026-11-23", ["MSOF-768"], ["MSOF-768"])
            daily_tickets.save_status(root, "2026-11-23", ["MSOF-768"], [])
            self.assertEqual((["MSOF-768"], []), daily.confirmed_tickets(root, "2026-11-23"))
            self.assertEqual(([], ["MSOF-768"]), daily.confirmed_tickets(root, "2026-11-24"))


class BackupReviewTest(unittest.TestCase):
    def test_keeps_ten_valid_automatic_dumps_and_manual_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "infra/backups/offsite/chc-prod"
            folder.mkdir(parents=True)
            for day in range(1, 13):
                with gzip.open(folder / f"chc-prod-202611{day:02d}-091501.sql.gz", "wb") as stream:
                    stream.write(b"-- Dump completed on 2026-11-22\n")
            manual = folder / "chc-prod-manual.sql.gz"
            manual.write_bytes(b"manual")
            with patch.object(backup_review, "SETS", {"CloudHubCorp": ("infra/backups/offsite/chc-prod", r"chc-prod-\d{8}-\d{6}\.sql\.gz")}):
                result = backup_review.review(root, delete=True)
            self.assertEqual(2, result[0]["rotated"])
            self.assertEqual(10, len(list(folder.glob("chc-prod-2026*.sql.gz"))))
            self.assertTrue(manual.exists())


if __name__ == "__main__":
    unittest.main()
