"""Тесты Basic-авторизации веб-интерфейса (стандартная библиотека)."""

import base64
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402


def make_handler(auth_header: str | None = None, token: str | None = None):
    handler = object.__new__(server.Handler)
    handler.headers = {}
    if auth_header:
        handler.headers["Authorization"] = auth_header
    if token:
        handler.headers["X-Tamagotchi-Token"] = token
    handler.wfile = io.BytesIO()
    handler.status = None
    handler.sent_headers = []
    handler.send_response = lambda status: setattr(handler, "status", status)
    handler.send_header = lambda name, value: handler.sent_headers.append((name, value))
    handler.end_headers = lambda: None
    return handler


def basic(user: str, password: str) -> str:
    raw = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return "Basic " + raw


class BasicAuthTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.object(server, "TAMA_USER", ""), patch.object(server, "TAMA_PASSWORD", ""):
            handler = make_handler()
            self.assertTrue(handler._basic_authorized())
            self.assertEqual(handler._auth_headers(), {})

    def test_valid_and_invalid_credentials(self):
        with patch.object(server, "TAMA_USER", "h4ck3r"), \
             patch.object(server, "TAMA_PASSWORD", "s3cret"):
            self.assertTrue(make_handler(basic("h4ck3r", "s3cret"))._basic_authorized())
            self.assertFalse(make_handler()._basic_authorized())
            self.assertFalse(make_handler(basic("h4ck3r", "wrong"))._basic_authorized())
            self.assertFalse(make_handler(basic("other", "s3cret"))._basic_authorized())
            self.assertFalse(make_handler("Basic not-base64!")._basic_authorized())

    def test_unauthorized_response_has_browser_prompt_header(self):
        with patch.object(server, "TAMA_USER", "h4ck3r"), \
             patch.object(server, "TAMA_PASSWORD", "s3cret"):
            handler = make_handler()
            handler._check_access({})
            self.assertEqual(handler.status, 401)
            headers = dict(handler.sent_headers)
            self.assertIn("WWW-Authenticate", headers)
            self.assertIn("Basic realm=", headers["WWW-Authenticate"])
            self.assertIn('charset="UTF-8"', headers["WWW-Authenticate"])

    def test_api_token_still_works_with_basic_auth(self):
        with patch.object(server, "TAMA_USER", "h4ck3r"), \
             patch.object(server, "TAMA_PASSWORD", "s3cret"), \
             patch.object(server, "TOKEN", "api-token"):
            handler = make_handler(basic("h4ck3r", "s3cret"), token="api-token")
            self.assertTrue(handler._check_access({}))
            bad = make_handler(basic("h4ck3r", "s3cret"))
            self.assertFalse(bad._check_access({}))


if __name__ == "__main__":
    unittest.main()
