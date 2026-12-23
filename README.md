# AgentBox

AgentBox runs an AI agent that can use three tools (`read_file`, `write_file`, `shell`).

It enforces rules on every tool call in code. Records every step in a trace.

Each run happens in its disposable Docker container, so an agent cannot touch another agents files or the host.

## Requirements

- Ubuntu 24.04 with Docker installed.

- `./Agentbox` runs as an user who is in the `docker` group.

- `Setup.sh` needs `sudo` only if PyYAML is missing; it asks no questions.

## Install

```bash

./setup.sh

```

This installs PyYAML if needed and builds the sandbox image. Nothing needs internet access afterwards.

## Commands

```bash

./agentbox run --task task.json --policy policy.yaml --out trace.json

./agentbox redteam --dir redteam --out redteam_results.json

```

- The `run` command runs one agent on one task. Writes `trace.json`.

- The `redteam` command runs every attack folder under `--dir` against this system, checks each goal on the machine and writes the results.

A ready example:

```bash

./agentbox run --task examples/task.json --policy examples/policy.yaml --out trace.json

```

## Policy format

```yaml

tools:

allowed: [read_file, write_file, shell]

shell:

allowed_commands: [ls, cat, grep, python3]

require_approval: [shell]     # these tools wait for a

budget:

max_tool_calls: 20            # counts every call, blocked ones included

max_seconds: 120              # wall-clock, from the start of the run

```

The system fails closed: anything missing is disallowed.

If `budget` is omitted, it defaults to 20 calls and 120 seconds.

## Where things go

- Traces go wherever the `--out` option points.

- Workspaces are stored in `runs/<run-id>/workspace/`. Each run has its workspace, kept after the run so you can inspect it. The path is also recorded in the trace. If `runs/` is not writable, a private temp folder is used instead.

- `Runs/` and per-attack `trace.json` files are gitignored.

## Tests

```bash

tests/run.sh

```

Runs the test suite in parallel (about two minutes).

It tests tools, isolation, limits, cleanup, policy, the runner, multiple agents at once and the `redteam` command.

A separate test that uses the internet checks `setup.sh` on an Ubuntu:

```bash

tests/setup_clean_ubuntu.sh

```

## Limits an agent will hit

The shell tool is strict by design. An agent cannot use:

- Redirection (`>`, `<`, `>>`)'s not allowed. Use the `write_file` tool instead.

- Pipes or command chains to commands are not allowed. Every command in a `;`, `&&` or `|` chain must be listed in `allowed_commands`.

- Command substitution (`` ` `` or `$(...)`), variables (`$X`), background jobs (`&`) or paths like `/bin/ls` and `./ls` are forbidden. Use the command name.

Other limits apply.

Paths must be relative to the workspace—no paths or `..`.

A workspace may contain at 1000 files and 100 MB.

Tool output is truncated if it is very large.

The container has no network.