"""The program risk list: _risk_lines.py (the one reader), risk-lines.py (readings, answers, upkeep) and its seed.

What must not break: a reading that could not be taken is never a number and never a failing line; one odd reading
files nothing; a line in trouble gets exactly one open goal; and a list nobody checked against the Program never
reads as "hold".
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
CONFIG = SCRIPTS.parent / "config"
sys.path.insert(0, str(SCRIPTS))

import _risk_lines as rl  # noqa: E402
import predicate  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

NOW = datetime(2026, 5, 20, 12, 0, 0)
PROGRAM = "# Widgets\n\nWe make widgets people keep.\n\n## Selling\n\nA buyer gets a widget the same day.\n\n### Returns\n\nFree.\n\n## Team\n\nFive of us.\n"


def line(**over):
    raw = {"holds": "The pile stays small", "protects": "every program", "then": "Land the oldest first. Then rest",
           "reads": {"type": "metric_threshold", "command": "bash world/scripts/pile.sh", "max": 10},
           "limit_because": "ten is a day of reviews"}
    raw.update(over)
    raw = {k: v for k, v in raw.items() if v is not None}
    got, bad = rl._line("rl-pile", "The pile", raw)
    assert bad == [], bad
    return got


def node(*sections, excused="{}"):
    body = "\n".join("## %s\n\n```yaml\n%s\n```\n" % (head, text) for head, text in sections)
    return "---\ntopic: x\n---\n# Program risks\n\n%s\n## Parts of the Program that need no line\n\n```yaml\n%s\n```\n" % (body, excused)


PILE = """holds: The pile stays small
protects: A buyer gets a widget the same day.
reads: {type: metric_threshold, command: "bash world/scripts/pile.sh", max: 10}
limit_because: ten is a day of reviews
then: Land the oldest first. Then rest
answered_by: [asp-7]
adds_to_it: [asp-9]"""


def readings(*pairs, line_id="rl-pile", box="box-a"):
    """Rows from (hours ago, value) pairs; a bool is a yes/no reading, a string is a reading that failed."""
    rows = []
    for hours, v in pairs:
        row = {"_at": NOW - timedelta(hours=hours), "line": line_id, "kind": "reading", "box": box}
        row.update({"note": v} if isinstance(v, str) else {"holds": v} if isinstance(v, bool) else {"value": v})
        rows.append(row)
    return sorted(rows, key=lambda r: r["_at"])


def state(ln, *pairs):
    return rl.state_of(ln, readings(*pairs), NOW)["state"]


# ------------------------------------------------------------------ the list


def test_the_seed_is_a_usable_list_whose_commands_may_run():
    led = rl.parse((CONFIG / "risk-lines-seed.md").read_text(encoding="utf-8"))
    assert led["problems"] == [] and len(led["lines"]) == 3
    for ln in led["lines"]:
        assert ln["protects"] == rl.EVERY_PROGRAM and ln["limit_because"] and ln["then"]
        assert predicate._command_allowed(ln["reads"]["command"])


@pytest.mark.parametrize("change, says", [
    ({"holds": None}, "holds is missing"), ({"then": " "}, "then is missing"), ({"protects": None}, "protects is missing"),
    ({"limit_because": None}, "limit_because is missing"), ({"reads": None}, "reads is missing"),
    ({"reads": {"type": "metric_threshold", "command": "bash x"}}, "needs a max or a min"),
    ({"reads": {"type": "file_exists", "command": "bash x"}}, "reads.type"),
    ({"reads": {"hand": "Is it up?", "type": "metric_threshold"}}, "nothing else"),
    ({"every_hours": 0}, "every_hours"), ({"warn_days": "soon"}, "warn_days"), ({"by": "soon"}, "not a date"),
    ({"status": "paused"}, "status must be"), ({"status": "retired"}, "retired_because"), ({"owner": "x"}, "unknown key"),
])
def test_an_unusable_line_is_named_and_says_what_is_wrong(change, says):
    raw = {"holds": "h", "protects": "a real passage from the program", "then": "t", "limit_because": "b",
           "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}}
    raw.update(change)
    _got, bad = rl._line("rl-x", "t", {k: v for k, v in raw.items() if v is not None})
    assert any(says in b for b in bad), bad


def test_one_bad_section_does_not_hide_its_neighbours():
    led = rl.parse(node(("rl-pile: The pile", PILE), ("rl-broken: x", "holds: [unclosed"), ("rl-pile: again", PILE),
                        ("rl Bad Name", PILE)))
    assert [ln["id"] for ln in led["lines"]] == ["rl-pile"]
    assert {p["where"] for p in led["problems"]} == {"rl-broken", "rl-pile", "rl Bad Name"}


@pytest.mark.parametrize("head", ["rl-pile_two: The pile", "rl-pile.two: The pile", "rl-pile-: The pile", "rl-pile,two: The pile"])
def test_a_stray_character_in_a_heading_id_is_a_problem_and_never_a_shorter_id(head):
    led = rl.parse(node((head, PILE)))
    assert led["lines"] == [], "the id must not be cut at the stray character"
    assert any("a line's heading is" in p["what"] for p in led["problems"]), led["problems"]


@pytest.mark.parametrize("head, ident, title", [
    ("rl-pile: The pile", "rl-pile", "The pile"), ("rl-pile-two: The pile", "rl-pile-two", "The pile"),
    ("rl-pile The pile", "rl-pile", "The pile"), ("rl-pile", "rl-pile", "")])
def test_a_well_formed_heading_still_gives_its_id_and_its_title(head, ident, title):
    m = rl.LINE_HEAD_RE.match("## " + head)
    assert m and (m.group(1), m.group(2)) == (ident, title)


def test_a_missing_or_undecodable_list_never_raises(tmp_path):
    assert rl.load(tmp_path / "none.md")["present"] is False
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00## rl-x")
    got = rl.load(tmp_path / "bad.md")
    assert got["present"] and got["error"] and got["lines"] == []


def test_past_the_cap_the_list_says_so():
    led = rl.parse(node(*[("rl-n%d: n" % i, PILE) for i in range(rl.MAX_LINES + 1)]))
    assert any("at most" in p["what"] for p in led["problems"])


def test_a_short_protects_quote_is_a_list_problem_not_coverage():
    """A quote under MIN_QUOTE_CHARS flattened characters is too short to be real:
    it can match anywhere in the text and reads as coverage without covering."""
    # A quote that is exactly at the floor should pass
    at_floor = "a" * rl.MIN_QUOTE_CHARS
    _got, bad = rl._line("rl-x", "t", {
        "holds": "h", "protects": at_floor, "then": "t",
        "limit_because": "b", "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}})
    assert not any("protects is only" in b for b in bad), bad
    # A quote one char under the floor should be a problem
    under_floor = "a" * (rl.MIN_QUOTE_CHARS - 1)
    _got, bad = rl._line("rl-x", "t", {
        "holds": "h", "protects": under_floor, "then": "t",
        "limit_because": "b", "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}})
    assert any("protects is only" in b and "can match anywhere" in b for b in bad), bad
    # "every program" is exempt (13 chars, the sentinel)
    _got, bad = rl._line("rl-x", "t", {
        "holds": "h", "protects": "every program", "then": "t",
        "limit_because": "b", "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}})
    assert not any("protects is only" in b for b in bad), bad
    # The check measures the flattened form, not the raw string
    _got, bad = rl._line("rl-x", "t", {
        "holds": "h", "protects": "**short**", "then": "t",  # flattens to "short" (5 chars)
        "limit_because": "b", "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}})
    assert any("protects is only 5" in b for b in bad), bad
    # A real passage from the Program passes
    _got, bad = rl._line("rl-x", "t", {
        "holds": "h", "protects": "A buyer gets a widget the same day.", "then": "t",
        "limit_because": "b", "reads": {"type": "metric_threshold", "command": "bash x", "max": 1}})
    assert not any("protects is only" in b for b in bad), bad


# ------------------------------------------------------------------ states


def test_one_odd_reading_is_checked_again_and_two_are_trouble():
    assert state(line()) == "new"
    assert state(line(), (30, 4), (1, 5)) == "ok"
    assert state(line(), (30, 4), (1, 11)) == "checking"
    assert state(line(), (2, 12), (1, 11)) == "crossed"
    assert state(line(), (2, 12), (1, 9)) == "ok"
    assert state(line(), (30, 4), (1.01, 12), (1, 12)) == "checking", "two boxes reading in the same minute are one look"


def test_a_steady_climb_is_seen_before_it_gets_there_and_one_spike_is_not_a_climb():
    climb = rl.state_of(line(), readings((72, 2), (48, 4), (24, 6), (1, 8)), NOW)
    assert climb["state"] == "heading" and 0 < climb["days_to_limit"] < 2
    assert state(line(), (72, 2), (48, 2), (24, 9), (1, 2)) == "ok"
    assert state(line(warn_days=0), (72, 2), (48, 4), (24, 6), (1, 8)) == "ok"
    assert state(line(reads={"type": "metric_threshold", "command": "bash x", "min": 5}), (72, 11), (48, 9), (1, 7)) == "heading"


def test_a_dated_line_waits_then_warns_then_is_crossed_on_the_day():
    cmd = {"type": "command_succeeds", "command": "bash x"}
    far, near, past = (line(reads=cmd, limit_because=None, by=(NOW + timedelta(days=d)).date()) for d in (30, 3, -1))
    assert state(far, (1, False)) == "waiting"
    assert state(near, (1, False)) == "heading"
    assert state(past, (1, False)) == "crossed"
    assert state(past, (1, True)) == "ok"
    assert state(past, (60, False)) == "blind", "nobody has looked since before the day"


def test_a_reading_that_could_not_be_taken_is_neither_a_number_nor_a_failure():
    assert state(line(), (3, "command exited rc=1"), (1, "timeout after 30s")) == "new"
    assert state(line(), (50, "refused"), (1, "refused")) == "blind"
    assert state(line(), (60, 4), (1, "refused")) == "blind"
    assert state(line(), (60, 12), (59, 13), (1, "refused")) == "crossed"


def test_a_hand_look_is_asked_for_when_it_is_overdue():
    ln = line(reads={"hand": "Do buyers come back?"}, limit_because=None, every_hours=168)
    assert state(ln) == "overdue" and state(ln, (100, True)) == "ok"
    assert state(ln, (100, False)) == "crossed" and state(ln, (200, True)) == "overdue"


def test_a_new_limit_reads_the_past_again():
    rows = readings((2, 12), (1, 12))
    assert rl.state_of(line(), rows, NOW)["state"] == "crossed"
    assert rl.state_of(line(reads={"type": "metric_threshold", "command": "bash x", "max": 20}), rows, NOW)["state"] == "ok"


def test_when_a_box_should_read():
    ln = line()
    due = lambda *pairs, box="box-a", by="box-a": rl.due(ln, readings(*pairs, box=by), NOW, box)  # noqa: E731
    assert due() and due((25, 4)) and not due((2, 4))
    assert due((0.5, 12)) and not due((0.1, 12)), "one failing reading is confirmed soon"
    assert due((0.3, 12), (0.29, 12)), "read twice in one minute is still one look"
    assert not due((0.6, 12), (0.3, 12)), "a confirmed one goes back to its own pace"
    assert not due((1, "refused")) and due((1, "refused"), box="box-b"), "the box that cannot read it waits; another tries"
    assert not rl.due(line(reads={"hand": "?"}, limit_because=None), [], NOW, "box-a")


# ------------------------------------------------- the list against the Program


def stamp(program, hours=0):
    return {"_at": NOW - timedelta(hours=hours), "kind": "derived", "parts": rl.part_hashes(program)}


def test_every_part_of_the_program_is_protected_or_excused_or_named():
    led = rl.parse(node(("rl-pile: The pile", PILE), excused="Opening: it says who we are"))
    cov = rl.coverage(led, PROGRAM, [stamp(PROGRAM)])
    assert cov["parts"] == ["Opening", "Selling", "Team"]
    assert cov["covered"] == {"Selling": ["rl-pile"]} and cov["excused"] == ["Opening"] and cov["uncovered"] == ["Team"]
    later = PROGRAM.replace("the same day", "within the hour").replace("Five", "Six")
    moved = rl.coverage(led, later, [stamp(PROGRAM)])
    assert moved["gone"] == ["rl-pile"] and moved["changed"] == ["Selling", "Team"]


def test_the_verdict():
    led = rl.parse(node(("rl-pile: The pile", PILE), excused="{Opening: who we are, Team: five people}"))
    led["present"], led["error"] = True, None
    calm = readings((25, 4), (1, 5)) + [stamp(PROGRAM)]
    assert rl.verdict(led, calm, PROGRAM, NOW)["verdict"] == "hold"
    v = rl.verdict(led, readings((2, 12), (1, 14)) + [stamp(PROGRAM)], PROGRAM, NOW)
    assert v["verdict"] == "refocus" and "It reads 14, the limit is at most 10." in v["trouble"][0]
    for rows, program, says in (
            (readings((1, 5)), PROGRAM, "No line has been derived"),
            (calm, PROGRAM + "\n## New\n\nWe also rent.\n", "No one has asked"),
            (calm + [{"_at": NOW, "kind": "missed", "miss": "ms-1", "what": "late", "seen_by": "customer"}], PROGRAM, "ms-1, by customer"),
            (readings((90, 5)) + [stamp(PROGRAM)], PROGRAM, "cannot be read"),
            ([stamp(PROGRAM)], PROGRAM, "has never been read"),
            (readings((25, 4), (1, 14)) + [stamp(PROGRAM)], PROGRAM, "a second one 15 minutes on decides")):
        v = rl.verdict(led, rows, program, NOW)
        assert v["verdict"] == "look" and any(says in r for r in v["look"]), (says, v["look"])
    settled = calm + [{"_at": NOW, "kind": "missed", "miss": "ms-1"}, {"_at": NOW, "kind": "miss_settled", "miss": "ms-1"}]
    assert rl.verdict(led, settled, PROGRAM, NOW)["verdict"] == "hold"
    assert rl.verdict(rl.load(Path("/nowhere/x.md")), [], PROGRAM, NOW)["verdict"] == "look"


def test_an_unreadable_program_reads_look_and_an_absent_one_reads_hold(world):
    """The Program present but unreadable cannot vouch for the plan: the verdict must
    say so, not read "hold" off an empty Program. A world with no Program at all keeps
    reading "hold" when every line holds."""
    calm = readings((25, 4), (1, 5))
    (world / "program.md").write_bytes(b"\xff\xfe\x00\x01 not utf-8")
    led2, rows, program = rl.read_world(world, NOW)
    assert program == rl.UNREADABLE_PROGRAM
    v = rl.verdict(led2, rows, program, NOW)
    assert v["verdict"] == "look" and any("cannot be read" in r and "no line can vouch" in r for r in v["look"])
    assert v["coverage"] is None
    (world / "program.md").unlink()
    led3, rows2, program2 = rl.read_world(world, NOW)
    assert program2 == ""
    v2 = rl.verdict(led3, calm, program2, NOW)
    assert v2["verdict"] == "hold" and v2["look"] == []


def test_what_the_selector_is_told_is_about_lines_in_trouble_only():
    led = rl.parse(node(("rl-pile: The pile", PILE)))
    ids = lambda *p: rl.lanes(led, [rl.state_of(led["lines"][0], readings(*p), NOW)])  # noqa: E731
    assert ids((1, 5)) == {"trouble": [], "answers": {}, "adds": {}}
    assert ids((2, 12), (1, 12)) == {"trouble": ["rl-pile"], "answers": {"asp-7": ["rl-pile"]}, "adds": {"asp-9": ["rl-pile"]}}
    assert rl.origin_line("detector:risk-line:rl-pile:20260520:1") == "rl-pile"
    assert rl.origin_line("detector:other:x") is None and rl.origin_line(None) is None


def test_the_track_record_counts_what_we_saw_coming_and_what_came_back():
    s = lambda h, st: {"_at": NOW - timedelta(hours=h), "line": "rl-pile", "kind": "state", "state": st}  # noqa: E731
    rows = [s(96, "ok"), s(72, "heading"), s(48, "crossed"), s(24, "ok"), s(2, "crossed"), {"_at": NOW, "kind": "missed"}]
    assert rl.track_record(rows) == {"episodes": 2, "seen_coming": 1, "came_back": 1, "days_to_come_back": [2.0],
                                     "seen_first_outside": 1}


# ------------------------------------------------------------- the command


@pytest.fixture
def cli(monkeypatch):
    spec = importlib.util.spec_from_file_location("risk_lines_cli", SCRIPTS / "risk-lines.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr("_paths.enumerate_agent_confs", lambda: [])
    monkeypatch.setattr(mod, "_box", lambda: "box-a")
    return mod


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    (w / "knowledge/tree/system").mkdir(parents=True)
    (w / "telemetry").mkdir()
    (w / "scripts").mkdir()
    (w / "program.md").write_text(PROGRAM, encoding="utf-8")
    (w / "aspirations.jsonl").write_text("", encoding="utf-8")
    rl.node_path(w).write_text(node(("rl-pile: The pile", PILE), excused="{Opening: who we are, Team: five people}"),
                               encoding="utf-8")
    return w


def goals(world, *rows):
    (world / "aspirations.jsonl").write_text(json.dumps({"id": "asp-7", "status": "active", "goals": list(rows)}) + "\n",
                                             encoding="utf-8")


def past(world, *rows):
    by_month = {}
    for r in rows:
        r = dict(r, at=r["_at"].isoformat())
        r.pop("_at")
        by_month.setdefault(r["at"][:7], []).append(json.dumps(r))
    for month, text in by_month.items():
        with open(world / (rl.READINGS_PREFIX + month + ".jsonl"), "a", encoding="utf-8") as f:
            f.write("\n".join(text) + "\n")


def filer(cli, monkeypatch):
    filed = []

    def _file(origin, title, description, dry):
        filed.append((origin, title, description))
        return {"filed": not dry, "goal_id": None if dry else "g-7-%d" % len(filed)}
    monkeypatch.setattr(cli, "_file", _file)
    return filed


def test_a_line_in_trouble_gets_one_goal_and_the_next_try_names_the_last(cli, world, monkeypatch):
    filed = filer(cli, monkeypatch)
    past(world, *readings((50, 12), (49, 12)), {"_at": NOW - timedelta(hours=49), "line": "rl-pile", "kind": "state", "state": "crossed"},
         *readings((2, 12), (1, 14)))
    assert cli.answers(cli.World(str(world), NOW), False)[0]["did"] == "filed"
    origin, title, text = filed[0]
    assert origin == "detector:risk-line:rl-pile:20260518:1" and title == "Land the oldest first (risk line rl-pile)"
    assert "it reads 14, the limit is at most 10" in text and "risk-lines.sh read rl-pile" in text
    goals(world, {"id": "g-7-1", "status": "in-progress", "origin_signal": origin})
    assert cli.answers(cli.World(str(world), NOW), False) == [{"line": "rl-pile", "goal": "g-7-1", "did": "open"}]
    goals(world, {"id": "g-7-1", "status": "completed", "origin_signal": origin, "completed_at": NOW.isoformat()})
    assert "waiting" in cli.answers(cli.World(str(world), NOW + timedelta(hours=20)), False)[0]["did"]
    past(world, *readings((-40, 15), (-41, 15)))
    cli.answers(cli.World(str(world), NOW + timedelta(hours=49)), False)
    assert len(filed) == 2 and filed[1][0].endswith(":20260518:2") and "g-7-1" in filed[1][2]


def test_two_boxes_that_see_the_trouble_at_once_file_one_answer(cli, world, monkeypatch):
    """Both read the queue before either has filed: the case a duplicate check cannot see."""
    filed = filer(cli, monkeypatch)
    past(world, *readings((2, 12), (1, 14)))
    one, two = cli.World(str(world), NOW), cli.World(str(world), NOW - timedelta(seconds=30))
    one.goals(), two.goals()
    assert cli.answers(one, False)[0]["did"] == "filed"
    assert cli.answers(two, False)[0]["did"] == "another box is filing it" and len(filed) == 1
    monkeypatch.setattr(cli, "TURN_MINUTES", 0)
    assert cli.answers(two, False)[0]["did"] == "filed", "a box that died with the turn does not hold it for long"


def test_a_goal_named_in_the_line_is_its_answer(cli, world, monkeypatch):
    filed = filer(cli, monkeypatch)
    past(world, *readings((2, 12), (1, 14)))
    text = rl.node_path(world).read_text(encoding="utf-8").replace("[asp-7]", "[asp-7, g-7-50]")
    rl.node_path(world).write_text(text, encoding="utf-8")
    goals(world, {"id": "g-7-50", "status": "blocked"})
    assert cli.answers(cli.World(str(world), NOW), False)[0] == {"line": "rl-pile", "goal": "g-7-50", "did": "open"}
    assert filed == []


def test_a_young_world_asks_for_its_first_lines_once(cli, world, monkeypatch):
    filed = filer(cli, monkeypatch)
    assert cli.ask_to_derive(cli.World(str(world), NOW), False)["did"] == "filed"
    assert filed[0][0].startswith("detector:risk-list:derive:")
    assert cli.ask_to_derive(cli.World(str(world), NOW + timedelta(days=2)), False) is None
    assert cli.ask_to_derive(cli.World(str(world), NOW + timedelta(days=8)), False)["did"] == "filed"
    past(world, stamp(PROGRAM))
    assert cli.ask_to_derive(cli.World(str(world), NOW + timedelta(days=20)), False) is None
    (world / "program.md").write_text("# Widgets\n", encoding="utf-8")
    for f in world.glob("telemetry/*.jsonl"):
        f.unlink()
    assert cli.ask_to_derive(cli.World(str(world), NOW), False) is None, "an empty Program has nothing to derive from"


def test_the_derived_stamp_is_carried_into_each_new_month_by_the_tick(cli, world, monkeypatch, capsys):
    """The stamp is written once, and the readings hold only this month and the one before, so a stamp two months
    old used to age out: derived_at went None, every review read "look" and a new "Derive this world's risk lines"
    goal was asked for. The tick copies the newest stamp into a month whose file holds none, keeping its time and
    parts (finding of 2026-12-15, the risk list forgets its derivation)."""
    filer(cli, monkeypatch)
    monkeypatch.setattr(cli, "take", lambda ln: {"line": ln["id"], "kind": "reading", "value": 1})
    derived = NOW - timedelta(days=60)
    past(world, dict(stamp(PROGRAM), _at=derived))
    args = type("A", (), {"dry_run": False})()
    assert cli.cmd_tick(cli.World(str(world), NOW - timedelta(days=35)), args) == 0
    assert cli.cmd_tick(cli.World(str(world), NOW - timedelta(days=34)), args) == 0  # once a month, not every tick
    capsys.readouterr()
    copies = [r for r in rl.load_readings(world, NOW) if r.get("kind") == "derived"]
    assert len(copies) == 1 and copies[0]["_at"] == derived
    w = cli.World(str(world), NOW)
    assert w.verdict()["coverage"]["derived_at"] == derived.isoformat()
    assert cli.ask_to_derive(w, True) is None


def test_an_unreadable_program_is_not_hashed_and_asks_for_no_derive(cli, world, monkeypatch, capsys):
    """A program.md that cannot be decoded reads as the marker UNREADABLE_PROGRAM. That
    marker is not Program text: it has no parts, so no goal asks to derive lines from
    it, and the stamp is refused with the reason rather than hashing the marker."""
    filed = filer(cli, monkeypatch)
    (world / "program.md").write_bytes(b"\xff\xfe\x00\x01 not utf-8")
    assert rl.program_parts(rl.UNREADABLE_PROGRAM) == {}
    assert rl.part_hashes(rl.UNREADABLE_PROGRAM) == {}
    assert cli.ask_to_derive(cli.World(str(world), NOW), False) is None
    assert filed == []
    args = type("A", (), {"dry_run": False})()
    assert cli.cmd_derived(cli.World(str(world), NOW), args) == 1
    assert "cannot be read" in capsys.readouterr().err


def test_the_stamp_is_refused_until_every_part_is_thought_about(cli, world, capsys):
    args = type("A", (), {"dry_run": False})()
    text = rl.node_path(world).read_text(encoding="utf-8")
    rl.node_path(world).write_text(text.replace(", Team: five people", ""), encoding="utf-8")
    assert cli.cmd_derived(cli.World(str(world), NOW), args) == 1
    assert "Team" in capsys.readouterr().err
    rl.node_path(world).write_text(text, encoding="utf-8")
    assert cli.cmd_derived(cli.World(str(world), NOW), args) == 0
    past(world, *readings((1, 5)))
    assert cli.World(str(world), NOW).verdict()["verdict"] == "hold"


def test_a_miss_stays_open_until_a_line_or_a_reason_settles_it(cli, world, capsys):
    args = lambda **k: type("A", (), {"what": None, "seen_by": None, "settle": None, "line": None, "because": None, **k})()  # noqa: E731
    assert cli.cmd_miss(cli.World(str(world), NOW), args(what="The owner found it first", seen_by="owner")) == 0
    miss = capsys.readouterr().out.split()[0]
    assert cli.cmd_miss(cli.World(str(world), NOW), args(settle=miss)) == 2
    assert cli.cmd_miss(cli.World(str(world), NOW), args(settle="ms-nope", line="rl-pile")) == 2
    assert cli.cmd_miss(cli.World(str(world), NOW), args(settle=miss, line="rl-pile")) == 0
    assert rl.open_misses(rl.load_readings(world, NOW)) == []


def test_the_seed_measures(cli, world, capsys):
    def measure(name):
        code = cli.cmd_measure(cli.World(str(world), NOW), type("A", (), {"name": name})())
        return code, capsys.readouterr().out.strip()
    day = lambda n: (NOW - timedelta(days=n)).isoformat()  # noqa: E731
    assert measure("days-to-drain")[0] == 2, "no queue at all is not a zero"
    goals(world, {"id": "g-7-0", "status": "pending", "created_at": day(1)})
    assert measure("days-to-drain") == (3, ""), "a queue younger than the window has no pace yet: no reading, never 999"
    goals(world, {"id": "g-7-0", "status": "pending"})
    assert measure("days-to-drain") == (3, ""), "the goals a world is born with carry no date: no pace there either"
    goals(world, {"id": "g-7-0", "status": "pending", "created_at": day(5)})
    assert measure("days-to-drain") == (0, "999"), "old enough to say that nothing closes"
    goals(world, {"id": "g-7-1", "status": "pending", "participants": ["agent", "user"], "created_at": day(9)},
          {"id": "g-7-2", "status": "in-progress", "created_at": day(40)},
          {"id": "g-7-3", "status": "completed", "participants": ["user"], "created_at": day(90), "completed_at": day(1)},
          {"id": "g-7-4", "status": "pending", "recurring": True, "participants": ["user"], "created_at": day(200)})
    from gates import uncommitted_work as gate
    ledger = world / "uncommitted-work-overrides.jsonl"
    for kind, carrier, sha in (("carried-by", "g-7-3", "aa"), ("carried-by", "g-7-3", "bb"), ("carried-by", "g-7-2", "bb"),
                               ("never-lands", None, "cc")):
        gate._log_override(world, "tester", "g-7-9", "x", [], own_commits={
            "kind": kind, "carrier": carrier, "why": None, "commits": ["/repo:" + sha]})
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4 and all(rl.when(r["ts"]) for r in rows), "the gate's own writer names the time ts"
    ledger.write_text("".join(json.dumps(dict(r, ts=day(age))) + "\n" for r, age in zip(rows, (30, 8, 6, 50))), encoding="utf-8")
    assert measure("oldest-unlanded-days") == (0, "8"), "handed on, it keeps its age; aa's carrier closed, cc never lands"
    assert measure("oldest-owner-question-days") == (0, "9")
    assert measure("days-to-drain") == (0, "4")
    goals(world, {"id": "g-7-5", "status": "pending", "origin_signal": cli.SWEEP_ORIGINS[0] + "g-7-9", "created_at": day(12)},
          {"id": "g-7-6", "status": "completed", "origin_signal": cli.SWEEP_ORIGINS[1] + "g-7-8", "created_at": day(60)})
    assert measure("oldest-unlanded-days") == (0, "12"), "an open finding of the stranded-commit sweep counts; a closed one does not"
    sweep = (SCRIPTS / "completed-not-committed-sweep.py").read_text(encoding="utf-8")
    assert all('"%s"' % p in sweep for p in cli.SWEEP_ORIGINS), "the sweep files its findings under these origins"


def _svc_repo(tmp_path):
    """A clone of a bare origin with three branches off main: one merged, one squash-merged, one still open."""

    def git(*args, cwd):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()

    origin, repo = tmp_path / "origin.git", tmp_path / "repos" / "svc"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    for key, value in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git("config", key, value, cwd=repo)

    def commit(name):
        (repo / name).write_text(name, encoding="utf-8")
        git("add", name, cwd=repo)
        git("commit", "-q", "-m", name, cwd=repo)
        return git("rev-parse", "HEAD", cwd=repo)

    commit("base")
    git("push", "-q", "origin", "main", cwd=repo)
    tips = {}
    for name in ("merged", "squashed", "open"):
        git("checkout", "-q", "-b", name, "main", cwd=repo)
        tips[name] = commit(name)
        git("push", "-q", "origin", name, cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    git("merge", "-q", "--no-ff", "-m", "merge", "merged", cwd=repo)
    git("merge", "-q", "--squash", "squashed", cwd=repo)
    git("commit", "-q", "-m", "squashed (#2)", cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return repo, tips


def _carried_rows(world, rows):
    """One close-gate row per (recorded path, sha, days old), each carried by the open goal g-7-2."""
    from gates import uncommitted_work as gate

    goals(world, {"id": "g-7-2", "status": "pending"})
    for path, sha, _ in rows:
        gate._log_override(world, "tester", "g-7-9", "x", [], own_commits={
            "kind": "carried-by", "carrier": "g-7-2", "why": None, "commits": ["%s:%s" % (path, sha)]})
    ledger = world / "uncommitted-work-overrides.jsonl"
    written = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines()]
    ledger.write_text("".join(json.dumps(dict(r, ts=(NOW - timedelta(days=age)).isoformat())) + "\n"
                              for r, (_, _, age) in zip(written, rows)), encoding="utf-8")


def _oldest_unlanded(cli, world, capsys):
    code = cli.cmd_measure(cli.World(str(world), NOW), type("A", (), {"name": "oldest-unlanded-days"})())
    return code, capsys.readouterr().out.strip()


def test_a_commit_already_on_its_branch_no_longer_waits(cli, world, tmp_path, capsys, monkeypatch):
    """: two commits that had reached main kept the reading up because their carrier goal stayed open."""
    repo, tips = _svc_repo(tmp_path)
    monkeypatch.setattr(cli, "_box_repos", lambda: {})
    (world / "delivery-repos.yaml").write_text('roots:\n  - "%s/*"\n' % repo.parent.as_posix(), encoding="utf-8")
    _carried_rows(world, [("/nowhere/gone", "0" * 40, 4), (str(repo), "1" * 40, 6), (str(repo), tips["open"], 5),
                          (str(repo), tips["merged"], 30), ("C:\\work\\svc", tips["squashed"], 20)])  # recorded on another box
    assert _oldest_unlanded(cli, world, capsys) == (0, "6"), \
        "merged and squashed commits have landed; an open branch, a sha no checkout holds and an unknown repo still count"


def test_a_box_whose_delivery_list_misses_reads_its_own_checkouts(cli, world, tmp_path, capsys, monkeypatch):
    """: the delivery list named one box layout, so elsewhere a landed commit kept counting."""
    repo, tips = _svc_repo(tmp_path)
    monkeypatch.setattr(cli, "_box_repos", lambda: {"svc": repo})
    (world / "delivery-repos.yaml").write_text('roots:\n  - "/elsewhere/*"\n', encoding="utf-8")
    _carried_rows(world, [("/elsewhere/svc", tips["merged"], 30), ("/elsewhere/svc", tips["open"], 5)])
    assert _oldest_unlanded(cli, world, capsys) == (0, "5"), "the merged commit has landed; the open one still counts"


def test_the_owner_question_measure_counts_only_what_waits_on_the_owner(cli, world, capsys, monkeypatch):
    def measure():
        code = cli.cmd_measure(cli.World(str(world), NOW), type("A", (), {"name": "oldest-owner-question-days"})())
        return code, capsys.readouterr().out.strip()
    day = lambda n: (NOW - timedelta(days=n)).isoformat()  # noqa: E731
    ahead = lambda n: (NOW + timedelta(days=n)).isoformat()  # noqa: E731
    both = ["agent", "user"]
    ask = {"id": "g-8-1", "status": "pending", "participants": both, "created_at": day(9)}
    goals(world, ask)
    assert measure() == (0, "9"), "an ordinary owner step ages from the day it was filed"
    park = {"id": "g-8-2", "status": "pending", "participants": both, "created_at": day(120), "deferred_until": ahead(100),
            "defer_reason": "human_blocked: ruled for later [owner-decided: msg-20260101-000000-owner-1]"}
    goals(world, ask, park)
    assert measure() == (0, "9"), "a park the owner decided is not waiting, however old: the digest skips it by the same predicate"
    monkeypatch.setattr(cli, "owner_decided_ref", lambda goal: None)
    assert measure() == (0, "120"), "when the shared predicate cannot be had the reading goes UP, never to a quiet zero"
    monkeypatch.undo()
    unmet = "precondition_unmet: the first dependency has not landed"
    goals(world, ask, {"id": "g-8-3", "status": "pending", "participants": both, "created_at": day(40),
                       "defer_reason": unmet, "deferred_until": ahead(5)})
    assert measure() == (0, "9"), "a step whose own precondition is unmet until a date ahead has nothing to answer yet"
    goals(world, ask, {"id": "g-8-4", "status": "pending", "participants": both, "created_at": day(30),
                       "defer_reason": unmet, "deferred_until": day(2)})
    assert measure() == (0, "30"), "once that date has passed it counts, from the day it was filed"
    goals(world, ask, {"id": "g-8-5", "status": "pending", "participants": both, "created_at": day(50),
                       "defer_reason": "human_blocked: waiting for a yes", "deferred_until": ahead(300)})
    assert measure() == (0, "50"), "a far-future date on a human block does not hide a waiting step"
    goals(world, ask, {"id": "g-8-6", "status": "pending", "participants": both, "created_at": day(60),
                       "defer_reason": "human_blocked: ruled [owner-decided: yes]"})
    assert measure() == (0, "60"), "a bare yes is no record id: the shared predicate decides what a park is, not this measure"


def test_ensure_asks_the_tree_command_in_words_it_takes(cli, world):
    """ensure runs another script, so that script's own argument parser has the last word on what ensure sends."""
    add, fields = cli._ensure_steps()
    assert list(fields) == ["decompose_exempt", "maintain_exempt", "article_count"]
    tool = [sys.executable, str(SCRIPTS / (add[0][:-3] + ".py"))] + add[1:] + ["--dry-run"]
    env = dict(os.environ, MIND_WORLD=str(world), STORAGE_BACKEND="local", MIND_AGENT="tester")
    ask = lambda argv: subprocess.run(argv, input="", capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)  # noqa: E731
    got = ask(tool)
    assert got.returncode == 1 and "stdin is empty" in got.stdout, "every word is taken, and it stops before any read: " + got.stderr[-300:]
    at = tool.index("--poignancy")
    assert ask(tool[:at] + tool[at + 2:]).returncode == 2, "the control: a missing word is a usage error"


