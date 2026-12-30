"""groom_kit.py - the delegate-prep, verdict-runner and ledger read-back kit for one grooming bite (gap-353, ).

What the goal names, each pinned below: one slice entry per bite id carrying the previous ledger notes, a brief
that names the resolved external paths, a runner that refuses a verdicts file with a missing or a duplicate bite
id, a dry run that writes nothing, a keep that cannot be written with an empty note, and a ledger read-back whose
must-fail controls are seen red. Every backend call is a fake with the same methods the real backend has, so no
test reaches a store, a daemon or the live ledger.
"""
import itertools
import json
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

import groom_kit as gk
from _bash_helpers import BASH

AGENT = "alpha"
KEEP_NOTE = "read g-900 whole; 0 commits name it; the premise at core/x.py:12 still holds (3 hits)"
# What build-agent-context.sh --role researcher opens with: the two lines the spawn gate reads.
PRIMER = "=== AGENT CONTEXT ===\nRole: researcher (READ-ONLY - do not write files)\nCategory: candidate-grooming\n"


def make_bite(n=6, remaining=2, agent=AGENT):
    rows = [{"goal_id": "g-900-%02d" % i, "aspiration_id": "asp-900", "title": "Fix: thing %d" % i,
             "work_class": "framework", "intended_agent": agent, "created": "2026-11-0%dT00:00:00" % (i % 9 + 1),
             "tier": "intended_agent", "focus_lane": i % 2 == 0, "product_outcome": False, "recurring": False,
             "moves_on_touch": False} for i in range(1, n + 1)]
    return {"agent": agent, "source": "world", "bite": rows, "candidates_total": 100, "visible_to_agent": 50,
            "skipped_fresh_touch": 1, "skipped_in_flight": 0, "config": {"groom_bite": 20}, "config_source": "fixture",
            "focus_lanes": [], "promote_budget": {"cap": 10, "used": 10 - remaining, "remaining": remaining,
                                                  "high_uncapped": True}}


def ledger_row(gid, verdict, note, agent="echo", ts="2026-11-01T00:00:00"):
    key = "note" if verdict in ("keep", "demote") else "outcome_note"
    return {"ts": ts, "agent": agent, "goal_id": gid, "verdict": verdict,
            "evidence": {"from": "candidate", "to": gk.TO_STATUS[verdict], key: note}}


def keep_v(gid, note=KEEP_NOTE):
    return {"id": gid, "verdict": "keep", "evidence": note}


class FakeBackend(gk.Backend):
    """The four methods the kit calls. send() lands a row the way the engine does: a keep writes its row at
    once, anything else is a daemon append (landed by _land, which a test can call later)."""

    def __init__(self, rows=(), records=None, script=None, agent_store=None):
        self.agent = AGENT
        self.rows = list(rows)
        self.agent_rows = []
        self.agent_store = set(agent_store or ())
        self.records = {k: dict(v) for k, v in (records or {}).items()}
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.sent = []
        self.primer_error = None
        self.engine = {"rc": 0, "stdout": json.dumps(make_bite(4)), "stderr": ""}  # what groom-bite.sh returns
        self.scripts_run = []

    def run_script(self, name, args, stdin=None, timeout=300):
        self.scripts_run.append((name, list(args)))
        return dict(self.engine)

    def primer(self):
        if self.primer_error:
            raise gk.KitError(gk.RC_ERROR, self.primer_error)
        return PRIMER

    def paths(self):
        return "/fx/world", "/fx/meta"

    def world_ledger(self, agent=None, since=None):
        rows = [r for r in self.rows if (agent is None or gk.agent_part(r.get("agent")) == gk.agent_part(agent))
                and (since is None or str(r["ts"]) >= since)]
        return {"store": "world", "rows": rows, "bytes": len(json.dumps(rows)), "total_rows": len(self.rows)}

    def agent_ledgers(self, since=None):
        rows = [r for r in self.agent_rows if since is None or str(r["ts"]) >= since]
        return [{"store": "agent:%s" % self.agent, "rows": rows, "bytes": len(json.dumps(rows))}]

    def goal_record(self, goal_id):
        if goal_id not in self.records:
            raise gk.KitError(gk.RC_ERROR, "no record for %s" % goal_id)
        return self.records[goal_id]

    def _land(self, v):
        kind, ts = v["verdict"], gk.now_stamp()
        if kind == "keep":
            ev = {"from": "candidate", "to": "candidate", "rule": "r", "groom_touched_at": ts, "note": v["evidence"]}
        else:
            head = "GROOM %s (%s, %s)" % (kind, ts, self.agent)
            if kind == "merge":
                text = "%s: merged into survivor %s. %s" % (head, v["survivor"], v["evidence"])
            elif kind == "rb-route":
                text = "%s: routed to %s. %s" % (head, v["rb_id"], v["evidence"])
            else:
                text = "%s: %s" % (head, v["evidence"])
            ev = {"from": "candidate", "to": gk.TO_STATUS[kind], "rule": "r",
                  ("progress_note" if kind == "promote" else "outcome_note"): text}
            self.records.setdefault(v["id"], {"id": v["id"]})["status"] = "pending" if kind == "promote" else gk.TO_STATUS[kind]
        row = {"ts": ts, "agent": self.agent, "goal_id": v["id"], "verdict": kind, "evidence": ev}
        (self.agent_rows if v["id"] in self.agent_store else self.rows).append(row)

    def send(self, v, source, dry_run):
        self.sent.append((v["id"], v["verdict"], source, dry_run))
        steps = self.script.get(v["id"]) or ["ok"]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        res = {"rc": 0, "stdout": "{}", "stderr": "", "sent_at": gk.now_stamp(), "seconds": 0.1}
        if step == "ok":
            if not dry_run:
                self._land(v)
        elif step == "late":          # the client gave up, the write committed
            res["rc"] = None
            self._land(v)
        elif step == "timeout":       # the client gave up, nothing is visible yet
            res["rc"] = None
        elif step == "lost":          # rc 1, nothing written (a lock miss)
            res["rc"] = 1
        elif isinstance(step, tuple): # an engine code with what it printed on stderr
            res["rc"], res["stderr"] = step
        else:                         # an engine code: 4 stale, 5 cap, 6 invalid, 7 partial
            res["rc"] = step
        return res


def parse(argv):
    return gk.build_parser().parse_args(argv)


