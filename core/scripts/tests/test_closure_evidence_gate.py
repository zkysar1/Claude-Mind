"""Pins the closure-evidence gate () and its session-scratch advisory ().

THE DEFECT: g-373-125 closed on narrative. Its outcome 2 required a unit to land
"within 30s of the POST"; the note said "landed within ~5s" with no timestamp
(the first check ran ~115 s after the POST). It called a session-scratch file
"owncloud push OK", and session scratch is machine-local, so the store never
had it. The own-unit verify passed both.

Every refusal below is paired with a control on the same fixture that must pass
(guard-1082: a bare `rc != 0` is also satisfied by a usage error). The module
tests inject the store probe; the CLI tests run the real script against a tmp
world through the MIND_WORLD seam with STORAGE_BACKEND=local.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _body_stamp  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from gates import intake_route, origin_signal, residual_work  # noqa: E402
from gates.closure_evidence import (  # noqa: E402
    advisory_text, classify, deferred_carriers, evaluate, open_claims, parse_rows, refusal_text,
    remedy_lines, scratch_citations, template_blank_rows, timestamps, worker_release_lines)


def _load_script(name: str):
    """A hyphenated script, loaded for its functions."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_")[:-3], CORE_SCRIPTS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GFA = _load_script("goal-field-append.py")  # compose() and sentinel_for(): the append's own shape

ROOTS = {"project": Path("/opt/mind"), "world": Path("/opt/mind/.mind-data/world"),
         "meta": Path("/opt/mind/.mind-data/meta"), "agents": Path("/opt/mind/agents")}
SCRATCH = ("agents/charlie/sessions/57c55134e5b5429cbfa2dbd142b9574d/scratch/"
           "g-373-125-root-cause-analysis.md")
G373125 = {"id": "g-373-125", "verification": {"outcomes": [
    "Root cause named from IntentEngineVerticle/SeedGetterVerticle code + a live or replayed log",
    "On a fresh fileworld-smoke vessel, the unit appears in /reportapi/units within 30s of "
    "the POST, no JVM restart - measured live, dev-first"]}}


def _probe(store=None, local=None, machine_local=("/sessions/",)):
    """store/local: sets of path suffixes present there (None = everything)."""
    def probe(path, kind):
        s = str(path).replace("\\", "/")
        ml = any(m in s for m in machine_local)
        here = local is None or any(s.endswith(x) for x in local)
        there = store is None or any(s.endswith(x) for x in store)
        return {"local": here, "store": (None if ml else there), "machine_local": ml,
                "is_dir": False}
    return probe


def _eval(note, goal=G373125, **kw):
    return evaluate(goal, note, roots=ROOTS, probe=kw.pop("probe", _probe()), **kw)


# ─── the two  shapes, and their controls ─────────────────────────

def test_a_scratch_file_called_pushed_is_refused():
    note = (f"OUTCOME 1: MET — gated at IntentEngineVerticle.java:2514. Evidence: {SCRATCH} "
            f"(9334 bytes, owncloud push OK).\n\nOUTCOME 2: MET — POST 08:50:29, seen 08:50:33.")
    r = _eval(note)
    assert r["decision"] == "block"
    assert "machine-local" in r["problems"][0] and "store claim cannot be true" in r["problems"][0]
    assert len(r["problems"]) == 1, r["problems"]


def test_the_same_scratch_file_without_a_store_claim_passes():
    note = (f"OUTCOME 1: MET — gated at IntentEngineVerticle.java:2514. Analysis kept at "
            f"{SCRATCH} (9334 bytes).\n\nOUTCOME 2: MET — POST 08:50:29, seen 08:50:33.")
    assert _eval(note)["decision"] == "pass"


def test_a_time_bound_outcome_answered_with_an_approximate_interval_is_refused():
    note = ("OUTCOME 1: MET — replayed log 1790139089616.jsonl, 2,453 records.\n\n"
            "OUTCOME 2: MET — unit rca-verify.md landed within ~5s via GET /reportapi/units.")
    r = _eval(note)
    assert r["decision"] == "block"
    (p,) = r["problems"]
    assert p.startswith("OUTCOME 2 (MET): outcome 2 sets a time bound ('within 30s')")
    assert "cites 0 timestamp(s)" in p


def test_the_measured_remeasurement_with_epoch_stamps_passes():
    """echo's real re-run of outcome 2: three epoch-ms stamps behind the interval."""
    note = ("OUTCOME 1: MET — replayed log 1790139089616.jsonl, 2,453 records, md5 55a2099b.\n\n"
            "OUTCOME 2: MET — POST 1790162002705, unit seen 1790162005298 (poll 3), changeLog "
            "stamped 1790162005263 -> 2.56 s / 2.77 s.")
    assert _eval(note)["decision"] == "pass"


def test_an_approximate_interval_needs_timestamps_even_without_a_bound():
    goal = {"id": "g-1-1", "verification": {"outcomes": ["the cache refreshes"]}}
    assert _eval("OUTCOME 1: MET — refreshed in about 3 minutes, see run 88.", goal=goal)["decision"] == "block"
    assert _eval("OUTCOME 1: MET — refreshed about 3 minutes after the edit: edit 10:01:05, "
                 "refresh 10:04:11.", goal=goal)["decision"] == "pass"


# ─── store and path checks ───────────────────────────────────────────────

GOAL1 = {"id": "g-1-1", "verification": {"outcomes": ["the node is written"]}}


def test_a_governed_path_in_neither_store_nor_disk_is_refused():
    r = _eval("OUTCOME 1: MET — wrote world/knowledge/tree/x.md (3 KB).", goal=GOAL1,
              probe=_probe(store=set(), local=set()))
    assert r["decision"] == "block"
    assert "world/knowledge/tree/x.md is in neither the store nor this box" in r["problems"][0]


def test_a_governed_path_in_the_store_passes():
    assert _eval("OUTCOME 1: MET — wrote world/knowledge/tree/x.md (3 KB).", goal=GOAL1,
                 probe=_probe(store={"x.md"}, local=set()))["decision"] == "pass"


def test_a_local_only_path_warns_and_refuses_only_under_a_store_claim():
    probe = _probe(store=set(), local={"x.md"})
    quiet = _eval("OUTCOME 1: MET — wrote world/knowledge/tree/x.md (3 KB).", goal=GOAL1, probe=probe)
    assert quiet["decision"] == "pass"
    assert "only on this box" in quiet["warnings"][0]
    claimed = _eval("OUTCOME 1: MET — wrote world/knowledge/tree/x.md, synced to the store (3 KB).",
                    goal=GOAL1, probe=probe)
    assert claimed["decision"] == "block"
    assert "the row says it does" in claimed["problems"][0]


def test_a_row_that_asserts_absence_is_not_refused_for_a_missing_path():
    goal = {"id": "g-1-1", "verification": {"outcomes": ["the dead script is removed"]}}
    r = _eval("OUTCOME 1: MET — core/scripts/old-thing.sh removed in 1a2b3c4d.", goal=goal,
              probe=_probe(store=set(), local=set()))
    assert r["decision"] == "pass"
    assert "row asserts absence" in r["warnings"][0]


def test_paths_this_box_cannot_resolve_are_left_alone():
    """A product repo, another host's log, an endpoint: no check, so no refusal."""
    note = ("OUTCOME 1: MET — /opt/GitHub/Ayoai/Server/build.gradle.kts edited, "
            "/var/log/zakcode/alpha.log line 6257, GET /reportapi/units, origin/dev at 2541c4f5.")
    assert _eval(note, goal=GOAL1, probe=_probe(store=set(), local=set()))["decision"] == "pass"


def test_classify_governed_before_project_and_maps_msys_paths():
    assert classify("world/a.md", ROOTS) == ("governed", ROOTS["world"] / "a.md")
    assert classify("/opt/mind/agents/x/y.md", ROOTS)[0] == "governed"
    assert classify("/opt/mind/core/scripts/z.py", ROOTS)[0] == "framework"
    assert classify("core/scripts/z.py", ROOTS) == ("framework", ROOTS["project"] / "core/scripts/z.py")
    assert classify("ops/mind-sidecar/provision-env.sh", ROOTS) == ("unverifiable", None)
    win = {"project": Path("C:/Mind"), "world": Path("C:/Cache/World"), "meta": None,
           "agents": Path("C:/Mind/agents"), "msys": True}
    assert classify("/c/Mind/agents/a/s.md", win)[0] == "governed"


def test_a_dot_prefixed_framework_path_is_checked_like_core():
    """path_tokens stripped the leading dot, so a .claude/ path classified as
    unverifiable and was never checked, while a core/ path was (g-001-12 review).
    Dot-prefixed after a space, a backtick and a paren; the word prefix; and a
    '.claude' embedded in a longer token, which must stay unverifiable (guard-495)."""
    missing = _probe(store=set(), local=set())
    for path in ("core/scripts/new-thing.py", ".claude/rules/new-rule.md",
                 "`.claude/skills/new-skill/SKILL.md`", "(.claude/settings.json)"):
        r = _eval(f"OUTCOME 1: MET — added {path}, 40 lines.", goal=GOAL1, probe=missing)
        assert r["decision"] == "block", (path, r)
        assert f"{path.strip('`()')} does not exist on this box" in r["problems"][0]
    present = _probe(store=set(), local={"SKILL.md"})
    assert _eval("OUTCOME 1: MET — added `.claude/skills/new-skill/SKILL.md`, 40 lines.",
                 goal=GOAL1, probe=present)["decision"] == "pass"
    assert _eval("OUTCOME 1: MET — see widget.claude/notes.md, 40 lines.",
                 goal=GOAL1, probe=missing)["decision"] == "pass"


# ─── the table's structure ────────────────────────────────────────────────

def test_no_table_is_refused_and_names_the_outcome_count():
    r = _eval("Root cause found and live-verified. Unit landed within ~5s.")
    assert r["decision"] == "block"
    assert r["problems"] == ["the note has no evidence table: 2 outcome(s) need one OUTCOME row each"]


def test_a_missing_row_is_named_with_its_outcome():
    r = _eval("OUTCOME 1: MET — replayed log 1790139089616.jsonl.")
    assert r["decision"] == "block"
    assert r["problems"][0].startswith("OUTCOME 2 has no row (\"On a fresh fileworld-smoke vessel")


def test_a_status_other_than_met_or_not_met_is_refused():
    """sig-40: a PASS the gate declined to read would be a check that never ran."""
    r = _eval("OUTCOME 1: PASS — replayed log 1790139089616.jsonl.\n\nOUTCOME 2: MET — 08:50:29 -> 08:50:33.")
    assert r["decision"] == "block"
    assert "must be MET or NOT MET" in r["problems"][0]


def test_prose_that_starts_with_outcome_is_not_a_row():
    """Measured on 182 completed notes: these lines were read as rows when the
    separator after the number was optional."""
    note = ("OUTCOME 1: MET — replayed log 1790139089616.jsonl.\n"
            "Outcome 1's decision stands.\n\n"
            "OUTCOME 5 RATCHET: scope to environments/id, reads 5 today.\n\n"
            "OUTCOME 2: MET — POST 08:50:29, seen 08:50:33.")
    parsed = parse_rows(note)
    assert [r["n"] for r in parsed["rows"]] == [1, 2] and parsed["malformed"] == []
    assert _eval(note)["decision"] == "pass"


def test_bold_and_restated_headers_parse():
    note = ("**OUTCOME 1** (root cause: named): **MET** — replayed 1790139089616.jsonl.\n\n"
            "- OUTCOME 2 (lands within 30s) — MET: POST 08:50:29, seen 08:50:33.")
    assert [(r["n"], r["status"]) for r in parse_rows(note)["rows"]] == [(1, "MET"), (2, "MET")]
    assert _eval(note)["decision"] == "pass"


