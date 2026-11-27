"""Byte-exact downloads; disposable paths and authenticated loopback only.

Unit fixtures forbid config/process/network access. Integration fixtures use an
endpoint-checked local HTTP server, never a real target or GUI. Explicit write_text
guards catch newline translation regressions even on POSIX hosts.
"""
import base64
import contextlib
import io
import ntpath
import os
from pathlib import Path, PureWindowsPath
import socket
import subprocess
import tarfile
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


WINDOWS_INVALID_BASENAMES = (
    "bad:name", "CON", "trailing.", "space ", "bad?name",
    "CONIN$", "CONOUT$", "CON .txt", "COM¹.txt", "LPT²",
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

    @contextlib.contextmanager
    def _local_cwd(self, directory):
        previous = os.getcwd()
        os.chdir(str(directory))
        try:
            yield
        finally:
            os.chdir(previous)

    def _destination_pull(self, entrypoint, remote, local=None, resolved=None,
                          is_dir=False, expect_error=False, raw=b"\x00\xff\r\n\n"):
        target = {"name": "mock-only", "cwd": "/mock-only/cwd"}
        response = self._read_response(raw)
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tf:
            member = tarfile.TarInfo("inside.bin")
            member.size = len(raw)
            tf.addfile(member, io.BytesIO(raw))
        expected = ["/stat"]
        if not expect_error:
            expected.append("/untar" if is_dir else "/read")
        calls = []

        def fake_rpc(actual_target, route, payload, **kwargs):
            self.assertIs(actual_target, target)
            self.assertLess(len(calls), len(expected), "unexpected download RPC")
            self.assertEqual(route, expected[len(calls)])
            calls.append(route)
            self.assertEqual(payload["path"], remote)
            self.assertEqual(payload["cwd"], target["cwd"])
            if route == "/stat":
                result = {"ok": True, "exists": True, "dir": is_dir}
                if resolved is not None:
                    result["path"] = resolved
                return result
            if route == "/untar":
                return {"ok": True, "path": resolved or remote, "files": 1,
                        "data": base64.b64encode(archive.getvalue()).decode("ascii")}
            return dict(response, path=resolved or remote)

        with mock.patch.object(remotepaw, "rpc", side_effect=fake_rpc), \
                contextlib.redirect_stdout(io.StringIO()):
            if entrypoint == "cli":
                args = SimpleNamespace(remote=remote, local=local, all=False)
                with mock.patch.object(remotepaw, "get_target", return_value=target):
                    if expect_error:
                        with self.assertRaises(remotepaw.PortalError):
                            remotepaw.cmd_pull(args)
                    else:
                        self.assertEqual(remotepaw.cmd_pull(args), 0)
            else:
                arguments = {"remote": remote}
                if local is not None:
                    arguments["local"] = local
                result = remotepaw.mcp_call(target, {
                    "name": "remotepaw_pull", "arguments": arguments})
                self.assertEqual(bool(result.get("isError")), expect_error, result)
        self.assertEqual(calls, expected)
        return raw

    def test_pull_defaults_use_remote_path_flavour_not_client_os(self):
        paths = (r"C:\work\payload.bin", "C:/work/payload.bin",
                 r"\\server\share\payload.bin", "//server/share/payload.bin",
                 r"relative\payload.bin", "relative/payload.bin",
                 "/srv/work/payload.bin")
        for entrypoint in ("cli", "mcp"):
            for index, remote in enumerate(paths):
                with self.subTest(entrypoint=entrypoint, remote=remote):
                    working = self.root / (entrypoint + str(index))
                    working.mkdir()
                    with self._local_cwd(working):
                        raw = self._destination_pull(entrypoint, remote)
                    self.assertEqual((working / "payload.bin").read_bytes(), raw)
                    self.assertEqual([p.name for p in working.iterdir()], ["payload.bin"])

    def test_pull_default_prefers_server_resolved_stat_path(self):
        paths = ((".", r"C:\work\resolved.bin", "resolved.bin"),
                 ("..", "/srv/parent.bin", "parent.bin"),
                 ("alias.bin", "/srv/canonical.bin", "canonical.bin"))
        for entrypoint in ("cli", "mcp"):
            for index, (remote, resolved, basename) in enumerate(paths):
                with self.subTest(entrypoint=entrypoint, remote=remote, resolved=resolved):
                    working = self.root / (entrypoint + str(index))
                    working.mkdir()
                    with self._local_cwd(working):
                        raw = self._destination_pull(entrypoint, remote, resolved=resolved)
                    self.assertEqual((working / basename).read_bytes(), raw)
                    self.assertEqual([p.name for p in working.iterdir()], [basename])

    def test_pull_file_into_existing_directory_preserves_bytes_and_overwrites(self):
        for entrypoint in ("cli", "mcp"):
            for label, raw in CASES:
                with self.subTest(entrypoint=entrypoint, content=label):
                    local = self.root / (entrypoint + label)
                    local.mkdir()
                    output = local / "payload.bin"
                    output.write_bytes(b"OLD CONTENT" * 100)
                    self._destination_pull(entrypoint, "alias", str(local),
                                           resolved=r"C:\work\payload.bin", raw=raw)
                    self.assertEqual(output.read_bytes(), raw)
                    self.assertEqual([p.name for p in local.iterdir()], ["payload.bin"])

    def test_pull_directory_explicit_local_merges_contents_without_extra_basename(self):
        for entrypoint in ("cli", "mcp"):
            with self.subTest(entrypoint=entrypoint):
                local = self.root / entrypoint
                local.mkdir()
                (local / "keep.bin").write_bytes(b"retained")
                raw = self._destination_pull(entrypoint, "/srv/remote-tree", str(local),
                                             is_dir=True)
                self.assertEqual((local / "inside.bin").read_bytes(), raw)
                self.assertEqual((local / "keep.bin").read_bytes(), b"retained")
                self.assertFalse((local / "remote-tree").exists())

    def test_pull_directory_default_uses_resolved_dot_path_basename(self):
        for entrypoint in ("cli", "mcp"):
            with self.subTest(entrypoint=entrypoint):
                working = self.root / entrypoint
                working.mkdir()
                with self._local_cwd(working):
                    raw = self._destination_pull(entrypoint, ".", resolved="/srv/project",
                                                 is_dir=True)
                self.assertEqual((working / "project" / "inside.bin").read_bytes(), raw)
                self.assertFalse((working / "inside.bin").exists())

    def test_pull_unnameable_roots_without_local_fail_before_download(self):
        roots = ("/", "C:\\", "C:/", r"\\server\share", "//")
        for entrypoint in ("cli", "mcp"):
            for index, remote in enumerate(roots):
                with self.subTest(entrypoint=entrypoint, remote=remote):
                    working = self.root / (entrypoint + str(index))
                    working.mkdir()
                    with self._local_cwd(working):
                        self._destination_pull(entrypoint, remote, is_dir=True,
                                               expect_error=True)
                    self.assertEqual(list(working.iterdir()), [])
            with self.subTest(entrypoint=entrypoint, remote="resolved-root"):
                with self._local_cwd(self.root):
                    self._destination_pull(entrypoint, "..", resolved="/", is_dir=True,
                                           expect_error=True)

    def test_pull_unnameable_roots_allow_explicit_local_directory(self):
        roots = ("/", "C:\\", r"\\server\share")
        for entrypoint in ("cli", "mcp"):
            for index, remote in enumerate(roots):
                with self.subTest(entrypoint=entrypoint, remote=remote):
                    local = self.root / (entrypoint + str(index))
                    raw = self._destination_pull(entrypoint, remote, str(local), is_dir=True)
                    self.assertEqual((local / "inside.bin").read_bytes(), raw)

    @unittest.skipUnless(os.name == "nt", "Windows filename restrictions")
    def test_pull_invalid_windows_basename_requires_explicit_local_file(self):
        for entrypoint in ("cli", "mcp"):
            for index, basename in enumerate(WINDOWS_INVALID_BASENAMES):
                with self.subTest(entrypoint=entrypoint, basename=basename):
                    working = self.root / (entrypoint + str(index))
                    working.mkdir()
                    with self._local_cwd(working):
                        self._destination_pull(entrypoint, "/srv/" + basename,
                                               expect_error=True)
                    self.assertEqual(list(working.iterdir()), [])
                    output = working / "renamed.bin"
                    raw = self._destination_pull(entrypoint, "/srv/" + basename, str(output))
                    self.assertEqual(output.read_bytes(), raw)

    @unittest.skipUnless(os.name == "nt", "Windows filename restrictions")
    def test_pull_invalid_windows_names_do_not_depend_on_stdlib_reserved_checks(self):
        with mock.patch.object(PureWindowsPath, "is_reserved", create=True,
                               side_effect=AssertionError("stdlib reserved-name API")) as pathlib_check, \
                mock.patch.object(ntpath, "isreserved", create=True,
                                  side_effect=AssertionError("stdlib reserved-name API")) as ntpath_check:
            for entrypoint in ("cli", "mcp"):
                working = self.root / entrypoint
                working.mkdir()
                for basename in WINDOWS_INVALID_BASENAMES:
                    with self.subTest(entrypoint=entrypoint, basename=basename):
                        with self._local_cwd(working):
                            self._destination_pull(entrypoint, "/srv/" + basename,
                                                   expect_error=True)
                        self.assertEqual(list(working.iterdir()), [])
            pathlib_check.assert_not_called()
            ntpath_check.assert_not_called()

    def test_pull_posix_literal_backslash_basename_respects_native_representability(self):
        for entrypoint in ("cli", "mcp"):
            with self.subTest(entrypoint=entrypoint):
                working = self.root / entrypoint
                working.mkdir()
                with self._local_cwd(working):
                    raw = self._destination_pull(entrypoint, r"/srv/payload\literal.bin",
                                                 expect_error=os.name == "nt")
                if os.name == "nt":
                    self.assertEqual(list(working.iterdir()), [])
                else:
                    self.assertEqual((working / r"payload\literal.bin").read_bytes(), raw)

    def test_pull_file_missing_directory_with_native_trailing_separator_fails_early(self):
        for entrypoint in ("cli", "mcp"):
            for index, separator in enumerate(sorted({os.sep, os.altsep} - {None})):
                with self.subTest(entrypoint=entrypoint, separator=separator):
                    local = self.root / (entrypoint + str(index))
                    self._destination_pull(entrypoint, "/srv/payload.bin",
                                           str(local) + separator, expect_error=True)
                    self.assertFalse(local.exists())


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

    def test_cli_and_mcp_pull_files_into_existing_directories_over_real_http(self):
        for entrypoint in ("cli", "mcp"):
            for name, raw in self.payloads.items():
                with self.subTest(entrypoint=entrypoint, name=name):
                    local = self.root / (entrypoint + "-receive-" + name)
                    local.mkdir()
                    output = local / name
                    output.write_bytes(b"old bytes must be truncated" * 100)
                    # An existing directory remains a directory with or without
                    # its native trailing separator; do not silently rename it.
                    destination = str(local) + os.sep
                    if entrypoint == "cli":
                        self.assertEqual(remotepaw.cmd_pull(SimpleNamespace(
                            remote=str(self.source / name), local=destination, all=False)), 0)
                    else:
                        result = remotepaw.mcp_call(self.target, {
                            "name": "remotepaw_pull", "arguments": {
                                "remote": str(self.source / name), "local": destination}})
                        self.assertFalse(result.get("isError", False), result)
                    self.assertEqual(output.read_bytes(), raw)
                    self.assertEqual([p.name for p in local.iterdir()], [name])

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
