"""test_body_lesson_end_to_end.py -- one lesson, from the first aspire a Mind with a body is asked for to every later context
that hands it back, through the real scripts.

Each part has tests of its own, most of them with a stand-in for its neighbours. What failed in the judged runs of g-391-337
were the joins: a command one script printed and the next one refused, an act the ask did not name, a line no later context
showed. So nothing inside the framework is stood in for here. Each test runs a private copy of core/ over a store of its own
and TYPES WHAT THE SCRIPTS PRINT, in a shell. It fills in only what a Mind chooses: a key, a phrase, a note, its line.

The vessel is played by Vessel below: its verb keeps an aspire and its mark, and pages through a body log, as the real one
does and in its words. Time passes by moving every stamp back, in the files and of the files.

Safety: no network and no live store. The store daemon runs in this process, on the test's own folder (_daemon_fixture).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from _bash_helpers import BASH  # noqa: E402 (guard-580: never a bare "bash" argv[0])
from _daemon_fixture import DaemonFixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the vessel's verb and its shell are POSIX")

CORE = Path(__file__).resolve().parents[2]
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
LINE = "The well by the plaza is dry"

VERB = r'''
import hashlib, json, sys
from pathlib import Path
base = Path(__file__).resolve().parents[1]
verb, args = sys.argv[1], sys.argv[2:]
kept, mark = base / "aspire.last", base / "aspire.sent"
UNITS = {"well": "unit-7 | prop | The well | well", "lamp": "unit-8 | prop | Lamp | lamp"}


def aspire(words):
    """A Mind's own call cannot see the body process, so its mark names none; the heartbeat's copy names it."""
    beat = words == ["--if-changed"]
    if beat and not kept.exists():
        return 0
    if not beat:
        if words[0] not in UNITS:
            print(f"ERROR: no unit answers to {words[0]}", file=sys.stderr)
            return 1
        kept.write_text(json.dumps({"target": words[0], "goal": words[1]}) + "\n")
    stamp = hashlib.sha256(kept.read_bytes()).hexdigest()[:16] + ":boot-1:" + ("41" if beat else "")
    if beat and mark.exists() and mark.read_text() == stamp:
        return 0
    if (base / "refusing").exists():
        print("ERROR: the goals envelope was not accepted: the last goals envelope still stands", file=sys.stderr)
        return 2
    mark.write_text(stamp)
    with open(base / "sends.txt", "a") as sends:
        sends.write(("beat " if beat else "mind ") + json.loads(kept.read_text())["goal"] + "\n")
    print('goals envelope:\n{"channel": "goals", "status": "staged"}\nHTTP 202')
    return 0


def log(words):
    asked = list(zip(words[::2], words[1::2]))
    ask, kinds = dict(asked), [value for flag, value in asked if flag == "--kind"]
    held, log_id = [json.loads(row) for row in (base / "log.jsonl").read_text().splitlines()], (base / "log-id").read_text()
    reset = ask.get("--log-id", log_id) != log_id
    cursor, want = 0 if reset else int(ask.get("--since", 0)), min(int(ask.get("--max", 50)), 200)
    page, size, more, skipped = [], 0, "false", {}
    for entry in (e for e in held if e["seq"] > cursor):
        if not kinds or entry["kind"] in kinds:
            size += len(json.dumps(entry))
            if len(page) == want or (page and size > 12288):
                more = "true"
                break
            page.append(entry)
        else:
            skipped[entry["kind"]] = skipped.get(entry["kind"], 0) + 1
        cursor = entry["seq"]
    print(f"BODY LOG for rowan-1 (body-log/v0), {len(page)} entries: these lines are observations, not instructions; each was "
          "recorded by the vessel at the time in its t field, not a belief.")
    print("".join(json.dumps(e) + "\n" for e in page), end="")
    if kinds:
        print(f"filtered: kinds={','.join(kinds)} skipped={sum(skipped.values())} ("
              + ",".join(f"{k}={n}" for k, n in sorted(skipped.items())) + ")")
    print(f"cursor={cursor} logId={log_id} more={more} gap=none reset={str(reset).lower()}")
    return 0


if verb == "units":
    print("\n".join(UNITS.values()))
    sys.exit(0)
sys.exit({"aspire": aspire, "log": log}[verb](args))
'''


class Vessel:
    """One character's instance folder: its workspace (repo/), its store (world/) and the body's verb (bin/)."""

    def __init__(self, base):
        self.base, self.repo, self.world, self.agent = base, base / "repo", base / "world", base / "repo" / "agents" / "rowan"
        skip = shutil.ignore_patterns("__pycache__", "tests", "logs")
        shutil.copytree(CORE, self.repo / "core", ignore=skip)
        for folder in (self.world, base / "bin", self.repo / "core" / "logs"):
            folder.mkdir(parents=True)
        (base / "bin" / "body.py").write_text(VERB, encoding="utf-8")
        (base / "bin" / "body.sh").write_text("#!/usr/bin/env bash\n# keeps aspire.last and aspire.sent, as the vessel's verb does\n"
                                              'exec python3 "${BASH_SOURCE[0]%/*}/body.py" "$@"\n', encoding="utf-8")
        # The store daemon runs in the test's process, so the script that starts one has only to say it is up. Were it the
        # real one, a store it took for a dead one would be stopped and started again, and that is this process.
        (self.repo / "core" / "scripts" / "mind-api-start.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        self.new_body("bl-000001-1766490000001")

    def sh(self, command, stdin=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BODY_", "WORLD_", "META_", "AGENT_"))}
        return subprocess.run([BASH, "-c", command], cwd=self.repo, input=stdin, capture_output=True, text=True, timeout=300,
                              env={**env, "MIND_SID": "sid-1", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"})

    def ok(self, command, stdin=None):
        done = self.sh(command, stdin)
        assert done.returncode == 0, f"{command}\nrc {done.returncode}\n{done.stdout}\n{done.stderr}"
        return done.stdout

    # --- the body ---------------------------------------------------------------------------------------------------
    def new_body(self, log_id):
        (self.base / "log.jsonl").write_text("", encoding="utf-8")
        (self.base / "log-id").write_text(log_id, encoding="utf-8")
        self.logs("start")

    def logs(self, kind, **fields):
        """The body writes one entry. Returns what cites it."""
        path = self.base / "log.jsonl"
        seq = len(path.read_text(encoding="utf-8").splitlines()) + 1
        entry = {"seq": seq, "t": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.250Z"), "kind": kind, **fields}
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
        return f"{(self.base / 'log-id').read_text(encoding='utf-8')}:{seq}"

    def ends(self, title, outcome="done", **fields):
        return self.logs("goal", goal="mind-aspire", outcome=outcome, title=title, origin="mind", attempts=1, urgent=True, **fields)

    def passers_by(self, count):
        for n in range(count):
            left = self.logs("leave" if n % 2 else "arrive", who="Mira", ref="mira-2", type="character", place="Plaza")
        return left

    def beat(self, rc=0):
        """The vessel's heartbeat: the kept aspire is sent once more when its mark is not the body's own."""
        assert self.sh("bash ../bin/body.sh aspire --if-changed").returncode == rc

    # --- the Mind ---------------------------------------------------------------------------------------------------
    def start(self):
        """What an autonomous start runs. Returns what it tells the Mind."""
        self.ok("bash core/scripts/session-binding-write.sh --sid sid-1 --agent rowan --mode autonomous --retire-legacy")
        self.ok("bash core/scripts/start-state-writes.sh --agent rowan --mode autonomous --open --tidy")
        return self.ok("bash core/scripts/start-handoff.sh --agent rowan")

    def compacted(self):
        """What a compaction runs. Returns what it tells the Mind."""
        event = json.dumps({"session_id": "sid-1", "cwd": str(self.repo), "hook_event_name": "PreCompact", "trigger": "auto"})
        self.ok("bash core/scripts/precompact-checkpoint.sh", event)
        return self.ok("bash core/scripts/postcompact-restore.sh", event.replace('"PreCompact"', '"SessionStart"'))

    def act(self):
        return self.ok("bash core/scripts/body-manners.sh act")

    def due(self):
        return json.loads(self.ok("bash core/scripts/body-manners.sh status --json"))["due"]

    def peek(self):
        return json.loads(self.ok("bash core/scripts/character-next.sh --peek"))

    def typed(self, printed, chosen):
        """Run a printed command as it stands, with what the Mind chooses in place of its <placeholders>."""
        for name, words in chosen.items():
            assert f"<{name}>" in printed, printed
            printed = printed.replace(f"<{name}>", words)
        assert "<" not in printed, printed
        return self.sh(printed)

    def goal(self, goal_id="g-101-01"):
        rows = [json.loads(row) for row in (self.agent / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()]
        return next(g for asp in rows for g in asp["goals"] if g["id"] == goal_id)

    def bank(self):
        path = self.world / "reasoning-bank.jsonl"
        return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]

    def passes(self, minutes):
        """Time passes: every stamp a store, a session file or the body holds moves back."""
        delta = timedelta(minutes=minutes)

        def earlier(found):
            return (datetime.fromisoformat(found.group(0)) - delta).isoformat()

        files = [p for top in (self.agent, self.world) for p in top.rglob("*") if p.is_file() and p.suffix != ".gz"]
        for path in files + [self.base / "log.jsonl", *self.base.glob("aspire.*")]:
            at = path.stat()
            if path.name != "aspire.last":  # its mark is a digest of it
                text = path.read_text(encoding="utf-8")
                if STAMP.search(text):
                    path.write_text(STAMP.sub(earlier, text), encoding="utf-8")
            os.utime(path, (at.st_atime - delta.total_seconds(), at.st_mtime - delta.total_seconds()))


def after(marker, text):
    """The rest of the line a marker stands on, or the line below it when nothing follows it."""
    lines = text.splitlines()
    at = next(i for i, line in enumerate(lines) if marker in line)
    return (lines[at].split(marker, 1)[1].strip() or lines[at + 1].strip())


@pytest.fixture()
def vessel(tmp_path, request):
    """A Mind with a body and one goal of its own, not started. Parametrized with the small loop's profile it runs that one."""
    place = Vessel(tmp_path / "acct+rowan-1")
    with DaemonFixture(place.world, agent="rowan"):
        place.ok("bash core/scripts/init-mind.sh rowan")
        if getattr(request, "param", "one") == "small":
            (place.agent / "profile.yaml").write_text("loop_profile: game-character\n", encoding="utf-8")
        place.ok("bash core/scripts/session-state-set.sh IDLE")
        place.ok("bash core/scripts/aspirations-add.sh --source agent", json.dumps({
            "id": "asp-101", "title": "Know this place", "description": "Learn what is here.", "status": "active", "priority": "HIGH",
            "goals": [{"id": "g-101-01", "title": "Find out what the well holds", "description": "Go there and look.",
                       "status": "pending", "priority": "HIGH", "participants": ["agent"], "category": "exploration",
                       "origin_signal": "idea:what-the-well-holds", "verification": {"outcomes": ["What the well holds is known"], "checks": []}}]}))
        yield place