def test_a_blank_line_ends_a_row():
    r = _eval("OUTCOME 1: MET — and it stands.\n\nThe log 1790139089616.jsonl shows it.\n\n"
              "OUTCOME 2: MET — POST 08:50:29, seen 08:50:33.")
    assert r["decision"] == "block"
    assert r["problems"] == ["OUTCOME 1 (MET): MET with no measured value. Cite the value and its "
                             "source (an output excerpt, a path, a sha, timestamps)"]


# ─── a row in the middle of a line () ─────────────────────────────
#
# Measured 2026-12-22: a goal's closing note answered both outcomes on ONE line. The
# gate read the first row only, "OUTCOME 2 has no row", and refused six closes of a
# finished goal. ONE_LINE is that note with its names replaced; every word around the
# two headers is as it was. Replayed over 4,971 real notes on the same day: 2 verdicts
# change, both from refused to passed, and both notes state every outcome that way.

G_FIRST = {"id": "g-1-1", "verification": {"outcomes": [
    "the three documents were each read, and what each one says is noted in the journal",
    "one finding that serves my purpose was written"]}}
ONE_LINE = ("OUTCOME 1: MET — All three documents' contents were recorded in the journal. Source: "
            "journal entry for g-1-1 in the entry of 2026-12-22, session 2. OUTCOME 2: MET — first "
            "finding was posted. Source: the reply env-7d279f7c2818 reports 1100 bytes and landed "
            "unit 54f794cd; the response before it confirmed status 200.")


def _rows(note):
    return [(r["n"], r["status"]) for r in parse_rows(note)["rows"]]


def test_two_rows_on_one_line_are_two_rows():
    assert _rows(ONE_LINE) == [(1, "MET"), (2, "MET")]
    r = _eval(ONE_LINE, goal=G_FIRST)
    assert (r["decision"], r["problems"]) == ("pass", [])


def test_a_row_inside_a_line_lends_the_row_before_it_no_evidence():
    r = _eval("OUTCOME 1: MET. OUTCOME 2: MET — 1100 bytes landed.", goal=G_FIRST)
    assert r["decision"] == "block"
    assert [p.split(".")[0] for p in r["problems"]] == ["OUTCOME 1 (MET): MET with no measured value"]


def test_a_not_met_row_inside_a_line_needs_its_carrier_like_any_other():
    base = "OUTCOME 1: MET — replayed log 1790139089616.jsonl. OUTCOME 2: NOT MET — no vessel was free"
    r = _eval(base + ".")
    assert r["decision"] == "block"
    (p,) = r["problems"]
    assert p.startswith("OUTCOME 2 (NOT MET): a NOT MET row on a completed close must say")
    assert _eval(base + "; deferred to g-373-130.")["decision"] == "pass"


@pytest.mark.parametrize("said", [
    "Then append OUTCOME 2: MET row citing the summary, and close.",
    "Read the outcome_note of g-1-2 (1458 chars): OUTCOME 2: MET — told on the board, 3 posts.",
    "The gate wants a row. OUTCOME 2: MET needs a value, 1 per outcome.",
    "The unit is done. Outcome 2: met - 5 files.",
    'REREAD 2: "OUTCOME 2: MET — each of the 3 doors has a test."',
    'REREAD 2: "the note says so. OUTCOME 2: MET — each of the 3 doors has a test."',
    'A 5" pipe.\nREREAD 2: "the note says so. OUTCOME 2: MET — each of the 3 doors has a test."',
    "The form is `the first row. OUTCOME 2: MET - 5 files`.",
    "It read \u201cthe first row. OUTCOME 2: MET - 5 files\u201d.",
    "```\nThe other note. OUTCOME 2: MET - 5 files.\n```",
], ids=["mid-sentence", "after-a-colon", "a-word-after", "lower-case", "quoted", "quoted-sentence",
        "quoted-after-a-stray-quote", "backticks", "curly-quotes", "fenced"])
def test_a_sentence_that_only_mentions_a_row_is_not_one(said):
    """The first five are the shapes real notes hold. Each still reads "no row"."""
    note = "OUTCOME 1: MET — replayed log 1790139089616.jsonl.\n\n" + said
    assert _rows(note) == [(1, "MET")]
    r = _eval(note)
    assert r["decision"] == "block"
    assert r["problems"][0].startswith("OUTCOME 2 has no row")


def test_a_complete_table_reads_as_it_did_whatever_a_later_line_repeats():
    """Real shape: a later paragraph restates the rows of an earlier unit in one line."""
    table = ("OUTCOME 1: MET — replayed log 1790139089616.jsonl.\n\n"
             "OUTCOME 2: MET — POST 08:50:29, seen 08:50:33.")
    note = table + "\nRows after unit 1. OUTCOME 1: NOT MET (unchanged). OUTCOME 2: NOT MET (no run)."
    assert _rows(note) == [(1, "MET"), (2, "MET")]
    assert "OUTCOME 2: NOT MET (no run)." in parse_rows(note)["rows"][1]["text"]
    assert _eval(note)["decision"] == "pass"


# ─── : a restated row's own figures are not a measured value ──
#
# MEASURED 2026-11-18 on 's close (three read-only runs, 19:47Z):
# rows that copy the two verification outcomes pass while they carry the
# outcomes' own figures (t=0 in row 1; 13 and "at least 95 percent" in row 2),
# and the same rows reworded without those digits are refused. The figures the
# outcome supplies are what turned a refusal into a pass. Reproduced on this
# box 2026-12-13: restated rows pass rc 0, digit-free restatement blocks rc 3.

G15163 = {"id": "g-378-15163", "verification": {"outcomes": [
    "the census counts every closed goal whose MET row restates its outcome (t=0, 13 and 95)",
    "at least 95 percent of closed goals re-read cleanly"]}}


def test_a_restated_row_lends_its_outcome_figures_no_evidence():
    """Run 3 of the  pair, pinned as a refusal: a row that restates
    its outcome and carries nothing but the outcome's own figures states a
    verdict, not a value (g-115-15288)."""
    note = ("OUTCOME 1: MET — the census counts every closed goal whose MET row restates its "
            "outcome (t=0, 13 and 95).\n\n"
            "OUTCOME 2: MET — at least 95 percent of closed goals re-read cleanly.")
    r = _eval(note, goal=G15163)
    assert r["decision"] == "block"
    assert len(r["problems"]) == 2 and all("no measured value" in p for p in r["problems"])


def test_a_reworded_row_without_the_outcome_figures_is_refused_too():
    """Run 2 of the pair, pinned as a refusal: the same restatement with the
    figures removed. It refused before the fix and must keep refusing."""
    note = ("OUTCOME 1: MET — the census counts every closed goal whose MET row restates its "
            "outcome.\n\n"
            "OUTCOME 2: MET — the required percent of closed goals re-read cleanly.")
    r = _eval(note, goal=G15163)
    assert r["decision"] == "block"
    assert len(r["problems"]) == 2 and all("no measured value" in p for p in r["problems"])


def test_a_row_with_a_new_measured_value_and_a_source_passes_even_when_a_figure_is_shared():
    """The control the defect's DO names: a row that quotes a figure with a
    source keeps passing even when the figure also appears in its outcome —
    the strip removes only the outcome's own tokens, and the measured value
    and its source are new."""
    note = ("OUTCOME 1: MET — census run: 182 closed notes, 0 restated. Source: "
            "core/scripts/census-restated.py output `restated=0`.\n\n"
            "OUTCOME 2: MET — 182 of 190 notes (95.8%) re-read cleanly. Source: "
            "world/audit-reports/g-378-15163/census.md")
    assert _eval(note, goal=G15163)["decision"] == "pass"


def test_not_met_must_be_deferred_to_a_goal():
    base = "OUTCOME 1: MET — replayed log 1790139089616.jsonl.\n\nOUTCOME 2: NOT MET — no vessel"
    assert _eval(base + " was free.")["decision"] == "block"
    assert _eval(base + " was free; deferred to g-373-130.")["decision"] == "pass"


def test_recurring_and_outcome_less_goals_are_noops():
    assert _eval("", goal={"id": "g-1-1", "recurring": True, **G373125})["decision"] == "noop"
    assert _eval("", goal={"id": "g-1-1", "verification": {"outcomes": []}})["decision"] == "noop"


def test_an_agent_leg_close_indexes_the_agent_leg_outcomes():
    goal = {"id": "g-1-1", "participants": ["agent", "user"], "verification": {
        "outcomes": ["a", "b", "c"], "outcomes_agent_leg": ["the draft is in world/x.md"]}}
    note = "agent-leg-complete; user-leg pending\nOUTCOME 1: MET — world/x.md written, 4 KB."
    r = _eval(note, goal=goal)
    assert (r["decision"], r["field"], r["required"]) == ("pass", "outcomes_agent_leg", 1)


def test_timestamps_counts_an_iso_stamp_once():
    assert timestamps("2026-09-23T08:52:24Z and 08:50:29 and 1790162002705") == [
        "2026-09-23T08:52:24Z", "08:50:29", "1790162002705"]


def test_the_refusal_is_short_and_carries_the_format_and_the_retry():
    note = (f"OUTCOME 1: MET — Evidence: {SCRATCH} (owncloud push OK).\n\n"
            f"OUTCOME 2: MET — landed within ~5s.")
    text = refusal_text("g-373-125", _eval(note), "the record's outcome_note")
    assert len(text.encode("utf-8")) <= 2048
    assert "OUTCOME <n>: MET" in text and "deferred to <goal-id>" in text
    assert "--outcome-note-file" in text and "--override-closure-evidence" in text
    # The remedy must be reachable (guard-1532): the file REPLACES the note, and a
    # table-only replacement of a long note is a shrink the daemon refuses.
    assert "keep the note's current text below" in text
    assert "aspirations-query.sh --goal-field id g-373-125 --full" in text


# ─── per-row carriers and the stored-note fix () ─────────────────
#
# Measured 2026-10-08 on a worker Body. Its stored note had a NOT MET row with no
# carrier; the note writer never overwrites, and the refusal's only fix was a
# hand-rebuilt 3,021-character note. Its outcome 3 also deferred to a goal that
# was already completed, which the residual-work gate let through once any other
# row named a live goal. The fixtures are synthetic, in the same shape.

G4 = {"id": "g-9-22", "priority": "HIGH", "category": "infra", "verification": {"outcomes": [
    "the unit builds", "the probe answers", "the host is reprovisioned", "the soak runs a day"]}}
ROWS_1_2 = ("OUTCOME 1: MET - build 42 green, sha 1a2b3c4d.\n"
            "OUTCOME 2: MET - probe answered 200 in 41 ms.\n")
STATUS = {"g-9-6": "completed", "g-9-30": "pending", "g-9-31": "in-progress",
          "g-9-40": "blocked", "g-9-41": "candidate", "g-9-99": None}


def _status(table=None):
    """carrier_status over `table`; an id it lacks raises, as an unreadable store does."""
    table = STATUS if table is None else table
    calls = []

    def look(gid):
        calls.append(gid)
        if gid not in table:
            raise LookupError("store unreadable")
        return table[gid]
    look.calls = calls
    return look


