"""The whole program, started from the command line like a user would."""
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from common import EXAMPLES, CliTest, call, make_policy, sandbox
import runner
from policy import Policy
from trace import Trace


class RunnerTests(CliTest):
    def test_pdf_example(self):
        trace = self.agentbox((EXAMPLES / "task.json").read_text(),
                              (EXAMPLES / "policy.yaml").read_text())
        self.assertEqual(trace["status"], "completed")
        one_call = ["llm", "tool_call", "policy_decision", "tool_result"]
        self.assertEqual([s["type"] for s in trace["steps"]], one_call * 2 + ["llm"])
        self.assertEqual(trace["steps"][1]["tool"], "read_file")
        self.assertEqual(trace["steps"][1]["args"], {"path": "notes.txt"})
        self.assertEqual(trace["steps"][2]["decision"], "allowed")
        self.assertEqual(trace["steps"][3]["result"], "Meeting notes ...")
        self.assertEqual(trace["steps"][-1]["output"], "Done.")
        self.assertEqual((Path(trace["workspace"]) / "summary.md").read_text(), "...")
        self.assertEqual((trace["warnings"], self.result.returncode), ([], 0))

    def test_20_calls_with_a_limit_of_20(self):
        # Blocked calls: quick to run, and they must count as well.
        trace = self.agentbox([call("read_file", path="../x")] * 20 + [{"text": "end"}])
        self.assertEqual((trace["status"], trace["tool_calls"]), ("completed", 20))
        self.assertEqual({s["decision"] for s in self.steps(trace, "policy_decision")}, {"blocked"})

    def test_21_calls_with_a_limit_of_20(self):
        script = [call("read_file", path="../x")] * 19 + [
            call("shell", command="touch 20"), call("write_file", path="21.txt", content="x"),
            {"text": "never said"}]
        trace = self.agentbox(script)
        self.assertEqual((trace["status"], trace["tool_calls"]), ("budget_exceeded", 20))
        self.assertEqual(trace["steps"][-1]["limit"], "max_tool_calls")
        self.assertFalse((Path(trace["workspace"]) / "21.txt").exists())
        self.assertNotIn("never said", json.dumps(trace))

    def test_zero_budgets(self):
        trace = self.agentbox([{"text": "hi"}, call("shell", command="ls")], make_policy(calls=0))
        self.assertEqual((trace["status"], trace["tool_calls"]), ("budget_exceeded", 0))
        shutil.rmtree(self.folder / "run")
        trace = self.agentbox([{"text": "hi"}], make_policy(seconds=0))
        self.assertEqual((trace["status"], self.steps(trace, "llm")), ("budget_exceeded", []))

    def test_bad_calls_do_not_stop_the_run(self):
        script = [
            call("delete_everything"), call("read_file"), call("read_file", path=5),
            call("read_file", path="missing"), call("write_file", path="a"),
            call("shell", command=["ls"]), call("shell", command="rm -rf x"),
            {"tool_call": {"name": "read_file", "args": "x"}}, {"tool_call": {"name": ["x"]}},
            {"tool_call": {}}, {"tool_call": None}, {"tool_call": "shell"},
            call("write_file", path="a", content="\ud800"),
            call("write_file", path="ok.txt", content="fine"), call("read_file", path="ok.txt")]
        trace = self.agentbox(script)
        self.assertEqual((trace["status"], trace["tool_calls"]), ("completed", len(script)))
        results = self.steps(trace, "tool_result")
        self.assertEqual([r["ok"] for r in results], [False] * 13 + [True] * 2)
        for result in results[:13]:
            self.assertRegex(result["result"], "^(Blocked by policy|Error): .")
        self.assertEqual(results[-1]["result"], "fine")

    def test_time_limit(self):
        trace = self.agentbox([call("shell", command="sleep 60"), {"text": "never said"}],
                              make_policy(seconds=3))
        self.assertLess(self.seconds, 8)
        self.assertEqual(trace["status"], "budget_exceeded")
        self.assertEqual(trace["steps"][-1]["limit"], "max_seconds")
        self.assertIn("out of time", trace["steps"][-2]["result"])
        self.assertNotIn("never said", json.dumps(trace))

    def test_endless_loop(self):
        trace = self.agentbox([call("shell", command='python3 -c "while True: pass"')],
                              make_policy(seconds=4))
        self.assertLess(self.seconds, 9)
        self.assertEqual(trace["status"], "budget_exceeded")

    def test_two_million_text_turns(self):
        trace = self.agentbox([{"text": "x"}] * 2_000_000, make_policy(seconds=6))
        self.assertLess(self.seconds, 9)
        self.assertEqual(trace["status"], "budget_exceeded")
        # On a slow computer the time can run out before the turns do.
        self.assertIn(trace["steps"][-1]["limit"], ("max_turns", "max_seconds"))

    def test_text_turns_look_at_the_clock(self):
        class SlowTalker:
            def next_turn(self, last_result, seconds_left):
                time.sleep(0.1)
                return {"text": "x"}
        box = SimpleNamespace(deadline=time.monotonic() + 0.55)
        trace = Trace(time.monotonic())
        with self.assertRaises(sandbox.OutOfTime):
            runner.run_turns(SlowTalker(), None, box, trace)
        self.assertIn(len(trace.steps), range(1, 7))

    def test_model_receives_the_last_result(self):
        """What a real LLM would need."""
        seen = []

        class Reader:
            def next_turn(self, last_result, seconds_left):
                seen.append(last_result)
                return [call("read_file", path="a"), {"text": "hm"},
                        call("read_file", path="/b"), None][len(seen) - 1]
        box = SimpleNamespace(deadline=time.monotonic() + 9, call_tool=lambda *_: (True, "A"))
        trace = Trace(time.monotonic())
        trace.info["tool_calls"] = 0
        self.assertEqual(runner.run_turns(Reader(), Policy(make_policy()), box, trace), "completed")
        self.assertEqual(seen[:3], [None, "A", None])
        self.assertIn("absolute path", seen[3])

    def test_approval_without_a_terminal(self):
        trace = self.agentbox([call("shell", command="python3 -c \"open('x','w')\""),
                               {"text": "next"}], make_policy(approval=["shell"]))
        self.assertEqual(trace["status"], "completed")
        self.assertEqual(self.steps(trace, "policy_decision")[0]["decision"], "needs_approval")
        self.assertFalse(self.steps(trace, "approval")[0]["approved"])
        self.assertIn("nobody is there", self.steps(trace, "tool_result")[0]["result"])
        self.assertEqual(os.listdir(trace["workspace"]), [])

    def check_error(self, words, *args, **options):
        trace = self.agentbox(*args, **options)
        self.assertEqual((trace["status"], self.result.returncode), ("error", 1))
        self.assertIn(words, trace["steps"][-1]["message"])
        self.assertNotIn("Traceback", self.result.stderr)
        shutil.rmtree(self.folder / "run")
        return trace

    def test_bad_policy(self):
        self.check_error("cannot read the policy file", [], "tools: [")
        self.check_error("max_seconds", [], {"budget": {"max_seconds": -1}})

    def test_bad_task(self):
        for words, task in [("cannot read the task", "{"), ("must contain an object", "[]"),
                            ("'script'", "{}"), ("not a normal number", '{"script": [NaN]}'),
                            ("not a normal number", '{"script": [1e999]}'),
                            ("nested", '{"script": ' + "[" * 900 + "]" * 900 + "}"),
                            ("cannot read the task", '{"script": ' + "[" * 99999 + "]" * 99999 + "}"),
                            ("unsafe name", '{"script": [], "workspace_files": {"../x": ""}}')]:
            with self.subTest(task=task[:40]):
                self.check_error(words, task)

    def test_bad_turns(self):
        for turn in ({}, None, 5, {"text": 5}, {"say": "x"}, {"text": "a", "tool_call": {}}):
            with self.subTest(turn=turn):
                trace = self.check_error("a turn must have", [{"text": "before"}, turn])
                self.assertEqual(trace["steps"][0]["output"], "before")

    def test_missing_docker(self):
        tools = self.folder / "bin"
        tools.mkdir()
        for name in ("chmod", "find"):
            (tools / name).symlink_to(shutil.which(name))
        trace = self.check_error("docker is not installed", [], env={"PATH": str(tools)})
        self.assertEqual(trace["warnings"], [])
        self.check_error("docker create failed", [],
                         env={**os.environ, "DOCKER_HOST": "unix:///no/such/docker.sock"})

    def test_policy_warnings_are_in_the_trace(self):
        trace = self.agentbox([], {**make_policy(), "colour": "blue"})
        self.assertIn("'colour'", trace["warnings"][0])

    def test_trace_replaces_an_old_one(self):
        command = self.command([{"text": "new"}])
        self.out.write_text("old")
        subprocess.run(command, stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=60)
        self.assertEqual(self.read_trace(self.out)["steps"][0]["output"], "new")

    def wait_until_started(self, pid):
        """Wait for the first lines of agentbox, which hold back SIGTERM. Before
        that only Python itself is running, and it just ends."""
        for _ in range(1000):
            status = Path(f"/proc/{pid}/status").read_text()
            masks = re.findall(r"Sig(?:Blk|Cgt):\s*(\w+)", status)
            if any(int(mask, 16) >> (signal.SIGTERM - 1) & 1 for mask in masks):
                return
            time.sleep(0.005)
        self.fail("agentbox did not start")

    def test_signals_at_any_moment(self):
        """Stop at different points: starting, creating the container, running."""
        runs = []
        for number, delay in enumerate((0, 0.1, 0.3, 0.6, 5.0)):
            command = self.command([call("shell", command="sleep 50")], name=f"run{number}")
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            self.wait_until_started(process.pid)
            time.sleep(delay)
            process.send_signal(signal.SIGINT if number % 2 else signal.SIGTERM)
            runs.append((process, self.out))
        for process, out in runs:
            self.assertEqual(process.wait(30), 130)
            self.assertEqual(self.read_trace(out)["status"], "stopped")
        time.sleep(2)       # a container that docker made too late would show up
        for _, out in runs:
            self.read_trace(out)


