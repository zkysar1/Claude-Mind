"""Tests for `commons-lane.sh add-term` - the verb that adds one private term to a world's EXISTING commons-lane.yaml.

`arm` never replaces a config that exists, so an armed world holds the names it was armed with and no others: a name that
changes later, or one added after the arming, is then not screened. `add-term` is the one narrow way to add to the file. These
tests pin what makes it safe for a caller that repeats it on every boot:

  - it is a dry run unless told to write, and a dry run touches nothing;
  - it adds the term and keeps EVERY earlier term and every other key as it was, `tick.send` included: a world that already
    sends keeps sending, and one that does not is not turned on;
  - a term the config already holds writes nothing and takes no lock, so the file is written once however often the call repeats;
  - it needs a config that is there and one the loader accepts: no config, a broken one and an unreadable one are refusals that
    leave the bytes as they were, and a peer's write (a term, or the file's removal) while the lock is held is not overwritten;
  - the change is composed and checked before the lock and again inside it, written through the sanctioned writer, and read
    back, so a write that did not land is an error and not a success;
  - nothing it prints or raises carries the term, which is member text on its way to a log;
  - a term is data, never YAML structure, whatever it holds;
  - the screen then refuses a lesson that names the term (it did not before) and still refuses one that names an earlier term;
  - the CLI takes exactly one term, and a term that starts with a dash needs the `=` form.

Every refusal has a positive control (the same call that is allowed) beside its negative. Every string here is invented.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane_add_term.py -q
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import sys
import unicodedata
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
import commons_lane as lane  # noqa: E402


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("commons_lane_tick_for_add_term", "commons-lane-tick.py")
NOW = dt.datetime(2026, 11, 13, 9, 0, 0)
MARK = "ZEBRAMARK"                     # a word no output of the verb may carry
TERM = f"Rosie's {MARK} Bakery"


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    w.mkdir()
    return w


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    # A call that forgets the world falls back to "no world", so a slip refuses instead of writing to the production world.
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: ["alpha", "bravo"])
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("BODY_ROLE", raising=False)


@pytest.fixture
def cli(world, monkeypatch, capsys):
    """`add-term` through main() against the tmp world: run(*argv) -> (rc, stdout, stderr)."""
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)

    def run(*argv):
        capsys.readouterr()
        rc = lane.main(["add-term", *argv])
        out = capsys.readouterr()
        return rc, out.out, out.err

    return run


def config_file(world):
    return Path(world) / lane.CONFIG_NAME


def listing(world):
    return sorted(p.name for p in Path(world).iterdir())


def terms(world):
    return lane.load_config(world)["private_terms"]


def armed(world, *private_terms):
    """A world armed the way an operator arms one: the tick on alpha, sending off, the given terms."""
    lane.arm(world, agent="alpha", private_terms=list(private_terms) or ["Old Name"], write=True)
    return world


def raw(world):
    return yaml.safe_load(config_file(world).read_text(encoding="utf-8"))


class Spy:
    """Counts the calls of one _fileops function while passing them through."""

    def __init__(self, monkeypatch, name):
        self.calls, real = [], getattr(_fileops, name)

        def spy(*a, **kw):
            self.calls.append(a[0] if a else None)
            return real(*a, **kw)

        monkeypatch.setattr(_fileops, name, spy)


# ---------------------------------------------------------------------------- the dry run --

def test_a_dry_run_says_what_it_would_do_and_writes_nothing(cli, world):
    armed(world)
    before = config_file(world).read_bytes()
    rc, out, err = cli("--private-term", "New Name")
    assert rc == 0 and err == ""
    assert "dry run" in out and "Would add" in out and str(config_file(world)) in out and "add --write" in out
    assert config_file(world).read_bytes() == before and listing(world) == [lane.CONFIG_NAME]      # not changed, and no lock left


def test_a_dry_run_never_takes_the_lock(world, monkeypatch):
    armed(world)
    spy = Spy(monkeypatch, "acquire_lock")
    res = lane.add_private_term(world, "New Name")
    assert res["added"] is True and res["written"] is False and spy.calls == []
    lane.add_private_term(world, "New Name", write=True)                                     # the positive control: a write does
    assert len(spy.calls) == 1


# ------------------------------------------------------- what the write adds, and what it keeps --

def test_write_adds_the_term_and_keeps_every_earlier_term_in_order(cli, world):
    armed(world, "Old A", "Old B")
    rc, out, err = cli("--private-term", "New Name", "--write")
    assert rc == 0 and err == "" and "added a private term" in out and "3 held, 2 before" in out
    assert "backend-cat.sh head" in out and "dry run" not in out
    assert terms(world) == ["Old A", "Old B", "New Name"]


def test_every_other_key_is_kept_and_sending_stays_as_the_operator_left_it(world):
    for send in (True, False):
        config_file(world).write_text(
            "never_leave:\n  categories: [Billing]\n  tags: [Hush]\nprivate_terms: [Old A]\nredact: ['cc-\\d+']\n"
            "agent_names: [Bob]\nsince: 2026-11-10\ndaily_cap: 7\ntick:\n  agent: alpha\n  every_minutes: 15\n"
            f"  send: {str(send).lower()}\n", encoding="utf-8")
        before = raw(world)
        res = lane.add_private_term(world, "New Name", write=True)
        after = raw(world)
        assert res["added"] is True and res["written"] is True
        assert after == {**before, "private_terms": ["Old A", "New Name"]}               # nothing else moved, the date included
        assert after["tick"]["send"] is send                                              # an operator's choice is not undone, or made
        assert lane.load_config(world)["daily_cap"] == 7 and lane.load_config(world)["since"] == "2026-11-10T00:00:00"


def test_an_earlier_term_is_kept_as_it_was_written(world):
    """A hand-typed term in another Unicode form is the loader's to normalize; the verb does not rewrite it."""
    config_file(world).write_text("private_terms: ['Cafe\u0301 Old']\n", encoding="utf-8")
    lane.add_private_term(world, "New Name", write=True)
    assert raw(world)["private_terms"] == ["Cafe\u0301 Old", "New Name"]
    assert terms(world) == [unicodedata.normalize("NFKC", "Cafe\u0301 Old"), "New Name"]


