"""No value in working memory costs a Mind its checkpoint or the text it reads after a compaction ().

The store takes any value for all but two of its slots, and any character. Stored through its own command, each of
these ended the PreCompact hook with a traceback and no checkpoint, at every compaction until the value changed:

    active_context   a sentence, a JSON string, a list or a number in place of its map
    any slot         half of a surrogate pair, which the store keeps escaped and libyaml's dumper refuses

and with a sentence, a map or a number as the encoding queue the checkpoint was written and postcompact-restore.py
ended with a traceback before its first line, the kept lines included. Neither is seen: the harness asks for no exit
code of these hooks. In a judged run four of twelve restore texts called the checkpoint missing, and behind five more
compactions there was no restore text at all; which value was behind that is not known.

The chain under test is the real one, in one process: the store's set and append, the checkpoint, the banner, the slot
restore.
"""
import argparse
import importlib.util
import io
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402

FULL = "=== CONTEXT RESTORED (post-compaction) ==="
SHORT = "=== CONTEXT RESTORED (post-compaction, degraded) ==="
RULE = "==========================================="
REARM = 'ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>"'
RESTORE_CALL = "bash core/scripts/compact-restore-slots.sh"
ENTRY_CALL = "bash core/scripts/iteration-open.sh --apply"
CLI_ACTION = "ACTION: The stop hook will fire next. Re-enter /aspirations loop."
CLI_NO_CHECKPOINT = "ACTION: Re-enter /aspirations loop. Phase -0.5c will skip"
KEPT = "- 2026-12-21: an aspire only walks me there, so greet with say"
GOAL = "g-001-01"

#: What a Mind can type at a slot, and what the store then holds.
VALUES = {
    "a sentence": ("greeted the smith at the gate", "greeted the smith at the gate"),
    "a JSON string": ('"greeted the smith"', "greeted the smith"),
    "a list": ('["greeted the smith"]', ["greeted the smith"]),
    "a map": ('{"note": "greeted the smith"}', {"note": "greeted the smith"}),
    "a number": ("7", 7),
    "half an emoji": ('{"summary": "greeted the smith \\ud83d"}', {"summary": "greeted the smith \ud83d"}),
}
#: Every slot that the checkpoint or the banner reads by name.
SLOTS = ("active_context", "encoding_queue", "micro_hypotheses", "knowledge_debt", "known_blockers", "blocked_sleep_until",
         "conclusions", "sensory_buffer", "episode_chain", "domain_data", "recent_violations", "session_goal")