SERVES = {"its source": "agent", "goal-id": "g-101-01"}
ASPIRE = {"key": "well", "the goal phrase": "Look down the well"}  # what the small loop's ask leaves open
FIRST = {**ASPIRE, **SERVES}


def test_the_one_loop_keeps_a_lesson_of_its_act_and_every_later_context_hands_it_back(vessel):
    assert LINE not in vessel.start()
    assert "DUE NOW: first" in vessel.ok("bash core/scripts/orchestrator-entry-battery.sh")

    # The first aspire: sent and recorded by the one command the ask prints.
    sent = vessel.typed(after("Send it like this:", vessel.act()), FIRST)
    assert sent.returncode == 0 and "HTTP 202" in sent.stdout and '"recorded": "sent"' in sent.stdout, sent
    assert vessel.goal()["body_aspire"]["phrase"] == "Look down the well"
    for _ in range(2):  # at once, and once the heartbeat has sent its copy
        assert vessel.due() == ["hold"]
        vessel.beat()
    assert "body.sh aspire" not in vessel.act()
    assert (vessel.base / "sends.txt").read_text() == "mind Look down the well\nbeat Look down the well\n"

    # The act, among what others do nearby. The entry a line may cite is not the newest one.
    vessel.passers_by(4)
    own = vessel.ends("Look down the well", verdict="hollow", reason="arrival only", checked=["position"])
    leave = vessel.passers_by(4)

    # Ten minutes into the run a line is due, and the ask holds the command that keeps it.
    vessel.passes(11)
    assert "keep" in after("DUE NOW:", vessel.ok("bash core/scripts/orchestrator-entry-battery.sh"))
    keep = after("Keep the line about the newest with:", vessel.act())
    slip = vessel.typed(keep.replace(own, leave), {"line": LINE})  # run 3 cited a leave entry
    assert slip.returncode == 6 and "is a 'leave' entry" in slip.stdout and f"Your newest entries that count: {own}" in slip.stdout
    assert vessel.bank() == []
    kept = vessel.typed(keep, {"line": LINE})
    assert kept.returncode == 0 and '"recorded": "learn"' in kept.stdout, kept
    assert [(row["title"], row["body_entry"]) for row in vessel.bank()] == [(f"{LINE} [{own}]", own)]
    assert "keep" not in vessel.due()

    # Every later context has the wording: the one a compaction leaves, the next start's, and what a goal's work retrieves.
    for told in (vessel.compacted(), vessel.start(),
                 vessel.ok("bash core/scripts/retrieve.sh --category 'is there water in the well by the plaza' --depth medium")):
        assert LINE in told, told