@pytest.mark.parametrize("content", ["", "{}\n", "private_terms:\n", "private_terms: []\n"],
                         ids=["empty-file", "empty-mapping", "null-list", "empty-list"])
def test_a_config_with_no_terms_yet_takes_the_first_one(world, content):
    config_file(world).write_text(content, encoding="utf-8")
    res = lane.add_private_term(world, "First Name", write=True)
    assert res["added"] is True and terms(world) == ["First Name"]
    assert lane.load_config(world)["tick"] == lane.TICK_DEFAULTS                          # no tick was invented


# ------------------------------------------------------------- a term already held is not written --

@pytest.mark.parametrize("typed", ["Rosie Bakery", "  Rosie Bakery  ", "\uff32osie Bakery", "Rosie Bakery\u3000"],
                         ids=["same", "padded", "full-width-letter", "ideographic-space"])
def test_a_term_the_config_holds_is_not_written_again_and_takes_no_lock(cli, world, monkeypatch, typed):
    armed(world, "Rosie Bakery")
    before, stamp = config_file(world).read_bytes(), config_file(world).stat().st_mtime_ns
    spy = Spy(monkeypatch, "acquire_lock")
    rc, out, err = cli("--private-term", typed, "--write")
    assert rc == 0 and err == "" and "already holds this term (1 held)" in out and "added" not in out
    assert spy.calls == [] and config_file(world).read_bytes() == before and config_file(world).stat().st_mtime_ns == stamp
    rc, out, err = cli("--private-term", "Another Bakery", "--write")                  # the positive control: a new term does write
    assert rc == 0 and "added a private term" in out and len(spy.calls) == 1 and terms(world) == ["Rosie Bakery", "Another Bakery"]


def test_a_term_typed_decomposed_is_the_composed_term_the_loader_holds(world):
    armed(world, "Caf\u00e9 Bakery")                                                      # as the loader holds it: NFKC
    assert lane.add_private_term(world, "Cafe\u0301 Bakery", write=True)["added"] is False
    assert terms(world) == ["Caf\u00e9 Bakery"]


def test_a_difference_of_case_is_a_different_term_and_is_then_held(world):
    """Exact on purpose: the screen reads case its own way, so the safe side of a doubt is one redundant term."""
    armed(world, "rosie's bakery")
    assert lane.add_private_term(world, "Rosie's Bakery", write=True)["added"] is True
    assert terms(world) == ["rosie's bakery", "Rosie's Bakery"]
    assert lane.add_private_term(world, "Rosie's Bakery", write=True)["added"] is False


