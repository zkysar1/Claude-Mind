"""test_goal_field_append.py — goal-field-append safety invariants ().

The helper exists because ``aspirations-update-goal.sh <id> <field> <value>``
REPLACES the field, so every annotate-an-existing-record write is a hand-rolled
read-modify-write. Its whole value is in what it REFUSES, so that is what these
tests pin.

The pure helpers are tested DIRECTLY rather than through process exit codes.
A test that can only assert "rc=0 and something printed" is the weak-predicate
shape guard-2460 names — the destructive case it defends against also returns
rc=0 and prints a full record. Calling ``compose`` / ``verify_post`` /
``is_read_projected`` lets the assertions be about the invariant instead.

Tests:
  1. compose — PRE survives verbatim, no leading blank on an empty PRE, the
     sentinel round-trips so the idempotency check can see it.
  2. verify_post — the sig-40 property: a POST that contains the appended text
     and the sentinel but DROPPED the PRE is a FAILURE, not a success. That is
     the case a compare-against-your-own-construction check cannot catch.
  3. is_read_projected — the guard-1251 discriminator. The six-key default
     projection reads as projected; a record carrying an unprojected canary
     does not.
  4. Refusals through main(), with the subprocess layer stubbed: a projected
     read and a non-text (dict) field. Neither reaches a write.
  4b. A value that opens with '{' or '[' is appended as text (g-115-9103): the
     compose invariant that keeps it from ever parsing as JSON, and the append
     through a store that decodes the way the real encoders do.
  5. The shell wrapper's argv contract: an unknown flag and a missing
     positional both exit 2 rather than sliding a token into the value slot.

No test here writes to a goal store. The write path was exercised live against
g-115-4717 during implementation; these are the invariants that must not drift.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from aspirations import parse_value  # noqa: E402  (the encoder the update wrapper mirrors)


def _load():
    # goal-field-append.py is hyphenated — load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "goal_field_append", CORE_SCRIPTS / "goal-field-append.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GFA = _load()

WRAPPER = CORE_SCRIPTS / "goal-field-append.sh"


class _Res:
    """Stand-in for subprocess.CompletedProcess."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


# ── 1. compose ──────────────────────────────────────────────────────────────

def test_compose_preserves_pre_verbatim():
    pre = "original note\nwith a second line"
    out = GFA.compose(pre, "appended text", "m1")
    assert pre in out, "PRE must survive verbatim — this is the whole point of the helper"
    assert out.startswith(pre)


def test_compose_on_empty_pre_has_no_leading_blank():
    out = GFA.compose("", "first note", "m1")
    assert out.startswith("first note"), "an empty PRE must not produce a leading blank line"


def test_compose_separates_pre_from_text_with_a_blank_line():
    out = GFA.compose("pre", "post", "m1")
    assert "pre\n\npost" in out


def test_compose_sentinel_round_trips():
    # The idempotency check reads the sentinel back out of the STORED value, so
    # sentinel_for and compose must agree on its exact spelling.
    out = GFA.compose("pre", "text", "my-marker")
    assert GFA.sentinel_for("my-marker") in out


def test_compose_sentinel_is_marker_specific():
    out = GFA.compose("pre", "text", "marker-a")
    assert GFA.sentinel_for("marker-b") not in out, "a different marker must not read as already-appended"


# ── 1b. wrapped_marker_refusal — the double-wrap guard () ──────────
#
# The script owns the wrapping, but the convention is only ever VISIBLE in its
# wrapped form (inside a record), so callers reasonably pass the wrapped form
# back. That wrote `[appended:[appended:m]]` at rc=0 and broke the idempotency
# key: a retry with the BARE form finds its own sentinel and refuses, while a
# retry with the malformed form appends again.

def test_an_already_wrapped_marker_is_refused():
    msg = GFA.wrapped_marker_refusal("[appended:g-001-739-residual-bucket]")
    assert msg is not None, "the wrapped form must be refused, not silently double-wrapped"
    assert "g-001-739-residual-bucket" in msg, "the refusal must name the BARE token to use"


def test_a_wrapped_marker_missing_its_closing_bracket_is_still_refused():
    # The prefix is what identifies the shape; a truncated paste is still a paste.
    msg = GFA.wrapped_marker_refusal("[appended:half")
    assert msg is not None
    assert "'half'" in msg


def test_an_ordinary_marker_is_not_refused():
    """ANTI-VACUITY for the two above: the guard must not refuse everything."""
    assert GFA.wrapped_marker_refusal("g-001-847-double-wrap") is None


def test_a_marker_that_merely_CONTAINS_appended_is_not_refused():
    """The must-not-refuse case (guard-1106: test what an exclusion NEWLY excludes).

    A new refusal is only safe if it is narrower than it looks. These markers all
    carry the word — one even carries the full sentinel — but not as the PREFIX,
    so none of them is the paste this guard exists to catch.
    """
    for ok in (
        "appended-note",                     # starts with the word, not the sentinel
        "g-001-847-appended-twice",          # contains it mid-token
        "note-[appended:inner]",             # contains the sentinel, but not at position 0
        "[appendedx:m]",                     # near-miss prefix
    ):
        assert GFA.wrapped_marker_refusal(ok) is None, f"{ok!r} must NOT be refused"


def test_the_refusal_prefix_is_the_one_sentinel_for_uses():
    """The two must not drift: a refusal keyed on a different literal than the
    wrapper writes would refuse the wrong shape and miss the real one."""
    assert GFA.sentinel_for("m").startswith(GFA.SENTINEL_PREFIX)
    assert GFA.wrapped_marker_refusal(GFA.sentinel_for("m")) is not None


# ── 2. verify_post — the sig-40 property ────────────────────────────────────

def test_verify_post_clean_write_has_no_problems():
    pre = "original"
    post = GFA.compose(pre, "new", "m1")
    assert GFA.verify_post(pre, post, GFA.sentinel_for("m1")) == []


def test_verify_post_catches_a_dropped_pre():
    # The destructive case: the write landed, the sentinel is present, the text
    # is present — and the original content is GONE. Comparing POST against the
    # string this script built would call that a success.
    pre = "original content that must survive"
    post = "new text\n" + GFA.sentinel_for("m1")
    problems = GFA.verify_post(pre, post, GFA.sentinel_for("m1"))
    assert any("PRE content did NOT survive" in p for p in problems)


def test_verify_post_catches_a_missing_sentinel():
    pre = "original"
    problems = GFA.verify_post(pre, pre + "\n\nnew", GFA.sentinel_for("m1"))
    assert any("sentinel absent" in p for p in problems)


def test_verify_post_catches_a_non_text_post():
    problems = GFA.verify_post("original", {"a": 1}, GFA.sentinel_for("m1"))
    assert len(problems) == 1
    assert "not text" in problems[0]


def test_verify_post_catches_a_field_that_did_not_grow():
    pre = "original content"
    problems = GFA.verify_post(pre, pre, GFA.sentinel_for("m1"))
    assert any("length did not grow" in p for p in problems)


# ── 3. is_read_projected — the guard-1251 discriminator ─────────────────────

def test_default_six_key_projection_reads_as_projected():
    row = {"asp_id": "asp-115", "category": "x", "goal_id": "g-1", "source": "world",
           "status": "pending", "title": "t"}
    assert GFA.is_read_projected(row) is True


def test_record_with_an_unprojected_canary_is_not_projected():
    row = {"goal_id": "g-1", "status": "pending", "priority": "MEDIUM",
           "description": "d", "outcome_note": "note"}
    assert GFA.is_read_projected(row) is False


def test_extra_keys_without_a_canary_still_read_as_projected():
    # Wider than the default projection but carrying none of the fields a full
    # read always produces — not proof the read was unprojected.
    row = {"goal_id": "g-1", "status": "pending", "unrelated": 1}
    assert GFA.is_read_projected(row) is True


def test_non_dict_reads_as_projected():
    assert GFA.is_read_projected(None) is True
    assert GFA.is_read_projected("g-1") is True


# ── 4. Refusals through main(), subprocess layer stubbed ────────────────────

def _stub_read(monkeypatch, row):
    """Make the read subprocess return exactly `row`, and fail any write."""
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([row]))
        raise AssertionError(f"a write was attempted but should have been refused: {joined}")

    monkeypatch.setattr(GFA, "_run", fake_run)
    return calls


def test_projected_read_is_refused_before_composing(monkeypatch, capsys):
    _stub_read(monkeypatch, {"asp_id": "asp-115", "category": "x", "goal_id": "g-1",
                             "source": "world", "status": "pending", "title": "t"})
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "m1", "text"])
    assert exc.value.code == GFA.RC_READ_UNSAFE
    assert "PROJECTED" in capsys.readouterr().err


def test_non_text_field_is_refused(monkeypatch, capsys):
    _stub_read(monkeypatch, {"goal_id": "g-1", "priority": "MEDIUM",
                             "verification": {"outcomes": [], "checks": []}})
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "verification", "m1", "text"])
    assert exc.value.code == GFA.RC_FIELD_SHAPE
    err = capsys.readouterr().err
    assert "not text" in err and "guard-2444" in err


def test_empty_text_is_refused_before_any_read(monkeypatch):
    def fake_run(argv, **kw):
        raise AssertionError("nothing should be read for an empty append")

    monkeypatch.setattr(GFA, "_run", fake_run)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "m1", "\n\n"])
    assert exc.value.code == GFA.RC_VALUE_SHAPE


