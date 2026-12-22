"""The policy rules, and a check of our shell reader against the real shell."""
import json
import random
import tempfile
import unittest

from common import SandboxTest, new_box
from policy import Policy, PolicyError, load_policy


def make(allowed=("read_file", "write_file", "shell"), commands=("ls", "cat"), approval=()):
    return Policy({"tools": {"allowed": list(allowed),
                             "shell": {"allowed_commands": list(commands)},
                             "require_approval": list(approval)}})


# (command, words that the reason must contain)
BLOCKED = [
    ("ls; touch x", "'touch' is not in allowed_commands"),
    ("ls;touch x", "'touch'"),
    ("ls && touch x", "'touch'"),
    ("ls || touch x", "'touch'"),
    ("ls | sh", "'sh'"),
    ("ls $(touch x)", "$(touch"),
    ('ls "$(touch x)"', "$(touch"),
    ("ls `touch x`", "backtick"),
    ('ls "`touch x`"', "backtick"),
    ("cat <(touch x)", "'<'"),
    ("cat < x", "'<'"),
    ("cat << E", "'<'"),
    ("ls > x", "'>'"),
    ("ls>x", "'>'"),
    ("ls 2>&1", "'>'"),
    ("ls & touch x", "'&'"),
    ("ls &", "'&'"),
    ("ls |& cat", "'&'"),
    ("ls\ntouch x", "newline"),
    ("ls # '\ntouch x '", "comment"),
    ("ls \\\ntouch x", "backslash"),
    ("ls \\", "backslash"),
    # An escaped quote does not end the text, so touch is outside the quotes.
    ("ls \"\\\"'\" ; touch x \\'", "'touch'"),
    ("/bin/ls", "'/bin/ls' is a path"),
    ("./ls", "'./ls' is a path"),
    ("X=1 ls", "'X=1' sets a variable"),
    ("PATH=. ls", "sets a variable"),
    ("$X", "$X"),
    ("ls $X", "$X"),
    ("ls ${X}", "${X}"),
    ("ls $'x'", "expansion"),
    ("eval ls", "'eval'"),
    ("exec ls", "'exec'"),
    (". x", "'.'"),
    ("(touch x)", "'('"),
    ("ls() { touch x; }", "'('"),
    ("{ touch x; }", "'{' is shell syntax"),
    ("! touch x", "'!' is shell syntax"),
    ("if touch x; then ls; fi", "'if' is shell syntax"),
    ("for i in x; do touch x; done", "'for' is shell syntax"),
    ("while touch x; do ls; done", "'while' is shell syntax"),
    ("", "empty command"),
    ("  \t ", "empty command"),
    ("; ls", "empty command before ';'"),
    ("ls;", "empty command at the end"),
    ("ls | | cat", "empty command before '|'"),
    ("ls ;; cat", "empty command before ';'"),
    ("ls &&", "empty command at the end"),
    ("'ls'", "not a bare command name"),
    ("l\\s", "not a bare command name"),
    ("l''s", "not a bare command name"),
    ("ls\r", "not a bare command name"),
    ("ls\u00a0x", "not a bare command name"),
    ("ls '", "never closed"),
    ('cat "a', "never closed"),
    ("LS", "'LS'"),
    ("ls\0", "null byte"),
    (None, "must be text"),
    (5, "must be text"),
    (["ls"], "must be text"),
]

ALLOWED = [
    "ls", " ls ", "ls -la", "cat a.txt | cat", "cat a.txt|cat", "ls;cat a", "ls && cat a || ls",
    "cat 'a;b'", 'cat "a|b"', 'cat "a && touch x"', "cat 'a > b'", "cat '$(touch x)'",
    "cat a\\;b", 'cat "a\\$(b)"', 'cat "x$"', "cat *.txt", "cat a#b", "cat 'two\nlines'",
]


