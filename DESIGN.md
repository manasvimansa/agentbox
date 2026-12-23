# Design

## 1. How it is put together

AgentBox runs an agent on a single task. The agent can reach for three tools. `Read_file`, `write_file` and `shell`.. Each time it does, the host checks the request first and then the work happens inside a locked-down Docker container.

The pieces:

- **`agentbox`**. The command line. It starts the clock, holds back stop-signals until the run can note them down and calls the runner.

- **`model.py`**. The "brain". Now it is a scripted model that plays set turns. A real LLM would just be another class with the next_turn` method.

- **`runner.py`**. The loop. For every turn: check the time, ask the model, tally the call, check the policy, maybe ask a person, run the tool, write it down.

- **`policy.py`**. The rules, checked on the host before the call.

- **`sandbox.py`**. One workspace. One container for each run.

- **`container_helper.py`**. Runs *inside* the container. Does the file and shell work.

- **`trace.py`**. Writes `trace.json` by way of a temp file and a rename.

A tool call moves along like this:

```

model turn

-> runner: time check, call-count check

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

The host never opens a workspace file while the agent is running. It sends a JSON request through `docker exec` stdin. Reads a JSON answer back, like passing notes through a slot. So nothing the agent writes ever ends up on a host command line.

## 2. Keeping things apart

Every run gets its id, its own private workspace folder (`runs/<id>/workspace` or a temp folder if `runs/` is read-only) and its own container named `agentbox-<id>`. Only that one folder is mounted,. Two agents cannot see each others files or processes. That is why running 3, 5 or more agents at once needs no code.

The container comes up with:

- `--network none`. No network card except loopback; no route to the host.

- `--read-plus a small `--tmpfs /tmp` (noexec, nosuid, nodev). The mounted workspace is the only place you can write.

- `--user <uid>:<gid>` of the host user, set at runtime, so files stay owned by the user. `--Cap-drop ALL`. --Security-opt no-new-privileges`.

- `--pids-limit 128`, `--memory 512m`, `--cpus 1`, `--shm-size 16m` and ulimits on file size (20 MB), open files and core dumps.

- The Docker socket is never mounted.

The helper runs with `python3 -I` from a folder outside the workspace, so a planted `json.py` can never be imported. Process 1 in the container exits on its own 10 s after the deadline, so even if the host program is killed, the container cannot live forever.

Workspaces are capped at 1000 files and 100 MB in total. After a run the host removes symlinks that could point outside, plus pipes and sockets.

## 3. How the policy is enforced

Every rule is checked in code, never by asking the model. The order is: **tool not allowed → bad shell command / bad path → approval → allowed.** The system fails closed: a missing section allows nothing.

- **tools.allowed**. Checked in `policy.py` on the host. An unlisted tool is blocked.

- **shell allowed_commands**. The host reads the command line one character at a time, splits it at `|`, `||`, `&&` and `;` and requires every commands first word to be a bare, listed name. Substitution, redirection, background `&` and newlines are refused. Anything it cannot parse for certain is blocked.

- **paths**. The host rejects paths and `..`. The helper in the container checks again with `realpath`, refusing anything that resolves outside the workspace or is not a file. Two layers, host

- **require_approval**. The host asks the terminal, bounded by `max_seconds`. With no terminal, the call is recorded as `needs_approval`. Not executed.

- **budget**. The runner counts every tool call, blocked ones included and stops at `max_tool_calls`. The host enforces `max_seconds` from the clock by killing the container, mid-command or mid-approval.

The real boundary is the container, because `python3` inside it can do anything the kernel allows; the policy just decides what gets that far.

## 4. Where it is weak

- ** kernel.** The container shares the hosts Linux kernel. A kernel escape bug would break the isolation. A VM would close this; a container will not.

- **Brief workspace overflow.** The host checks workspace size a few times a second while a call runs. A fast writer can go an over 100 MB in the gap before the host notices and stops the run. The one-file ulimit (20 MB) caps how fast.

- **Approval is terminal-.** Approval works when a real person is at the terminal. There is no web or queue approver, so a non-interactive run can never approve. By design it refuses, which is safe but limiting.

- **A trusted task author.** The author picks the policy. Can widen it and can always spend the whole budget they set. The container still holds them in,. The policy is only as tight as they write it.

- **A real LLM is not defended at the level.** Todays model is a script, so file content cannot talk it into things. A future LLM could be talked into trying things; the container and policy would hold back the actions, not the intent.

## 5. What I would do next

In priority order:

1. **Stronger isolation.** Run under gVisor. A microVM (Firecracker) to remove the shared-kernel risk. The biggest gap.

2. **Hard disk quota.** Give each workspace its quota or loopback filesystem, so overflow is impossible rather than merely caught quickly.

3. **A LLM behind the model interface**, with the policy and container unchanged, plus a `--max-output` and clearer per-tool schemas.

4. **Approval beyond the terminal**. An approver (web, queue) so non-interactive runs can still get a human yes/no.

5. **Replay.** A `replay` command that re-reads a trace step by step, since the trace already records every decision.



