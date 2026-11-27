"""Isolated regressions for private, atomic config and server-token persistence.

All state lives under TemporaryDirectory.  Network, subprocess, and job entry
points are mocked even in tests which do not normally exercise the server.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import remotepaw


class ConfigPersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="portal-config-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.conf_dir = self.root / "private"
        self.conf_file = self.conf_dir / "config.json"
        self.token_file = self.conf_dir / "server_token"
        # Install disposable paths before invoking any production helper.
        for name, value in (
            ("CONF_DIR", self.conf_dir),
            ("CONF_FILE", self.conf_file),
            ("TOKEN_FILE", self.token_file),
            ("JOBS", {}),
        ):
            patcher = mock.patch.object(remotepaw, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = mock.Mock(name="disposable_listener")
        self.server.serve_forever.return_value = None
        self.server_factory = self._patch("PortalServer", return_value=self.server)
        self._patch("lan_ips", return_value=["127.0.0.1"])
        self._patch("kill_tree")
        self._patch("rpc", return_value={})
        patcher = mock.patch.object(remotepaw.subprocess, "run")
        self.process_run = patcher.start()
        self.addCleanup(patcher.stop)

    def _patch(self, name, **kwargs):
        patcher = mock.patch.object(remotepaw, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def _put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")

    def _args(self, **changes):
        values = dict(cwd=None, token=None, encoding=None, no_chcp=True,
                      host="127.0.0.1", port=8765, verbose=False)
        values.update(changes)
        return SimpleNamespace(**values)

    def _serve(self, **changes):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            remotepaw.cmd_serve(self._args(**changes))
        return output.getvalue(), errors.getvalue()

    def _assert_token_command_rejected(self, command):
        before = {path: path.read_bytes() if path.exists() else None
                  for path in (self.conf_file, self.token_file)}
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.object(remotepaw, "_write_private_text") as writer, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
                self.assertRaises(SystemExit) as raised:
            command()
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertTrue(errors.getvalue().strip())
        self.assertNotIn("SECRET_FIXTURE", errors.getvalue())
        writer.assert_not_called()
        self.server_factory.assert_not_called()
        self.server.serve_forever.assert_not_called()
        self.process_run.assert_not_called()
        remotepaw.rpc.assert_not_called()
        after = {path: path.read_bytes() if path.exists() else None for path in before}
        self.assertEqual(after, before)

    def _assert_load_error(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            remotepaw.load_config()
        self.assertEqual(raised.exception.code, 2)
        self.assertTrue(errors.getvalue().strip(), "failure must explain itself on stderr")
        self.assertNotIn("SECRET_CONFIGURATION_PAYLOAD", errors.getvalue())

    def _symlink(self, link, target):
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            self.skipTest("symlink creation unavailable: {}".format(error))

    def test_private_write_uses_unique_same_directory_temps_and_utf8(self):
        self.conf_dir.mkdir()
        original_mkstemp = tempfile.mkstemp
        original_replace = os.replace
        temporary_paths = []
        replacements = []

        def mkstemp(*args, **kwargs):
            fd, name = original_mkstemp(*args, **kwargs)
            path = Path(name)
            temporary_paths.append(path)
            self.assertEqual(path.parent.resolve(), self.conf_dir.resolve())
            self.assertEqual(os.fstat(fd).st_size, 0)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.fstat(fd).st_mode), 0o600)
            return fd, name

        def replace(source, destination, *args, **kwargs):
            self.assertEqual(Path(destination), self.conf_file)
            self.assertEqual(Path(source).parent.resolve(), self.conf_dir.resolve())
            replacements.append(Path(source).read_bytes())
            return original_replace(source, destination, *args, **kwargs)

        with mock.patch.object(tempfile, "mkstemp", side_effect=mkstemp), \
                mock.patch.object(os, "replace", side_effect=replace):
            remotepaw._write_private_text(self.conf_file, "first: 中文\n")
            remotepaw._write_private_text(self.conf_file, "second: café\n")
        self.assertEqual(len(temporary_paths), 2)
        self.assertNotEqual(temporary_paths[0], temporary_paths[1])
        self.assertEqual(replacements, ["first: 中文\n".encode(), "second: café\n".encode()])
        self.assertEqual(self.conf_file.read_bytes(), "second: café\n".encode())
        self.assertEqual(set(self.conf_dir.iterdir()), {self.conf_file})

    def test_private_write_encoding_failure_preserves_original_and_cleans_temp(self):
        self._put(self.conf_file, "original")
        with self.assertRaises(UnicodeError):
            remotepaw._write_private_text(self.conf_file, "invalid surrogate: \ud800")
        self.assertEqual(self.conf_file.read_text(encoding="utf-8"), "original")
        self.assertEqual(set(self.conf_dir.iterdir()), {self.conf_file})

    def test_private_write_replace_failure_preserves_original_and_cleans_temp(self):
        self._put(self.conf_file, "original")
        with mock.patch.object(os, "replace", side_effect=OSError("injected replace failure")), \
                self.assertRaises(OSError):
            remotepaw._write_private_text(self.conf_file, "replacement")
        self.assertEqual(self.conf_file.read_text(encoding="utf-8"), "original")
        self.assertEqual(set(self.conf_dir.iterdir()), {self.conf_file})

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits only")
    def test_new_private_directory_and_file_modes_under_different_umasks(self):
        for mask in (0o000, 0o022, 0o077):
            with self.subTest(umask=oct(mask)):
                path = self.root / ("mask-{:03o}".format(mask)) / "secret"
                previous = os.umask(mask)
                try:
                    remotepaw._write_private_text(path, "private")
                finally:
                    os.umask(previous)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                remotepaw._write_private_text(path, "replacement")
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits only")
    def test_existing_parent_permissions_are_not_changed(self):
        self.conf_dir.mkdir(mode=0o755)
        self.conf_dir.chmod(0o751)
        remotepaw._write_private_text(self.conf_file, "private")
        self.assertEqual(stat.S_IMODE(self.conf_dir.stat().st_mode), 0o751)
        self.assertEqual(stat.S_IMODE(self.conf_file.stat().st_mode), 0o600)

    def test_save_config_delegates_utf8_indented_json_to_private_writer(self):
        value = {"targets": {"中文": {"host": "café"}}, "default": "中文", "extra": [1]}
        with mock.patch.object(remotepaw, "_write_private_text") as writer:
            remotepaw.save_config(value)
        writer.assert_called_once_with(
            self.conf_file, json.dumps(value, indent=2, ensure_ascii=False))

    def test_save_config_does_not_touch_preexisting_predictable_tmp(self):
        self.conf_dir.mkdir()
        predictable = self.conf_file.with_suffix(".tmp")
        self._put(predictable, "DO NOT TOUCH")
        value = {"targets": {}, "default": None}
        remotepaw.save_config(value)
        self.assertEqual(predictable.read_text(encoding="utf-8"), "DO NOT TOUCH")
        self.assertEqual(json.loads(self.conf_file.read_text(encoding="utf-8")), value)

    def test_private_writes_do_not_clobber_linked_files(self):
        self.conf_dir.mkdir()
        for path in (self.conf_file.with_suffix(".tmp"), self.conf_file, self.token_file):
            with self.subTest(path=path.name):
                victim = self.root / (path.name + "-hardlink-victim")
                self._put(victim, "DO NOT TOUCH")
                try:
                    os.link(victim, path)
                except (OSError, NotImplementedError) as error:
                    self.skipTest("hard links unavailable: {}".format(error))
                if path.suffix == ".tmp":
                    remotepaw.save_config({"targets": {}})
                    # Remove only our known disposable config before the next fixture.
                    self.conf_file.unlink()
                    self.assertEqual(path.read_bytes(), b"DO NOT TOUCH")
                else:
                    remotepaw._write_private_text(path, "new private content")
                    self.assertEqual(path.read_bytes(), b"new private content")
                self.assertEqual(victim.read_bytes(), b"DO NOT TOUCH")

    def test_interleaved_writes_have_independent_temps_and_last_publication_wins(self):
        original_replace = os.replace
        temporary_paths = []

        def interleaved_replace(source, destination):
            temporary_paths.append(Path(source))
            if len(temporary_paths) == 1:
                remotepaw._write_private_text(self.conf_file, "inner writer")
                self.assertEqual(self.conf_file.read_bytes(), b"inner writer")
            return original_replace(source, destination)

        with mock.patch.object(os, "replace", side_effect=interleaved_replace):
            remotepaw._write_private_text(self.conf_file, "outer writer")
        self.assertEqual(len(set(temporary_paths)), 2)
        self.assertEqual(self.conf_file.read_bytes(), b"outer writer")
        self.assertEqual(set(self.conf_dir.iterdir()), {self.conf_file})

    def test_save_config_does_not_follow_predictable_tmp_symlink(self):
        self.conf_dir.mkdir()
        victim = self.root / "tmp-victim"
        self._put(victim, "DO NOT TOUCH")
        predictable = self.conf_file.with_suffix(".tmp")
        self._symlink(predictable, victim)
        remotepaw.save_config({"targets": {}, "default": None})
        self.assertTrue(predictable.is_symlink())
        self.assertEqual(victim.read_text(encoding="utf-8"), "DO NOT TOUCH")

    def test_final_config_and_token_symlinks_are_replaced_not_followed(self):
        self.conf_dir.mkdir()
        for path in (self.conf_file, self.token_file):
            with self.subTest(path=path.name):
                victim = self.root / (path.name + "-victim")
                self._put(victim, "DO NOT TOUCH")
                self._symlink(path, victim)
                remotepaw._write_private_text(path, "new private content")
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.read_text(encoding="utf-8"), "new private content")
                self.assertEqual(victim.read_text(encoding="utf-8"), "DO NOT TOUCH")
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_load_absent_config_returns_defaults_without_creating_files(self):
        self.assertEqual(remotepaw.load_config(), {"targets": {}, "default": None})
        self.assertFalse(self.conf_file.exists())
        self.assertFalse(self.conf_dir.exists())

    def test_load_accepts_missing_defaults_and_preserves_unknown_fields(self):
        for value, expected in (
            ({}, {"targets": {}, "default": None}),
            ({"extra": {"中文": 7}}, {"extra": {"中文": 7}, "targets": {}, "default": None}),
            ({"targets": {"x": {"host": "localhost"}}},
             {"targets": {"x": {"host": "localhost"}}, "default": None}),
            ({"default": "unresolved", "extra": [1]},
             {"default": "unresolved", "extra": [1], "targets": {}}),
            ({"targets": {}, "default": None}, {"targets": {}, "default": None}),
        ):
            with self.subTest(value=value):
                self._put(self.conf_file, json.dumps(value, ensure_ascii=False))
                actual = remotepaw.load_config()
                # Missing default is valid; materializing None is optional.
                actual.setdefault("default", None)
                self.assertEqual(actual, expected)

    def test_load_rejects_invalid_top_level_and_field_types(self):
        invalid_values = [None, [], "SECRET_CONFIGURATION_PAYLOAD", 1, True]
        invalid_values += [{"targets": value} for value in (None, [], "bad", 2, True)]
        invalid_values += [{"default": value} for value in ([], {}, 1, True)]
        for value in invalid_values:
            with self.subTest(value=value):
                self._put(self.conf_file, json.dumps(value))
                self._assert_load_error()

    def test_load_rejects_utf8_json_and_recursion_errors_without_disclosing_contents(self):
        for payload in (b"SECRET_CONFIGURATION_PAYLOAD\xff", b'{"SECRET_CONFIGURATION_PAYLOAD":',
                        b"[" * 100000 + b"0" + b"]" * 100000):
            with self.subTest(payload_kind=payload[:16]):
                self._put(self.conf_file, payload)
                self._assert_load_error()

    def test_load_unreadable_config_is_a_friendly_error(self):
        self._put(self.conf_file, "SECRET_CONFIGURATION_PAYLOAD")
        original = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path == self.conf_file:
                raise PermissionError("injected permission failure")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", unreadable):
            self._assert_load_error()

    def test_serve_invalid_explicit_header_token_fails_before_bind_or_write(self):
        self._put(self.conf_file, '{"targets": {}, "default": null}')
        self._put(self.token_file, "unchanged-persisted-test-token")
        for suffix in ("中文", "é", "\r\nInjected: yes", "\x00", "\x1f", "\x7f", " space", "\tgap"):
            token = "SECRET_FIXTURE_explicit_" + suffix
            with self.subTest(token=token):
                self.assertGreaterEqual(len(token), remotepaw.MIN_TOKEN_LEN)
                self._assert_token_command_rejected(
                    lambda: remotepaw.cmd_serve(self._args(token=token)))

    def test_serve_invalid_strong_persisted_header_token_is_not_replaced(self):
        self._put(self.conf_file, '{"targets": {}, "default": null}')
        for suffix in ("中文", "é", "\r\nInjected: yes", "\x00", "\x7f", " space", "\tgap"):
            token = "SECRET_FIXTURE_persisted_" + suffix + "_end"
            with self.subTest(token=token):
                self.assertGreaterEqual(len(token), remotepaw.MIN_TOKEN_LEN)
                self._put(self.token_file, token)
                with mock.patch.object(remotepaw.secrets, "token_urlsafe") as generate:
                    self._assert_token_command_rejected(lambda: remotepaw.cmd_serve(self._args()))
                generate.assert_not_called()

    def test_serve_token_read_utf8_and_os_errors_are_generic_without_state_changes(self):
        self._put(self.token_file, b"SECRET_FIXTURE_invalid_utf8_\xff")
        self._assert_token_command_rejected(lambda: remotepaw.cmd_serve(self._args()))
        self._put(self.token_file, "SECRET_FIXTURE_unreadable_token")
        original = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path == self.token_file:
                raise OSError("SECRET_FIXTURE_injected_read_error")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", unreadable):
            self._assert_token_command_rejected(lambda: remotepaw.cmd_serve(self._args()))

    def test_add_invalid_header_tokens_fail_before_config_access_or_rpc(self):
        self._put(self.conf_file, '{"targets": {}, "default": null}')
        self._put(self.token_file, "unchanged-persisted-test-token")
        with mock.patch.object(remotepaw, "load_config") as load, \
                mock.patch.object(remotepaw, "save_config") as save:
            for token in ("SECRET_FIXTURE_中文", "SECRET_FIXTURE_é", "SECRET_FIXTURE_\r\nInjected: yes",
                          "SECRET_FIXTURE_\x00", "SECRET_FIXTURE_\x7f", "SECRET_FIXTURE_ space", "\t", " "):
                with self.subTest(token=token):
                    args = SimpleNamespace(addr="127.0.0.1:1", name="synthetic", token=token, cwd=None)
                    self._assert_token_command_rejected(lambda: remotepaw.cmd_add(args))
                    load.assert_not_called()
                    save.assert_not_called()

    def test_startup_registration_does_not_embed_shell_metacharacters(self):
        for token in ("fixture;echo_NOT_RUN_123", "fixture$HOME_NOT_RUN_123", "fixture%PATH%_NOT_RUN_123",
                      "fixture'quote_NOT_RUN_123", 'fixture"quote_NOT_RUN_123', "fixture`cmd`_NOT_RUN_123",
                      "fixture!bang_NOT_RUN_123", "fixture&pipe|_NOT_RUN_123", "fixture+/=base64_12345"):
            with self.subTest(token=token):
                output, _ = self._serve(token=token)
                commands = [line.strip() for line in output.splitlines()
                            if line.strip().startswith("remotepaw add ")]
                self.assertEqual(commands, ["remotepaw add b 127.0.0.1:8765"])
                self.assertIn("令牌输入提示", output)
                self.assertEqual(self.token_file.read_bytes(), token.encode("ascii"))
                self.assertEqual(self.server_factory.call_args.args[2], token)

    def test_add_prompt_accepts_literal_header_safe_shell_metacharacters(self):
        token = "fixture;$HOME%PATH%`quote'_123"
        args = SimpleNamespace(addr="127.0.0.1:1", name="synthetic", token=None, cwd=None)
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.object(remotepaw.sys, "stdin", io.StringIO(token + "\n")), \
                mock.patch.object(remotepaw, "rpc", side_effect=remotepaw.PortalError("offline fixture")), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(remotepaw.cmd_add(args), 0)
        self.assertEqual(json.loads(self.conf_file.read_text("utf-8"))["targets"]["synthetic"]["token"], token)
        self.assertNotIn(token, output.getvalue() + errors.getvalue())
        self.process_run.assert_not_called()
        self.server_factory.assert_not_called()

    def test_startup_generated_style_registration_remains_ready_to_paste(self):
        for token in ("fixture-URLsafe_token-12345", "-" + "A" * 32):
            with self.subTest(token=token):
                with mock.patch.object(remotepaw, "load_config") as load, \
                        mock.patch.object(remotepaw, "save_config") as save:
                    output, errors = self._serve(token=token)
                commands = [line.strip() for line in output.splitlines()
                            if line.strip().startswith("remotepaw add ")]
                self.assertEqual(commands, ["remotepaw add b 127.0.0.1:8765 --token=" + token])
                self.assertNotIn("令牌输入提示", output)
                self.assertEqual(errors, "")
                self.assertEqual(self.token_file.read_bytes(), token.encode("ascii"))
                self.assertEqual(self.server_factory.call_args.args[2], token)
                self.assertFalse(self.conf_file.exists())
                load.assert_not_called()
                save.assert_not_called()
                remotepaw.rpc.assert_not_called()
                remotepaw.kill_tree.assert_not_called()
                self.assertEqual(remotepaw.JOBS, {})

    def test_cli_parses_displayed_registration_with_leading_dash_token_without_state_access(self):
        token = "-" + "A" * 32
        address = "synthetic.invalid:18765"
        with mock.patch.object(remotepaw, "lan_ips", return_value=["synthetic.invalid"]), \
                mock.patch.object(remotepaw, "load_config") as load, \
                mock.patch.object(remotepaw, "save_config") as save, \
                mock.patch.object(remotepaw, "_write_private_text") as writer, \
                mock.patch.object(Path, "read_text", side_effect=AssertionError("unexpected state read")) as read:
            startup, _ = self._serve(token=token, port=18765)
            commands = [line.strip() for line in startup.splitlines()
                        if line.strip().startswith("remotepaw add ")]
            self.assertEqual(commands, ["remotepaw add b " + address + " --token=" + token])
            writer.assert_called_once_with(self.token_file, token)
            writer.reset_mock()
            self.server_factory.reset_mock()
            self.server.reset_mock()
            self.process_run.reset_mock()
            output, errors = io.StringIO(), io.StringIO()
            with mock.patch.object(remotepaw, "cmd_add", return_value=0) as add, \
                    mock.patch.object(remotepaw.sys, "argv", shlex.split(commands[0])), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
                    self.assertRaises(SystemExit) as raised:
                remotepaw.cli()
            self.assertEqual(raised.exception.code, 0)
            add.assert_called_once()
            args = add.call_args.args[0]
            self.assertEqual(args.name, "b")
            self.assertEqual(args.addr, address)
            self.assertEqual(args.token, token)
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(errors.getvalue(), "")
            load.assert_not_called()
            save.assert_not_called()
            read.assert_not_called()
            writer.assert_not_called()
            self.server_factory.assert_not_called()
            self.server.serve_forever.assert_not_called()
            self.process_run.assert_not_called()
            remotepaw.rpc.assert_not_called()
            remotepaw.kill_tree.assert_not_called()
        self.assertFalse(self.conf_dir.exists())
        self.assertEqual(remotepaw.JOBS, {})

    def test_serve_bind_failure_preserves_stored_token_and_has_no_startup_output(self):
        self._put(self.token_file, "persisted-token-at-least-16")
        self.server_factory.side_effect = OSError("injected bind failure")
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            with self.assertRaises(SystemExit) as raised:
                remotepaw.cmd_serve(self._args(token="replacement-token-at-least-16"))
        self.assertEqual(raised.exception.code, 2)
        self.process_run.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.token_file.read_text(encoding="utf-8"), "persisted-token-at-least-16")
        self.server.serve_forever.assert_not_called()
        remotepaw.rpc.assert_not_called()

    def test_serve_persistence_failure_closes_listener_before_warmup_or_serve(self):
        self._put(self.token_file, "persisted-token-at-least-16")
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.object(remotepaw, "_write_private_text",
                               side_effect=OSError("injected token write failure")) as writer, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
                self.assertRaises(SystemExit) as raised:
            remotepaw.cmd_serve(self._args(token="replacement-token-at-least-16"))
        self.assertEqual(raised.exception.code, 2)
        self.server_factory.assert_called_once()
        self.process_run.assert_not_called()
        writer.assert_called_once_with(self.token_file, "replacement-token-at-least-16")
        self.server.server_close.assert_called_once()
        self.server.serve_forever.assert_not_called()
        remotepaw.rpc.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertTrue(errors.getvalue().strip())
        self.assertEqual(self.token_file.read_text(encoding="utf-8"), "persisted-token-at-least-16")

    def test_serve_reuses_existing_token_and_handles_keyboard_interrupt(self):
        token = "persisted-token-at-least-16"
        self._put(self.token_file, token)
        self.server.serve_forever.side_effect = KeyboardInterrupt
        original_writer = remotepaw._write_private_text
        events = []

        def bind(*args, **kwargs):
            events.append("bind")
            self.assertEqual(self.token_file.read_text(encoding="utf-8"), token)
            return self.server

        def write(path, text):
            events.append("write")
            return original_writer(path, text)

        self.server_factory.side_effect = bind
        with mock.patch.object(remotepaw, "_write_private_text", side_effect=write):
            self._serve()
        self.assertEqual(events, ["bind", "write"])
        self.assertEqual(self.server_factory.call_args.args[2], token)
        self.assertEqual(self.token_file.read_text(encoding="utf-8"), token)
        self.server.serve_forever.assert_called_once()
        self.server.server_close.assert_called_once()
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.token_file.stat().st_mode), 0o600)

    def test_serve_generates_token_for_absent_or_weak_persisted_token_after_bind(self):
        for old_token in (None, "weak"):
            with self.subTest(old_token=old_token):
                if old_token is not None:
                    self._put(self.token_file, old_token)
                self.server.reset_mock()
                generated = "generated-fixture-token-at-least-16"

                def bind(*args, **kwargs):
                    if old_token is None:
                        self.assertFalse(self.token_file.exists())
                    else:
                        self.assertEqual(self.token_file.read_text(encoding="utf-8"), old_token)
                    self.assertEqual(args[2], generated)
                    return self.server

                self.server_factory.side_effect = bind
                with mock.patch.object(remotepaw.secrets, "token_urlsafe", return_value=generated):
                    self._serve()
                self.assertEqual(self.token_file.read_text(encoding="utf-8"), generated)
                self.server.serve_forever.assert_called_once()
                self.server.server_close.assert_called_once()
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(self.token_file.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