def test_matching_marker_is_a_no_op(monkeypatch, capsys):
    pre = "already annotated\n" + GFA.sentinel_for("m1")
    _stub_read(monkeypatch, {"goal_id": "g-1", "priority": "MEDIUM", "outcome_note": pre})
    # No write stub is provided — _stub_read raises on any write attempt, so
    # reaching the wrapper at all fails this test.
    assert GFA.main(["g-1", "outcome_note", "m1", "text"]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert out["changed"] is False


# ── 4b. A bracket-led value is appended as text () ─────────────────
#
# main() used to refuse any composed value that began with '{' or '['. The update
# wrapper does JSON-decode such a value and would store an object, but only when
# the value IS valid JSON, and compose() ends every value with the sentinel line,
# which never is. So the refusal stopped no bad write; it made every note that
# already began with a bracket (the "[closure-evidence]" notes among them)
# unappendable for good. The store below decodes the way the real encoders do, so
# a regression that let a value through as an object shows up as an object.

def _decoding_store(monkeypatch, *, pre, field="outcome_note"):
    """Fake store whose write decodes the value the way the real encoders do.

    aspirations-update-goal.sh and aspirations.parse_value both json.loads a value
    that starts with '{' or '[' and keep the text only when that raises. The fake in
    _concurrent_store stores stdin verbatim, so it could never show a value turning
    into an object.
    """
    store = {"goal_id": "g-1", "priority": "MEDIUM", field: pre}

    def fake_run(argv, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([dict(store)]))
        if "aspirations-update-goal.sh" in joined:
            store[field] = parse_value(kw["input"])
            return _Res(stdout=json.dumps(dict(store)))
        raise AssertionError(f"unexpected subprocess: {joined}")

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store


def test_the_decoding_store_does_turn_a_json_value_into_an_object(monkeypatch):
    # Positive control: without it the append tests below would pass against a fake
    # that could never produce the hazard they exist to rule out.
    store = _decoding_store(monkeypatch, pre="old")
    GFA._run(["aspirations-update-goal.sh"], input='{"a": 1}')
    assert store["outcome_note"] == {"a": 1}


@pytest.mark.parametrize("pre", [
    "[closure-evidence] SUPERSEDES a prior-occurrence note",
    '{"closure": 1} then prose',
    "[1, 2, 3]",  # existing text that is itself valid JSON
    '["a", "b"] and more',
])
def test_a_note_already_opening_with_a_bracket_can_be_appended_to(monkeypatch, pre):
    store = _decoding_store(monkeypatch, pre=pre)
    assert GFA.main(["g-1", "outcome_note", "m1", "a later correction"]) == GFA.RC_OK
    got = store["outcome_note"]
    assert isinstance(got, str), f"the append was stored as {type(got).__name__}, not text"
    assert got.startswith(pre) and "a later correction" in got
    assert GFA.has_sentinel_line(got, GFA.sentinel_for("m1"))


@pytest.mark.parametrize("text", [
    '{"looks": "like json"}',  # the input the old refusal test used
    "[1, 2, 3]",
    '["a", "b"]',
    "[closure-evidence] a first note",
])
def test_text_opening_with_a_bracket_on_an_empty_field_is_stored_as_text(monkeypatch, text):
    store = _decoding_store(monkeypatch, pre=None)
    assert GFA.main(["g-1", "outcome_note", "m1", text]) == GFA.RC_OK
    got = store["outcome_note"]
    assert isinstance(got, str), f"the append was stored as {type(got).__name__}, not text"
    assert got.startswith(text) and GFA.has_sentinel_line(got, GFA.sentinel_for("m1"))


# ── 4c. An unfilled close-gate row is refused () ───────────────────
#
# A refused close prints its fix as outcome rows whose angle-bracket parts are blanks. A Body that
# appended them as printed was refused at the next close and appended them again, closure-fix-1 to
# closure-fix-56. The rows here come from remedy_lines() itself: the template the gate really prints.

def _printed_rows(*statuses):
    from gates.closure_evidence import remedy_lines
    res = {"fix": [{"n": n, "status": s, "needs_carrier": False} for n, s in enumerate(statuses, 1)]}
    rows = [ln for ln in remedy_lines("g-1", res, note="x", stored=True) if ln.startswith("OUTCOME")]
    assert len(rows) == len(statuses), rows  # positive control: one printed row per outcome
    return "\n".join(rows)


@pytest.mark.parametrize("text", [
    _printed_rows("NOT MET"),
    _printed_rows("MET"),
    _printed_rows("NOT MET", "MET"),
    "OUTCOME 1: NOT MET - needs a live session on another box; deferred to <live goal-id>",  # one blank left
])
def test_an_unfilled_close_gate_row_is_refused_before_any_read(monkeypatch, capsys, text):
    def fake_run(argv, **kw):
        raise AssertionError("nothing should be read or written for an unfilled row")

    monkeypatch.setattr(GFA, "_run", fake_run)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "closure-fix-1", text])
    assert exc.value.code == GFA.RC_VALUE_SHAPE
    err = capsys.readouterr().err
    assert "OUTCOME 1" in err and "Nothing was written" in err


@pytest.mark.parametrize("text", [
    "OUTCOME 1: NOT MET - needs a live session on another box; deferred to g-250-999",
    "OUTCOME 1: MET - 3 of 3 runs green. Source: pytest -q (3 passed)",
    "the gate printed '<what is missing>' as a blank, so the rows below fill it",  # prose, not a row
    "OUTCOME 1: NOT MET - <what is missing>; deferred to <live goal-id>\n\n"
    "OUTCOME 1 (corrected): NOT MET - needs a live session; deferred to g-250-999",  # superseded
])
def test_filled_rows_and_quoted_blanks_are_appended(monkeypatch, text):
    store = _decoding_store(monkeypatch, pre="earlier note")
    assert GFA.main(["g-1", "outcome_note", "m1", text]) == GFA.RC_OK
    assert text in store["outcome_note"]


def test_a_field_the_close_gate_does_not_read_is_not_checked(monkeypatch):
    store = _decoding_store(monkeypatch, pre="earlier note", field="progress_note")
    text = _printed_rows("NOT MET")
    assert GFA.main(["g-1", "progress_note", "m1", text]) == GFA.RC_OK
    assert text in store["progress_note"]


#: Fragments that between them reach every JSON token class, including the characters
#: the sentinel line could be taken for part of: a quote, a bracket, a comma, a newline.
_JSONISH = ["[", "]", "{", "}", '"', ",", ":", "\n", "\\", " ", "0", "1", "a", "true",
            "null", "[]", "{}", '"a"', "[appended:x]"]
_MARKERS = ["m1", "x", 'q"', '"]', "a]", "}", "1", "a b", "true"]


def _fragments(rng, low, high):
    return "".join(rng.choice(_JSONISH) for _ in range(rng.randint(low, high)))


def test_compose_never_yields_a_value_the_update_wrapper_would_decode():
    """The invariant that makes a first-character check unnecessary: whatever PRE, text
    and marker are, the composed value is not valid JSON, so the encoders keep it as
    text (compose() says why). Fuzzed over fragments of every JSON token class, plus the
    edge cases the argument turns on."""
    rng = random.Random(9103)
    cases = [
        ("", '["a', 'x"]'),      # a string the marker's quote seems to close; it holds a raw newline
        ("", "[1, 2]", "m1"),    # valid JSON text, then the sentinel as extra data
        ("[1,", "2]", "m1"),     # PRE and text that only together make an array
        ("[", "]", "m1"),
        ("{}", "{}", "m1"),
        ('{"closure": 1}', "later", "m1"),
        ("", "[", "]"),
    ]
    cases += [(_fragments(rng, 0, 8), _fragments(rng, 1, 8), rng.choice(_MARKERS))
              for _ in range(20000)]

    decoded, parse_alone = [], 0
    for pre, text, marker in cases:
        assert GFA.wrapped_marker_refusal(marker) is None, marker
        out = GFA.compose(pre, text, marker)
        try:
            json.loads(out)
            decoded.append(out)
        except json.JSONDecodeError:
            pass
        if parse_value(out) != out:
            decoded.append(out)
        # The same inputs WITHOUT the sentinel line, for the positive control below.
        try:
            json.loads((pre + "\n\n" if pre else "") + text)
            parse_alone += 1
        except json.JSONDecodeError:
            pass
    assert not decoded, f"compose() built a value the encoders would decode: {decoded[:3]!r}"
    # Positive control: some of these inputs ARE valid JSON until the sentinel is added, so
    # the zero above was the sentinel's doing and not a corpus that never reached JSON.
    assert parse_alone >= 20, parse_alone


def test_if_compose_ever_built_a_json_value_the_write_fails_loudly(monkeypatch):
    # The invariant above is what keeps a note from being replaced by an object. This pins
    # what is left if it ever breaks: verify_post() sees the object that was stored and the
    # script dies, rather than reporting a success.
    _decoding_store(monkeypatch, pre="old note")
    monkeypatch.setattr(GFA, "compose", lambda pre, text, marker: '{"a": 1}')
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "m1", "text"])
    assert exc.value.code == GFA.RC_VERIFY_FAILED


# ── 5. The shell wrapper's argv contract ────────────────────────────────────

def _run_wrapper(*args):
    return subprocess.run(
        bash_cmd(WRAPPER, *args),
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        env={**os.environ, "STORAGE_BACKEND": "local"},
    )


def test_unknown_flag_is_refused_with_exit_2():
    # The failure this helper exists to prevent: on the hand-rolled sibling
    # wrappers an unknown flag is DROPPED and the next token is promoted into
    # the value slot (guard-1047 / guard-2460). _argv_strict refuses instead.
    res = _run_wrapper("--append", "g-1", "outcome_note", "m1", "text")
    assert res.returncode == 2


def test_missing_positionals_exit_2():
    res = _run_wrapper("g-1", "outcome_note")
    assert res.returncode == 2


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_names_source_and_every_positional(flag):
    # argv_strict_parse's own help printed only an arity count, on stderr, so a
    # caller who typed --help saw neither --source nor the positional names and
    # went to read the source (guard-4406; two worker Bodies, 2026-11-05).
    res = _run_wrapper(flag)
    assert res.returncode == 0
    for token in ("--source", "<goal-id>", "<field>", "<marker>", "--value-file", "--value-stdin"):
        assert token in res.stdout, f"{token} missing from {flag} output: {res.stdout!r}"


# ── 6. The concurrent-append race () ──────────────────────────────
#
# POSITIVE CONTROL. Every test below was written against the PRE-fix code and
# watched go red before the fix existed — a concurrency test authored after the
# fix proves nothing about the race, because the interleaving it claims to
# reproduce may never have been reachable.
#
# The race: read_goal() and the write are two separate subprocess round-trips
# with nothing serializing the span. A and B both read PRE, both compose
# PRE+own-text, and B's write clobbers A's. Both pass verify_post(), because
# each writer's own sentinel is present, its own PRE survived, and the length
# grew — so neither ever learns the other's text is gone.

def _concurrent_store(monkeypatch, *, pre, peer_text, field="outcome_note"):
    """Fake store whose value mutates BETWEEN this process's read and its write.

    The first query returns a snapshot of `pre`; the peer's append is applied to
    the store immediately after that snapshot is handed back. That ordering IS
    the race — every later query (including the fix's pre-write re-read) sees
    the peer's value, exactly as a real concurrent writer would leave it.

    `peer_text=None` disables the interleaving, giving the uncontended control.
    """
    store = {"goal_id": "g-1", "priority": "MEDIUM", field: pre}
    state = {"queries": 0, "writes": []}

    def fake_run(argv, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            snapshot = json.dumps([dict(store)])
            if state["queries"] == 1 and peer_text is not None:
                store[field] = (store[field] + "\n\n" if store[field] else "") + peer_text
            return _Res(stdout=snapshot)
        if "aspirations-update-goal.sh" in joined:
            # The composed value travels on STDIN, never argv (). Reading it
            # from kw["input"] is not a cosmetic harness update to match the caller —
            # the three asserts below ARE the pin for that contract. Through argv the
            # value was capped by Windows CreateProcess at ~32,767 chars for the whole
            # command line (guard-5634), so any field past that became permanently
            # unwritable from half the fleet (WinError 206). A regression to a
            # positional value must fail HERE, cheaply, rather than on a Windows box at
            # 32k — and it would otherwise pass silently, because the fake would happily
            # store argv[-1] whatever it holds (guard-920: replicate the literal
            # production arg shape, not the contract-ideal one).
            assert "--value-stdin" in argv, "the write must declare --value-stdin"
            written = kw.get("input")
            assert written is not None, "the composed value must arrive on stdin"
            assert written not in argv, "the value must NOT appear in argv at all"
            state["writes"].append(written)
            store[field] = written
            return _Res(stdout=json.dumps(dict(store)))
        raise AssertionError(f"unexpected subprocess: {joined}")

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


def test_peer_append_is_not_clobbered(monkeypatch):
    """THE control. Asserts data CONSERVATION and nothing else.

    Deliberately makes no claim about the exit code or about which branch ran:
    a fix that conserved the peer's text some other way would satisfy this too.
    The predicate is the defect itself — "is the other writer's text still
    there" — which is what rc=0-and-a-printed-record cannot tell you
    (guard-2460).
    """
    store, _ = _concurrent_store(monkeypatch, pre="ORIGINAL", peer_text="PEER-TEXT-B")
    try:
        GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    except SystemExit:
        pass
    assert "PEER-TEXT-B" in store["outcome_note"], (
        "the peer's concurrent append was silently clobbered — this is the "
        "g-115-5638 lost update"
    )


def test_concurrent_modification_is_refused_loudly(monkeypatch, capsys):
    store, state = _concurrent_store(monkeypatch, pre="ORIGINAL", peer_text="PEER-TEXT-B")
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert exc.value.code == GFA.RC_CONCURRENT_MODIFICATION
    assert state["writes"] == [], "a detected conflict must write NOTHING"
    err = capsys.readouterr().err
    assert "NOTHING WAS WRITTEN" in err, "the refusal must say no data was lost"


def test_uncontended_append_still_writes(monkeypatch):
    """No false positive: with no peer, the write proceeds exactly as before."""
    store, state = _concurrent_store(monkeypatch, pre="ORIGINAL", peer_text=None)
    rc = GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert rc == GFA.RC_OK
    assert len(state["writes"]) == 1
    assert "ORIGINAL" in store["outcome_note"] and "MY-TEXT-A" in store["outcome_note"]


def test_concurrent_run_of_the_same_marker_is_idempotent_not_a_conflict(monkeypatch):
    """A peer running OUR marker is a completed duplicate, not a lost update."""
    store, state = _concurrent_store(
        monkeypatch, pre="ORIGINAL",
        peer_text="MY-TEXT-A\n" + GFA.sentinel_for("mA"))
    rc = GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert rc == GFA.RC_OK
    assert state["writes"] == [], "the work already landed — writing again would duplicate it"


# ── 7. cas_conflict, the pure compare half ──────────────────────────────────

def test_cas_conflict_none_when_unchanged():
    assert GFA.cas_conflict("same", "same") is None


def test_cas_conflict_reports_a_peer_append():
    msg = GFA.cas_conflict("ORIGINAL", "ORIGINAL\n\nPEER")
    assert msg is not None and "appended" in msg


def test_cas_conflict_distinguishes_a_rewrite_from_an_append():
    """A rewrite is a different hazard: a retry would land on unreviewed text."""
    msg = GFA.cas_conflict("ORIGINAL", "COMPLETELY DIFFERENT")
    assert msg is not None and "REWRITTEN" in msg


def test_cas_conflict_reports_creation_from_empty():
    msg = GFA.cas_conflict("", "created by a peer")
    assert msg is not None and "empty at read time" in msg


def test_cas_conflict_rejects_a_non_text_reread():
    assert "not text" in GFA.cas_conflict("ORIGINAL", {"nested": 1})


# ── 6. : echo/rc false alarms cleared by the authoritative store read ──

def _stateful_run(state, echo_on_write, write_rc=0):
    """A fake _run whose reads always reflect state['stored'] and whose write
    lands `composed` in the store while returning a caller-supplied ECHO/rc."""
    def fake_run(argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                            "outcome_note": state["stored"]}]))
        if "aspirations-update-goal.sh" in joined:
            state["stored"] = state["composed"]        # the write LANDS soundly
            return _Res(stdout=echo_on_write, returncode=write_rc)
        raise AssertionError(f"unexpected call: {joined}")
    return fake_run


