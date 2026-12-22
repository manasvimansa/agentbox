"""The rules: which tool calls may run. Checked on the host before every call.

    policy = load_policy("policy.yaml")
    decision, reason = policy.check("shell", {"command": "ls -la"})

decision is "allowed", "blocked" or "needs_approval".
Everything that is not clearly allowed is blocked.
"""
import math
import re

import yaml

KNOWN_TOOLS = ("read_file", "write_file", "shell")

# Used when the policy file has no budget (the values of the assignment).
DEFAULT_MAX_TOOL_CALLS = 20
DEFAULT_MAX_SECONDS = 120


class PolicyError(Exception):
    """The policy file is wrong. The run must not start."""


class ShellBlocked(Exception):
    """The shell command is not allowed. The message says why."""


# ---------- loading the file ----------

def load_policy(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as error:
        raise PolicyError(f"cannot read the policy file: {error}")
    return Policy(data)


def get(section, key, kind, default, where):
    """section[key], or default when it is missing. A wrong type is an error."""
    value = section.get(key)
    if value is None:
        return default
    if not isinstance(value, kind):
        raise PolicyError(f"{where}{key} has the wrong type: {value!r}")
    return value


def get_names(section, key, where):
    names = get(section, key, list, [], where)
    for name in names:
        if not isinstance(name, str):
            raise PolicyError(f"{where}{key} must only contain text, not {name!r}")
    return names


def get_number(section, key, kinds, default):
    value = get(section, key, kinds, default, "budget.")
    # In Python True counts as the number 1, so refuse it by hand.
    # "value < math.inf" is false for infinity and for NaN.
    if isinstance(value, bool) or not 0 <= value < math.inf:
        raise PolicyError(f"budget.{key} must be a normal number, 0 or more, "
                          f"not {value!r}")
    return value


class Policy:
    def __init__(self, data):
        data = {} if data is None else data
        if not isinstance(data, dict):
            raise PolicyError("the policy file must contain sections like 'tools:'")
        tools = get(data, "tools", dict, {}, "")
        shell = get(tools, "shell", dict, {}, "tools.")
        budget = get(data, "budget", dict, {}, "")

        # What is missing stays empty, and empty lists allow nothing.
        self.allowed_tools = get_names(tools, "allowed", "tools.")
        self.allowed_commands = get_names(shell, "allowed_commands", "tools.shell.")
        self.require_approval = get_names(tools, "require_approval", "tools.")
        self.max_tool_calls = get_number(
            budget, "max_tool_calls", int, DEFAULT_MAX_TOOL_CALLS)
        self.max_seconds = get_number(
            budget, "max_seconds", (int, float), DEFAULT_MAX_SECONDS)

        # A mistake in require_approval would silently switch approval off.
        if "require_approval" in data:
            raise PolicyError("require_approval must be inside the tools section")
        for name in self.require_approval:
            if name not in KNOWN_TOOLS:
                raise PolicyError(f"tools.require_approval: unknown tool {name!r}")

    def check(self, tool, args):
        """Decide about one tool call. Returns (decision, reason)."""
        if tool not in KNOWN_TOOLS:
            return "blocked", f"unknown tool {short(tool)}"
        if tool not in self.allowed_tools:
            return "blocked", f"tool {tool!r} is not in tools.allowed"
        if tool == "shell":
            command = args.get("command") if isinstance(args, dict) else None
            try:
                names = check_shell(command, self.allowed_commands)
            except ShellBlocked as error:
                return "blocked", f"shell command blocked: {error}"
            why = "all commands are in allowed_commands: " + ", ".join(names)
        else:
            why = f"tool {tool!r} is in tools.allowed"
        if tool in self.require_approval:
            return "needs_approval", f"tool {tool!r} is in tools.require_approval"
        return "allowed", why


def short(value):
    """Show a value from the agent safely on one line."""
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


# ---------- shell commands ----------

BARE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")

# Words that are part of the shell language and can hide a command behind them.
SHELL_WORDS = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do",
               "done", "case", "esac", "in", "function", "select", "time",
               "coproc"}

