import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from antigravity_free.cli import build_parser
from antigravity_free.dashboard import COMMAND, DEFAULT_PORT, cmd_dashboard, make_dashboard
from antigravity_free.providers import PROVIDERS


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.server = make_dashboard(0)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method='GET', **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)
        try:
            conn.request(method, path, headers=headers)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_cli_wiring_and_loopback(self):
        args = build_parser().parse_args(['dashboard', '--no-open'])
        self.assertEqual(args.func, cmd_dashboard)
        self.assertEqual(args.port, DEFAULT_PORT)
        self.assertTrue(args.no_open)
        self.assertEqual(self.server.server_address[0], '127.0.0.1')

    def test_page_and_assets(self):
        for path, mime, marker in [
            ('/', 'text/html', COMMAND.encode()),
            ('/dashboard.css', 'text/css', b'.panel'),
            ('/dashboard.js', 'text/javascript', b'updateCommand'),
        ]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertTrue(headers['Content-Type'].startswith(mime))
                self.assertIn(marker, body)
                self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_catalog_matches_launcher(self):
        status, _, body = self.request('/catalog.json')
        self.assertEqual(status, 200)
        catalog = json.loads(body)
        self.assertEqual(catalog['command'], COMMAND)
        entries = {p['id']: p for p in catalog['providers']}
        self.assertEqual(set(entries), set(PROVIDERS))
        for key, spec in PROVIDERS.items():
            self.assertEqual(entries[key]['models'], list(spec.models))
            self.assertEqual(entries[key]['key_env'], spec.key_env)
            self.assertEqual(entries[key]['base_url'], spec.base_url)

    def test_no_writable_or_remote_host_routes(self):
        self.assertEqual(self.request('/catalog.json', Host='outside.invalid')[0], 403)
        self.assertEqual(self.request('/../../.env')[0], 404)
        self.assertEqual(self.request('/catalog.json', method='POST')[0], 501)
