"""Behavioural tests for the store-write-cat gate (guard-1451: subprocess, not import).

These run the gate the way the hook runs it -- a real process, a real JSON
payload on stdin -- because an import-level test cannot see the wrapper, the
stdin contract, or the fail-open path, which is where this shape has actually
broken before.

The predicate cases below use the two MEASURED incident command shapes (guard-2455:
foxtrot g-001-02, a producer SyntaxError; bravo g-115-3346, a compound call refused by
guard-580 so its heredoc never ran), plus the near misses that must stay allowed.
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

GATE = SCRIPT_DIR / "store-write-cat-gate.py"


def _run(payload):
    return subprocess.run(
        [sys.executable, str(GATE)], input=json.dumps(payload),
        capture_output=True, text=True)


def _payload(text, tool="Bash"):
    return {"tool_name": tool, "tool_input": {"command": text}}


def test_gate_never_exits_nonzero_even_on_garbage():
    """Fail-open contract: the gate must never break the calling tool."""
    r = subprocess.run([sys.executable, str(GATE)], input="not json",
                       capture_output=True, text=True)
    assert r.returncode == 0


def test_unrelated_tool_is_approved_untouched():
    r = _run(_payload("anything", tool="SomeOtherTool"))
    assert r.returncode == 0
    assert r.stdout.strip() in ("", "{}") or "deny" not in r.stdout.lower()


def test_override_token_bypasses_before_the_predicate_runs():
    """The override must short-circuit ahead of decide(), so it works even
    while decide() is an unimplemented stub. If this ever fails, the ordering
    in the gate's main() was changed and the escape hatch is dead."""
    r = _run(_payload("whatever STORE_WRITE_CAT_OVERRIDE whatever"))
    assert r.returncode == 0
    assert "deny" not in r.stdout.lower()


def _denied(text):
    r = _run(_payload(text))
    assert r.returncode == 0
    return "deny" in r.stdout.lower()


FOXTRAT = (
    "py -3 -c \"import x; x.build('it's broken')\" > /tmp/newdesc.txt\n"
    "bash core/scripts/aspirations-update-goal.sh --source world g-115-3102 description "
    "\"$(cat /tmp/newdesc.txt)\""
)
BRAVO = (
    "bash core/scripts/aspirations-update-goal.sh --source world g-001-02 description "
    "\"$(cat addendum.txt)\""
)
GOOD = (
    "F=g-1-desc.txt; test -s $F || exit 1; grep -q SENTINEL-ONE $F || exit 1; "
    "bash core/scripts/aspirations-update-goal.sh g-1 description \"$(cat $F)\""
)


def test_foxtrot_incident_shape_is_refused():
    assert _denied(FOXTRAT)


def test_bravo_incident_shape_is_refused():
    assert _denied(BRAVO)


def test_deny_names_the_three_line_fix():
    r = _run(_payload(FOXTRAT))
    assert "test -s" in r.stdout and "grep -q" in r.stdout


def test_both_assertions_present_is_allowed():
    assert not _denied(GOOD)


