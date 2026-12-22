"""Runs one agent on one task: the main loop.

model -> budget -> policy -> (approval) -> sandbox -> trace, and around again.
"""
import json
import math
import os
import select
import signal
import sys
import termios
import time

from model import ScriptedModel
from policy import load_policy
from sandbox import OutOfTime, Sandbox
from trace import Trace

MAX_TURNS = 10_000      # keeps the trace small enough to write in time
MAX_TASK_BYTES = 50_000_000
MAX_DEPTH = 50          # of lists and objects inside each other in task.json
MAX_SHOWN = 2000        # characters of a tool call in the approval question


class RunError(Exception):
    """The task is wrong, so the run ends with status "error"."""


def run(task_path, policy_path, out_path, start):
    """Do a whole run and write its trace. Returns the status.

    start is the time.monotonic() value at which the run began.
    """
    trace = Trace(start)
    trace.info = {"task": None, "run_id": None, "workspace": None, "tool_calls": 0}
    box = None
    try:
        stop_on_signals()
        policy = load_policy(policy_path)
        trace.warnings += policy.warnings
        task = load_task(task_path)
        trace.info["task"] = task["task"]
        box = Sandbox(task["workspace_files"], start + policy.max_seconds)
        trace.info["run_id"] = box.run_id
        with box:
            try:
                status = run_turns(ScriptedModel(task["script"]), policy, box, trace)
            finally:
                ignore_signals()    # from here on, do not disturb the cleanup
    except OutOfTime:
        trace.add("budget", limit="max_seconds",
                  reason=f"the run used its {policy.max_seconds} seconds")
        status = "budget_exceeded"
    except KeyboardInterrupt:
        trace.add("stopped", reason="interrupted by a person or the system")
        status = "stopped"
    except Exception as error:
        trace.add("error", message=f"{type(error).__name__}: {error}")
        status = "error"
    ignore_signals()
    if box is not None:
        trace.info["workspace"] = str(box.workspace) if box.workspace else None
        trace.warnings += box.cleanup_warnings
    trace.save(out_path, status)
    return status


def run_turns(model, policy, box, trace):
    """The main loop. Returns the status when the agent is finished."""
    last_result = None
    for _ in range(MAX_TURNS):
        seconds_left = box.deadline - time.monotonic()
        if seconds_left <= 0:
            raise OutOfTime()
        turn = model.next_turn(last_result, seconds_left)
        last_result = None
        if turn is None:
            return "completed"
        kind = turn_kind(turn)
        if kind == "text":
            trace.add("llm", output=turn["text"])
            continue

        trace.add("llm", output=json.dumps(turn))
        if trace.info["tool_calls"] >= policy.max_tool_calls:
            trace.add("budget", limit="max_tool_calls", reason=(
                f"the model asked for another tool call after using all "
                f"{policy.max_tool_calls}; it was not executed"))
            return "budget_exceeded"
        trace.info["tool_calls"] += 1
        last_result = do_tool_call(turn["tool_call"], policy, box, trace)
    trace.add("budget", limit="max_turns",
              reason=f"the run used all {MAX_TURNS} turns that AgentBox allows")
    return "budget_exceeded"


def turn_kind(turn):
    if isinstance(turn, dict) and len(turn.keys() & {"text", "tool_call"}) == 1:
        if "tool_call" in turn:
            return "tool_call"
        if isinstance(turn["text"], str):
            return "text"
    raise RunError("a turn must have either a 'text' or a 'tool_call', "
                   f"but this one is {repr(turn)[:200]}")


