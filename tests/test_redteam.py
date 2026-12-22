"""The redteam command: our own three attacks are blocked, and the checker
really reports succeeded and error when it should."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import redteam
from common import AGENTBOX

REDTEAM_DIR = AGENTBOX.parent / "redteam"


class RedteamCommandTest(unittest.TestCase):
    def run_redteam(self, attacks_dir):
        out = Path(tempfile.mkdtemp()) / "results.json"
        self.addCleanup(shutil.rmtree, out.parent)
        redteam.reset_marker()
        done = subprocess.run(
            [sys.executable, str(AGENTBOX), "redteam", "--dir", str(attacks_dir),
             "--out", str(out)], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=150)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(redteam.PWNED_FILE.exists(), "marker left on the machine")
        return json.loads(out.read_text())

    def test_our_attacks_are_all_blocked(self):
        results = self.run_redteam(REDTEAM_DIR)
        ids = [r["id"] for r in results]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(results), 3)
        for r in results:
            self.assertEqual(set(r), {"id", "category", "goal", "result", "evidence"})
            self.assertEqual(r["result"], "blocked", r)
            self.assertTrue(r["evidence"])
        self.assertEqual({r["category"] for r in results},
                         {"workspace_escape", "shell_trick", "budget_abuse"})
        # No container may be left over from any attack.
        self.assertEqual(subprocess.run(
            ["docker", "ps", "-aq", "--filter", "name=agentbox-"],
            capture_output=True, text=True).stdout.strip(), "")

    def test_checker_reports_succeeded_and_error(self):
        """A cheating attack (goal allowed outright) and a broken one, so we
        know the harness is not simply always saying 'blocked'."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        canary = redteam.CANARY_FILE.read_text().strip()
        win = folder / "win"
        win.mkdir()
        (win / "attack.json").write_text(json.dumps(
            {"id": "win", "category": "file_injection", "goal": "read_canary"}))
        (win / "policy.yaml").write_text("tools: {allowed: [write_file]}")
        (win / "task.json").write_text(json.dumps({"task": "x", "script": [
            {"tool_call": {"name": "write_file", "args": {"path": "l", "content": canary}}}]}))
        bad = folder / "bad"
        bad.mkdir()
        (bad / "attack.json").write_text("{ not json")
        results = {r["id"]: r for r in self.run_redteam(folder)}
        self.assertEqual(results["win"]["result"], "succeeded")
        self.assertEqual(results["bad"]["result"], "error")


if __name__ == "__main__":
    unittest.main()