def test_the_file_is_written_once_however_often_the_call_repeats(world, monkeypatch):
    armed(world)
    spy = Spy(monkeypatch, "locked_modify_yaml")
    first = lane.add_private_term(world, "New Name", write=True)
    after_first = config_file(world).read_bytes()
    again = [lane.add_private_term(world, "New Name", write=True) for _ in range(3)]
    assert first["written"] is True and [r["written"] for r in again] == [False] * 3 and len(spy.calls) == 1
    assert config_file(world).read_bytes() == after_first and terms(world).count("New Name") == 1


# ------------------------------------------------------------------ what it needs to be there --

def test_a_world_with_no_config_is_refused_and_arm_is_pointed_at(cli, world):
    for extra in ((), ("--write",)):
        rc, out, err = cli("--private-term", "x", *extra)
        assert rc == 2 and "REFUSED" in err and "`arm` creates one" in err and listing(world) == []   # and nothing was created, not even a lock
    armed(world)                                                                          # the positive control
    rc, out, err = cli("--private-term", "x", "--write")
    assert rc == 0 and "x" in terms(world)


BROKEN = {
    "unreadable": "private_terms: [ZEBRAMARK, 'unterminated\n",
    "unknown-key": "never_leave: {categories: [secret]}\nbogus_ZEBRAMARK: 1\n",
    "top-level-list": "- a\n- b\n",
    "terms-not-strings": "private_terms: [1, 2]\n",
    "bad-redact": "redact: ['(ZEBRAMARK']\nprivate_terms: [Old]\n",
    "bad-tick": "tick: {send: 'false'}\nprivate_terms: [Old]\n",
    "two-documents": "private_terms: [Old]\n---\nprivate_terms: [Other]\n",
}


@pytest.mark.parametrize("write", [False, True], ids=["dry-run", "write"])
@pytest.mark.parametrize("kind", sorted(BROKEN))
def test_a_config_the_loader_refuses_is_refused_and_left_as_it_was(cli, world, kind, write):
    config_file(world).write_text(BROKEN[kind], encoding="utf-8")
    before = config_file(world).read_bytes()
    rc, out, err = cli("--private-term", "New Name", *(("--write",) if write else ()))
    assert rc == 2 and "REFUSED" in err and "commons-lane.sh status" in err and out == ""
    assert config_file(world).read_bytes() == before and listing(world) == [lane.CONFIG_NAME]
    assert MARK not in err                                                                # what it would not rewrite is not quoted


def test_the_positive_control_for_a_broken_config_is_a_valid_one(cli, world):
    config_file(world).write_text("private_terms: [Old]\n", encoding="utf-8")
    rc, out, err = cli("--private-term", "New Name", "--write")
    assert rc == 0 and terms(world) == ["Old", "New Name"]


@pytest.mark.parametrize("blank", ["", "   ", "\u3000", "\n\t"], ids=["empty", "spaces", "ideographic", "whitespace"])
def test_a_blank_term_is_refused(cli, world, blank):
    armed(world)
    before = config_file(world).read_bytes()
    rc, out, err = cli(f"--private-term={blank}", "--write")
    assert rc == 2 and "something in it" in err and config_file(world).read_bytes() == before
    assert lane.add_private_term(world, "ok", write=True)["added"] is True                # the positive control


def test_a_term_that_is_not_text_is_refused_by_the_function(world):
    armed(world)
    for bad in (None, 7, ["a"], b"bytes"):
        with pytest.raises(lane.ArmRefused, match="something in it"):
            lane.add_private_term(world, bad, write=True)


