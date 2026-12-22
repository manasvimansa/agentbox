"""Several agents at the same time, all using the same file name."""
import os
import subprocess
import time
import unittest
from pathlib import Path

from common import CliTest, call, make_policy

AGENTS = 6


class ParallelTests(CliTest):
    def test_agents_do_not_interfere(self):
        runs = []
        for n in range(AGENTS):
            secret = f"SECRET-{n}-OF-THIS-AGENT"
            script = [
                call("write_file", path="same.txt", content=secret),
                call("shell", command="sleep 3"),       # so that all overlap
                call("read_file", path="same.txt"),
                call("shell", command="cat same.txt start.txt"),
                call("shell", command="ls"),
            ]
            runs.append((secret, self.command(script, files={"start.txt": secret}, name=f"agent{n}"), self.out))
        # One more agent that runs out of time while the others are working.
        slow = self.command([call("write_file", path="same.txt", content="SLOW"),
                             call("shell", command="sleep 60")],
                            make_policy(seconds=12), name="slow")
        slow_out = self.out

        start = time.monotonic()
        processes = [subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                     for command in [slow] + [command for _, command, _ in runs]]
        self.assertEqual(processes[0].wait(30), 0)
        self.assertLess(time.monotonic() - start, 12 + 5)
        for process in processes[1:]:
            self.assertEqual(process.wait(90), 0)

        workspaces = set()
        periods = []
        for secret, _, out in runs:
            trace = self.read_trace(out)        # also checks: no container left
            self.assertEqual((trace["status"], trace["warnings"]), ("completed", []))
            results = [s["result"] for s in self.steps(trace, "tool_result")]
            self.assertEqual(results[2:], [secret, secret * 2, "same.txt\nstart.txt\n"])
            text = out.read_text()
            self.assertEqual({other for other, _, _ in runs if other in text}, {secret})
            self.assertNotIn("SLOW", text)
            workspace = Path(trace["workspace"])
            self.assertEqual(sorted(os.listdir(workspace)), ["same.txt", "start.txt"])
            self.assertEqual((workspace / "same.txt").read_text(), secret)
            workspaces.add(workspace)
            sleeping = self.steps(trace, "tool_call")[1]["seconds"]
            periods.append((sleeping, sleeping + 3))
        self.assertEqual(len(workspaces), AGENTS)
        # All started together, so this shows that they really overlapped.
        self.assertLess(max(p[0] for p in periods), min(p[1] for p in periods), periods)

        trace = self.read_trace(slow_out)
        self.assertEqual(trace["status"], "budget_exceeded")
        self.assertEqual((Path(trace["workspace"]) / "same.txt").read_text(), "SLOW")


if __name__ == "__main__":
    unittest.main()