def _module(name, stem):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Home:
    """One agent's session dir, with the store's own commands and the three scripts of a compaction bound to it."""

    def __init__(self, monkeypatch, tmp_path, capsys):
        self.monkeypatch, self.capsys = monkeypatch, capsys
        self.agent = tmp_path / "agents" / "residentagent"
        self.session = self.agent / "session"
        self.world = tmp_path / "world"
        self.session.mkdir(parents=True)
        self.world.mkdir()
        self.wm = self.session / "working-memory.yaml"
        self.checkpoint = self.session / "compact-checkpoint.yaml"
        self.anchor = self.session / "iteration-checkpoint.json"
        monkeypatch.setenv("MIND_AGENT", "residentagent")
        monkeypatch.setenv("BODY_WM_PATH", str(self.wm))
        for name in ("MIND_SID", "LOOP_PROFILE", "MIND_TRANSCRIPT_PATH"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(_paths, "AGENT_DIR", self.agent)
        monkeypatch.setattr(_paths, "WORLD_DIR", self.world)
        monkeypatch.setitem(sys.modules, "_paths", _paths)
        self.writer = _module("precompact_checkpoint_odd", "precompact-checkpoint")
        self.reader = _module("postcompact_restore_odd", "postcompact-restore")
        self.slots = _module("compact_restore_slots_odd", "compact-restore-slots")
        self.store = self.writer.read_wm.__globals__  # the wm module that the writer itself bound (guard-1415)
        for mod in (self.writer, self.reader, self.slots):
            monkeypatch.setattr(mod, "AGENT_DIR", self.agent)
            monkeypatch.setattr(mod, "CHECKPOINT_PATH", self.checkpoint)
        monkeypatch.setattr(self.writer, "WM_PATH", self.wm)
        monkeypatch.setattr(self.writer, "body_state_path", lambda name, filename, sid=None: self.session / filename)
        monkeypatch.setattr(self.reader, "ITERATION_CKPT_PATH", self.anchor)
        monkeypatch.setattr(self.reader, "_kept_lines", lambda: ["WHAT YOU KEPT FROM BEFORE (newest first):", KEPT, ""])
        self.store["write_yaml"](self.wm, {"session_id": "sid-1", "encoding_queue": [], "slot_meta": {}, "slots": {
            "loop_state": {"goals_completed": 12}, "active_context": {"summary": None, "retrieval_manifest": None}}})

    def _type(self, command, slot, text):
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        self.store[command](argparse.Namespace(slot=slot))

    def set(self, slot, text):
        self._type("cmd_set", slot, text)

    def append(self, slot, text):
        self._type("cmd_append", slot, text)

    def held(self, slot):
        doc = self.store["read_wm"]()
        return doc[slot] if slot == "encoding_queue" else doc["slots"][slot]

    def select_a_goal(self):
        self.anchor.write_text(json.dumps({"goal_id": GOAL, "aspiration_id": "asp-001", "source": "world",
                                           "phase": "selected", "selected_at": "2026-12-21T19:00:00"}), encoding="utf-8")

    def compact(self):
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        self.writer.main()

    def saved(self):
        return yaml.safe_load(self.checkpoint.read_text(encoding="utf-8"))

    def rows(self):
        """What compaction-placement.jsonl counted."""
        path = self.session / "compaction-placement.jsonl"
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def banner(self, resident=True):
        for name, value in (("ZAKCODE_SESSION", "sid-1" if resident else None), ("CLAUDECODE", None if resident else "1")):
            self.monkeypatch.setenv(name, value) if value else self.monkeypatch.delenv(name, raising=False)
        self.capsys.readouterr()
        for stream in (sys.stdout, sys.stderr):  # as the script does when it starts: pytest swapped its streams since
            stream.reconfigure(encoding="utf-8", errors="replace")
        self.reader.main()
        got = self.capsys.readouterr()
        return got.out, got.err

    def restore_slots(self):
        self.capsys.readouterr()
        self.slots.main()
        return self.capsys.readouterr().out


@pytest.fixture
def home(monkeypatch, tmp_path, capsys):
    return Home(monkeypatch, tmp_path, capsys)


def _assert_whole(out, *, resident=True, goal=True):
    """One banner from its head to its rule, with everything a Mind needs to go on, in the order it needs it."""
    assert out.count("=== CONTEXT RESTORED") == 1 and out.rstrip().endswith(RULE), out
    needed = [REARM] + [f"goal_id:       {GOAL}"] * goal + [KEPT] + ([RESTORE_CALL, ENTRY_CALL] if resident else [CLI_ACTION])
    assert [n for n in needed if n not in out] == [], out
    assert sorted(needed, key=out.index) == needed, "re-arm, goal, kept lines, then the way back in"


# --- the whole chain, for every slot that is read by name and every value the store takes -----------------------------

@pytest.mark.parametrize("value", list(VALUES))
@pytest.mark.parametrize("slot", SLOTS)
def test_whatever_a_slot_holds_the_mind_gets_its_whole_banner_and_its_slots_back(home, slot, value):
    typed, held = VALUES[value]
    home.select_a_goal()
    home.set(slot, typed)
    assert home.held(slot) == held, "precondition: the store takes it as it is"

    home.compact()
    assert len(home.rows()) == 1
    saved = home.saved()
    assert (saved["encoding_queue"] in ([held], held)) if slot == "encoding_queue" else (saved["all_slots"][slot] == held)

    out, err = home.banner()
    assert out.startswith(FULL) and "not shown" not in err, (out, err)
    _assert_whole(out)
    assert "goals_completed=12" in out, "the rest of the state stands beside the odd value"

    said = home.restore_slots()
    assert "slots recovered" in said or "restore SKIPPED" in said, said
    assert not home.checkpoint.exists() and home.held(slot) == held


@pytest.mark.parametrize("typed,shown", [("greeted the smith, next the well", "greeted the smith, next the well"),
                                         ('["greeted the smith", "next the well"]', "['greeted the smith', 'next the well']")])
def test_words_in_the_context_slot_are_the_last_context(home, typed, shown):
    home.set("active_context", typed)
    home.compact()
    assert f"LAST CONTEXT: {shown}\n" in home.banner()[0]


def test_a_context_map_reads_as_before(home):
    home.set("active_context", json.dumps({"summary": "greeted the smith", "experience_refs": [],
                                           "retrieval_manifest": {"goal_id": GOAL, "goal_title": "greet"}}))
    home.compact()
    out, _ = home.banner()
    assert "LAST CONTEXT: greeted the smith\n" in out and f"RETRIEVAL STATE: {GOAL} (greet)" in out


def test_a_list_of_blockers_reads_as_before(home):
    home.set("known_blockers", json.dumps([{"blocker_id": "b-1", "reason": "the gate is shut", "resolution": None},
                                           {"blocker_id": "b-2", "reason": "rain", "resolution": "it stopped"}]))
    home.compact()
    out, _ = home.banner()
    assert "BLOCKERS: 1 unresolved\n" in out and "the gate is shut" in out and "rain" not in out


@pytest.mark.parametrize("typed,shown", [
    ("the gate is shut", "  the gate is shut\n"),
    ('{"blocker_id": "b-1", "reason": "the gate is shut"}', "  b-1: the gate is shut\n"),
    ('["the gate is shut", null, {"blocker_id": "b-2", "reason": "rain", "resolution": "it stopped"}]', "  the gate is shut\n"),
])
def test_a_blocker_that_is_no_list_entry_of_the_usual_kind_is_shown_too(home, typed, shown):
    home.set("known_blockers", typed)
    home.compact()
    assert "BLOCKERS: 1 unresolved\n" + shown in home.banner()[0]


def test_a_single_blocker_with_its_resolution_is_not_shown(home):
    home.set("known_blockers", '{"blocker_id": "b-2", "reason": "rain", "resolution": "it stopped"}')
    home.compact()
    assert "BLOCKERS" not in home.banner()[0]


@pytest.mark.parametrize("reason", [{"why": "the gate is shut"}, ["the gate is shut"], 7])
def test_a_deferral_that_is_no_text_still_names_the_goal_as_deferred(home, reason):
    """The store keeps such a value when a blocker reference comes with it."""
    (home.world / "aspirations.jsonl").write_text(json.dumps(
        {"id": "asp-001", "goals": [{"id": GOAL, "status": "pending", "defer_reason": reason}]}) + "\n", encoding="utf-8")
    home.select_a_goal()
    home.compact()
    out, _ = home.banner()
    _assert_whole(out)
    assert f"it is DEFERRED (status 'pending', defer_reason: {reason})" in out


@pytest.mark.parametrize("status", [7, ["pending"], {"is": "pending"}])
def test_a_goal_whose_status_is_no_text_is_still_named(home, status):
    (home.world / "aspirations.jsonl").write_text(json.dumps(
        {"id": "asp-001", "goals": [{"id": GOAL, "status": status}]}) + "\n", encoding="utf-8")
    home.select_a_goal()
    home.compact()
    _assert_whole(home.banner()[0])


@pytest.mark.parametrize("source", [7, ["world"], {"queue": "world"}])
def test_an_anchor_whose_source_is_no_text_still_names_its_goal(home, source):
    home.select_a_goal()
    home.anchor.write_text(json.dumps({**json.loads(home.anchor.read_text(encoding="utf-8")), "source": source}), encoding="utf-8")
    home.compact()
    _assert_whole(home.banner()[0])


@pytest.mark.parametrize("older", ["compact_count: [1\nb: }\n", "- a list\n", "compact_count: three\n"])
def test_an_older_checkpoint_that_cannot_be_read_gives_way_to_the_new_one(home, older):
    home.checkpoint.write_text(older, encoding="utf-8")
    home.compact()
    assert "the older checkpoint cannot be read" in home.capsys.readouterr().err
    assert home.saved()["compact_count"] == 1 and home.banner()[0].startswith(FULL)


@pytest.mark.parametrize("typed,shown", [("ask the smith about iron", "1. ask the smith about iron"),
                                         ('{"observation": "iron is short", "target_article": "trade", "encoding_score": 0.5}',
                                          "1. [0.5] iron is short -> trade"),
                                         ("7", "1. 7")])
def test_a_queue_that_is_no_list_is_one_item_now_and_at_the_next_two_compactions(home, typed, shown):
    home.set("encoding_queue", typed)
    home.compact()
    out, _ = home.banner()
    assert "ENCODING QUEUE: 1 items pending" in out and f"  {shown}\n" in out
    held = home.held("encoding_queue")
    for prior in ([held], [held, held]):  # nobody consumed the checkpoint before
        home.compact()
        assert (home.saved()["encoding_queue"], home.saved()["prior_encoding_items"]) == ([held], prior)


def test_what_was_queued_last_stands_before_what_an_earlier_compaction_saved(home):
    home.set("encoding_queue", "iron is short")
    home.compact()
    home.set("encoding_queue", "the well is dry")
    home.compact()
    assert "  1. the well is dry\n  2. iron is short\n" in home.banner()[0]


def test_a_checkpoint_of_the_version_before_with_a_queue_in_words_is_no_heap_of_letters(home):
    home.checkpoint.write_text("compact_count: 1\nencoding_queue: iron\n", encoding="utf-8")
    home.compact()
    assert (home.saved()["compact_count"], home.saved()["prior_encoding_items"]) == (2, ["iron"])


@pytest.mark.parametrize("score,shown", [("high", "high"), (None, "None"), (0.625, "0.6"), (1, "1.0")])
def test_a_score_in_words_costs_no_banner(home, score, shown):
    home.append("encoding_queue", json.dumps({"observation": "iron is short", "target_article": "trade", "encoding_score": score}))
    home.compact()
    assert f"  1. [{shown}] iron is short -> trade\n" in home.banner()[0]


def test_half_an_emoji_comes_back_from_the_checkpoint_as_it_was(home):
    home.append("encoding_queue", '{"observation": "the smith said \\ud83d", "target_article": "trade", "encoding_score": 0.5}')
    home.compact()
    assert home.saved()["encoding_queue"][0]["observation"] == "the smith said \ud83d"
    assert "1. [0.5] the smith said" in home.banner()[0]


# --- what no value explains: one fault still costs only what it touches -----------------------------------------------

def _broken_section(home):
    """A real document that the long text cannot read: the snapshot command takes any map."""
    (home.session / "reasoning-snapshot.yaml").write_text("current_reasoning: iron first\n", encoding="utf-8")


@pytest.mark.parametrize("goal", [True, False])
@pytest.mark.parametrize("resident", [True, False])
def test_a_fault_in_the_long_text_still_leaves_the_short_one(home, resident, goal):
    if goal:
        home.select_a_goal()
    home.compact()
    _broken_section(home)
    out, err = home.banner(resident)
    assert out.startswith(SHORT), out
    _assert_whole(out, resident=resident, goal=goal)
    why = re.search(r"compact-checkpoint\.yaml is there, but its long text failed \((\w+): ", out)
    assert why and why.group(1) in err, "the reader and the log both get the fault's name"
    assert "missing" not in out.split(REARM)[0], "the checkpoint is not missing, and compact-restore-slots.sh still wants it"
    assert "slots recovered" in home.restore_slots()


def test_a_resident_without_a_goal_in_flight_still_gets_the_way_back_in(home):
    out, err = home.banner()
    assert out.startswith(SHORT) and "compact-checkpoint.yaml missing" in out and "no goal is recorded as in flight" in out
    assert out.index(REARM) < out.index(KEPT) < out.index(ENTRY_CALL) and RESTORE_CALL not in out
    assert out.rstrip().endswith(RULE) and "IN-FLIGHT GOAL" not in out and "no compact-checkpoint.yaml" in err


def test_claude_code_without_checkpoint_and_goal_gets_the_kept_lines_and_nothing_else(home):
    out, _ = home.banner(resident=False)
    assert out == f"WHAT YOU KEPT FROM BEFORE (newest first):\n{KEPT}\n\n"


@pytest.mark.parametrize("anchor", ["[]", '"g-001-01"', "7"])
def test_an_anchor_that_is_no_map_is_no_anchor(home, anchor):
    home.anchor.write_text(anchor, encoding="utf-8")
    home.compact()
    out, _ = home.banner()
    assert out.startswith(FULL) and "IN-FLIGHT GOAL" not in out and ENTRY_CALL in out


def test_a_checkpoint_that_cannot_be_written_is_counted_and_still_reported(home, monkeypatch):
    home.select_a_goal()

    def full_disk(*_a, **_k):
        raise OSError("no space left on device")

    monkeypatch.setattr(home.writer.os, "replace", full_disk)
    with pytest.raises(OSError):
        home.compact()
    monkeypatch.undo()
    assert not home.checkpoint.exists()
    (row,) = home.rows()
    assert (row["goal_id"], row["trigger"]) == (GOAL, "auto"), "the compaction happens whatever became of its checkpoint"
