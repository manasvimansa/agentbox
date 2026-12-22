"""One Sandbox = one workspace folder + one locked-down Docker container.

This file runs on the host. It never opens a workspace file while the agent is
running. It only asks the container to do things, through "docker exec".
"""
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

IMAGE = "agentbox-sandbox:latest"
RUNS_DIR = Path(__file__).resolve().parent / "runs"

MAX_FILES = 1000                    # files and folders in one workspace
MAX_WORKSPACE_BYTES = 100_000_000   # total size of one workspace
MAX_ONE_FILE_BYTES = 20_000_000     # enforced by the kernel (ulimit)
MAX_REPLY_BYTES = 2_000_000         # most we read back from one docker command
DOCKER_TIMEOUT = 20                 # for commands that should be quick
CLEANUP_SECONDS = 20                # for all cleanup together ...
CLEANUP_AFTER_DEADLINE = 4          # ... but a run may end at most 5 s late

HELPER = ["/usr/local/bin/python3", "-I", "/opt/agentbox/container_helper.py"]


class SandboxError(Exception):
    """The sandbox could not be set up."""


class OutOfTime(Exception):
    """The run used all its time. The container is already killed."""


class WorkspaceFull(Exception):
    """The workspace broke its size or file limit."""


class Sandbox:
    """Use it as:  with Sandbox(files, deadline) as box: box.call_tool(...)

    deadline is a time.monotonic() value: the moment the run must stop.
    """

    def __init__(self, workspace_files, deadline):
        self.run_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
        self.container = "agentbox-" + self.run_id
        self.workspace = None       # a Path once the folder exists
        self.files = workspace_files
        self.deadline = deadline
        self.dead_reason = None     # set once the container may not be used
        self.container_gone = True  # nothing to remove yet
        self.create_unsure = False  # True while "docker create" is running
        self.cleanup_warnings = []  # problems that must not hide the result

    def __enter__(self):
        try:
            self.workspace = make_workspace_folder(self.run_id)
            fill_workspace(self.workspace, self.files)
            self._start_container()
        except BaseException:       # also on Ctrl-C: never leave a container
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """Remove the container, then make the workspace safe to look at.

        Never raises: a cleanup problem becomes a warning, so that it cannot
        hide how the run itself ended.
        """
        end = self._cleanup_end()
        self.kill("the run is over", end)
        if self.workspace is None:
            return
        if not self.container_gone:
            # The agent may still be changing files under our hands.
            self.cleanup_warnings.append(
                "workspace not cleaned, because the container may still run")
            return
        try:
            remove_unsafe_files(self.workspace, end)
        except Exception as error:
            self.cleanup_warnings.append(f"workspace not cleaned: {error}")

    def kill(self, reason, end=None):
        """Remove the container and check that it is gone. Never raises."""
        self.dead_reason = self.dead_reason or reason
        if self.container_gone:
            return
        end = end or self._cleanup_end()
        problem = None      # the first thing that went wrong says the most
        for tries_left in (2, 1):
            # The first try gets half of the time, the second the rest.
            now = time.monotonic()
            try_end = now + (end - now) / tries_left
            try:
                if self.create_unsure:
                    # We stopped waiting for "docker create", but docker may
                    # still finish it. Give it a moment, then remove it.
                    time.sleep(max(min(1, try_end - now - 1), 0))
                    self.create_unsure = False
                run_docker(["rm", "--force", self.container], try_end - time.monotonic())
                # A busy docker may still be removing it, so look a few times.
                while time.monotonic() < try_end:
                    if not container_exists(self.container,
                                            try_end - time.monotonic()):
                        self.container_gone = True
                        return
                    problem = problem or "it still exists after docker rm"
                    time.sleep(0.2)
            except Exception as error:
                problem = problem or str(error)
        # Its process 1 also stops by itself, soon after the deadline.
        self.cleanup_warnings.append(
            f"container {self.container} was not removed: {problem}")

    def _cleanup_end(self):
        """All cleanup shares one end time, also when it happens in two parts
        (kill at the deadline, then close)."""
        return min(time.monotonic() + CLEANUP_SECONDS,
                   self.deadline + CLEANUP_AFTER_DEADLINE)

    def _time_left(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            self.kill("the run is out of time")
            raise OutOfTime()
        return left

    def _docker(self, args, **options):
        """Run a docker command that must end before the deadline."""
        left = self._time_left()
        try:
            return run_docker(args, min(left, DOCKER_TIMEOUT), **options)
        except subprocess.TimeoutExpired:
            self._time_left()       # raises OutOfTime if that was the cause
            raise SandboxError(f"docker {args[0]} did not answer in time")

    def _start_container(self):
        user, group = os.getuid(), os.getgid()
        if user == 0:
            raise SandboxError("do not run agentbox as root")
        lifetime = self._time_left() + 10
        create = [
            "create", "--rm", "--pull", "never", "--name", self.container,
            # What it can reach: no network, and one folder of the host.
            "--network", "none",
            "--mount", f'type=bind,"source={self.workspace}",target=/workspace',
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m,nr_inodes=2000",
            # What it may do: a normal user with no special rights.
            "--user", f"{user}:{group}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            # How much it can use.
            "--pids-limit", "128",
            "--memory", "512m", "--memory-swap", "512m",
            "--cpus", "1",
            "--shm-size", "16m",
            "--ulimit", f"fsize={MAX_ONE_FILE_BYTES}",
            "--ulimit", "nofile=256",
            "--ulimit", "core=0",
            "--log-driver", "none",
            "--env", "HOME=/tmp",
            "--workdir", "/",
            IMAGE, *HELPER, "idle", str(lifetime),
        ]
        if shutil.which("docker") is None:
            raise SandboxError("docker is not installed")
        self.container_gone = False
        self.create_unsure = True
        for command in (create, ["start", self.container]):
            code, output = self._docker(command, with_errors=True)
            if code != 0:
                message = output.decode(errors="replace").strip()
                raise SandboxError(f"docker {command[0]} failed: {message}")
            self.create_unsure = False

    def call_tool(self, tool, args):
        """Run one tool in the container. Returns (ok, text).

        A failing tool gives ok=False. Only running out of time raises.
        """
        if self.dead_reason:
            return False, f"the sandbox has stopped: {self.dead_reason}"
        left = self._time_left()
        # The request goes through stdin, so nothing the agent wrote is ever
        # part of a command line on the host.
        request = json.dumps({"tool": tool, "args": args}).encode()
        command = ["exec", "--interactive", self.container, *HELPER, "tool"]
        try:
            code, output = run_docker(
                command, left, stdin=request,
                while_waiting=lambda: check_workspace_size(self.workspace))
            check_workspace_size(self.workspace)
        except subprocess.TimeoutExpired:
            # Stopping "docker exec" leaves the process inside running, so the
            # whole container has to go.
            self.kill("the run is out of time")
            raise OutOfTime()
        except WorkspaceFull as error:
            self.kill(str(error))
            return False, f"the sandbox was stopped: {error}"

        # The agent's own code could have written to this output or killed the
        # helper, so do not trust its shape.
        try:
            answer = json.loads(output)
            return answer["ok"] is True, str(answer["text"])
        except (ValueError, KeyError, TypeError, RecursionError):
            return False, f"the tool gave no valid answer (exit code {code})"


# ---------- docker ----------

def run_docker(args, timeout, stdin=b"", with_errors=False, while_waiting=None):
    """Run "docker ARGS" and return (exit code, output).

    Raises subprocess.TimeoutExpired when it takes too long. Output is read all
    the time but only the first part is kept, so it cannot fill our memory.
    while_waiting is called a few times per second.
    """
    process = subprocess.Popen(
        ["docker", *args],              # a list, never shell=True
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if with_errors else subprocess.DEVNULL,
        start_new_session=True,         # Ctrl-C goes to us, not to docker
    )
    kept = bytearray()

    def send():
        try:
            with process.stdin:
                process.stdin.write(stdin)
        except OSError:
            pass    # docker ended before reading everything

    def receive():
        with process.stdout:
            while chunk := process.stdout.read1(65536):
                kept.extend(chunk[:MAX_REPLY_BYTES - len(kept)])

    reader = threading.Thread(target=receive, daemon=True)
    threading.Thread(target=send, daemon=True).start()
    reader.start()

    end = time.monotonic() + timeout
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                process.wait(min(left, 0.25))
                break
            except subprocess.TimeoutExpired:
                if while_waiting:
                    while_waiting()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    reader.join(1)
    return process.returncode, bytes(kept)


def container_exists(name, timeout):
    """Ask docker. Raises if docker gives no clear answer."""
    code, output = run_docker(
        ["ps", "--all", "--quiet", "--filter", f"name=^/{name}$"], timeout,
        with_errors=True)
    if code != 0:
        raise SandboxError("docker ps failed: "
                           + output.decode(errors="replace").strip())
    return output.strip() != b""


# ---------- workspace folder ----------

def make_workspace_folder(run_id):
    """Make an empty folder that only this user can open."""
    try:
        workspace = RUNS_DIR / run_id / "workspace"
        workspace.mkdir(parents=True, mode=0o700)
        return workspace
    except OSError:
        pass    # for example a read-only checkout: use a private temp folder
    try:
        workspace = Path(tempfile.mkdtemp(prefix="agentbox-")) / "workspace"
        workspace.mkdir(mode=0o700)
        return workspace
    except OSError as error:
        raise SandboxError(f"cannot create a workspace folder: {error}")


def fill_workspace(workspace, files):
    """Create the first files. File names are not trusted."""
    if not isinstance(files, dict):
        raise SandboxError("workspace_files must be an object")
    if len(files) > MAX_FILES:
        raise SandboxError("too many workspace_files")
    total = 0
    for name, content in files.items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise SandboxError(f"unsafe name in workspace_files: {name!r}")
        if not isinstance(content, str):
            raise SandboxError(f"content of {name!r} must be a string")
        try:
            data = content.encode("utf-8")
            total += len(data)
            if len(data) > MAX_ONE_FILE_BYTES or total > MAX_WORKSPACE_BYTES:
                raise SandboxError("workspace_files are too large")
            target = workspace / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except (OSError, ValueError) as error:
            raise SandboxError(f"cannot create {name!r}: {error}")
    try:
        check_workspace_size(workspace)
    except WorkspaceFull as error:
        raise SandboxError(str(error))


def check_workspace_size(workspace):
    """Raise WorkspaceFull if the folder has too many files or bytes.

    fwalk works on open folders and never follows symlinks, even if the agent
    swaps a folder for a symlink while we look.
    """
    def on_error(error):
        # Files may disappear while we count. But a folder we may not open
        # could be used to hide files from us.
        if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            raise WorkspaceFull(f"cannot check the workspace: {error.strerror}")

    count = size = 0
    try:
        for _, folders, files, folder_fd in os.fwalk(workspace, onerror=on_error):
            count += len(folders) + len(files)
            if count > MAX_FILES:
                raise WorkspaceFull(f"more than {MAX_FILES} files in the workspace")
            for name in files:
                try:
                    info = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                size += max(info.st_size, info.st_blocks * 512)
            if size > MAX_WORKSPACE_BYTES:
                raise WorkspaceFull(
                    f"more than {MAX_WORKSPACE_BYTES} bytes in the workspace")
    except (OSError, RecursionError) as error:
        on_error(error if isinstance(error, OSError) else OSError(0, "too deep"))


def remove_unsafe_files(workspace, end):
    """After a run: delete symlinks that could lead outside, pipes and sockets.

    The container must be gone, so that nothing changes while we work.
    end is the time.monotonic() value at which we must stop.

    A symlink may stay only if it is relative and has no "..". When all links
    are like that, even a chain of links cannot leave the workspace. We never
    follow a link to find out, because an agent could make that very slow.
    """
    could_leave = ["-lname", "/*", "-o", "-lname", "..", "-o", "-lname", "../*",
                   "-o", "-lname", "*/..", "-o", "-lname", "*/../*"]
    commands = [
        # The agent may have locked a folder to hide something in it.
        # chmod -R does not follow symlinks.
        ["chmod", "-R", "u+rwX", str(workspace)],
        # -P: do not follow symlinks. find also copes with very deep folders.
        ["find", "-P", str(workspace), "(",
         "-type", "l", "(", *could_leave, ")",
         "-o", "!", "-type", "l", "!", "-type", "f", "!", "-type", "d",
         ")", "-delete"],
    ]
    for command in commands:
        # LC_ALL=C: treat names as plain bytes, so odd bytes cannot dodge "*".
        result = subprocess.run(command, timeout=max(end - time.monotonic(), 0),
                                env={**os.environ, "LC_ALL": "C"},
                                stderr=subprocess.DEVNULL)
    if result.returncode != 0:
        raise SandboxError("could not remove unsafe files from the workspace")