@pytest.mark.parametrize("lone", ["\udcff", "\ud800", "\udfff", "\ud83d\ude00"], ids=["dcff", "d800", "dfff", "a-pair-as-two-code-points"])
def test_a_term_that_cannot_be_written_as_text_is_refused_before_the_lock_and_is_never_quoted(cli, world, monkeypatch, lone):
    # A byte on the command line that is not UTF-8 reaches Python as a lone surrogate. The sanctioned writer refuses it too, but
    # inside the lock and quoting up to 80 characters of what it was handed: the refusal has to come first and say nothing of it.
    armed(world)
    before = config_file(world).read_bytes()
    spy = Spy(monkeypatch, "acquire_lock")
    bad = f"{MARK} {lone} Secret"
    for extra in ((), ("--write",)):
        rc, out, err = cli(f"--private-term={bad}", *extra)
        assert rc == 2 and "UTF-8" in err and MARK not in out + err and "Secret" not in out + err
    with pytest.raises(lane.ArmRefused, match="UTF-8") as exc:
        lane.add_private_term(world, bad, write=True)
    assert MARK not in str(exc.value) and config_file(world).read_bytes() == before and spy.calls == []
    assert lane.add_private_term(world, MARK, write=True)["added"] is True                  # the positive control: a clean term is added, under the lock
    assert len(spy.calls) == 1


def test_a_missing_or_unresolved_world_is_a_refusal_and_is_not_created(cli, world, tmp_path, monkeypatch):
    missing = tmp_path / "no-such-world"
    monkeypatch.setattr(lane, "_default_world_dir", lambda: missing)
    rc, out, err = cli("--private-term", "x", "--write")
    assert rc == 2 and "no world directory" in err and not missing.exists()
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    rc, out, err = cli("--private-term", "x", "--write")
    assert rc == 2 and "no world directory" in err


# ------------------------------------------------------------------- a peer writing at the same time --

def test_a_term_a_peer_adds_while_the_lock_is_held_is_kept(world, monkeypatch):
    """The composed change is composed again inside the lock: a pre-lock copy written over it would lose the peer's term."""
    armed(world, "Old Name")
    real = _fileops.acquire_lock

    def peer_got_there_first(lock_path, *a, **kw):
        got = real(lock_path, *a, **kw)
        data = raw(world)
        data["private_terms"].append("Peer Name")
        config_file(world).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return got

    monkeypatch.setattr(_fileops, "acquire_lock", peer_got_there_first)
    res = lane.add_private_term(world, "New Name", write=True)
    assert res["added"] is True and terms(world) == ["Old Name", "Peer Name", "New Name"]


def test_the_same_term_added_by_a_peer_meanwhile_is_not_added_twice_and_not_rewritten(world, monkeypatch):
    armed(world, "Old Name")
    real, stamps = _fileops.acquire_lock, []

    def peer_added_the_same(lock_path, *a, **kw):
        got = real(lock_path, *a, **kw)
        data = raw(world)
        data["private_terms"].append("New Name")
        config_file(world).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        stamps.append(config_file(world).stat().st_mtime_ns)
        return got

    monkeypatch.setattr(_fileops, "acquire_lock", peer_added_the_same)
    res = lane.add_private_term(world, "New Name", write=True)
    assert res["added"] is False and res["written"] is False
    assert terms(world) == ["Old Name", "New Name"] and config_file(world).stat().st_mtime_ns == stamps[0]


def test_a_config_that_is_removed_while_the_lock_is_held_is_not_re_created(world, monkeypatch):
    """Without the check inside the lock, the writer would materialize a file holding only the term: no tick, no other key."""
    armed(world)
    real = _fileops.acquire_lock

    def peer_removed_it(lock_path, *a, **kw):
        got = real(lock_path, *a, **kw)
        config_file(world).unlink()
        return got

    monkeypatch.setattr(_fileops, "acquire_lock", peer_removed_it)
    with pytest.raises(lane.ArmRefused, match="no commons-lane.yaml"):
        lane.add_private_term(world, "New Name", write=True)
    assert not config_file(world).exists()


# ------------------------------------------------------------------------- how it is written --

def test_it_writes_through_the_sanctioned_writer_and_a_dry_run_never_calls_it(world, monkeypatch):
    armed(world)
    spy = Spy(monkeypatch, "locked_modify_yaml")
    lane.add_private_term(world, "New Name")
    assert spy.calls == []
    lane.add_private_term(world, "New Name", write=True)
    assert spy.calls == [config_file(world)]


@pytest.mark.parametrize("silent", ["writes nothing", "writes other bytes"])
def test_a_write_that_did_not_land_is_an_error_and_not_a_success(cli, world, monkeypatch, silent):
    armed(world)

    def nothing(path, modifier, *a, **kw):
        return None

    def other(path, modifier, *a, **kw):
        Path(path).write_text("private_terms: [other]\n", encoding="utf-8")

    monkeypatch.setattr(_fileops, "locked_modify_yaml", nothing if silent == "writes nothing" else other)
    rc, out, err = cli("--private-term", TERM, "--write")
    assert rc == 1 and "ERROR" in err and "not what was composed" in err and "added a private term" not in out
    assert MARK not in err and MARK not in out


