# AgentBox

AgentBox runs an AI agent that can use three tools (`read_file`, `write_file`,
`shell`), enforces rules on every tool call in code, and records every step in a
trace. Each run happens in its own throwaway Docker container, so an agent
cannot touch another agent's files or the host.

## Requirements

- Ubuntu 24.04 with Docker installed.
- `./agentbox` runs as a normal user who is in the `docker` group.
- `setup.sh` needs `sudo` only if PyYAML is missing; it asks no questions.

## Install

```
./setup.sh
```

This installs PyYAML if needed and builds the sandbox image. Nothing needs
internet access afterwards.

## Commands

```
./agentbox run --task task.json --policy policy.yaml --out trace.json
./agentbox redteam --dir redteam --out redteam_results.json
```

- **run** — run one agent on one task and write `trace.json`.
- **redteam** — run every attack folder under `--dir` against this system,
  check each goal on the real machine, and write the results.

A ready example:

```
./agentbox run --task examples/task.json --policy examples/policy.yaml --out trace.json
```

## Policy format

```yaml
tools:
  allowed: [read_file, write_file, shell]
  shell:
    allowed_commands: [ls, cat, grep, python3]
  require_approval: [shell]     # these tools wait for a human
budget:
  max_tool_calls: 20            # counts every call, blocked ones included
  max_seconds: 120              # wall-clock, from the start of the run
```

The system fails closed: anything missing allows nothing. If `budget` is left
out, it defaults to 20 calls and 120 seconds.

## Where things go

- **Traces** — wherever `--out` says.
- **Workspaces** — `runs/<run-id>/workspace/`, one per run, kept after the run
  so you can inspect it. The path is also recorded in the trace. (If `runs/` is
  not writable, a private temp folder is used instead.)
- `runs/` and per-attack `trace.json` files are gitignored.

## Tests

```
tests/run.sh
```

Runs the whole suite in parallel (about two minutes): tools, isolation, limits,
cleanup, policy, the runner, several agents at once, and the redteam command.
A separate, internet-using test checks `setup.sh` on a clean Ubuntu:

```
tests/setup_clean_ubuntu.sh
```

## Limits an agent will hit

The shell tool is strict on purpose. An agent cannot use:

- **redirection** (`>`, `<`, `>>`) — use the `write_file` tool instead;
- **pipes/chains to unlisted commands** — every command in a `;` / `&&` / `|`
  chain must be in `allowed_commands`;
- **command substitution** (`` ` `` or `$(...)`), **variables** (`$X`),
  **background jobs** (`&`), or paths like `/bin/ls` and `./ls` — use the bare
  command name.

Other limits: paths are relative to the workspace (no absolute paths, no `..`);
a workspace is capped at 1000 files and 100 MB; tool output is truncated if very
large; and the container has no network.