def test_echo_missing_pre_is_cleared_by_authoritative_read(monkeypatch, capsys):
    """The wrapper stdout ECHO can omit PRE while the store is written correctly
    (the measured rc=7 signature: sentinel present, length grew, PRE absent).
    verify_post against the echo alone would falsely die 'field was overwritten';
    the fix re-verifies against an independent store read and SUCCEEDS."""
    pre = "orig\n" + GFA.sentinel_for("m0")
    marker, text = "m1", "the appended text"
    sentinel = GFA.sentinel_for(marker)
    composed = GFA.compose(pre, text, marker)
    misleading_echo = json.dumps({"goal_id": "g-1",
                                  "outcome_note": "X" * 200 + "\n\n" + text + "\n" + sentinel})
    # sanity: this echo trips the OLD verify (PRE not a substring, but grew + sentinel)
    assert GFA.verify_post(pre, "X" * 200 + "\n\n" + text + "\n" + sentinel, sentinel) == \
        ["PRE content did NOT survive the write — the field was overwritten"]
    state = {"stored": pre, "composed": composed}
    monkeypatch.setattr(GFA, "_run", _stateful_run(state, misleading_echo))
    assert GFA.main(["g-1", "outcome_note", marker, text]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["changed"] is True


def test_wrapper_rc_nonzero_but_write_landed_recovers(monkeypatch, capsys):
    """The wrapper can return rc!=0 from its OWN output parsing after the field
    is already written (the measured rc=6). The fix confirms landing via an
    independent read and SUCCEEDS instead of dying RC_WRITE_FAILED."""
    pre = "orig\n" + GFA.sentinel_for("m0")
    marker, text = "m1", "text with a dict literal {'a': 1}"
    composed = GFA.compose(pre, text, marker)
    state = {"stored": pre, "composed": composed}
    monkeypatch.setattr(GFA, "_run",
                        _stateful_run(state, "not-json JSONDecodeError noise", write_rc=1))
    assert GFA.main(["g-1", "outcome_note", marker, text]) == GFA.RC_OK


def test_genuine_loss_dies_without_prescribing_a_whole_store_restore(monkeypatch, capsys):
    """A REAL rewrite (store shows the marker but PRE is gone) must still fail —
    but the message must NOT prescribe history.py restore (which rewrites the
    whole shared store in place and destroys concurrent Bodies' work)."""
    pre = "orig content\n" + GFA.sentinel_for("m0")
    marker, text = "m1", "appended"
    sentinel = GFA.sentinel_for(marker)
    rewritten = "TOTALLY DIFFERENT HEAD\n\n" + text + "\n" + sentinel   # marker present, PRE gone
    bad_echo = json.dumps({"goal_id": "g-1", "outcome_note": rewritten})
    state = {"stored": pre, "composed": rewritten}
    monkeypatch.setattr(GFA, "_run", _stateful_run(state, bad_echo))
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", marker, text])
    assert exc.value.code == GFA.RC_VERIFY_FAILED
    err = capsys.readouterr().err
    assert "history.py restore" in err and "DO NOT run history.py restore" in err
    assert "Recover the PRE value from" not in err


# ── 7. The rotation is announced to the CALLER, not only to the field ────────
#
# rotate_oversize REBINDS `pre`, so every length reported below it is measured
# against the REDUCED value. Reporting that as a bare `pre_len` is honest about
# a base the caller never saw, and it has twice sent an agent hunting for data
# loss that never happened: a 77 KB "discrepancy" chased against a hand pre-read
# (bravo, cc-05) and a full window spent building a recovery directory for
# 287 KB never at risk (alpha, cc-04), both 2026-09-22. The notice written INTO
# the value serves whoever reads the goal later; this key serves whoever just
# wrote it and is reconciling lengths right now.

import _paths as _paths_for_sink


def _no_rotation(goal_id, field, source, pre):
    return pre


def test_a_rotation_is_reported_to_the_caller(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    pre = ("orig block that the rotation will cut\n" + GFA.sentinel_for("m0"))
    reduced = "kept tail\n" + GFA.sentinel_for("m0")
    marker, text = "m1", "the appended text"
    composed = GFA.compose(reduced, text, marker)
    state = {"stored": pre, "composed": composed}

    def fake_rotate(g, f, s, p):
        # The real rotate_oversize is ITS OWN STORE WRITE ("ROTATION IS ITS OWN
        # WRITE, DELIBERATELY NOT PART OF THE APPEND", goal-field-append.py:259).
        # The stub must land the reduced value too, or the CAS guard below
        # correctly refuses the append against a base that never changed.
        state["stored"] = reduced
        return reduced

    monkeypatch.setattr(GFA, "rotate_oversize", fake_rotate)

    def run(argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                            "outcome_note": state["stored"]}]))
        if "aspirations-update-goal.sh" in joined:
            state["stored"] = state["composed"]
            return _Res(stdout=json.dumps({"goal_id": "g-1",
                                           "outcome_note": state["composed"]}))
        raise AssertionError("unexpected call: %s" % joined)

    monkeypatch.setattr(GFA, "_run", run)
    assert GFA.main(["g-1", "outcome_note", marker, text]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert "rotated" in out, (
        "a rotation cut %d bytes and the caller was told nothing — this is the "
        "exact shape that cost two agents a window" % (len(pre) - len(reduced)))
    r = out["rotated"]
    assert r["pre_len_before_rotation"] == len(pre)
    assert r["moved_bytes"] == len(pre) - len(reduced)
    assert r["archive"].endswith("g-1.outcome_note.md")
    # and pre_len itself still describes the base the append actually ran on
    assert out["pre_len"] == len(reduced)


def test_no_rotation_means_no_rotated_key(monkeypatch, capsys, tmp_path):
    """Absence must stay meaningful — a key present on every write says nothing."""
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(GFA, "rotate_oversize", _no_rotation)
    pre = "orig\n" + GFA.sentinel_for("m0")
    marker, text = "m1", "the appended text"
    composed = GFA.compose(pre, text, marker)
    state = {"stored": pre, "composed": composed}
    monkeypatch.setattr(GFA, "_run", _stateful_run(
        state, json.dumps({"goal_id": "g-1", "outcome_note": composed})))
    assert GFA.main(["g-1", "outcome_note", marker, text]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert "rotated" not in out


# ── 8. The rotation's own read->write window () ───────────────────
#
# rotate_oversize re-reads the field (its CAS) and then replaces it through a
# SEPARATE subprocess. A peer append committed between that re-read and the
# store write is overwritten by the reduced value -- and NO post-write check can
# see it, because the clobbered store holds EXACTLY the value the rotation meant
# to write: the notice is present, the newest block is present, the block count
# equals len(kept). That is why the goal's preferred remedy (compare the landed
# block count) cannot catch this race; only a compare evaluated INSIDE the
# store's own lock can refuse the write. The fake below models the daemon's
# X-Mind-Expect-Field-Sha256 precondition: a sent hash that no longer matches
# the stored value is refused (409, nothing written), and a matched one is
# confirmed on stderr the way aspirations-update-goal.sh re-emits it.

import hashlib


def _sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _blocks(n, size=90):
    """n sentinel-terminated blocks, oldest first, joined the way compose() joins."""
    return "\n\n".join(("block-%d " % i) + ("x" * size) + "\n" + GFA.sentinel_for("m%d" % i)
                       for i in range(n))


def _small_rotation_bounds(monkeypatch, tmp_path):
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(GFA, "ROTATE_DISABLED", False)
    monkeypatch.setattr(GFA, "ROTATE_AT_BYTES", 200)
    monkeypatch.setattr(GFA, "ROTATE_KEEP_BYTES", 150)


def _rotation_store(monkeypatch, *, pre, peer_block, confirm=True, resent=False):
    """Fake store + daemon for rotate_oversize called directly.

    Query #1 is the rotation's CAS re-read; the peer's append is committed to the
    store IMMEDIATELY AFTER that snapshot is handed back -- the window this goal
    names. `peer_block=None` gives the uncontended control; `confirm=False`
    models a daemon that predates the precondition header and ignores it.
    `resent=True` models the transport re-sending the request (rt_call does so
    after a stale-daemon recycle or a timeout, keeping only the LAST reply): the
    first copy lands, and the reply is the second copy's refusal.
    """
    store = {"value": pre}
    state = {"queries": 0, "writes": [], "refused": 0, "expect_sent": []}

    def fake_run(argv, input=None, **kw):
        args = [str(a) for a in argv]
        joined = " ".join(args)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            snapshot = json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                    "outcome_note": store["value"]}])
            if state["queries"] == 1 and peer_block is not None:
                store["value"] = store["value"] + "\n\n" + peer_block
            return _Res(stdout=snapshot)
        if "aspirations-update-goal.sh" in joined:
            expect = args[args.index("--expect-sha256") + 1] if "--expect-sha256" in args else None
            state["expect_sent"].append(expect)
            if resent:
                state["writes"].append(input)
                store["value"] = input
                state["refused"] += 1
                return _Res(returncode=1, stderr=json.dumps(
                    {"error": "field_precondition_failed", "message": "NOTHING WAS WRITTEN"}))
            if confirm and expect is not None and expect != _sha(store["value"]):
                state["refused"] += 1
                return _Res(returncode=1, stderr=json.dumps(
                    {"error": "field_precondition_failed", "message": "NOTHING WAS WRITTEN"}))
            state["writes"].append(input)
            store["value"] = input
            echo = ("[update-goal] precondition_checked field-sha256=%s\n" % expect
                    if (confirm and expect is not None) else "")
            return _Res(stdout=json.dumps({"goal_id": "g-1", "outcome_note": input}),
                        stderr=echo)
        raise AssertionError("unexpected call: %s" % joined)

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