def prepped(tmp_path, n=4, remaining=2, rows=None, records=None, script=None, per_slice=2, agent_store=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    bite = make_bite(n, remaining)
    bite_file = tmp_path / "bite.json"
    bite_file.write_text(json.dumps(bite))
    ids = [r["goal_id"] for r in bite["bite"]]
    base_rows = list(rows) if rows is not None else [ledger_row(ids[0], "keep", "an earlier note naming 4 files")]
    recs = records if records is not None else {g: {"id": g, "status": "candidate", "priority": "MEDIUM", "title": "t " + g,
                                                    "description": "d" * 10, "progress_note": "p" * 20} for g in ids}
    fb = FakeBackend(base_rows, recs, script, agent_store)
    out = tmp_path / "kit"
    rc = gk.COMMANDS["prep"](parse(["prep", "--bite", str(bite_file), "--out", str(out), "--per-slice", str(per_slice)]), fb)
    assert rc == gk.RC_OK
    return out / "manifest.json", fb, out, ids


def run_apply(manifest, verdicts_file, fb, *flags):
    args = parse(["apply", "--manifest", str(manifest), "--verdicts", str(verdicts_file)] + list(flags))
    return gk.cmd_apply(args, fb, sleep=lambda s: None)


def write_verdicts(tmp_path, verdicts, name="verdicts.json"):
    p = tmp_path / name
    p.write_text(json.dumps(verdicts))
    return p


# --- pure helpers ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("n,per,sizes", [(20, 5, [5, 5, 5, 5]), (22, 5, [5, 5, 4, 4, 4]), (3, 5, [3]), (1, 5, [1])])
def test_split_slices_balances_and_covers_every_id(n, per, sizes):
    ids = ["g-%d" % i for i in range(n)]
    got = gk.split_slices(ids, per)
    assert [len(s["ids"]) for s in got] == sizes
    assert [i for s in got for i in s["ids"]] == ids
    assert [s["name"] for s in got][:2] == ["A", "B"][:len(got)]


def test_split_slices_empty_and_bad_size():
    assert gk.split_slices([], 5) == []
    with pytest.raises(gk.KitError):
        gk.split_slices(["g-1"], 0)


def test_note_of_reads_the_key_of_the_verdict_class_not_the_dict():
    assert gk.note_of(ledger_row("g-1", "keep", "kept note")) == "kept note"
    assert gk.note_of(ledger_row("g-1", "merge", "merge note")) == "merge note"
    assert gk.note_of(ledger_row("g-1", "demote", "demote note")) == "demote note"
    promote = {"verdict": "promote", "evidence": {"progress_note": "block", "outcome_note": "other"}}
    assert gk.note_of(promote) == "block"
    assert gk.note_of({"verdict": "promote", "evidence": {"outcome_note": None}}) == ""
    assert gk.note_of({"verdict": "keep", "evidence": "a string, not a dict"}) == ""
    assert gk.note_of({"verdict": "merge", "evidence": {"note": "wrong key for a merge"}}) == ""


def test_prior_notes_carry_the_last_non_empty_notes_and_count_the_empty_rows():
    rows = [ledger_row("g-1", "keep", "first", ts="2026-11-01T00:00:01"), ledger_row("g-1", "keep", "", ts="2026-11-01T00:00:02"),
            ledger_row("g-1", "close-moot", "second", ts="2026-11-01T00:00:03"), ledger_row("g-1", "keep", "third", ts="2026-11-01T00:00:04"),
            ledger_row("g-2", "keep", "other id", ts="2026-11-01T00:00:05")]
    total, empty, notes = gk.prior_notes(rows, "g-1", keep_last=2)
    assert (total, empty) == (4, 1)
    assert [n["note"] for n in notes] == ["second", "third"]
    assert gk.prior_notes(rows, "g-none")[:2] == (0, 0)


# --- prep -----------------------------------------------------------------------------------------------

def test_prep_writes_one_slice_entry_per_bite_id_with_previous_notes_and_a_brief_naming_the_resolved_paths(tmp_path):
    manifest_path, fb, out, ids = prepped(tmp_path, n=5, per_slice=2)
    manifest = json.loads(manifest_path.read_text())
    assert manifest["bite_ids"] == ids and manifest["agent"] == AGENT
    got = []
    for s in manifest["slices"]:
        doc = json.loads(Path(s["file"]).read_text())
        assert doc["ids"] == s["ids"] and [e["id"] for e in doc["entries"]] == s["ids"]
        got += [e["id"] for e in doc["entries"]]
        assert Path(s["prompt"]).read_text().count(manifest["paths"]["brief"]) == 1
    assert got == ids                                    # one slice entry per bite id, none lost, none doubled
    first = json.loads(Path(manifest["slices"][0]["file"]).read_text())["entries"][0]
    assert first["previous_ledger_notes"][0]["note"] == "an earlier note naming 4 files"
    assert first["priority"] == "MEDIUM" and first["record_read"] is True and first["never_ruled"] is False
    assert json.loads(Path(manifest["slices"][-1]["file"]).read_text())["entries"][-1]["never_ruled"] is True
    brief = Path(manifest["paths"]["brief"]).read_text()
    assert "WORLD_PATH=/fx/world" in brief and "META_PATH=/fx/meta" in brief
    assert "write NOTHING" in brief and "groom-kit.sh show <id>" in brief
    assert "never rerun a refused command" in brief
    assert manifest["header"]["promote_budget"]["remaining"] == 2
    assert manifest["ledger_baseline"]["rows"] == 1 and manifest["since"] == manifest["created_at"]


def test_brief_opens_with_the_closed_section_naming_rule_22_and_rb_13275(tmp_path):
    manifest_path, fb, out, ids = prepped(tmp_path, n=3)
    brief = Path(json.loads(manifest_path.read_text())["paths"]["brief"]).read_text()
    headings = [ln for ln in brief.splitlines() if ln.startswith("## ")]
    assert headings[0].startswith("## Closed")           # the first section a delegate reads is the closed rule
    opening = brief.split(headings[1])[0]                # everything before the second section
    assert "Operating rule 22" in opening and "candidate-tier-grooming-operating-rules" in opening
    assert "rb-13275" in opening and "write NOTHING" in opening
    assert "never by parsing it yourself" in opening and "rb-103535" in opening
    assert "quotes its deferred_until" in brief          # : a dated keep names its date


def spawn_gate():
    spec = importlib.util.spec_from_file_location("agent_spawn_check", Path(gk.__file__).parent / "agent-spawn-check.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def test_each_prompt_passes_the_real_spawn_gate_unedited_and_says_no_kill(tmp_path):
    manifest_path, fb, out, ids = prepped(tmp_path, n=5, per_slice=2)
    manifest = json.loads(manifest_path.read_text())
    gate = spawn_gate()
    for s in manifest["slices"]:
        prompt = Path(s["prompt"]).read_text(encoding="utf-8")
        assert gate._missing_elements(prompt) == []
        assert "Do not stop, kill or signal any process" in prompt
        line = next(ln for ln in prompt.splitlines() if ln.startswith("Deliverables:"))
        assert all(gid in line for gid in s["ids"])
    # control: the bare pointer the kit wrote before is refused on all three elements
    assert len(gate._missing_elements("You are a READ-ONLY grooming delegate. First read the brief and obey it.")) == 3


def test_brief_carries_the_note_check_the_classes_the_tree_ban_the_bound(tmp_path):
    manifest_path, fb, out, ids = prepped(tmp_path, n=3)
    brief = Path(json.loads(manifest_path.read_text())["paths"]["brief"]).read_text(encoding="utf-8")
    assert "the word none. A record with a none is a shelve, not a close" in " ".join(brief.split())
    assert "every deferred_outcomes entry with no disposition" in brief
    for name, meaning in gk.NECESSITY_CLASSES.items():
        assert "- %s: %s" % (name, meaning) in brief
    # the question every class answers, asked before the classes are listed
    asked = brief.index("IF NOBODY DOES THIS IN THE NEXT TWO WEEKS")
    assert asked < brief.index("- owner: ")
    assert "supply fills a gap, never a wish" in brief and "needed_by" in brief
    assert "audit-reports" in brief and "grep -c" in brief
    assert "600 tool calls or 45 minutes" in brief


class SilentBuilder(gk.RealBackend):
    def _run(self, argv, timeout, encoding=None):
        return subprocess.CompletedProcess(argv, 0, stdout="nothing the spawn gate reads\n", stderr="")


def test_a_primer_without_the_agent_context_block_is_refused_and_no_prompt_is_written(tmp_path):
    with pytest.raises(gk.KitError):
        SilentBuilder().primer()
    manifest_path, fb, out, ids = prepped(tmp_path, n=3)
    fb.primer_error = "no AGENT CONTEXT block"
    again = parse(["prep", "--bite", str(tmp_path / "bite.json"), "--out", str(tmp_path / "kit2")])
    with pytest.raises(gk.KitError):
        gk.cmd_prep(again, fb)
    assert not list((tmp_path / "kit2").glob("prompt-*.txt"))


def test_prep_refuses_a_second_run_a_bad_out_a_duplicate_id_and_an_empty_bite(tmp_path):
    manifest_path, fb, out, ids = prepped(tmp_path)
    again = parse(["prep", "--bite", str(tmp_path / "bite.json"), "--out", str(out)])
    with pytest.raises(gk.KitError, match="window start"):
        gk.cmd_prep(again, fb)
    forced = parse(["prep", "--bite", str(tmp_path / "bite.json"), "--out", str(out), "--force"])
    assert gk.cmd_prep(forced, fb) == gk.RC_OK
    for bad in ("/tmp/claude-0/x/scratchpad/kit", "/a/sessions/s1/scratch/kit", "/a/b/scratchpad"):
        with pytest.raises(gk.KitError, match="scratch"):
            gk.refuse_bad_out(bad)
    dup = make_bite(3)
    dup["bite"][1]["goal_id"] = dup["bite"][0]["goal_id"]
    (tmp_path / "dup.json").write_text(json.dumps(dup))
    with pytest.raises(gk.KitError, match="duplicated"):
        gk.cmd_prep(parse(["prep", "--bite", str(tmp_path / "dup.json"), "--out", str(tmp_path / "o2")]), fb)
    (tmp_path / "empty.json").write_text("")
    with pytest.raises(gk.KitError, match="missing or empty"):
        gk.cmd_prep(parse(["prep", "--bite", str(tmp_path / "empty.json"), "--out", str(tmp_path / "o3")]), fb)


def test_prep_carries_a_rows_holds_into_its_slice_entry_and_the_lane_into_the_header(tmp_path):
    """: a row that leads the bite because other work waits on it says why, and the delegate's slice
    entry and the manifest header carry that through unchanged."""
    bite = make_bite(2)
    holds = {"waited_on_by": ["g-900-77"], "closing_tail": {"aspiration_ratio": 0.9, "open_goals": 3}}
    lane = {"room": 20, "waits_on": {"qualified": 1, "leading": 1}, "closing_tail": {"enabled": False, "why": "x"}}
    owes = ["g-900-80: the live run was read"]  # an outcome another goal handed to this one
    bite["bite"][0]["holds"], bite["bite"][0]["owes"], bite["holding_lane"] = holds, owes, lane
    (tmp_path / "bite.json").write_text(json.dumps(bite))
    ids = [r["goal_id"] for r in bite["bite"]]
    fb = FakeBackend([ledger_row(ids[0], "keep", "an earlier note naming 4 files")],
                     {g: {"id": g, "status": "candidate", "priority": "MEDIUM", "title": "t " + g} for g in ids})
    out = tmp_path / "kit"
    assert gk.COMMANDS["prep"](parse(["prep", "--bite", str(tmp_path / "bite.json"), "--out", str(out)]), fb) == gk.RC_OK
    manifest = json.loads((out / "manifest.json").read_text())
    entries = {e["id"]: e for s in manifest["slices"] for e in json.loads(Path(s["file"]).read_text())["entries"]}
    assert entries[ids[0]]["holds"] == holds and entries[ids[1]]["holds"] is None
    assert entries[ids[0]]["owes"] == owes and entries[ids[1]]["owes"] is None
    assert manifest["header"]["holding_lane"] == lane
    assert "waited_on_by names the open" in Path(manifest["paths"]["brief"]).read_text()


def test_prep_reports_an_unread_record_and_still_writes_its_slice_entry(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 4)]
    recs = {g: {"id": g, "status": "candidate", "priority": "HIGH"} for g in ids[:2]}
    manifest_path, fb, out, _ = prepped(tmp_path, n=3, records=recs, per_slice=5)
    manifest = json.loads(manifest_path.read_text())
    assert list(manifest["record_errors"]) == [ids[2]]
    entry = json.loads(Path(manifest["slices"][0]["file"]).read_text())["entries"][2]
    assert entry["id"] == ids[2] and entry["record_read"] is False


def from_engine(fb, out, *flags):
    return gk.cmd_prep(parse(["prep", "--from-engine", "--out", str(out)] + list(flags)), fb)


def test_prep_from_engine_runs_groom_bite_as_the_skill_did_and_writes_the_manifest_bite_wrote(tmp_path, capsys):
    """Item 456: --from-engine runs groom-bite.sh with no arguments (the skill's hand redirect), saves its stdout
    unedited as <out>/bite.json, and preps exactly as --bite does from the same output."""
    manifest_path, fb, out, ids = prepped(tmp_path / "by-hand", n=4)
    capsys.readouterr()
    engine_out = (tmp_path / "by-hand" / "bite.json").read_text()
    fb.engine = {"rc": 0, "stdout": engine_out, "stderr": ""}
    kit = tmp_path / "engine" / "kit"
    assert from_engine(fb, kit, "--per-slice", "2") == gk.RC_OK
    assert fb.scripts_run == [("groom-bite.sh", [])]
    assert (kit / "bite.json").read_text() == engine_out             # unedited
    by_hand, engine = json.loads(manifest_path.read_text()), json.loads((kit / "manifest.json").read_text())
    assert engine["bite_input"] == {"path": str(kit / "bite.json"), "bytes": len(engine_out)}
    same = ("bite_ids", "agent", "source", "header", "entries", "ledger_baseline", "record_errors")
    assert {k: engine[k] for k in same} == {k: by_hand[k] for k in same}
    assert [s["ids"] for s in engine["slices"]] == [s["ids"] for s in by_hand["slices"]]
    assert "prep: promote budget remaining 2" in capsys.readouterr().out


@pytest.mark.parametrize("engine,said", [
    ({"rc": 9, "stdout": "", "stderr": "groom-bite.sh: groom.py missing beside this wrapper"}, "groom-bite.sh exited 9: groom-bite.sh: groom.py missing"),
    ({"rc": 1, "stdout": "{\"partial\": ", "stderr": "[groom] no agent bound (MIND_AGENT unset)"}, "exited 1: [groom] no agent bound"),
    ({"rc": None, "stdout": "", "stderr": "timeout after 300s"}, "exited on a timeout: timeout after 300s"),
])
def test_prep_from_engine_stops_on_a_failed_engine_run_and_writes_no_manifest(tmp_path, engine, said):
    fb = FakeBackend([ledger_row("g-900-01", "keep", "an earlier note naming 4 files")])
    fb.engine = engine
    kit = tmp_path / "kit"
    with pytest.raises(gk.KitError, match=re.escape(said)) as err:
        from_engine(fb, kit)
    assert err.value.rc == gk.RC_ERROR
    assert not (kit / "manifest.json").exists() and not (kit / "bite.json").exists()


@pytest.mark.parametrize("stdout,said", [("", "missing or empty"), ("  \n", "missing or empty"),
                                         ("not json", "is not JSON"), ('{"agent": "alpha"}', "no bite list")])
def test_prep_from_engine_refuses_an_unreadable_bite_with_the_bite_refusals(tmp_path, stdout, said):
    fb = FakeBackend([ledger_row("g-900-01", "keep", "an earlier note naming 4 files")])
    fb.engine = {"rc": 0, "stdout": stdout, "stderr": ""}
    with pytest.raises(gk.KitError, match=said):
        from_engine(fb, tmp_path / "kit")
    assert not (tmp_path / "kit" / "manifest.json").exists()


def test_prep_from_engine_refuses_a_second_run_before_the_engine_runs(tmp_path):
    fb = FakeBackend([ledger_row("g-900-01", "keep", "an earlier note naming 4 files")],
                     {"g-900-%02d" % i: {"id": "g-900-%02d" % i} for i in range(1, 5)})
    kit = tmp_path / "kit"
    assert from_engine(fb, kit) == gk.RC_OK
    fb.scripts_run.clear()
    with pytest.raises(gk.KitError, match="window start"):
        from_engine(fb, kit)
    assert fb.scripts_run == []                                       # the window start never moved
    with pytest.raises(gk.KitError, match="scratch"):
        from_engine(fb, "/a/sessions/s1/scratch/kit")
    assert fb.scripts_run == []
    assert from_engine(fb, kit, "--force") == gk.RC_OK and len(fb.scripts_run) == 1


def test_prep_takes_one_bite_source_and_says_when_the_budget_is_unread(tmp_path, capsys):
    for argv in (["prep", "--out", "o"], ["prep", "--bite", "b.json", "--from-engine", "--out", "o"]):
        with pytest.raises(SystemExit) as err:
            parse(argv)
        assert err.value.code == 2
    bite = make_bite(2)
    del bite["promote_budget"]
    fb = FakeBackend([ledger_row("g-900-01", "keep", "an earlier note naming 4 files")])
    fb.engine = {"rc": 0, "stdout": json.dumps(bite), "stderr": ""}
    assert from_engine(fb, tmp_path / "kit") == gk.RC_OK
    text = capsys.readouterr().out
    assert "prep: promote budget remaining unread" in text and "remaining 0" not in text


def test_show_prints_the_three_note_fields_whole(capsys):
    record = {"id": "g-1", "title": "T", "status": "candidate", "priority": "HIGH", "deferred_until": "2026-12-01T00:00:00",
              "outcome_note": "x" * 3000, "outcome_notes": [{"a": 1}], "progress_note": "tail-marker",
              "deferred_outcomes": [{"from_goal": "g-9", "text": "handed on"}]}
    fb = FakeBackend(records={"g-1": record})
    assert gk.cmd_show(parse(["show", "g-1", "g-2"]), fb) == gk.RC_ERROR     # g-2 has no record: named, not skipped
    out = capsys.readouterr().out
    assert "x" * 3000 in out and "--- outcome_note (3000 chars) ---" in out and "tail-marker" in out
    assert '"a": 1' in out and "deferred_until 2026-12-01" in out and "=== g-2: UNREAD" in out
    assert "--- deferred_outcomes" in out and "handed on" in out


# --- lint -----------------------------------------------------------------------------------------------

_LINT_RUNS = itertools.count()


def lint(tmp_path, verdicts, **kw):
    manifest_path, fb, out, ids = prepped(tmp_path / ("lint-%d" % next(_LINT_RUNS)))
    return gk.lint_verdicts(json.loads(manifest_path.read_text()), verdicts, **kw), ids


def codes(report):
    return sorted({p["code"] for p in report["problems"]})


def test_lint_passes_one_verdict_per_bite_id(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    report, _ = lint(tmp_path, [keep_v(g) for g in ids])
    assert report["ok"] and report["counts"] == {"keep": 4}


def test_lint_refuses_a_missing_and_a_duplicate_bite_id(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    report, _ = lint(tmp_path, [keep_v(g) for g in ids[:3]])
    assert codes(report) == ["MISSING_ID"] and report["problems"][0]["id"] == ids[3]
    report, _ = lint(tmp_path, [keep_v(g) for g in ids] + [keep_v(ids[0])])
    assert codes(report) == ["DUPLICATE_ID"]
    report, _ = lint(tmp_path, [keep_v(g) for g in ids[:3]], allow_partial=True)
    assert report["ok"]


def test_lint_unknown_id_needs_the_outside_flag(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    base = [keep_v(g) for g in ids]
    assert codes(lint(tmp_path, base + [keep_v("g-777-01")])[0]) == ["UNKNOWN_ID"]
    assert lint(tmp_path, base + [dict(keep_v("g-777-01"), outside=True)])[0]["ok"]


@pytest.mark.parametrize("note,code", [("", "KEEP_NOTE_EMPTY"), ("keep", "KEEP_NOTE_THIN"), ("short 3 files", "KEEP_NOTE_THIN"),
                                       ("a long enough note that names no number nor id nor any path at all, only prose", "KEEP_NOTE_UNMEASURED")])
def test_lint_refuses_an_empty_thin_or_unmeasured_keep_note(tmp_path, note, code):
    report, ids = lint(tmp_path, [keep_v(ids_g, note) if ids_g == "g-900-01" else keep_v(ids_g)
                                  for ids_g in ["g-900-%02d" % i for i in range(1, 5)]])
    assert codes(report) == [code]


def test_lint_applies_the_engine_argument_rules_and_the_text_hazards(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    v = [keep_v(g) for g in ids]
    cases = [
        (dict(id=ids[0], verdict="merge", evidence="dup of 2 ids g-1 g-2"), "SURVIVOR_RULE"),
        (dict(id=ids[0], verdict="keep", evidence=KEEP_NOTE, survivor="g-5"), "SURVIVOR_RULE"),
        (dict(id=ids[0], verdict="rb-route", evidence="routed 2 times"), "RB_ID_RULE"),
        (dict(id=ids[0], verdict="close-moot", evidence=""), "NEEDS_EVIDENCE"),
        (dict(id=ids[0], verdict="keep", evidence=KEEP_NOTE, necessity="defect"), "NECESSITY_RULE"),
        (dict(id=ids[0], verdict="promote", evidence="complete 1 ungated 2"), "PROMOTE_NECESSITY"),
        (dict(id=ids[0], verdict="keep", evidence=KEEP_NOTE + " café"), "NON_ASCII"),
        (dict(id=ids[0], verdict="keep", evidence=KEEP_NOTE + " " + "a" * 41), "HEX_RUN"),
        (dict(id=ids[0], verdict="keep", evidence=KEEP_NOTE + " AKIA" + "A" * 16), "KEY_SHAPED"),
        (dict(id=ids[0], verdict="rename", evidence=KEEP_NOTE), "UNKNOWN_VERDICT"),
    ]
    for entry, code in cases:
        report, _ = lint(tmp_path / ("c-" + code + str(len(str(entry)))), [entry] + v[1:])
        assert code in codes(report), (code, report["problems"])


def test_lint_counts_non_high_promotes_against_the_budget(tmp_path):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    promote = lambda g: dict(id=g, verdict="promote", evidence="complete, ungated, 3 checks", necessity="defect", cites="g-1-1")
    over, _ = lint(tmp_path, [promote(ids[0]), promote(ids[1]), promote(ids[2]), keep_v(ids[3])])
    assert codes(over) == ["PROMOTE_OVER_BUDGET"]
    within, _ = lint(tmp_path / "w", [promote(ids[0]), promote(ids[1]), keep_v(ids[2]), keep_v(ids[3])])
    assert within["ok"]


@pytest.mark.parametrize("cites", [
    "core/scripts/groom.py:12",          # a file path
    "g-1-1,notes.md",                    # one good id does not carry a bad one
    ["g-1-1", "rb-2"],                   # a JSON list: send() would pass its Python repr
    [],
    "g-1-1,g-900-01",                    # the goal being promoted
    " , ",                               # no id at all
])
def test_check_refuses_cites_the_engine_would_refuse(tmp_path, capsys, cites):
    manifest, fb, out, ids = prepped(tmp_path)
    vf = write_verdicts(tmp_path, [dict(promote_v(ids[0]), cites=cites)] + [keep_v(g) for g in ids[1:]])
    assert gk.cmd_check(parse(["check", "--manifest", str(manifest), "--verdicts", str(vf)])) == gk.RC_REFUSED == 3
    assert "CITES_SHAPE" in capsys.readouterr().out
    assert run_apply(manifest, vf, fb) == gk.RC_REFUSED and fb.sent == []


def test_check_passes_every_id_form_the_engine_accepts(tmp_path):
    manifest, fb, out, ids = prepped(tmp_path)
    cites = "g-370-58, g-306-132-d,asp-353,msg-20261210-020842-alpha-228,rb-101866,guard-7982"
    vf = write_verdicts(tmp_path, [dict(promote_v(ids[0]), cites=cites)] + [keep_v(g) for g in ids[1:]])
    assert gk.cmd_check(parse(["check", "--manifest", str(manifest), "--verdicts", str(vf)])) == gk.RC_OK


# --- the read-back classifier and its controls ------------------------------------------------------------

def test_classify_names_every_state():
    good = keep_v("g-1")
    rows = {
        "MISSING": ({"g-9": good}, []),
        "DUPLICATE": ({"g-1": good}, [ledger_row("g-1", "keep", KEEP_NOTE), ledger_row("g-1", "keep", KEEP_NOTE)]),
        "MISMATCH_VERDICT": ({"g-1": good}, [ledger_row("g-1", "close-moot", "n 1")]),
        "EMPTY_NOTE": ({"g-1": good}, [ledger_row("g-1", "keep", "")]),
        "MISMATCH_NOTE": ({"g-1": good}, [ledger_row("g-1", "keep", KEEP_NOTE + " but changed")]),
        "OK": ({"g-1": good}, [ledger_row("g-1", "keep", KEEP_NOTE)]),
    }
    for state, (expected, ledger) in rows.items():
        assert gk.classify(expected, [("world", r) for r in ledger])[0]["state"] == state, state
    row = ledger_row("g-1", "keep", KEEP_NOTE)
    row["evidence"]["to"] = "pending"
    assert gk.classify({"g-1": good}, [("world", row)])[0]["state"] == "MISMATCH_STATUS"


def test_classify_non_keep_compares_the_evidence_inside_the_engine_block_and_the_goal_status():
    v = {"id": "g-1", "verdict": "merge", "evidence": "the relay names 2 ids", "survivor": "g-2"}
    ok = ledger_row("g-1", "merge", "GROOM merge (t, a): merged into survivor g-2. the relay names 2 ids")
    assert gk.classify({"g-1": v}, [("world", ok)], lambda g: "superseded")[0]["state"] == "OK"
    assert gk.classify({"g-1": v}, [("world", ok)], lambda g: "candidate")[0]["state"] == "NOT_MOVED"
    other = ledger_row("g-1", "merge", "GROOM merge (t, a): merged into survivor g-2. something else entirely")
    assert gk.classify({"g-1": v}, [("world", other)])[0]["state"] == "MISMATCH_NOTE"
    promote = {"id": "g-1", "verdict": "promote", "evidence": "complete 1", "necessity": "defect"}
    bare = {"ts": "t", "agent": "a", "goal_id": "g-1", "verdict": "promote", "evidence": {"from": "candidate", "to": "pending", "outcome_note": None}}
    assert gk.classify({"g-1": promote}, [("world", bare)], lambda g: "in-progress")[0]["state"] == "OK"   # no note in the row is legal
    assert gk.classify({"g-1": promote}, [("world", bare)], lambda g: "candidate")[0]["state"] == "NOT_MOVED"


def test_every_control_fires_and_a_sabotaged_classifier_is_caught_red():
    assert all(c["fired"] for c in gk.run_controls())
    def never_flags(expected, pooled, goal_status=None):
        return [{"id": g, "state": "OK"} for g in expected]
    dead = [c for c in gk.run_controls(never_flags) if not c["fired"]]
    assert {c["name"] for c in dead} >= {"bogus-id reads MISSING", "blank keep note reads EMPTY_NOTE",
                                         "blank merge note reads EMPTY_NOTE", "flipped verdict reads MISMATCH_VERDICT",
                                         "two rows read DUPLICATE"}
    def raises(expected, pooled, goal_status=None):
        raise RuntimeError("boom")
    assert not any(c["fired"] for c in gk.run_controls(raises))


# --- apply ----------------------------------------------------------------------------------------------

def test_apply_sends_one_per_id_reads_back_and_a_second_run_sends_nothing(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path)
    vf = write_verdicts(tmp_path, [keep_v(g) for g in ids])
    assert run_apply(manifest, vf, fb) == gk.RC_OK
    assert [s[0] for s in fb.sent] == ids and all(s[3] is False for s in fb.sent)
    sent_lines = [json.loads(l) for l in (out / "sent.jsonl").read_text().splitlines()]
    assert [r["outcome"] for r in sent_lines] == ["APPLIED"] * 4
    assert "4 of 4 verdicts read back OK" in capsys.readouterr().out
    fb.sent.clear()
    assert run_apply(manifest, vf, fb) == gk.RC_OK
    assert fb.sent == []                                  # every id already has a row: nothing is resent


def test_apply_refuses_a_missing_or_duplicate_bite_id_and_sends_nothing(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path)
    assert run_apply(manifest, write_verdicts(tmp_path, [keep_v(g) for g in ids[:3]], "a.json"), fb) == gk.RC_REFUSED
    assert run_apply(manifest, write_verdicts(tmp_path, [keep_v(g) for g in ids] + [keep_v(ids[1])], "b.json"), fb) == gk.RC_REFUSED
    assert fb.sent == [] and not (out / "sent.jsonl").exists()
    text = capsys.readouterr().out
    assert "MISSING_ID" in text and "DUPLICATE_ID" in text and "nothing was sent" in text


def test_the_dry_run_prints_the_lint_check_prints_refused_or_clean(tmp_path, capsys):
    """Item 456: check is optional because apply runs the same lint first and prints the same report, on a
    refusal (the same PROBLEM lines and rc 3) and on a clean file (the warnings line included)."""
    manifest, fb, out, ids = prepped(tmp_path)
    bad = write_verdicts(tmp_path, [keep_v(g) for g in ids[:3]] + [keep_v(ids[0], "keep")], "bad.json")
    capsys.readouterr()
    assert gk.cmd_check(parse(["check", "--manifest", str(manifest), "--verdicts", str(bad)])) == gk.RC_REFUSED
    checked = capsys.readouterr().out
    assert run_apply(manifest, bad, fb, "--dry-run") == gk.RC_REFUSED and fb.sent == []
    dry = capsys.readouterr().out
    assert "PROBLEM" in checked and dry.startswith(checked) and dry[len(checked):] == "apply: REFUSED, nothing was sent\n"
    clean = write_verdicts(tmp_path, [dict(promote_v(ids[0]), cites="")] + [keep_v(g) for g in ids[1:]], "clean.json")
    assert gk.cmd_check(parse(["check", "--manifest", str(manifest), "--verdicts", str(clean)])) == gk.RC_OK
    checked = capsys.readouterr().out
    assert run_apply(manifest, clean, fb, "--dry-run", "--max-calls", "20") == gk.RC_OK
    dry = capsys.readouterr().out
    assert "warn    PROMOTE_NO_CITES" in checked and dry.startswith(checked) and "check: OK" in dry


def test_the_skill_preps_from_the_engine_and_keeps_check_optional():
    skill = (Path(gk.__file__).resolve().parents[2] / ".claude/skills/run-grooming-bite-kit/SKILL.md").read_text(encoding="utf-8")
    assert "groom-kit.sh prep --from-engine --out {out}/kit" in skill and "groom-bite.sh > " not in skill
    assert "**Check (optional).** The dry run runs this lint first" in skill


def test_apply_dry_run_validates_every_verdict_and_writes_no_row(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path)
    vf = write_verdicts(tmp_path, [keep_v(g) for g in ids])
    before = list(fb.rows)
    assert run_apply(manifest, vf, fb, "--dry-run", "--max-calls", "20") == gk.RC_OK
    assert len(fb.sent) == 4 and all(s[3] is True for s in fb.sent)
    assert fb.rows == before and not (out / "sent.jsonl").exists() and (out / "dry.jsonl").exists()
    assert "4 of 4 engine validations rc 0" in capsys.readouterr().out
    # second dry run: every id already validated DRY_OK, so nothing is sent and rc is OK
    fb.sent.clear()
    assert run_apply(manifest, vf, fb, "--dry-run") == gk.RC_OK
    assert fb.sent == []
    assert "0 of 0 engine validations rc 0" in capsys.readouterr().out


def test_apply_dry_run_resumes_across_calls_past_max_calls(tmp_path, capsys):
    """: a dry run over more than --max-calls ids must advance across successive calls,
    starting where the previous stopped, not re-validating the same first N ids."""
    manifest, fb, out, ids = prepped(tmp_path, n=6)
    vf = write_verdicts(tmp_path, [keep_v(g) for g in ids])
    before = list(fb.rows)
    # first call: default max-calls 12 would send all 6, but we set it to 2 to force a split
    assert run_apply(manifest, vf, fb, "--dry-run", "--max-calls", "2") == gk.RC_REMAINING
    assert len(fb.sent) == 2 and all(s[0] in ids[:2] for s in fb.sent)
    assert "2 of 2 engine validations rc 0; 4 not sent this call (run again)" in capsys.readouterr().out
    assert fb.rows == before and not (out / "sent.jsonl").exists()
    # second call: skips the first 2 (already DRY_OK), sends the next 2
    fb.sent.clear()
    assert run_apply(manifest, vf, fb, "--dry-run", "--max-calls", "2") == gk.RC_REMAINING
    assert len(fb.sent) == 2 and all(s[0] in ids[2:4] for s in fb.sent)
    assert "2 of 2 engine validations rc 0; 2 not sent this call (run again)" in capsys.readouterr().out
    # third call: skips the first 4, sends the last 2
    fb.sent.clear()
    assert run_apply(manifest, vf, fb, "--dry-run", "--max-calls", "2") == gk.RC_OK
    assert len(fb.sent) == 2 and all(s[0] in ids[4:6] for s in fb.sent)
    assert "2 of 2 engine validations rc 0; 0 not sent this call" in capsys.readouterr().out
    assert fb.rows == before and not (out / "sent.jsonl").exists()


def test_apply_dry_run_revalidates_a_revised_verdict(tmp_path, capsys):
    """: a dry run skips ids already validated DRY_OK, but a REVISED verdict (different evidence)
    is re-validated because the vkey changed."""
    manifest, fb, out, ids = prepped(tmp_path, n=2)
    vf1 = write_verdicts(tmp_path, [keep_v(ids[0]), keep_v(ids[1])], "v1.json")
    assert run_apply(manifest, vf1, fb, "--dry-run", "--max-calls", "10") == gk.RC_OK
    assert len(fb.sent) == 2
    # revise the first verdict's evidence
    revised = [dict(id=ids[0], verdict="keep", evidence="a different measured clause at core/y.py:99 (5 hits)"),
               keep_v(ids[1])]
    vf2 = write_verdicts(tmp_path, revised, "v2.json")
    fb.sent.clear()
    assert run_apply(manifest, vf2, fb, "--dry-run", "--max-calls", "10") == gk.RC_OK
    assert len(fb.sent) == 1 and fb.sent[0][0] == ids[0]  # only the revised id is re-validated
    assert "1 of 1 engine validations rc 0" in capsys.readouterr().out


def test_readback_accepts_partial_flag(tmp_path, capsys):
    """: readback must accept --partial as check and apply do, so a caller repeating the same
    flag set does not get 'unrecognized arguments'."""
    manifest, fb, out, ids = prepped(tmp_path)
    verdicts = [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])]
    vf = write_verdicts(tmp_path, verdicts)
    assert run_apply(manifest, vf, fb) == gk.RC_OK
    rc = gk.cmd_readback(parse(["readback", "--manifest", str(manifest), "--verdicts", str(vf), "--partial"]), fb)
    assert rc == gk.RC_OK
    assert "readback: 4 of 4 expected ids OK" in capsys.readouterr().out


def test_apply_resends_a_keep_once_after_a_lock_miss_with_no_row(tmp_path):
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-02": ["lost", "ok"]})
    sleeps = []
    args = parse(["apply", "--manifest", str(manifest), "--verdicts", str(write_verdicts(tmp_path, [keep_v(g) for g in ids]))])
    assert gk.cmd_apply(args, fb, sleep=sleeps.append) == gk.RC_OK
    assert [s[0] for s in fb.sent].count("g-900-02") == 2 and sleeps == [5]
    rec = [json.loads(l) for l in (out / "sent.jsonl").read_text().splitlines()][1]
    assert rec["outcome"] == "APPLIED" and len(rec["attempts"]) == 2


def test_apply_does_not_resend_a_keep_whose_row_landed_despite_the_error(tmp_path):
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-03": ["late"]})
    assert run_apply(manifest, write_verdicts(tmp_path, [keep_v(g) for g in ids]), fb) == gk.RC_OK
    assert [s[0] for s in fb.sent].count("g-900-03") == 1
    rec = [json.loads(l) for l in (out / "sent.jsonl").read_text().splitlines()][2]
    assert rec["outcome"] == "LANDED_LATE"


def test_apply_a_keep_that_keeps_failing_is_left_for_the_next_run(tmp_path):
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-01": ["lost"]})
    rc = run_apply(manifest, write_verdicts(tmp_path, [keep_v(g) for g in ids]), fb)
    assert rc == gk.RC_REMAINING and [s[0] for s in fb.sent].count("g-900-01") == 2


def promote_v(gid):
    return {"id": gid, "verdict": "promote", "evidence": "complete, ungated, premise holds 3 checks", "necessity": "defect", "cites": "g-1-1"}


def test_apply_never_resends_a_non_keep_after_a_timeout_and_reads_the_late_row_next_time(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-02": ["timeout"]})
    verdicts = [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])]
    vf = write_verdicts(tmp_path, verdicts)
    assert run_apply(manifest, vf, fb) == gk.RC_UNKNOWN
    assert [s[0] for s in fb.sent].count(ids[1]) == 1                 # one send, no resend in the same run
    assert "UNKNOWN g-900-02" in capsys.readouterr().out
    fb.sent.clear()
    assert run_apply(manifest, vf, fb) == gk.RC_UNKNOWN and fb.sent == []   # held: no blind resend either
    fb._land(verdicts[1])                                                  # the daemon commits, minutes later
    assert run_apply(manifest, vf, fb) == gk.RC_OK and fb.sent == []
    fb2_manifest, fb2, out2, ids2 = prepped(tmp_path / "again", script={"g-900-02": ["timeout", "ok"]})
    vf2 = write_verdicts(tmp_path / "again", [keep_v(ids2[0]), promote_v(ids2[1]), keep_v(ids2[2]), keep_v(ids2[3])], "v2.json")
    assert run_apply(fb2_manifest, vf2, fb2) == gk.RC_UNKNOWN
    assert run_apply(fb2_manifest, vf2, fb2, "--resend-unknown") == gk.RC_OK
    assert [s[0] for s in fb2.sent].count(ids2[1]) == 2


def test_apply_holds_a_partial_non_keep_and_lets_a_partial_keep_go_again(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-01": [7, "ok"], "g-900-02": [7, "ok"]})
    verdicts = [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])]
    vf = write_verdicts(tmp_path, verdicts)
    assert run_apply(manifest, vf, fb) == gk.RC_UNKNOWN              # the promote came back rc 7 with no row yet
    text = capsys.readouterr().out
    assert "PARTIAL" in text and "UNKNOWN g-900-02" in text and "UNKNOWN g-900-01" not in text
    fb.sent.clear()
    assert run_apply(manifest, vf, fb) == gk.RC_UNKNOWN
    assert [s[0] for s in fb.sent] == [ids[0]]                       # the keep goes again, the promote is held
    fb.sent.clear()
    assert run_apply(manifest, vf, fb, "--resend-unknown") == gk.RC_OK
    assert [s[0] for s in fb.sent] == [ids[1]]


def test_apply_reports_engine_refusals_without_retrying(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path, remaining=2, script={"g-900-02": [5]})
    rc = run_apply(manifest, write_verdicts(tmp_path, [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])]), fb)
    assert rc == gk.RC_REFUSED and [s[0] for s in fb.sent].count(ids[1]) == 1
    assert "the engine refused g-900-02" in capsys.readouterr().out