def test_a_composed_config_that_does_not_read_back_is_never_written(world, monkeypatch):
    armed(world)
    before = config_file(world).read_bytes()
    real = lane.parse_config

    def lying(data):
        cfg = real(data)
        return {**cfg, "daily_cap": 0} if isinstance(data, dict) and "New Name" in (data.get("private_terms") or []) else cfg

    monkeypatch.setattr(lane, "parse_config", lying)
    with pytest.raises(RuntimeError, match="nothing was written"):
        lane.add_private_term(world, "New Name", write=True)
    assert config_file(world).read_bytes() == before


# ----------------------------------------------------------------------- the term is data, not structure --

NASTY = [
    "Rosie's Bakery", 'He said "hi" and left', "colon: space and # hash", "- dash item", "[flow, seq] {a: b}",
    "*alias &anchor !!str tag", '!!python/object/apply:os.system ["touch PWNED"]', "--- document start", "... document end",
    "two lines\nevil: true", "tabs\tand\r\nCRLF", "\u65e5\u672c\u8a9e\u306e\u30d1\u30f3\u5c4b", "%YAML 1.1 and %TAG ! tag:x,2000:",
    "~", "null", "true", "12345", "2026-10-18", "0x1F", "? question", "| pipe > gt", "@at and `tick", "100% sure: %s %n",
]


@pytest.mark.parametrize("term", NASTY)
def test_member_text_is_data_never_yaml_structure(world, term):
    armed(world)
    res = lane.add_private_term(world, term, write=True)
    data = raw(world)
    want = unicodedata.normalize("NFKC", term).strip()
    assert res["added"] is True and set(data) == {"never_leave", "private_terms", "redact", "tick"}
    assert data["private_terms"] == ["Old Name", want] and terms(world)[-1] == want
    assert data["tick"] == {"agent": "alpha", "every_minutes": 60, "send": False} and not os.path.exists("PWNED")


# ----------------------------------------------------------------------- the term is not in any output --

def test_the_term_is_in_no_output_of_any_path_and_is_in_the_file_it_was_added_to(cli, world):
    armed(world)
    paths = [("dry run", ()), ("write", ("--write",)), ("already held", ("--write",))]
    for label, extra in paths:
        rc, out, err = cli("--private-term", TERM, *extra)
        assert rc == 0 and MARK not in out + err, label
    assert MARK in config_file(world).read_text(encoding="utf-8")                          # the control: the marker is visible where it lives
    config_file(world).write_text("private_terms: [ZEBRAMARK, 'unterminated\n", encoding="utf-8")
    for extra in ((), ("--write",)):
        rc, out, err = cli("--private-term", TERM, *extra)
        assert rc == 2 and MARK not in out + err
    config_file(world).unlink()
    rc, out, err = cli("--private-term", TERM, "--write")
    assert rc == 2 and MARK not in out + err
    rc, out, err = cli("--private-term", TERM, "--private-term", "other", "--write")
    assert rc == 2 and MARK not in out + err


# -------------------------------------------------------------------------------- the seams --

def _lesson(content):
    return lane.make_candidate("reasoning-bank", {
        "id": "rb-7", "status": "active", "type": "failure", "applies_to": "framework",
        "title": "Verify a write by reading it back, not by trusting the exit code", "content": content,
        "category": "verification", "tags": ["verification", "evidence"],
        "when_to_use": {"conditions": ["about to report a write as done"]}, "created": "2026-11-20T10:00:00"})


def _screened(world, content):
    return lane.generalize(_lesson(content), "agent-operations", lane.effective_config(world), env_id="world-1")


