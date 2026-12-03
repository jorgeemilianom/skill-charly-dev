"""Evita alertas altas de seguridad cuando la evidencia no las sostiene."""
import importlib.util
import unittest
from pathlib import Path


path = Path(__file__).resolve().parents[1] / "skills/m-infra-clean/evaluate.py"
spec = importlib.util.spec_from_file_location("infra_evaluate", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class InfraEvaluateTest(unittest.TestCase):
    def test_truncated_backup_search_and_replaced_system_binary(self):
        raw = """### meta
date_utc=2026-11-23T03:00:00Z root=yes cores=2
### services
-- contenedores de DB
db|mysql:8
### anomalies
-- procesos ejecutando desde /tmp
pid=10 exe=/usr/lib/systemd/systemd-logind (deleted)
### backups
scan_truncated=yes
"""
        findings = module.evaluate(raw)["findings"]
        self.assertFalse(any(f["severity"] == "alta" for f in findings))
        self.assertTrue(any("binarios reemplazados" in f["finding"] for f in findings))
        self.assertTrue(any("Búsqueda de dumps incompleta" in f["finding"] for f in findings))

    def test_executable_in_tmp_remains_high(self):
        raw = """### meta
date_utc=2026-11-23T03:00:00Z root=yes cores=2
### anomalies
-- procesos ejecutando desde /tmp
pid=10 exe=/tmp/miner
"""
        findings = module.evaluate(raw)["findings"]
        self.assertTrue(any(f["severity"] == "alta" and "temporales" in f["finding"]
                            for f in findings))


if __name__ == "__main__":
    unittest.main()
