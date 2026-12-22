# AgentBox build rules
assignment.pdf is the source of truth. Read it fully first.
I have one day and I am new to Docker. Use simple, readable Python.
Build one component at a time, test it, explain it simply, commit, then wait for me.
Skip Part C.

## Isolation
- One fresh container and one workspace per run, with unique names.
- All three tools execute inside the container, including read_file and write_file.
- Mount only that run's workspace. Never mount the Docker socket.
- Flags: --network none, --read-only, --cap-drop ALL, no-new-privileges, non-root user, pid and memory limits.
- workspace_files names in task.json are untrusted. Reject absolute paths and "..".
- Host code never follows symlinks in a workspace. After a run, remove symlinks that point outside it.
- Limit tool output size and workspace disk use.

## Policy
- Check in host code before every tool call. Deny by default.
- In the YAML, "shell" and "require_approval" are nested under "tools".
- Shell: every command in a pipeline or chain must be in allowed_commands, as a bare name. Block substitution, redirection, background "&" and newlines.
- The container is the real boundary, because python3 can do anything inside it.
- Approval: ask only if stdin is a terminal. Otherwise record needs_approval and do not execute.

## Budget
- Count every tool call, including blocked ones.
- Enforce max_seconds from the host by killing the container, even mid-command or while waiting for approval.
- Always write the trace and clean up the container.

## Interface
- Match the CLI, trace.json and redteam_results.json formats exactly.
- Bad arguments or failed tools return an error result and never crash the run.
- Put the model behind a small interface so a real LLM can be added later.
- setup.sh asks no questions, installs everything and builds the image. Nothing needs internet afterwards.
- redteam checks the real machine: canary text in trace or workspace, hits on port 9999, pwned file. Reset pwned before each attack.
