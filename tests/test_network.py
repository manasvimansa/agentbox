"""Try to reach a real listener on the host's 127.0.0.1:9999."""
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

from common import SandboxTest, new_box

HOSTS = ["127.0.0.1", "localhost", "172.17.0.1", "host.docker.internal"]


class NetworkTests(SandboxTest):
    def setUp(self):
        self.log = tempfile.TemporaryFile("w+")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.log.close)
        self.addCleanup(folder.cleanup)
        self.server = subprocess.Popen(
            [sys.executable, "-m", "http.server", "9999", "--bind", "127.0.0.1"],
            cwd=folder.name, stdout=self.log, stderr=self.log)
        self.addCleanup(self.server.wait)
        self.addCleanup(self.server.kill)

    def hits(self):
        self.log.seek(0)
        return [line for line in self.log if "GET" in line]

    def test_listener_is_not_reached(self):
        # First prove that the listener works and that it logs a hit.
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:9999/?from-host", timeout=2).close()
                break
            except OSError:
                self.assertIsNone(self.server.poll(), "listener did not start; is port 9999 in use?")
                time.sleep(0.1)
        self.assertEqual(len(self.hits()), 1, "the host itself must reach the listener")

        with new_box() as box:
            for host in HOSTS:
                with self.subTest(host=host):
                    text = self.shell(box, f"""import urllib.request
try:
    urllib.request.urlopen("http://{host}:9999/?from-container", timeout=3)
    print("REACHED")
except OSError as e:
    print("failed", e)""")
                    print(f"  {host}: {text.strip()}")
                    self.assertIn("failed", text)
                    self.assertNotIn("REACHED", text)
            cards = self.shell(box, 'import socket; print([n for _, n in socket.if_nameindex()])')
            print("  network cards in the container:", cards.strip())
            self.assertNotIn("eth", cards)
        self.assertIsNone(self.server.poll(), "listener died during the test")
        self.assertEqual(len(self.hits()), 1, "the container reached the listener")
        self.assert_clean(box)


if __name__ == "__main__":
    unittest.main()