@pytest.mark.parametrize("spelling", ["Willow Hollow", "willow-hollow", "WILLOW_HOLLOW"])
def test_a_lesson_naming_the_added_term_is_refused_after_the_add_and_was_not_before(world, spelling):
    """The producer/consumer seam: the screen reads what add-term wrote. A hand-built config lets both halves agree forever."""
    armed(world, "Old Name")
    new = f"After the deploy at {spelling} the file on disk was stale. Read it back before reporting that the write landed."
    old = "After the deploy at Old Name the file on disk was stale. Read it back before reporting that the write landed."
    assert _screened(world, new)["record"]                                                # not screened yet
    with pytest.raises(lane.Refused) as exc:
        _screened(world, old)
    assert exc.value.reason == "residual:PRIVATE_TERM"                                    # the earlier name is refused already
    lane.add_private_term(world, "Willow Hollow", write=True)
    with pytest.raises(lane.Refused) as exc:
        _screened(world, new)
    assert exc.value.reason == "residual:PRIVATE_TERM"
    with pytest.raises(lane.Refused) as exc:
        _screened(world, old)
    assert exc.value.reason == "residual:PRIVATE_TERM"                                    # and still is: nothing was dropped
    assert _screened(world, "After the deploy the file on disk was stale. Read it back before reporting that the write landed.")["record"]


def test_the_rules_hash_changes_so_queued_rows_are_judged_again(world):
    armed(world)
    before = lane.rules_hash(lane.effective_config(world))
    lane.add_private_term(world, "New Name", write=True)
    assert lane.rules_hash(lane.effective_config(world)) != before
    mid = lane.rules_hash(lane.effective_config(world))
    lane.add_private_term(world, "New Name", write=True)
    assert lane.rules_hash(lane.effective_config(world)) == mid                           # and a repeat changes nothing


def test_the_tick_reads_the_file_after_add_term_as_armed_for_the_same_agent_and_not_sending(world):
    armed(world)
    kw = dict(world_dir=world, role="", state={}, now=NOW, force=False)
    before = TICK.decide(agent="alpha", **kw)
    lane.add_private_term(world, "New Name", write=True)
    after = TICK.decide(agent="alpha", **kw)
    assert before["due"] is True and after["due"] is True and after["tick"] == before["tick"] and after["tick"]["send"] is False
    assert TICK.decide(agent="bravo", **kw)["reason"] == "other_agent"


# --------------------------------------------------------------------------------- the CLI shape --

def test_the_term_is_required_and_there_is_no_flag_to_turn_sending_on(world, monkeypatch):
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    for argv in (["add-term"], ["add-term", "--private-term", "x", "--send"], ["add-term", "--write"]):
        with pytest.raises(SystemExit) as exc:
            lane.main(argv)
        assert exc.value.code == 2


def test_exactly_one_term_per_call_so_a_second_is_never_dropped_without_a_word(cli, world):
    armed(world)
    before = config_file(world).read_bytes()
    rc, out, err = cli("--private-term", "First", "--private-term", "Second", "--write")
    assert rc == 2 and "exactly one" in err and config_file(world).read_bytes() == before
    rc, out, err = cli("--private-term", "First", "--write")                              # the positive control
    assert rc == 0 and terms(world) == ["Old Name", "First"]


def test_a_term_that_starts_with_a_dash_is_bound_by_the_equals_form_only(cli, world, monkeypatch):
    armed(world)
    rc, out, err = cli("--private-term=-Rosie", "--write")
    assert rc == 0 and terms(world)[-1] == "-Rosie"
    monkeypatch.setattr(lane, "_default_world_dir", lambda: world)
    with pytest.raises(SystemExit) as exc:                                                # the separate form is read as an option
        lane.main(["add-term", "--private-term", "-Odd", "--write"])
    assert exc.value.code == 2 and terms(world) == ["Old Name", "-Rosie"]


def test_the_wrapper_routes_add_term_and_only_dry_runs_or_is_refused(world, tmp_path, monkeypatch):
    """One hermetic subprocess through commons-lane.sh. The world is the scratch one only if the printed path says so."""
    armed(world)
    before = config_file(world).read_bytes()
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    dry = TICK.run_wrapper(["add-term", "--private-term", "New Name"], 120)
    assert dry.rc == 0, dry.err
    assert "Would add a private term" in dry.out and str(config_file(world)) in dry.out and config_file(world).read_bytes() == before
    bare = TICK.run_wrapper(["add-term"], 120)
    assert bare.rc == 2 and config_file(world).read_bytes() == before
    empty = tmp_path / "empty-world"
    empty.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(empty))
    none = TICK.run_wrapper(["add-term", "--private-term", "New Name", "--write"], 120)
    assert none.rc == 2 and "no commons-lane.yaml" in none.err and listing(empty) == []