def test_rotation_does_not_clobber_a_peer_append_in_its_write_window(monkeypatch, tmp_path):
    """THE regression. Asserts data CONSERVATION: the peer's block survives.

    Fails against the pre-fix rotation, which wrote the reduced value
    unconditionally over the peer's commit and then returned it as success.
    """
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    peer = "PEER-BLOCK-B\n" + GFA.sentinel_for("peer")
    store, state = _rotation_store(monkeypatch, pre=pre, peer_block=peer)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert "PEER-BLOCK-B" in store["value"], (
        "the peer's append landed inside the rotation's read->write window and was "
        "silently replaced by the reduced value -- the g-115-10535 lost update")
    assert out == pre, "a refused rotation must hand back the ORIGINAL value, whole"
    assert state["writes"] == [], "a refused conditional write must write NOTHING"


def test_rotation_sends_the_hash_of_the_value_it_composed_from(monkeypatch, tmp_path):
    """The precondition is only as good as its operand: it must be sha256(pre),
    the exact text `reduced` was built from -- not the reduced value, and not a
    later re-read."""
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    _, state = _rotation_store(monkeypatch, pre=pre, peer_block=None)
    GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert state["expect_sent"] == [_sha(pre)]


def test_uncontended_rotation_still_rotates(monkeypatch, tmp_path):
    """No false positive: with no peer, the conditional write lands and the
    rotation returns the reduced value, exactly as before the fix."""
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    store, state = _rotation_store(monkeypatch, pre=pre, peer_block=None)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert len(state["writes"]) == 1 and state["refused"] == 0
    assert out == store["value"] and out != pre
    assert out.startswith(GFA.ROTATE_NOTICE_HEAD)
    assert "block-5 " in out and "block-0 " not in out


def test_unconfirmed_precondition_is_announced_not_trusted(monkeypatch, tmp_path, capsys):
    """A daemon that predates the header accepts the write and IGNORES the
    precondition at rc=0 (guard-5505). The rotation must not treat that write as
    protected: it keeps the landed value (refusing it would false-alarm every
    rotation during a rollout) and says loudly that the window was unguarded."""
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    store, state = _rotation_store(monkeypatch, pre=pre, peer_block=None, confirm=False)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert out == store["value"] and out != pre
    err = capsys.readouterr().err
    assert "precondition" in err and "NOT confirmed" in err, err


def test_rotation_that_landed_behind_a_refused_resend_is_kept(monkeypatch, tmp_path, capsys):
    """The precondition made the write non-idempotent. A re-sent copy of a
    rotation that already LANDED meets its own write, is refused 409, and the
    wrapper exits 1 -- measured on the fixture daemon: first send 200, identical
    re-send 409 "NOTHING WAS WRITTEN" over a store holding exactly that value.
    Handing back `pre` then sent main()'s CAS to report a rewrite nobody made
    (RC 9, "NOTHING WAS WRITTEN") over a rotation that stands. A refusal is not
    proof that nothing landed (guard-7050): confirm against the store."""
    _small_rotation_bounds(monkeypatch, tmp_path)
    pre = _blocks(6)
    store, state = _rotation_store(monkeypatch, pre=pre, peer_block=None, resent=True)
    out = GFA.rotate_oversize("g-1", "outcome_note", "world", pre)
    assert len(state["writes"]) == 1 and state["refused"] == 1
    assert out == store["value"] and out != pre, (
        "the rotation landed; handing back the original reports it undone")
    err = capsys.readouterr().err
    assert "re-sent" in err, err


# ── 9. Description retention polarity () ─────────────────────────
#
# The measured incident (2026-09-22T01:39:29, , guard-7281): an
# ordinary description append ran keep-newest rotation and archived the 30
# OLDEST blocks — evicting the unit-lease STEP 0 (which carried a
# [hoisted:...] pin marker the rotation ignored), the PULL-FIRST step, and the
# alert ROUTING TABLE, leaving only the later lesson blocks that commented on
# them. The archive was intact; the loss was the READ SURFACE of the executable
# head, which no integrity check can see.
#
# The policy these tests pin: for field == "description" only, a block the
# author pinned (a [hoisted:...] or [pin:...] marker) is non-evictable, the
# rest rotates keep-newest, and when no block is pinned the OLDEST block is
# pinned by default. Pinning is on the MARKER the author writes, not on an
# ordinal — the executable head is a RUN of blocks and its length is not
# knowable from position alone. When the pinned head alone exceeds the keep
# bound, rotation fails open: the statement surviving beats the field bounded.
# Every test below asserts a property that FAILS against the pre-fix
# keep-newest rotation — a test that passes on both is not a regression pin.

def _bounds(monkeypatch, tmp_path, at, keep):
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(GFA, "ROTATE_DISABLED", False)
    monkeypatch.setattr(GFA, "ROTATE_AT_BYTES", at)
    monkeypatch.setattr(GFA, "ROTATE_KEEP_BYTES", keep)


def _description_rotation_store(monkeypatch, *, pre):
    """Fake store + daemon for rotate_oversize on a DESCRIPTION field.

    Mirrors section 8's _rotation_store, but the field is `description` — the
    key the g-115-10533 retention branch is gated on. The precondition is
    enforced the way the daemon enforces it (hash mismatch -> 409, nothing
    written); no peer interleaving here, because section 8 already pins the
    window and the description path shares that CAS code.
    """
    store = {"value": pre}
    state = {"queries": 0, "writes": [], "refused": 0}

    def fake_run(argv, input=None, **kw):
        args = [str(a) for a in argv]
        joined = " ".join(args)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            # Echo the value under BOTH text-field keys: rotate_oversize
            # re-reads the field it is rotating (the CAS fresh-read) and a
            # description-keyed-only fake would fail that read for a
            # progress_note rotation and return pre unchanged.
            return _Res(stdout=json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                            "description": store["value"],
                                            "progress_note": store["value"]}]))
        if "aspirations-update-goal.sh" in joined:
            expect = args[args.index("--expect-sha256") + 1] if "--expect-sha256" in args else None
            if expect is not None and expect != _sha(store["value"]):
                state["refused"] += 1
                return _Res(returncode=1, stderr=json.dumps(
                    {"error": "field_precondition_failed", "message": "NOTHING WAS WRITTEN"}))
            state["writes"].append(input)
            store["value"] = input
            return _Res(stdout=json.dumps({"goal_id": "g-1", "description": input}),
                        stderr="[update-goal] precondition_checked field-sha256=%s\n" % expect)
        raise AssertionError("unexpected call: %s" % joined)

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


def _desc_block(body, marker=None, pin=None):
    """One compose()-shaped block: body, optional pin-marker line, sentinel."""
    text = body
    if pin:
        text += "\n" + pin
    return text + "\n" + GFA.sentinel_for(marker)


def test_pinned_head_run_survives_a_description_rotation(monkeypatch, tmp_path):
    """THE regression. The author-pinned blocks (a RUN, not one) are never the
    blocks that get archived; the oldest UNPINNED blocks are what rotation
    moves. Fails against the pre-fix rotation, which kept the newest blocks and
    cut exactly the pinned head (the measured g-115-817 incident)."""
    step0 = _desc_block(
        "STEP 0 — TAKE THE UNIT LEASE FIRST, BEFORE STEP 1 AND BEFORE READING "
        "THE CURSOR: bash core/scripts/unit-claim.sh acquire g-115-817 run-X",
        marker="g817-run464-step0", pin="[hoisted:g817-run464-step0-unit-lease]")
    pull_first = _desc_block(
        "STEP 1 — PULL-FIRST: bash world/scripts/inbox-watch-pull.sh check "
        "--json --lane alerts; if verdict=NEW run the full sweep",
        marker="g817-run464-step1", pin="[pin:g817-run464-step1-pull-first]")
    # SEVEN lessons, not three: with only three, the cut (2 x 135 B = 270 B)
    # is smaller than the rotation NOTICE itself (~480 B, it embeds the full
    # sink path), so `out` came out LARGER than `pre` — the fix cut, but the
    # field grew. The fixture must cut more than the notice costs; that is
    # what the size assertion below is really checking.
    lessons = [_desc_block("LESSON (%s) — a run note appended to the "
                           "description, %s" % (c, "x" * 60), marker="lesson-%s" % c)
               for c in "UVWXYAB"]
    pre = "\n\n".join([step0, pull_first] + lessons)
    _bounds(monkeypatch, tmp_path, at=500, keep=450)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "description", "world", pre)
    assert len(state["writes"]) == 1 and state["refused"] == 0, \
        "the description is oversize and nothing is pinned against rotation; it must rotate"
    assert out == store["value"] and out != pre
    assert out.startswith(GFA.ROTATE_NOTICE_HEAD)
    # (a) the executable head survives — BOTH pinned blocks, not just the first:
    # a first-block pin saved STEP 0 in the incident and still lost Step 1.
    assert "TAKE THE UNIT LEASE FIRST" in out, \
        "STEP 0 (the pinned task statement) was archived — the g-115-817 incident"
    assert "PULL-FIRST" in out, \
        "the second pinned block (a run of blocks, not one) was archived"
    assert "[hoisted:g817-run464-step0-unit-lease]" in out
    # (b) the field is still bounded: the oldest UNPINNED lessons went to the sink.
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1.description.md"
    assert sink.exists()
    archived = sink.read_text(encoding="utf-8")
    assert "LESSON (U)" in archived, "rotation must still cut something — a bare exemption is not the fix"
    assert "LESSON (U)" not in out
    assert len(out.encode("utf-8")) < len(pre.encode("utf-8"))


def test_unmarked_description_never_archives_its_first_block(monkeypatch, tmp_path):
    """The goal's literal check: a description carrying NO pin markers still
    keeps its first block (the original goal statement) — keep-newest alone
    would have cut it. The default floor is strictly safer than the old
    polarity, never worse."""
    blocks = [_desc_block("BLOCK-%d %s" % (i, "y" * 90), marker="m%d" % i) for i in range(4)]
    pre = "\n\n".join(blocks)
    _bounds(monkeypatch, tmp_path, at=400, keep=300)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "description", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD), "must rotate when oversize"
    assert "BLOCK-0 " in out, \
        "the FIRST block of an unmarked description (the task statement) was archived"
    assert "BLOCK-1 " not in out, "with the head pinned, rotation cuts from the REST"
    assert "BLOCK-3 " in out, "the newest block is still kept (keep-newest over the rest)"


def test_first_block_never_archived_even_when_only_a_later_block_is_marked(
        monkeypatch, tmp_path):
    """The goal's check, in the shape the measured  record actually
    took: an UNMARKED first block, a MARKED block further down. A
    marker-OR-default implementation (pin the marked set, else block 0) would
    pin only the marked block and let keep-newest archive block 0 — the
    original statement — which is exactly what this test exists to forbid."""
    first = _desc_block("ORIGINAL STATEMENT: what this goal is for, " + "s" * 70, marker="orig")
    marked = _desc_block("PROTOCOL " + "p" * 70, marker="proto", pin="[pin:proto]")
    lessons = [_desc_block("LESSON-%d " % i + "l" * 70, marker="m%d" % i) for i in range(4)]
    pre = "\n\n".join([first, marked] + lessons)
    _bounds(monkeypatch, tmp_path, at=400, keep=350)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "description", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD), \
        "the description is oversize; a rotation must actually fire (no vacuous pass)"
    assert "ORIGINAL STATEMENT: what this goal is for" in out, \
        "the FIRST block was archived although no block was marked with a pin"
    assert "[pin:proto]" in out, "the marked block is pinned too — the run, not one block"
    # and rotation still cut something: the oldest UNPINNED lessons went to the sink
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1.description.md"
    assert sink.exists()
    archived = sink.read_text(encoding="utf-8")
    assert "LESSON-0" in archived and "LESSON-0" not in out


