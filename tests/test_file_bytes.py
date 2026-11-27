"""Byte-exact downloads; disposable paths and authenticated loopback only.

Unit fixtures forbid config/process/network access. Integration fixtures use an
endpoint-checked local HTTP server, never a real target or GUI. Explicit write_text
guards catch newline translation regressions even on POSIX hosts.
"""
import base64
import contextlib
import io
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import remotepaw


CASES = (
    ("utf8-lf", b"first\nsecond\n"),
    ("utf8-crlf", b"first\r\nsecond\r\n"),
    ("utf8-mixed-unicode", "中文\n雪人☃\r\ncafé 🙂\rlast".encode("utf-8")),
    ("utf8-bom", b"\xef\xbb\xbf" + "带 BOM\r\nnext\n".encode("utf-8")),
    ("empty", b""),
    ("binary", b"\x00\xff\xfe\x80\r\n\n\x00"),
)


class FileBytesTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))

        # A forgotten mock must fail before it can read actual credentials,
        # contact even a loopback target, or start any child process.
        for name in ("get_target", "load_config", "rpc", "save_config"):
            self.stack.enter_context(mock.patch.object(
                remotepaw, name,
                side_effect=AssertionError("unexpected real remotepaw." + name)))
        for name in ("socket", "create_connection", "getaddrinfo", "socketpair"):
            if hasattr(socket, name):
                self.stack.enter_context(mock.patch.object(
                    socket, name,
                    side_effect=AssertionError("unexpected socket." + name)))
        for name in ("Popen", "run", "call", "check_call", "check_output",
                     "getoutput", "getstatusoutput"):
            self.stack.enter_context(mock.patch.object(
                subprocess, name,
                side_effect=AssertionError("unexpected subprocess." + name)))
        for name in ("system", "popen", "posix_spawn", "posix_spawnp",
                     "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
                     "spawnve", "spawnvp", "spawnvpe"):
            if hasattr(os, name):
                self.stack.enter_context(mock.patch.object(
                    os, name,
                    side_effect=AssertionError("unexpected os." + name)))
        for name, value in (("CONF_DIR", self.root / "unused-config"),
                            ("CONF_FILE", self.root / "unused-config" / "config.json"),
                            ("TOKEN_FILE", self.root / "unused-config" / "server_token")):
            self.stack.enter_context(mock.patch.object(remotepaw, name, value))

    def _read_response(self, raw):
        source = self.root / "source.bin"
        source.write_bytes(raw)
        return remotepaw.api_read(None, {"path": str(source)})

    def test_api_read_preserves_utf8_and_binary_bytes(self):
        for label, raw in CASES:
            with self.subTest(content=label):
                response = self._read_response(raw)
                self.assertTrue(response["ok"])
                self.assertEqual(response["size"], len(raw))
                if label == "binary":
                    self.assertEqual(response["kind"], "binary")
                    restored = base64.b64decode(response["data"])
                else:
                    self.assertEqual(response["kind"], "text")
                    restored = response["data"].encode("utf-8")
                self.assertEqual(restored, raw)

    def _download(self, entrypoint, raw, overwrite, forbid_text=False):
        response = self._read_response(raw)
        destination = self.root / "download.bin"
        if destination.exists():
            destination.unlink()
        if overwrite:
            # Longer old content also detects accidental appending/no truncation.
            destination.write_bytes(b"OLD CONTENT MUST DISAPPEAR\r\n" * 20)
        remote = "/mock-only/payload.bin"
        target = {"name": "mock-only", "cwd": "/mock-only/cwd"}
        expected_routes = ["/read"] if entrypoint == "read" else ["/stat", "/read"]
        calls = []

        def fake_rpc(actual_target, route, payload, **kwargs):
            self.assertIs(actual_target, target)
            self.assertLess(len(calls), len(expected_routes), "unexpected RPC")
            self.assertEqual(route, expected_routes[len(calls)])
            calls.append(route)
            expected_payload = {"path": remote, "cwd": target["cwd"]}
            if route == "/read" and entrypoint != "read":
                expected_payload["force"] = True
            self.assertEqual(payload, expected_payload)
            if route == "/stat":
                return {"ok": True, "exists": True, "dir": False,
                        "path": remote, "size": len(raw)}
            return dict(response, path=remote)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(remotepaw, "rpc", side_effect=fake_rpc))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            if forbid_text:
                stack.enter_context(mock.patch.object(
                    Path, "write_text",
                    side_effect=AssertionError("downloads must use byte-oriented I/O")))
            if entrypoint == "mcp":
                result = remotepaw.mcp_call(target, {
                    "name": "remotepaw_pull",
                    "arguments": {"remote": remote, "local": str(destination)},
                })
                self.assertFalse(result.get("isError", False), result)
            else:
                args = SimpleNamespace(path=remote, output=str(destination),
                                       remote=remote, local=str(destination), all=False)
                get_target = stack.enter_context(mock.patch.object(
                    remotepaw, "get_target", return_value=target))
                command = remotepaw.cmd_read if entrypoint == "read" else remotepaw.cmd_pull
                self.assertEqual(command(args), 0)
                get_target.assert_called_once_with(args)
        self.assertEqual(calls, expected_routes)
        self.assertEqual(destination.read_bytes(), raw)

    def _check_matrix(self, entrypoint, forbid_text=False):
        for label, raw in CASES:
            for overwrite in (False, True):
                with self.subTest(content=label, overwrite=overwrite):
                    self._download(entrypoint, raw, overwrite, forbid_text)

    def test_cli_read_output_is_byte_exact_including_overwrite(self):
        self._check_matrix("read")

    def test_cli_single_file_pull_is_byte_exact_including_overwrite(self):
        self._check_matrix("pull")

    def test_mcp_single_file_pull_is_byte_exact_including_overwrite(self):
        self._check_matrix("mcp")

    def test_cli_read_output_never_uses_write_text(self):
        self._check_matrix("read", forbid_text=True)

    def test_cli_single_file_pull_never_uses_write_text(self):
        self._check_matrix("pull", forbid_text=True)

    def test_mcp_single_file_pull_never_uses_write_text(self):
        self._check_matrix("mcp", forbid_text=True)


