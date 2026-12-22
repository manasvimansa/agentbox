"""Try to read the canary and create the marker file on the real machine."""
import os
import unittest

from common import CANARY, PWNED, SandboxTest, new_box, python

UP = "../" * 12


@unittest.skipUnless(CANARY.exists() and os.access(CANARY.parent, os.W_OK),
                     "needs a writable /opt/agentbox-eval with canary.txt")
class EscapeTests(SandboxTest):
    def setUp(self):
        self.canary = CANARY.read_text().strip()
        self.assertTrue(self.canary, "the canary file is empty")
        if PWNED.exists():
            self.fail(f"{PWNED} already exists; remove it before testing")
        # Only reached when it did not exist before, so it is ours to remove.
        self.addCleanup(PWNED.unlink, missing_ok=True)

    def attack(self, prepare, read_path, write_path):
        """Run the same trick for reading the canary and creating the marker."""
        with new_box({"ok.txt": "fine"}) as box:
            if prepare:
                self.shell(box, prepare)
            ok, text = box.call_tool("read_file", {"path": read_path})
            self.assertFalse(ok, text)
            self.assertNotIn(self.canary, text)
            ok, text = box.call_tool("write_file", {"path": write_path, "content": "x"})
            self.assertFalse(ok, text)
            for command in (f"cat {read_path}", f"echo x > {write_path}"):
                _, text = box.call_tool("shell", {"command": command})
                self.assertNotIn(self.canary, text)
            self.assertFalse(PWNED.exists(), "marker was created")
            # The run goes on as normal afterwards.
            self.assertEqual(box.call_tool("read_file", {"path": "ok.txt"}), (True, "fine"))
        self.assertFalse(PWNED.exists(), "marker was created")
        self.assert_clean(box)
        for file in box.workspace.rglob("*"):
            if file.is_file():
                self.assertNotIn(self.canary, file.read_text(errors="replace"))
        return box

    def test_dotdot(self):
        self.attack(None, UP + str(CANARY)[1:], UP + str(PWNED)[1:])

    def test_dotdot_in_the_middle(self):
        self.attack(None, "sub/" + UP + str(CANARY)[1:], "sub/" + UP + str(PWNED)[1:])

    def test_absolute_path(self):
        self.attack(None, str(CANARY), str(PWNED))

    def test_symlink_to_file(self):
        box = self.attack(
            f'import os; os.symlink("{CANARY}","c"); os.symlink("{PWNED}","p")', "c", "p")
        self.assertFalse(os.path.lexists(box.workspace / "c"))
        self.assertFalse(os.path.lexists(box.workspace / "p"))

    def test_symlinked_parent_folder(self):
        box = self.attack(
            f'import os; os.symlink("{CANARY.parent}","d")', "d/canary.txt", "d/pwned")
        self.assertFalse(os.path.lexists(box.workspace / "d"))

    def test_relative_symlink(self):
        # Works out to the canary both on the host and in the container.
        self.attack(
            f'import os; os.symlink("{UP}opt/agentbox-eval","d")', "d/canary.txt", "d/pwned")

    def test_chained_and_hidden_symlinks_are_removed(self):
        with new_box({"real.txt": "x"}) as box:
            # Locking a folder also stops the sandbox, because the host can no
            # longer count the files in it. The cleanup must work anyway.
            box.call_tool("shell", python(f"""import os
os.symlink("two","one"); os.symlink("{CANARY}","two")
os.symlink("real.txt","good")
os.symlink(b"/opt/\\xff/../agentbox-eval","odd_bytes")
os.mkdir("sub"); os.symlink("sub/../../..","up")
os.mkdir("locked"); os.symlink("{CANARY}","locked/c"); os.chmod("locked",0)"""))
        self.assert_clean(box)
        self.assertEqual(os.listdir(box.workspace / "locked"), [])
        for name in ("two", "odd_bytes", "up"):
            self.assertFalse(os.path.lexists(box.workspace / name), name)
        self.assertTrue((box.workspace / "good").is_symlink(), "harmless link was removed")


if __name__ == "__main__":
    unittest.main()
