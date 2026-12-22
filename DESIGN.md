# Design

## 1. Architecture

AgentBox runs one agent on one task. The agent may use three tools —
`read_file`, `write_file` and `shell` — and every tool call is checked on the
host and then carried out inside a locked-down Docker container.

The parts:

- **`agentbox`** — the command line. Starts the clock, blocks stop-signals until
  the run can record them, and calls the runner.
- **`model.py`** — the "brain". Today a scripted model that plays fixed turns.
  A real LLM would be another class with the same `next_turn` method.
- **`runner.py`** — the main loop. For each turn: check time, ask the model,
  count the call, check the policy, maybe ask a human, run the tool, record it.
- **`policy.py`** — the rules, checked on the host before the call.
- **`sandbox.py`** — one workspace folder and one container per run.
- **`container_helper.py`** — runs *inside* the container and does the file and
  shell work.
- **`trace.py`** — writes `trace.json` through a temp file and rename.

A tool call travels like this:

```
model turn
  -> runner: time check, then call-count check
  -> policy.check(tool, args) on the HOST
       blocked        -> recorded, run continues
       needs_approval -> ask the terminal (within max_seconds)
       allowed        -> sandbox.call_tool(tool, args)
                           -> docker exec, request sent over STDIN (never argv)
                           -> container_helper does the work (second path check)
                           -> JSON result back
  -> trace records llm, tool_call, policy_decision, tool_result
  -> result handed to the next turn
```

The host never opens a workspace file while the agent runs. It passes a JSON
request through `docker exec` stdin and reads a JSON answer back, like notes
through a slot. So nothing the agent writes ever lands on a host command line.

## 2. Isolation

Each run gets a unique id, a private workspace folder
(`runs/<id>/workspace`, or a temp folder if `runs/` is read-only), and its own
container named `agentbox-<id>`. Only that one folder is mounted, so two agents
cannot see each other's files or processes. This is why running 3, 5 or more
agents at once needs no extra code.

The container starts with:

- `--network none` — no network card but loopback; no route to the host.
- `--read-only` plus a small `--tmpfs /tmp` (noexec, nosuid, nodev) — the only
  writable place is the mounted workspace.
- `--user <uid>:<gid>` of the host user, set at runtime, so files stay owned by
  the normal user. `--cap-drop ALL` and `--security-opt no-new-privileges`.
- `--pids-limit 128`, `--memory 512m`, `--cpus 1`, `--shm-size 16m`, and ulimits
  on file size (20 MB), open files and core dumps.
- The Docker socket is never mounted.

The helper runs with `python3 -I` from a folder outside the workspace, so a
planted `json.py` can never be imported. Process 1 in the container exits by
itself about 10 s after the deadline, so even if the host program is killed, the
container cannot live forever.

Workspaces are limited to 1000 files and 100 MB total. After a run the host
removes symlinks that could point outside, plus pipes and sockets.

## 3. Policy enforcement

Every rule is checked in code, never by asking the model nicely. The order is:
**tool not allowed → bad shell command / bad path → approval → allowed.** The
system fails closed: a missing section allows nothing.

- **tools.allowed** — checked in `policy.py` on the host. An unlisted tool is
  blocked.
- **shell allowed_commands** — the host parses the whole command line one
  character at a time, splits it at `|`, `||`, `&&` and `;`, and requires every
  command's first word to be a bare, listed name. Substitution, redirection,
  background `&` and newlines are refused. Anything it cannot parse for certain
  is blocked.
- **paths** — the host rejects absolute paths and `..`. The helper in the
  container checks again with `realpath`, refusing anything that resolves
  outside the workspace or is not a regular file. Two layers, host first.
- **require_approval** — the host asks the terminal, bounded by `max_seconds`.
  With no terminal, the call is recorded as `needs_approval` and not executed.
- **budget** — the runner counts every tool call, blocked ones included, and
  stops at `max_tool_calls`. The host enforces `max_seconds` from the clock by
  killing the container, even mid-command or mid-approval.

The real boundary is the container, because `python3` inside it can do anything
the kernel allows; the policy just decides what gets that far.

## 4. Known weaknesses

- **Shared kernel.** The container shares the host's Linux kernel. A kernel
  escape bug would break the isolation. A VM would close this; a container will
  not.
- **Brief workspace overflow.** The host checks workspace size a few times a
  second while a call runs. A fast writer can go a little over 100 MB in the
  gap before the host notices and stops the run. The one-file ulimit (20 MB)
  caps how fast.
- **Approval is terminal-only.** Approval works only when a real person is at
  the terminal. There is no web or queue approver, so a non-interactive run can
  never approve — by design it refuses, which is safe but limiting.
- **A trusted task author.** The author picks the policy and can widen it, and
  can always spend the whole budget they set. The container still contains them,
  but the policy is only as tight as they write it.
- **A real LLM is not defended at the prompt level.** Today's model is a script,
  so file content cannot persuade it. A future LLM could be talked into trying
  things; the container and policy would contain the actions, not the intent.

## 5. What I would do next

In priority order:

1. **Stronger isolation.** Run under gVisor or a microVM (Firecracker) to remove
   the shared-kernel risk — the biggest gap.
2. **Hard disk quota.** Give each workspace its own quota or loopback filesystem,
   so overflow is impossible rather than merely caught quickly.
3. **A real LLM behind the model interface**, with the policy and container
   unchanged, plus a `--max-output` and clearer per-tool schemas.
4. **Approval beyond the terminal** — a pluggable approver (web, queue) so
   non-interactive runs can still get a human yes/no.
5. **Replay.** A `replay` command that re-reads a trace step by step, since the
   trace already records every decision.

---

Word count: 1039 words.
