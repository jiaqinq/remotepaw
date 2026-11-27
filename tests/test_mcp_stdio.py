"""Bounded MCP stdio: UTF-8 JSON lines with sequential JSON-RPC batches.

Unit fixtures use StringIO and forbid real files, config, sockets, processes and
API handlers. The separate wire fixture starts only this module in a disposable
home/cwd; it never sends tools/call or contacts the configured loopback endpoint.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import remotepaw


_MISSING = object()
KNOWN_PROTOCOL = "2024-11-05"
CANONICAL_TOOLS = {
    "remotepaw_exec", "remotepaw_read", "remotepaw_write", "remotepaw_ls",
    "remotepaw_push", "remotepaw_pull", "remotepaw_job_start",
    "remotepaw_job_logs", "remotepaw_job_stop", "remotepaw_info",
    "remotepaw_screenshot", "remotepaw_mouse", "remotepaw_keyboard",
    "remotepaw_windows", "remotepaw_ui",
}


def request(method="ping", mid=1, params=_MISSING):
    message = {"jsonrpc": "2.0", "method": method}
    if mid is not _MISSING:
        message["id"] = mid
    if params is not _MISSING:
        message["params"] = params
    return message


def initialize_params(version=KNOWN_PROTOCOL):
    return {"protocolVersion": version, "capabilities": {},
            "clientInfo": {"name": "stdio-test-only", "version": "1"}}


class MCPStdioUnitTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.target = {"name": "mock-only", "host": "127.0.0.1", "port": 9,
                       "token": "stdio-fixture-not-a-real-token"}
        self.get_target = self.stack.enter_context(mock.patch.object(
            remotepaw, "get_target", return_value=self.target))
        self.tool_call = self.stack.enter_context(mock.patch.object(
            remotepaw, "mcp_call", side_effect=AssertionError("unexpected tool execution")))
        # A missing mock must fail before reading user credentials, opening even
        # a loopback socket, launching a process or invoking a GUI/API handler.
        forbidden = {"load_config", "save_config", "rpc", "_conn", "socket_dummy",
                     "prepare_command", "kill_tree"}
        forbidden.update(name for name in vars(remotepaw) if name.startswith("api_"))
        for name in sorted(forbidden):
            self.stack.enter_context(mock.patch.object(
                remotepaw, name, side_effect=AssertionError("unexpected remotepaw." + name)))
        for name in ("socket", "create_connection", "getaddrinfo", "socketpair"):
            if hasattr(socket, name):
                self.stack.enter_context(mock.patch.object(
                    socket, name, side_effect=AssertionError("unexpected socket." + name)))
        for name in ("Popen", "run", "call", "check_call", "check_output",
                     "getoutput", "getstatusoutput"):
            self.stack.enter_context(mock.patch.object(
                subprocess, name, side_effect=AssertionError("unexpected subprocess." + name)))
        for name in ("system", "popen", "startfile", "posix_spawn", "posix_spawnp",
                     "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv",
                     "spawnve", "spawnvp", "spawnvpe"):
            if hasattr(os, name):
                self.stack.enter_context(mock.patch.object(
                    os, name, side_effect=AssertionError("unexpected os." + name)))

    def exchange_raw(self, lines):
        stdin = io.StringIO("\n".join(lines) + "\n")
        stdout, stderr = io.StringIO(), io.StringIO()
        args = SimpleNamespace(target="mock-only")
        self.get_target.reset_mock()
        # Scope file guards to execution so unittest can still format failures
        # after the guards are unwound. No disposable files are needed here.
        with contextlib.ExitStack() as execution:
            for namespace, names in (
                    (Path, ("open", "stat", "lstat", "exists", "is_dir", "is_file",
                            "read_text", "read_bytes", "write_text", "write_bytes",
                            "mkdir", "unlink", "rename", "replace", "touch", "rmdir")),
                    (os, ("open", "stat", "lstat", "listdir", "scandir")),
                    (io, ("open",))):
                for name in names:
                    execution.enter_context(mock.patch.object(
                        namespace, name,
                        side_effect=AssertionError("unexpected file access: " + name)))
            execution.enter_context(mock.patch(
                "builtins.open", side_effect=AssertionError("unexpected file open")))
            execution.enter_context(mock.patch.object(sys, "stdin", stdin))
            execution.enter_context(mock.patch.object(sys, "stdout", stdout))
            execution.enter_context(mock.patch.object(sys, "stderr", stderr))
            result = remotepaw.cmd_mcp(args)
        self.assertEqual(result, 0)
        self.get_target.assert_called_once_with(args)
        self.assertIn("MCP", stderr.getvalue())
        wire = stdout.getvalue()
        if wire:
            self.assertTrue(wire.endswith("\n"))
        return [json.loads(line, parse_constant=lambda value: self.fail(
            "non-finite number emitted on stdout: " + value)) for line in wire.splitlines()]

    def exchange(self, messages):
        return self.exchange_raw([json.dumps(message, ensure_ascii=True) for message in messages])

    def assert_error(self, message, code, mid=None):
        self.assertEqual(set(message), {"jsonrpc", "id", "error"})
        self.assertEqual(message["jsonrpc"], "2.0")
        self.assertIs(type(message["id"]), type(mid))
        self.assertEqual(message["id"], mid)
        self.assertEqual(message["error"]["code"], code)
        self.assertIsInstance(message["error"]["message"], str)
        self.assertTrue(message["error"]["message"])

    def test_initialize_advertises_only_known_version_and_tools_capability(self):
        messages = self.exchange([request("initialize", "init", initialize_params())])
        self.assertEqual(messages, [{"jsonrpc": "2.0", "id": "init", "result": {
            "protocolVersion": KNOWN_PROTOCOL, "capabilities": {"tools": {}},
            "serverInfo": {"name": "remotepaw", "version": remotepaw.VERSION}}}])
        self.tool_call.assert_not_called()

    def test_initialize_future_or_unsupported_version_negotiates_known_version(self):
        for version in ("2099-12-31", "2025-03-26", "unsupported-version"):
            with self.subTest(version=version):
                messages = self.exchange([request("initialize", 0, initialize_params(version))])
                self.assertEqual(messages[0]["id"], 0)
                self.assertEqual(messages[0]["result"]["protocolVersion"], KNOWN_PROTOCOL)
        self.tool_call.assert_not_called()

    def test_initialize_missing_or_wrong_protocol_version_is_invalid_params(self):
        cases = [{}, {"capabilities": {}, "clientInfo": {}}]
        cases.extend(initialize_params(version) for version in (None, False, 1, [], {}, ""))
        for params in cases:
            with self.subTest(params=params):
                messages = self.exchange([request("initialize", "init", params), request(mid=0)])
                self.assertEqual(len(messages), 2)
                self.assert_error(messages[0], -32602, "init")
                self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": 0, "result": {}})

    def test_initialized_notification_and_blank_lines_have_no_response(self):
        messages = self.exchange_raw(["", " \t", json.dumps(request(
            "notifications/initialized", _MISSING)), "", json.dumps(request(mid=0)), ""])
        self.assertEqual(messages, [{"jsonrpc": "2.0", "id": 0, "result": {}}])
        self.tool_call.assert_not_called()

    def test_ping_preserves_string_and_integer_ids_including_zero(self):
        ids = (0, -7, 2 ** 80, "", "request-1", "请求☃é🙂")
        messages = self.exchange([request(mid=mid) for mid in ids])
        self.assertEqual(len(messages), len(ids))
        for message, mid in zip(messages, ids):
            self.assertEqual(message, {"jsonrpc": "2.0", "id": mid, "result": {}})
            self.assertIs(type(message["id"]), type(mid))

    def test_escaped_lone_surrogate_id_roundtrips_and_does_not_break_next_ping(self):
        messages = self.exchange([request(mid="\ud800"), request(mid="tail")])
        self.assertEqual(messages, [{"jsonrpc": "2.0", "id": "\ud800", "result": {}},
                                    {"jsonrpc": "2.0", "id": "tail", "result": {}}])

    def test_tools_list_exposes_exactly_fifteen_canonical_tools_not_legacy_aliases(self):
        messages = self.exchange([request("tools/list", "list")])
        tools = messages[0]["result"]["tools"]
        self.assertEqual(len(tools), 15)
        self.assertEqual({tool["name"] for tool in tools}, CANONICAL_TOOLS)
        self.assertEqual(tools, remotepaw.MCP_TOOLS)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
        self.tool_call.assert_not_called()

    def test_tools_call_passes_target_params_and_result_without_reinterpreting_tool_error(self):
        params = {"name": "remotepaw_read", "arguments": {"path": "D:\\资料\\雪人.txt"}}
        result = {"content": [{"type": "text", "text": "模拟工具错误 é🙂"}], "isError": True}
        self.tool_call.side_effect = None
        self.tool_call.return_value = result
        messages = self.exchange([request("tools/call", "call", params)])
        self.assertEqual(messages, [{"jsonrpc": "2.0", "id": "call", "result": result}])
        self.tool_call.assert_called_once()
        actual_target, actual_params, send = self.tool_call.call_args[0]
        self.assertIs(actual_target, self.target)
        self.assertEqual(actual_params, params)
        self.assertTrue(callable(send))

    def test_tools_call_callback_notifications_remain_json_lines(self):
        progress = {"jsonrpc": "2.0", "method": "notifications/progress",
                    "params": {"progressToken": "进度", "progress": 1}}
        result = {"content": [{"type": "text", "text": "完成"}]}

        def call(target, params, send):
            self.assertIs(target, self.target)
            send(progress)
            return result

        self.tool_call.side_effect = call
        messages = self.exchange([request("tools/call", 3, {"name": "remotepaw_info"})])
        self.assertEqual(messages, [progress, {"jsonrpc": "2.0", "id": 3, "result": result}])

    def test_malformed_json_reports_parse_error_and_continues(self):
        for raw in ("{", '{"jsonrpc":', '{"a":1,}', "not JSON", '{"id":1}\x00'):
            with self.subTest(raw=raw):
                messages = self.exchange_raw([raw, json.dumps(request(mid="after"))])
                self.assertEqual(len(messages), 2)
                self.assert_error(messages[0], -32700)
                self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "after", "result": {}})

    def test_nonfinite_json_constants_are_parse_errors_not_supported_json(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            for raw in (literal, '{"jsonrpc":"2.0","method":"ping","id":' + literal + "}"):
                with self.subTest(raw=raw):
                    messages = self.exchange_raw([raw, json.dumps(request(mid=0))])
                    self.assert_error(messages[0], -32700)
                    self.assertEqual(messages[1]["id"], 0)

    def test_deeply_nested_wire_json_reports_parse_error_and_next_ping_continues(self):
        # New CPython versions can decouple the C JSON decoder's stack limit
        # from sys.getrecursionlimit(); 200 KB of wire also exceeds that limit.
        depth = max(100000, sys.getrecursionlimit() + 100)
        # Construct wire text, never a recursive Python object/json.dumps call.
        raw = "[" * depth + "0" + "]" * depth
        messages = self.exchange_raw([raw, json.dumps(request(mid="after-depth"))])
        self.assertEqual(len(messages), 2)
        self.assert_error(messages[0], -32700)
        self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "after-depth", "result": {}})

    def test_float_overflow_even_inside_params_is_parse_error_and_loop_continues(self):
        for literal in ("1e309", "-1e309", "1E+9999"):
            for raw in (literal, '{"jsonrpc":"2.0","method":"ping","id":17,'
                        '"params":{"overflow":' + literal + "}}"):
                with self.subTest(raw=raw):
                    messages = self.exchange_raw([raw, json.dumps(request(mid="after-overflow"))])
                    self.assertEqual(len(messages), 2)
                    self.assert_error(messages[0], -32700)
                    self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "after-overflow", "result": {}})

    def test_nonobject_json_and_empty_batch_are_invalid_requests_and_do_not_crash(self):
        for value in (None, True, False, 7, 1.5, "text", []):
            with self.subTest(value=value):
                messages = self.exchange([value, request(mid="after")])
                self.assertEqual(len(messages), 2)
                self.assert_error(messages[0], -32600)
                self.assertEqual(messages[1]["result"], {})
        self.tool_call.assert_not_called()

    def test_mixed_batch_is_one_response_array_and_next_line_still_works(self):
        batch = [request(mid=0), request("notifications/initialized", _MISSING),
                 7, request(mid="batch-second")]
        messages = self.exchange([batch, request(mid="tail")])
        self.assertEqual(len(messages), 2)
        self.assertIsInstance(messages[0], list)
        self.assertEqual(len(messages[0]), 3)
        self.assertEqual(messages[0][0], {"jsonrpc": "2.0", "id": 0, "result": {}})
        self.assert_error(messages[0][1], -32600)
        self.assertEqual(messages[0][2], {"jsonrpc": "2.0", "id": "batch-second", "result": {}})
        self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "tail", "result": {}})
        self.tool_call.assert_not_called()

    def test_nested_batch_members_are_invalid_not_recursively_dispatched(self):
        batch = [[request("tools/call", "nested", {"name": "remotepaw_exec"})],
                 [], None, request(mid="valid")]
        messages = self.exchange([batch])
        self.assertEqual(len(messages), 1)
        self.assertEqual(len(messages[0]), 4)
        for message in messages[0][:3]:
            self.assert_error(message, -32600)
        self.assertEqual(messages[0][3], {"jsonrpc": "2.0", "id": "valid", "result": {}})
        self.tool_call.assert_not_called()

    def test_batch_of_notifications_emits_nothing_and_never_executes_tools(self):
        batch = [request("notifications/initialized", _MISSING),
                 request("tools/call", _MISSING, {"name": "remotepaw_exec"}),
                 request("ping", _MISSING, None)]
        self.assertEqual(self.exchange([batch]), [])
        self.tool_call.assert_not_called()

    def test_batch_method_and_params_errors_keep_matching_ids(self):
        batch = [request("unknown", "missing-method"), request("ping", 0, []),
                 request("initialize", "missing-version", {}), request(mid="ok")]
        messages = self.exchange([batch])
        self.assertEqual(len(messages), 1)
        self.assertEqual(len(messages[0]), 4)
        self.assert_error(messages[0][0], -32601, "missing-method")
        self.assert_error(messages[0][1], -32602, 0)
        self.assert_error(messages[0][2], -32602, "missing-version")
        self.assertEqual(messages[0][3], {"jsonrpc": "2.0", "id": "ok", "result": {}})
        self.tool_call.assert_not_called()

    def test_missing_or_invalid_request_envelope_has_null_id(self):
        cases = [{}, {"method": "ping", "id": 17}, {"jsonrpc": "2.0", "id": 17}]
        cases.extend(dict(request(mid=17), jsonrpc=value) for value in (None, 2, "1.0", "2"))
        cases.extend(dict(request(mid=17), method=value) for value in (None, False, 1, [], {}))
        for message in cases:
            with self.subTest(message=message):
                replies = self.exchange([message, request(mid="after")])
                self.assertEqual(len(replies), 2)
                self.assert_error(replies[0], -32600)
                self.assertEqual(replies[1]["id"], "after")

    def test_bounded_mcp_request_ids_reject_null_bool_float_array_and_object(self):
        for mid in (None, True, False, 0.0, 1.5, [], {}):
            with self.subTest(mid=mid):
                messages = self.exchange([request(mid=mid), request(mid=0)])
                self.assert_error(messages[0], -32600)
                self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": 0, "result": {}})

    def test_recognized_methods_require_object_params_when_present(self):
        for method in ("initialize", "ping", "tools/list", "tools/call"):
            for params in (None, False, 1, "text", []):
                with self.subTest(method=method, params=params):
                    messages = self.exchange([request(method, "bad-params", params)])
                    self.assertEqual(len(messages), 1)
                    self.assert_error(messages[0], -32602, "bad-params")
        self.tool_call.assert_not_called()

    def test_tools_call_validates_name_and_optional_argument_object(self):
        cases = [{}, {"arguments": {}}, {"name": None}, {"name": False}, {"name": 1}]
        cases.extend({"name": "remotepaw_info", "arguments": value}
                     for value in (None, False, 1, "text", []))
        for params in cases:
            with self.subTest(params=params):
                messages = self.exchange([request("tools/call", 0, params)])
                self.assert_error(messages[0], -32602, 0)
        self.tool_call.assert_not_called()

    def test_wellformed_notifications_never_respond_or_execute_tools(self):
        notifications = [request(method, _MISSING, params)
                         for method in ("notifications/initialized", "initialize", "ping",
                                        "tools/list", "tools/call", "unknown/method")
                         for params in (_MISSING, {}, None, [], "invalid")]
        notifications.append(request("tools/call", _MISSING,
                                     {"name": "remotepaw_exec", "arguments": {"command": "unused"}}))
        self.assertEqual(self.exchange(notifications), [])
        self.tool_call.assert_not_called()

    def test_unknown_method_including_empty_string_preserves_request_id(self):
        for method in ("unknown/method", "future/雪人", ""):
            with self.subTest(method=method):
                messages = self.exchange([request(method, "unknown")])
                self.assert_error(messages[0], -32601, "unknown")
        self.tool_call.assert_not_called()

    def test_client_responses_are_ignored_to_avoid_response_error_loops(self):
        replies = [{"jsonrpc": "2.0", "id": 1, "result": {}},
                   {"jsonrpc": "2.0", "id": 2, "error": {"code": -32601, "message": "unused"}}]
        messages = self.exchange(replies + [request(mid="tail")])
        self.assertEqual(messages, [{"jsonrpc": "2.0", "id": "tail", "result": {}}])
        self.tool_call.assert_not_called()

    def test_internal_tool_exception_is_json_rpc_error_and_loop_continues(self):
        self.tool_call.side_effect = RuntimeError("synthetic fixture error")
        messages = self.exchange([request("tools/call", "call", {"name": "remotepaw_info"}),
                                  request(mid="tail")])
        self.assertEqual(len(messages), 2)
        self.assert_error(messages[0], -32603, "call")
        self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "tail", "result": {}})

    def test_unserializable_tool_result_becomes_internal_error_and_next_ping_continues(self):
        cyclic = {}
        cyclic["self"] = cyclic
        cases = (("object", object()), ("set", {1}), ("nan", float("nan")),
                 ("infinity", float("inf")), ("negative-infinity", -float("inf")),
                 ("cyclic", cyclic))
        for label, result in cases:
            with self.subTest(result_kind=label):
                self.tool_call.reset_mock()
                self.tool_call.side_effect = None
                self.tool_call.return_value = result
                messages = self.exchange([
                    request("tools/call", "bad-result", {"name": "remotepaw_info"}),
                    request(mid="tail")])
                self.assertEqual(len(messages), 2)
                self.assert_error(messages[0], -32603, "bad-result")
                self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "tail", "result": {}})
                self.tool_call.assert_called_once()

    def test_unserializable_batch_tool_result_preserves_other_responses_and_next_ping(self):
        cyclic = {}
        cyclic["self"] = cyclic
        cases = (("object", object()), ("set", {1}), ("nan", float("nan")),
                 ("infinity", float("inf")), ("negative-infinity", -float("inf")),
                 ("cyclic", cyclic))
        for label, result in cases:
            with self.subTest(result_kind=label):
                self.tool_call.reset_mock()
                self.tool_call.side_effect = None
                self.tool_call.return_value = result
                batch = [request(mid="before"),
                         request("tools/call", 0, {"name": "remotepaw_info"}),
                         request("tools/call", _MISSING, {"name": "remotepaw_info"}),
                         request(mid="after")]
                messages = self.exchange([batch, request(mid="tail")])
                self.assertEqual(len(messages), 2)
                self.assertIsInstance(messages[0], list)
                self.assertEqual(len(messages[0]), 3)
                self.assertEqual(messages[0][0], {"jsonrpc": "2.0", "id": "before", "result": {}})
                self.assert_error(messages[0][1], -32603, 0)
                self.assertEqual(messages[0][2], {"jsonrpc": "2.0", "id": "after", "result": {}})
                self.assertEqual(messages[1], {"jsonrpc": "2.0", "id": "tail", "result": {}})
                self.tool_call.assert_called_once()


class MCPStdioWireProcessTests(unittest.TestCase):
    def test_disposable_stdio_process_uses_utf8_wire_despite_cp1252_locale(self):
        # This is the only allowed child: no tools/call, server, GUI or remote
        # RPC. The explicit target is never contacted by initialize/ping/errors.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = os.environ.copy()
            for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                        "PYTHONUSERBASE", "TEMP", "TMP", "TMPDIR"):
                path = root / key.lower()
                path.mkdir()
                env[key] = str(path)
            env.update({"PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHONIOENCODING": "cp1252", "REMOTEPAW_TARGET": "127.0.0.1:9",
                        "REMOTEPAW_TOKEN": "stdio-fixture-not-a-real-token",
                        "PYTHONPATH": str(Path(remotepaw.__file__).resolve().parent)})
            env.pop("PORTAL_TARGET", None)
            env.pop("PORTAL_TOKEN", None)
            unicode_id = "请求☃é🙂"
            unicode_method = "future/雪人"
            lines = [json.dumps(request("initialize", "init", initialize_params())).encode("utf-8"),
                     json.dumps(request("notifications/initialized", _MISSING)).encode("utf-8"),
                     json.dumps(request(mid=0)).encode("utf-8"),
                     b'{"jsonrpc":', b'\xff',
                     json.dumps(request(unicode_method, unicode_id), ensure_ascii=False).encode("utf-8"),
                     json.dumps(request("future/surrogate", "\ud800"), ensure_ascii=True).encode("ascii"),
                     json.dumps(request(mid="tail")).encode("utf-8")]
            completed = subprocess.run(
                [sys.executable, "-u", "-m", "remotepaw", "-t", "127.0.0.1:9", "mcp"],
                input=b"\n".join(lines) + b"\n", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=str(root), env=env, timeout=15, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", "replace"))
            messages = [json.loads(line) for line in completed.stdout.decode("utf-8").splitlines()]
            self.assertEqual([message["id"] for message in messages],
                             ["init", 0, None, None, unicode_id, "\ud800", "tail"])
            self.assertEqual(messages[0]["result"]["protocolVersion"], KNOWN_PROTOCOL)
            self.assertEqual(messages[1]["result"], {})
            self.assertEqual(messages[2]["error"]["code"], -32700)
            self.assertEqual(messages[3]["error"]["code"], -32700)
            self.assertEqual(messages[4]["error"]["code"], -32601)
            self.assertIn(unicode_method, messages[4]["error"]["message"])
            self.assertEqual(messages[5]["error"]["code"], -32601)
            self.assertEqual(messages[6]["result"], {})
            self.assertFalse(any(root.rglob(".portal")), "stdio must not create user state")


if __name__ == "__main__":
    unittest.main()