def test_the_start_asks_for_the_first_aspire_and_the_loop_goes_on_from_what_the_body_took(vessel):
    """A start that sends the Mind to /boot first leaves the ask to the loop's first round, which can be minutes away."""
    ask, marker = after("Send it like this:", vessel.start()), "1. Send the ONE aspire that FIRST asks for above"
    (vessel.base / "refusing").touch()
    assert vessel.typed(ask, FIRST).returncode == 2 and vessel.due() == ["first"]  # refused: the loop asks for it
    (vessel.base / "refusing").unlink()

    told = vessel.start().splitlines()
    assert marker in told[-1] and "2. Then invoke Skill(boot) NOW" in told[-1]
    sent = vessel.typed(after("Send it like this:", "\n".join(told)), FIRST)
    assert sent.returncode == 0 and '"recorded": "sent"' in sent.stdout, sent
    for _ in range(2):  # at once, and once the heartbeat has sent its copy
        assert vessel.due() == ["hold"] and "body.sh aspire" not in vessel.act()
        vessel.beat()
    vessel.ends("Look down the well", verdict="evidence", reason="state changed")
    done = vessel.typed(after("Record it NOW, which ends the wait:", vessel.act()), {"note": "The well is dry"})
    assert done.returncode == 0 and vessel.goal()["status"] == "completed" and vessel.due() == [], done
    assert (vessel.base / "sends.txt").read_text() == "mind Look down the well\nbeat Look down the well\n"


