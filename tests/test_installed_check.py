"""Installed-check helper regressions: temporary files/mocked metadata only.

Loading the sibling helper by a unique alias works in checkout and sdist tests,
without importing an installed helper or assuming installed package metadata.
"""

import builtins
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
import uuid


HELPER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_installed.py"


def load_helper():
    spec = importlib.util.spec_from_file_location(
        "_installed_check_fixture_" + uuid.uuid4().hex, str(HELPER_PATH))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


class InstalledCheckTests(unittest.TestCase):
    def setUp(self):
        self.helper = load_helper()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "reviewed"
        self.source.mkdir()
        self.prefix = self.root / "venv"
        self.installed = self.prefix / "lib" / "remotepaw.py"
        self.installed.parent.mkdir(parents=True)
        # Neither the reviewed nor installed fixture is ever executed.
        self.raw = (b'VERSION = "9.8.7"\r\n'
                    b'raise RuntimeError("source must not execute")\r\n')
        (self.source / "remotepaw.py").write_bytes(self.raw)
        self.installed.write_bytes(self.raw)
        self.facts = dict(source_root=self.source, module_path=self.installed,
                          prefix=self.prefix, module_version="9.8.7",
                          distribution_version="9.8.7", alias_is_module=True,
                          entry_points={"remotepaw": "remotepaw:cli",
                                        "portal": "remotepaw:cli"})

    def verify(self, **changes):
        facts = dict(self.facts)
        facts.update(changes)
        return self.helper.verify_installation(**facts)

    def test_import_is_inert(self):
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name in ("remotepaw", "portal"):
                self.fail("helper import must not import application")
            return original_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=guarded_import), \
                mock.patch.object(unittest.TestLoader, "discover") as discover, \
                mock.patch.object(unittest.TextTestRunner, "run") as run:
            helper = load_helper()
        self.assertTrue(callable(helper.main))
        discover.assert_not_called()
        run.assert_not_called()

    def test_matching_files_identity_literal_and_metadata_succeed(self):
        result = self.verify()
        self.assertEqual(result, {"version": "9.8.7",
                                  "sha256": hashlib.sha256(self.raw).hexdigest()})
        # Console metadata validation is optional at the fixture-only boundary.
        self.assertEqual(self.verify(entry_points=None), result)
        # Normalize paths before comparing source and installation identities.
        self.assertEqual(self.verify(source_root=self.source / ".." / "reviewed"), result)

    def test_rejects_checkout_import_and_outside_prefix(self):
        for path in (self.source / "remotepaw.py",
                     self.root / "venv-sibling" / "remotepaw.py", None):
            with self.subTest(path=path), self.assertRaises(self.helper.CheckError):
                self.verify(module_path=path)
        # Even a venv nested within a checkout must reject the source module.
        with self.assertRaises(self.helper.CheckError):
            self.verify(module_path=self.source / "remotepaw.py", prefix=self.root)

    def test_rejects_stale_bytes_including_newline_only_difference(self):
        for raw in (self.raw + b"# stale\n", self.raw.replace(b"\r\n", b"\n")):
            with self.subTest(raw=raw):
                self.installed.write_bytes(raw)
                with self.assertRaisesRegex(self.helper.CheckError, "bytes differ"):
                    self.verify()

    def test_rejects_version_and_metadata_mismatch_and_nonliteral_source(self):
        for changes in ({"module_version": "old"},
                        {"distribution_version": "old"},
                        {"distribution_version": None}):
            with self.subTest(changes=changes), self.assertRaises(self.helper.CheckError):
                self.verify(**changes)
        for raw in (b'VERSION = "9." + "8.7"\n', b'VERSION = 987\n',
                    b'VERSION = "9.8.7"\nVERSION = "9.8.7"\n', b"pass\n"):
            with self.subTest(raw=raw):
                (self.source / "remotepaw.py").write_bytes(raw)
                self.installed.write_bytes(raw)
                with self.assertRaisesRegex(self.helper.CheckError, "literal string VERSION"):
                    self.verify()

    def test_rejects_wrong_legacy_alias_and_console_metadata(self):
        with self.assertRaisesRegex(self.helper.CheckError, "legacy portal"):
            self.verify(alias_is_module=False)
        for scripts in ({}, {"remotepaw": "remotepaw:cli"},
                        {"remotepaw": "remotepaw:cli", "portal": "portal:cli"}):
            with self.subTest(scripts=scripts), self.assertRaises(self.helper.CheckError):
                self.verify(entry_points=scripts)

    def cli_context(self, stack):
        app = types.ModuleType("remotepaw")
        app.__file__ = str(self.installed)
        app.VERSION = "9.8.7"
        legacy = app
        stack.enter_context(mock.patch.dict(sys.modules, {"remotepaw": app, "portal": legacy}))
        stack.enter_context(mock.patch.object(self.helper.sys, "prefix", str(self.prefix)))
        stack.enter_context(mock.patch.object(self.helper.sys, "dont_write_bytecode", True))
        imports = stack.enter_context(mock.patch.object(
            self.helper.importlib, "import_module", side_effect={
                "remotepaw": app, "portal": legacy}.__getitem__))
        version = stack.enter_context(mock.patch.object(
            self.helper.metadata, "version", return_value="9.8.7"))
        entries = [types.SimpleNamespace(group="console_scripts", name=name, value=target)
                   for name, target in self.facts["entry_points"].items()]
        stack.enter_context(mock.patch.object(
            self.helper.metadata, "distribution",
            return_value=types.SimpleNamespace(entry_points=entries)))
        return imports, version

    def test_cli_discovers_with_installed_imports_and_fails_on_bad_or_zero_tests(self):
        cases = {
            "success": ("self.assertIs(remotepaw, portal)\n"
                        "        self.assertTrue(remotepaw.__file__.startswith(sys.prefix))", 0, 1),
            "failure": ('self.fail("PRIVATE-CONFIG-SENTINEL")', 1, 1),
            "error": ('raise RuntimeError("PRIVATE-CONFIG-SENTINEL")', 1, 1),
            "subtest": ('with self.subTest(secret="PRIVATE-CONFIG-SENTINEL"):\n'
                        '            self.fail("PRIVATE-CONFIG-SENTINEL")', 1, 1),
            "zero": (None, 1, 0),
        }
        for name, (body, expected_status, count) in cases.items():
            with self.subTest(name=name), contextlib.ExitStack() as stack:
                # Distinct discovery roots avoid cached test-module collisions.
                source = self.root / name
                source.mkdir()
                (source / "remotepaw.py").write_bytes(self.raw)
                tests = source / "tests"
                tests.mkdir()
                if body is not None:
                    (tests / ("test_installed_fixture_" + name + ".py")).write_text(
                        "import sys, unittest, remotepaw, portal\n"
                        "class Fixture(unittest.TestCase):\n"
                        "    def test_identity(self):\n"
                        "        print('PRIVATE-CONFIG-SENTINEL')\n"
                        "        " + body + "\n", encoding="utf-8")
                imports, version = self.cli_context(stack)
                # Discovery may add only tests, never the reviewed source root.
                stack.enter_context(mock.patch.object(sys, "path", list(sys.path)))
                output, error = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                    status = self.helper.main(["--source-root", str(source)])
                self.assertEqual(status, expected_status, error.getvalue())
                self.assertIn("PASS installed identity:", output.getvalue())
                self.assertIn("Tests: run={}".format(count), output.getvalue())
                self.assertNotIn("PRIVATE-CONFIG-SENTINEL", output.getvalue() + error.getvalue())
                self.assertNotIn(str(source), sys.path)
                self.assertEqual([call.args[0] for call in imports.call_args_list],
                                 ["remotepaw", "portal"])
                version.assert_called_once_with("remotepaw")
                if name == "zero":
                    self.assertIn("zero tests", error.getvalue())
                elif name != "success":
                    label = "ERROR" if name == "error" else "FAIL"
                    self.assertEqual(error.getvalue().strip(),
                                     "{} test: test_installed_fixture_{}.Fixture.test_identity".format(
                                         label, name))

    def test_cli_validation_errors_are_friendly_and_do_not_discover(self):
        for failure in ("metadata", "pollution", "import"):
            with self.subTest(failure=failure), contextlib.ExitStack() as stack:
                imports, version = self.cli_context(stack)
                if failure == "metadata":
                    version.side_effect = self.helper.metadata.PackageNotFoundError(
                        "PRIVATE-CONFIG-SENTINEL")
                elif failure == "import":
                    imports.side_effect = ImportError("PRIVATE-CONFIG-SENTINEL")
                else:
                    stack.enter_context(mock.patch.object(
                        self.helper.Path, "cwd", return_value=self.source))
                discover = stack.enter_context(mock.patch.object(unittest.TestLoader, "discover"))
                output, error = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                    status = self.helper.main(["--source-root", str(self.source)])
                self.assertEqual(status, 1)
                self.assertIn("FAIL installed check:", error.getvalue())
                self.assertNotIn("Traceback", error.getvalue())
                self.assertNotIn("PRIVATE-CONFIG-SENTINEL", error.getvalue())
                discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