def test_each_not_met_row_needs_its_own_live_carrier():
    """Outcome 4's live carrier must not carry outcome 3."""
    note = (ROWS_1_2 + "OUTCOME 3: NOT MET - reprovision blocked; deferred to g-9-6\n"
            "OUTCOME 4: NOT MET - soak not run; deferred to g-9-30")
    r = _eval(note, goal=G4, carrier_status=_status())
    assert r["decision"] == "block"
    assert r["problems"] == ["OUTCOME 3 (NOT MET): it defers to g-9-6 (completed), and none of them "
                             "is live (still open; parked counts), so nothing owns this gap. "
                             "Name a live goal that does"]
    assert r["fix"] == [{"n": 3, "status": "NOT MET", "needs_carrier": True}]
    # Controls: a live carrier on outcome 3 passes, and a caller that passes no
    # lookup (the pure path) looks nothing up.
    assert _eval(note.replace("g-9-6", "g-9-31"), goal=G4,
                 carrier_status=_status())["decision"] == "pass"
    assert _eval(note, goal=G4)["decision"] == "pass"


def test_a_carrier_that_is_missing_finished_or_the_goal_itself_is_not_live():
    base = (ROWS_1_2 + "OUTCOME 3: NOT MET - reprovision blocked; deferred to {}\n"
            "OUTCOME 4: NOT MET - soak not run; deferred to g-9-30")
    for carrier, said in (("g-9-99", "g-9-99 (not found)"), ("g-9-6", "g-9-6 (completed)"),
                          ("g-9-22", "g-9-22 (this goal)")):
        look = _status()
        r = _eval(base.format(carrier), goal=G4, carrier_status=look)
        assert r["decision"] == "block", carrier
        assert f"it defers to {said}, and none of them is live" in r["problems"][0]
    assert "g-9-22" not in look.calls  # the goal itself is never looked up
    # Nor when its id is stored in another case: the row's ids come back lowered.
    look = _status({**STATUS, "g-9-22": "in-progress"})
    r = _eval(base.format("g-9-22"), goal={**G4, "id": "G-9-22"}, carrier_status=look)
    assert r["decision"] == "block" and "g-9-22" not in look.calls


def _owner_goal(goal, **stamp):
    """`goal` as the owner's own filing: the head, and the stamp only the add path writes."""
    return {**goal, "origin_signal": "user_directive",
            "owner_ask_provenance": {"kind": "interactive", "session": "s-1", "quotes_owner": True, **stamp}}


@pytest.mark.parametrize("carrier,status", [("g-9-30", "pending"), ("g-9-31", "in-progress"),
                                            ("g-9-40", "blocked"), ("g-9-41", "candidate")])
def test_any_open_goal_holds_a_not_met_outcome_and_a_parked_one_is_open(carrier, status):
    """Until 2026-12-26 only the first two counted, so every leftover had to be committed work at once."""
    note = (ROWS_1_2 + f"OUTCOME 3: NOT MET - reprovision blocked; deferred to {carrier}\n"
            "OUTCOME 4: NOT MET - soak not run; deferred to g-9-30")
    r = _eval(note, goal=G4, carrier_status=_status())
    assert STATUS[carrier] == status
    assert (r["decision"], r["problems"], r["fix"]) == ("pass", [], [])


def test_whose_ask_it_was_is_refused_in_one_place():
    """An open goal answers a row here whoever asked. That the rest of the owner's ask is not left with
    a parked goal is gates/residual_work.py's to refuse, for rows and sentences alike."""
    note = (ROWS_1_2 + "OUTCOME 3: NOT MET - reprovision blocked; deferred to g-9-41\n"
            "OUTCOME 4: NOT MET - soak not run; deferred to g-9-30")
    for goal, parked in ((_owner_goal(G4), ["g-9-41"]), (G4, [])):
        r = _eval(note, goal=goal, carrier_status=_status())
        assert (r["decision"], r["problems"]) == ("pass", [])
        queue = [{"id": "asp-9", "goals": [{**goal, "id": "g-9-22"}, *({"id": g, "status": STATUS[g]}
                                                                       for g in ("g-9-41", "g-9-30"))]}]
        r = residual_work.evaluate("g-9-22", note, None, queue, None, None)
        assert (r["parked_holders"], r["would_block"]) == (parked, bool(parked))

def test_any_live_carrier_on_the_row_counts_and_a_lettered_child_is_looked_up_as_itself():
    """guard-2414: a pattern that drops "-b" looks up the parent, here a completed goal."""
    look = _status({**STATUS, "g-9-6-b": "pending"})
    note = (ROWS_1_2 + "OUTCOME 3: NOT MET - x; deferred to g-9-6 and g-9-30\n"
            "OUTCOME 4: NOT MET - y; deferred to g-9-6-b")
    assert _eval(note, goal=G4, carrier_status=look)["decision"] == "pass"
    assert "g-9-6-b" in look.calls
    assert deferred_carriers("NOT MET - y; Deferred to G-9-6-b, then g-9-7") == ["g-9-6-b", "g-9-7"]


def test_a_carrier_lookup_that_cannot_run_warns_and_never_refuses():
    note = (ROWS_1_2 + "OUTCOME 3: NOT MET - x; deferred to g-9-7\n"
            "OUTCOME 4: NOT MET - y; deferred to g-9-30")
    r = _eval(note, goal=G4, carrier_status=_status())  # g-9-7 is not in the table: it raises
    assert r["decision"] == "pass"
    assert r["warnings"] == ["OUTCOME 3: carrier lookup failed, so its liveness is unchecked: "
                             "g-9-7 (store unreadable)"]
    # Control: the same row, with a lookup that answers, is refused.
    assert _eval(note, goal=G4, carrier_status=_status({**STATUS, "g-9-7": "completed"})
                 )["decision"] == "block"


def test_an_appended_corrected_row_replaces_the_stored_one():
    stored = (ROWS_1_2 + "OUTCOME 3: NOT MET - x; deferred to g-9-30\n"
              "OUTCOME 4: NOT MET - soak not run.\n\nThe narrative the closer wrote.")
    assert _eval(stored, goal=G4, carrier_status=_status())["decision"] == "block"
    fixed = GFA.compose(stored, "OUTCOME 4 (corrected): NOT MET - soak not run; deferred to "
                                "g-9-31", "closure-fix-1")
    r = _eval(fixed, goal=G4, carrier_status=_status())
    assert r["decision"] == "pass", r["problems"]
    assert [(e["n"], e["corrected"]) for e in parse_rows(fixed)["superseded"]] == [(4, False)]
    # Control: the same append without "(corrected)" is a second row, refused as one.
    plain = GFA.compose(stored, "OUTCOME 4: NOT MET - soak not run; deferred to g-9-31",
                        "closure-fix-1")
    assert _eval(plain, goal=G4, carrier_status=_status())["problems"] == [
        "OUTCOME 4 has 2 rows. Write one"]


def test_a_corrected_row_counts_only_in_its_header_and_only_when_it_comes_last():
    fixed = "OUTCOME 1: PASS - done\n\nOUTCOME 1 (corrected): MET - 42 lines written."
    assert _eval(fixed, goal=GOAL1)["decision"] == "pass"  # it replaces a malformed header too
    assert "must be MET or NOT MET" in _eval("OUTCOME 1: PASS - done", goal=GOAL1)["problems"][0]
    not_last = "OUTCOME 1 (corrected): MET - 42 lines written.\n\nOUTCOME 1: MET - 43 lines written."
    in_text = "OUTCOME 1: MET - 42 lines.\n\nOUTCOME 1: MET - 43 lines (corrected count)."
    for note in (not_last, in_text):
        assert _eval(note, goal=GOAL1)["problems"] == ["OUTCOME 1 has 2 rows. Write one"], note