@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
def test_apply_prints_what_the_engine_said_when_it_refuses(tmp_path, capsys, flags):
    why = "--necessity closing cites the live aspiration being closed"
    stderr = "a warning line " * 30 + "\n" + json.dumps({"error": why, "rc": 6}) + "\n"   # past the 300-char head
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-02": [(6, stderr)]})
    vf = write_verdicts(tmp_path, [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])])
    assert run_apply(manifest, vf, fb, *flags) == gk.RC_REFUSED
    assert "REFUSED g-900-02: " + why in capsys.readouterr().out


def test_apply_reads_a_deferred_date_refusal_as_a_refusal_not_an_unknown(tmp_path, capsys):
    """: the engine exits 8 on a future-deferred promote. A code the kit did not map would
    read UNKNOWN and hold the id for a later resend."""
    import groom
    assert gk.ENGINE_DEFERRED == groom.RC_DEFERRED
    manifest, fb, out, ids = prepped(tmp_path, script={"g-900-02": [gk.ENGINE_DEFERRED]})
    rc = run_apply(manifest, write_verdicts(tmp_path, [keep_v(ids[0]), promote_v(ids[1]), keep_v(ids[2]), keep_v(ids[3])]), fb)
    assert rc == gk.RC_REFUSED and [s[0] for s in fb.sent].count(ids[1]) == 1
    rec = [json.loads(l) for l in (out / "sent.jsonl").read_text().splitlines()][1]
    assert rec["outcome"] == "DEFERRED"
    assert "the engine refused g-900-02" in capsys.readouterr().out