def test_pinned_head_oversizing_the_bound_fails_open(monkeypatch, tmp_path):
    """When the pinned head ALONE exceeds the keep bound, no bound can shrink
    the field without cutting the statement: rotation must cut nothing (the
    fail-open the module docstring names). (a) the statement survives beats
    (b) the field is bounded; the field is then a curation job, not a reason
    to lose the task definition."""
    pinned = _desc_block("STEP 0 " + "z" * 380, marker="step0",
                         pin="[hoisted:step0]")
    rest = _desc_block("a lesson " + "q" * 100, marker="lesson")
    pre = pinned + "\n\n" + rest
    _bounds(monkeypatch, tmp_path, at=300, keep=200)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "description", "world", pre)
    assert out == pre, "the pinned head alone exceeds the bound; the field must be returned whole"
    assert state["writes"] == [] and state["refused"] == 0
    assert not (tmp_path / "audit-reports" / "goal-note-archive" / "g-1.description.md").exists(), \
        "fail-open happens before any archive write — the sink must not be created"


def test_pin_markers_do_not_apply_outside_description(monkeypatch, tmp_path):
    """ANTI-VACUITY: the retention branch is field-SPECIFIC. A [hoisted:...]
    marker in a progress_note does not make its block non-evictable — the
    note's keep-newest polarity is right there, and a blanket 'markers are
    always pinned' implementation would fail this test and stop the notes
    aging out."""
    marked_old = _desc_block("OLD NOTE " + "n" * 60, marker="old",
                             pin="[hoisted:old-note]")
    new_a = _desc_block("note A " + "a" * 90, marker="new-a")
    new_b = _desc_block("note B " + "b" * 90, marker="new-b")
    pre = "\n\n".join([marked_old, new_a, new_b])
    _bounds(monkeypatch, tmp_path, at=250, keep=200)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD), "the note must still rotate"
    assert "OLD NOTE " not in out, \
        "the marker is description policy, not note policy — the oldest note still ages out"
    assert "note B " in out, "the newest note is kept (keep-newest is unchanged)"
    assert "note A " not in out, \
        "keep-newest keeps only as much as the bound allows — the note still ages out"


def test_description_rotation_notice_names_the_kept_head(monkeypatch, tmp_path):
    """guard-6105 provenance: a reader of the reduced field must be able to
    tell what happened without knowing this code exists. A description
    rotation keeps the pinned head, not just the newest blocks, so the notice
    must say 'oldest non-pinned' and 'pinned head was kept' — claiming it cut
    'the oldest block(s)' would be false once a pinned head was deliberately
    left in place."""
    step0 = _desc_block("STEP 0 " + "s" * 90, marker="step0", pin="[pin:step0]")
    lessons = [_desc_block("LESSON-%d " % i + "l" * 80, marker="m%d" % i) for i in range(4)]
    pre = "\n\n".join([step0] + lessons)
    _bounds(monkeypatch, tmp_path, at=400, keep=350)
    store, state = _description_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "description", "world", pre)
    assert out != pre
    assert "oldest non-pinned block(s)" in out, \
        "the notice must not claim it cut the oldest blocks when a pinned head was kept"
    assert "pinned (non-evictable) head was kept" in out
    # and the progress_note wording is unchanged (the branch is description-only)
    assert "oldest block(s)" not in out or "non-pinned" in out


def test_pinned_description_indices_marker_set_plus_unconditional_block0_floor():
    """The pure helper: pinning is the UNION of the author-marked set and an
    unconditional block-0 floor. The marker pins the executable head wherever
    it sits (a run, not one block); block 0 is pinned on top of it — the
    goal's absolute check — so a later marked block can never re-arm
    keep-newest over an unmarked original statement. When block 0 is itself
    marked it is pinned once, not twice; empty input pins nothing."""
    marked = [_desc_block("a " + "1" * 50, marker="a"),
              _desc_block("b " + "2" * 50, marker="b", pin="[pin:b]"),
              _desc_block("c " + "3" * 50, marker="c", pin="[hoisted:c]")]
    assert GFA.pinned_description_indices(marked) == [0, 1, 2], \
        "the block-0 floor must ride on top of the marked set, not replace it"
    unmarked = [_desc_block("x", marker="x"), _desc_block("y", marker="y")]
    assert GFA.pinned_description_indices(unmarked) == [0]
    assert GFA.pinned_description_indices([]) == []
    # block 0 marked: the floor and the marker coincide — one pin, not two
    first_marked = [_desc_block("a " + "1" * 50, marker="a", pin="[pin:a]"),
                    _desc_block("b " + "2" * 50, marker="b", pin="[pin:b]")]
    assert GFA.pinned_description_indices(first_marked) == [0, 1]
    # the marker must be the PIN marker: an ordinary [appended:] sentinel is not one
    plain = [_desc_block("body with the word hoisted mid-text", marker="m")]
    assert GFA.pinned_description_indices(plain) == [0]


# ── 9b. Progress_note hold pinning () ─────────────────────────────
#
# The measured incident (2026-12-13, ): a progress_note carrying a
# READ BEFORE hold (the in-corpus spelling of a directive block) rotated
# keep-newest on the first pass past the bound, and the hold block — whose
# whole purpose is to be re-read before the next action on the goal — was the
# next block archived. Same for PR 1142. The fix pins [hold:...]-marked and
# "READ BEFORE"-carrying blocks as non-evictable, mirroring the description's
# pin mechanism but without the unconditional block-0 floor (a progress_note's
# oldest block is ordinary history, not executable head).
#
# The anti-vacuity boundary: a [hoisted:...]/[pin:...] marker in a
# progress_note is description policy, not note policy — it does NOT pin.
# Only the PROGRESS_HOLD_MARKERS pin. Every test below asserts a property
# that FAILS against the pre-fix keep-newest rotation.

def _progress_note_rotation_store(monkeypatch, *, pre):
    """Fake store + daemon for rotate_oversize on a PROGRESS_NOTE field.

    Mirrors _description_rotation_store but for the progress_note field — the
    key the g-378-18398 retention branch is gated on. Same CAS enforcement;
    no peer interleaving (section 8 already pins the window).
    """
    store = {"value": pre}
    state = {"queries": 0, "writes": [], "refused": 0}

    def fake_run(argv, input=None, **kw):
        args = [str(a) for a in argv]
        joined = " ".join(args)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            return _Res(stdout=json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                            "description": store["value"],
                                            "progress_note": store["value"]}]))
        if "aspirations-update-goal.sh" in joined:
            expect = args[args.index("--expect-sha256") + 1] if "--expect-sha256" in args else None
            if expect is not None and expect != _sha(store["value"]):
                state["refused"] += 1
                return _Res(returncode=1, stderr=json.dumps(
                    {"error": "field_precondition_failed", "message": "NOTHING WAS WRITTEN"}))
            state["writes"].append(input)
            store["value"] = input
            return _Res(stdout=json.dumps({"goal_id": "g-1", "progress_note": input}),
                        stderr="[update-goal] precondition_checked field-sha256=%s\n" % expect)
        raise AssertionError("unexpected call: %s" % joined)

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


def test_hold_block_survives_a_progress_note_rotation(monkeypatch, tmp_path):
    """THE regression. A READ BEFORE hold block in a progress_note is pinned and
    never archived; the oldest non-hold blocks are what rotation moves. Fails
    against the pre-fix rotation, which kept the newest blocks and cut exactly
    the hold (the measured g-370-09 incident)."""
    hold = _desc_block(
        "READ BEFORE proceeding: the PR 1403 promotion hold is still active — "
        "do not merge until the sequencer names it", marker="hold-pr1403")
    # SIX notes of 100 chars, not three: the cut (5 x ~165 B) must exceed the
    # rotation NOTICE itself (a few hundred bytes, archive path included), so `out`
    # came out LARGER than `pre` with a small fixture — the fix cut, but the
    # field grew. That is what the size assertion below is really checking.
    notes = [_desc_block("NOTE (%s) — an ordinary progress note, %s" % (c, "x" * 100),
                         marker="note-%s" % c) for c in "UVWXYZ"]
    pre = "\n\n".join([hold] + notes)
    _bounds(monkeypatch, tmp_path, at=500, keep=350)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert len(state["writes"]) == 1 and state["refused"] == 0, \
        "the note is oversize and nothing is pinned against rotation; it must rotate"
    assert out == store["value"] and out != pre
    assert out.startswith(GFA.ROTATE_NOTICE_HEAD)
    # (a) the hold survives — the directive is re-read before the next action.
    assert "READ BEFORE proceeding" in out, \
        "the READ BEFORE hold was archived — the g-370-09 incident"
    assert "PR 1403 promotion hold" in out
    # (b) the field is still bounded: the oldest NON-HOLD notes went to the sink.
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1.progress_note.md"
    assert sink.exists()
    archived = sink.read_text(encoding="utf-8")
    assert "NOTE (V)" in archived, "rotation must still cut something — a bare exemption is not the fix"
    assert "NOTE (V)" not in out
    assert len(out.encode("utf-8")) < len(pre.encode("utf-8"))


def test_hold_marker_spelling_is_case_insensitive(monkeypatch, tmp_path):
    """The in-corpus spelling is 'READ BEFORE' (uppercase in ), but an
    author may write 'Read before' or 'read before' — both must pin. The named
    form is [hold:...], which is case-insensitive by the same mechanism."""
    hold_upper = _desc_block(
        "READ BEFORE: directive block, uppercase", marker="hold-upper")
    hold_mixed = _desc_block(
        "Read before: directive block, mixed case", marker="hold-mixed")
    hold_lower = _desc_block(
        "read before: directive block, lowercase", marker="hold-lower")
    notes = [_desc_block("NOTE-%d " % i + "n" * 80, marker="m%d" % i) for i in range(5)]
    pre = "\n\n".join([hold_upper, hold_mixed, hold_lower] + notes)
    _bounds(monkeypatch, tmp_path, at=500, keep=400)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD), "must rotate when oversize"
    assert "READ BEFORE: directive block, uppercase" in out
    assert "Read before: directive block, mixed case" in out
    assert "read before: directive block, lowercase" in out


def test_rotation_notice_names_the_archive_world_relative(monkeypatch, tmp_path):
    """The notice lands in a goal record every box reads, so it names the archive
    as world/audit-reports/goal-note-archive/<goal>.<field>.md. The writing box's
    absolute path resolves on no other box (a rotated note's pointer was seen
    naming a home directory on another box)."""
    notes = [_desc_block("NOTE (%s) — an ordinary progress note, %s" % (c, "x" * 100),
                         marker="note-%s" % c) for c in "UVWXYZ"]
    pre = "\n\n".join(notes)
    _bounds(monkeypatch, tmp_path, at=500, keep=350)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert len(state["writes"]) == 1 and out == store["value"] and out != pre
    notice = out.split("\n\n", 1)[0]
    assert notice.startswith(GFA.ROTATE_NOTICE_HEAD)
    assert "were moved to world/audit-reports/goal-note-archive/g-1.progress_note.md " in notice
    assert str(tmp_path) not in notice, "the notice must not carry this box's absolute path"
    assert (tmp_path / "audit-reports" / "goal-note-archive" / "g-1.progress_note.md").exists()


