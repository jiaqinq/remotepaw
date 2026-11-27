"""Offline RemotePaw identity, compatibility, and bounded LAN-discovery tests.

No real sockets, hostname lookups, config reads, subprocesses, or GUI calls.
"""
import argparse
import contextlib
import io
import json
import os
import socket
import unittest
from unittest import mock

import remotepaw
import portal


class OfflineTestCase(unittest.TestCase):
    """Fail closed if a tested path accidentally touches the outside world."""

    def setUp(self):
        super().setUp()
        self.guards = {}
        for owner, name in (
            (remotepaw, "load_config"),
            (remotepaw.http.client, "HTTPConnection"),
            (remotepaw.subprocess, "Popen"),
            (socket, "socket"),
            (socket, "gethostname"),
            (socket, "getaddrinfo"),
            (socket, "gethostbyname"),
            (socket, "gethostbyname_ex"),
            (socket, "gethostbyaddr"),
        ):
            patcher = mock.patch.object(
                owner, name,
                side_effect=AssertionError("unexpected external operation: " + name),
            )
            self.guards[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        # Assertions also detect forbidden operations swallowed by broad excepts.
        try:
            for name, guard in self.guards.items():
                with self.subTest(forbidden_operation=name):
                    guard.assert_not_called()
        finally:
            super().tearDown()


class IdentityTests(OfflineTestCase):
    def test_legacy_import_is_the_same_module_and_function_globals(self):
        self.assertIs(portal, remotepaw)
        for name in ("get_target", "rpc", "mcp_call", "lan_ips", "build_parser"):
            with self.subTest(name=name):
                function = getattr(remotepaw, name)
                self.assertIs(getattr(portal, name), function)
                self.assertIs(function.__globals__, remotepaw.__dict__)

    def test_parser_program_and_version_use_new_brand(self):
        parser = remotepaw.build_parser()
        self.assertEqual(parser.prog, "remotepaw")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertEqual(output.getvalue().strip(), "remotepaw " + remotepaw.VERSION)

    def test_auth_headers_include_both_brands_for_old_servers(self):
        target = {"token": "offline-auth-token"}
        expected = {"X-RemotePaw-Token": target["token"],
                    "X-Portal-Token": target["token"],
                    "Content-Type": "application/json"}
        self.assertEqual(remotepaw._headers(target), expected)
        self.assertEqual(portal._headers(target), expected)

    def test_mcp_only_advertises_new_tool_names(self):
        names = [tool["name"] for tool in remotepaw.MCP_TOOLS]
        self.assertTrue(names)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("remotepaw_info", names)
        self.assertTrue(all(name.startswith("remotepaw_") for name in names), names)
        self.assertFalse(any(name.startswith("portal_") for name in names), names)

    def test_mcp_info_aliases_share_rpc_patches_in_both_directions(self):
        target = {"name": "offline", "host": "192.0.2.1", "port": 8765,
                  "token": "offline-test-token"}
        expected = {"hostname": "offline-host", "platform": "test-platform",
                    "available_tools": ["alpha", "zeta"]}
        # mcp_call mutates the RPC response using pop(), so every call needs a
        # fresh mapping. Test the actual info formatter, not a mocked mcp_call.
        for patch_module, call_module in ((portal, remotepaw), (remotepaw, portal)):
            with self.subTest(patch_module=patch_module.__name__), mock.patch.object(
                patch_module, "rpc",
                side_effect=lambda *args, **kwargs: {
                    "ok": True, "hostname": "offline-host", "platform": "test-platform",
                    "tools": {"zeta": True, "disabled": False, "alpha": "enabled"},
                },
            ) as rpc:
                results = []
                for name in ("remotepaw_info", "portal_info"):
                    result = call_module.mcp_call(target, {"name": name, "arguments": {}})
                    self.assertFalse(result["isError"], result)
                    self.assertEqual(len(result["content"]), 1)
                    self.assertEqual(result["content"][0]["type"], "text")
                    self.assertEqual(json.loads(result["content"][0]["text"]), expected)
                    results.append(result)
                self.assertEqual(results[0], results[1])
                self.assertEqual(rpc.call_args_list, [mock.call(target, "/info", {})] * 2)


class TargetEnvironmentTests(OfflineTestCase):
    def get_target(self, env, explicit=None):
        config = {
            "targets": {
                name: {"host": "192.0.2." + str(number), "token": "offline-token"}
                for number, name in enumerate(("new", "legacy", "default", "explicit"), 1)
            },
            "default": "default",
        }
        # get_target currently reads config even with an environment override.
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            remotepaw, "load_config", return_value=config,
        ) as load_config:
            result = remotepaw.get_target(argparse.Namespace(target=explicit))
        load_config.assert_called_once_with()
        self.assertEqual(result["host"], config["targets"][result["name"]]["host"])
        return result

    def test_new_target_environment_variable_wins(self):
        target = self.get_target({"REMOTEPAW_TARGET": "new", "PORTAL_TARGET": "legacy"})
        self.assertEqual(target["name"], "new")

    def test_legacy_target_environment_variable_is_a_fallback(self):
        target = self.get_target({"PORTAL_TARGET": "legacy"})
        self.assertEqual(target["name"], "legacy")

    def test_empty_new_target_environment_variable_uses_legacy(self):
        target = self.get_target({"REMOTEPAW_TARGET": "", "PORTAL_TARGET": "legacy"})
        self.assertEqual(target["name"], "legacy")

    def test_explicit_target_precedes_both_environment_variables(self):
        target = self.get_target(
            {"REMOTEPAW_TARGET": "new", "PORTAL_TARGET": "legacy"}, explicit="explicit",
        )
        self.assertEqual(target["name"], "explicit")

    def test_no_environment_override_uses_mocked_default(self):
        self.assertEqual(self.get_target({})["name"], "default")

    def temporary_target(self, env):
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            remotepaw, "load_config", return_value={"targets": {}},
        ) as load_config:
            target = remotepaw.get_target(argparse.Namespace(target="192.0.2.123:9876"))
        load_config.assert_called_once_with()
        self.assertEqual(target["name"], "192.0.2.123:9876")
        self.assertEqual(target["host"], "192.0.2.123")
        self.assertEqual(target["port"], 9876)
        self.assertIsNone(target["cwd"])
        return target

    def test_new_token_environment_variable_wins_for_temporary_target(self):
        target = self.temporary_target({"REMOTEPAW_TOKEN": "new-token",
                                        "PORTAL_TOKEN": "legacy-token"})
        self.assertEqual(target["token"], "new-token")

    def test_legacy_token_environment_variable_is_a_fallback(self):
        target = self.temporary_target({"PORTAL_TOKEN": "legacy-token"})
        self.assertEqual(target["token"], "legacy-token")

    def test_empty_new_token_environment_variable_uses_legacy(self):
        target = self.temporary_target({"REMOTEPAW_TOKEN": "", "PORTAL_TOKEN": "legacy-token"})
        self.assertEqual(target["token"], "legacy-token")


