import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import projects  # noqa: E402


class ResolveAssigneeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / 'memory').mkdir()
        self.env = {k: os.environ.get(k) for k in ('WS', 'PROJECTS_SELF_EMAIL')}
        os.environ['WS'] = str(self.ws)
        os.environ.pop('PROJECTS_SELF_EMAIL', None)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_me_usa_self_email_del_perfil(self):
        (self.ws / 'memory' / 'user_profile.json').write_text(
            json.dumps({'communication': {'self_email': 'dueno@example.com'}}))
        self.assertEqual(projects.resolve_assignee('me'), 'dueno@example.com')
        self.assertEqual(projects.resolve_assignee(' ME '), 'dueno@example.com')

    def test_env_tiene_prioridad(self):
        os.environ['PROJECTS_SELF_EMAIL'] = 'otro@example.com'
        self.assertEqual(projects.resolve_assignee('me'), 'otro@example.com')

    def test_otros_valores_pasan_sin_cambios(self):
        for v in (None, '27', 'x@example.com', 'unassigned'):
            self.assertEqual(projects.resolve_assignee(v), v)

    def test_me_sin_email_falla_claro(self):
        with self.assertRaises(projects.ConfigError):
            projects.resolve_assignee('me')


if __name__ == '__main__':
    unittest.main()