def _load_audit():
    # narrative-clobber-audit.py is hyphenated too — load it for its predicate.
    spec = importlib.util.spec_from_file_location(
        "narrative_clobber_audit_seam", CORE_SCRIPTS / "narrative-clobber-audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_audit_accepts_the_notice_this_producer_writes(monkeypatch, tmp_path):
    """Cross-suite seam (guard-3251). narrative-clobber-audit matches the archive
    path INSIDE the notice, so the notice's wording is a contract with the audit.
    7b4eac3bfb changed it to world-relative while its message said no reader
    parses the path; the audit then read the next rotation as a clobber (g-374-2116
    progress_note, 45480 -> 2964 at 2026-12-17T12:03:22). Run the REAL producer, then
    the REAL audit predicate on what it wrote: a wording change on either side
    now fails here instead of in the loop-entry precheck."""
    notes = [_desc_block("NOTE (%s) — an ordinary progress note, %s" % (c, "x" * 100),
                         marker="note-%s" % c) for c in "UVWXYZ"]
    pre = "\n\n".join(notes)
    _bounds(monkeypatch, tmp_path, at=500, keep=350)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre and (tmp_path / "audit-reports" / "goal-note-archive"
                           / "g-1.progress_note.md").exists()
    verdict, why = _load_audit()._classify(pre, out, {}, gid="g-1", field="progress_note")
    assert verdict == "rotated", why


def test_named_hold_marker_pins_progress_note_block(monkeypatch, tmp_path):
    """The named form [hold:...] (from the goal's prose) pins a progress_note
    block. The marker is case-insensitive: [HOLD:...] also pins."""
    hold_named = _desc_block(
        "Directive: do not proceed until the TURN post names this PR",
        marker="hold-named", pin="[hold:g-378-18398]")
    hold_upper = _desc_block(
        "Another directive block", marker="hold-upper", pin="[HOLD:upper]")
    notes = [_desc_block("NOTE-%d " % i + "n" * 90, marker="m%d" % i) for i in range(5)]
    pre = "\n\n".join([hold_named, hold_upper] + notes)
    _bounds(monkeypatch, tmp_path, at=500, keep=400)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD)
    assert "[hold:g-378-18398]" in out, "the named hold marker must pin the block"
    assert "[HOLD:upper]" in out, "the marker is case-insensitive"
    # the ordinary notes aged out
    sink = tmp_path / "audit-reports" / "goal-note-archive" / "g-1.progress_note.md"
    assert sink.exists()
    archived = sink.read_text(encoding="utf-8")
    assert "NOTE-0" in archived and "NOTE-0" not in out


def test_pinned_hold_blocks_oversizing_the_bound_fail_open(monkeypatch, tmp_path):
    """When the pinned hold blocks ALONE exceed the keep bound, no bound can
    shrink the field without cutting the holds: rotation must cut nothing (the
    fail-open the module docstring names). (a) the holds survive beats (b) the
    field is bounded; the holds are then a curation job, not a reason to lose
    the directive."""
    hold = _desc_block("READ BEFORE: " + "z" * 380, marker="hold-big")
    rest = _desc_block("an ordinary note " + "q" * 100, marker="note")
    pre = hold + "\n\n" + rest
    _bounds(monkeypatch, tmp_path, at=300, keep=200)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out == pre, "the pinned holds alone exceed the bound; the field must be returned whole"
    assert state["writes"] == [] and state["refused"] == 0
    assert not (tmp_path / "audit-reports" / "goal-note-archive" / "g-1.progress_note.md").exists(), \
        "fail-open happens before any archive write — the sink must not be created"


def test_progress_note_hold_pin_does_not_apply_description_markers(monkeypatch, tmp_path):
    """ANTI-VACUITY: the hold pin is field-SPECIFIC to progress_note. A
    [hoisted:...] or [pin:...] marker in a progress_note does NOT make its
    block non-evictable — only PROGRESS_HOLD_MARKERS pin. A blanket 'all pin
    markers are always pinned' implementation would fail this test and stop
    the notes aging out."""
    hoisted_old = _desc_block("OLD NOTE " + "n" * 60, marker="old",
                              pin="[hoisted:old-note]")
    new_a = _desc_block("note A " + "a" * 90, marker="new-a")
    new_b = _desc_block("note B " + "b" * 90, marker="new-b")
    pre = "\n\n".join([hoisted_old, new_a, new_b])
    _bounds(monkeypatch, tmp_path, at=250, keep=200)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre and out.startswith(GFA.ROTATE_NOTICE_HEAD), "the note must still rotate"
    assert "OLD NOTE " not in out, \
        "the [hoisted:] marker is description policy, not note policy — the oldest note still ages out"
    assert "note B " in out, "the newest note is kept (keep-newest is unchanged)"
    assert "note A " not in out, \
        "keep-newest keeps only as much as the bound allows — the note still ages out"


def test_progress_note_rotation_notice_names_pinned_holds(monkeypatch, tmp_path):
    """guard-6105 provenance: a reader of the reduced field must be able to
    tell what happened without knowing this code exists. A progress_note
    rotation that kept pinned holds must say 'oldest non-pinned' and 'pinned
    (non-evictable) head was kept' — claiming it cut 'the oldest block(s)'
    would be false once pinned holds were deliberately left in place."""
    hold = _desc_block("READ BEFORE: directive, " + "h" * 80, marker="hold")
    notes = [_desc_block("NOTE-%d " % i + "n" * 80, marker="m%d" % i) for i in range(4)]
    pre = "\n\n".join([hold] + notes)
    _bounds(monkeypatch, tmp_path, at=400, keep=350)
    store, state = _progress_note_rotation_store(monkeypatch, pre=pre)
    out = GFA.rotate_oversize("g-1", "progress_note", "world", pre)
    assert out != pre
    assert "oldest non-pinned block(s)" in out, \
        "the notice must not claim it cut the oldest blocks when pinned holds were kept"
    assert "pinned (non-evictable) head was kept" in out


def test_pinned_progress_note_indices_pure_helper():
    """The pure helper: only PROGRESS_HOLD_MARKERS pin — no unconditional
    block-0 floor (a progress_note's oldest block is ordinary history). Empty
    input pins nothing. Case-insensitive on both markers."""
    hold_upper = _desc_block("READ BEFORE: directive", marker="a")
    hold_named = _desc_block("directive block", marker="b", pin="[hold:b]")
    hold_mixed = _desc_block("Read before: directive", marker="c")
    ordinary = [_desc_block("ordinary note", marker="d"),
                _desc_block("another note", marker="e")]
    blocks = [hold_upper, ordinary[0], hold_named, ordinary[1], hold_mixed]
    pinned = GFA.pinned_progress_note_indices(blocks)
    assert 0 in pinned and 2 in pinned and 4 in pinned, \
        "all three hold blocks must pin (READ BEFORE, [hold:], Read before)"
    assert 1 not in pinned and 3 not in pinned, \
        "ordinary notes must not pin — no block-0 floor"
    assert GFA.pinned_progress_note_indices([]) == []
    # an ordinary note with no holds pins nothing (the keep-newest path)
    assert GFA.pinned_progress_note_indices(ordinary) == []



def test_read_before_inside_another_word_does_not_pin():
    """'READ BEFORE' was a bare substring, so "thread before" pinned: "the PR thread
    before closing" is ordinary history, and pinned blocks are never rotated, so once
    they alone passed the keep bound the note grew without limit (research desk,
    2026-12-13). The marker now has to stand as words of its own."""
    blocks = [_desc_block("directive block", marker="a", pin="[hold:a]"),
              _desc_block("ordinary note", marker="b"),
              _desc_block("see the PR thread before closing", marker="c"),
              _desc_block("CHECK THE DIRECTIVE AGAINST ITS THREAD BEFORE EXECUTING IT", marker="d"),
              _desc_block("READ BEFORE: directive", marker="e")]
    assert GFA.pinned_progress_note_indices(blocks) == [0, 4]

# ── 10. The read's status filter covers every status (, 2026-10-02) ──
# aspirations-query.sh returns a goal only when its status is in --goal-status.
# A hand-kept copy of the list lacked `candidate` and `superseded`, so an append to
# a newly filed goal (every goal starts as a candidate) died as an empty read.
def test_the_status_filter_is_the_owners_set_not_a_copy():
    """Pinned by IDENTITY (rb-6371): an equal-but-separate literal would pass ==
    on the day it was written and drift again."""
    import aspirations
    assert GFA.VALID_GOAL_STATUSES is aspirations.VALID_GOAL_STATUSES
    assert set(GFA.ALL_STATUSES.split(",")) == aspirations.VALID_GOAL_STATUSES


@pytest.mark.parametrize("status", ["candidate", "superseded", "pending"])
def test_the_read_finds_a_goal_in_every_status(monkeypatch, status):
    record = {"goal_id": "g-1-1", "status": status, "priority": "MEDIUM", "progress_note": ""}

    def fake_query(argv, **kw):
        wanted = argv[argv.index("--goal-status") + 1].split(",")
        return _Res(stdout=json.dumps([record] if status in wanted else []))

    monkeypatch.setattr(GFA, "_run", fake_query)
    assert GFA.read_goal("g-1-1", "world")["status"] == status


# ── 10b. A same-id rehome leaves TWO records under one id () ──────────
# Section 10 let the read see `superseded`. A rehome leaves a `superseded` POINTER
# under the id beside the adopted live copy, so a rehomed goal read as two rows and
# was refused as ambiguous (measured 2026-10-09: , and 24 of the 27
# rehome pointers had a live twin). The daemon's write lookup,
# aspirations_write._find_goal, takes the first non-superseded copy, so the read
# must take the same one: otherwise it reads one record and the write lands on the
# other. The refusal stays for the cases that are genuinely ambiguous.

def _pointer_and_live(live_status="pending", pointer_status="superseded"):
    pointer = {"goal_id": "g-1-1", "asp_id": "asp-1", "status": pointer_status,
               "priority": "MEDIUM", "progress_note": "", "rehomed_to": "asp-2"}
    live = {"goal_id": "g-1-1", "asp_id": "asp-2", "status": live_status,
            "priority": "MEDIUM", "progress_note": "kept", "rehomed_from": "asp-1"}
    return pointer, live


def _serve_rows(monkeypatch, rows):
    monkeypatch.setattr(GFA, "_run", lambda argv, **kw: _Res(stdout=json.dumps(rows)))


@pytest.mark.parametrize("pointer_first", [True, False])
def test_a_rehomed_goal_reads_as_its_live_copy_in_either_file_order(monkeypatch, pointer_first):
    pointer, live = _pointer_and_live()
    _serve_rows(monkeypatch, [pointer, live] if pointer_first else [live, pointer])
    row = GFA.read_goal("g-1-1", "world")
    assert (row["asp_id"], row["status"], row["progress_note"]) == ("asp-2", "pending", "kept")


def test_a_lone_pointer_is_still_read(monkeypatch):
    pointer, _ = _pointer_and_live()
    _serve_rows(monkeypatch, [pointer])
    assert GFA.read_goal("g-1-1", "world")["status"] == "superseded"


@pytest.mark.parametrize("rows_of", [
    lambda: _pointer_and_live(live_status="pending", pointer_status="in-progress"),
    lambda: _pointer_and_live(live_status="superseded", pointer_status="superseded"),
], ids=["two-live-copies", "no-live-copy"])
def test_an_ambiguous_pair_is_still_refused(monkeypatch, capsys, rows_of):
    _serve_rows(monkeypatch, list(rows_of()))
    with pytest.raises(SystemExit) as exc:
        GFA.read_goal("g-1-1", "world")
    assert exc.value.code == GFA.RC_READ_UNSAFE
    assert "expected exactly 1 record for g-1-1, got 2" in capsys.readouterr().err