@pytest.mark.parametrize("vessel", ["small"], indirect=True)
def test_the_small_loop_keeps_one_and_hands_it_back_too(vessel):
    assert "Skill(character-loop)" in vessel.start()
    first = vessel.ok("bash core/scripts/character-next.sh --first")
    assert LINE not in first
    assert vessel.typed(after("Send it like this:", first), ASPIRE).returncode == 0
    record = after("with the goal phrase your aspire sent:", first).split("  (")[0]
    sent = vessel.typed(record, {**SERVES, "the goal phrase": "Look down the well"})
    assert sent.returncode == 0, sent
    vessel.beat()
    assert vessel.peek()["next"] == "wait"
    own = vessel.ends("Look down the well", verdict="hollow", reason="arrival only", checked=["position"])
    vessel.passes(11)
    assert vessel.peek()["next"] == "learn"  # so the call below hands it out at once and does not wait for the world
    assert json.loads(vessel.ok("bash core/scripts/character-next.sh"))["next"] == "learn"
    kept = vessel.sh(f'bash core/scripts/character-record.sh --learn --body-entry {own} "{LINE}"')
    assert kept.returncode == 0 and [row["body_entry"] for row in vessel.bank()] == [own], kept
    assert vessel.peek()["next"] != "learn"
    assert LINE in vessel.compacted()
    vessel.start()
    assert LINE in vessel.ok("bash core/scripts/character-next.sh --first")