def test_an_append_sentinel_or_a_body_signature_ends_a_row_and_lends_it_no_evidence(monkeypatch):
    """Both follow a row with no blank line between, and both carry digits that
    would pass a MET row's evidence check: a marker, and a sid and host."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "5af0e4c17d")
    tails = (GFA.sentinel_for("closure-fix-1"), _body_stamp.stamp_line())
    assert tails[1] and "5af0e4c1" in tails[1]  # the writers' own line, digits included
    for tail in tails:
        assert _eval(f"OUTCOME 1: MET - the node is written.\n{tail}", goal=GOAL1)["problems"] == [
            "OUTCOME 1 (MET): MET with no measured value. Cite the value and its source (an "
            "output excerpt, a path, a sha, timestamps)"], tail
        # Control: a measured value passes with either line below it.
        assert _eval(f"OUTCOME 1: MET - the node is written, 42 lines.\n{tail}",
                     goal=GOAL1)["decision"] == "pass", tail


STORED_ZC = (ROWS_1_2 + "OUTCOME 3: NOT MET - reprovision blocked; deferred to g-9-6\n"
             "OUTCOME 4: NOT MET - soak not run.\n\n" + "The narrative the closer wrote. " * 90)


def test_the_refusal_hands_over_the_carrier_filing_and_the_one_append_that_fixes_the_note():
    r = _eval(STORED_ZC, goal=G4, carrier_status=_status())
    assert [(f["n"], f["status"], f["needs_carrier"]) for f in r["fix"]] == [
        (3, "NOT MET", True), (4, "NOT MET", True)]
    lines = remedy_lines("g-9-22", r, goal=G4, note=STORED_ZC, stored=True, source="world")
    text = refusal_text("g-9-22", r, "the record's outcome_note", remedy=lines, stored=True)
    assert len(text.encode("utf-8")) <= 2048, len(text.encode("utf-8"))
    # The filing: its body is JSON that parks, and a parked goal holds the rest.
    i = lines.index("bash core/scripts/aspirations-add-goal.sh --source world asp-9 <<'GOAL'")
    body = json.loads(lines[i + 1])
    assert lines[i + 2] == "GOAL"
    # MEDIUM although the finished goal is HIGH: copying it made 69 of 134 leftovers HIGH.
    assert G4["priority"] == "HIGH"
    assert (body["priority"], body["category"], body["participants"]) == ("MEDIUM", "infra", ["agent"])
    assert origin_signal.is_valid(body["origin_signal"])
    assert body["title"] == "Residual: <what is missing>"    # goal-titles.md: no ids; the label names the parent
    # rb-102237: the label the residual-work gate reads as this goal's own provenance. It was
    # decomposition:<goal>, which read every carrier as an HTN child and an exempt filing.
    assert body["origin_signal"] == "residual:g-9-22"
    # : a goal filed with no outcome closes with nothing to answer for.
    assert body["verification"]["outcomes"] == ["<each outcome of g-9-22 it still has to meet>"]
    # : the carrier's description names the parent's notes and holds a slot for its design cautions.
    assert "Read g-9-22 progress_note and outcome_note before designing." in body["description"]
    assert "DESIGN CAUTIONS carried from g-9-22: <copy each caution" in body["description"]
    assert intake_route.route_intake(body, config=intake_route.load_config(PROJECT_ROOT),
                                     user_context=False) == "candidate"
    # The two answers that need no new goal come before the filing.
    at = [lines[i - 1].index(s) for s in ("Finish it here if you can", "An open goal holds it?",
                                          "Neither? File it", "It parks and holds the rest")]
    assert at == sorted(at)
    # The append: one corrected row per failing outcome, then the closing word.
    j = lines.index("bash core/scripts/goal-field-append.sh --source world g-9-22 outcome_note "
                    "closure-fix-1 --value-stdin <<'ROWS'")
    assert lines[j + 1:j + 4] == [
        "OUTCOME 3 (corrected): NOT MET - <what is missing>; deferred to <live goal-id>",
        "OUTCOME 4 (corrected): NOT MET - <what is missing>; deferred to <live goal-id>", "ROWS"]
    # Replayed: the closer fills the rows in and appends them, and the same close passes.
    rows = "\n".join(lines[j + 1:j + 3]).replace("<what is missing>", "not run").replace(
        "<live goal-id>", "g-9-30")
    assert _eval(GFA.compose(STORED_ZC, rows, "closure-fix-1"), goal=G4,
                 carrier_status=_status())["decision"] == "pass"
    # The rows stand in for the format; the full rewrite stays on offer.
    assert "Format:" not in text and "as it was. Or rewrite the whole note" in text


@pytest.mark.parametrize("owners", [True, False], ids=["the owner's", "the fleet's"])
def test_the_printed_filing_commits_the_rest_of_the_owners_ask_and_parks_the_fleets(owners, tmp_path):
    goal = {**G4, "priority": "LOW"}
    goal = _owner_goal(goal) if owners else goal
    lines = remedy_lines("g-9-22", _eval(STORED_ZC, goal=goal, carrier_status=_status()), goal=goal)
    i = lines.index("bash core/scripts/aspirations-add-goal.sh --source world asp-9 <<'GOAL'")
    body = json.loads(lines[i + 1])
    assert body["priority"] == "MEDIUM"
    assert lines[i - 1].endswith("It parks and holds the rest; for the owner's ask it commits:")
    # Filed as printed, through the door, with the goal it is left over from in the queue.
    (tmp_path / "aspirations.jsonl").write_text(json.dumps({"id": "asp-9", "goals": [goal]}) + "\n", encoding="utf-8")
    config = {**intake_route.load_config(PROJECT_ROOT), "world_dir": str(tmp_path)}
    assert intake_route.apply(body, config=config, source="world", agent_name="alpha") == (
        "pending" if owners else "candidate")


def test_the_printed_commands_run_as_shell(tmp_path):
    """Each command with its script swapped for cat: its stdin must be exactly the
    body or the rows. A closing word off column 0 would swallow the rest instead."""
    r = _eval(STORED_ZC, goal=G4, carrier_status=_status())
    lines = remedy_lines("g-9-22", r, goal=G4, note=STORED_ZC, stored=True)
    for head, end in (("bash core/scripts/aspirations-add-goal.sh", "GOAL"),
                      ("bash core/scripts/goal-field-append.sh", "ROWS")):
        i = next(n for n, ln in enumerate(lines) if ln.startswith(head))
        k = lines.index(end, i)
        script = tmp_path / f"{end}.sh"
        script.write_text("\n".join(["cat" + lines[i][lines[i].index(" <<"):]] + lines[i + 1:k + 1]
                                    + ["echo after"]) + "\n", encoding="utf-8")
        out = subprocess.run(bash_cmd(script), capture_output=True, text=True, timeout=60).stdout
        assert out == "\n".join(lines[i + 1:k]) + "\nafter\n", out


RELEASE_G922 = ("bash core/scripts/iteration-close.sh --phase verify --goal g-9-22 --status released "
                "--source world --outcome <deep|routine> --summary \"<what this pass did and what is left>\"")


def test_a_worker_is_handed_the_release_first_and_no_carrier_filing():
    """worker_release_lines: a NOT MET row is the goal's own unmet outcome, so a worker Body's
    remedy leads with the release (worker-loop Phase 4a, DID NOT FINISH), and the "Residual:"
    filing for its own remainder is not offered."""
    r = _eval(STORED_ZC, goal=G4, carrier_status=_status())
    lines = remedy_lines("g-9-22", r, goal=G4, note=STORED_ZC, stored=True, source="world", worker=True)
    assert lines[0].startswith("  Outcome 3, 4 reads NOT MET, so this pass did not finish g-9-22.")
    assert lines[1] == RELEASE_G922
    assert lines[2].startswith("  Close it only when each NOT MET gap is ANOTHER live goal's own work")
    assert not any("aspirations-add-goal.sh" in ln or "Residual:" in ln for ln in lines)
    text = refusal_text("g-9-22", r, "the record's outcome_note", remedy=lines, stored=True)
    assert len(text.encode("utf-8")) <= 2048, len(text.encode("utf-8"))
    assert text.index(RELEASE_G922) < text.index("goal-field-append.sh")  # the release leads the fixes
    # Control: the same refusal for a non-worker closer keeps the filing and offers no release.
    plain = remedy_lines("g-9-22", r, goal=G4, note=STORED_ZC, stored=True, source="world")
    assert "bash core/scripts/aspirations-add-goal.sh --source world asp-9 <<'GOAL'" in plain
    assert not any("--status released" in ln for ln in plain)


def test_a_worker_refused_on_met_rows_alone_is_not_told_to_release():
    """Only an outcome that reads NOT MET means the pass did not finish: a MET row that cites no
    measured value is a note to fix, and the close stays the action."""
    r = _eval("OUTCOME 1: MET - the node is written.", goal=GOAL1)
    assert r["decision"] == "block"
    lines = remedy_lines("g-1-1", r, goal=GOAL1, note="OUTCOME 1: MET - the node is written.",
                         stored=True, worker=True)
    assert lines and not any("--status released" in ln for ln in lines)
    assert worker_release_lines("g-1-1", r) == []


def test_every_printed_row_reads_as_unfilled_and_a_filled_row_does_not():
    """The rows remedy_lines() prints hold blanks, and goal-field-append refuses an outcome_note row that
    still holds one (g-250-363). The blank set is derived from the constants the rows are printed from."""
    r = _eval(STORED_ZC, goal=G4, carrier_status=_status())
    rows = [ln for ln in remedy_lines("g-9-22", r, goal=G4, note=STORED_ZC, stored=True)
            if ln.startswith("OUTCOME")]
    assert rows, "positive control: a stored note's remedy prints rows"
    assert [n for n, _ in template_blank_rows("\n".join(rows))] == \
        [int(ln.split()[1].rstrip(":")) for ln in rows]
    assert template_blank_rows("OUTCOME 1: NOT MET - needs a live session; deferred to g-9-23") == []


def test_a_stored_note_with_no_table_keeps_the_format_with_both_forms():
    """The append rows carry the format only for outcomes whose status is known.
    With no table they show the MET form alone, so the format stays beside them."""
    note = "Done. The narrative only."
    r = _eval(note, goal=G4)
    lines = remedy_lines("g-9-22", r, goal=G4, note=note, stored=True)
    text = refusal_text("g-9-22", r, "the record's outcome_note", remedy=lines, stored=True)
    assert "Format:" in text and "NOT MET - <what is missing>; deferred to <goal-id>" in text
    assert "OUTCOME 4: MET - <measured value>" in text
    assert not [ln for ln in lines if ln.startswith("OUTCOME") and "(corrected)" in ln]
    assert len(text.encode("utf-8")) <= 2048


def test_a_close_with_no_table_is_told_what_each_row_must_answer():
    """With no table the problem names only a count, so the closer had to fetch the goal to learn what each
    row answers. Measured 2026-11-29 over 24 h of worker-Body closes: 6 of 8 refusals had no table, and the
    Bodies read gate source next. The refusal lists the outcomes, whether or not the note is stored."""
    note = "Done. The narrative only."
    r = _eval(note, goal=G4)
    for stored in (False, True):
        lines = remedy_lines("g-9-22", r, goal=G4, note=note, stored=stored)
        text = refusal_text("g-9-22", r, "the close's --summary text", remedy=lines, stored=stored)
        assert "  The 4 outcome(s) to answer, one row each, in this order:" in lines, stored
        assert [ln for ln in lines if ln.startswith("    ") and ln[4:5].isdigit()] == [
            "    1. the unit builds", "    2. the probe answers", "    3. the host is reprovisioned",
            "    4. the soak runs a day"], stored
        assert len(text.encode("utf-8")) <= 2048, (stored, len(text.encode("utf-8")))
        # Copied into a note, the list is prose: it never reads as a row, so it cannot stand in for the table.
        listed = "\n".join(ln for ln in lines if ln.startswith("    "))
        assert parse_rows(listed)["rows"] == [] and parse_rows(listed)["malformed"] == []
    # Control: a note that has a row gets no list; its missing rows are named with their text already.
    one_row = "OUTCOME 1: MET - build 42 green, sha 1a2b3c4d."
    r = _eval(one_row, goal=G4)
    assert r["decision"] == "block"
    assert not [ln for ln in remedy_lines("g-9-22", r, goal=G4, note=one_row, stored=False) if "to answer" in ln]


def test_a_note_that_is_not_stored_gets_the_format_and_each_fix_a_new_marker():
    note = "OUTCOME 1: MET - the node is written."
    r = _eval(note, goal=GOAL1)
    assert remedy_lines("g-1-1", r, goal=GOAL1, note=note, stored=False) == []
    text = refusal_text("g-1-1", r, "the close's --summary text", remedy=[], stored=False)
    assert "Format:" in text and "goal-field-append" not in text
    # A stored note that already holds closure-fix-1 gets closure-fix-2: the marker
    # is the append's idempotency key, so a repeat would store nothing.
    again = GFA.compose(note, "OUTCOME 1 (corrected): MET - the node is written.", "closure-fix-1")
    lines = remedy_lines("g-1-1", _eval(again, goal=GOAL1), goal=GOAL1, note=again, stored=True)
    assert lines[1].endswith(" outcome_note closure-fix-2 --value-stdin <<'ROWS'"), lines
    assert lines[2] == ("OUTCOME 1 (corrected): MET - <measured value>. Source: <command + "
                        "output | path | sha>")


# ─── a NOT MET row past the declared outcomes () ───────────────
#
# Measured 2026-10-30 ( occurrence 16).  declared ONE outcome and
# closed on a note with two rows: "OUTCOME 1: MET" (a local, uncommitted label
# edit, for an outcome that asks for a merged fix and a dev run) and "OUTCOME 2:
# NOT MET ... Residual carried by ." Row 2 maps to no declared outcome,
# and the loop that checks each NOT MET row ran over the declared outcomes only,
# so the close passed with one warning, and once  closed on unrelated work
# nothing owned the label edit for 14 h 46 min. The note is the stored one,
# verbatim (guard-920), signatures included;  was pending when the close
# landed.

G382_59 = {"id": "g-382-59", "verification": {"outcomes": [
    "After the fix merges and one dev run publishes its contact sheet, a 3x crop of one frame "
    "shows the Dock_Compact label as a recognisable menu mark (not a hollow rectangle), and the "
    "run's frames are named in the closing note."]}}
G382_59_NOTE = (
    "OUTCOME 1: MET — The compact dock button's label was changed from the glyph \"☰\" (U+2630) "
    "to the ASCII string \"Menu\" in GameScripts/StarterGui/AyoaiPlayerGuis/EnviroButton.client.lua "
    "(line 365, compactButton.Text), keeping Size, Position and BackgroundColor3 untouched. "
    "Source: git diff of the file showed exactly one changed line (the Text assignment); "
    "post-edit grep for U+2630/☰ in the file returned no hit. Verification: the single-line diff "
    "confirmed only the label changed.\n\n"
    "OUTCOME 2: NOT MET — Post-merge / post-deploy acceptance (a dev run publishing its contact "
    "sheet, 3x crop showing a recognisable menu mark, frames named in the closing note) could "
    "not be banked at this unit's close: the fix is local-uncommitted and not yet merged to "
    "origin/main, and no dev run has published frames since the fix. Residual carried by "
    "g-382-111.\n\n"
    "Auto-signed: alpha worker Body dec9c5e65d2c4a0db99e4c582597e6e7, hostname cc-04.\n\n"
    "Auto-signed: alpha worker Body dec9c5e6, hostname zc-05.")
G382_59_FIXED = G382_59_NOTE.replace("Residual carried by g-382-111.", "Residual deferred to g-382-111.")
PAST = ("OUTCOME 2 (NOT MET, matches none of the 1 declared outcome(s)): a NOT MET row on a "
        "completed close must say \"deferred to <goal-id>\" so the residual-work gate can "
        "require that goal to be live")


def test_a_not_met_row_past_the_declared_outcomes_needs_its_deferral_like_any_row():
    look = _status({"g-382-111": "pending"})
    r = _eval(G382_59_NOTE, goal=G382_59, carrier_status=look)
    assert r["decision"] == "block"
    assert r["problems"] == [PAST]
    assert r["fix"] == [{"n": 2, "status": "NOT MET", "needs_carrier": True}]
    assert "row(s) [2] match no outcome (1 in outcomes)" in r["warnings"]
    assert look.calls == []  # the row names no carrier, so there was nothing to look up
    # The structural half needs no lookup, so the pure path refuses it too: that is the path
    # closure-would-block observes.
    assert _eval(G382_59_NOTE, goal=G382_59)["decision"] == "block"
    # Control, the replay's own: the same row deferred to a live goal passes, warning kept.
    ok = _eval(G382_59_FIXED, goal=G382_59, carrier_status=look)
    assert (ok["decision"], ok["problems"], ok["fix"]) == ("pass", [], [])
    assert ok["warnings"] == ["row(s) [2] match no outcome (1 in outcomes)"]
    assert look.calls == ["g-382-111"]


def test_a_row_past_the_declared_outcomes_needs_a_live_carrier_of_its_own():
    dead = _eval(G382_59_FIXED, goal=G382_59, carrier_status=_status({"g-382-111": "completed"}))
    assert dead["decision"] == "block"
    assert dead["problems"] == [
        "OUTCOME 2 (NOT MET, matches none of the 1 declared outcome(s)): it defers to g-382-111 "
        "(completed), and none of them is live (still open; parked counts), so nothing "
        "owns this gap. Name a live goal that does"]
    # A carrier the lookup cannot answer is a warning, never a refusal.
    unknown = _eval(G382_59_FIXED, goal=G382_59, carrier_status=_status({}))
    assert unknown["decision"] == "pass"
    assert ("OUTCOME 2: carrier lookup failed, so its liveness is unchecked: "
            "g-382-111 (store unreadable)") in unknown["warnings"]


def test_each_not_met_row_past_the_declared_outcomes_is_checked_on_its_own():
    """Row 3's live carrier must not carry row 2, and a row numbered 0 is past the table too."""
    note = ("OUTCOME 1: MET - 42 lines written.\n\n"
            "OUTCOME 2: NOT MET - soak not run; deferred to g-9-6\n"
            "OUTCOME 3: NOT MET - reprovision blocked; deferred to g-9-30\n"
            "OUTCOME 0: NOT MET - nothing named.")
    r = _eval(note, goal=GOAL1, carrier_status=_status())
    assert r["decision"] == "block"
    assert [p.split(":")[0] for p in r["problems"]] == [
        "OUTCOME 0 (NOT MET, matches none of the 1 declared outcome(s))",
        "OUTCOME 2 (NOT MET, matches none of the 1 declared outcome(s))"]
    assert r["fix"] == [{"n": 0, "status": "NOT MET", "needs_carrier": True},
                        {"n": 2, "status": "NOT MET", "needs_carrier": True}]
    # Control: with row 2 on a live carrier and row 0 gone, the same note passes.
    fixed = note.replace("g-9-6", "g-9-31").replace("\nOUTCOME 0: NOT MET - nothing named.", "")
    assert _eval(fixed, goal=GOAL1, carrier_status=_status())["decision"] == "pass"