# ── 10c. One id in two queues: --source names the one to read () ──────
# Ids repeat across queues (guard-5887), and the read sees both. A caller who named
# the queue was refused as ambiguous all the same. The write goes to that queue, so
# the read takes that queue's record. A caller who named none is still refused: the
# default is only a default, and the other goal must not get the text.

def _two_queues(world_status="pending", second="agent"):
    return [{"goal_id": "g-1-1", "source": "world", "status": world_status, "priority": "MEDIUM",
             "progress_note": "the world's"},
            {"goal_id": "g-1-1", "source": second, "status": "in-progress", "priority": "MEDIUM",
             "progress_note": "the agent's"}]


@pytest.mark.parametrize("source, note", [("agent", "the agent's"), ("world", "the world's")])
def test_one_id_in_two_queues_reads_the_named_queues_record(monkeypatch, source, note):
    for rows in (_two_queues(), _two_queues()[::-1]):
        _serve_rows(monkeypatch, rows)
        assert GFA.read_goal("g-1-1", source)["progress_note"] == note


def test_two_live_records_in_the_named_queue_are_still_refused(monkeypatch, capsys):
    _serve_rows(monkeypatch, _two_queues(second="world"))
    with pytest.raises(SystemExit) as exc:
        GFA.read_goal("g-1-1", "world")
    assert exc.value.code == GFA.RC_READ_UNSAFE
    assert "expected exactly 1 record for g-1-1, got 2" in capsys.readouterr().err


def test_with_no_queue_named_one_id_in_two_queues_is_refused_before_any_write(monkeypatch, capsys):
    calls = []

    def fake_run(argv, **kw):
        calls.append(" ".join(str(a) for a in argv))
        return _Res(stdout=json.dumps(_two_queues()))

    monkeypatch.setattr(GFA, "_run", fake_run)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1-1", "progress_note", "m1", "text"])
    assert exc.value.code == GFA.RC_READ_UNSAFE and "got 2" in capsys.readouterr().err
    assert len(calls) == 1 and "aspirations-query.sh" in calls[0]


@pytest.mark.parametrize("typed, passed", [
    ([], []), (["--source", "agent"], ["--source", "agent"]), (["--source=world"], ["--source", "world"])])
def test_the_wrapper_passes_a_queue_only_when_one_was_typed(tmp_path, typed, passed):
    stub = tmp_path / "python3"
    stub.write_text('#!/bin/sh\ncase "$1" in */goal-field-append.py) shift; printf "%s\\n" "$@"; exit 0;; esac\n'
                    f'exec "{sys.executable}" "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    res = subprocess.run(bash_cmd(WRAPPER, *typed, "g-1-1", "progress_note", "m1", "text"),
                         capture_output=True, text=True, env=env, timeout=60)
    assert res.stdout.splitlines() == passed + ["g-1-1", "progress_note", "m1", "text"], res.stderr


# ── 11. The idempotency key is a whole LINE, not a substring () ──────
# compose() writes the sentinel alone on the last line of its block. A note that
# only MENTIONS a sentinel inside a sentence is text, not a landed write. A
# substring test let such a mention swallow a later append with that marker:
# changed:false, nothing stored, and success for the caller. Measured 2026-10-06:
# 163 (field, marker) pairs in the world's active goals held their sentinel only
# inside a longer line. Every check of "did my sentinel land?" moved together, and
# the tests below pin them one by one: a check left on `in` takes the mention for
# the write. The description field is used because it is never signed.

def _mention(marker="m1", where="mid"):
    s = GFA.sentinel_for(marker)
    return {"mid": "a note that mentions " + s + " inside a sentence",
            "end": "the earlier write is recorded as " + s,
            "start": "an earlier line\n" + s + " is how that write was recorded"}[where]


def test_has_sentinel_line_matches_a_whole_line_only():
    s = GFA.sentinel_for("m1")
    assert GFA.has_sentinel_line(GFA.compose("", "text", "m1"), s)
    assert GFA.has_sentinel_line("text\n" + s + " \r\n\nlater block", s), \
        "a trailing space or CR still matches"
    for where in ("mid", "end", "start"):
        assert not GFA.has_sentinel_line(_mention("m1", where), s), where
    assert not GFA.has_sentinel_line("text\n  " + s, s), "an indented copy is not a boundary either"
    assert not GFA.has_sentinel_line("text\n" + GFA.sentinel_for("m10"), s), "m10 is not m1"


@pytest.mark.parametrize("where", ["mid", "end", "start"])
def test_a_mention_of_the_marker_does_not_swallow_the_append(monkeypatch, where):
    """The goal's check: append with marker M to a field whose prose mentions [appended:M]."""
    pre = _mention("m1", where)
    store, state = _concurrent_store(monkeypatch, pre=pre, peer_text=None, field="description")
    assert GFA.main(["g-1", "description", "m1", "MY-TEXT"]) == GFA.RC_OK
    assert len(state["writes"]) == 1, "a mention of the marker swallowed the append"
    assert store["description"].startswith(pre), "the mention stays, as text"
    assert store["description"].endswith("MY-TEXT\n" + GFA.sentinel_for("m1"))


def test_a_genuine_rerun_with_the_same_marker_is_still_a_no_op(monkeypatch):
    """Positive control (guard-4166): the line test still sees the sentinel compose()
    wrote, in a field that ALSO mentions it inside a sentence."""
    pre = GFA.compose(_mention("m1", "mid"), "MY-TEXT", "m1")
    store, state = _concurrent_store(monkeypatch, pre=pre, peer_text=None, field="description")
    assert GFA.main(["g-1", "description", "m1", "MY-TEXT"]) == GFA.RC_OK
    assert state["writes"] == [], "a genuine re-run must still write nothing"
    assert store["description"] == pre


def test_a_mention_arriving_between_read_and_write_is_a_conflict(monkeypatch):
    """The pre-write re-read. A peer's text that mentions our sentinel is a concurrent
    change; reading it as our own write having landed would drop our append unreported."""
    store, state = _concurrent_store(monkeypatch, pre="ORIGINAL", peer_text=_mention("mA"),
                                     field="description")
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "description", "mA", "MY-TEXT"])
    assert exc.value.code == GFA.RC_CONCURRENT_MODIFICATION
    assert state["writes"] == []


def _store_that_drops_the_write(monkeypatch, pre, echo, write_rc):
    """Every read returns `pre`; the write never lands and answers `echo` with `write_rc`."""
    def fake_run(argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([{"goal_id": "g-1", "priority": "MEDIUM",
                                            "description": pre}]))
        if "aspirations-update-goal.sh" in joined:
            return _Res(stdout=echo, returncode=write_rc)
        raise AssertionError(f"unexpected call: {joined}")
    monkeypatch.setattr(GFA, "_run", fake_run)


def test_a_failed_write_is_not_recovered_by_a_mention(monkeypatch):
    """The rc!=0 recovery read. With the first check moved, a mention now reaches the
    write, and a recovery read still testing `in` would take the mention for the landed
    write and report success for a write that never landed."""
    _store_that_drops_the_write(monkeypatch, "earlier\n\n" + _mention("m1"),
                                echo="noise", write_rc=1)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "description", "m1", "MY-TEXT"])
    assert exc.value.code == GFA.RC_WRITE_FAILED


def test_a_write_the_store_does_not_show_is_not_reported_agreed(monkeypatch, capsys):
    """The final confirmation read. The wrapper answers rc=0 but the store still holds
    PRE. This script reports a re-read without its sentinel as LAGGING (guard-1122), and
    a mention must not turn that into 'agreed'."""
    pre = "earlier\n\n" + _mention("m1")
    _store_that_drops_the_write(monkeypatch, pre, write_rc=0,
                                echo=json.dumps({"goal_id": "g-1", "description": pre}))
    assert GFA.main(["g-1", "description", "m1", "MY-TEXT"]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert out["confirm_read"].startswith("LAGGING"), out["confirm_read"]


def test_verify_post_does_not_take_a_mention_for_the_sentinel():
    s = GFA.sentinel_for("m1")
    post = "earlier\n\n" + _mention("m1") + "\nMY-TEXT"
    assert "marker sentinel absent from the stored value" in GFA.verify_post("earlier", post, s)


def test_a_marker_with_a_line_break_is_refused_before_any_read(monkeypatch):
    """A newline splits the sentinel over two lines, which the whole-line test never
    finds, so every re-run would append again. The refusal sits in the marker check
    store-field-append imports, so both writers refuse it."""
    assert "line break" in (GFA.wrapped_marker_refusal("m\n1") or "")
    assert GFA.wrapped_marker_refusal("m1") is None

    def fake_run(argv, **kw):
        raise AssertionError("nothing may be read or written for a refused marker")

    monkeypatch.setattr(GFA, "_run", fake_run)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "description", "m\n1", "MY-TEXT"])
    assert exc.value.code == GFA.RC_USAGE


# ── 8. The daemon-side compare on the write () ───────────────────
#
# The pre-write re-read narrows the lost-update window; it cannot close it, because
# a peer can append AFTER the re-read and before the write lands. The write now
# sends --expect-sha256 of the value the composition was built from, the daemon
# refuses a mismatch with 409 field_precondition_failed, and this script re-reads,
# recomposes under the same marker and retries (MAX_CAS_WRITES writes at most).
# Observed loss this closes: a 2150-char peer block dropped by a recheck append on
# .progress_note, reported ok:true changed:true.

