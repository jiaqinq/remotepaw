"""Actual CLI children: disposable homes/files and authenticated loopback only.

Never runs GUI, exec, jobs, AI applications or a configured remote target. The
server refuses every route except stat/read; child config and temp roots are
redirected before the interpreter starts, including for the legacy entrypoint.
"""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import remotepaw


class CLIEntrypointTests(unittest.TestCase):
    def setUp(self):
        self.stack = context = contextlib.ExitStack()
        self.addCleanup(context.close)
        self.root = Path(context.enter_context(tempfile.TemporaryDirectory()))
        self.home = self.root / "isolated-home"
        self.home.mkdir()
        self.seen = []
        seen = self.seen

        class ReadOnlyHandler(remotepaw.Handler):
            def do_POST(handler):
                seen.append(handler.path)
                if handler.path not in ("/stat", "/read"):
                    handler.send_error(403, "Fixture permits only stat/read")
                    return
                super().do_POST()

            def log_message(handler, *args):
                pass

        self.server = remotepaw.PortalServer(
            ("127.0.0.1", 0), ReadOnlyHandler,
            "loopback-cli-fixture-token", "utf-8", False, False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close_server)
        self.env = os.environ.copy()
        for key in tuple(self.env):
            if key.startswith(("REMOTEPAW_", "PORTAL_")):
                self.env.pop(key)
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                    "PYTHONUSERBASE", "TEMP", "TMP", "TMPDIR"):
            self.env[key] = str(self.home)
        self.env.update({
            "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": str(Path(remotepaw.__file__).resolve().parent),
            "REMOTEPAW_TOKEN": self.server.token,
        })
        self.endpoint = "127.0.0.1:{}".format(self.server.server_port)
        for name in ("load_config", "save_config"):
            context.enter_context(mock.patch.object(
                remotepaw, name, side_effect=AssertionError("No parent config access")))

    def _close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def run_cli(self, module, *arguments, token=None, wire=None):
        self.assertIn(module, ("remotepaw", "portal"))
        env = dict(self.env)
        if token is not None:
            env["REMOTEPAW_TOKEN"] = token
        command = [sys.executable, "-B", "-m", module, "-t", self.endpoint]
        command.extend(str(argument) for argument in arguments)
        stdin_options = {"stdin": subprocess.DEVNULL} if wire is None else {"input": wire}
        result = subprocess.run(command, cwd=str(self.root), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=15, shell=False, **stdin_options)
        self.assertTrue(set(self.seen).issubset({"/stat", "/read"}), self.seen)
        self.assertFalse((self.home / ".portal").exists(), "CLI must not save config")
        return result

    def test_version_and_help_work_without_config_or_network_requests(self):
        for module in ("remotepaw", "portal"):
            for option in ("--version", "--help"):
                with self.subTest(module=module, option=option):
                    result = self.run_cli(module, option)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(b"remotepaw", result.stdout)
        self.assertEqual(self.seen, [])

    def test_fresh_doctor_json_is_local_even_with_an_explicit_target(self):
        for module in ("remotepaw", "portal"):
            with self.subTest(module=module):
                result = self.run_cli(module, "doctor", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"")
                report = json.loads(result.stdout.decode("utf-8"))
                self.assertEqual(set(report), {"schema_version", "version", "ok", "checks"})
                self.assertEqual(report["schema_version"], 1)
                self.assertEqual(report["version"], remotepaw.VERSION)
                self.assertIs(report["ok"], True)
                self.assertTrue(report["checks"])
                self.assertNotIn(self.endpoint.encode("ascii"), result.stdout)
                self.assertNotIn(self.server.token.encode("ascii"), result.stdout)
                self.assertNotIn(str(self.home).encode("utf-8"), result.stdout)
                self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.seen, [])

    def test_doctor_invalid_saved_state_has_redacted_json_and_exit_one(self):
        state = self.home / ".portal"
        state.mkdir()
        config, token = state / "config.json", state / "server_token"
        secret = "DOCTORCLIPRIVATESENTINEL"
        for module in ("remotepaw", "portal"):
            for invalid in ("config", "token"):
                with self.subTest(module=module, invalid=invalid):
                    config.write_text(secret if invalid == "config" else '{"targets": {}}',
                                      encoding="utf-8")
                    token.write_text(secret + ("\ninside" if invalid == "token" else ""),
                                     encoding="utf-8")
                    before = {path.name: path.read_bytes() for path in state.iterdir()}
                    result = subprocess.run(
                        [sys.executable, "-B", "-m", module, "doctor", "--json"],
                        cwd=str(self.root), env=self.env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(result.stderr, b"")
                    report = json.loads(result.stdout.decode("utf-8"))
                    self.assertIs(report["ok"], False)
                    self.assertEqual(report["schema_version"], 1)
                    self.assertTrue(any(item["status"] == "fail" for item in report["checks"]))
                    self.assertNotIn(secret.encode("ascii"), result.stdout)
                    self.assertNotIn(str(self.home).encode("utf-8"), result.stdout)
                    self.assertEqual({path.name: path.read_bytes() for path in state.iterdir()},
                                     before)
        self.assertEqual(self.seen, [])

    def test_read_and_pull_preserve_bytes_through_real_cli_children(self):
        payloads = (b"\xef\xbb\xbf" + "中文\nCRLF\r\nend\rlast".encode("utf-8"),
                    b"\x00\xff\xfe\x80\r\n\n\x00")
        for module in ("remotepaw", "portal"):
            for index, raw in enumerate(payloads):
                with self.subTest(module=module, payload=index):
                    source = self.root / ("远端-{}.bin".format(index))
                    source.write_bytes(raw)
                    destination = self.root / (module + str(index))
                    destination.mkdir()
                    output = destination / source.name
                    output.write_bytes(b"OLD CONTENT" * 100)
                    result = self.run_cli(module, "pull", source, str(destination) + os.sep)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(output.read_bytes(), raw)
                    read_output = destination / "read-output.bin"
                    read_output.write_bytes(b"OLD CONTENT" * 100)
                    result = self.run_cli(module, "read", source, "-o", read_output)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(read_output.read_bytes(), raw)
        self.assertEqual(self.seen.count("/stat"), 4)
        self.assertEqual(self.seen.count("/read"), 8)

    def test_mcp_stdio_pull_uses_authenticated_loopback_and_recovers_from_tool_error(self):
        source = self.root / "stdio-远端.txt"
        raw = b"\xef\xbb\xbf" + "中文\nCRLF\r\n".encode("utf-8")
        source.write_bytes(raw)
        destination = self.root / "stdio-destination"
        destination.mkdir()
        output = destination / source.name
        for token, succeeds in ((self.server.token, True),
                                ("wrong-loopback-fixture-token", False)):
            with self.subTest(authenticated=succeeds):
                if output.exists():
                    output.unlink()
                messages = [
                    {"jsonrpc": "2.0", "id": "init", "method": "initialize", "params": {
                        "protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "loopback-fixture", "version": "1"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": "pull", "method": "tools/call", "params": {
                        "name": "remotepaw_pull", "arguments": {
                            "remote": str(source), "local": str(destination)}}},
                    {"jsonrpc": "2.0", "id": "tail", "method": "ping"},
                ]
                wire = ("\n".join(json.dumps(message, ensure_ascii=False)
                                  for message in messages) + "\n").encode("utf-8")
                result = self.run_cli("remotepaw", "mcp", token=token, wire=wire)
                self.assertEqual(result.returncode, 0, result.stderr)
                replies = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines()]
                self.assertEqual([reply["id"] for reply in replies], ["init", "pull", "tail"])
                self.assertEqual(replies[0]["result"]["protocolVersion"], "2024-11-05")
                self.assertEqual(bool(replies[1]["result"].get("isError")), not succeeds)
                self.assertEqual(replies[2], {"jsonrpc": "2.0", "id": "tail", "result": {}})
                if succeeds:
                    self.assertEqual(output.read_bytes(), raw)
                else:
                    self.assertFalse(output.exists())
        self.assertEqual(self.seen, ["/stat", "/read", "/stat"])

    def test_bad_token_fails_without_creating_a_local_destination(self):
        source = self.root / "source.bin"
        source.write_bytes(b"fixture only")
        for module in ("remotepaw", "portal"):
            with self.subTest(module=module):
                output = self.root / (module + "-must-not-exist.bin")
                result = self.run_cli(module, "pull", source, output,
                                      token="wrong-loopback-fixture-token")
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(output.exists())
                self.assertNotIn(b"Traceback", result.stderr)
        self.assertEqual(self.seen, ["/stat", "/stat"])


@unittest.skipUnless(os.name == "nt", "Requires actual Windows cmd.exe launchers")
class WindowsBatchLauncherTests(unittest.TestCase):
    def test_batch_aliases_support_help_and_version_with_both_line_endings(self):
        source_root = Path(__file__).resolve().parents[1]
        cmd = (Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe").resolve()
        self.assertTrue(cmd.is_file(), str(cmd))
        for ending, newline in (("LF", b"\n"), ("CRLF", b"\r\n")):
            with tempfile.TemporaryDirectory(
                    prefix="remotepaw 启动 & {} ".format(ending)) as directory:
                temp_root = Path(directory)
                home = temp_root / "隔离 home & data"
                home.mkdir()
                # Keep modules byte-for-byte; normalize only disposable wrappers.
                for name in ("remotepaw.py", "portal.py"):
                    (temp_root / name).write_bytes((source_root / name).read_bytes())
                for name in ("remotepaw.cmd", "portal.cmd"):
                    raw = (source_root / name).read_bytes()
                    (temp_root / name).write_bytes(
                        raw.replace(b"\r\n", b"\n").replace(b"\n", newline))
                fixture_env = os.environ.copy()
                for key in tuple(fixture_env):
                    if key.upper().startswith(("REMOTEPAW_", "PORTAL_", "PYTHON")):
                        fixture_env.pop(key)
                for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                            "TEMP", "TMP", "TMPDIR", "PYTHONUSERBASE"):
                    fixture_env[key] = str(home)
                fixture_env.update({
                    "HOMEDRIVE": home.drive,
                    "HOMEPATH": str(home)[len(home.drive):],
                    "PATH": os.pathsep.join((str(Path(sys.executable).resolve().parent),
                                             str(cmd.parent))),
                    "PYTHONNOUSERSITE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "REMOTEPAW_TARGET": "fixture-only",
                    "REMOTEPAW_TOKEN": "synthetic-batch-launcher-fixture-token",
                })
                for alias in ("remotepaw", "portal"):
                    batch_path = temp_root / (alias + ".cmd")
                    for option in ("--help", "--version"):
                        with self.subTest(alias=alias, ending=ending, option=option):
                            # /d disables AutoRun; preserve quoted &, spaces and Unicode.
                            command_string = '{} /d /v:off /s /c ""{}" {}"'.format(
                                subprocess.list2cmdline([str(cmd)]), batch_path, option)
                            result = subprocess.run(
                                command_string, cwd=temp_root, env=fixture_env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=15)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            if option == "--version":
                                self.assertEqual(result.stdout.decode("utf-8").strip(),
                                                 "remotepaw {}".format(remotepaw.VERSION))
                            else:
                                self.assertIn(b"serve", result.stdout)
                                self.assertIn(b"mcp", result.stdout)
                            self.assertEqual(list(temp_root.rglob(".portal")), [],
                                             "Launchers must not create configuration")
                            self.assertEqual(result.stderr, b"")


if __name__ == "__main__":
    unittest.main()