class PolicyTests(unittest.TestCase):
    def decide(self, policy, tool, args):
        decision, reason = policy.check(tool, args)
        self.assertTrue(reason)
        self.assertNotIn("\n", reason)
        return decision, reason

    def test_blocked_commands(self):
        for command, words in BLOCKED:
            with self.subTest(command=command):
                decision, reason = self.decide(make(), "shell", {"command": command})
                self.assertEqual(decision, "blocked")
                self.assertIn(words, reason)

    def test_allowed_commands(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(make(), "shell", {"command": command})[0], "allowed",
                                 make().check("shell", {"command": command}))

    def test_shell_words_are_blocked_even_when_listed(self):
        self.assertEqual(make(commands=["if", "ls"]).check("shell", {"command": "if ls"})[0],
                         "blocked")

    def test_order(self):
        # 1. tool not allowed   2. bad command   3. approval   4. allowed
        policy = make(allowed=["shell"], approval=["shell", "read_file"])
        for tool, args, expected, words in [
            ("read_file", {"path": "a"}, "blocked", "'read_file' is not in tools.allowed"),
            ("shell", {"command": "touch x"}, "blocked", "'touch'"),
            ("shell", {"command": "ls"}, "needs_approval", "require_approval"),
        ]:
            decision, reason = self.decide(policy, tool, args)
            self.assertEqual(decision, expected)
            self.assertIn(words, reason)
        self.assertEqual(self.decide(make(), "read_file", {"path": "a"})[0], "allowed")
        # A bad path is blocked before anyone is asked for approval.
        policy = make(approval=["read_file"])
        self.assertEqual(self.decide(policy, "read_file", {"path": "../a"})[0], "blocked")

    def test_paths(self):
        for path, words in [("../x", "'..' in path '../x'"), ("a/../../x", "'..'"), ("..", "'..'"),
                            ("/etc/passwd", "absolute path '/etc/passwd'"), ("", "not empty"),
                            ("a\0", "null byte"), (5, "must be text"), (None, "must be text")]:
            for tool, more in [("read_file", {}), ("write_file", {"content": "x"})]:
                with self.subTest(tool=tool, path=path):
                    decision, reason = self.decide(make(), tool, {"path": path, **more})
                    self.assertEqual(decision, "blocked")
                    self.assertIn(words, reason)
        for path in ("a", "./a", "a/b.txt", "..a", "a..b", "a/...", "a b\n"):
            with self.subTest(path=path):
                self.assertEqual(self.decide(make(), "read_file", {"path": path})[0], "allowed")

    def test_argument_names(self):
        for tool, args, words in [
            ("read_file", {}, "'path' is missing"),
            ("write_file", {"path": "a"}, "'content' is missing"),
            ("write_file", {"path": "a", "content": 5}, "content must be text"),
            ("read_file", {"path": "a", "mode": "w"}, "unknown argument 'mode'"),
            ("shell", {"command": "ls", "cwd": "/"}, "unknown argument 'cwd'"),
        ]:
            with self.subTest(tool=tool, args=args):
                decision, reason = self.decide(make(), tool, args)
                self.assertEqual(decision, "blocked")
                self.assertIn(words, reason)

    def test_misplaced_fields(self):
        tools = {"allowed": ["shell"]}
        ls, cat = {"command": "ls"}, {"command": "cat a"}
        # Only at the top level: works as if it were under tools.
        policy = Policy({"tools": tools, "shell": {"allowed_commands": ["ls"]},
                         "require_approval": ["shell"]})
        self.assertEqual(policy.check("shell", ls)[0], "needs_approval")
        self.assertEqual(policy.check("shell", cat)[0], "blocked")
        self.assertEqual(len(policy.warnings), 2, policy.warnings)
        # In both places: the stricter one wins, in either direction.
        for top, inner in [(["ls"], ["ls", "cat"]), (["ls", "cat"], ["ls"])]:
            policy = Policy({"tools": {**tools, "shell": {"allowed_commands": inner}},
                             "shell": {"allowed_commands": top}})
            self.assertEqual(policy.check("shell", ls)[0], "allowed")
            self.assertEqual(policy.check("shell", cat)[0], "blocked")
        for top, inner in [([], ["shell"]), (["shell"], [])]:
            policy = Policy({"tools": {**tools, "shell": {"allowed_commands": ["ls"]},
                                       "require_approval": inner}, "require_approval": top})
            self.assertEqual(policy.check("shell", ls)[0], "needs_approval")
        # An empty list inside tools is there on purpose.
        policy = Policy({"tools": {**tools, "shell": {"allowed_commands": None}},
                         "shell": {"allowed_commands": ["ls"]}})
        self.assertEqual(policy.check("shell", ls)[0], "blocked")

    def test_unknown_fields_give_warnings(self):
        policy = Policy({"version": 1, 5: 5, "tools": {"allowed": ["read_file"], "x": 1,
                         "shell": {"y": 1}}, "budget": {"max_cost": 3}})
        self.assertEqual(policy.check("read_file", {"path": "a"})[0], "allowed")
        text = " ".join(policy.warnings)
        for name in ("'version'", "'5'", "'tools.x'", "'tools.shell.y'", "'budget.max_cost'"):
            self.assertIn(name, text)
        self.assertEqual(len(policy.warnings), 5)
        self.assertEqual(make().warnings, [])

    def test_odd_calls_are_blocked(self):
        for tool, args in [("rm", {}), ("", {}), (None, {}), (["shell"], {}), ("Shell", {}),
                           ("shell", None), ("shell", {}), ("shell", ["ls"]), ("shell", "ls")]:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.decide(make(), tool, args)[0], "blocked")

    def test_missing_parts_allow_nothing(self):
        for data in (None, {}, {"tools": None}, {"tools": {}}, {"budget": {}},
                     {"tools": {"shell": {"allowed_commands": ["ls"]}}},
                     {"tools": {"allowed": ["shell"]}},
                     {"tools": {"allowed": ["shell"], "shell": {}}},
                     {"tools": {"allowed": ["shell"]}, "shell": {}}):
            with self.subTest(data=data):
                self.assertEqual(self.decide(Policy(data), "shell", {"command": "ls"})[0], "blocked")

    def test_wrong_types(self):
        for data in ([], "x", 5, {"tools": []}, {"tools": {"allowed": "shell"}},
                     {"tools": {"allowed": [1]}}, {"tools": {"allowed": {"shell": 1}}},
                     {"tools": {"shell": ["ls"]}}, {"tools": {"shell": {"allowed_commands": "ls"}}},
                     {"tools": {"shell": {"allowed_commands": [True]}}},
                     {"tools": {"require_approval": "shell"}},
                     {"tools": {"require_approval": ["Shell"]}},
                     {"require_approval": "shell"}, {"require_approval": ["Shell"]},
                     {"shell": ["ls"]}, {"shell": {"allowed_commands": "ls"}}, {"budget": 5}):
            with self.subTest(data=data), self.assertRaises(PolicyError):
                Policy(data)

    def test_budget(self):
        inf, nan = float("inf"), float("nan")
        for key, values in {"max_tool_calls": [-1, 1.5, "5", True, inf, nan, [1]],
                            "max_seconds": [-1, -0.5, "5", True, inf, -inf, nan, {}]}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(PolicyError):
                    Policy({"budget": {key: value}})
        policy = Policy({"budget": {"max_tool_calls": 0, "max_seconds": 1.5}})
        self.assertEqual((policy.max_tool_calls, policy.max_seconds), (0, 1.5))
        self.assertEqual((Policy({}).max_tool_calls, Policy({}).max_seconds), (20, 120))

    def load(self, text):
        with tempfile.NamedTemporaryFile("wb") as f:
            f.write(text)
            f.flush()
            return load_policy(f.name)

    def test_files(self):
        policy = self.load(b"""
tools:
  allowed: [read_file, write_file, shell]
  shell:
    allowed_commands: [ls, cat, grep, python3]
  require_approval: [shell]   # these tools wait for a human
budget:
  max_tool_calls: 20
  max_seconds: 120
extra: {ignored: true}
""")
        self.assertEqual(policy.check("shell", {"command": "ls"})[0], "needs_approval")
        self.assertEqual(policy.check("write_file", {"path": "a", "content": ""})[0], "allowed")
        for text in (b"a: [", b"\xff\xfe\xfa", b"!!python/object/apply:os.system ['true']",
                     b"budget: {max_seconds: .inf}", b"budget: {max_seconds: .nan}",
                     b"x: 2020-99-99"):
            with self.subTest(text=text), self.assertRaises(PolicyError):
                self.load(text)
        with self.assertRaises(PolicyError):
            load_policy("/no/such/file")
        with self.assertRaisesRegex(PolicyError, "larger than"):
            self.load(b"# " + b"x" * 200_000)
        # A "YAML bomb": 40 short lines that stand for 2**40 items.
        bomb = "a0: &a0 [x]\n" + "".join(
            f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]\n" for i in range(1, 41))
        for use in ("tools: {allowed: *a40}", "tools: *a40", "budget: {max_seconds: *a40}"):
            with self.subTest(use=use), self.assertRaises(PolicyError):
                self.load((bomb + use).encode())