def test_a_met_row_or_an_agent_leg_close_past_the_declared_outcomes_stays_a_warning():
    met = "OUTCOME 1: MET - 42 lines written.\n\nOUTCOME 2: MET - merged, sha 1a2b3c4d."
    r = _eval(met, goal=GOAL1)
    assert (r["decision"], r["problems"]) == ("pass", [])
    assert r["warnings"] == ["row(s) [2] match no outcome (1 in outcomes)"]
    # A collaborative goal's agent-leg close has its user leg past the leg's count. That row
    # waits on a person, which no goal id can carry, so it is not read as a deferral.
    goal = {"id": "g-1-1", "participants": ["agent", "user"], "verification": {
        "outcomes": ["a", "b"], "outcomes_agent_leg": ["the draft is in world/x.md"]}}
    leg = ("agent-leg-complete; user-leg pending\nOUTCOME 1: MET — world/x.md written, 4 KB.\n\n"
           "OUTCOME 2: NOT MET — the owner has not read it.")
    r = _eval(leg, goal=goal)
    assert (r["decision"], r["field"]) == ("pass", "outcomes_agent_leg")
    # Not checked past the table when the goal declares no outcome at all: the filing the refusal
    # prints has a place for the outcomes instead ().
    assert _eval("OUTCOME 1: NOT MET - x.", goal={"id": "g-1-1", "verification": {"outcomes": []}}
                 )["decision"] == "noop"


# ─── the surviving gap: the close passes, the carrier is never told () ──
#
# Measured 2026-12-11 by this goal's step 15.2 (scratch replay-g391-116-current.json):
# the  stored VOID CLOSE passes evaluate() on current code — ONE declared
# outcome, row 1 MET, row 2 NOT MET deferring to live  — with only the warning
# 'row(s) [2] match no outcome (1 in outcomes)'. The close is honest about the gap;
# what nobody writes is the carrier's deferred_outcomes entry, so the carrier owes
# nothing at its own close and the residual stays owned in prose only (guard-7753).
# The census behind the fix's posture (scratch/census-defer-entries.json): 550
# completed closes, 30 carry a deferring row, 54 of 69 carrier pairs hold NO entry —
# the entry is never written in practice, so the fix writes it on the close path
# (append form, under the carrier's lock) instead of widening the refusal surface.
# owed_deferrals() is the enumeration the close path runs; the tests below pin the
# gap it closes and the entries it owes.

G391_116 = {"id": "g-391-116", "verification": {"outcomes": [
    "A PEARL_RECALL=1 launch flag renders -Dayoai.perception.recall.enabled=true into "
    "JAVA_TOOL_OPTIONS at every provision site, and a live DEV launch reads the property "
    "back."]}}
G391_116_NOTE = (  # the stored VOID CLOSE's outcome table, verbatim (guard-920) bar its instance id
    "OUTCOME 1: MET — the recall JVM property is rendered at BOTH JAVA_TOOL_OPTIONS "
    "printf sites of provision-env.sh, armed by PEARL_RECALL in 1/true/yes/on "
    "(case-insensitive); unset and 0/false/no/off render an unchanged line. Source: "
    "git show 23a67322 ops/mind-sidecar/provision-env.sh (RECALL_PROPS blocks ~L1571 "
    "and ~L6324); test_render_assertions.py test_pearl_recall_arming GREEN 73 passed "
    "0 failed; lifecycle recall test 22 passed 0 failed.\n\n"
    "OUTCOME 2: NOT MET — a live DEV launch read-back of JAVA_TOOL_OPTIONS was not "
    "performed; the operator box has no provision-env.sh checkout and the launch chain "
    "provisions from the deployed-repo EFS artifact, so no live leg can exercise an "
    "unmerged branch. Source: efs-ssh.sh probe of the operator instance (reachable; find "
    "/opt /home /srv /usr/local /root for provision-env.sh returned zero hits). "
    "Deferred to g-391-79 (this goal's own unblock target), whose capped leg arms "
    "PEARL_RECALL on the capped instance and reads the property back.\n\n"
    "Auto-signed: alpha worker Body 9f20abc7, hostname zc-04.")


def test_the_deferring_close_passes_and_the_carrier_is_never_told():
    """The gap itself, pinned: the  and  replays pass evaluate() on
    current code. The gap's MECHANICS (the row's liveness is checked, but nothing on
    the pass path writes the carrier's entry) are pinned here; the enumeration that
    closes the gap (owed_deferrals, g-378-18070) is pinned by the test below."""
    look = _status({"g-391-79": "pending"})
    r = _eval(G391_116_NOTE, goal=G391_116, carrier_status=look)
    assert r["decision"] == "pass" and r["problems"] == []
    assert r["warnings"] == ["row(s) [2] match no outcome (1 in outcomes)"]
    assert look.calls == ["g-391-79"]  # liveness checked, entry not written: the gap
    # The  replay's deferred control passes the same way (its row defers to a
    # live carrier), so the surviving gap is not the row past the table — it is the
    # missing entry on the carrier.
    ok = _eval(G382_59_FIXED, goal=G382_59, carrier_status=_status({"g-382-111": "pending"}))
    assert (ok["decision"], ok["problems"]) == ("pass", [])
    # evaluate() writes nothing and its result carries no entry: the pass path
    # never writes the carrier's entry. owed_deferrals () enumerates
    # what the close path owes; the wiring that writes it lives at the write path.
    assert "deferred_outcomes" not in r


def test_the_close_path_owes_one_entry_per_deferring_row_and_the_carrier_then_answers():
    """After the fix (): owed_deferrals() enumerates the append-form entries
    the close path writes, one per NOT MET row that defers, and once written the carrier
    holds an UNADDRESSED entry — its own close is then refused by the carrier-side gate
    until its closer answers. The existing passing controls keep passing."""
    from gates.closure_evidence import owed_deferrals  # exists only after the fix
    from gates.deferred_outcomes import resolve_append, evaluate as carrier_evaluate

    entries = owed_deferrals(G391_116, G391_116_NOTE)
    assert [e["append"]["from_goal"] for e in entries] == ["g-391-116"]
    (entry,) = [e["append"] for e in entries]
    assert entry["outcome_index"] == 2 and entry["text"].startswith("a live DEV launch")
    # The entry is a new obligation, not its answer: the carrier's closer sets the rest.
    stored, problems = resolve_append(entries[0], None)
    assert problems == [] and stored == [entry]
    carrier = {"id": "g-391-79", "status": "pending", "deferred_outcomes": stored}
    res = carrier_evaluate(carrier)
    assert res["would_block"] and res["decision_path"] == "unaddressed"
    # The  replay's row owes its carrier too (row 2, past the declared outcomes).
    g382 = owed_deferrals(G382_59, G382_59_FIXED)
    assert [(e["append"]["from_goal"], e["append"]["outcome_index"]) for e in g382] == \
        [("g-382-59", 2)]
    # Controls: a MET row, a row with no deferral, and a row deferring to the goal itself
    # owe nothing — the enumeration reads the same rows the gate reads.
    assert owed_deferrals(G391_116, "OUTCOME 1: MET — done.") == []
    assert owed_deferrals(G391_116, "OUTCOME 1: NOT MET — the leg was never run.") == []
    own = G391_116_NOTE.replace("g-391-79", "g-391-116")
    assert owed_deferrals(G391_116, own) == []


def test_the_fix_the_refusal_hands_over_for_a_row_past_the_declared_outcomes_passes():
    look = _status({"g-382-111": "pending"})
    r = _eval(G382_59_NOTE, goal=G382_59, carrier_status=look)
    lines = remedy_lines("g-382-59", r, goal=G382_59, note=G382_59_NOTE, stored=True)
    j = next(n for n, ln in enumerate(lines) if ln.startswith("bash core/scripts/goal-field-append.sh"))
    assert lines[j + 1] == "OUTCOME 2 (corrected): NOT MET - <what is missing>; deferred to <live goal-id>"
    row = lines[j + 1].replace("<what is missing>", "no dev run has published frames").replace(
        "<live goal-id>", "g-382-111")
    fixed = GFA.compose(G382_59_NOTE, row, "closure-fix-1")
    assert _eval(fixed, goal=G382_59, carrier_status=look)["decision"] == "pass"


