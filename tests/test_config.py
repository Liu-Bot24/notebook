"""Isolated checks for operator settings and first-run setup."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.settings import client_ip, labels, load_settings, origin
from ipaddress import ip_network


class Settings(unittest.TestCase):
    def test_origin(self):
        self.assertEqual(origin("https://notes.example.org:8043"), "https://notes.example.org:8043")
        for value in ("https://a@b", "https://example.org/notes", "https://a\nb", "https://b?a", "file:///tmp"):
            with self.assertRaises(ValueError):
                origin(value)

    def test_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.env"
            path.write_text("# keys\nNOTEBOOK_PORT=5543\nNOTEBOOK_SOURCE_LABELS={\"voice\":\"语音\"}\n", encoding="utf8")
            with patch.dict(os.environ, {"NOTEBOOK_CONFIG_FILE": str(path), "NOTEBOOK_PORT": "8123"}, clear=True):
                load_settings()
                self.assertEqual(os.environ["NOTEBOOK_PORT"], "8123")
                self.assertEqual(labels(os.environ["NOTEBOOK_SOURCE_LABELS"])["voice"], "语音")
                for text in ("PATH=other", "NOTEBOOK_PORRT=123", "NOTEBOOK_PORT=1\nNOTEBOOK_PORT=2"):
                    path.write_text(text)
                    with self.assertRaises(ValueError):
                        load_settings()

    def test_forwarded_ip(self):
        nets = [ip_network("127.0.0.1/32")]
        headers = {"X-Real-IP": "192.0.2.3", "X-CDN-IP": "2001:db8::2"}
        for peer, net, expected in [("127.0.0.1", [], "127.0.0.1"), ("192.0.2.5", nets, "192.0.2.5"),
                                    ("127.0.0.1", nets, "192.0.2.3")]:
            self.assertEqual(client_ip(peer, headers, net, "X-Real-IP"), expected)
        self.assertEqual(client_ip("127.0.0.1", headers, nets, "X-CDN-IP"), "2001:db8::2")
        self.assertEqual(client_ip("127.0.0.1", headers, nets, "X-CDN-IP, X-Real-IP"), "2001:db8::2")
        self.assertEqual(client_ip("127.0.0.1", headers, nets, "Absent, X-Real-IP"), "192.0.2.3")
        self.assertEqual(client_ip("127.0.0.1", {"X-Real-IP": "invalid"}, nets, "X-Real-IP"), "127.0.0.1")

    def test_init_never_overwrites(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("NOTEBOOK_")}
        with tempfile.TemporaryDirectory() as tmp:
            env["NOTEBOOK_DATA_DIR"] = tmp
            # Avoid an interactive password prompt even when running in a terminal.
            code = """import sys,runpy
from unittest.mock import patch
sys.argv=['server.py', 'init']
with patch('builtins.input',return_value='tester'), patch('getpass.getpass',return_value='local-test-only'):
    runpy.run_path('server.py', run_name='__main__')
"""
            def init():
                return subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env, capture_output=True)
            self.assertEqual(init().returncode, 0)
            auth = Path(tmp, "auth.json").read_bytes()
            self.assertNotIn(b"local-test-only", auth)
            self.assertNotEqual(init().returncode, 0)
            self.assertEqual(Path(tmp, "auth.json").read_bytes(), auth)
            health = subprocess.check_output([sys.executable, "-B", "server.py", "check-config"], cwd=ROOT, env=env)
            self.assertEqual(health.strip(), b"http://127.0.0.1:4327/healthz")


if __name__ == "__main__":
    unittest.main()
