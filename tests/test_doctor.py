"""Safe local-only doctor regressions; no servers, child processes or real homes.

Only disposable fixtures are written. While doctor runs, guards reject network,
DNS, RPC, subprocess, GUI, startup access and state/config/permission changes.
"""
import contextlib
import io
import json
from pathlib import Path
import socket
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import remotepaw

_REAL_DOCTOR_INSTALL_STATUS = remotepaw._doctor_install_status
_REAL_DOCTOR_PYTHON_STATUS = remotepaw._doctor_python_status


SECRET = "SECRETDOCTORSENTINEL"


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.private = self.root / (SECRET + "_user_path")
        self.private.mkdir()
        self.config = self.private / "config.json"
        self.token = self.private / "server_token"
        for name, value in (("CONF_DIR", self.private), ("CONF_FILE", self.config),
                            ("TOKEN_FILE", self.token)):
            self.stack.enter_context(mock.patch.object(remotepaw, name, value))
        # Installed-distribution metadata depends on the host environment; the
        # dedicated tests below exercise the real function without these stubs.
        self.stack.enter_context(mock.patch.object(
            remotepaw, "_doctor_install_status",
            return_value=("ok", "已安装发行包版本与正在运行的代码一致。")))
        # The host interpreter version varies by environment; the dedicated
        # tests below exercise the real function with patched sys.version_info.
        self.stack.enter_context(mock.patch.object(
            remotepaw, "_doctor_python_status",
            return_value=("ok", "正在使用受推荐的维护中 Python 3.12。")))

    def put_config(self, value):
        self.config.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")

    def target(self, **changes):
        target = {"host": SECRET + ".invalid", "token": "old"}
        target.update(changes)
        return target

    @contextlib.contextmanager
    def guards(self):
        with contextlib.ExitStack() as stack:
            forbidden = []
            for name in ("rpc", "_conn", "load_config", "save_config", "die", "get_target",
                         "_write_private_text", "cmd_serve", "cmd_selftest", "cmd_autostart",
                         "_startup_cmd_path", "socket_dummy", "lan_ips", "_grab_screen",
                         "_list_windows", "_user32", "_uia", "job_start", "resolve_path"):
                forbidden.append(stack.enter_context(mock.patch.object(
                    remotepaw, name, side_effect=AssertionError(SECRET))))
            for owner, names in (
                    (socket, ("socket", "create_connection", "getaddrinfo", "gethostbyname",
                              "gethostbyname_ex", "gethostbyaddr", "gethostname")),
                    (remotepaw.http.client, ("HTTPConnection", "HTTPSConnection")),
                    (remotepaw.subprocess, ("Popen", "run", "call", "check_call", "check_output")),
                    (remotepaw.os, ("system", "chmod", "replace", "unlink", "mkdir")),
                    (Path, ("write_text", "write_bytes", "mkdir", "chmod", "unlink", "rename",
                            "replace", "read_text", "read_bytes"))):
                for name in names:
                    forbidden.append(stack.enter_context(mock.patch.object(
                        owner, name, side_effect=AssertionError(SECRET))))
            original_open, original_stat = Path.open, Path.stat
            reads, stats = [], []

            def only_own_stat(path, *args, **kwargs):
                self.assertIn(path, (self.config, self.token), "unexpected filesystem inspection")
                stats.append(path)
                return original_stat(path, *args, **kwargs)

            def only_own_files(path, mode="r", *args, **kwargs):
                self.assertIn(path, (self.config, self.token), "unexpected config access")
                self.assertEqual(mode, "rb", "doctor must only read binary with a bound")
                reads.append(path)
                return original_open(path, mode, *args, **kwargs)

            stack.enter_context(mock.patch.object(Path, "stat", only_own_stat))
            stack.enter_context(mock.patch.object(Path, "open", only_own_files))
            yield reads
            self.assertEqual(stats, [self.config, self.token])
            self.assertEqual(len(reads), len(set(reads)), "each regular file is opened at most once")
            for operation in forbidden:
                operation.assert_not_called()

    def run_doctor(self, expected_ok=True, arguments=None):
        out, err = io.StringIO(), io.StringIO()
        with self.guards(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = remotepaw.main(arguments or ["doctor", "--json"])
        stdout, stderr = out.getvalue(), err.getvalue()
        self.assertEqual(code, 0 if expected_ok else 1)
        self.assertEqual(stderr, "", "JSON contract never uses stderr for diagnostic failures")
        for value in (SECRET, str(self.private), "PermissionError", "UnicodeDecodeError",
                      "JSONDecodeError", "Traceback"):
            self.assertNotIn(value, stdout + stderr)
        report = json.loads(stdout)
        self.assertEqual(set(report), {"schema_version", "version", "ok", "checks"})
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["version"], remotepaw.VERSION)
        self.assertIs(report["ok"], expected_ok)
        ids = []
        for check in report["checks"]:
            self.assertEqual(set(check), {"id", "status", "message"})
            self.assertIsInstance(check["id"], str)
            self.assertIsInstance(check["message"], str)
            self.assertIn(check["status"], ("ok", "info", "fail"))
            self.assertNotIn(check["id"], ids)
            ids.append(check["id"])
        return {check["id"]: check for check in report["checks"]}

    def test_first_install_missing_files_is_info_and_does_not_create_state(self):
        checks = self.run_doctor()
        self.assertEqual(checks["config"]["status"], "info")
        self.assertEqual(checks["server_token"]["status"], "info")
        self.assertEqual(list(self.private.iterdir()), [])

    def test_empty_config_and_targets_are_info(self):
        for value in ({}, {"targets": {}}, {"targets": {}, "default": None}):
            with self.subTest(value=value):
                self.put_config(value)
                self.assertEqual(self.run_doctor()["targets"]["status"], "info")

    def test_valid_multiple_targets_and_default_are_local_only(self):
        self.put_config({"targets": {
            SECRET: self.target(cwd=str(self.private)),
            SECRET + "_ipv6": self.target(host="::1", port=65535, cwd=None),
            SECRET + "_idna": self.target(host="例子.invalid", port=1),
        }, "default": SECRET})
        self.token.write_text(" \n" + SECRET + "_token\r\n", encoding="utf-8")
        before = self.config.read_bytes(), self.token.read_bytes()
        checks = self.run_doctor()
        self.assertEqual(checks["targets"]["status"], "ok")
        self.assertEqual(checks["default"]["status"], "ok")
        self.assertEqual(checks["server_token"]["status"], "ok")
        self.assertEqual(before, (self.config.read_bytes(), self.token.read_bytes()))

    def test_unknown_keys_and_unprinted_strings_are_allowed(self):
        self.put_config({SECRET: [SECRET, "\ud800", "\u001b"], "targets": {
            SECRET + "\ud800\u001b": self.target(cwd=SECRET + "\ud800", **{SECRET: SECRET})}})
        self.run_doctor()

    def test_default_must_be_null_or_existing_target_name(self):
        for default in (SECRET + "_dangling", 0, False, [], {}, ""):
            with self.subTest(default=default):
                self.put_config({"targets": {SECRET: self.target()}, "default": default})
                self.assertEqual(self.run_doctor(False)["default"]["status"], "fail")

    def test_invalid_top_level_and_targets_structure(self):
        for value in (None, [], SECRET, 0, True, {"targets": None}, {"targets": []},
                      {"targets": SECRET}, {"targets": False}):
            with self.subTest(value=value):
                self.put_config(value)
                self.assertEqual(self.run_doctor(False)["config"]["status"], "fail")

    def test_each_target_must_be_an_object(self):
        for value in (None, [], SECRET, 0, False):
            with self.subTest(value=value):
                self.put_config({"targets": {SECRET: value}})
                self.assertEqual(self.run_doctor(False)["targets"]["status"], "fail")

    def test_invalid_host_fields_are_not_resolved_or_printed(self):
        hosts = (None, "", 1, True, [], {}, " " + SECRET, SECRET + "\n", SECRET + "\x00",
                 SECRET + "\x7f", SECRET + "\ud800", "https://" + SECRET,
                 SECRET + "/path", SECRET + "\\path", SECRET + "?q", SECRET + "#hash",
                 "user@" + SECRET, SECRET + ":8765", "bad::host", "-bad.invalid",
                 "bad-.invalid", "bad..invalid", "bad.invalid..", "x" * 254,
                 SECRET + "\u0080", "::1%" + SECRET + "\u0080", SECRET + "\u200b")
        for host in hosts:
            with self.subTest(host=repr(host)):
                self.put_config({"targets": {SECRET: self.target(host=host)}})
                self.run_doctor(False)
        target = self.target()
        del target["host"]
        self.put_config({"targets": {SECRET: target}})
        self.run_doctor(False)

    def test_hostname_and_ip_literal_syntax_without_dns(self):
        for host in ("localhost", "192.0.2.1", "example.invalid.", "例子.invalid",
                     "::1", "[::1]", "fe80::1%eth0", "[fe80::1%eth0]", "fe80::1%3"):
            with self.subTest(host=host):
                self.put_config({"targets": {SECRET: self.target(host=host)}})
                self.run_doctor()

    def test_invalid_ipv6_zones_and_brackets_are_rejected(self):
        for host in ("fe80::1%", "[fe80::1%]", "fe80::1%eth0%other",
                     "[fe80::1%eth0%other]", "fe80::1%eth:0", "fe80::1%eth[0]",
                     "fe80::1%中文", "fe80::1%eth 0", "[fe80::1%eth0",
                     "fe80::1%eth0]", "[[fe80::1]]", "[fe80::1]:8765"):
            with self.subTest(host=host):
                self.put_config({"targets": {SECRET: self.target(host=host)}})
                self.run_doctor(False)

    def test_ipv6_parser_receives_no_scope_id_for_python38_compatibility(self):
        import ipaddress
        original = ipaddress.IPv6Address
        seen = []

        def python38_address(address):
            self.assertNotIn("%", address)
            seen.append(address)
            return original(address)

        self.put_config({"targets": {SECRET: self.target(host="[fe80::1%eth0]")}})
        with mock.patch.object(ipaddress, "IPv6Address", side_effect=python38_address):
            self.run_doctor()
        self.assertEqual(seen, ["fe80::1"])

    def test_invalid_port_fields_and_default_port(self):
        for port in (None, True, False, 0, -1, 65536, 1.0, "8765", [], {}):
            with self.subTest(port=port):
                self.put_config({"targets": {SECRET: self.target(port=port)}})
                self.run_doctor(False)
        self.put_config({"targets": {SECRET: self.target()}})
        self.run_doctor()

    def test_cwd_must_be_string_or_null(self):
        for cwd in (True, 0, [], {}):
            with self.subTest(cwd=cwd):
                self.put_config({"targets": {SECRET: self.target(cwd=cwd)}})
                self.run_doctor(False)

    def test_client_token_is_header_safe_but_may_be_legacy_short(self):
        for token in (None, "", False, 123, [], SECRET + "\r\n", SECRET + " ",
                      SECRET + "\x7f", SECRET + "\udfff", SECRET + "中文"):
            with self.subTest(token=repr(token)):
                self.put_config({"targets": {SECRET: self.target(token=token)}})
                self.run_doctor(False)
        target = self.target()
        del target["token"]
        self.put_config({"targets": {SECRET: target}})
        self.run_doctor(False)
        for token in ("x", "old", "!~"):
            self.put_config({"targets": {SECRET: self.target(token=token)}})
            self.run_doctor()

    def test_server_token_strip_length_and_header_safety(self):
        for token in ("", " \n", "x" * (remotepaw.MIN_TOKEN_LEN - 1),
                      SECRET + "\ninside", SECRET + " blank", SECRET + "\x7f", SECRET + "中文"):
            with self.subTest(token=repr(token)):
                self.token.write_text(token, encoding="utf-8")
                self.assertEqual(self.run_doctor(False)["server_token"]["status"], "fail")
        self.token.write_text(" \r\n" + "x" * remotepaw.MIN_TOKEN_LEN + "\t", encoding="utf-8")
        self.assertEqual(self.run_doctor()["server_token"]["status"], "ok")

    def test_non_utf8_files_fail_with_no_exception_details(self):
        for path in (self.config, self.token):
            with self.subTest(path=path.name):
                path.write_bytes(SECRET.encode() + b"\xff\xfe")
                self.run_doctor(False)
                path.unlink()

    def test_non_json_and_excessive_nesting_fail_closed(self):
        for content in ("", SECRET, '{"' + SECRET + '":', '{"x": NaN}',
                        '{"x": Infinity}', '{"x": -Infinity}', "[" * 2000 + "]" * 2000):
            with self.subTest(content=content[:30]):
                self.config.write_text(content, encoding="utf-8")
                self.run_doctor(False)

    def test_filesystem_exceptions_are_static_and_return_failure(self):
        self.put_config({})
        self.token.write_text(SECRET, encoding="utf-8")
        original_open = Path.open
        for path in (self.config, self.token):
            for exception in (PermissionError(SECRET), OSError(SECRET), IsADirectoryError(SECRET)):
                with self.subTest(path=path.name, error=type(exception).__name__):
                    def open_with_failure(current, *args, **kwargs):
                        if current == path:
                            raise exception
                        return original_open(current, *args, **kwargs)
                    with mock.patch.object(Path, "open", open_with_failure):
                        self.run_doctor(False)

    def test_read_failure_after_open_is_static(self):
        self.put_config({})
        stream = mock.MagicMock()
        stream.__enter__.return_value = stream
        stream.read.side_effect = OSError(SECRET)
        with mock.patch.object(Path, "open", return_value=stream):
            self.run_doctor(False)

    def test_stat_errors_are_static_and_do_not_open_files(self):
        for exception in (PermissionError(SECRET), OSError(SECRET), ValueError(SECRET)):
            with self.subTest(error=type(exception).__name__):
                with mock.patch.object(Path, "stat", side_effect=exception), \
                        mock.patch.object(Path, "open", side_effect=AssertionError(SECRET)) as opened:
                    self.run_doctor(False)
                opened.assert_not_called()

    def test_special_files_are_rejected_before_open(self):
        for mode in (stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK):
            with self.subTest(mode=mode):
                with mock.patch.object(Path, "stat", return_value=SimpleNamespace(st_mode=mode)), \
                        mock.patch.object(Path, "open", side_effect=AssertionError(SECRET)) as opened:
                    checks = self.run_doctor(False)
                opened.assert_not_called()
                self.assertEqual(checks["config"]["status"], "fail")
                self.assertEqual(checks["server_token"]["status"], "fail")

    def test_real_directory_instead_of_file_is_failure(self):
        self.config.mkdir()
        self.run_doctor(False)

    def test_oversized_files_fail_closed_and_reads_have_a_fixed_bound(self):
        for path in (self.config, self.token):
            with self.subTest(path=path.name):
                # Prefix is valid JSON/token so a truncated parse must not pass.
                prefix = b'{}' if path == self.config else SECRET.encode()
                path.write_bytes(prefix + b" " * remotepaw.DOCTOR_MAX_FILE_BYTES)
                self.run_doctor(False)
                path.unlink()
        self.put_config({})
        stream = mock.MagicMock()
        stream.__enter__.return_value = stream
        stream.read.return_value = b" " * (remotepaw.DOCTOR_MAX_FILE_BYTES + 1)
        with mock.patch.object(Path, "open", return_value=stream):
            state, value = remotepaw._doctor_read_utf8(self.config)
        self.assertEqual((state, value), ("oversized", None))
        stream.read.assert_called_once_with(remotepaw.DOCTOR_MAX_FILE_BYTES + 1)

    def test_exact_file_size_limit_is_allowed(self):
        self.config.write_bytes(b"{}" + b" " * (remotepaw.DOCTOR_MAX_FILE_BYTES - 2))
        self.run_doctor()

    def test_both_global_and_subcommand_target_are_ignored(self):
        self.put_config({"targets": {SECRET: self.target()}})
        for args in (["-t", SECRET, "doctor", "--json"],
                     ["doctor", "-t", SECRET + ":8765", "--json"]):
            with self.subTest(args=args):
                self.run_doctor(arguments=args)

    def test_text_mode_is_redacted_and_uses_same_exit_contract(self):
        for valid in (True, False):
            self.put_config({"targets": {SECRET: self.target(port=8765 if valid else SECRET)}})
            out, err = io.StringIO(), io.StringIO()
            with self.guards(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = remotepaw.cmd_doctor(SimpleNamespace(target=SECRET))
            self.assertEqual(code, 0 if valid else 1)
            self.assertEqual(err.getvalue(), "")
            self.assertNotIn(SECRET, out.getvalue())
            self.assertNotIn(str(self.root), out.getvalue())
            self.assertIn("always local", out.getvalue())

    def test_help_explicitly_states_always_local_even_with_target(self):
        parser = remotepaw.build_parser()
        doctor = parser._subparsers._group_actions[0].choices["doctor"]
        help_text = doctor.format_help()
        self.assertIn("always local", help_text)
        self.assertIn("-t", help_text)
        self.assertIn("ping", help_text)
        self.assertIn("--json", help_text)

    def test_install_check_ids_and_exit_codes(self):
        for status, expected_ok in (("ok", True), ("info", True), ("fail", False)):
            with mock.patch.object(remotepaw, "_doctor_install_status",
                                   return_value=(status, "静态消息。")):
                report = remotepaw.doctor_report()
            entry = [c for c in report["checks"] if c["id"] == "install"]
            self.assertEqual(len(entry), 1, "install check must appear exactly once")
            self.assertEqual(entry[0]["status"], status)
            self.assertEqual(report["ok"], expected_ok)

    def test_install_check_appears_in_json_report(self):
        with self.guards(), contextlib.redirect_stdout(io.StringIO()) as out:
            code = remotepaw.cmd_doctor(SimpleNamespace(json=True))
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertIn("install", [c["id"] for c in report["checks"]])

    def run_install_check(self, distributions, expected):
        with mock.patch("importlib.metadata.distributions", return_value=distributions), \
                mock.patch.object(remotepaw, "_doctor_install_status", _REAL_DOCTOR_INSTALL_STATUS):
            checks = self.run_doctor(expected_ok=expected != "fail")
        self.assertEqual(checks["install"]["status"], expected)
        self.assertIn("python", checks)
        return checks["install"]["message"]

    @staticmethod
    def distribution(name, version=remotepaw.VERSION):
        return SimpleNamespace(metadata={"Name": name}, version=version)

    def test_install_ignores_unrelated_packages_and_accepts_source_checkout(self):
        unrelated = self.distribution("other", SECRET)
        self.run_install_check([unrelated], "info")
        self.run_install_check([unrelated, self.distribution("remotepaw")], "ok")

    def test_install_accepts_one_project_even_with_repeated_metadata(self):
        for names in (("RemotePaw", "remotepaw"), ("portal-remote",),
                      ("Portal_Remote", "portal.remote", "PORTAL--REMOTE")):
            with self.subTest(names=names):
                self.run_install_check([self.distribution(name) for name in names], "ok")

    def test_install_detects_mixed_projects_even_when_versions_match(self):
        for name in ("portal-remote", "PORTAL_REMOTE", "portal.remote", "Portal._-Remote"):
            with self.subTest(name=name):
                message = self.run_install_check(
                    [self.distribution(name), self.distribution("RemotePaw")], "fail")
                self.assertIn("remotepaw", message)
                self.assertIn("portal-remote", message)

    def test_install_rejects_stale_or_missing_versions_of_the_same_project(self):
        for version in (SECRET, None):
            with self.subTest(version=version):
                self.run_install_check([self.distribution("remotepaw"),
                                        self.distribution("remotepaw", version)], "fail")

    def test_install_version_read_error_preserves_redacted_report(self):
        broken = mock.Mock(metadata={"Name": "remotepaw"})
        type(broken).version = mock.PropertyMock(side_effect=PermissionError(str(self.private)))
        self.run_install_check([broken], "fail")

    def test_python_check_ids_and_exit_codes(self):
        cases = (((3, 14, 0, "final", 0), "ok", True),
                 ((3, 13, 1, "final", 0), "ok", True),
                 ((3, 12, 0, "final", 0), "ok", True),
                 ((3, 11, 9, "final", 0), "info", True),
                 ((3, 8, 1, "final", 0), "info", True),
                 ((3, 7, 9, "final", 0), "fail", False))
        for vi, expected, expected_ok in cases:
            with mock.patch.object(sys, "version_info", vi), \
                    mock.patch.object(remotepaw, "_doctor_python_status",
                                      _REAL_DOCTOR_PYTHON_STATUS):
                report = remotepaw.doctor_report()
            entry = [c for c in report["checks"] if c["id"] == "python"]
            self.assertEqual(len(entry), 1, "python check must appear exactly once")
            self.assertEqual(entry[0]["status"], expected)
            self.assertEqual(report["ok"], expected_ok)

    def test_python_check_appears_in_json_report(self):
        with self.guards(), contextlib.redirect_stdout(io.StringIO()) as out:
            code = remotepaw.cmd_doctor(SimpleNamespace(json=True))
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertIn("python", [c["id"] for c in report["checks"]])

    def test_real_python_status_returns_static_shape(self):
        status, message = _REAL_DOCTOR_PYTHON_STATUS()
        self.assertIn(status, ("ok", "info", "fail"))
        self.assertIsInstance(message, str)
        self.assertTrue(message)
        vi = sys.version_info
        self.assertIn("{}.{}".format(vi[0], vi[1]), message)


if __name__ == "__main__":
    unittest.main()
