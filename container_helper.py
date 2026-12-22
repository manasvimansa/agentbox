"""Runs INSIDE the container. This is the only code that touches agent files
while an agent is running.

It is copied into the image, outside the workspace, and started with
"python3 -I" so that a workspace file such as json.py is never imported.

    container_helper.py idle SECONDS   keeps the container alive (process 1)
    container_helper.py tool           runs one tool call

A tool call is read from stdin as JSON:  {"tool": "read_file", "args": {...}}
The answer is written to stdout as JSON: {"ok": true, "text": "..."}
"""
import json
import os
import select
import signal
import stat
import subprocess
import sys
import time

WORKSPACE = "/workspace"
MAX_TEXT = 100_000          # bytes of output given back to the agent
MAX_SHELL_OUTPUT = 10_000_000   # a command that prints more than this is killed


# ---------- file tools ----------

def resolve(path):
    """Turn an agent's path into a real path inside the workspace, or raise."""
    if not isinstance(path, str) or not path:
        raise ValueError("path must be a non-empty string")
    if "\0" in path:
        raise ValueError("path contains a null character")
    if path.startswith("/"):
        raise ValueError("absolute paths are not allowed")
    if ".." in path.split("/"):
        raise ValueError("'..' is not allowed in a path")
    # realpath follows every symlink, including ones in parent folders.
    real = os.path.realpath(os.path.join(WORKSPACE, path))
    if not real.startswith(WORKSPACE + "/"):
        raise ValueError("path leads outside the workspace")
    return real


def open_regular(real, flags):
    """Open a file, refusing pipes, devices and folders.

    O_NONBLOCK stops open() from waiting forever on a named pipe.
    """
    fd = os.open(real, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("not a regular file")
    return fd


def to_text(data, was_cut):
    text = data[:MAX_TEXT].decode("utf-8", errors="replace")
    if was_cut or len(data) > MAX_TEXT:
        text += f"\n[output cut at {MAX_TEXT} bytes]"
    return text


def read_file(path):
    with os.fdopen(open_regular(resolve(path), os.O_RDONLY), "rb") as f:
        return to_text(f.read(MAX_TEXT + 1), False)


def write_file(path, content):
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    data = content.encode("utf-8")
    real = resolve(path)
    os.makedirs(os.path.dirname(real), exist_ok=True)
    with os.fdopen(open_regular(real, os.O_WRONLY | os.O_CREAT), "wb") as f:
        f.truncate(0)
        f.write(data)
    return f"wrote {len(data)} bytes to {path}"


# ---------- shell tool ----------

def kill_everything_else():
    """Kill every process in the container except process 1 and this one."""
    try:
        os.kill(-1, signal.SIGKILL)
    except ProcessLookupError:
        pass    # nothing else was running


def shell(command):
    if not isinstance(command, str) or not command.strip():
        raise ValueError("command must be a non-empty string")
    process = subprocess.Popen(
        ["/bin/sh", "-c", command],
        cwd=WORKSPACE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    pipe = process.stdout.fileno()
    kept = b""
    total = 0
    # Read until the command itself ends. We do not wait for the pipe to close,
    # because a background process could hold it open.
    while process.poll() is None and total <= MAX_SHELL_OUTPUT:
        if select.select([pipe], [], [], 0.02)[0]:
            chunk = os.read(pipe, 65536)
            if not chunk:           # pipe closed, command may still be working
                process.wait()
            total += len(chunk)
            kept += chunk[:MAX_TEXT - len(kept)]

    # Nothing may keep running between two tool calls.
    kill_everything_else()
    process.wait()

    # All writers are dead now, so this ends. Collect what was left in the pipe.
    while chunk := os.read(pipe, 65536):
        total += len(chunk)
        kept += chunk[:MAX_TEXT - len(kept)]

    text = to_text(kept, total > len(kept))
    if total > MAX_SHELL_OUTPUT:
        text += "\n[command killed: too much output]"
    if process.returncode != 0:
        text += f"\n[exit code {process.returncode}]"
    return text


# ---------- entry points ----------

TOOLS = {"read_file": read_file, "write_file": write_file, "shell": shell}


def run_tool():
    try:
        request = json.load(sys.stdin)
        text = TOOLS[request["tool"]](**request["args"])
        answer = {"ok": True, "text": text}
    except Exception as error:      # a failed tool must never crash the run
        answer = {"ok": False, "text": f"{type(error).__name__}: {error}"}
    json.dump(answer, sys.stdout)


def idle(seconds):
    """Process 1: clean up dead child processes, and exit when time is up.

    When process 1 exits, Docker stops the container. So even if the host
    program is killed, the container cannot live forever.
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        time.sleep(0.2)


if __name__ == "__main__":
    # kill_everything_else() would be a disaster on a normal machine.
    if not os.path.exists("/.dockerenv"):
        sys.exit("container_helper.py only runs inside the sandbox container")
    if sys.argv[1] == "idle":
        idle(float(sys.argv[2]))
    else:
        run_tool()
