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


class TokenHeaderTests(unittest.TestCase):
    # Entirely synthetic values: no environment, configuration, or real transport.
    invalid_tokens = (None, False, 7, [], {}, b"synthetic-token", "", " ", "\t",
                      "SECRET_FIXTURE_中文", "SECRET_FIXTURE_é",
                      "SECRET_FIXTURE_\r\nInjected: yes", "SECRET_FIXTURE_\x00",
                      "SECRET_FIXTURE_\x1f", "SECRET_FIXTURE_\x7f",
                      "SECRET_FIXTURE_ space", "SECRET_FIXTURE_\tgap")

    def test_token_header_safety_requires_nonempty_printable_nonwhitespace_ascii(self):
        for token in self.invalid_tokens:
            with self.subTest(token=token):
                self.assertIs(portal._token_is_header_safe(token), False)
        for token in ("a", "legacy-short", "".join(chr(i) for i in range(33, 127))):
            with self.subTest(token=token):
                self.assertIs(portal._token_is_header_safe(token), True)

    def test_client_headers_reject_invalid_or_missing_tokens_generically(self):
        messages = set()
        for target in ({}, *({"token": token} for token in self.invalid_tokens)):
            with self.subTest(target=target):
                with self.assertRaises(portal.PortalError) as raised:
                    portal._headers(target)
                message = str(raised.exception)
                self.assertTrue(message)
                self.assertNotIn("SECRET_FIXTURE", message)
                messages.add(message)
        self.assertEqual(len(messages), 1, "invalid tokens must have one generic error")
        for token in ("a", "legacy-short", "!~AZ09_-.+/="):
            with self.subTest(valid_token=token):
                headers = portal._headers({"token": token})
                self.assertEqual(headers["X-RemotePaw-Token"], token)
                self.assertEqual(headers["X-Portal-Token"], token)

    def test_rpc_and_exec_validate_token_before_constructing_connection(self):
        with mock.patch.object(portal, "_conn", side_effect=AssertionError("no connection allowed")) as conn:
            for token in self.invalid_tokens:
                target = {"host": "unused.invalid", "port": 1, "token": token}
                for transport in ("rpc", "exec_events"):
                    with self.subTest(token=token, transport=transport):
                        with self.assertRaises(portal.PortalError) as raised:
                            if transport == "rpc":
                                portal.rpc(target, "/test-only", {})
                            else:
                                list(portal._exec_events(target, {}))
                        self.assertNotIn("SECRET_FIXTURE", str(raised.exception))
                        conn.assert_not_called()

    def test_object_created_server_with_unicode_token_denies_before_body_or_route(self):
        server = object.__new__(portal.PortalServer)
        server.token = "SECRET_FIXTURE_configured_中文"
        handler = object.__new__(portal.Handler)
        handler.server = server
        handler.path = "/test-only"
        handler._json = mock.Mock()
        handler._read_body = mock.Mock(side_effect=AssertionError("must not read body"))
        route = mock.Mock(side_effect=AssertionError("must not dispatch"))
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            for supplied in ("synthetic-ascii-token", server.token):
                with self.subTest(supplied=supplied):
                    handler.headers = Message()
                    handler.headers["X-RemotePaw-Token"] = supplied
                    handler._json.reset_mock()
                    handler.do_POST()
                    handler._json.assert_called_once()
                    self.assertEqual(handler._json.call_args.args[1], 401)
        handler._read_body.assert_not_called()
        route.assert_not_called()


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

    def request(self, raw, headers=None, half_close=False, default_token=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            fields = {"X-Portal-Token": self.token} if default_token else {}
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

    def test_invalid_auth_headers_deny_before_body_and_correct_request_still_works(self):
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            for name in ("X-RemotePaw-Token", "X-Portal-Token", "Authorization"):
                for invalid in ("bad-é-token", "bad-\x00-token", "bad-\x01-token",
                                "bad-\x1f-token", "bad-\x7f-token", "bad- space", "bad-\tgap"):
                    value = "Bearer " + invalid if name == "Authorization" else invalid
                    with self.subTest(header=name, value=value):
                        route.reset_mock()
                        with mock.patch.object(portal.Handler, "_read_body",
                                               side_effect=AssertionError("must not read body")) as read_body:
                            status, _ = self.request(b"not JSON", {name: value}, default_token=False)
                        self.assertEqual(status, 401)
                        read_body.assert_not_called()
                        route.assert_not_called()
                        self.assertEqual(self.request(b"{}")[0], 200)
                        route.assert_called_once()

    def test_all_auth_schemes_and_modern_legacy_bearer_precedence(self):
        modern, legacy, bearer = "X-RemotePaw-Token", "X-Portal-Token", "Authorization"
        cases = (
            ({modern: self.token}, 200),
            ({legacy: self.token}, 200),
            ({bearer: "Bearer " + self.token}, 200),
            ({modern: self.token, legacy: "wrong", bearer: "Bearer wrong"}, 200),
            ({legacy: self.token, bearer: "Bearer wrong"}, 200),
            ({modern: "wrong", legacy: self.token, bearer: "Bearer " + self.token}, 401),
            ({modern: "bad-é", legacy: self.token, bearer: "Bearer " + self.token}, 401),
            ({legacy: "wrong", bearer: "Bearer " + self.token}, 401),
        )
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            for headers, expected in cases:
                with self.subTest(headers=headers):
                    route.reset_mock()
                    self.assertEqual(self.request(b"{}", headers, default_token=False)[0], expected)
                    if expected == 200:
                        route.assert_called_once()
                    else:
                        route.assert_not_called()

    def test_authentication_still_precedes_dispatch(self):
        route = mock.Mock(return_value={"ok": True})
        with mock.patch.dict(portal.ROUTES, {"/test-only": route}):
            self.assertEqual(self.request(b"{}", {"X-Portal-Token": "wrong"})[0], 401)
        route.assert_not_called()


if __name__ == "__main__":
    unittest.main()
