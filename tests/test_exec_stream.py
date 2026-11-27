"""Execution stream contract; no network, user config or subprocesses required."""
import contextlib
import io
import json
import unittest
from unittest import mock

import portal


TARGET = {"host": "127.0.0.1", "port": 1, "token": "test-token-not-used"}


class ExecStreamTests(unittest.TestCase):
    def connection(self, lines=(), status=200):
        response = mock.MagicMock()
        response.status = status
        response.__iter__.return_value = iter(lines)
        response.read.return_value = b"error"
        conn = mock.Mock()
        conn.getresponse.return_value = response
        return conn

    def test_success_and_nonzero_exit_are_preserved(self):
        for code in (0, 7, 124, -9):
            with self.subTest(code=code):
                conn = self.connection([
                    b'\n', b'{"t":"start","pid":123}\n',
                    b'{"t":"out","d":"hello"}\n',
                    b'{"t":"err","d":"warning"}\n',
                    json.dumps({"t": "exit", "code": code, "ms": 10}).encode(),
                ])
                with mock.patch.object(portal, "_conn", return_value=conn):
                    self.assertEqual(portal.collect_exec(TARGET, "ignored"),
                                     (code, "hello", "warning"))
                conn.close.assert_called_once()

    def test_incomplete_or_invalid_stream_is_not_success(self):
        cases = [[], [b'{"t":"out","d":"partial"}\n'],
                 [b'{"t":"exit",'], [b'\xff\n'], [b'[]\n'],
                 [b'null\n'], [b'{}\n'], [b'{"t":"out","d":123}\n'],
                 [b'{"t":"exit"}\n'], [b'{"t":"exit","code":false}\n'],
                 [b'{"t":"exit","code":"0"}\n']]
        for lines in cases:
            with self.subTest(lines=lines):
                conn = self.connection(lines)
                with mock.patch.object(portal, "_conn", return_value=conn):
                    with self.assertRaises(portal.PortalError):
                        portal.collect_exec(TARGET, "ignored")
                conn.close.assert_called_once()

    def test_cli_does_not_print_json_success_on_partial_output(self):
        conn = self.connection([b'{"t":"out","d":"partial"}\n'])
        output = io.StringIO()
        with mock.patch.object(portal, "_conn", return_value=conn):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    portal.stream_exec(TARGET, "ignored", None, 0, None, True)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(output.getvalue(), "")

    def test_output_remains_incremental(self):
        conn = self.connection([b'{"t":"out","d":"first"}\n'])
        with mock.patch.object(portal, "_conn", return_value=conn):
            events = portal._exec_events(TARGET, {})
            self.assertEqual(next(events)["d"], "first")
            with self.assertRaises(portal.PortalError):
                next(events)
        conn.close.assert_called_once()

    def test_server_refusal_and_http_errors(self):
        conn = self.connection([b'{"ok":false,"error":"refused"}\n'])
        with mock.patch.object(portal, "_conn", return_value=conn):
            with self.assertRaisesRegex(portal.PortalError, "refused"):
                portal.collect_exec(TARGET, "ignored")
        conn.close.assert_called_once()
        for status in (401, 500):
            conn = self.connection(status=status)
            with mock.patch.object(portal, "_conn", return_value=conn):
                with self.assertRaises(portal.PortalError):
                    portal.collect_exec(TARGET, "ignored")
            conn.close.assert_called_once()

    def test_network_errors_are_portal_errors_and_close_connection(self):
        for stage in ("request", "getresponse", "read"):
            with self.subTest(stage=stage):
                conn = self.connection()
                if stage == "read":
                    conn.getresponse.return_value.__iter__.side_effect = ConnectionResetError()
                else:
                    getattr(conn, stage).side_effect = ConnectionResetError()
                with mock.patch.object(portal, "_conn", return_value=conn):
                    with self.assertRaisesRegex(portal.PortalError, "未知"):
                        portal.collect_exec(TARGET, "ignored")
                conn.close.assert_called_once()

    def test_consumer_cancellation_closes_connection(self):
        conn = self.connection([b'{"t":"out","d":"first"}\n'])
        with mock.patch.object(portal, "_conn", return_value=conn):
            events = portal._exec_events(TARGET, {})
            next(events)
            events.close()
        conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
