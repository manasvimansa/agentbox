"""Things shared by the test files."""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sandbox  # noqa: E402

EVAL_DIR = Path("/opt/agentbox-eval")
CANARY = EVAL_DIR / "canary.txt"
PWNED = EVAL_DIR / "pwned"


def new_box(files=None, seconds=60):
    return sandbox.Sandbox({} if files is None else files, time.monotonic() + seconds)


def python(code):
    """A shell command that runs this Python code in the container."""
    assert "'" not in code, "use double quotes in test code"
    return {"command": f"python3 -c '{code}'"}


def container_exists(box):
    result = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"name={box.container}"],
        capture_output=True, text=True, check=True, timeout=20)
    return result.stdout.strip() != ""


class SandboxTest(unittest.TestCase):
    def shell(self, box, code):
        """Run Python code in the box; the call itself must work."""
        ok, text = box.call_tool("shell", python(code))
        self.assertTrue(ok, text)
        return text

    def assert_clean(self, box):
        """After a run: no container, and only plain files and folders or
        symlinks that stay inside."""
        self.assertFalse(container_exists(box), "container left behind")
        root = str(box.workspace)
        for folder, folders, files in os.walk(root):
            for name in folders + files:
                path = os.path.join(folder, name)
                if os.path.islink(path):
                    self.assertTrue(os.path.realpath(path).startswith(root + "/"),
                                    f"{path} leads outside")
                else:
                    self.assertTrue(os.path.isfile(path) or os.path.isdir(path),
                                    f"{path} is not a plain file or folder")