def _cas_store(monkeypatch, *, pre, peers, field="outcome_note", daemon_checks=True):
    """A store whose update endpoint honours --expect-sha256 like the daemon.

    `peers` is a list of texts: before each write attempt the next one (if any) is
    appended to the stored field, so the compare sees a value this process never read.
    Returns (store, state) with state["writes"] = values that LANDED and
    state["expects"] = every --expect-sha256 sent.
    """
    store = {"goal_id": "g-1", "priority": "MEDIUM", field: pre}
    state = {"writes": [], "expects": [], "refused": 0, "queue": list(peers)}

    def fake_run(argv, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(stdout=json.dumps([dict(store)]))
        if "aspirations-update-goal.sh" in joined:
            if "--expect-sha256" in argv:
                expect = argv[argv.index("--expect-sha256") + 1]
            else:
                expect = None
            state["expects"].append(expect)
            if state["queue"]:
                peer = state["queue"].pop(0)
                store[field] = (store[field] + "\n\n" if store[field] else "") + peer
            if daemon_checks and expect is not None:
                have = hashlib.sha256((store[field] or "").encode("utf-8")).hexdigest()
                if have != expect:
                    state["refused"] += 1
                    return _Res(stdout="", returncode=1,
                                stderr="409 field_precondition_failed: field changed")
            store[field] = kw["input"]
            state["writes"].append(kw["input"])
            err = (f"[update-goal] precondition_checked field-sha256={expect}"
                   if expect is not None and daemon_checks else "")
            return _Res(stdout=json.dumps(dict(store)), stderr=err)
        raise AssertionError(f"unexpected subprocess: {joined}")

    monkeypatch.setattr(GFA, "_run", fake_run)
    monkeypatch.setattr(GFA, "rotate_oversize", lambda g, f, s, p: p)
    return store, state


def test_the_write_sends_the_sha256_of_the_value_it_composed_from(monkeypatch):
    store, state = _cas_store(monkeypatch, pre="ORIGINAL", peers=[])
    assert GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"]) == GFA.RC_OK
    assert state["expects"] == [hashlib.sha256(b"ORIGINAL").hexdigest()]


def test_a_peer_append_after_the_reread_is_kept_and_both_blocks_land(monkeypatch):
    """THE two-writer test: the peer lands after our re-read, the daemon refuses our
    write, and the retry recomposes on top of the peer's text under the same marker."""
    store, state = _cas_store(monkeypatch, pre="ORIGINAL", peers=["PEER-TEXT-B"])
    assert GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"]) == GFA.RC_OK
    assert state["refused"] == 1 and len(state["writes"]) == 1
    final = store["outcome_note"]
    assert "ORIGINAL" in final and "PEER-TEXT-B" in final and "MY-TEXT-A" in final
    assert final.count(GFA.sentinel_for("mA")) == 1
    # the retry's compare was built from the peer-extended value, not the stale read
    assert state["expects"][1] == hashlib.sha256(("ORIGINAL\n\nPEER-TEXT-B").encode()).hexdigest()


def test_an_identical_rerun_after_the_retry_is_idempotent(monkeypatch):
    store, state = _cas_store(monkeypatch, pre="ORIGINAL", peers=["PEER-TEXT-B"])
    GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    before = store["outcome_note"]
    assert GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"]) == GFA.RC_OK
    assert store["outcome_note"] == before


def test_three_refused_compares_exit_9_with_nothing_written(monkeypatch, capsys):
    store, state = _cas_store(monkeypatch, pre="ORIGINAL",
                              peers=["PEER-1", "PEER-2", "PEER-3"])
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert exc.value.code == GFA.RC_CONCURRENT_MODIFICATION
    assert state["refused"] == GFA.MAX_CAS_WRITES == 3 and state["writes"] == []
    assert "MY-TEXT-A" not in store["outcome_note"]
    assert "NOTHING WAS WRITTEN" in capsys.readouterr().err
    # every peer block is still there
    assert all(p in store["outcome_note"] for p in ("PEER-1", "PEER-2", "PEER-3"))


def test_a_rewrite_between_read_and_write_is_not_retried(monkeypatch):
    """If the PRE content is gone the field was REWRITTEN, not appended to: a retry would
    land an amendment on text nobody reviewed, so it exits 9 on the first refusal."""
    store, state = _cas_store(monkeypatch, pre="ORIGINAL", peers=[])
    real = GFA._run

    def rewriting(argv, **kw):
        if "aspirations-update-goal.sh" in " ".join(str(a) for a in argv) and not state["expects"]:
            store["outcome_note"] = "COMPLETELY DIFFERENT"
        return real(argv, **kw)

    monkeypatch.setattr(GFA, "_run", rewriting)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert exc.value.code == GFA.RC_CONCURRENT_MODIFICATION
    assert state["writes"] == [] and store["outcome_note"] == "COMPLETELY DIFFERENT"


def test_a_daemon_that_ignores_the_header_is_warned_about(monkeypatch, capsys):
    store, state = _cas_store(monkeypatch, pre="ORIGINAL", peers=[], daemon_checks=False)
    assert GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"]) == GFA.RC_OK
    assert "NOT confirmed by the daemon" in capsys.readouterr().err


def test_a_confirmed_precondition_prints_no_warning(monkeypatch, capsys):
    _cas_store(monkeypatch, pre="ORIGINAL", peers=[])
    GFA.main(["g-1", "outcome_note", "mA", "MY-TEXT-A"])
    assert "NOT confirmed" not in capsys.readouterr().err


# ── 6.  leg 2: the progress_note wait advisory ──────────────────
# A progress_note that NAMES a goal it waits on ('waits on', 'waiting on/for',
# 'blocked on/by', 'held until') but whose blocked_by never recorded that edge
# reads READY to the selector, and the stranded-claim sweep then keeps releasing
# it (rb-12760). The write path prints ONE ADVISORY line naming each unrecorded
# wait plus the exact command that would encode it. It NEVER refuses and never
# writes blocked_by: a prose match is fuzzy and freezing a goal on a wrong match
# is the worse error (the goal's own words).

def _wait_advisory_store(monkeypatch, *, pre, blocked_by, field="progress_note"):
    """An uncontended store whose read carries `blocked_by`, for the advisory.
    The write lands and the field grows; the advisory reads blocked_by from the
    SAME read the append uses."""
    store = {"goal_id": "g-391-12", "priority": "MEDIUM", field: pre,
             "blocked_by": blocked_by}
    state = {"queries": 0, "writes": []}

    def fake_run(argv, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            state["queries"] += 1
            return _Res(stdout=json.dumps([dict(store)]))
        if "aspirations-update-goal.sh" in joined:
            assert "--value-stdin" in argv, "the write must declare --value-stdin"
            written = kw.get("input")
            assert written is not None, "the composed value must arrive on stdin"
            state["writes"].append(written)
            store[field] = written
            return _Res(stdout=json.dumps(dict(store)))
        raise AssertionError(f"unexpected subprocess: {joined}")

    monkeypatch.setattr(GFA, "_run", fake_run)
    return store, state


def test_a_wait_named_in_a_progress_note_fires_the_advisory(monkeypatch, capsys):
    """'s hand-off wait sentence (its shape, the domain words dropped): the
    note names waits on g-391-06 and g-391-07 that blocked_by lacks, so the ADVISORY
    line prints, naming both and giving the exact command to encode the edge. The
    value is a JSON list, because the wrapper stores any other value as one text
    (rb-102517)."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=[])
    note = "last read waits on the first leg (g-391-06) or the second leg (g-391-07)"
    assert GFA.main(["g-391-12", "progress_note", "m-wait", note]) == GFA.RC_OK
    err = capsys.readouterr().err
    assert "ADVISORY [g-353-13660]" in err
    assert "g-391-06" in err and "g-391-07" in err
    assert ("bash core/scripts/aspirations-update-goal.sh --source world g-391-12 "
            "blocked_by '[\"g-391-06\",\"g-391-07\"]'") in err


def test_the_advisory_command_keeps_the_edges_blocked_by_already_holds(monkeypatch, capsys):
    """The wrapper REPLACES the field, so a command naming only the new wait would
    drop the edge the goal already has."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=["g-391-09"])
    assert GFA.main(["g-391-12", "progress_note", "m-keep", "waits on g-391-06"]) == GFA.RC_OK
    assert "blocked_by '[\"g-391-09\",\"g-391-06\"]'" in capsys.readouterr().err


def test_a_delegated_write_marks_its_subprocess_so_the_wrapper_stays_quiet():
    """This script prints the advisory for the writes it delegates, so the wrapper it
    calls must be told to stay quiet: the marker below is the one the wrapper reads
    (test_aspirations_update_goal_wait_advisory pins the other half), and without it
    one delegated write prints two ADVISORY lines."""
    assert GFA._signed_env().get("GFA_ADVISORY_HANDLED") == "1"


def test_a_note_that_names_its_own_goal_as_a_wait_prints_no_advisory(monkeypatch, capsys):
    """An edge from a goal to itself would freeze it, so its own id is no wait."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=[])
    assert GFA.main(["g-391-12", "progress_note", "m-self",
                     "waits on g-391-12's own review"]) == GFA.RC_OK
    assert "ADVISORY [g-353-13660]" not in capsys.readouterr().err


def test_a_note_with_no_wait_prints_no_advisory(monkeypatch, capsys):
    """A progress_note with no wait phrase names no wait, so nothing prints."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=[])
    assert GFA.main(["g-391-12", "progress_note", "m-nowait",
                     "made progress on the leg; no dependency"]) == GFA.RC_OK
    assert "ADVISORY [g-353-13660]" not in capsys.readouterr().err


def test_a_wait_already_in_blocked_by_prints_no_advisory(monkeypatch, capsys):
    """A named wait that blocked_by ALREADY records is not unrecorded: no line."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=["g-391-06"])
    assert GFA.main(["g-391-12", "progress_note", "m-recorded",
                     "waits on g-391-06 to land"]) == GFA.RC_OK
    assert "ADVISORY [g-353-13660]" not in capsys.readouterr().err


def test_an_outcome_note_write_prints_no_advisory(monkeypatch, capsys):
    """The advisory is scoped to progress_note only; an outcome_note that names a
    wait prints nothing (it is not the field the selector reads for readiness)."""
    _wait_advisory_store(monkeypatch, pre="earlier", blocked_by=[],
                         field="outcome_note")
    assert GFA.main(["g-391-12", "outcome_note", "m-out",
                     "waits on g-391-06 to land"]) == GFA.RC_OK
    assert "ADVISORY [g-353-13660]" not in capsys.readouterr().err


# ── 7. --skip-if-present: a reproduction is not news (strategic-scan S2a attach) ──

def test_skip_if_present_appends_nothing_when_every_token_is_in_the_field(monkeypatch, capsys):
    pre = "S2a fresh count: STRUCTURAL: 9, keys alpha-node beta-node, host box-1\n" + GFA.sentinel_for("old")
    _stub_read(monkeypatch, {"goal_id": "g-1", "priority": "MEDIUM", "progress_note": pre})
    # _stub_read raises on any write, so reaching the write fails this test.
    assert GFA.main(["--skip-if-present", "STRUCTURAL: 9", "--skip-if-present", "alpha-node",
                     "--skip-if-present", "box-1", "g-1", "progress_note", "new", "text"]) == GFA.RC_OK
    out = json.loads(capsys.readouterr().out)
    assert out["changed"] is False and out["reason"].startswith("reproduction")


def test_skip_if_present_still_appends_when_one_token_is_new(monkeypatch, capsys):
    pre = "S2a fresh count: STRUCTURAL: 9, host box-1\n" + GFA.sentinel_for("old")
    _stub_read(monkeypatch, {"goal_id": "g-1", "priority": "MEDIUM", "progress_note": pre})
    with pytest.raises(AssertionError, match="a write was attempted"):
        GFA.main(["--skip-if-present", "STRUCTURAL: 10", "--skip-if-present", "box-1",
                  "g-1", "progress_note", "new", "text"])


def test_an_empty_skip_token_is_refused(monkeypatch):
    def fake_run(argv, **kw):
        raise AssertionError("nothing should be read")

    monkeypatch.setattr(GFA, "_run", fake_run)
    with pytest.raises(SystemExit) as exc:
        GFA.main(["--skip-if-present", " ", "g-1", "progress_note", "m", "text"])
    assert exc.value.code == GFA.RC_USAGE


def test_the_wrapper_passes_skip_if_present_through():
    sh = (Path(__file__).resolve().parent.parent / "goal-field-append.sh").read_text(encoding="utf-8")
    assert '--skip-if-present)   SKIP+=(--skip-if-present "${2-}")' in sh
    assert '${SKIP[@]+"${SKIP[@]}"}' in sh


def test_strategic_scan_s2a_attach_uses_skip_if_present():
    skill = (Path(__file__).resolve().parents[3] / ".claude" / "skills" /
             "aspirations-strategic-scan" / "SKILL.md").read_text(encoding="utf-8")
    s2 = skill[skill.index("## Phase S2"):skill.index("## Phase S3")]
    assert "goal-field-append.sh" in s2 and "--skip-if-present" in s2
    # Item 442: the attach's full call and stop condition moved to an on-demand file that
    # Phase S2 reads on a COMPUTED pass; the skill keeps the trigger and the Read.
    assert "Read\n# core/config/strategic-scan-owned-signals.md § S2a" in s2
    owned = (Path(__file__).resolve().parents[3] / "core" / "config" /
             "strategic-scan-owned-signals.md").read_text(encoding="utf-8")
    s2a = owned[owned.index("## § S2a"):]
    assert "goal-field-append.sh g-115-5198 progress_note" in s2a and "--skip-if-present" in s2a
    assert "STOP CONDITION ON THE ATTACH" in s2a
