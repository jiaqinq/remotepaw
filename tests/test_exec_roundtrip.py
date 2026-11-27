"""Real exec round trips, confined to loopback and disposable Python children.

Does not load client config, touch AI apps, run GUI APIs or contact other hosts.
"""
import base64
import sys
import threading
import unittest

import portal


class ExecRoundtripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = portal.PortalServer(("127.0.0.1", 0), portal.Handler,
                                         "local-test-token-1234", "utf-8", False, False)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.target = {"host": "127.0.0.1", "port": cls.server.server_port,
                      "token": cls.server.token}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def run_script(self, source, timeout=5):
        # Avoid shell quoting differences: source travels through stdin, not -c.
        return portal.collect_exec(
            self.target, '"{}" -u -'.format(sys.executable), timeout=timeout,
            stdin_b64=base64.b64encode(source.encode("utf-8")).decode("ascii"))

    def test_stdout_stderr_stdin_and_nonzero_exit(self):
        code, out, err = self.run_script(
            "import sys\n"
            "sys.stdout.buffer.write('hello 中文\\n'.encode('utf-8'))\n"
            "sys.stderr.buffer.write(b'warning\\n')\n"
            "sys.exit(7)\n")
        self.assertEqual(code, 7)
        self.assertIn("hello 中文", out)
        self.assertIn("warning", err)

    def test_server_timeout_is_reported_as_124(self):
        code, _, err = self.run_script("import time\ntime.sleep(10)\n", timeout=0.2)
        self.assertEqual(code, 124)
        self.assertIn("0.2s", err)


if __name__ == "__main__":
    unittest.main()
