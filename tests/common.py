"""Things shared by the test files."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sandbox  # noqa: E402

AGENTBOX = Path(__file__).resolve().parent.parent / "agentbox"
EXAMPLES = AGENTBOX.parent / "examples"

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
    return sandbox.container_exists(box.container, 20)


class SandboxTest(unittest.TestCase):
    def shell(self, box, code):
        """Run Python code in the box; the call itself must work."""
        ok, text = box.call_tool("shell", python(code))
        self.assertTrue(ok, text)
        return text

    def assert_clean(self, box):
        """After a run: no container, and only plain files and folders or
        symlinks that stay inside."""
        self.assertEqual(box.cleanup_warnings, [])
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


def call(name, **args):
    return {"tool_call": {"name": name, "args": args}}


def make_policy(calls=20, seconds=60, commands=("ls", "cat", "python3", "sleep"), approval=()):
    return {"tools": {"allowed": ["read_file", "write_file", "shell"],
                      "shell": {"allowed_commands": list(commands)},
                      "require_approval": list(approval)},
            "budget": {"max_tool_calls": calls, "max_seconds": seconds}}


class CliTest(unittest.TestCase):
    """Runs the real ./agentbox command and reads the trace it wrote."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)

    def command(self, script, policy=None, files=None, name="run"):
        """Write the input files. JSON is also valid YAML."""
        folder = self.folder / name
        folder.mkdir()
        task = script if isinstance(script, (str, dict)) else {
            "task": "test", "workspace_files": files or {}, "script": script}
        policy = make_policy() if policy is None else policy
        for file, data in (("task.json", task), ("policy.yaml", policy)):
            (folder / file).write_text(data if isinstance(data, str) else json.dumps(data))
        self.out = folder / "trace.json"
        return [str(AGENTBOX), "run", "--task", str(folder / "task.json"),
                "--policy", str(folder / "policy.yaml"), "--out", str(self.out)]

    def agentbox(self, script, policy=None, files=None, **options):
        """Run without a terminal. Returns the checked trace."""
        start = time.monotonic()
        self.result = subprocess.run(
            self.command(script, policy, files), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=100, **options)
        self.seconds = time.monotonic() - start
        return self.read_trace(self.out)

    def read_trace(self, path):
        """Load a trace and check everything that is true for every trace."""
        def refuse(text):
            self.fail(f"{text} is not valid JSON")
        trace = json.loads(path.read_text(), parse_constant=refuse)
        self.assertEqual(list(trace)[:2], ["status", "steps"])
        self.assertIn(trace["status"], ("completed", "budget_exceeded", "stopped", "error"))
        self.assertEqual([s["step"] for s in trace["steps"]], list(range(1, len(trace["steps"]) + 1)))
        fields = {"llm": ["output"], "tool_call": ["tool", "args"],
                  "policy_decision": ["decision", "reason"], "tool_result": ["result"]}
        for step in trace["steps"]:
            for field in fields.get(step["type"], []):
                self.assertIn(field, step)
            if step["type"] in ("llm", "tool_result"):
                self.assertIsInstance(step.get("output", step.get("result")), str)
            if step["type"] == "policy_decision":
                self.assertIn(step["decision"], ("allowed", "blocked", "needs_approval"))
        for field in ("workspace", "tool_calls", "duration_seconds", "warnings"):
            self.assertIn(field, trace)
        self.assertEqual(trace["tool_calls"], len(self.steps(trace, "tool_call")))
        self.assertEqual([p.name for p in path.parent.glob(".*")], [], "temporary file left")
        if trace["run_id"]:
            self.assertFalse(sandbox.container_exists("agentbox-" + trace["run_id"], 20),
                             "container left behind")
        return trace

    def steps(self, trace, kind):
        return [step for step in trace["steps"] if step["type"] == kind]