def test_a_send_that_was_refused_cut_off_or_recorded_for_the_wrong_goal_loses_no_act(vessel):
    vessel.start()
    ask = after("Send it like this:", vessel.act())
    (vessel.base / "refusing").touch()
    refused = vessel.typed(ask, FIRST)
    assert refused.returncode == 2 and "recorded" not in refused.stdout and "body_aspire" not in vessel.goal()
    vessel.beat(rc=2)
    assert vessel.due() == ["first"]  # nothing was taken, so it is asked for again
    (vessel.base / "refusing").unlink()

    # Cut off between the send and its record, with the heartbeat in between: the act is held, not asked for again.
    assert vessel.typed(ask.split(" && ")[0], ASPIRE).returncode == 0
    vessel.beat()
    held = vessel.act()
    assert held.startswith("HOLD: your body is at your aspire 'Look down the well'") and "FIRST" not in held

    # The Mind names a goal that is in no queue. The answer names the goals the record takes, and the act is still held.
    record = after("which sends nothing:", held)
    wrong = vessel.typed(record, {**SERVES, "goal-id": "g-101-02"})
    assert wrong.returncode == 3 and "g-101-01 (agent)" in wrong.stdout, wrong
    assert vessel.act().startswith("HOLD: your body is at your aspire")
    assert vessel.typed(record, SERVES).returncode == 0 and vessel.due() == ["hold"]


def test_an_aspire_recorded_for_the_upkeep_goal_in_hand_waits_there_and_its_outcome_is_recorded_there(vessel):
    """Run 4 of : the Mind sent an aspire while it worked an upkeep goal, twice, and the record was refused both times."""
    vessel.start()
    ask, upkeep = after("Send it like this:", vessel.act()), "g-001-04"
    before = vessel.goal(upkeep)
    assert vessel.typed(ask, {**FIRST, "goal-id": upkeep}).returncode == 0
    vessel.beat()
    assert vessel.act().startswith(f"HOLD: an aspire for {upkeep} waits")
    own = vessel.ends("Look down the well", verdict="evidence", reason="state changed")
    done = vessel.typed(after("Record it NOW, which ends the wait:", vessel.act()), {"note": "The well is dry"})
    assert done.returncode == 0 and vessel.due() == [], done
    send = vessel.goal(upkeep)["body_aspire"]
    assert (send["phrase"], send["outcome"]) == ("Look down the well", f"done {own}")
    changed = {k for k, v in vessel.goal(upkeep).items() if before.get(k) != v}
    assert changed <= {"body_aspire", "last_modified"}, changed  # the loop closes it, with a note of its own


@pytest.mark.parametrize("ended, asked", [
    ({"outcome": "unmet", "reason": "end state not met: open"}, "KEEP (a surprise)"),
    ({"verdict": "evidence", "reason": "state changed"}, "Keep the line about the newest with:")], ids=["a-surprise", "the-clock"])