def do_tool_call(call, policy, box, trace):
    """Check one tool call, run it if that is allowed, and return its result."""
    if not isinstance(call, dict):
        call = {}               # has no name, so the policy blocks it
    tool, args = call.get("name"), call.get("args", {})
    trace.add("tool_call", tool=tool, args=args)

    decision, reason = policy.check(tool, args)
    trace.add("policy_decision", decision=decision, reason=reason)

    ok = False
    if decision == "allowed":
        run_it = True
    elif decision == "needs_approval":
        run_it, why = ask_approval(tool, args, box.deadline)
        trace.add("approval", approved=run_it, reason=why)
        result = f"Not executed: {reason}, and {why}"
    else:
        run_it = False
        result = f"Blocked by policy: {reason}"

    if run_it:
        try:
            ok, result = box.call_tool(tool, args)
        except OutOfTime:
            trace.add("tool_result", ok=False,
                      result="Stopped: the run ran out of time during this call")
            raise
        if not ok:
            result = f"Error: {result}"
    trace.add("tool_result", ok=ok, result=result)
    return result


# ---------- approval ----------

def ask_approval(tool, args, deadline):
    """Ask the person at the terminal. Returns (approved, why)."""
    if not somebody_there():
        return False, "nobody is there to approve it"
    # json.dumps turns control characters and every non-English letter into
    # visible codes like \u001b. So a command cannot erase or rewrite part of
    # the question on the screen. It misses only one character: "delete".
    shown = json.dumps({"tool": tool, "args": args}).replace("\x7f", "\\u007f")
    if len(shown) > MAX_SHOWN:
        shown = (shown[:MAX_SHOWN] + f"\nWARNING: {len(shown) - MAX_SHOWN} more "
                 "characters are not shown. Say no if you are not sure.")
    seconds = int(deadline - time.monotonic())
    # Forget keys that were pressed before the question was on the screen.
    termios.tcflush(0, termios.TCIFLUSH)
    print(f"\nThe agent wants to run:\n{shown}\nAllow this? [y/N] ({seconds} s left) ",
          end="", file=sys.stderr, flush=True)

    ready = select.select([0], [], [], max(deadline - time.monotonic(), 0))[0]
    if not ready:
        print(file=sys.stderr)
        raise OutOfTime()
    answer = os.read(0, 1000).decode(errors="replace").strip().lower()
    if answer in ("y", "yes"):
        return True, "a person approved it"
    return False, "a person refused it"


def somebody_there():
    """True if stdin is a terminal and we are in its foreground."""
    try:
        return os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp()
    except OSError:
        return False


# ---------- task file ----------

def load_task(path):
    """Read task.json and check its outer shape."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_TASK_BYTES + 1)
        if len(data) > MAX_TASK_BYTES:
            raise ValueError(f"it is larger than {MAX_TASK_BYTES} bytes")
        task = json.loads(data, parse_float=finite, parse_constant=finite)
    except (OSError, ValueError, RecursionError) as error:
        raise RunError(f"cannot read the task file: {error}")
    if not isinstance(task, dict):
        raise RunError("the task file must contain an object")
    if not isinstance(task.get("script"), list):
        raise RunError("the task needs a 'script' list")
    if not isinstance(task.setdefault("task", ""), str):
        raise RunError("'task' must be text")
    task.setdefault("workspace_files", {})      # checked by the sandbox
    check_depth(task)
    return task


def finite(text):
    """Refuse NaN and infinity: they would make trace.json invalid JSON."""
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"{text} is not a normal number")
    return number


def check_depth(value):
    """Refuse extreme nesting, which would break writing the trace."""
    level = [value]
    for _ in range(MAX_DEPTH):
        inner = []
        for item in level:
            if isinstance(item, dict):
                inner += item.values()
            elif isinstance(item, list):
                inner += item
        level = inner
        if not level:
            return
    raise RunError(f"the task is nested more than {MAX_DEPTH} levels deep")


# ---------- signals ----------

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def stop_on_signals():
    """Ctrl-C, "kill" and a closed terminal all end the run in the same way."""
    def stop(*_):
        ignore_signals()        # once is enough
        raise KeyboardInterrupt()
    for number in SIGNALS:
        signal.signal(number, stop)
    # ./agentbox held the signals back while it was starting.
    signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)


def ignore_signals():
    for number in SIGNALS:
        signal.signal(number, lambda *_: None)
