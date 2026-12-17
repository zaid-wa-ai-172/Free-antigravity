"""Verify that only the selected ingress is served and keys stay local."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from antigravity_free import providers, server


class ServerTests(unittest.TestCase):
    def test_child_environment_keeps_upstream_keys_private(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "secret", "CUSTOM_KEY": "secret"}):
            child = providers.client_env("CUSTOM_KEY")
        self.assertNotIn("GROQ_API_KEY", child)
        self.assertNotIn("CUSTOM_KEY", child)

    def test_requires_local_token_and_excludes_other_protocol(self):
        proxy = server.serve_in_thread(server.Config(client_token="test-only"), 0)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        url = "http://127.0.0.1:%d" % proxy.server_port
        for path, headers, status in (
            ("/v1beta/models/stub-model:generateContent", {}, 401),
            ("/v1/responses", {"Authorization": "Bearer test-only"}, 404),
        ):
            with self.subTest(path=path), self.assertRaises(HTTPError) as result:
                urlopen(Request(url + path, data=b"{}", headers=headers), timeout=3)
            self.assertEqual(result.exception.code, status)
            result.exception.close()
