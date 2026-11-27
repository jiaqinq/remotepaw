#!/usr/bin/env python3
"""Check an installed release against a reviewed checkout or unpacked sdist.

Run with the selected virtual environment's Python, from outside the source tree::

    /absolute/venv/bin/python /absolute/source/scripts/check_installed.py \
        --source-root /absolute/source

Only the standard library is needed (Python 3.8+). This does not install anything,
run the GUI/selftest, or read application configuration. Importing this helper
neither imports the application nor runs tests. Tests are discovered from the
reviewed source, with the verified installed application retained in sys.modules.
"""

import argparse
import ast
import contextlib
import hashlib
import importlib
from importlib import metadata
import io
from pathlib import Path
import sys
import unittest


class CheckError(Exception):
    """An expected validation failure with a safe, value-free explanation."""


def _under(path, directory):
    """Path.is_relative_to equivalent for Python 3.8, after resolving links."""
    try:
        path.relative_to(directory)
        return True
    except ValueError:
        return False


def _source_version(raw):
    """Read one top-level literal VERSION assignment without executing source."""
    try:
        tree = ast.parse(raw)
        values = []
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if any(isinstance(target, ast.Name) and target.id == "VERSION"
                   for target in targets):
                values.append(ast.literal_eval(node.value))
        if len(values) != 1 or not isinstance(values[0], str) or not values[0]:
            raise ValueError
        return values[0]
    except (SyntaxError, ValueError, TypeError):
        raise CheckError("reviewed source must contain one literal string VERSION") from None


def verify_installation(source_root, module_path, prefix, module_version,
                        distribution_version, alias_is_module, entry_points=None):
    """Validate supplied identity facts without importing application/metadata.

    This pure verification boundary only reads the two module files. Optional
    entry_points is a mapping of console-script names to their metadata targets.
    Paths are resolved, including symlinks, before checking the installation.
    """
    source = Path(source_root).resolve() / "remotepaw.py"
    source = source.resolve()
    if not module_path:
        raise CheckError("installed module has no file identity")
    installed = Path(module_path).resolve()
    environment = Path(prefix).resolve()
    if installed == source:
        raise CheckError("application was imported from reviewed source, not the installation")
    if not _under(installed, environment):
        raise CheckError("application module is outside the selected Python environment")
    if not alias_is_module:
        raise CheckError("legacy portal import is not the remotepaw module")
    reviewed_bytes = source.read_bytes()
    installed_bytes = installed.read_bytes()
    if installed_bytes != reviewed_bytes:
        raise CheckError("installed module bytes differ from reviewed source")
    version = _source_version(reviewed_bytes)
    if module_version != version:
        raise CheckError("installed VERSION differs from reviewed source")
    if distribution_version != version:
        raise CheckError("distribution metadata version differs from reviewed source")
    if entry_points is not None:
        for name in ("remotepaw", "portal"):
            if entry_points.get(name) != "remotepaw:cli":
                raise CheckError("modern or legacy console-script metadata is missing or incorrect")
    return {"version": version,
            "sha256": hashlib.sha256(installed_bytes).hexdigest()}


def _console_scripts():
    scripts = {}
    for entry in metadata.distribution("remotepaw").entry_points:
        if entry.group == "console_scripts" and entry.name in ("remotepaw", "portal"):
            if entry.name in scripts:
                raise CheckError("duplicate console-script metadata")
            scripts[entry.name] = entry.value
    return scripts


def _run_tests(source_root):
    tests = source_root / "tests"
    if not tests.is_dir():
        raise CheckError("reviewed source has no tests directory")
    # Do not add the source root to sys.path: only the tests directory is needed.
    # Keep output private: assertion messages and test prints can contain config
    # or credentials. Report only counts and regression IDs, not captured output
    # or tracebacks; unwrap subtests so their parameter values are never printed.
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        loader = unittest.TestLoader()
        suite = loader.discover(str(tests), top_level_dir=str(tests))
        result = unittest.TextTestRunner(stream=captured, verbosity=0).run(suite)
    print("Tests: run={} failures={} errors={} skipped={} unexpected_successes={}".format(
        result.testsRun, len(result.failures), len(result.errors), len(result.skipped),
        len(result.unexpectedSuccesses)), flush=True)
    for label, problems in (("FAIL", result.failures), ("ERROR", result.errors)):
        identities = {getattr(test, "test_case", test).id() for test, _ in problems}
        for identity in sorted(identities):
            print("{} test: {}".format(label, identity), file=sys.stderr)
    for test in result.unexpectedSuccesses:
        print("UNEXPECTED SUCCESS test: {}".format(test.id()), file=sys.stderr)
    if not result.testsRun:
        raise CheckError("test discovery found zero tests")
    return result.wasSuccessful()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--source-root", required=True, type=Path,
                        help="reviewed checkout or unpacked sdist root (relative paths resolve from cwd)")
    arguments = parser.parse_args(argv)
    try:
        source_root = arguments.source_root.resolve()
        if _under(Path.cwd().resolve(), source_root):
            raise CheckError("run this command from outside the reviewed source root")
        # Imports deliberately happen only here, before unittest touches sys.path.
        application = importlib.import_module("remotepaw")
        legacy = importlib.import_module("portal")
        identity = verify_installation(
            source_root, getattr(application, "__file__", None), sys.prefix,
            getattr(application, "VERSION", None), metadata.version("remotepaw"),
            legacy is application, _console_scripts())
        print("PASS installed identity: remotepaw version={} sha256={}".format(
            identity["version"], identity["sha256"]), flush=True)
        return 0 if _run_tests(source_root) else 1
    except CheckError as exc:
        print("FAIL installed check: {}".format(exc), file=sys.stderr)
    except (OSError, ImportError, SyntaxError, ValueError, TypeError, AttributeError):
        # Never echo exception values: paths, environment or import errors may
        # carry private configuration. Expected failures must not traceback.
        print("FAIL installed check: unable to read source, installed modules, metadata, or tests",
              file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