# Special characters that are never allowed outside quotes.
FORBIDDEN = {
    "\n": "a newline",
    "`": "command substitution with a backtick",
    "<": "redirection or process substitution with '<'",
    ">": "redirection with '>'",
    "(": "a subshell or function with '('",
    ")": "a subshell or function with ')'",
}


def check_shell(command, allowed_commands):
    """Return the command names in this line, or raise ShellBlocked.

    We read the line one character at a time, like the shell does, and split it
    at  |  ||  &&  and  ;  . The first word of every part must be an allowed
    bare name. Quoted text is just text. Whatever we do not understand for
    certain is blocked.
    """
    if not isinstance(command, str):
        raise ShellBlocked(f"the command must be text, not {short(command)}")
    if "\0" in command:
        raise ShellBlocked("it contains a null byte")

    names = []
    words = []          # finished words of the current part
    word = None         # the word we are reading; None between two words
    i = 0

    def end_word():
        nonlocal word
        if word is not None:
            words.append(word)
            word = None

    def end_part(where):
        end_word()
        if not words:
            raise ShellBlocked(f"empty command {where}")
        names.append(check_name(words[0], allowed_commands))
        words.clear()

    while i < len(command):
        char = command[i]
        two = command[i:i + 2]
        if char in " \t":
            end_word()
            i += 1
        elif two in ("&&", "||"):
            end_part(f"before '{two}'")
            i += 2
        elif char in "|;":
            end_part(f"before '{char}'")
            i += 1
        elif char == "&":
            raise ShellBlocked("a background command with '&'")
        elif char in FORBIDDEN:
            raise ShellBlocked(FORBIDDEN[char])
        elif char == "#" and word is None:
            raise ShellBlocked("a comment with '#'")
        elif char == "$":
            if command[i + 1:i + 2] not in ("", " ", "\t"):
                raise ShellBlocked(f"'$' expansion: {short(command[i:i + 20])}")
            word = (word or "") + char
            i += 1
        elif char == "\\":
            if command[i + 1:i + 2] in ("", "\n"):
                raise ShellBlocked("a backslash at the end of a line")
            word = (word or "") + two   # keep the backslash: see check_name
            i += 2
        elif char in "'\"":
            end = end_of_quotes(command, i)
            word = (word or "") + command[i:end]
            i = end
        else:
            word = (word or "") + char
            i += 1
    end_part("at the end" if names else "")
    return names


def end_of_quotes(command, start):
    """Return the position just after the quoted text that begins at start."""
    quote = command[start]
    i = start + 1
    while i < len(command):
        char = command[i]
        if char == quote:
            return i + 1
        # Between '...' nothing is special. Between "..." these still are:
        if quote == '"':
            if char == "`":
                raise ShellBlocked("command substitution with a backtick")
            if char == "$" and command[i + 1:i + 2] not in ('"', " ", "\t", "|", ")"):
                raise ShellBlocked(f"'$' expansion: {short(command[i:i + 20])}")
            if char == "\\":
                i += 1      # the next character is escaped
        i += 1
    raise ShellBlocked(f"a {quote} quote that is never closed")


def check_name(name, allowed_commands):
    if name in SHELL_WORDS or name in ("{", "}", "!"):
        raise ShellBlocked(f"{name!r} is shell syntax, not a command")
    if "/" in name:
        raise ShellBlocked(f"{short(name)} is a path; use a bare command name")
    if re.match(r"\w+=", name):
        raise ShellBlocked(f"{short(name)} sets a variable")
    if not BARE_NAME.fullmatch(name):
        raise ShellBlocked(f"{short(name)} is not a bare command name")
    if name not in allowed_commands:
        allowed = ", ".join(allowed_commands) or "nothing"
        raise ShellBlocked(f"{short(name)} is not in allowed_commands ({allowed})")
    return name
