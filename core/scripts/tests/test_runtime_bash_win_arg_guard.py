"""bash_cmd's win32 argv-corruption guard (, guard-5633).

On Windows the MSYS runtime re-processes the raw command line (quote handling
plus glob/brace expansion) before argv reaches the program, and
subprocess.list2cmdline only quotes an argument that contains WHITESPACE. So a
whitespace-free argument carrying quotes or braces is silently altered:

  quotes -> argv TRUNCATION (the argument AND every following one are lost)
  braces -> value MANGLING  ('{a:b}' -> 'a:b'; '{a,b}' expands into two args)

A third class needs whitespace (g-115-11460): inside the quotes list2cmdline
adds, MSYS collapses each backslash PAIR to one, unless the run ends the value
or precedes a double quote (list2cmdline doubles exactly those).

  backslash run -> value COLLAPSE ('a\\\\b c' arrives as 'a\\b c')

The CORRUPTING / SAFE tables below are not hand-reasoned: every entry was
measured on Windows with an argv-echo script (0 false positives, 0 false
negatives over the 25 shapes, then over 14 backslash shapes on 2026-09-29).
They are kept as data so a future change to the predicate is checked against
observed behaviour rather than against intuition.

bash_cmd carries every one of these shapes (g-115-4284). The round-trip tests run
real bash with sys.platform forced to win32, so a Linux box runs them too.
"""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from _runtime_bash import bash_cmd, _win_arg_corrupts  # noqa: E402

B = "\\"  # ONE backslash; the backslash shapes below are built from it so each run length is explicit

# Measured to be altered in transit on win32.
CORRUPTING = [
    '{"title":"probe","priority":"LOW"}',  # the real-world case: JSON flag value
    '{"a":"b"}', 'a="b"', '"quoted"', 'x"y', '"', 'a"',
    "single'quote", "'sq'",
    '{a:b}', 'brace{x}', '{a,b}', 'a{b}c', '{x}',
    # : a backslash run inside a value that has whitespace
    "a" + B * 2 + "b c",              # pair + space: arrives as a\b c
    "a" + B * 2 + "b\tc",             # pair + tab
    B * 2 + "srv" + B + "my share",   # UNC + space: arrives as \srv\my share
    "x" + B * 2 + " y",               # pair directly before the space
    "a" + B * 3 + "b c",              # odd run: loses one
    "a" + B * 4 + "b c",              # halved
]

# Measured to survive unaltered. Whitespace is protective for BOTH classes,
# and the shell-ish punctuation here is deliberately NOT flagged -- an
# over-broad predicate is the failure guard-2860 warns about.
SAFE = [
    'plain', 'no-quotes-here', 'a=b', '--flag', '',
    'has space "q"', "has space 'q'", 'has {a} space', 'has {a,b} space',
    'back\\slash', 'tick`cmd`', 'dollar$VAR', 'semi;colon',
    'pipe|x', 'amp&x', 'paren(x)', 'gt>x', 'star*',
    # : backslash shapes measured intact
    "a" + B * 2 + "b",                    # pair, no whitespace: never quoted
    "a" + B + "b c", "a" + B + " b",      # a single backslash survives quoted
    "C:" + B + "dir name" + B * 2,        # a run that ENDS the value is doubled by list2cmdline
    "C:" + B + "dir name" + B,
    "a b" + B * 3,
    "a" + B * 2 + '"b c',                 # a run before a double quote is doubled too
]


@pytest.mark.parametrize("value", CORRUPTING)
def test_predicate_flags_every_measured_corrupting_shape(value):
    assert _win_arg_corrupts(value) is True, (
        f"{value!r} was measured to be corrupted in transit on Windows but the "
        f"predicate does not flag it — a false negative here restores the silent "
        f"corruption this guard exists to prevent."
    )


@pytest.mark.parametrize("value", SAFE)
def test_predicate_leaves_every_measured_safe_shape_alone(value):
    assert _win_arg_corrupts(value) is False, (
        f"{value!r} was measured to survive intact; flagging it would refuse a "
        f"call that works, which is the over-broad-predicate failure mode."
    )


def test_whitespace_is_protective_for_both_classes():
    """The single rule the predicate turns on: list2cmdline quotes on whitespace."""
    assert _win_arg_corrupts('{"a":"b"}') is True
    assert _win_arg_corrupts('{"a":"b"} x') is False
    assert _win_arg_corrupts('{a,b}') is True
    assert _win_arg_corrupts('{a,b} x') is False


def test_whitespace_is_what_exposes_a_backslash_run():
    """The mirror image: quoting is what collapses a backslash pair ()."""
    assert _win_arg_corrupts("a" + B * 2 + "b") is False
    assert _win_arg_corrupts("a" + B * 2 + "b c") is True