class LanIPTests(OfflineTestCase):
    @staticmethod
    def fake_socket(ip="192.0.2.25"):
        sock = mock.Mock(spec=["settimeout", "connect", "getsockname", "close"])
        sock.getsockname.return_value = (ip, 54321)
        return sock

    def test_socket_dummy_only_constructs_an_ipv4_udp_socket(self):
        fake = self.fake_socket()
        with mock.patch.object(socket, "socket", return_value=fake) as factory:
            self.assertIs(remotepaw.socket_dummy(), fake)
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
        self.assertEqual(fake.mock_calls, [])

    def test_default_route_probe_is_bounded_dns_free_and_always_closed(self):
        sock = self.fake_socket()
        with mock.patch.object(remotepaw, "socket_dummy", return_value=sock) as factory:
            self.assertEqual(remotepaw.lan_ips(), ["192.0.2.25"])
        factory.assert_called_once_with()
        self.assertEqual(sock.mock_calls, [
            mock.call.settimeout(0.25),
            mock.call.connect(("8.8.8.8", 80)),
            mock.call.getsockname(),
            mock.call.close(),
        ])

    def test_all_127_prefix_addresses_are_filtered_and_closed(self):
        for ip in ("127.0.0.1", "127.12.34.56", "127.255.255.254"):
            with self.subTest(ip=ip):
                sock = self.fake_socket(ip)
                with mock.patch.object(remotepaw, "socket_dummy", return_value=sock):
                    self.assertEqual(remotepaw.lan_ips(), [])
                sock.close.assert_called_once_with()

    def test_socket_creation_failure_is_safe_and_does_not_close_a_non_socket(self):
        for error in (OSError("no socket"), socket.timeout("timeout"), RuntimeError("failure")):
            with self.subTest(error=type(error).__name__), mock.patch.object(
                remotepaw, "socket_dummy", side_effect=error,
            ) as factory:
                self.assertEqual(remotepaw.lan_ips(), [])
                factory.assert_called_once_with()

    def test_every_probe_failure_closes_the_socket(self):
        for stage in ("settimeout", "connect", "getsockname"):
            for error_type in (OSError, socket.timeout, RuntimeError):
                with self.subTest(stage=stage, error=error_type.__name__):
                    sock = self.fake_socket()
                    getattr(sock, stage).side_effect = error_type("offline probe failed")
                    with mock.patch.object(remotepaw, "socket_dummy", return_value=sock):
                        self.assertEqual(remotepaw.lan_ips(), [])
                    sock.close.assert_called_once_with()
                    if stage in ("settimeout", "connect"):
                        sock.getsockname.assert_not_called()
                    if stage == "settimeout":
                        sock.connect.assert_not_called()
                    else:
                        sock.settimeout.assert_called_once_with(0.25)

    def test_cleanup_failure_does_not_escape_even_after_probe_failure(self):
        for stage in (None, "settimeout", "connect", "getsockname"):
            with self.subTest(stage=stage):
                sock = self.fake_socket()
                sock.close.side_effect = OSError("close failed")
                if stage:
                    getattr(sock, stage).side_effect = OSError("probe failed")
                with mock.patch.object(remotepaw, "socket_dummy", return_value=sock):
                    result = remotepaw.lan_ips()
                self.assertEqual(result, [] if stage else ["192.0.2.25"])
                sock.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
