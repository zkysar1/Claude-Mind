#!/usr/bin/env python3
"""The Bash path hook reads cp / mv / install operands as the shell splits them.

g-378-17900. Three regexes over bare path characters read these verbs. A quoted
operand is not made of bare path characters, so, each measured through the hook:

  * "cp 'A' 'B'" named no target: a copy to a place the hook refuses passed;
  * "cp -p 'A' 'B'" named the SOURCE: copying another agent's file OUT drew the
    cross-agent write advisory, and copying one in from outside was denied;
  * "mv A B" at the end of a line named the first word of the NEXT line.

A helper that builds commands quotes every operand, so there the quoted form is
the common one. A comment is not command text either: the apostrophe in one hid
the write on the line after it.

Every verdict pin is paired with the same command turned round (guard-4166).
Where the text does not say what is written, the reading is "no target", never
the operand before it.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASH_HOOK = Path(__file__).resolve().parents[1] / "bash-path-resolution-hook.py"
SID = "sid-g37817900"


def _load_hook():
    spec = importlib.util.spec_from_file_location("_bash_path_hook", str(BASH_HOOK))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HOOK = _load_hook()

# (command, the write targets it names)
READS = [
    # quoted operands, alone, behind flags, and joined to a bare part
    ("cp 'a/x' 'b/y'", ["cp b/y"]),
    ('cp "a/x" "b/y"', ["cp b/y"]),
    ("cp -p 'a/x' 'b/y'", ["cp b/y"]),
    ("cp --preserve=mode -- 'a/x' 'b/y'", ["cp b/y"]),
    ("cp -- 'a' '-b'", ["cp -b"]),
    ("mv 'a/x' b/'y'", ["mv b/y"]),
    ("install -Dm644 'a/x' 'b/y'", ["install b/y"]),
    ("cp 'C:/a/x' C:/b/y", ["cp C:/b/y"]),
    ("cp 'a' 'b' 'c' 'd/'", ["cp d/"]),
    ("cp 'a;x' 'b'", ["cp b"]),
    ("cp - 'b'", ["cp b"]),
    ('bash -c "cp \'a\' \'b\'"', ["cp b"]),
    # an option after the operands, with the value it takes
    ("cp 'a' 'b' -v", ["cp b"]),
    ("cp 'a' 'b' -S .bak", ["cp b"]),
    ("mv 'a' 'b' -S .bak", ["mv b"]),
    ("install 'a' 'b' -S .bak", ["install b"]),
    ("install 'a' 'b' -m 644", ["install b"]),
    ("install 'a' 'b' -g wheel", ["install b"]),
    ("install 'a' 'b' -o root", ["install b"]),
    ("install -oroot 'a' 'b'", ["install b"]),  # the t in root is not -t
    ("cp 'a' 'b' --suffix .bak", ["cp b"]),
    ("cp --suffix=.bak 'a' 'b'", ["cp b"]),
    ("install 'a' 'b' --mode 644", ["install b"]),
    ("install 'a' 'b' --group wheel", ["install b"]),
    ("install 'a' 'b' --owner root", ["install b"]),
    ("install 'a' 'b' --strip-program strip", ["install b"]),
    # a destination an option names
    ("cp -t 'd' 'a' 'b'", ["cp d"]),
    ("cp -rt 'd' 'a'", ["cp d"]),
    ("cp -td 'a' 'b'", ["cp d"]),
    ("mv --target-directory='d' 'a' 'b'", ["mv d"]),
    ("mv --target-directory 'd' 'a' 'b'", ["mv d"]),
    ("install -d 'a' 'b'", ["install a", "install b"]),
    ("install --directory 'a'", ["install a"]),
    ("cp -d 'a' 'b'", ["cp b"]),  # only install makes directories with -d
    # where the command ends
    ("mv a b\necho c", ["mv b"]),
    ("cp 'a' \\\n  'b'", ["cp b"]),
    ("cp 'a' 'b' \\\n  -v", ["cp b"]),
    ("cp 'a' 'b' && mv 'c' 'd'; install 'e' 'f'", ["cp b", "mv d", "install f"]),
    ("( cp 'a' 'b' )", ["cp b"]),
    ("x=$(cp 'a' 'b')", ["cp b"]),
    ("find . -exec cp {} 'd' \\; -print", ["cp d"]),
    ("cp 'a' 'b' 2>/dev/null", ["cp b"]),
    ("cp 'a' 'b' >log 2>&1", ["cp b", "redirect log"]),
    ("cp 2>&1 'a' 'b'", ["cp b"]),  # a redirect may come first
    ("cp &>log 'a' 'b'", ["cp b"]),
    ("cp >|log 'a' 'b'", ["cp b", "redirect log"]),
    ("sudo /bin/cp 'a' 'b'", ["cp b"]),
    # a file name that holds a verb
    ("echo x > install.log", ["redirect install.log"]),
    ("dd if=a of=b", ["dd b"]),
    # a comment, and a # that starts none
    ("true\n# it's a note\necho x > 'c'", ["redirect c"]),
    ("cp 'a' 'b'  # the author's copy\necho x > 'c'", ["cp b", "redirect c"]),
    ("mkdir 'd'  # not/a/target", ["mkdir d"]),
    ("echo a#b > c", ["redirect c"]),
]

NO_TARGET = [
    # the text does not say where the copy goes
    "cp 'a' \"$D/x\"",
    "cp 'a' 'b' $D",
    "cp 'a' 'b' c/*",
    "cp 'a' 'b' $(dirname c)",
    "cp 'a' 'b' `dirname c`",
    "cp 'a' 'b' <(echo c)",
    "cp 'a' 'b' 'c",
    "cp 'a' 'b' c#d",
    # nothing is copied, or not on this machine
    "cp 'a'",
    "cp 'a' 'b' -t",
    "java -cp 'a.jar' 'b.Main' 'c'",
    "echo \"cp 'a' 'b'\"",
    "git commit -m \"first mv a b; then the rest\"",
    "# cp 'a' 'b'",
    "docker exec c1 cp 'a' 'b'",
    "ssh h \"cp 'a' 'b'\"",
]


class Readings(unittest.TestCase):
    def assert_reads(self, cmd, expected):
        with self.subTest(cmd=cmd):
            targets, _ = HOOK.extract_targets(cmd)
            self.assertEqual([f"{verb} {path}" for verb, path in targets], expected)

    def test_the_target_is_what_the_command_writes_to(self):
        for cmd, expected in READS:
            self.assert_reads(cmd, expected)

    def test_no_target_is_named_when_the_text_does_not_name_one(self):
        for cmd in NO_TARGET:
            self.assert_reads(cmd, [])


class Verdicts(unittest.TestCase):
    """The hook as it runs: a subprocess, a stdin payload and a bound agent."""

    OWN = f"agents/alpha/temp/scratch/{SID}/x.md"
    OTHER = f"agents/charlie/temp/scratch/{SID}/x.md"
    OUTSIDE = "/nonexistent-root-g37817900/x.md"
    SCRATCHPAD = f"/tmp/claude-0/-project/{SID}/scratchpad/x.md"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="copyops-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("alpha", "charlie"):
            agent_dir = self.root / "agents" / name
            (agent_dir / "temp" / "scratch" / SID).mkdir(parents=True)
            (agent_dir / "local-paths.conf").write_text(
                f"WORLD_PATH={self.root}/ext-world\nMETA_PATH={self.root}/ext-meta\n",
                encoding="utf-8")
        for name in ("ext-world", "ext-meta"):
            (self.root / name).mkdir()

    def verdict(self, cmd):
        env = dict(os.environ, PROJECT_ROOT=str(self.root), MIND_AGENT="alpha")
        payload = {"tool_name": "Bash", "session_id": SID, "tool_input": {"command": cmd}}
        p = subprocess.run([sys.executable, str(BASH_HOOK)], input=json.dumps(payload),
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        if not p.stdout.strip():
            return "silent"
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]

    def assert_only_the_destination_counts(self, place, verdict):
        for copy in ("cp '{}' '{}'", 'cp "{}" "{}"', "cp -p -- '{}' '{}'",
                     "mv '{}' '{}'", "install -m 644 '{}' '{}'"):
            with self.subTest(copy=copy, into=place):
                self.assertEqual(self.verdict(copy.format(self.OWN, place)), verdict)
            with self.subTest(copy=copy, out_of=place):
                self.assertEqual(self.verdict(copy.format(place, self.OWN)), "silent")

    def test_a_copy_outside_every_root_is_denied(self):
        self.assert_only_the_destination_counts(self.OUTSIDE, "deny")

    def test_a_copy_into_the_harness_scratchpad_is_denied(self):
        self.assert_only_the_destination_counts(self.SCRATCHPAD, "deny")

    def test_a_copy_into_another_agents_dir_is_advised(self):
        self.assert_only_the_destination_counts(self.OTHER, "allow")


if __name__ == "__main__":
    unittest.main()
