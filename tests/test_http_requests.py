"""Request framing tests and loopback-only dispatch checks (no commands/GUI)."""
import http.client
import io
import json
import socket
import threading
import unittest
from email.message import Message
from unittest import mock

import portal


class BodyTests(unittest.TestCase):
    def read_body(self, headers, body=b""):
        handler = object.__new__(portal.Handler)
        handler.headers = Message()
        for name, value in headers:
            handler.headers[name] = value
        handler.rfile = io.BytesIO(body)
        return handler._read_body()

    def test_empty_and_valid_body(self):
        self.assertEqual(self.read_body([]), b"")
        self.assertEqual(self.read_body([("Content-Length", "0")]), b"")
        self.assertEqual(self.read_body([("Content-Length", " 2 ")], b"{}"), b"{}")

    def test_ambiguous_or_invalid_framing_is_rejected(self):
        cases = [[("Content-Length", value)] for value in ("-1", "+2", "abc", "", "2, 2")]
        cases += [[("Content-Length", "2"), ("Content-Length", "2")],
                  [("Transfer-Encoding", "chunked")],
                  [("Transfer-Encoding", "identity"), ("Content-Length", "2")],
                  [("Content-Length", str(portal.MAX_BODY + 1))]]
        for headers in cases:
            with self.subTest(headers=headers):
                with self.assertRaises(ValueError):
                    self.read_body(headers, b"{}")

    def test_truncated_body_is_rejected_even_if_json_is_valid(self):
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.read_body([("Content-Length", "10")], b"{}")


class HTTPDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = "loopback-test-token-1234"
        cls.server = portal.PortalServer(("127.0.0.1", 0), portal.Handler,
                                         cls.token, "utf-8", False, False)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, raw, headers=None, half_close=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            fields = {"X-Portal-Token": self.token}
            fields.update(headers or {})
            conn.request("POST", "/test-only", body=raw, headers=fields)
            if half_close:
                conn.sock.shutdown(socket.SHUT_WR)
            response = conn.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            conn.close()

    def test_non_object_or_invalid_json_never_reaches_route(self):
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            for body in (b"[]", b"null", b"42", b'"text"', b"{", b"\xff"):
                with self.subTest(body=body):
                    self.assertEqual(self.request(body)[0], 400)
        route.assert_not_called()

    def test_truncated_request_never_reaches_route(self):
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            status, _ = self.request(b"{}", {"Content-Length": "10"}, half_close=True)
        self.assertEqual(status, 400)
        route.assert_not_called()

    def test_valid_utf8_object_reaches_route(self):
        route = mock.Mock(return_value={"ok": True})
        value = {"text": "中文"}
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            self.assertEqual(self.request(json.dumps(value, ensure_ascii=False).encode("utf-8"))[0], 200)
        self.assertEqual(route.call_args[0][1], value)

    def test_authentication_still_precedes_dispatch(self):
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            self.assertEqual(self.request(b"{}", {"X-Portal-Token": "wrong"})[0], 401)
        route.assert_not_called()


if __name__ == "__main__":
    unittest.main()