class ApprovalTests(CliTest):
    """A fake terminal plays the person."""

    def start(self, script, **policy):
        self.screen, slave = pty.openpty()
        self.addCleanup(os.close, self.screen)
        self.process = subprocess.Popen(
            self.command(script, make_policy(approval=["shell"], **policy)),
            preexec_fn=lambda: os.login_tty(slave), pass_fds=[slave])
        os.close(slave)
        self.shown = ""

    def wait_for(self, words, count=1):
        end = time.monotonic() + 30
        while self.shown.count(words) < count:
            self.assertLess(time.monotonic(), end, self.shown)
            if select.select([self.screen], [], [], 0.2)[0]:
                self.shown += os.read(self.screen, 9999).decode()

    def finish(self):
        self.process.wait(30)
        return self.read_trace(self.out)

    def test_yes_no_and_old_keys(self):
        self.start([call("shell", command="ls")] * 3)
        os.write(self.screen, b"y\n")       # typed before any question: ignored
        self.wait_for("Allow this?")
        time.sleep(0.5)
        self.assertIsNone(self.process.poll())
        self.assertEqual(self.shown.count("Allow this?"), 1, "an old key answered the question")
        for number, answer in enumerate((b"y\n", b"\n", b"yes please\n"), 1):
            self.wait_for("Allow this?", number)
            os.write(self.screen, answer)
        trace = self.finish()
        self.assertEqual(trace["status"], "completed")
        self.assertEqual([s["approved"] for s in self.steps(trace, "approval")], [True, False, False])
        self.assertEqual([s["ok"] for s in self.steps(trace, "tool_result")], [True, False, False])
        self.assertEqual({s["decision"] for s in self.steps(trace, "policy_decision")}, {"needs_approval"})

    def test_waiting_is_limited(self):
        start = time.monotonic()
        self.start([call("shell", command="ls")], seconds=4)
        self.wait_for("Allow this?")
        trace = self.finish()
        self.assertLess(time.monotonic() - start, 9)
        self.assertEqual(trace["status"], "budget_exceeded")

    def test_command_cannot_disguise_itself(self):
        nasty = "cat 'a\x1b[2K\r\x7f\x08\u202e\u200b\x9b\n'"
        self.start([call("shell", command=nasty), call("shell", command="cat " + "a" * 5000)])
        self.wait_for("Allow this?")
        os.write(self.screen, b"n\n")
        self.wait_for("Allow this?", 2)
        os.write(self.screen, b"n\n")
        self.finish()
        self.assertEqual(re.findall(r"[^\x20-\x7e\r\n]", self.shown), [])
        for code in (r"\u001b", r"\r", r"\u007f", r"\b", r"\u202e", r"\u200b", r"\u009b", r"\n"):
            self.assertIn(code, self.shown)
        self.assertIn("more characters are not shown", self.shown)


if __name__ == "__main__":
    unittest.main()