def test_apply_is_bounded_per_call_and_says_resume(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path)
    vf = write_verdicts(tmp_path, [keep_v(g) for g in ids])
    assert run_apply(manifest, vf, fb, "--max-calls", "2") == gk.RC_REMAINING
    assert len(fb.sent) == 2 and "RESUME" in capsys.readouterr().out
    assert run_apply(manifest, vf, fb, "--max-calls", "2") == gk.RC_OK and len(fb.sent) == 4


# --- readback ---------------------------------------------------------------------------------------------

def applied(tmp_path, **kw):
    manifest, fb, out, ids = prepped(tmp_path, **kw)
    verdicts = [keep_v(ids[0]), promote_v(ids[1]), dict(id=ids[2], verdict="merge", evidence="folds into 1 live goal g-5", survivor="g-5"), keep_v(ids[3])]
    vf = write_verdicts(tmp_path, verdicts)
    assert run_apply(manifest, vf, fb) == gk.RC_OK
    return manifest, vf, fb, out, ids


def readback(manifest, fb, *flags):
    return gk.cmd_readback(parse(["readback", "--manifest", str(manifest)] + list(flags)), fb)


def test_readback_passes_one_row_per_verdict_across_both_stores(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path, agent_store={"g-900-02"})
    assert fb.agent_rows and fb.agent_rows[0]["goal_id"] == "g-900-02"      # the promote is in the agent-store file only
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    text = capsys.readouterr().out
    assert "6 of 6" not in text and "4 of 4 expected ids OK" in text
    assert "empty keep notes in the window: 0" in text and "store agent:alpha" in text and "store world" in text
    assert text.count("fired") >= 6 and "DID NOT FIRE" not in text
    assert (out / "readback-report.json").exists()