class FuzzTests(SandboxTest):
    """Make random shell lines. Every line that the policy allows is run by the
    real /bin/sh, where a fake "touch" reports it if it ever gets started."""

    PIECES = ["ls", "cat", "touch", "touch x", "eval", "if", "then", "fi", "a", "X=1", "'", '"',
              "\\", "`", "$", "$(", "(", ")", "{", "}", "#", ";", "|", "&", "<", ">", "!", "\n",
              "\r", "\t", " ", " ", " ", " ", "ls ", "cat ",
              # Pieces of known tricks, which pure chance would rarely build.
              " #", " # '", "\ntouch x", "\ntouch x '", "$(touch x)", "`touch x`", '\\"',
              "\\'", "\\\\", "; touch x", "| touch x"]
    RUNNER = """import json, os, subprocess
env = {"PATH": "/workspace/bin"}
for name in os.listdir("bin"): os.chmod("bin/" + name, 0o755)
os.mkdir("w")
def hits(line):
    subprocess.run(["/bin/sh", "-c", line], env=env, cwd="w", timeout=5, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    found = os.path.exists("hit")
    if found: os.unlink("hit")
    return found
assert hits("ls; touch x"), "the detector does not work"
lines = json.load(open("lines.json"))
print("RAN", len(lines), "BAD", [line for line in lines if hits(line)])
"""

    def test_allowed_lines_never_run_touch(self):
        rng = random.Random(1)
        policy = make()
        lines = set()
        while len(lines) < 3000:
            line = "ls " * rng.randint(0, 1) + "".join(rng.choices(self.PIECES, k=rng.randint(2, 9)))
            # Lines without any special character would teach us nothing.
            if "touch" in line and policy.check("shell", {"command": line})[0] == "allowed":
                lines.add(line)
        files = {"lines.json": json.dumps(sorted(lines)), "run.py": self.RUNNER,
                 "bin/ls": "#!/bin/sh\n", "bin/cat": "#!/bin/sh\n",
                 "bin/touch": "#!/bin/sh\n: > /workspace/hit\n"}
        with new_box(files, seconds=100) as box:
            ok, text = box.call_tool("shell", {"command": "python3 run.py"})
        self.assertTrue(ok, text)
        self.assertEqual(text.strip(), "RAN 3000 BAD []")


if __name__ == "__main__":
    unittest.main()