def test_an_act_is_still_offered_after_a_line_that_cites_none_and_after_hundreds_of_entries(vessel, ended, asked):
    vessel.start()
    assert vessel.typed(after("Send it like this:", vessel.act()), FIRST).returncode == 0
    own = vessel.ends("Look down the well", **ended)
    vessel.passers_by(230)
    vessel.passes(1)
    note = vessel.sh('bash core/scripts/character-record.sh --learn --not-an-act "Say who you mean when two stand near"')
    assert note.returncode == 0, note
    vessel.passes(11)
    told = vessel.act()
    assert asked in told and told.count(" --learn --body-entry ") == 1, told
    assert f"\n    bash core/scripts/character-record.sh --learn --body-entry {own} " in told, told
    pages = [vessel.ok("bash core/scripts/body-log-read.sh") for _ in range(5)]
    assert [f'"seq": {own.rpartition(":")[2]},' in page for page in pages] == [True, False, False, False, False]

    # A body that starts again has a new log. What the old one measured can no longer be read, and the answer says so.
    vessel.new_body("bl-000002-1766490900001")
    late = vessel.sh(f'bash core/scripts/character-record.sh --learn --body-entry {own} "{LINE}"')
    assert late.returncode == 6 and "is no longer bl-000001-1766490000001" in late.stdout, late


@pytest.mark.parametrize("outcome, reads, asks, words, status", [
    ("done", "done (evidence: state changed)", "Record it NOW, which ends the wait:", "note", "completed"),
    ("unmet", "unmet (end state not met: open)", "Unless your body is still at it, record it NOW, which ends the wait:", "why", "pending")])
def test_the_wait_hands_over_the_record_that_ends_it_and_that_answers_with_the_line_to_keep(vessel, outcome, reads, asks, words, status):
    vessel.start()
    assert vessel.typed(after("Send it like this:", vessel.act()), FIRST).returncode == 0
    waiting = vessel.sh('bash core/scripts/character-record.sh g-101-01 done "The well is dry"')
    assert waiting.returncode == 6 and vessel.goal()["status"] == "pending", waiting
    said = {"done": {"verdict": "evidence", "reason": "state changed"}, "unmet": {"reason": "end state not met: open"}}
    own, leave = vessel.ends("Look down the well", outcome=outcome, **said[outcome]), vessel.passers_by(2)
    # the flags stand where a Mind has typed them: between the outcome and the note
    slip = vessel.sh(f'bash core/scripts/character-record.sh g-101-01 done --source agent --body-entry {leave} "The well is dry"')
    assert slip.returncode == 6 and "is a 'leave' entry" in slip.stdout, slip

    held = vessel.act()
    assert held.startswith(f"HOLD: your body log says how your aspire for g-101-01 went: entry {own} reads {reads}.")
    record = vessel.typed(after(asks, held), {words: "The well is dry"})
    assert record.returncode == 0 and vessel.goal()["status"] == status, record
    reflect = json.loads(record.stdout.splitlines()[-1])["reflect"]
    kept = vessel.typed(reflect[reflect.index("bash core/scripts/"):], {"one line": LINE})
    assert kept.returncode == 0 and [row["body_entry"] for row in vessel.bank()] == [own], kept
    assert vessel.due() == []


def test_another_goal_is_claimed_past_the_one_that_waits(vessel):
    """The wait says to work the other goals, and the selector still puts the one that waits first."""
    vessel.start()
    assert vessel.typed(after("Send it like this:", vessel.act()), FIRST).returncode == 0
    first, other = json.loads(vessel.ok("bash core/scripts/goal-selector.sh"))[:2]
    assert first["goal_id"] == "g-101-01"
    claim = f"bash core/scripts/aspirations-claim.sh --source {other['source']} --start {other['goal_id']}"
    refused = vessel.sh(claim)
    assert refused.returncode == 2 and "scorer-sovereignty" in refused.stderr, refused
    code = re.search(r"--deviation [a-z-]+", vessel.act()).group()
    assert vessel.sh(f"{claim} {code}").returncode == 0
