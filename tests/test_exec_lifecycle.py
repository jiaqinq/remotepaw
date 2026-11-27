"""Exec lifecycle regressions using only in-memory handlers, processes and time.

No server, worker thread, subprocess, GUI, user configuration or remote is used.
"""
import io
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import portal


class FakeHandler:
    """Only the HTTP surface used by api_exec; never opens a socket."""

    def __init__(self):
        self.server = SimpleNamespace(no_chcp=False, encoding="utf-8")
        self.connection = mock.Mock(spec=["settimeout"])
        self.wfile = io.BytesIO()
        self.send_response = mock.Mock()
        self.send_header = mock.Mock()
        self.end_headers = mock.Mock()

    def events(self):
        return [json.loads(line) for line in self.wfile.getvalue().splitlines()]


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        # Advance deterministically, never sleep in real time. The limit also
        # makes a monitor-loop regression fail instead of hanging this suite.
        self.sleeps += 1
        if self.sleeps > 100:
            raise AssertionError("exec monitor failed to terminate")
        self.now += max(seconds, 0.25)


class FakePumpThread:
    """An open inherited pipe, or an already-drained pump, without a thread."""

    def __init__(self, *, target, args=(), daemon=False, alive=True):
        self.target = target
        self.args = args
        self.daemon = daemon
        self.alive = alive
        self.start = mock.Mock()
        self.join = mock.Mock()

    def is_alive(self):
        return self.alive


class HeartbeatFailureWriter(io.BytesIO):
    def __init__(self, failure_stage):
        super().__init__()
        self.failure_stage = failure_stage
        self.attempts = []
        self.last_event = None

    def write(self, data):
        self.last_event = json.loads(data)
        self.attempts.append(self.last_event)
        if self.last_event["t"] == "heartbeat" and self.failure_stage == "write":
            raise BrokenPipeError("client disconnected during heartbeat")
        return super().write(data)

    def flush(self):
        if self.last_event and self.last_event["t"] == "heartbeat":
            if self.failure_stage == "flush":
                raise ConnectionResetError("client disconnected during flush")
        return super().flush()


class ExecLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.handler = FakeHandler()
        self.tmp = mock.Mock(spec=["unlink"])
        self.spec = {"argv": ["not-a-real-executable"], "shell": False,
                     "tmp": self.tmp, "encoding": "utf-8", "env": {}}
        self.clock = FakeClock()
        self.threads = []
        self.pumps_alive = True
        self.proc = mock.Mock(spec=["pid", "stdin", "stdout", "stderr", "poll", "wait"])
        self.proc.pid = 4321
        self.proc.stdin = io.BytesIO()
        self.proc.stdout = io.BytesIO()
        self.proc.stderr = io.BytesIO()
        self.proc.poll.return_value = None
        self.proc.wait.return_value = 0
        # Real Popen.wait records returncode; subsequent poll must observe exit.
        self.proc.wait.side_effect = self.finish_process

        self.prepare = self.patch("prepare_command", return_value=self.spec)
        self.popen = self.patch("subprocess.Popen", return_value=self.proc)
        self.kill = self.patch("kill_tree")
        self.patch("threading.Thread", side_effect=self.make_thread)
        self.patch("time.monotonic", side_effect=self.clock.monotonic)
        self.patch("time.sleep", side_effect=self.clock.sleep)
        self.patch("time.time", return_value=1000.0)
        # Guard against accidental real process-tree termination by a regression.
        self.patch("subprocess.run", side_effect=AssertionError("real subprocess forbidden"))

    def patch(self, name, **kwargs):
        patcher = mock.patch("portal." + name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def finish_process(self, timeout):
        self.proc.poll.return_value = self.proc.wait.return_value
        return self.proc.wait.return_value

    def make_thread(self, **kwargs):
        thread = FakePumpThread(**kwargs, alive=self.pumps_alive)
        self.threads.append(thread)
        return thread

    def execute(self, **request):
        return portal.api_exec(self.handler, {"cmd": "ignored", **request})

    def exit_code(self):
        exits = [event for event in self.handler.events() if event["t"] == "exit"]
        self.assertEqual(len(exits), 1)
        return exits[0]["code"]

    def test_malformed_stdin_unlinks_temporary_spec_without_spawn(self):
        for invalid in ("%%%", "a", "a===", ["not base64"]):
            with self.subTest(stdin=invalid):
                self.handler = FakeHandler()
                self.tmp.unlink.reset_mock()
                self.assertIsNone(self.execute(stdin=invalid))
                self.tmp.unlink.assert_called_once_with()
                self.popen.assert_not_called()
                self.kill.assert_not_called()
                self.handler.connection.settimeout.assert_called_once_with(10)
                self.assertEqual(self.exit_code(), 2)
                self.assertEqual([e["t"] for e in self.handler.events()], ["err", "exit"])

    def test_popen_failure_unlinks_temporary_spec(self):
        self.popen.side_effect = OSError("synthetic spawn failure")
        self.assertIsNone(self.execute())
        self.popen.assert_called_once()
        self.tmp.unlink.assert_called_once_with()
        self.kill.assert_not_called()
        self.assertEqual(self.exit_code(), 127)
        self.assertIn("synthetic spawn failure", self.handler.events()[0]["d"])
        self.assertEqual(self.threads, [])

    def test_nonfinite_and_negative_timeout_rejected_before_prepare(self):
        for timeout in (float("nan"), float("inf"), float("-inf"), -1, -0.01,
                        "NaN", "inf", "-inf", "-1"):
            with self.subTest(timeout=timeout):
                result = self.execute(timeout=timeout)
                self.assertIs(result["ok"], False)
                self.assertIn("timeout", result["error"])
                self.prepare.assert_not_called()
                self.popen.assert_not_called()
                self.tmp.unlink.assert_not_called()
                self.handler.send_response.assert_not_called()

    def test_silent_command_heartbeat_failure_kills_tree(self):
        for failure_stage in ("write", "flush"):
            with self.subTest(stage=failure_stage):
                self.handler = FakeHandler()
                self.handler.wfile = HeartbeatFailureWriter(failure_stage)
                self.kill.reset_mock()
                self.tmp.unlink.reset_mock()
                self.clock.now = 100.0
                self.clock.sleeps = 0
                self.proc.poll.return_value = None
                self.assertIsNone(self.execute())
                self.assertEqual([e["t"] for e in self.handler.wfile.attempts],
                                 ["start", "heartbeat"])
                self.assertGreaterEqual(self.clock.now, 101.0)
                self.kill.assert_called_once_with(self.proc)
                self.tmp.unlink.assert_called_once_with()
                self.handler.connection.settimeout.assert_called_once_with(10)
                self.assertEqual(self.proc.stdout.tell(), 0)
                self.assertEqual(self.proc.stderr.tell(), 0)

    def test_exited_root_with_live_pumps_still_checks_command_deadline(self):
        # A child may inherit stdout/stderr after its root exits successfully.
        self.proc.poll.return_value = 0
        self.proc.wait.return_value = 0
        self.assertIsNone(self.execute(timeout=2))
        self.assertEqual(self.exit_code(), 124)
        self.kill.assert_called_once_with(self.proc)
        self.assertGreaterEqual(self.clock.now, 102.0)
        self.assertLess(self.clock.now, 103.0)  # Not the separate 10s drain limit.
        self.assertTrue(all(t.is_alive() for t in self.threads))
        self.assertTrue(any(e["t"] == "err" and "2s" in e["d"]
                            for e in self.handler.events()))
        self.tmp.unlink.assert_called_once_with()
        for thread in self.threads:
            thread.join.assert_called_once_with(timeout=1)

    def test_exited_root_with_live_pumps_without_timeout_is_not_success(self):
        self.proc.poll.return_value = 0
        self.assertIsNone(self.execute(timeout=0))
        self.assertEqual(self.exit_code(), 125)
        self.kill.assert_called_once_with(self.proc)
        self.assertGreaterEqual(self.clock.now, 110.0)
        self.assertLess(self.clock.now, 111.0)
        self.tmp.unlink.assert_called_once_with()

    def test_drained_normal_exit_preserves_zero_and_nonzero(self):
        self.pumps_alive = False
        for code in (0, 7):
            with self.subTest(code=code):
                self.handler = FakeHandler()
                self.proc.poll.return_value = code
                self.proc.wait.return_value = code
                self.tmp.unlink.reset_mock()
                self.assertIsNone(self.execute(timeout=2))
                self.assertEqual(self.exit_code(), code)
                self.kill.assert_not_called()
                self.tmp.unlink.assert_called_once_with()

    def test_header_failure_also_unlinks_prepared_spec(self):
        self.handler.end_headers.side_effect = BrokenPipeError("headers failed")
        with self.assertRaises(BrokenPipeError):
            self.execute()
        self.tmp.unlink.assert_called_once_with()
        self.popen.assert_not_called()

    def test_thread_start_failure_kills_waits_and_unlinks(self):
        # Exercise both feed-thread and pump-thread startup, not just the helper
        # boundary, so a thread creation failure cannot silently orphan a child.
        for request in ({}, {"stdin": "aGVsbG8="}):
            with self.subTest(request=request):
                self.handler = FakeHandler()
                self.proc.poll.return_value = None
                self.proc.wait.reset_mock()
                self.kill.reset_mock()
                self.tmp.unlink.reset_mock()
                failure = RuntimeError("thread start failed")

                def broken_thread(**kwargs):
                    thread = self.make_thread(**kwargs)
                    thread.start.side_effect = failure
                    return thread

                with mock.patch.object(portal.threading, "Thread", side_effect=broken_thread):
                    with self.assertRaises(RuntimeError) as raised:
                        self.execute(**request)
                self.assertIs(raised.exception, failure)
                self.kill.assert_called_once_with(self.proc)
                self.proc.wait.assert_called_once_with(timeout=2)
                self.tmp.unlink.assert_called_once_with()
                self.assertFalse(any(e["t"] == "exit" for e in self.handler.events()))

    def test_monitor_exception_or_cancellation_kills_waits_and_unlinks(self):
        for failure in (RuntimeError("monitor failed"), KeyboardInterrupt("cancelled")):
            with self.subTest(failure=type(failure).__name__):
                self.handler = FakeHandler()
                self.proc.poll.return_value = None
                self.proc.wait.reset_mock()
                self.kill.reset_mock()
                self.tmp.unlink.reset_mock()
                # Fail inside the real monitor loop after pumps have started.
                with mock.patch.object(portal.time, "sleep", side_effect=failure):
                    with self.assertRaises(type(failure)) as raised:
                        self.execute()
                self.assertIs(raised.exception, failure)
                self.kill.assert_called_once_with(self.proc)
                self.proc.wait.assert_called_once_with(timeout=2)
                self.tmp.unlink.assert_called_once_with()
                self.assertFalse(any(e["t"] == "exit" for e in self.handler.events()))


class KillTreeTests(unittest.TestCase):
    def test_windows_nonzero_taskkill_falls_back_to_process_kill(self):
        proc = mock.Mock(spec=["pid", "kill", "poll"])
        proc.pid = 4321
        proc.poll.return_value = 0  # Even exited roots must not skip the tree attempt.
        failure = portal.subprocess.CalledProcessError(1, ["taskkill"])
        with mock.patch.object(portal.os, "name", "nt"):
            with mock.patch.object(portal.subprocess, "run", side_effect=failure) as run:
                portal.kill_tree(proc)
        run.assert_called_once_with(
            ["taskkill", "/F", "/T", "/PID", "4321"],
            stdout=portal.subprocess.DEVNULL, stderr=portal.subprocess.DEVNULL,
            timeout=15, check=True)
        proc.kill.assert_called_once_with()
        proc.poll.assert_not_called()


if __name__ == "__main__":
    unittest.main()