def test_cli_refuses_the_close_whose_not_met_row_the_table_check_never_read(tmp_path):
    """Through the real script, the call site do_verify runs (rb-8581): rc 3 and the fix."""
    carriers = tmp_path / "carriers.json"
    carriers.write_text(json.dumps({"g-382-111": "pending"}), encoding="utf-8")
    goal = {**G382_59, "outcome_note": G382_59_NOTE}
    rc, doc, err, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (3, "block")
    assert doc["problems"] == [PAST]
    assert "OUTCOME 2 (corrected): NOT MET" in "\n".join(doc["remedy"])
    assert "REFUSED. g-382-59 status was NOT changed" in err
    # Control: the same note with its row deferred to the live carrier passes the same script.
    rc, doc, _, _ = _cli(tmp_path, {**goal, "outcome_note": G382_59_FIXED}, "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (0, "pass")


# ─── the session-scratch advisory () ─────────────────────────────
#
# Measured 2026-09-27: 14 of 39 close reviews flagged evidence that only the
# closer's box could open. The positive cases cite a per-session path with
# nothing a reviewer elsewhere can check; each quiet case is the same paragraph
# with the missing part supplied, so a predicate that never fires fails here.

GATED = "OUTCOME 1: MET — 42 lines written."
LINES = "`TOTAL: 5112 passed, 0 failed`"


def _cite(note, host=""):
    return scratch_citations(note, sessions_dirname="sessions", hostname=host)


def test_a_paragraph_citing_session_scratch_without_its_lines_or_a_host_fires():
    found = _cite(f"{GATED}\n\nThe suite log is kept at {SCRATCH}.")
    assert found == [{"paragraph": 2, "paths": [SCRATCH], "missing": ["excerpt", "host"]}]


def test_the_verdict_line_and_the_host_beside_the_path_quiet_it():
    """The goal's negative control."""
    note = (f"{GATED}\n\nFull suite on hostname box-a: `VERDICT: CLEAN  TOTAL: 5112 passed, "
            f"0 failed` from `bash core/scripts/run-full-suite.sh`, log kept at {SCRATCH}.")
    assert _cite(note) == []


def test_each_leg_fires_alone_and_a_bare_name_is_not_an_excerpt():
    assert [f["missing"] for f in _cite(f"{GATED}\n\n{LINES} (log {SCRATCH}).")] == [["host"]]
    host_only = f"{GATED}\n\nOn hostname box-a the log is {SCRATCH}."
    assert [f["missing"] for f in _cite(host_only)] == [["excerpt"]]
    a_name = f"{GATED}\n\nOn hostname box-a, `run_full_suite_v2` wrote {SCRATCH}."
    assert [f["missing"] for f in _cite(a_name)] == [["excerpt"]]
    # The lines must sit beside the path they back, not in another paragraph.
    apart = f"{GATED}\n\n{LINES} on hostname box-a.\n\nLog: {SCRATCH}."
    assert [(f["paragraph"], f["missing"]) for f in _cite(apart)] == [(3, ["excerpt"])]


def test_this_box_hostname_names_the_host_as_a_whole_word():
    note = f"{GATED}\n\nMeasured on box-q7: {LINES}, log {SCRATCH}."
    assert [f["missing"] for f in _cite(note)] == [["host"]]
    assert _cite(note, host="box-q7") == []
    assert [f["missing"] for f in _cite(note, host="box-q")] == [["host"]]


def test_a_host_flag_in_a_command_names_no_host():
    flag = f"{GATED}\n\nRan `srv --host=127.0.0.1 --port 80`, log {SCRATCH}."
    assert [f["missing"] for f in _cite(flag)] == [["host"]]
    assert _cite(flag + " Measured on host=box-a.") == []  # control: a host label does


def test_a_crlf_note_splits_into_the_same_paragraphs():
    """A note written on Windows, or a CRLF summary on stdin, must not read as
    one paragraph: the lines in paragraph 2 would then excuse the path in 3."""
    apart = f"{GATED}\n\n{LINES} on hostname box-a.\n\nLog: {SCRATCH}."
    lf = _cite(apart)
    assert [(f["paragraph"], f["missing"]) for f in lf] == [(3, ["excerpt"])]
    assert _cite(apart.replace("\n", "\r\n")) == lf


def test_only_a_path_into_a_real_session_dir_fires():
    fires = (SCRATCH, "agents/charlie/sessions/57c55134-e5b5-429c-bfa2-dbd142b9574d/cycle/run.log",
             r"C:\mind\agents\charlie\sessions\57c55134e5b5429cbfa2dbd142b9574d\scratch\run.log",
             # the one session-scratch home (2026-11-09), machine-local the same way
             "agents/charlie/temp/scratch/57c55134-e5b5-429c-bfa2-dbd142b9574d/suite.log",
             r"C:\mind\agents\charlie\temp\scratch\57c55134e5b5429cbfa2dbd142b9574d\run.log")
    for path in fires:
        assert _cite(f"{GATED}\n\nSee {path} for details."), path
    quiet = ("agents/<agent>/sessions/<SID>/scratch/suite.log",   # the convention, described
             "agents/<agent>/temp/scratch/<SID>/suite.log",       # the new one, described
             "agents/charlie/temp/report-g-1-1.md",               # a temp working doc: it syncs
             "agents/charlie/session/handoff.yaml",               # the synced cross-session dir
             "src/app/sessions/handlers/login.ts",                # a product repo
             "agents/charlie/sessions/57c55134e5b5429cbfa2dbd142b9574d/")  # the dir, not evidence
    for path in quiet:
        assert _cite(f"{GATED}\n\nSee {path} for details.") == [], path


def test_the_advisory_text_names_the_paths_what_is_missing_and_the_fix():
    text = advisory_text("g-1-1", _cite(f"{GATED}\n\nThe suite log is kept at {SCRATCH}."), "box-a")
    assert "ADVISORY (g-375-52, never refuses)" in text and SCRATCH in text
    assert "no lines inline beside it" in text and "The note names no host." in text
    assert '"hostname box-a"' in text and "guard-7485" in text
    assert len(text.encode("utf-8")) <= 2048


# ─── the CLI ──────────────────────────────────────────────────────────────

GATE = CORE_SCRIPTS / "closure-evidence-gate.py"


def _cli(tmp_path, goal, *args, stdin="", extra_env=None):
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "knowledge").mkdir(parents=True, exist_ok=True)
    meta.mkdir(exist_ok=True)
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps(goal), encoding="utf-8")
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "testagent",
                "STORAGE_BACKEND": "local", "CLOSURE_EVIDENCE_LEDGER_DIR": str(tmp_path)})
    env.update(extra_env or {})
    proc = subprocess.run([sys.executable, str(GATE), "--goal", goal["id"], "--source", "world",
                           "--goal-json", str(gj), *args],
                          input=stdin, cwd=str(PROJECT_ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1, f"one JSON line expected, got {proc.stdout!r} / {proc.stderr!r}"
    return proc.returncode, json.loads(lines[0]), proc.stderr, world


def test_cli_refuses_a_store_key_that_does_not_exist_and_passes_once_it_does(tmp_path):
    goal = {**GOAL1, "outcome_note": "OUTCOME 1: MET — wrote world/knowledge/n.md (2 KB)."}
    rc, doc, err, world = _cli(tmp_path, goal)
    assert (rc, doc["decision"]) == (3, "block")
    assert "REFUSED. g-1-1 status was NOT changed" in err and "knowledge/n.md" in err
    (world / "knowledge" / "n.md").write_text("x", encoding="utf-8")
    rc, doc, _, _ = _cli(tmp_path, goal)
    assert (rc, doc["decision"]) == (0, "pass")


def test_cli_reads_the_note_that_will_land(tmp_path):
    good = "OUTCOME 1: MET — build 42 green, sha 1a2b3c4d."
    bad = "done, all good"
    # 1. no record note: the summary on stdin is what lands
    rc, doc, _, _ = _cli(tmp_path, GOAL1, "--summary-stdin", stdin=good)
    assert rc == 0 and doc["note_source"].startswith("the close's --summary")
    # 2. a record note stays; the summary is never written, so it is not what is checked
    rc, doc, _, _ = _cli(tmp_path, {**GOAL1, "outcome_note": bad}, "--summary-stdin", stdin=good)
    assert rc == 3 and doc["note_source"].startswith("the record's outcome_note")
    # 3. --outcome-note-file replaces the record's note, so it wins
    f = tmp_path / "note.md"
    f.write_text(good, encoding="utf-8")
    rc, doc, _, _ = _cli(tmp_path, {**GOAL1, "outcome_note": bad}, "--outcome-note-file", str(f))
    assert rc == 0 and doc["note_source"].startswith("--outcome-note-file")


def test_cli_override_passes_and_writes_one_ledger_row(tmp_path):
    rc, doc, _, _ = _cli(tmp_path, {**GOAL1, "outcome_note": "done"}, "--override", "legacy close")
    assert (rc, doc["decision"]) == (0, "override")
    rows = (tmp_path / "closure-evidence-overrides.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["justification"] == "legacy close"


def test_cli_advisory_rides_stderr_and_never_changes_the_verdict(tmp_path):
    """. _cli asserts ONE JSON line on stdout, so an advisory printed
    there fails every case below."""
    rc, doc, err, _ = _cli(tmp_path, {**GOAL1, "outcome_note": f"{GATED}\n\nLog: {SCRATCH}."})
    assert (rc, doc["decision"]) == (0, "pass")
    assert "ADVISORY (g-375-52" in err and SCRATCH in err
    cite = doc["scratch_citations"]
    assert [c["paths"] for c in cite] == [[SCRATCH]] and "excerpt" in cite[0]["missing"]
    # Control: the same close with the lines and the host beside the path is quiet.
    quiet = f"{GATED}\n\nOn hostname box-a: {LINES}, log {SCRATCH}."
    rc, doc, err, _ = _cli(tmp_path, {**GOAL1, "outcome_note": quiet})
    assert (rc, doc["decision"]) == (0, "pass")
    assert "ADVISORY" not in err and "scratch_citations" not in doc
    # A refused close stays refused, and the refusal keeps the first screen.
    rc, doc, err, _ = _cli(tmp_path, {**GOAL1, "outcome_note": f"done\n\nLog: {SCRATCH}."})
    assert (rc, doc["decision"]) == (3, "block")
    assert err.index("REFUSED") < err.index("ADVISORY (g-375-52")


def test_a_fault_in_the_advisory_cannot_cost_the_verdict_and_never_reads_as_quiet(
        tmp_path, monkeypatch, capsys):
    """A raise there would exit 1, which do_verify reads as a gate fault and
    proceeds past, so a refusal would be lost with it (guard-5430). And the JSON
    line must tell a skipped check from a quiet one (guard-2421)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("closure_evidence_gate_cli", GATE)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cited = f"{GATED}\n\nLog: {SCRATCH}."
    found, text, error = cli.scratch_advisory("g-1-1", cited)
    assert found and "ADVISORY (g-375-52" in text and error == ""  # control: healthy

    def boom(*a, **k):
        raise RuntimeError("bad pattern")
    monkeypatch.setattr(cli, "scratch_citations", boom)
    assert cli.scratch_advisory("g-1-1", cited) == (
        [], "closure-evidence-gate: session-scratch advisory skipped (bad pattern)", "bad pattern")
    # Through main(), in-process; the gate-firing ledger is stubbed so no store is written.
    monkeypatch.setattr(cli, "_gate_log", lambda *a, **k: None)
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps({**GOAL1, "outcome_note": cited}), encoding="utf-8")
    assert cli.main(["--goal", "g-1-1", "--goal-json", str(gj)]) == 0
    out = capsys.readouterr()
    doc = json.loads(out.out.strip().splitlines()[-1])
    assert doc["decision"] == "pass" and doc["scratch_advisory_error"] == "bad pattern"
    assert "scratch_citations" not in doc and "advisory skipped (bad pattern)" in out.err


# A legacy-codepage host (Windows without UTF-8 mode). An uncaught codec error
# exits 1, a crash do_verify fails open on, so each test needs its decision on
# the one JSON line, not just an rc.
CP1252 = {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"}


def test_cli_decodes_a_utf8_summary_on_a_legacy_codepage(tmp_path):
    # U+201D is UTF-8 E2 80 9D, and cp1252 has no byte 0x9d.
    note = "OUTCOME 1: MET — the “node” is written, 42 lines."
    rc, doc, _, _ = _cli(tmp_path, GOAL1, "--summary-stdin", stdin=note, extra_env=CP1252)
    assert (rc, doc["decision"]) == (0, "pass")


def test_cli_emits_its_json_line_on_a_legacy_codepage(tmp_path):
    # A missing row's problem quotes its outcome, and cp1252 cannot encode U+2264.
    goal = {"id": "g-1-1", "verification": {"outcomes": [
        "the node is written", "latency ≤ 30s per call"]}}
    rc, doc, err, _ = _cli(tmp_path, goal, "--summary-stdin",
                           stdin="OUTCOME 1: MET — 42 lines written.", extra_env=CP1252)
    assert (rc, doc["decision"]) == (3, "block")
    assert doc["problems"] == ['OUTCOME 2 has no row ("latency ≤ 30s per call")']
    assert "Traceback" not in err


def test_cli_fails_open_when_the_goal_record_is_unavailable(tmp_path):
    env = dict(os.environ, STORAGE_BACKEND="local", MIND_WORLD=str(tmp_path),
               CLOSURE_EVIDENCE_LEDGER_DIR=str(tmp_path))
    proc = subprocess.run([sys.executable, str(GATE), "--goal", "g-1-1", "--goal-json",
                           str(tmp_path / "absent.json"), "--summary-stdin"], input="x",
                          cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "error"
    # do_verify sends stdout to a log, so the fault must also reach stderr (guard-2168).
    assert "g-1-1 closure evidence NOT checked, fail-open" in proc.stderr


@pytest.mark.parametrize("flag", ["--summary-file", "--outcome-note-file"])
def test_cli_refuses_a_named_note_file_it_cannot_read_and_judges_it_once_written(tmp_path, flag):
    """: a missing note file read as a gate fault, so the table check was skipped, logged fail_open."""
    note = tmp_path / "narrative.md"
    rc, doc, err, _ = _cli(tmp_path, GOAL1, flag, str(note))
    assert (rc, doc["decision"]) == (3, "block"), doc
    assert doc["unreadable_note"] == str(note) and str(note) in doc["problems"][0]
    assert "REFUSED. g-1-1 status was NOT changed" in err and f"write {note} first" in err
    # Control: the same path, written, is read and judged.
    note.write_text("OUTCOME 1: MET — 42 lines written.", encoding="utf-8")
    rc, doc, _, _ = _cli(tmp_path, GOAL1, flag, str(note))
    assert (rc, doc["decision"]) == (0, "pass"), doc


def test_the_pre_pass_refuses_a_missing_note_file_and_an_override_lifts_it(tmp_path):
    """The pre-pass runs before the domain suite, so this is where a wrong path must stop a close."""
    gone = str(tmp_path / "gone.md")
    rc, doc, _, _ = _cli(tmp_path, GOAL1, "--pre-pass", "--outcome-note-file", gone)
    assert (rc, doc["decision"]) == (3, "block"), doc
    rc, doc, _, _ = _cli(tmp_path, GOAL1, "--summary-file", gone, "--override", "the file is elsewhere")
    assert (rc, doc["decision"]) == (0, "override"), doc


def test_a_gate_that_cannot_run_exits_1_never_the_refusal_code(tmp_path):
    """guard-5430: tests and Bodies stage scripts without their siblings. A staged
    gate cannot import, and that crash must not read as a refusal of every close."""
    rc, doc, _, _ = _cli(tmp_path, GOAL1, "--summary-stdin", stdin="done")
    assert (rc, doc["decision"]) == (3, "block")  # control: the same note, a working gate
    staged = tmp_path / "staged" / "core" / "scripts"
    staged.mkdir(parents=True)
    shutil.copy2(GATE, staged / GATE.name)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([sys.executable, str(staged / GATE.name), "--goal", "g-1-1",
                           "--goal-json", str(tmp_path / "goal.json"), "--summary-stdin"],
                          input="done", cwd=str(tmp_path), env=dict(env, STORAGE_BACKEND="local"),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 1 and "ModuleNotFoundError" in proc.stderr, proc.stderr


def test_a_store_the_gate_cannot_open_is_unknown_not_absent(tmp_path):
    """guard-2168: an instrument failure must not read as a true negative. The
    control is the first CLI test: the same note refuses when the store opens."""
    goal = {**GOAL1, "outcome_note": "OUTCOME 1: MET — wrote world/knowledge/n.md (2 KB)."}
    rc, doc, _, _ = _cli(tmp_path, goal, extra_env={"STORAGE_BACKEND": "no-such-backend"})
    assert (rc, doc["decision"]) == (0, "pass")
    assert doc["warnings"] == ["OUTCOME 1: world/knowledge/n.md: store unreadable and not on this box"]


def test_cli_hands_a_worker_body_the_release_and_no_carrier_filing(tmp_path):
    """BODY_ROLE=worker (the role the close writer stamps completed_by_role from) selects
    worker_release_lines, through the real script; the same close without it keeps the filing."""
    goal = {**G4, "outcome_note": ROWS_1_2 + "OUTCOME 3: NOT MET - x; deferred to g-9-6\n"
                                             "OUTCOME 4: NOT MET - y; deferred to g-9-30"}
    carriers = tmp_path / "carriers.json"
    carriers.write_text(json.dumps(STATUS), encoding="utf-8")
    rc, doc, err, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers),
                           extra_env={"BODY_ROLE": "worker"})
    assert (rc, doc["decision"]) == (3, "block")
    assert doc["remedy"][1] == RELEASE_G922
    assert not any("aspirations-add-goal.sh" in ln for ln in doc["remedy"])
    assert err.index("REFUSED") < err.index(RELEASE_G922)
    rc, doc, _, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers))  # control: not a worker
    assert rc == 3 and "bash core/scripts/aspirations-add-goal.sh --source world asp-9 <<'GOAL'" in doc["remedy"]
    assert not any("--status released" in ln for ln in doc["remedy"])


def test_cli_checks_each_carrier_and_hands_over_the_fix(tmp_path):
    """, through the real script with the --carriers-json seam."""
    goal = {**G4, "outcome_note": ROWS_1_2 + "OUTCOME 3: NOT MET - x; deferred to g-9-6\n"
                                             "OUTCOME 4: NOT MET - y; deferred to g-9-30"}
    carriers = tmp_path / "carriers.json"
    carriers.write_text(json.dumps(STATUS), encoding="utf-8")
    rc, doc, err, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (3, "block")
    assert "g-9-6 (completed)" in doc["problems"][0]
    assert "bash core/scripts/aspirations-add-goal.sh --source world asp-9 <<'GOAL'" in doc["remedy"]
    assert ("bash core/scripts/goal-field-append.sh --source world g-9-22 outcome_note "
            "closure-fix-1 --value-stdin <<'ROWS'") in doc["remedy"]
    assert "\nROWS\n" in err and err.index("REFUSED") < err.index("aspirations-add-goal.sh")
    # Control: with the carrier live, the same close passes and carries no remedy.
    carriers.write_text(json.dumps({**STATUS, "g-9-6": "pending"}), encoding="utf-8")
    rc, doc, _, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (0, "pass") and "remedy" not in doc
    # A carrier the lookup cannot answer is a warning, never a refusal.
    carriers.write_text(json.dumps({"g-9-30": "pending"}), encoding="utf-8")
    rc, doc, _, _ = _cli(tmp_path, goal, "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (0, "pass")
    assert doc["warnings"] == ["OUTCOME 3: carrier lookup failed, so its liveness is unchecked: "
                               "g-9-6 (g-9-6 is not in --carriers-json)"]


def test_cli_store_lookup_counts_a_live_match_in_either_queue(monkeypatch):
    """aspirations-query is union-only, so one id can come back twice. No store is
    read: _run_json is replaced, and a --goal-json run builds no lookup at all."""
    cli = _load_script("closure-evidence-gate.py")
    answers = {"g-9-6": [{"status": "completed"}, {"status": "pending"}], "g-9-7": [],
               "g-9-8": None}
    monkeypatch.setattr(cli, "_run_json", lambda script, *a: answers[a[2]])
    look = cli.carrier_lookup(None, None)
    assert (look("g-9-6"), look("g-9-7")) == ("pending", None)
    with pytest.raises(LookupError):
        look("g-9-8")  # the query failed: unknown, which the check turns into a warning
    assert cli.carrier_lookup(None, "goal.json") is None


def test_cli_goal_lookup_skips_the_superseded_stub_of_a_rehomed_goal(monkeypatch):
    """Grooming re-homes a goal and leaves a superseded stub under the aspiration its
    id names, so the id query returns two rows, and the source-exact read that settles
    a world-plus-agent match would hand back that stub: a note with no OUTCOME rows
    (g-115-12134). No store is read: _run_json is replaced."""
    cli = _load_script("closure-evidence-gate.py")
    stub = {"id": "g-9-6", "asp_id": "asp-9", "status": "superseded", "outcome_note": "stub"}
    live = {"id": "g-9-6", "asp_id": "asp-30", "status": "pending", "outcome_note": "live"}
    twin = {**live, "asp_id": "asp-31"}

    def lookup(recs, read_goals):
        return lambda script, *a: recs if script == "aspirations-query.sh" else {"goals": read_goals}

    for recs in ([stub, live], [live, stub]):
        monkeypatch.setattr(cli, "_run_json", lookup(recs, [stub]))
        assert cli.load_goal("g-9-6", "world")["asp_id"] == "asp-30"
    # controls: two live rows still go to the source-exact read; a lone row is returned as is
    monkeypatch.setattr(cli, "_run_json", lookup([live, twin], [{**live, "asp_id": "asp-9"}]))
    assert cli.load_goal("g-9-6", "world")["asp_id"] == "asp-9"
    monkeypatch.setattr(cli, "_run_json", lookup([stub], []))
    assert cli.load_goal("g-9-6", "world")["asp_id"] == "asp-9"


# ─── the wiring: one place, both roles (guard-5132) ──────────────────────

def test_iteration_close_runs_the_gate_before_the_status_write_for_every_role():
    src = (CORE_SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    start = src.index("do_verify() {")
    gate = src.index("closure-evidence-gate.py", start)
    write = src.index('update_cmd=("bash" "$SCRIPT_DIR/aspirations-update-goal.sh"', start)
    assert start < gate < write, "the gate must run inside do_verify, before the status write"
    block = src[src.rindex("\n    if ", start, gate):gate]
    assert "BODY_ROLE" not in block, "the worker and the reducer must both pass through it"
    assert "if [[ $_ceg_rc -eq 3 ]]; then" in src, "refuse on the dedicated code only (guard-5430)"
    assert "--override-closure-evidence)" in src
    assert '--override-closure-evidence "$OVERRIDE_CLOSURE_EVIDENCE"\n' in src, "the printed retry repeats it"
    # stdout goes to the log; stderr must reach the closer, because the 
    # advisory rides it.
    call = src[gate:src.index("|| _ceg_rc=$?", gate)]
    assert ">>" in call and "2>" not in call and "&>" not in call, call


# ─── a note that says the goal is still open () ────────────────
#
# zc-02 skipped, then zc-01 completed, the owner's goal  on a note whose
# sixth row said "the goal  itself remains open". The table check passed
# the completed close (row 1 MET with a digit in it, row 2 deferred to a live goal,
# rows 3 to 6 past the goal's two outcomes), and no check read the skipped one.

G38321 = {"id": "g-383-21", "verification": {"outcomes": [
    "the v2 card is live on DEV with a dated effective_from", "settlement reconciles"]}}
VOID_NOTE = (  # the incident note's shape, abridged
    "OUTCOME 1: MET \u2014 claimed g-383-21 via Phase 2 claim; read asp-383 into session "
    "scratch.\n\nOUTCOME 2: NOT MET \u2014 Phase 3 had not begun at this pass boundary; "
    "deferred to successor g-374-2136 (residual-work carrier).\n\nOUTCOME 6: NOT MET \u2014 "
    "the goal g-383-21 itself remains open (status=in-progress) and the claim was released "
    "by design of the loop.\n\nAuto-signed: alpha worker Body 889bf1b4, hostname zc-02.")


def test_open_claims_reads_the_incident_note_whatever_the_table_check_says():
    assert [h["match"] for h in open_claims(VOID_NOTE, "g-383-21")] == [
        "the goal g-383-21 itself remains open"]
    # The table check let this note through when it read only the declared outcomes. Since
    #  it refuses row 6 too: a NOT MET row past the table needs its deferral.
    r = _eval(VOID_NOTE, goal=G38321, carrier_status=lambda gid: "pending")
    assert r["decision"] == "block" and [p.split(":")[0] for p in r["problems"]] == [
        "OUTCOME 6 (NOT MET, matches none of the 2 declared outcome(s))"]
    # The two checks stay independent: with row 6 deferred to a live goal the table check
    # passes the same words, and only this check reads them (a skipped close, or a note
    # with no row at all, never reaches the table check).
    deferred = VOID_NOTE.replace("by design of the loop.", "by design of the loop; deferred to g-374-2136.")
    assert _eval(deferred, goal=G38321, carrier_status=lambda gid: "pending")["decision"] == "pass"
    assert [h["match"] for h in open_claims(deferred, "g-383-21")] == [
        "the goal g-383-21 itself remains open"]


@pytest.mark.parametrize("said", ["This goal remains open until the PROD leg lands.",
                                  "The goal has not begun: Phase 3 never ran.",
                                  "g-383-21 is still in progress on the reducer.",
                                  "g-383-21's own execution remains open."])
def test_each_form_of_the_claim_is_read(said):
    assert open_claims(said, "g-383-21"), said


@pytest.mark.parametrize("note", [
    "Done. The follow-up g-383-20 remains open for the PROD leg.",              # another goal
    "g-383-210 remains open; deferred to g-383-210.",                           # a longer id
    "g-383-21-b is still in progress.",                                         # a lettered child
    'zc-02 wrote "the goal g-383-21 itself remains open", which was wrong.',    # a quote
    "OUTCOME 2: NOT MET - the goal remains open; deferred to g-1-2\n\n"
    "OUTCOME 2 (corrected): MET - landed at 12:00:01Z, sha 1a2b3c4d",           # superseded row
])
def test_open_claims_ignores_other_goals_quotes_and_superseded_rows(note):
    assert open_claims(note, "g-383-21") == []


def test_open_claims_reads_a_row_that_stands_inside_a_superseded_rows_line():
    """parse_rows keeps the second row standing, so its words are read ()."""
    note = ("OUTCOME 1: MET — 4 files. OUTCOME 2: MET — 5 files, but this goal remains open.\n\n"
            "OUTCOME 1 (corrected): MET — 6 files.")
    assert [(r["n"], r["corrected"]) for r in parse_rows(note)["rows"]] == [(2, False), (1, True)]
    assert [h["match"] for h in open_claims(note, "g-1-1")] == ["this goal remains open"]


def test_a_release_summary_is_history_but_the_same_words_elsewhere_are_not():
    said = "Released after one unit; the goal stays open: outcome 2 is not met."
    rows = "OUTCOME 1: MET \u2014 sha 1a2b3c4d green."
    released = GFA.compose("", said, "released-0123456789ab")  # what _verify_released appends
    assert open_claims(GFA.compose(released, rows, "closure-1"), "g-1-1") == []
    other = GFA.compose(GFA.compose("", said, "note-1"), rows, "closure-1")  # not a release
    assert [h["match"] for h in open_claims(other, "g-1-1")] == ["the goal stays open"]


def test_cli_refuses_a_skipped_close_whose_note_says_the_goal_is_open(tmp_path):
    goal = {**G38321, "outcome_note": VOID_NOTE}
    rc, doc, err, _ = _cli(tmp_path, goal, "--status", "skipped")
    assert (rc, doc["decision"], doc["status"]) == (3, "block", "skipped")
    assert "recorded as skipped" in err and "the goal g-383-21 itself remains open" in err
    assert "aspirations-release.sh" in err and "--status released" in err
    assert "--outcome-note-file" in err  # the record's note: the way to replace it
    # control: a stated reason and no claim that the goal is open; a skip owes no table
    goal = {**G38321, "outcome_note": "Superseded by g-383-25: its change carries this card."}
    rc, doc, _, _ = _cli(tmp_path, goal, "--status", "skipped")
    assert (rc, doc["decision"]) == (0, "pass")


def test_cli_refuses_the_completed_close_the_table_check_let_through(tmp_path):
    carriers = tmp_path / "carriers.json"
    carriers.write_text(json.dumps({"g-374-2136": "pending"}), encoding="utf-8")
    rc, doc, err, _ = _cli(tmp_path, {**G38321, "outcome_note": VOID_NOTE},
                           "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (3, "block") and "recorded as completed" in err
    assert doc["open_claims"][0]["match"] == "the goal g-383-21 itself remains open"
    # control: the same note without row 6 passes, so row 6 is what refused it
    head = VOID_NOTE.split("\n\nOUTCOME 6")[0]
    rc, doc, _, _ = _cli(tmp_path, {**G38321, "outcome_note": head},
                         "--carriers-json", str(carriers))
    assert (rc, doc["decision"]) == (0, "pass")


def test_cli_override_lets_an_open_claim_through_and_logs_it(tmp_path):
    rc, doc, _, _ = _cli(tmp_path, {**G38321, "outcome_note": VOID_NOTE}, "--status", "skipped",
                         "--override", "the row quotes the peer note it retracts")
    assert (rc, doc["decision"]) == (0, "override")
    rows = (tmp_path / "closure-evidence-overrides.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["goal_id"] == "g-383-21"



# ─── : the note-internal-consistency ADVISORY ──────────────────
#
# The audit () measured an `internal` contradiction kind: a closing note
# that says the outcome is NOT MET / NOT DONE / NOT PROVEN somewhere while a row is
# headed MET. Over its 817 rows the negation-cue check catches 19.7% of contradicted
# rows but fires on 23.2% of supported ones, so it is an ADVISORY (a warning), never a
# refusal. These two tests pin that: it warns on the contradicted shape and stays quiet
# on the supported shape, and the decision is never block because of it.

G18046 = {"id": "g-378-18046", "verification": {"outcomes": [
    "A measured value for outcome one", "A measured value for outcome two"]}}


def test_neg_cue_advisory_warns_on_an_internal_contradiction_and_never_blocks():
    # The contradicted shape (#1): a row headed MET while the note says
    # "NOT DONE" / "NOT PROVEN" elsewhere. The advisory must WARN, and the decision
    # must still be pass (the advisory never refuses).
    note = ("OUTCOME 1: MET — measured at core/scripts/gates/closure_evidence.py:700, "
            "2026-12-12T00:00:00Z -> 2026-12-12T00:01:00Z.\n\n"
            "OUTCOME 2: MET — 3 rows, 12 tests, path core/scripts/tests/x.py.\n\n"
            "Residual: outcome 2 remains NOT DONE until the next firing; the claim is "
            "NOT PROVEN end to end.")
    r = _eval(note, goal=G18046)
    assert r["decision"] == "pass", r["problems"]  # advisory never blocks
    neg = [w for w in r["warnings"] if "also says" in w and "NOT" in w]
    assert neg, r["warnings"]  # the advisory fired
    assert any("rb-13318" in w for w in neg)  # names the clause-splitting discipline


def test_neg_cue_advisory_is_silent_on_a_clean_supported_note():
    # The control: the same goal, a note with no negation cue anywhere. No advisory.
    note = ("OUTCOME 1: MET — measured at core/scripts/gates/closure_evidence.py:700, "
            "2026-12-12T00:00:00Z -> 2026-12-12T00:01:00Z.\n\n"
            "OUTCOME 2: MET — 3 rows, 12 tests, path core/scripts/tests/x.py.")
    r = _eval(note, goal=G18046)
    assert r["decision"] == "pass"
    neg = [w for w in r["warnings"] if "also says" in w and "NOT" in w]
    assert not neg, r["warnings"]  # no advisory on a clean note


# ─── quoted values must occur in the files the row cites () ──────

def _quoted_fixture(tmp_path, body):
    (tmp_path / "core").mkdir(exist_ok=True)
    (tmp_path / "core" / "lane.log").write_text(body, encoding="utf-8")
    roots = {"project": tmp_path, "world": tmp_path / "w", "meta": tmp_path / "m", "agents": tmp_path / "a"}
    goal = {"id": "g-382-168", "verification": {"outcomes": ["The lane closed and the saved version was read"]}}
    return roots, goal


def _quoted_note(times):
    return ("OUTCOME 1: MET - lane closed at %s, saved read at %s, two Feed opens. "
            "Source: core/lane.log\n" % times)


def test_met_row_quoting_times_in_no_cited_file_warns_for_each_wrong_time(tmp_path):
    roots, goal = _quoted_fixture(tmp_path, "cleanup ended 16:01:01\nsaved read 16:00:54\nopen 15:53:43\n")
    wrong = evaluate(goal, _quoted_note(("16:01:00", "16:01:49")), roots=roots)
    assert wrong["decision"] == "pass"  # a warning, never a refusal
    hits = [w for w in wrong["warnings"] if "occurs in none of the" in w]
    assert any("16:01:00" in w for w in hits) and any("16:01:49" in w for w in hits)
    # control, same fixture: the right times raise nothing
    right = evaluate(goal, _quoted_note(("16:01:01", "16:00:54")), roots=roots)
    assert [w for w in right["warnings"] if "occurs in none of the" in w] == []


def test_quoted_byte_count_and_sha_prefix_are_checked_and_commas_ignored(tmp_path):
    roots, goal = _quoted_fixture(tmp_path, "size 12345 bytes\nsha 9bd1f3a0c2\n")
    ok = evaluate(goal, "OUTCOME 1: MET - 12,345 bytes, sha 9bd1f3a. Source: core/lane.log\n", roots=roots)
    assert [w for w in ok["warnings"] if "occurs in none of the" in w] == []
    # the cited file writes the count with a thousands comma: the same count still matches
    roots2, goal2 = _quoted_fixture(tmp_path, "size 12,345 bytes\n")
    ok2 = evaluate(goal2, "OUTCOME 1: MET - 12345 bytes. Source: core/lane.log\n", roots=roots2)
    assert [w for w in ok2["warnings"] if "occurs in none of the" in w] == []
    bad = evaluate(goal, "OUTCOME 1: MET - 54,321 bytes, sha aa11bb2. Source: core/lane.log\n", roots=roots)
    msgs = " ".join(bad["warnings"])
    assert "byte count 54321" in msgs and "sha prefix aa11bb2" in msgs


def test_no_readable_cited_file_says_nothing_about_quoted_values(tmp_path):
    roots, goal = _quoted_fixture(tmp_path, "x\n")
    res = evaluate(goal, "OUTCOME 1: MET - closed at 16:01:00. Source: command output of the driver\n", roots=roots)
    assert [w for w in res["warnings"] if "quotes" in w] == []
