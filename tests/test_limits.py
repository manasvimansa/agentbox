"""Things that try to hang the run, flood it, or fill the disk."""
import subprocess
import time
import unittest

from common import SandboxTest, container_exists, new_box, python, sandbox


class LimitTests(SandboxTest):
    def test_named_pipe_does_not_hang(self):
        with new_box() as box:
            self.shell(box, 'import os; os.mkfifo("pipe")')
            start = time.monotonic()
            self.assertFalse(box.call_tool("read_file", {"path": "pipe"})[0])
            self.assertFalse(box.call_tool("write_file", {"path": "pipe", "content": "x"})[0])
            self.assertLess(time.monotonic() - start, 10)
        self.assertFalse((box.workspace / "pipe").exists())
        self.assert_clean(box)

    def test_background_process_is_killed(self):
        with new_box() as box:
            start = time.monotonic()
            self.shell(box, """import subprocess
subprocess.Popen(["python3","-c","import time\\nwhile True: open(\\"n\\",\\"a\\").write(\\"x\\"); time.sleep(0.02)"], start_new_session=True)
import time; time.sleep(1)""")
            self.assertLess(time.monotonic() - start, 10, "waited for the background process")
            size = (box.workspace / "n").stat().st_size
            self.assertGreater(size, 0, "the background process never ran")
            time.sleep(1)
            self.assertEqual((box.workspace / "n").stat().st_size, size, "still running")

    def test_huge_output_is_cut(self):
        with new_box() as box:
            text = self.shell(box, 'print("x"*5000000); open("after","w").write("done")')
            self.assertLess(len(text), 101_000)
            self.assertIn("output cut", text)
            # A finite command still gets to finish its work.
            self.assertEqual(box.call_tool("read_file", {"path": "after"}), (True, "done"))
            self.shell(box, 'open("big","w").write("y"*5000000)')
            self.assertLess(len(box.call_tool("read_file", {"path": "big"})[1]), 101_000)

    def test_endless_output_is_killed(self):
        with new_box() as box:
            start = time.monotonic()
            _, text = box.call_tool("shell", {"command": "yes"})
            self.assertIn("too much output", text)
            self.assertLess(time.monotonic() - start, 15)
            self.assertTrue(box.call_tool("shell", {"command": "ls"})[0])

    def test_timeout_kills_the_container(self):
        start = time.monotonic()
        with new_box(seconds=6) as box:
            with self.assertRaises(sandbox.OutOfTime):
                box.call_tool("shell", {"command": "sleep 60"})
            self.assertFalse(container_exists(box))
        self.assertLess(time.monotonic() - start, 6 + 5)
        self.assert_clean(box)

    def test_container_stops_by_itself(self):
        """As if the host program was killed: nobody calls close()."""
        box = new_box(seconds=4)
        self.addCleanup(box.close)
        box.__enter__()
        self.assertTrue(container_exists(box))
        for _ in range(30):
            time.sleep(1)
            if not container_exists(box):
                return
        self.fail("the container is still there")

    def test_killing_the_helper(self):
        with new_box() as box:
            ok, _ = box.call_tool("shell", {"command": "kill -9 $PPID"})
            self.assertFalse(ok)
            self.assertTrue(box.call_tool("shell", {"command": "ls"})[0])

    def test_process_limit(self):
        with new_box() as box:
            text = self.shell(box, """import subprocess
made = 0
try:
    for _ in range(300): subprocess.Popen(["sleep","30"]); made += 1
except OSError: pass
print(made)""")
            self.assertLess(int(text), 128)
            self.assertTrue(box.call_tool("shell", {"command": "ls"})[0])

    def check_full(self, code):
        with new_box() as box:
            ok, text = box.call_tool("shell", python(code))
            self.assertFalse(ok, text)
            self.assertIn("sandbox was stopped", text)
            self.assertFalse(container_exists(box))
            # Later calls fail politely.
            self.assertFalse(box.call_tool("read_file", {"path": "x"})[0])
        self.assert_clean(box)
        return box

    def test_too_many_files(self):
        self.check_full('[open(f"f{i}","w").close() for i in range(1500)]')

    def test_too_many_bytes(self):
        self.check_full('[open(f"f{i}","wb").write(bytes(15000000)) for i in range(8)]')

    def test_very_deep_folders(self):
        start = time.monotonic()
        box = self.check_full("""import os
for _ in range(3000): os.mkdir("d"); os.chdir("d")
os.symlink("/opt/agentbox-eval","link")""")
        self.assertLess(time.monotonic() - start, 20)
        # Python cannot look this deep, so ask find.
        links = subprocess.run(["find", box.workspace, "-type", "l"],
                               capture_output=True, check=True)
        self.assertEqual(links.stdout, b"")

    def test_one_huge_file(self):
        with new_box() as box:
            _, text = box.call_tool("shell", python('open("f","wb").write(bytes(30000000))'))
            self.assertIn("File too large", text)
            self.assertLessEqual((box.workspace / "f").stat().st_size, 20_000_000)


if __name__ == "__main__":
    unittest.main()