def test_ensure_adds_what_is_missing_and_nothing_else(cli, world, monkeypatch, capsys):
    calls, index, node_file = [], {}, rl.node_path(world)
    monkeypatch.setattr("_runtime_bash.bash_cmd", lambda script, *a: [Path(script).name, *map(str, a)])

    def fake(argv, input=None, **kw):
        calls.append(argv[0])
        rc, out = 0, ""
        if argv[0] == "tree-add-child-node.sh":
            assert input == cli.SEED.read_text(encoding="utf-8"), "the seed is the node's text"
            if "--dry-run" not in argv:
                node_file.write_text("---\ntopic: x\n---\n" + input, encoding="utf-8")
                index["key"] = rl.NODE_KEY
            out = json.dumps({"ok": True, "store": "local", "pointer": "added"})
        elif argv[0] == "tree-read.sh":
            rc, out = (0, json.dumps(index)) if index else (1, "")
        else:
            assert argv[1:] == ["--batch"], "one write of the index, whatever is missing"
            for op in json.loads(input)["operations"]:
                assert op["op"] == "set" and op["key"] == rl.NODE_KEY
                index[op["field"]] = op["value"]
        return subprocess.CompletedProcess(argv, rc, out, "node_not_found" if rc else "")
    monkeypatch.setattr(cli.subprocess, "run", fake)

    def ensure(dry=False):
        calls.clear()
        return cli.cmd_ensure(cli.World(str(world), NOW), type("A", (), {"dry_run": dry})())
    node_file.unlink()
    assert ensure(dry=True) == 0 and not node_file.exists() and not index, "a dry run writes nothing"
    assert calls == ["tree-add-child-node.sh", "tree-read.sh"] and "would set maintain_exempt" in capsys.readouterr().out
    assert ensure() == 0 and node_file.is_file()
    assert index["decompose_exempt"] is True and index["maintain_exempt"] == ["distill", "redistribute"]
    assert index["article_count"] == 1, "the same entry a newborn world has"
    del index["decompose_exempt"]             # a run that stopped after the node was written
    index["maintain_exempt"] = ["merge"]      # a list this world added to
    index["article_count"] = 4                # and a count it raised
    assert ensure() == 0 and calls == ["tree-read.sh", "tree-update.sh"]
    assert index["decompose_exempt"] is True and index["maintain_exempt"] == ["distill", "redistribute", "merge"]
    assert index["article_count"] == 4
    capsys.readouterr()
    assert ensure() == 0 and calls == ["tree-read.sh"] and capsys.readouterr().out.startswith("present: ")
    index.clear()
    assert ensure() == 1, "a file the index does not know is said, never papered over"