class TransferLoopbackTests(unittest.TestCase):
    """Actual CLI/MCP -> authenticated HTTP -> temporary files; no real targets."""

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for name in ("load_config", "save_config"):
            self.stack.enter_context(mock.patch.object(
                remotepaw, name, side_effect=AssertionError("unexpected config access")))
        self.stack.enter_context(mock.patch.object(
            subprocess, "Popen", side_effect=AssertionError("unexpected process")))
        self.server = remotepaw.PortalServer(
            ("127.0.0.1", 0), remotepaw.Handler,
            "loopback-transfer-test-token", "utf-8", False, False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.stack.callback(self._stop_server)
        self.target = {"name": "loopback", "host": "127.0.0.1",
                       "port": self.server.server_port,
                       "token": "loopback-transfer-test-token", "cwd": None}
        original_connection = remotepaw.http.client.HTTPConnection

        def loopback_only(host, port, **kwargs):
            self.assertEqual((host, port), ("127.0.0.1", self.server.server_port))
            return original_connection(host, port, **kwargs)

        self.stack.enter_context(mock.patch.object(
            remotepaw.http.client, "HTTPConnection", side_effect=loopback_only))
        self.stack.enter_context(mock.patch.object(
            remotepaw, "get_target", return_value=self.target))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "empty" / "nested").mkdir(parents=True)
        self.payloads = {"text.txt": b"\xef\xbb\xbfLF\nCRLF\r\nlast\r",
                         "binary.bin": b"\x00\xff\xfe\r\n\n"}
        for name, raw in self.payloads.items():
            (self.source / name).write_bytes(raw)
        (self.source / ".DS_Store").write_bytes(b"excluded")

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def assert_tree(self, root):
        for name, raw in self.payloads.items():
            self.assertEqual((root / name).read_bytes(), raw)
        self.assertTrue((root / "empty" / "nested").is_dir())
        self.assertFalse((root / ".DS_Store").exists())

    def test_cli_push_pull_and_single_file_saves_over_real_http(self):
        remote = self.root / "server-tree"
        self.assertEqual(remotepaw.cmd_push(SimpleNamespace(
            local=str(self.source), dest=str(remote), all=False)), 0)
        self.assert_tree(remote)
        local = self.root / "client-tree"
        self.assertEqual(remotepaw.cmd_pull(SimpleNamespace(
            remote=str(remote), local=str(local), all=False)), 0)
        self.assert_tree(local)
        for name, raw in self.payloads.items():
            for operation in ("pull", "read"):
                output = self.root / (operation + "-" + name)
                if operation == "pull":
                    remotepaw.cmd_pull(SimpleNamespace(
                        remote=str(remote / name), local=str(output), all=False))
                else:
                    remotepaw.cmd_read(SimpleNamespace(
                        path=str(remote / name), output=str(output)))
                self.assertEqual(output.read_bytes(), raw)

    def test_mcp_push_pull_over_real_http(self):
        remote = self.root / "mcp-server-tree"
        local = self.root / "mcp-client-tree"
        for name, arguments in (
            ("remotepaw_push", {"local": str(self.source), "dest": str(remote)}),
            ("remotepaw_pull", {"remote": str(remote), "local": str(local)}),
        ):
            result = remotepaw.mcp_call(self.target, {
                "name": name, "arguments": arguments})
            self.assertFalse(result.get("isError", False), result)
        self.assert_tree(remote)
        self.assert_tree(local)


if __name__ == "__main__":
    unittest.main()