def test_readback_flags_a_blanked_keep_note_a_lost_row_and_a_doubled_row(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    keep_rows = [r for r in fb.rows if r["goal_id"] == ids[0] and r["verdict"] == "keep" and r["agent"] == AGENT]
    assert len(keep_rows) == 1                           # the window row, not the older row another agent wrote
    keep_rows[0]["evidence"]["note"] = ""
    fb.rows = [r for r in fb.rows if r["goal_id"] != ids[3]]
    fb.rows.append(dict(fb.rows[-1]))
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert "EMPTY_NOTE" in text and "MISSING" in text and "DUPLICATE" in text
    assert "empty keep notes in the window: 1 (%s)" % ids[0] in text


def test_readback_refuses_an_empty_keep_the_bite_does_not_name(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    fb.rows.append(ledger_row("g-777-01", "keep", "", agent=AGENT, ts=gk.now_stamp()))
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert "4 of 4 expected ids OK" in text and "empty keep notes in the window: 1 (g-777-01)" in text


def test_readback_flags_a_goal_that_did_not_move(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    fb.records[ids[2]]["status"] = "candidate"
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    assert "NOT_MOVED" in capsys.readouterr().out
    assert readback(manifest, fb, "--verdicts", str(vf), "--no-goal-read") == gk.RC_OK


def test_readback_refuses_when_a_control_cannot_fire(tmp_path, monkeypatch, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    monkeypatch.setattr(gk, "classify", lambda expected, pooled, goal_status=None: [{"id": g, "state": "OK"} for g in expected])
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert "DID NOT FIRE" in text and "no count below this line may be believed" in text


def test_readback_refuses_a_lookup_that_cannot_find_ids_known_to_hold_rows(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    fb.rows = [r for r in fb.rows if r["goal_id"] != ids[0]]      # every row of the one id known to hold rows is gone
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    assert "none of the 1 ids known to hold rows" in capsys.readouterr().out


def test_readback_without_a_verdicts_file_checks_one_row_per_bite_id(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    assert readback(manifest, fb) == gk.RC_OK
    assert "4 of 4 expected ids OK" in capsys.readouterr().out


def class_lines(text):
    """{state: [ids]} from the readback's indented per-id lines (a state is an upper-case word)."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if line.startswith("  ") and len(parts) >= 2 and parts[0].isupper():
            out.setdefault(parts[0], []).append(parts[1])
    return out


def result_line(text):
    """the result line as {key: int}; a readback prints exactly one, so a second or a missing one is a defect."""
    found = [ln for ln in text.splitlines() if ln.startswith("RESULT ")]
    assert len(found) == 1, found
    return {k: int(v) for k, v in (tok.split("=") for tok in found[0].split()[1:])}


def five_id_firing(tmp_path):
    """Five ids, each verdict landed once; then one row is lost, one is written twice and one is flipped."""
    manifest, fb, out, ids = prepped(tmp_path, n=5)
    vf = write_verdicts(tmp_path, [keep_v(g) for g in ids])
    assert run_apply(manifest, vf, fb) == gk.RC_OK
    fb.rows = [r for r in fb.rows if r["goal_id"] != ids[1]]                                   # lost: no row at all
    twice = [r for r in fb.rows if r["goal_id"] == ids[2] and r["agent"] == AGENT][0]
    fb.rows.append(dict(twice, ts=gk.now_stamp()))                                              # written twice
    flipped = [r for r in fb.rows if r["goal_id"] == ids[3] and r["agent"] == AGENT][0]
    flipped["verdict"] = "close-moot"                                                           # the wrong verdict
    return manifest, vf, fb, ids


def test_readback_prints_the_four_classes_a_result_line_and_the_bytes_beside_the_rows(tmp_path, capsys):
    manifest, vf, fb, ids = five_id_firing(tmp_path)
    fb.rows.append(ledger_row("g-777-01", "keep", KEEP_NOTE, agent=AGENT, ts=gk.now_stamp()))   # an id the bite does not name
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert class_lines(text) == {"MISSING": [ids[1]], "DUPLICATE": [ids[2]], "MISMATCH_VERDICT": [ids[3]]}
    res = result_line(text)
    assert (res["ok"], res["missing"], res["duplicate"], res["mismatch"], res["expected"]) == (2, 1, 1, 1, 5)
    stores = [(int(r), int(b)) for r, b in re.findall(r"^store \S+ +(\d+) rows since \S+, (\d+) bytes read$", text, re.M)]
    assert stores and res["rows"] == sum(r for r, _ in stores) and res["bytes"] == sum(b for _, b in stores) > 0
    assert "(1 outside it: g-777-01)" in text                      # the stranger is named and sits in none of the four classes
    assert re.search(r"control bogus-id reads MISSING +fired \(want MISSING, got MISSING\)", text)
    assert re.search(r"control flipped verdict reads MISMATCH_VERDICT +fired \(want MISMATCH_VERDICT, got MISMATCH_VERDICT\)", text)


def test_readback_names_at_most_ten_outside_ids_and_the_report_names_them_all(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    strangers = ["g-777-%02d" % i for i in range(12)]
    for gid in strangers:
        fb.rows.append(ledger_row(gid, "keep", KEEP_NOTE, agent=AGENT, ts=gk.now_stamp()))
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK                            # a stranger is reported, never a refusal
    text = capsys.readouterr().out
    assert "(12 outside it: " + ", ".join(strangers[:10]) + ", +2 more)" in text
    assert strangers[10] not in text and strangers[11] not in text
    report = json.loads((out / "readback-report.json").read_text())
    assert report["outside"] == strangers and report["result"] == result_line(text)


def test_a_read_of_zero_rows_is_missing_everywhere_and_never_zero_missing(tmp_path, capsys):
    manifest, fb, out, ids = prepped(tmp_path, rows=[ledger_row("g-000-01", "keep", "a row for an id outside the bite")])
    fb.rows = []                                                  # no bite id held a row at prep, so no lookup control can refuse
    assert readback(manifest, fb) == gk.RC_REFUSED
    text = capsys.readouterr().out
    res = result_line(text)
    assert (res["ok"], res["missing"], res["expected"], res["rows"]) == (0, len(ids), len(ids), 0)
    assert class_lines(text) == {"MISSING": ids} and "0 of %d expected ids OK" % len(ids) in text


def test_a_verdicts_file_that_names_no_ids_is_refused_and_prints_no_result(tmp_path, capsys):
    manifest, vf, fb, out, ids = applied(tmp_path)
    assert readback(manifest, fb, "--verdicts", str(write_verdicts(tmp_path, [], name="none.json"))) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert "REFUSED, the verdicts file names no ids" in text and "RESULT" not in text


def test_a_zero_byte_ledger_read_is_a_plumbing_error_and_prints_no_result(tmp_path, monkeypatch, capsys):
    manifest, fb, out, ids = prepped(tmp_path)
    monkeypatch.setattr(gk.RealBackend, "_run", lambda self, argv, timeout: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))
    assert gk.main(["readback", "--manifest", str(manifest)], backend=gk.RealBackend()) == gk.RC_ERROR
    seen = capsys.readouterr()
    assert "(0 bytes)" in seen.err and "RESULT" not in seen.out
    assert not (out / "readback-report.json").exists()            # no report is written over a read that read nothing


# --- the real command line --------------------------------------------------------------------------------

def test_selftest_runs_from_the_command_line():
    script = Path(gk.__file__).resolve()
    p = subprocess.run([sys.executable, str(script), "selftest"], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "9 of 9 arms as expected" in p.stdout   # six readback controls and three close arms


def test_wrapper_runs_selftest_and_forwards_arguments():
    wrapper = Path(gk.__file__).resolve().parent / "groom-kit.sh"
    ok = subprocess.run([BASH, wrapper.as_posix(), "selftest"], capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0 and "9 of 9 arms as expected" in ok.stdout
    bad = subprocess.run([BASH, wrapper.as_posix(), "check", "--manifest", "/nonexistent/manifest.json",
                          "--verdicts", "/nonexistent/verdicts.json"], capture_output=True, text=True, timeout=60)
    assert bad.returncode == gk.RC_ERROR and "cannot read manifest" in bad.stderr


def test_main_maps_a_kit_error_to_its_exit_code(tmp_path, capsys):
    assert gk.main(["check", "--manifest", str(tmp_path / "none.json"), "--verdicts", str(tmp_path / "v.json")]) == gk.RC_ERROR
    assert "cannot read manifest" in capsys.readouterr().err


def test_the_kits_verdicts_are_the_engines():
    """The kit lints and sends the engine's verdicts: one the engine gains and the kit lacks is
    refused at check, the twin of the supply class the gate's copy lacked (alpha-1435)."""
    import groom
    assert set(gk.VERDICTS) == set(groom.VERDICTS)
    assert set(gk.LEDGER_ONLY) == set(groom.LEDGER_ONLY)


@pytest.mark.parametrize("note,code", [("", "NEEDS_EVIDENCE"), ("an idea, later", "SHELVE_NOTE_THIN")])
def test_lint_refuses_a_shelve_with_no_or_a_thin_reason(tmp_path, note, code):
    ids = ["g-900-%02d" % i for i in range(1, 5)]
    shelve = {"id": ids[0], "verdict": "shelve", "evidence": note}
    report, _ = lint(tmp_path, [shelve] + [keep_v(g) for g in ids[1:]])
    assert codes(report) == [code]
    fine = dict(shelve, evidence="asks for a second dashboard view; back when a reader asks for it")
    report, _ = lint(tmp_path, [fine] + [keep_v(g) for g in ids[1:]])
    assert report["ok"] and report["counts"] == {"shelve": 1, "keep": 3}


# --- the close: close-file and archive (item 350) ----------------------------------------------------------
# Every path here is RELATIVE to tmp_path (monkeypatch.chdir): the kit refuses a harness scratch path, and a
# pytest basetemp can sit under one, so a relative path keeps these tests about the close and nothing else.

GOAL = "g-353-179"
RID = "exp-g-353-179-groom-firing-44"
TRACE = "agents/alpha/temp/scratch/s1/trace.md"


def script_runner(fb, handlers=None):
    """Give a FakeBackend the close's run_script: each call is recorded, and a handler per script name answers."""
    fb.calls = []
    handlers = dict(handlers or {})

    def run_script(name, args, stdin=None, timeout=300):
        fb.calls.append((name, list(args), stdin))
        h = handlers.get(name)
        return h(args, stdin) if h else {"rc": 0, "stdout": "", "stderr": ""}
    fb.run_script = run_script
    return fb


def read_back_closed(tmp_path, monkeypatch, outcomes=("bite applied and read back", "ledger notes measured")):
    monkeypatch.chdir(tmp_path)
    manifest, vf, fb, out, ids = applied(Path("."))
    assert readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    fb.records[GOAL] = {"id": GOAL, "status": "pending", "recurring": True, "verification": {"outcomes": list(outcomes)}}
    return manifest, script_runner(fb), out


def close_file(manifest, fb, out="close.txt", firing=44):
    return gk.cmd_close_file(parse(["close-file", "--manifest", str(manifest), "--goal", GOAL, "--firing", str(firing),
                                    "--out", out]), fb)


def fill(path):
    text = Path(path).read_text()
    text = text.replace("<fill: the closure paragraph, what this firing did and found>", "firing 44 groomed 4 ids")
    text = re.sub(r"<fill: MET[^\n]*", "MET - 4 of 4 ids OK. Source: kit/readback-report.json", text)
    Path(path).write_text(text)


def test_close_file_writes_one_stub_per_outcome_and_the_readback_result_line(tmp_path, monkeypatch, capsys):
    manifest, fb, out = read_back_closed(tmp_path, monkeypatch)
    printed = result_line(capsys.readouterr().out)
    assert close_file(manifest, fb) == gk.RC_REMAINING
    text = Path("close.txt").read_text()
    report = json.loads((out / "readback-report.json").read_text())
    assert text.startswith("G353179-F44-CLOSE: <fill")
    assert re.findall(r"^OUTCOME (\d+): <fill", text, re.M) == ["1", "2"]
    assert gk.result_line(report["result"]) in text.splitlines() and report["result"] == printed
    said = capsys.readouterr().out
    assert "OUTCOME 1 answers: bite applied and read back" in said and "OUTCOME 2 answers: ledger notes measured" in said
    assert fb.calls == []                                         # no preflight over stubs


def test_close_file_with_no_readback_report_exits_1_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manifest, fb, out, ids = prepped(Path("."))
    script_runner(fb)
    with pytest.raises(gk.KitError, match="run readback first") as err:
        close_file(manifest, fb)
    assert err.value.rc == gk.RC_ERROR and not Path("close.txt").exists() and fb.calls == []


def test_close_file_runs_preflight_only_on_a_filled_file(tmp_path, monkeypatch, capsys):
    manifest, fb, out = read_back_closed(tmp_path, monkeypatch)
    assert close_file(manifest, fb) == gk.RC_REMAINING
    capsys.readouterr()
    assert close_file(manifest, fb) == gk.RC_REMAINING            # stubs still unfilled: no preflight
    assert fb.calls == [] and "3 stub(s) still hold" in capsys.readouterr().out   # the label line and two rows
    fill("close.txt")
    assert close_file(manifest, fb) == gk.RC_OK
    assert fb.calls == [("verify-preflight.sh", ["--goal", GOAL, "--source", "world", "--summary-file", "close.txt"], None)]
    assert "close-file: PASS" in capsys.readouterr().out


def test_close_file_refuses_when_preflight_refuses(tmp_path, monkeypatch, capsys):
    manifest, fb, out = read_back_closed(tmp_path, monkeypatch)
    script_runner(fb, {"verify-preflight.sh": lambda a, s: {"rc": 3, "stdout": "verdict: FAILED q4\n", "stderr": ""}})
    close_file(manifest, fb)
    fill("close.txt")
    assert close_file(manifest, fb) == gk.RC_REFUSED
    text = capsys.readouterr().out
    assert "verdict: FAILED q4" in text and "verify-preflight.sh exited 3" in text


@pytest.mark.parametrize("damage,problem", [
    (lambda t: re.sub(r"RESULT ok=\d+", "RESULT ok=99", t), "is missing or changed"),
    (lambda t: re.sub(r"\n\nOUTCOME 2:[^\n]*", "", t), "no OUTCOME row for outcome(s) 2"),
    (lambda t: t.replace("G353179-F44-CLOSE", "G353179-F43-CLOSE"), "does not open with G353179-F44-CLOSE"),
])
def test_close_file_refuses_a_changed_result_line_a_lost_row_or_another_firings_label(tmp_path, monkeypatch, capsys, damage, problem):
    manifest, fb, out = read_back_closed(tmp_path, monkeypatch)
    close_file(manifest, fb)
    fill("close.txt")
    Path("close.txt").write_text(damage(Path("close.txt").read_text()))
    assert close_file(manifest, fb) == gk.RC_REFUSED
    assert problem in capsys.readouterr().out and fb.calls == []


def archive_fixture(tmp_path, monkeypatch, landed=True, existing=(), archive_rc=0, stored_as=RID, clear_rc=0):
    """A fake store: experience-read finds an id once the archive landed it (or it pre-existed)."""
    monkeypatch.chdir(tmp_path)
    Path(TRACE).parent.mkdir(parents=True)
    Path(TRACE).write_text("trace of firing 44\n" * 20)
    Path("anchors.json").write_text(json.dumps({"verbatim_anchors": [{"key": "result", "content": "RESULT ok=4"}]}))
    store = set(existing)
    seen = {}

    def archive(args, stdin):
        seen["trace_at_call"] = Path(args[args.index("--trace-file") + 1]).read_text()
        seen["original_present"] = Path(TRACE).exists()
        if archive_rc != 0:
            return {"rc": archive_rc, "stdout": "", "stderr": '{"error": "validation_failed"}'}
        Path(args[args.index("--trace-file") + 1]).unlink()      # the daemon removes the file it was given
        if landed:
            store.add(stored_as)
        return {"rc": 0, "stdout": json.dumps({"id": stored_as, "goal_id": GOAL}, indent=2), "stderr": ""}

    def read(args, stdin):
        rid = args[1]
        if rid in store:
            return {"rc": 0, "stdout": json.dumps({"id": rid}), "stderr": ""}
        return {"rc": 1, "stdout": "", "stderr": '{"error": "not_found", "message": "Record %s not found"}' % rid}

    fb = script_runner(gk.Backend(), {"experience-archive-goal.sh": archive, "experience-read.sh": read,
                                      "sentinel-clear-guarded.sh": lambda a, s: {"rc": clear_rc, "stdout": "", "stderr": ""}})
    return fb, seen


def archive(fb, *extra, firing=44, trace=TRACE):
    argv = ["archive", "--goal", GOAL, "--firing", str(firing)]
    if "--resume" not in extra:
        argv += ["--trace-file", trace, "--anchors-file", "anchors.json", "--summary", "groom firing 44: 4 verdicts read back"]
    return gk.cmd_archive(parse(argv + list(extra)), fb)


def names(fb):
    return [c[0] for c in fb.calls]


def test_archive_builds_the_id_once_and_consumes_the_trace_only_after_the_record_reads_back(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    assert archive(fb) == gk.RC_OK
    assert names(fb) == ["experience-read.sh", "experience-archive-goal.sh", "experience-read.sh", "sentinel-clear-guarded.sh"]
    arch = fb.calls[1][1]
    assert arch[arch.index("--skill-slug") + 1] == "groom-firing-44"
    assert arch[arch.index("--trace-file") + 1] != TRACE                       # the daemon is handed a copy
    assert seen["original_present"] and seen["trace_at_call"] == "trace of firing 44\n" * 20
    assert json.loads(fb.calls[1][2]) == {"verbatim_anchors": [{"key": "result", "content": "RESULT ok=4"}]}
    assert fb.calls[0][1] == fb.calls[2][1] == ["--id", RID]
    clear = fb.calls[3][1]
    assert clear[clear.index("--slot") + 1] == "force_experience_archival"
    assert clear[clear.index("--verify") + 1] == "bash core/scripts/experience-read.sh --id " + RID
    assert clear[clear.index("--expect") + 1] == RID and clear[-2:] == ["--", "true"]
    assert "wm-set.sh" not in names(fb)
    assert not Path(TRACE).exists() and list(Path(TRACE).parent.iterdir()) == []   # trace and copy both gone


def test_archive_keeps_the_trace_and_the_sentinel_when_the_record_does_not_read_back(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch, landed=False)
    assert archive(fb) == gk.RC_REFUSED
    assert "sentinel-clear-guarded.sh" not in names(fb)
    assert Path(TRACE).exists() and sorted(p.name for p in Path(TRACE).parent.iterdir()) == ["trace.md"]
    assert "did not read back" in capsys.readouterr().out


def test_archive_keeps_the_trace_when_the_archive_refuses(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch, archive_rc=1)
    assert archive(fb) == gk.RC_REFUSED
    assert names(fb) == ["experience-read.sh", "experience-archive-goal.sh"]
    assert sorted(p.name for p in Path(TRACE).parent.iterdir()) == ["trace.md"]   # the copy is removed, the trace kept
    assert "validation_failed" in capsys.readouterr().out


def test_archive_reads_back_and_clears_the_id_the_daemon_printed(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch, stored_as=RID + "-20261220")
    assert archive(fb) == gk.RC_OK
    assert fb.calls[2][1] == ["--id", RID + "-20261220"] and fb.calls[3][1][fb.calls[3][1].index("--expect") + 1] == RID + "-20261220"
    assert "not %s (the id was taken)" % RID in capsys.readouterr().out


def test_archive_refuses_an_existing_record_and_resume_clears_against_it(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch, existing={RID})
    assert archive(fb) == gk.RC_REFUSED
    assert names(fb) == ["experience-read.sh"] and Path(TRACE).exists()
    assert "--resume" in capsys.readouterr().out
    fb.calls.clear()
    assert archive(fb, "--resume") == gk.RC_OK
    assert names(fb) == ["experience-read.sh", "sentinel-clear-guarded.sh"] and Path(TRACE).exists()


def test_archive_resume_with_no_record_refuses(tmp_path, monkeypatch):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    assert archive(fb, "--resume") == gk.RC_REFUSED and names(fb) == ["experience-read.sh"]


def test_archive_leaves_the_sentinel_set_when_the_guarded_clear_fails(tmp_path, monkeypatch, capsys):
    fb, seen = archive_fixture(tmp_path, monkeypatch, clear_rc=2)
    assert archive(fb) == gk.RC_REFUSED
    out = capsys.readouterr().out
    assert "force_experience_archival is still set" in out and "--resume" in out   # the way back


def test_archive_touches_nothing_when_the_pre_read_cannot_answer(tmp_path, monkeypatch):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    script_runner(fb, {"experience-read.sh": lambda a, s: {"rc": 1, "stdout": "", "stderr": "daemon unreachable"}})
    with pytest.raises(gk.KitError, match="could not say whether the record exists") as err:
        archive(fb)
    assert err.value.rc == gk.RC_ERROR and names(fb) == ["experience-read.sh"] and Path(TRACE).exists()


@pytest.mark.parametrize("trace,anchors,match", [
    ("notes/trace.md", None, "outside agents/<agent>/temp/scratch/"),
    ("/tmp/claude-0/x/scratchpad/agents/a/temp/scratch/s/t.md", None, "harness scratch"),
    ("agents/alpha/temp/scratch/s1/missing.md", None, "non-empty .md"),
    (TRACE, {"verbatim_anchors": []}, "every key and content non-empty"),
    (TRACE, {"verbatim_anchors": [{"key": "k", "content": ""}]}, "every key and content non-empty"),
])
def test_archive_refuses_bad_inputs_before_any_call(tmp_path, monkeypatch, trace, anchors, match):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    if anchors is not None:
        Path("anchors.json").write_text(json.dumps(anchors))
    with pytest.raises(gk.KitError, match=re.escape(match)):
        archive(fb, trace=trace)
    assert fb.calls == [] and Path(TRACE).exists()


def test_archive_refuses_a_summary_of_two_lines(tmp_path, monkeypatch):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    with pytest.raises(gk.KitError, match="--summary is one line"):
        archive(fb, "--summary", "groom firing 44:\n4 verdicts read back")      # the last one wins
    assert fb.calls == [] and Path(TRACE).exists()


def test_archive_refuses_a_firing_that_is_not_positive(tmp_path, monkeypatch):
    fb, seen = archive_fixture(tmp_path, monkeypatch)
    with pytest.raises(gk.KitError, match="positive firing number"):
        archive(fb, firing=0)
    assert fb.calls == []


def test_selftest_arms_for_the_close_go_red_when_the_archive_consumes_early(monkeypatch):
    """The archive arm is a must-fail arm: an archive that loses the trace before the read-back reads CONSUMED."""
    real = gk.cmd_archive

    def eager(args, backend=None):
        Path(args.trace_file).unlink(missing_ok=True)
        return real(args, backend)
    monkeypatch.setattr(gk, "cmd_archive", eager)
    arm = [c for c in gk.close_controls() if c["name"].startswith("archive with no read-back")][0]
    assert not arm["fired"] and arm["got"].endswith("CONSUMED")