def _received(tmp_path, monkeypatch, *args, appended=()):
    """What a script receives when bash_cmd builds its argv on win32."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("MIND_BASH_ALLOW_UNSAFE_ARGS", raising=False)
    script = tmp_path / "echo argv.sh"
    script.write_bytes(b'for a in "$@"; do printf \'%s\\0\' "$a"; done\n')
    proc = subprocess.run(bash_cmd(script, *args) + list(appended), capture_output=True, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return [part.decode("utf-8") for part in proc.stdout.split(b"\0")[:-1]]


def test_every_measured_shape_arrives_byte_for_byte(tmp_path, monkeypatch):
    values = CORRUPTING + SAFE + ["tab" + chr(9) + "here", "two" + chr(10) + "lines" + chr(10),
                                  "caf" + chr(0xE9) + " " + chr(0x2014), "~home", "@file", "100%", "%b", "-n", "--"]
    assert _received(tmp_path, monkeypatch, *values) == values


def test_values_msys_would_cut_arrive_whole(tmp_path, monkeypatch):
    values = ["rb-1773", "content", "word " * 2000, "x" * 9000 + ' "q"']
    assert _received(tmp_path, monkeypatch, *values) == values


def test_the_inject_goal_call_arrives_as_its_8_arguments(tmp_path, monkeypatch):
    values = ["--target", "peer", "--inject-goal", '{"title":"probe","priority":"LOW"}',
              "--reason", "r", "--shared", "--dry-run"]
    assert _received(tmp_path, monkeypatch, *values) == values


def test_arguments_a_caller_appends_are_not_decoded(tmp_path, monkeypatch):
    extra = ["--dir", "C:" + B + "new" + B + "table"]
    assert _received(tmp_path, monkeypatch, "{a:b}", appended=extra) == ["{a:b}"] + extra


def test_a_command_line_windows_cannot_take_names_the_stdin_remedy(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("MIND_BASH_ALLOW_UNSAFE_ARGS", raising=False)
    with pytest.raises(ValueError) as exc:
        bash_cmd("x.sh", "word " * 8000)
    msg = str(exc.value)
    assert "input=payload" in msg and "guard-5633" in msg and "32767" in msg


@pytest.mark.skipif(sys.platform != "win32", reason="guard is win32-only by design")
def test_escape_hatch_allows_a_deliberate_caller_through(monkeypatch):
    monkeypatch.setenv("MIND_BASH_ALLOW_UNSAFE_ARGS", "1")
    argv = bash_cmd("core/scripts/x.sh", '{"a":"b"}')
    assert argv[-1] == '{"a":"b"}'


def test_safe_arguments_still_build_normally():
    argv = bash_cmd("core/scripts/x.sh", "--flag", "plain", "--other", "has space here")
    assert argv[1].endswith("core/scripts/x.sh")
    assert argv[-4:] == ["--flag", "plain", "--other", "has space here"]


def test_guard_does_not_disturb_guard_580_or_581(tmp_path):
    """argv[0] stays the resolved bash and the script keeps as_posix() form."""
    script = tmp_path / "sub" / "x.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    argv = bash_cmd(script, "ok")
    assert argv[0].lower().endswith("bash.exe") or argv[0].endswith("bash")
    assert "\\" not in argv[1], "guard-581: script path must be as_posix()"


def test_non_string_arguments_are_stringified_before_checking():
    argv = bash_cmd("x.sh", 7, 1.5)
    assert argv[-2:] == ["7", "1.5"]


# A fourth class is LENGTH (, measured on ZDS 2026-09-28): MSYS globs
# any word holding whitespace, one of ? * [ " ' ( ) { }, or a leading ~, and the
# glob cuts it to 8,186 CHARACTERS with argc unchanged and rc=0. A plain word with
# none of those arrived whole at 12,000; the same value on stdin arrived whole.
CUT = 8186


@pytest.mark.parametrize("value", [
    "word " * 2000,
    "a" * CUT + " b",
    "~" + "a" * CUT,
    "a" * CUT + "*",
    "(" + "a" * CUT,
])
def test_predicate_flags_a_value_msys_would_cut(value):
    assert len(value) > CUT
    assert _win_arg_corrupts(value)


@pytest.mark.parametrize("value", [
    "a" * 12000,
    ("a " * CUT)[:CUT],
])
def test_predicate_leaves_a_long_value_msys_delivers_whole(value):
    assert not _win_arg_corrupts(value)


def test_value_at_the_cut_still_builds_on_win32(monkeypatch):
    # Positive control (guard-4166): no refusal for a value MSYS delivers whole.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("MIND_BASH_ALLOW_UNSAFE_ARGS", raising=False)
    at_cut = ("a " * CUT)[:CUT]
    assert bash_cmd("x.sh", at_cut, "a" * 12000)[-2:] == [at_cut, "a" * 12000]