def test_test_s_alone_does_not_satisfy_the_gate():
    t = ("test -s x.txt || exit 1\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert _denied(t)


def test_sentinel_grep_alone_does_not_satisfy_the_gate():
    t = ("grep -q SENT x.txt || exit 1\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert _denied(t)


def test_assertion_on_a_different_file_does_not_satisfy_the_gate():
    t = ("test -s other.txt && grep -q SENT other.txt\n"
         "bash core/scripts/wm-set.sh k \"$(cat x.txt)\"")
    assert _denied(t)


def test_assertion_after_the_write_does_not_satisfy_the_gate():
    t = ("bash core/scripts/wm-set.sh k \"$(cat x.txt)\"\n"
         "test -s x.txt && grep -q SENT x.txt")
    assert _denied(t)


def _with_check(pattern):
    return (f"test -s x.txt || exit 1; grep -qF {pattern} x.txt || exit 1; "
            "bash core/scripts/wm-set.sh k \"$(cat x.txt)\"")


def test_a_phrase_of_the_text_as_check_word_is_refused():
    """The check word is typed into the command, so words of a free text must not be it."""
    for pattern in ('"the owl asked"', "'the owl asked'", "'it's late'", "owl.*", "a;b", "$W", '"$W"',
                    "-owl", "-- -owl", "''", "owl_night"):
        assert _denied(_with_check(pattern)), pattern


def test_a_plain_word_beside_a_phrase_does_not_satisfy_the_gate():
    for phrase in ("'the owl asked'", "'it's late'"):
        assert _denied(f"grep -q {phrase} x.txt; " + _with_check("owl")), phrase


def test_one_plain_word_is_allowed_in_any_language_and_quoted_or_not():
    for pattern in ("owl", "owl-7", "7", "Eule", "Käuzchen", "夜枭", "'owl'", '"owl"', "-- owl"):
        assert not _denied(_with_check(pattern)), pattern


def test_deny_and_rule_ask_for_a_word_and_never_for_a_sentinel_of_the_content():
    deny = json.loads(_run(_payload(_with_check("'the owl asked'"))).stdout)
    rule = (SCRIPT_DIR.parents[1] / ".claude/rules/store-write-payload-assertion.md").read_text(encoding="utf-8")
    for text in (json.dumps(deny), rule):
        assert "grep -q WORD FILE" in text
        assert "letters, digits and hyphens" in text
        assert "<sentinel" not in text


def test_redirect_form_is_refused_too():
    assert _denied("bash core/scripts/meta-set.sh k \"$(<x.txt)\"")


def test_backtick_form_is_refused_too():
    assert _denied("bash core/scripts/meta-set.sh k `cat x.txt`")


def test_non_store_command_with_cat_substitution_is_allowed():
    assert not _denied("echo \"$(cat x.txt)\"")
    assert not _denied("bash core/scripts/session-signal-set.sh loop-active \"$(cat x.txt)\"")


def test_store_wrapper_without_cat_substitution_is_allowed():
    assert not _denied("bash core/scripts/aspirations-update-goal.sh g-1 status pending")
    assert not _denied("bash core/scripts/goal-field-append.sh g-1 progress_note M --value-file x.txt")


def test_wrapper_list_names_only_scripts_that_exist():
    from _store_write_cat_predicate import STORE_WRITE_WRAPPERS
    # the family x verb product names scripts that may not exist; the explicit tail must
    missing_core = [n for n in ("goal-field-append.sh", "goal-precondition-set.sh", "board-post.sh",
                                "peer-board-post.sh", "meta-set.sh", "wm-set.sh", "wm-append.sh",
                                "reasoning-bank-add.sh", "guardrails-add.sh", "aspirations-add-goal.sh",
                                "aspirations-update-goal.sh", "tree-update.sh")
                    if not (SCRIPT_DIR / n).exists()]
    assert not missing_core, missing_core
    assert {"aspirations-update-goal.sh", "reasoning-bank-add.sh", "wm-set.sh"} <= STORE_WRITE_WRAPPERS


def test_decide_never_raises_on_odd_input():
    from _store_write_cat_predicate import decide
    for t in ("", "$(cat", "`cat", None, "$(<)", "wm-set.sh $(cat \"", "\x00" * 50):
        decide(t)


# : three notes from the approval of the change before this one.

def _beside_plain(check):
    """A plain one-word check of x.txt, a second check beside it, then the write."""
    return f"{check}; " + _with_check("owl")


def test_a_phrase_check_in_any_grep_spelling_beside_a_plain_one_is_refused():
    for spelling in ("egrep", "fgrep", "zgrep", "/bin/egrep"):
        assert _denied(_beside_plain(f"{spelling} -q 'the owl asked' x.txt")), spelling


def test_a_phrase_with_a_separator_beside_a_plain_check_is_refused():
    """A stray quote mark ends the quotes and the shell runs what follows the separator."""
    for phrase in ("'it's; done'", "'don't | stop'", "'it's & co'", "'it's; don't'", "it's; done'",
                   "'James' book; x'", '"a\\"; b"', '"the "best"; one"', "a\\;b"):
        for spelling in ("grep", "egrep"):
            assert _denied(_beside_plain(f"{spelling} -q {phrase} x.txt")), (spelling, phrase)


def test_a_broken_phrase_is_refused_on_any_line_and_after_other_greps():
    for check in ("grep -q owl other.txt; grep -q 'James' book; x' x.txt",
                  "echo start\ngrep -q 'it's; done' x.txt\necho done"):
        assert _denied(_beside_plain(check)), check


def test_a_separator_phrase_as_the_only_check_is_refused_as_a_phrase():
    r = _run(_payload(_with_check("'a;b'")))
    assert "more than one plain word" in r.stdout


def test_a_grep_of_another_file_does_not_count_against_the_write():
    for other in ('grep -q "it\'s" other.txt', "grep -qE 'a|b' other.txt", 'grep -q foo"$bar" other.txt',
                  "grep -q owl other.txt # it's fine; really",
                  'grep -q owl other.txt || echo "grep didn\'t match; see x.txt"',
                  "grep -q 'the owl asked' old-x.txt", "grep -q 'the owl asked' .x.txt",
                  "git log --grep='a;b' -- x.txt", "pgrep -f x.txt"):
        assert not _denied(_beside_plain(other)), other


def test_the_same_file_spelled_with_a_path_or_attached_to_an_option_is_still_judged():
    for check in ("grep -q 'the owl asked' ./x.txt", "grep -fx.txt other.txt", "grep -qfx.txt other.txt"):
        assert _denied(_beside_plain(check)), check


def test_another_grep_spelling_alone_is_not_the_check():
    for spelling in ("egrep", "fgrep", "zgrep"):
        t = f"test -s x.txt; {spelling} -q owl x.txt; bash core/scripts/wm-set.sh k \"$(cat x.txt)\""
        assert _denied(t), spelling


def test_a_word_of_any_script_keeps_its_marks():
    """Hindi, Thai and Persian words carry combining marks or a joiner between their letters."""
    for word in ("\u0928\u092e\u0938\u094d\u0924\u0947", "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35",
                 "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", "Ka\u0308uzchen"):
        assert not _denied(_with_check(word)), word
    assert _denied(_with_check("'\u0928\u092e \u0938\u094d'"))
    assert _denied(_with_check("\u0301owl"))


def test_honest_forms_of_the_check_are_allowed():
    for check in ("grep -q owl -- x.txt", "grep -q owl < x.txt", "grep -q owl <x.txt",
                  "grep -m 1 -q owl x.txt", "grep -qm 1 owl x.txt",
                  "grep --color=never -q owl x.txt", "grep -q owl < x.txt 2>/dev/null",
                  "grep --max-count=1 -q owl x.txt", "grep -q owl x.txt 2>/dev/null"):
        t = f"test -s x.txt || exit 1; {check} || exit 1; bash core/scripts/wm-set.sh k \"$(cat x.txt)\""
        assert not _denied(t), check


def test_a_form_that_reads_something_else_is_still_refused():
    for check in ("grep -q owl <<< x.txt", "grep -q -- x.txt", "grep -q -A 2 < x.txt", "grep -q -A 2 owl x.txt",
                  "grep -q owl < x.txt other.txt",
                  # a second file: the grep passes when either one holds the word
                  "grep -q owl -- x.txt other.txt", "grep -q -m 1 owl x.txt other.txt",
                  "grep -qA 2 owl x.txt other.txt", "grep -q --color=never owl x.txt other.txt",
                  "grep -q --max-count=1 owl -- x.txt other.txt"):
        t = f"test -s x.txt || exit 1; {check}; bash core/scripts/wm-set.sh k \"$(cat x.txt)\""
        assert _denied(t), check


def test_a_refused_check_names_the_wanted_form():
    r = _run(_payload(_with_check("owl extra.txt")))
    assert "grep -q WORD x.txt" in r.stdout


# , second review round: a text the command writes itself says "grep"
# and holds an apostrophe later on its line (foxtrot, review comment 8046116044).

def test_a_written_text_that_says_grep_and_holds_an_apostrophe_is_allowed():
    """The walk stops at the end of the line: the text below the grep is no command."""
    t = ("cat > x.txt <<'EOF'\n"
         "The owl gate is done: the grep doesn't stop at a pipe.\n"
         "EOF\n"
         "test -s x.txt || exit 1; grep -q owl x.txt || exit 1\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert not _denied(t)


def test_a_comment_line_that_says_grep_with_an_apostrophe_is_allowed():
    t = ("cat > x.txt <<'EOF'\n"
         "The owl gate is done: the gate is closed.\n"
         "EOF\n"
         "# grep it first, don't guess\n"
         "test -s x.txt || exit 1; grep -q owl x.txt || exit 1\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert not _denied(t)


def test_a_written_text_quoting_a_grep_of_the_file_is_not_the_check():
    """A text may name the file or quote a check; the words in it are not commands."""
    t = ("cat > x.txt <<'EOF'\n"
         "Run: test -s x.txt && grep -q owl x.txt, then post it.\n"
         "EOF\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert _denied(t)


def test_a_script_written_by_a_heredoc_with_its_own_check_keeps_passing():
    """The heredoc wrote the script, not the check: the check itself stands in the command."""
    t = ("cat > run-check.sh <<'EOF'\n"
         "#!/bin/sh\ngrep -q owl x.txt || exit 1\n"
         "EOF\n"
         "test -s x.txt || exit 1; grep -q owl x.txt || exit 1\n"
         "bash core/scripts/board-post.sh --channel coordination \"$(cat x.txt)\"")
    assert not _denied(t)
