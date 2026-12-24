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
