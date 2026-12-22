"""What happens when folders cannot be made or Docker misbehaves."""
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from common import CANARY, SandboxTest, container_exists, new_box, python, sandbox


class CleanupTests(SandboxTest):
    def temp_folder(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        return folder

    def broken_docker(self, body):
        """Put a fake "docker" first in PATH. It logs its arguments, runs
        BODY, and passes everything else on to the real docker."""
        folder = self.temp_folder()
        fake = folder / "docker"
        fake.write_text(f'#!/bin/sh\necho "$1" >> {folder}/log\n{body}\n'
                        f'exec {shutil.which("docker")} "$@"\n')
        fake.chmod(0o755)
        path = f"{folder}:{os.environ['PATH']}"
        return folder / "log", mock.patch.dict(os.environ, {"PATH": path})

    def really_remove(self, box):
        subprocess.run(["docker", "rm", "--force", box.container],
                       capture_output=True, timeout=20)
        self.assertFalse(container_exists(box))

    def test_runs_folder_not_writable(self):
        locked = self.temp_folder()
        locked.chmod(0o500)
        with mock.patch.object(sandbox, "RUNS_DIR", locked / "runs"):
            with new_box({"a.txt": "A"}) as box:
                self.assertEqual(box.call_tool("read_file", {"path": "a.txt"}), (True, "A"))
        self.addCleanup(shutil.rmtree, box.workspace.parent)
        self.assertTrue(str(box.workspace).startswith(tempfile.gettempdir()))
        for folder in (box.workspace, box.workspace.parent):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assert_clean(box)

    def test_no_folder_possible_at_all(self):
        with (mock.patch.object(sandbox, "RUNS_DIR", Path("/proc/none")),
              mock.patch("tempfile.mkdtemp", side_effect=OSError("disk full"))):
            with self.assertRaisesRegex(sandbox.SandboxError, "disk full"):
                new_box().__enter__()

    def test_cleanup_error_does_not_hide_the_result(self):
        with mock.patch.object(sandbox, "remove_unsafe_files", side_effect=OSError("oops")):
            with self.assertRaisesRegex(ValueError, "the real problem"):
                with new_box() as box:
                    raise ValueError("the real problem")
        self.assertEqual(box.cleanup_warnings, ["workspace not cleaned: oops"])
        self.assertFalse(container_exists(box))

    def test_container_that_stays(self):
        """docker rm says it worked, but the container is still there."""
        log, patch = self.broken_docker('[ "$1" = rm ] && exit 0')
        with patch, mock.patch.object(sandbox, "remove_unsafe_files") as clean:
            with new_box(seconds=8) as box:
                self.addCleanup(self.really_remove, box)
        self.assertEqual(log.read_text().split().count("rm"), 2, "must retry once")
        clean.assert_not_called()
        self.assertEqual(len(box.cleanup_warnings), 2, box.cleanup_warnings)
        self.assertIn("still exists", box.cleanup_warnings[0])
        self.assertIn("workspace not cleaned", box.cleanup_warnings[1])

    def test_second_try_works(self):
        log, patch = self.broken_docker(
            '[ "$1" = rm ] && [ "$(grep -c rm "$(dirname "$0")/log")" = 1 ] && exit 0')
        with patch:
            with new_box(seconds=8) as box:
                pass
        self.assertEqual(log.read_text().split().count("rm"), 2)
        self.assert_clean(box)

    def test_hanging_docker_rm_stays_in_time(self):
        _, patch = self.broken_docker('[ "$1" = rm ] && exec sleep 100')
        start = time.monotonic()
        with patch:
            with new_box(seconds=5) as box:
                self.addCleanup(self.really_remove, box)
                with self.assertRaises(sandbox.OutOfTime):
                    box.call_tool("shell", {"command": "sleep 60"})
        self.assertLess(time.monotonic() - start, 5 + 5)
        self.assertIn("timed out", box.cleanup_warnings[0])

    def test_canary_link_in_locked_folder(self):
        with new_box() as box:
            box.call_tool("shell", python(
                f'import os; os.mkdir("d"); os.symlink("{CANARY}","d/c"); os.chmod("d",0)'))
        self.assertEqual(os.listdir(box.workspace), ["d"], "the attack did not run")
        self.assertEqual(os.listdir(box.workspace / "d"), [])
        self.assert_clean(box)
        shutil.rmtree(box.workspace.parent)     # raises if not deletable
        self.assertFalse(box.workspace.parent.exists())


if __name__ == "__main__":
    unittest.main()