def run(world, *args):
    env = dict(os.environ, MIND_WORLD=str(world), STORAGE_BACKEND="local", MIND_AGENT="tester")
    return subprocess.run([BASH, (SCRIPTS / "risk-lines.sh").as_posix(), *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=120)


def test_tick_takes_a_real_reading_and_an_error_text_is_not_one(world):
    pile = world / "scripts" / "pile.sh"
    pile.write_text("#!/usr/bin/env bash\necho 'HTTP 404: not found'\n", encoding="utf-8", newline="\n")
    got = run(world, "tick", "--dry-run")
    assert got.returncode == 0, got.stderr
    assert "value" not in json.loads(got.stdout)["read"][0] and not list(world.glob("telemetry/*.jsonl"))
    pile.write_text("#!/usr/bin/env bash\necho 7\n", encoding="utf-8", newline="\n")
    got = run(world, "read", "rl-pile")
    assert got.returncode == 0 and "ok, it reads 7, the limit is at most 10" in got.stdout, got.stdout + got.stderr
    status = json.loads(run(world, "status", "--json").stdout)
    assert status["states"][0]["state"] == "ok" and status["verdict"] == "look", "nobody has derived it yet"
    pile.write_text("#!/usr/bin/env bash\necho 7; exit 1\n", encoding="utf-8", newline="\n")
    assert run(world, "read", "rl-pile").returncode == 1, "a number printed by a failing command is not a reading"
