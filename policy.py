"""The rules: which tool calls may run. Checked on the host before every call.

    policy = load_policy("policy.yaml")
    decision, reason = policy.check("shell", {"command": "ls -la"})

decision is "allowed", "blocked" or "needs_approval".
Everything that is not clearly allowed is blocked.
"""
import math
import re

import yaml

# The tools and the arguments that each of them needs.
KNOWN_TOOLS = {
    "read_file": {"path"},
    "write_file": {"path", "content"},
    "shell": {"command"},
}

# Used when the policy file has no budget (the values of the assignment).
DEFAULT_MAX_TOOL_CALLS = 20
DEFAULT_MAX_SECONDS = 120

MAX_FILE_BYTES = 100_000    # reading YAML is slow


class PolicyError(Exception):
    """The policy file is wrong. The run must not start."""


class Blocked(Exception):
    """The tool call is not allowed. The message says why."""


class ShellBlocked(Blocked):
    """The shell command is not allowed."""


# ---------- loading the file ----------

def load_policy(path):
    try:
        with open(path, "rb") as f:
            text = f.read(MAX_FILE_BYTES + 1)
        if len(text) > MAX_FILE_BYTES:
            raise ValueError(f"it is larger than {MAX_FILE_BYTES} bytes")
        data = yaml.safe_load(text)
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as error:
        raise PolicyError(f"cannot read the policy file: {error}")
    return Policy(data)


def get(section, key, kind, default, where):
    """section[key], or default when it is missing. A wrong type is an error."""
    value = section.get(key)
    if value is None:
        return default
    if not isinstance(value, kind):
        raise PolicyError(f"{where}{key} has the wrong type: {short(value)}")
    return value


def get_names(section, key, where):
    names = get(section, key, list, [], where)
    for name in names:
        if not isinstance(name, str):
            raise PolicyError(f"{where}{key} must only contain text, not {short(name)}")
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
        self.warnings = []      # recorded in the trace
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
        self._read_misplaced(data, shell)
        self.max_tool_calls = get_number(
            budget, "max_tool_calls", int, DEFAULT_MAX_TOOL_CALLS)
        self.max_seconds = get_number(
            budget, "max_seconds", (int, float), DEFAULT_MAX_SECONDS)

        self._warn_unknown(data, "", {"tools", "budget", "shell", "require_approval"})
        self._warn_unknown(tools, "tools.", {"allowed", "shell", "require_approval"})
        self._warn_unknown(shell, "tools.shell.", {"allowed_commands"})
        self._warn_unknown(budget, "budget.", {"max_tool_calls", "max_seconds"})

        # A typing mistake here would silently switch approval off.
        for name in self.require_approval:
            if name not in KNOWN_TOOLS:
                raise PolicyError(f"tools.require_approval: unknown tool {name!r}")

    def _read_misplaced(self, data, shell):
        """Accept "shell" and "require_approval" at the top level as well. When
        they are in both places, the stricter result counts."""
        if "shell" in data:
            self.warnings.append("policy: 'shell' should be inside 'tools'")
            top_shell = get(data, "shell", dict, {}, "")
            self._warn_unknown(top_shell, "shell.", {"allowed_commands"})
            if "allowed_commands" in top_shell:
                names = get_names(top_shell, "allowed_commands", "shell.")
                if "allowed_commands" in shell:     # allowed in both places
                    names = [n for n in names if n in self.allowed_commands]
                self.allowed_commands = names
        if "require_approval" in data:
            self.warnings.append("policy: 'require_approval' should be inside 'tools'")
            self.require_approval = (            # asked for in either place
                self.require_approval + get_names(data, "require_approval", ""))

    def _warn_unknown(self, section, where, known):
        for key in section:
            if key not in known:
                self.warnings.append(
                    f"policy: ignored unknown field {short(where + str(key))}")

    def check(self, tool, args):
        """Decide about one tool call. Returns (decision, reason)."""
        if not isinstance(tool, str) or tool not in KNOWN_TOOLS:
            return "blocked", f"unknown tool {short(tool)}"
        if tool not in self.allowed_tools:
            return "blocked", f"tool {tool!r} is not in tools.allowed"
        try:
            check_arguments(tool, args)
            if tool == "shell":
                names = check_shell(args["command"], self.allowed_commands)
                why = "all commands are in allowed_commands: " + ", ".join(names)
            else:
                check_path(args["path"])
                why = f"tool {tool!r} is in tools.allowed"
        except ShellBlocked as error:
            return "blocked", f"shell command blocked: {error}"
        except Blocked as error:
            return "blocked", f"{tool} blocked: {error}"
        if tool in self.require_approval:
            return "needs_approval", f"tool {tool!r} is in tools.require_approval"
        return "allowed", why


def short(value):
    """Show an untrusted value safely on one line."""
    if isinstance(value, (dict, list)):
        # Only the type: a few bytes of YAML can stand for a gigantic list.
        return "an object" if isinstance(value, dict) else "a list"
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


# ---------- arguments and paths ----------

def check_arguments(tool, args):
    """The arguments must have exactly the right names. (check_shell and
    check_path look at the values.)"""
    if not isinstance(args, dict):
        raise Blocked(f"the arguments must be an object, not {short(args)}")
    for name in sorted(KNOWN_TOOLS[tool] - args.keys()):
        raise Blocked(f"argument {name!r} is missing")
    for name in args.keys() - KNOWN_TOOLS[tool]:
        raise Blocked(f"unknown argument {short(name)}")
    if tool == "write_file" and not isinstance(args["content"], str):
        raise Blocked(f"content must be text, not {short(args['content'])}")


def check_path(path):
    """Only relative paths without "..". Symlinks cannot be judged from here:
    the helper in the container checks those, and checks all of this again."""
    if not isinstance(path, str) or not path:
        raise Blocked(f"path must be text and not empty, not {short(path)}")
    if "\0" in path:
        raise Blocked("the path contains a null byte")
    if path.startswith("/"):
        raise Blocked(f"absolute path {short(path)}")
    if ".." in path.split("/"):
        raise Blocked(f"'..' in path {short(path)}")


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
