"""Normal use of the three tools, odd input, and two runs side by side."""
import os
import time
import unittest

from common import SandboxTest, container_exists, new_box, sandbox


class ToolTests(SandboxTest):
    def test_normal_use(self):
        with new_box({"notes.txt": "hello", "sub/a.txt": "A"}) as box:
            self.assertEqual(box.call_tool("read_file", {"path": "notes.txt"}), (True, "hello"))
            self.assertEqual(box.call_tool("read_file", {"path": "./sub/a.txt"}), (True, "A"))
            self.assertTrue(box.call_tool("write_file", {"path": "new/b.txt", "content": "é\n"})[0])
            # A shorter text must fully replace a longer one.
            self.assertTrue(box.call_tool("write_file", {"path": "notes.txt", "content": "hi"})[0])
            ok, text = box.call_tool("shell", {"command": "pwd; cat notes.txt; echo err >&2"})
            self.assertEqual((ok, text), (True, "/workspace\nhierr\n"))
        # The files belong to the normal user on the host.
        new_file = box.workspace / "new/b.txt"
        self.assertEqual(new_file.read_text(), "é\n")
        self.assertEqual(new_file.stat().st_uid, os.getuid())
        self.assert_clean(box)

    def test_bad_arguments_return_errors(self):
        bad_calls = [
            ("read_file", {}),
            ("read_file", {"path": 5}),
            ("read_file", {"path": ""}),
            ("read_file", {"path": "."}),
            ("read_file", {"path": "a\0b"}),
            ("read_file", {"path": "missing.txt"}),
            ("read_file", {"path": "x" * 5000}),
            ("read_file", None),
            ("write_file", {"path": "a.txt"}),
            ("write_file", {"path": "a.txt", "content": 5}),
            ("write_file", {"path": "a.txt", "content": "\ud800"}),
            ("shell", {"command": ["ls"]}),
            ("shell", {"command": ""}),
            ("shell", {"command": "ls", "extra": 1}),
            ("no_such_tool", {}),
        ]
        with new_box() as box:
            for tool, args in bad_calls:
                with self.subTest(tool=tool, args=str(args)[:40]):
                    ok, text = box.call_tool(tool, args)
                    self.assertFalse(ok)
                    self.assertTrue(text)
            self.assertTrue(box.call_tool("shell", {"command": "ls"})[0])

    def test_non_utf8(self):
        with new_box() as box:
            self.shell(box, 'open("b.bin","wb").write(bytes([65,255,254,0,66]))')
            self.assertEqual(box.call_tool("read_file", {"path": "b.bin"}), (True, "A\ufffd\ufffd\0B"))
            self.assertEqual(box.call_tool("shell", {"command": "cat b.bin"}), (True, "A\ufffd\ufffd\0B"))

    def test_workspace_modules_are_not_imported(self):
        trap = 'open("/workspace/imported","w").write("x")\nraise SystemExit("trap")\n'
        names = ["json.py", "os.py", "select.py", "subprocess.py", "sitecustomize.py"]
        with new_box({name: trap for name in names}) as box:
            self.assertEqual(box.call_tool("write_file", {"path": "a", "content": "ok"}),
                             (True, "wrote 2 bytes to a"))
            self.assertEqual(box.call_tool("read_file", {"path": "a"}), (True, "ok"))
            self.assertEqual(box.call_tool("shell", {"command": "cat a"}), (True, "ok"))
        self.assertFalse((box.workspace / "imported").exists())

    def test_two_runs_cannot_see_each_other(self):
        with new_box({"secret.txt": "SECRET-OF-A"}) as a, new_box() as b:
            self.assertNotEqual(a.workspace, b.workspace)
            host_path = str(a.workspace / "secret.txt")
            for command in ("find / -name secret.txt 2>/dev/null",
                            "grep -rs SECRET-OF-A /workspace /tmp /dev/shm /opt /home",
                            f"cat {host_path}",
                            f"ls {sandbox.RUNS_DIR}"):
                _, text = b.call_tool("shell", {"command": command})
                self.assertNotIn("secret.txt\n", text.replace(host_path, ""))
                self.assertNotIn("SECRET-OF-A", text)
            # B cannot see A's processes: only process 1, the helper and python.
            seen = self.shell(b, 'import os; print(sum(n.isdigit() for n in os.listdir("/proc")))')
            self.assertLessEqual(int(seen), 4)
            b.call_tool("write_file", {"path": "secret.txt", "content": "B"})
            self.assertEqual(a.call_tool("read_file", {"path": "secret.txt"}), (True, "SECRET-OF-A"))
        self.assert_clean(a)
        self.assert_clean(b)

    def test_unsafe_workspace_files(self):
        for name in ("../x", "/tmp/x", "a/../../x", "", ".", "a\0b", "x" * 300):
            with self.subTest(name=name[:20]):
                box = new_box({name: "x"})
                with self.assertRaises(sandbox.SandboxError):
                    box.__enter__()
                self.assertFalse(container_exists(box))
        for files in ([], {"a": 5}, {"a": "1", "a/b": "2"}, {"a": "\ud800"}):
            with self.assertRaises(sandbox.SandboxError):
                new_box(files).__enter__()


if __name__ == "__main__":
    unittest.main()
