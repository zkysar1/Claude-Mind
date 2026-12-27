"""displaced-id-audit: nested goals, the missing surfaces, and per-file sites.

g-115-11630. The audit's collect() read `displaced_from` on TOP-LEVEL JSONL
records only, so in aspirations.jsonl -- where the top-level records are
aspirations and the goals sit nested in `goals[]` -- a goal's displacement was
invisible, in the world queue and in every agent queue. And surfaces() missed
world/scripts and agents/*/experience, where stale citations of a displaced id
also sit (ZDS counted 10 and 20 there).

g-115-11662 (merged in, same file). surfaces() cited each site by BASENAME and
set()-deduped, so two same-named files (80 SKILL.md files measured on ZDS)
collapsed into ONE where entry and the where-list under-reported the citations
total.

THE LOAD-BEARING INVARIANT (verification outcome 3): on a run, the sum of the
parsed per-entry counts in `where` must equal `citations` for the id. It holds
only while a where entry is distinct per FILE -- a basename dedup breaks it.
The tests below pin it hermetically (a live run is the same assertion at fleet
scale, re-verified at close).

g-115-8934. The audit now emits the CLONE vs TRUE-DISPLACEMENT split itself:
each --json event carries a machine-readable clone_check + reason derived
from displaced_from + created (never text similarity), and the text summary
splits UNRELATED / NEAR-TWIN by that determination. The both-conditions
rule is pinned below, including the goal's counterexample (displaced_from
absent but created stamps differ => true_displacement).
"""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))  # core/scripts


def _load():
    spec = importlib.util.spec_from_file_location(
        "dia_under_test", str(SCRIPT_DIR / "displaced-id-audit.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _pairs(pairs):
    return {(p["old"], p["new"]) for p in pairs}


def _where_counts(where):
    """Parse the (n) suffix of each where entry, the same way a reader would."""
    return [int(re.match(r".*\((\d+)\)$", e).group(1)) for e in where]


# ----  item 1: nested goals[] + the agent queues -----------------

def test_nested_goal_displacement_is_reported(tmp_path):
    """A goal nested in goals[] inside a world aspiration is an event now.

    Also pins the REGRESSION half: a top-level displaced record in the same
    store is still reported (the fix must not narrow the old scan).
    """
    mod = _load()
    world, meta, agents = tmp_path / "world", tmp_path / "meta", tmp_path / "agents"
    world.mkdir()
    meta.mkdir()
    _write(world / "aspirations.jsonl",
           # top-level displaced record (pre-existing behaviour)
           json.dumps({"id": "rb-9", "title": "top-level moved record",
                       "displaced_from": "rb-9-old"}) + "\n"
           # the aspiration nests its goals
           + json.dumps({"id": "asp-1", "title": "an aspiration",
                         "goals": [
                             {"id": "g-1-01", "title": "a plain nested goal"},
                             {"id": "g-1-02", "title": "the moved nested goal",
                              "displaced_from": "g-1-02-old"}]}) + "\n")
    pairs, occ, _meta, stats = mod.collect(world, meta, agents)
    got = _pairs(pairs)
    assert ("rb-9-old", "rb-9") in got            # top-level: unchanged
    assert ("g-1-02-old", "g-1-02") in got        # nested: the defect fix
    assert "g-1-02" in occ                        # the nested goal's id is
    assert "g-1-01" in occ                        # part of the occupancy map
    # 2 top-level rows + 2 nested goals = 4 records walked
    assert stats["records"] == 4


def test_agent_queue_nested_goal_is_reported(tmp_path):
    """Every agent queue is scanned; a nested goal there is an event too."""
    mod = _load()
    world, meta, agents = tmp_path / "world", tmp_path / "meta", tmp_path / "agents"
    world.mkdir()
    meta.mkdir()
    _write(agents / "alpha" / "aspirations.jsonl",
           json.dumps({"id": "asp-9", "title": "agent aspiration",
                       "goals": [
                           {"id": "g-9-02", "title": "moved in the agent queue",
                            "displaced_from": "g-9-02-old"}]}) + "\n")
    # a non-queue agent jsonl must NOT be pulled in (only aspirations.jsonl
    # under the agents root can hold a reid-merged record; )
    _write(agents / "alpha" / "experience.jsonl",
           json.dumps({"id": "g-9-99", "displaced_from": "g-9-99-old"}) + "\n")
    pairs, _, _meta, _ = mod.collect(world, meta, agents)
    got = _pairs(pairs)
    assert ("g-9-02-old", "g-9-02") in got
    assert ("g-9-99-old", "g-9-99") not in got    # non-queue agent file excluded


# ----  item 2: the missing surfaces ------------------------------

def test_surfaces_cover_world_scripts_and_agent_experience(tmp_path):
    mod = _load()
    world, repo, agents = tmp_path / "world", tmp_path / "repo", tmp_path / "agents"
    world.mkdir()
    repo.mkdir()
    _write(world / "scripts" / "probe.py", "pass  # world/scripts probe\n")
    _write(agents / "alpha" / "experience" / "exp-g-1-01-20261008.md",
           "an experience trace\n")
    by_label = {}
    for label, p, _rel in mod.surfaces(world, repo, agents):
        by_label.setdefault(label, []).append(p)
    assert [p.name for p in by_label["world-scripts"]] == ["probe.py"]
    assert [p.name for p in by_label["experience:alpha"]
            ] == ["exp-g-1-01-20261008.md"]


# ---- : per-file sites + the sum invariant ------------------------

def _full_run(tmp_path, monkeypatch, capsys, mod=None):
    """Run main() --json over a hermetic world; return the parsed json doc.

    One displacement: g-7 -> g-8. The old id g-7 is DANGLING (no record at the
    old id), the class whose stale citations the audit reports. The moved
    record's own displaced_from field is itself a citation of g-7 sitting in the
    guardrails store, so the citation total includes that self-site.
    """
    mod = mod or _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "g-8", "rule": "the moved rule text here",
                       "displaced_from": "g-7"}) + "\n")
    # two SAME-NAMED files in different directories cite the old id the SAME
    # number of times (2 + 2): the regression case. With a basename-keyed
    # where entry, both files produce the identical string "tree:node.md(2)"
    # and the set() dedup collapses them into ONE entry.
    _write(world / "knowledge" / "aa" / "node.md",
           "cite g-7 once and g-7 again; guard-321 is the control\n")
    _write(world / "knowledge" / "bb" / "node.md",
           "cite g-7 and g-7 here\n")
    # a world/scripts site and an experience site, to exercise the new surfaces
    _write(world / "scripts" / "probe.py", "ref g-7 in code\n")
    _write(agents / "alpha" / "experience" / "exp.md", "g-7 in the trace\n")
    monkeypatch.setattr(mod, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    return json.loads(capsys.readouterr().out)


def test_same_named_files_produce_two_where_entries(tmp_path, monkeypatch,
                                                    capsys):
    """Outcome 2: two same-named files citing the old id produce two where
    entries, not one collapsed basename entry."""
    doc = _full_run(tmp_path, monkeypatch, capsys)
    ev = [e for e in doc["events"] if e["old"] == "g-7"]
    assert len(ev) == 1
    where = ev[0]["where"]
    # two DISTINCT entries for the two aa/bb node.md files (the pre-fix code
    # emitted a single "tree:node.md(N)" for both)
    assert "tree:aa/node.md(2)" in where
    assert "tree:bb/node.md(2)" in where
    assert len([w for w in where if "node.md(" in w]) == 2


def test_where_entry_counts_sum_to_citations(tmp_path, monkeypatch, capsys):
    """Outcome 3 (hermetic twin of the live-run check): for every event, the
    sum of the parsed per-entry counts equals the citations total."""
    doc = _full_run(tmp_path, monkeypatch, capsys)
    assert doc["control_hits"] >= 1   # the positive control fired; the regex is
    for ev in doc["events"]:          # not broken (guard-2298: an unverified
        assert ev["citations"] > 0    # zero would make every row meaningless)
        assert sum(_where_counts(ev["where"])) == ev["citations"], (
            f"where entries no longer sum to citations for {ev['old']}: "
            f"{ev['where']} != {ev['citations']}")
    # the two NEW surfaces actually landed citations on the g-7 event
    ev = [e for e in doc["events"] if e["old"] == "g-7"][0]
    assert "world-scripts:probe.py(1)" in ev["where"]
    assert "experience:alpha:exp.md(1)" in ev["where"]
    # 2 (aa) + 2 (bb) + 1 (scripts) + 1 (experience) + 1 (store self-site)
    assert ev["citations"] == 7


# ---- : the clone vs true-displacement determination --------------

def _determine_case(mod, old_df, old_created, new_created, old_id="g-1"):
    """One event plus its old-id occupant, straight through _determine
    (g-115-8934)."""
    r = {"old": old_id, "new": "g-2", "new_created": new_created}
    occ_meta = {old_id: {"df": old_df, "created": old_created}}
    return mod._determine(r, occ_meta)


def test_both_conditions_met_is_clone_candidate():
    """A (record at old id never moved) + B (created stamps equal) =>
    clone_candidate. The marker is CANDIDATE-ONLY: the row is never
    suppressed on its strength (measured 0/6 precision on live UNRELATED)."""
    mod = _load()
    check, reason = _determine_case(mod, None, "2026-01-01T00:00:00",
                                    "2026-01-01T00:00:00")
    assert check == "clone_candidate"
    assert "CANDIDATE ONLY" in reason


def test_none_df_but_differing_stamps_is_true_displacement():
    """THE GOAL'S COUNTEREXAMPLE (outcome 3): displaced_from absent so
    condition A holds, but the created stamps differ so condition B fails.
    Both conditions are REQUIRED -- this is a true displacement, not a
    clone (the guard-343 -> guard-388 shape)."""
    mod = _load()
    check, _ = _determine_case(mod, None, "2026-01-01T00:00:00",
                               "2026-01-05T09:00:00")
    assert check == "true_displacement"


def test_old_occupant_with_displaced_from_is_true_displacement():
    """Condition A fails outright: the record at the old id is itself a
    successor (carries displaced_from), regardless of the stamps."""
    mod = _load()
    check, _ = _determine_case(mod, "g-0", "2026-01-01T00:00:00",
                               "2026-01-01T00:00:00")
    assert check == "true_displacement"


def test_unreadable_stamp_cannot_satisfy_both_conditions():
    """Either stamp missing => the both-conditions rule cannot be met;
    the event reports true_displacement, never clone_candidate."""
    mod = _load()
    assert _determine_case(mod, None, "2026-01-01T00:00:00", None)[0] \
        == "true_displacement"
    assert _determine_case(mod, None, None, "2026-01-01T00:00:00")[0] \
        == "true_displacement"


def test_dangling_old_id_is_undetermined():
    """No text-bearing record at the old id => condition A is unreadable;
    the determination is undetermined, not guessed."""
    mod = _load()
    check, reason = mod._determine(
        {"old": "g-9", "new": "g-10", "new_created": "2026-01-01"}, {})
    assert check == "undetermined"
    assert "unreadable" in reason


def _determination_world(tmp_path, monkeypatch):
    """Hermetic world with two UNRELATED displacements, one per branch of the
    rule (g-115-8934). g-2 moved off g-1 (occupant never moved, SAME created
    stamp => clone_candidate). g-4 moved off g-3 (occupant never moved,
    DIFFERENT created stamp => true_displacement). Token-disjoint snippets
    keep both events in the UNRELATED class so the text summary split is
    exercised."""
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "g-2", "rule": "zebra migration note",
                       "displaced_from": "g-1",
                       "created": "2026-01-01T00:00:00"}) + "\n"
           + json.dumps({"id": "g-1", "rule": "quiet harbor rule",
                         "created": "2026-01-01T00:00:00"}) + "\n"
           + json.dumps({"id": "g-4", "rule": "vortex ledger entry",
                         "displaced_from": "g-3",
                         "created": "2026-01-02T00:00:00"}) + "\n"
           + json.dumps({"id": "g-3", "rule": "amber lantern code",
                         "created": "2026-01-09T00:00:00"}) + "\n")
    # the positive control must fire or every zero below is meaningless
    _write(world / "knowledge" / "node.md",
           "guard-321 is the control\n")
    monkeypatch.setattr(mod, "_roots", lambda: (world, meta, repo, agents))
    return mod


def test_json_events_carry_machine_readable_determination(tmp_path, monkeypatch,
                                                          capsys):
    """Outcome 1: every --json event carries clone_check +
    clone_check_reason + new_created, derived from displaced_from + created."""
    mod = _determination_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    assert doc["control_hits"] >= 1
    ev = {e["old"]: e for e in doc["events"]}
    assert ev["g-1"]["clone_check"] == "clone_candidate"
    assert ev["g-3"]["clone_check"] == "true_displacement"
    for e in ev.values():
        assert isinstance(e["clone_check_reason"], str)
        assert e["clone_check_reason"]
        assert e["new_created"]
    # neither branch may be suppressed: both rows report their citations
    assert ev["g-1"]["cls"] == "UNRELATED"
    assert ev["g-3"]["cls"] == "UNRELATED"


def test_text_summary_splits_by_determination(tmp_path, monkeypatch, capsys):
    """Outcome 2: the text summary splits the work-list classes by the
    determination (and flags the candidates as candidates, not exemptions)."""
    mod = _determination_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py"])
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0
    line = next(l for l in out.splitlines()
                if "by determination" in l and "UNRELATED" in l)
    assert "1 clone_candidate" in line
    assert "1 true_displacement" in line
    assert "clone CANDIDATES" in out    # the precision caveat rendered


# ---- : the JSON emits the per-class citation sums ------------------

def test_json_citation_sums_reconcile(tmp_path, monkeypatch, capsys):
    """OUTCOME 1: --json carries citations_by_cls (every class that has an
    event) and citations_total; each class sum equals the hand-sum of its
    events' `citations`, and the class sums reconcile to citations_total.

    One event PER CLASS so all three sums are exercised:
      g-a -> g-b: occupant token-disjoint from moved  => UNRELATED (cited 1)
      g-c -> g-d: occupant token-overlaps moved       => NEAR-TWIN (cited 1)
      g-e -> g-f: no record at the old id             => DANGLING  (cited 1)
    """
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    agents.mkdir()
    _write(world / "guardrails.jsonl",
           # UNRELATED: moved snippet vs occupant share no 4+ tokens
           json.dumps({"id": "g-a", "rule": "the old apple rule",
                       "created": "2026-01-01T00:00:00"}) + "\n"
           + json.dumps({"id": "g-b", "rule": "moved zebra migration note",
                         "displaced_from": "g-a",
                         "created": "2026-01-02T00:00:00"}) + "\n"
           # NEAR-TWIN: high token overlap between occupant and moved
           + json.dumps({"id": "g-c", "rule": "quiet harbor rule ledger",
                         "created": "2026-01-01T00:00:00"}) + "\n"
           + json.dumps({"id": "g-d", "rule": "quiet harbor rule ledger entry",
                         "displaced_from": "g-c",
                         "created": "2026-01-02T00:00:00"}) + "\n"
           # DANGLING: g-e has no text-bearing record at all
           + json.dumps({"id": "g-f", "rule": "the moved vortex ledger entry",
                         "displaced_from": "g-e",
                         "created": "2026-01-02T00:00:00"}) + "\n")
    # the positive control must fire, or every zero is meaningless (guard-2298)
    _write(world / "knowledge" / "node.md",
           "guard-321 is the control; g-a and g-c and g-e are cited here\n")
    monkeypatch.setattr(mod, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    assert doc["control_hits"] >= 1
    by_cls = doc["citations_by_cls"]
    total = doc["citations_total"]
    # The per-class counts include the SELF-SITES the audit has always
    # counted (guardrails.jsonl is a scanned surface): each old id's own
    # record line cites its id, and each moved record's displaced_from field
    # cites the old id (the same self-site _full_run documents for g-7).
    #   UNRELATED g-a: node.md(1) + g-b.displaced_from(1) + g-a's own id(1)
    #   NEAR-TWIN  g-c: node.md(1) + g-d.displaced_from(1) + g-c's own id(1)
    #   DANGLING   g-e: node.md(1) + g-f.displaced_from(1) -- no record at
    #                   g-e, so no self-id site
    # EVICTED () is a class too: this world lists no evicted id, so 0.
    assert by_cls == {"UNRELATED": 3, "NEAR-TWIN": 3, "DANGLING": 2,
                      "EVICTED": 0}
    # the labelled sums == the hand-sum of the raw events, class by class
    hand = {c: sum(e["citations"] for e in doc["events"] if e["cls"] == c)
            for c in ("UNRELATED", "NEAR-TWIN", "DANGLING", "EVICTED")}
    assert by_cls == hand
    assert total == 8 == sum(by_cls.values()) == sum(
        e["citations"] for e in doc["events"])
    # OUTCOME 2 (no behaviour change): the TEXT headline still equals
    # citations_by_cls["UNRELATED"], the UNRELATED-only quantity.
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py"])
    rc = mod.main()
    text = capsys.readouterr().out
    assert rc == 0
    headline = next(l for l in text.splitlines()
                    if "STALE CITATIONS OF UNRELATED-CLASS IDS" in l)
    assert f": {by_cls['UNRELATED']} across" in headline


# ---- : EVICTED class and twin dedupe ------------------------------

def _evicted_world(tmp_path, monkeypatch):
    """Hermetic world: one displaced record whose old id is an EVICTED winner,
    one whose old id nothing explains (the control), and the citation control.

      g-e -> g-f: no record at g-e, and an aspiration's archived_census lists g-e
                  as evicted (completed)                      => EVICTED
      g-g -> g-h: no record at g-g and no census lists it     => DANGLING (control)
    """
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    for d in (world, meta, repo, agents):
        d.mkdir()
    _write(world / "aspirations.jsonl",
           json.dumps({"id": "asp-9", "title": "an aspiration", "goals": [],
                       "archived_census": {"evicted_ids": {
                           "completed": ["g-e"], "skipped": []}}}) + "\n")
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "g-f", "rule": "the moved vortex ledger entry",
                       "displaced_from": "g-e",
                       "created": "2026-01-02T00:00:00"}) + "\n"
           + json.dumps({"id": "g-h", "rule": "the moved lantern ledger entry",
                         "displaced_from": "g-g",
                         "created": "2026-01-02T00:00:00"}) + "\n")
    # the citation control must fire, or every zero is meaningless (guard-2298)
    _write(world / "knowledge" / "node.md",
           "guard-321 is the control; g-e and g-g are cited here\n")
    monkeypatch.setattr(mod, "_roots", lambda: (world, meta, repo, agents))
    return mod


def test_evicted_winner_is_evicted_and_an_unexplained_id_stays_dangling(
        tmp_path, monkeypatch, capsys):
    """An old id found in an aspiration's evicted census reads EVICTED, not
    DANGLING; the control id absent from every list still reads DANGLING."""
    mod = _evicted_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    assert doc["control_hits"] >= 1
    cls = {e["old"]: e["cls"] for e in doc["events"]}
    assert cls == {"g-e": "EVICTED", "g-g": "DANGLING"}
    assert doc["citations_by_cls"]["EVICTED"] > 0
    assert doc["citations_by_cls"]["DANGLING"] > 0
    # the TEXT summary prints the classes on their own lines: the deferrable
    # lane's `^\s*DANGLING\s+[1-9]` rule sees only the unexplained one.
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py"])
    mod.main()
    lines = capsys.readouterr().out.splitlines()
    assert any(re.match(r"^\s*EVICTED\s+1$", l) for l in lines)
    assert any(re.match(r"^\s*DANGLING\s+1$", l) for l in lines)


def test_an_evicted_id_that_has_a_record_again_keeps_its_occupant_class(
        tmp_path, monkeypatch, capsys):
    """Only the empty-old-id branch changes: an id that is in a census AND sits
    at a text-bearing record is judged by that record (token overlap), never
    EVICTED."""
    mod = _evicted_world(tmp_path, monkeypatch)
    world = tmp_path / "world"
    _write(world / "scripts_note.jsonl",
           json.dumps({"id": "g-e", "rule": "an unrelated zebra migration note",
                       "created": "2026-01-01T00:00:00"}) + "\n")
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    cls = {e["old"]: e["cls"] for e in doc["events"]}
    assert cls["g-e"] == "UNRELATED"
    assert cls["g-g"] == "DANGLING"


def test_a_twin_in_a_store_and_its_archive_is_one_event(tmp_path):
    """The same displaced record in aspirations.jsonl AND aspirations-archive.jsonl
    is one event (keyed on old, new) and the LIVE copy is the one kept; a second
    new id displaced from the same old id is still its own event."""
    mod = _load()
    world, meta, agents = tmp_path / "world", tmp_path / "meta", tmp_path / "agents"
    world.mkdir()
    meta.mkdir()
    asp = json.dumps({"id": "asp-1", "title": "an aspiration", "goals": [
        {"id": "g-1-02", "title": "the moved nested goal",
         "displaced_from": "g-1-02-old"}]}) + "\n"
    _write(world / "aspirations.jsonl", asp
           + json.dumps({"id": "asp-2", "title": "another aspiration", "goals": [
               {"id": "g-2-01", "title": "a second moved goal",
                "displaced_from": "g-1-02-old"}]}) + "\n")
    _write(world / "aspirations-archive.jsonl", asp)
    pairs, _occ, _meta, _stats = mod.collect(world, meta, agents)
    assert len(pairs) == 2                       # 3 records in two stores, 2 events
    assert _pairs(pairs) == {("g-1-02-old", "g-1-02"), ("g-1-02-old", "g-2-01")}
    kept = {p["new"]: p["store"] for p in pairs}
    assert kept["g-1-02"] == "aspirations.jsonl"


# ---- : the after-displacement split --------------------------------
# A displacement from before  carries no moment, and record lines are
# MUTABLE (progress notes / field appends; completed/defer writes do not even
# bump last_modified), so for it existing data proves only a LOWER bound:
#   L = max(created of the record now at the old id, the moved record's created)
# A dated citation C classifies pre iff C < L; otherwise ambiguous; undated if
# the citing line has no creation stamp; and post is 0 for such an event (the
# stamped moment's cases follow below). Prose/code surfaces are undatable, so
# their citations read undated from the where list.

def _split_world(tmp_path, monkeypatch):
    """Hermetic world pinning the split.

    One displacement g-1 -> g-2, both records present, so
    L = max(2026-01-01, 2026-01-02) = 2026-01-02. Citations of the old id
    (the main pass counts raw text matches, so a record AT the old id cites
    it through its own `id` field -- the self-site the pre-existing _full_run
    test documents):
      * self-site (g-2's own displaced_from, guardrails, created == L) -> ambiguous
      * g-1's own `id` field (guardrails, created 2026-01-01 < L)      -> pre
      * p-1 (pipeline, created 2025-12-01 < L)                         -> pre
      * asp-1 (created 2026-01-05 > L)                                 -> ambiguous (never post)
      * asp-2 (no created_at)                                          -> undated
      * a torn line citing g-1                                         -> undated
      * knowledge/node.md (prose surface)                              -> undatable -> undated
    Total 7 = 2 pre + 0 post + 2 ambiguous + 3 undated.
    """
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "g-2", "rule": "zebra migration rule",
                       "displaced_from": "g-1",
                       "created": "2026-01-02T00:00:00"}) + "\n"
           + json.dumps({"id": "g-1", "rule": "quiet harbor rule",
                         "created": "2026-01-01T00:00:00"}) + "\n")
    _write(world / "pipeline.jsonl",
           json.dumps({"id": "p-1", "title": "cites g-1 and guard-321",
                       "created": "2025-12-01T00:00:00"}) + "\n")
    _write(world / "aspirations.jsonl",
           json.dumps({"id": "asp-1", "title": "goal citing g-1",
                       "created_at": "2026-01-05T00:00:00"}) + "\n"
           + json.dumps({"id": "asp-2", "title": "undated cite of g-1"}) + "\n"
           + "g-1 on a torn line\n")
    _write(world / "knowledge" / "node.md",
           "the node cites g-1 in prose\n")
    monkeypatch.setattr(mod, "_roots",
                        lambda: (world, meta, repo, agents))
    return mod


def _buckets(s):
    return (s["pre"], s["post"], s["ambiguous"], s["undated"])


def test_split_buckets_hinge_and_sum_invariant(tmp_path, monkeypatch, capsys):
    """The split re-buckets the existing total: buckets sum to citations, the
    where-sum invariant still holds, and the hinge carries the lower bound."""
    mod = _split_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    assert mod.main() == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["control_hits"] >= 1   # the regex is not broken
    ev = [e for e in doc["events"] if e["old"] == "g-1"]
    assert len(ev) == 1
    ev = ev[0]
    s = ev["split"]
    assert _buckets(s) == (2, 0, 2, 3)
    assert s["hinge"] == {"lower": "2026-01-02 00:00:00",
                          "source": "lower-bound"}
    assert sum(s[b] for b in ("pre", "post", "ambiguous", "undated")) \
        == ev["citations"]
    assert ev["citations"] == 7
    assert sum(_where_counts(ev["where"])) == ev["citations"]
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s


def test_post_is_never_claimed_from_existing_data(tmp_path, monkeypatch,
                                                  capsys):
    """With no displaced_at on the moved record, a citing record created after
    the lower bound is ambiguous, NEVER post: the moment is unknown and record
    lines are mutable, so post is unprovable for that event."""
    mod = _split_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    for ev in doc["events"]:
        assert ev["split"]["post"] == 0


def test_split_classifies_per_event_on_a_shared_old_id(tmp_path, monkeypatch,
                                                       capsys):
    """One old id displaced by TWO events (measured live: rb-001 and
    guard-1861 are each claimed by >1 record): the SAME dated citation is
    split against each event's OWN lower bound, not one averaged hinge.
    A record created 2026-01-31 is pre for the event whose L is 2026-02-03
    and ambiguous for the event whose L is 2026-01-03."""
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "g-6", "rule": "alpha lumen rule",
                       "displaced_from": "g-5",
                       "created": "2026-01-03T00:00:00"}) + "\n"
           + json.dumps({"id": "g-7", "rule": "beta quiver rule",
                       "displaced_from": "g-5",
                       "created": "2026-02-03T00:00:00"}) + "\n")
    _write(world / "pipeline.jsonl",
           json.dumps({"id": "p-1", "title": "cites g-5 and guard-321",
                       "created": "2026-01-31T00:00:00"}) + "\n")
    monkeypatch.setattr(mod, "_roots",
                        lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    assert mod.main() == 0
    doc = json.loads(capsys.readouterr().out)
    ev = {e["new"]: e for e in doc["events"] if e["old"] == "g-5"}
    assert set(ev) == {"g-6", "g-7"}
    # Every line citing g-5 counts for EVERY event on the shared id (the main
    # pass counts raw matches): g-6's own self-site (01-03), g-7's own
    # self-site (02-03), and p-1 (01-31) -- three citations each.
    #   g-6: L=01-03  -> 01-03, 01-31, 02-03 all >= L  => (0 pre, 3 amb)
    #   g-7: L=02-03  -> 01-03 and 01-31 <  L, 02-03 = L => (2 pre, 1 amb)
    # Same dated citation, different buckets per event: the per-event hinge is
    # doing the work, not one averaged bound.
    assert _buckets(ev["g-6"]["split"]) == (0, 0, 3, 0)
    assert _buckets(ev["g-7"]["split"]) == (2, 0, 1, 0)


def test_split_undatable_prose_and_missing_stamp(tmp_path, monkeypatch,
                                                 capsys):
    """Citations on prose/code surfaces and on stamp-less record lines are
    undated/undatable -- never forced into pre (and never post)."""
    mod = _split_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    doc = json.loads(capsys.readouterr().out)
    ev = [e for e in doc["events"] if e["old"] == "g-1"][0]
    s = ev["split"]
    # 1 (node.md prose) + 1 (asp-2, no created_at) + 1 (torn line)
    assert s["undated"] == 3
    assert "tree:node.md(1)" in ev["where"]


def test_split_text_summary_is_additive(tmp_path, monkeypatch, capsys):
    """The text summary gains the SPLIT section; the pre-existing lines are
    still there and the per-id rows now carry their split + hinge."""
    mod = _split_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "SPLIT OF OLD-ID CITATIONS VS DISPLACEMENT TIME" in out
    assert "2 pre | 0 post | 2 ambiguous | 3 undated" in out
    # the pre-existing per-class and stale-citation lines are untouched
    assert "UNRELATED" in out or "DANGLING" in out
    assert "STALE CITATIONS OF UNRELATED-CLASS IDS" in out
    assert "*** SPLIT INCONSISTENCY" not in out


# ---- : the stamped moment fills post -------------------------------

def _stamped_world(tmp_path, monkeypatch, displaced_at="2026-01-04T00:00:00"):
    """`_split_world`'s event with a moment D on the moved record, plus a second
    event from before the stamp. L = 2026-01-02, D = 2026-01-04. Citations of
    g-1: g-1's own id (01-01 < L) and p-1 (2025-12-01) -> pre; g-2's self-site
    (01-02) and asp-3 (01-03, in [L, D)) -> ambiguous; asp-4 (exactly D) and
    asp-1 (01-05) -> post; asp-2 (no stamp), a torn line and node.md ->
    undated. g-5 -> g-6 has no D, and p-2 cites g-5 after its bound.
    """
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    world.mkdir()
    meta.mkdir()
    repo.mkdir()
    moved = {"id": "g-2", "rule": "zebra migration rule", "displaced_from": "g-1",
             "created": "2026-01-02T00:00:00"}
    if displaced_at:
        moved["displaced_at"] = displaced_at
    _write(world / "guardrails.jsonl", "".join(json.dumps(r) + "\n" for r in (
        moved,
        {"id": "g-1", "rule": "quiet harbor rule",
         "created": "2026-01-01T00:00:00"},
        {"id": "g-6", "rule": "copper lantern rule", "displaced_from": "g-5",
         "created": "2026-01-02T00:00:00"},
        {"id": "g-5", "rule": "violet anchor rule",
         "created": "2026-01-01T00:00:00"})))
    _write(world / "pipeline.jsonl",
           json.dumps({"id": "p-1", "title": "cites g-1 and guard-321",
                       "created": "2025-12-01T00:00:00"}) + "\n"
           + json.dumps({"id": "p-2", "title": "cites g-5",
                         "created": "2026-03-01T00:00:00"}) + "\n")
    _write(world / "aspirations.jsonl", "".join(json.dumps(r) + "\n" for r in (
        {"id": "asp-1", "title": "goal citing g-1",
         "created_at": "2026-01-05T00:00:00"},
        {"id": "asp-2", "title": "undated cite of g-1"},
        {"id": "asp-3", "title": "cites g-1 between bound and move",
         "created_at": "2026-01-03T00:00:00"},
        {"id": "asp-4", "title": "cites g-1 at the move",
         "created_at": "2026-01-04T00:00:00"})) + "g-1 on a torn line\n")
    _write(world / "knowledge" / "node.md",
           "the node cites g-1 in prose\n")
    monkeypatch.setattr(mod, "_roots",
                        lambda: (world, meta, repo, agents))
    return mod


def _events_by_old(mod, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    assert mod.main() == 0
    doc = json.loads(capsys.readouterr().out)
    return {e["old"]: e for e in doc["events"]}


def test_post_fills_from_the_stamped_moment(tmp_path, monkeypatch, capsys):
    """A citing record created at or after D is post (no mention is older than
    the record holding it); one in [L, D) stays ambiguous (it could have been
    appended after D); the event without D keeps the lower-bound split."""
    ev = _events_by_old(_stamped_world(tmp_path, monkeypatch),
                        monkeypatch, capsys)
    s = ev["g-1"]["split"]
    assert s["hinge"] == {"lower": "2026-01-02 00:00:00",
                          "source": "displaced_at",
                          "moment": "2026-01-04 00:00:00"}
    assert _buckets(s) == (2, 2, 2, 3)
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s
    old = ev["g-5"]["split"]
    assert old["hinge"] == {"lower": "2026-01-02 00:00:00",
                            "source": "lower-bound"}
    assert old["post"] == 0 and old["ambiguous"] >= 1


def test_a_moment_before_the_lower_bound_is_ignored(tmp_path, monkeypatch,
                                                   capsys):
    """D < L is impossible (both records existed before the move), so such a
    stamp is not believed and the event splits as if it had none."""
    mod = _stamped_world(tmp_path, monkeypatch,
                         displaced_at="2025-12-31T00:00:00")
    s = _events_by_old(mod, monkeypatch, capsys)["g-1"]["split"]
    assert s["hinge"] == {"lower": "2026-01-02 00:00:00",
                          "source": "lower-bound"}
    assert s["post"] == 0


def test_a_moment_at_the_lower_bound_is_ignored(tmp_path, monkeypatch, capsys):
    """Since  the merge stamps D from the moved record's own created,
    and the moved record is the later-created one, so D == L. Such a D says
    nothing about when the move happened; believed, it read every citation
    written in [L, merge) as post, a stale citation passed as correct. It is
    not believed, and the event splits on L alone, never post."""
    mod = _stamped_world(tmp_path, monkeypatch,
                         displaced_at="2026-01-02T00:00:00")
    s = _events_by_old(mod, monkeypatch, capsys)["g-1"]["split"]
    assert s["hinge"] == {"lower": "2026-01-02 00:00:00",
                          "source": "lower-bound"}
    assert s["post"] == 0
    assert _buckets(s) == (2, 0, 4, 3)


def test_the_merge_stamp_never_dates_a_citation_written_before_the_merge():
    """End to end through the real merge: a guardrail created 12-01 09:00 that
    loses its id to an older one gets the merge's stamp. A citation written
    12-01 10:00, before any merge, names the moved record by its old id: it
    must not read post."""
    mod = _load()
    import coordination_merge as cm
    a = (json.dumps({"id": "guard-7", "rule": "quiet harbor lantern rule",
                     "created": "2026-12-01T08:00:00"}) + "\n").encode()
    b = (json.dumps({"id": "guard-7", "rule": "zebra migration copper rule",
                     "created": "2026-12-01T09:00:00"}) + "\n").encode()
    recs = [json.loads(l) for l in cm.merge_guardrails(a, b).decode().splitlines()]
    moved = next(r for r in recs if r.get("displaced_from") == "guard-7")
    lower, source, moment = mod._hinge(
        {"old": "guard-7", "new_created": moved["created"],
         "new_displaced_at": moved.get("displaced_at")},
        {"guard-7": {"created": "2026-12-01T08:00:00"}})
    assert (source, moment) == ("lower-bound", None)
    cite = mod._stamp_key("2026-12-01T10:00:00")
    assert mod._classify(cite, lower, moment, cite) == "ambiguous"


@pytest.mark.parametrize("stamp", ["4268-30-91T37:87:08", "0042-13-45T25:61:00"])
@pytest.mark.parametrize("occupant_created", [None, "2026-01-01T00:00:00"])
def test_a_moment_that_is_not_a_calendar_time_is_ignored(stamp, occupant_created):
    """The merge's fallback for a record with no creation field turns a hash
    into digits shaped like a stamp. It is no time at all; believed with no
    lower bound, an early one would read every dated citation post."""
    mod = _load()
    occ = {"g-1": {"created": occupant_created}} if occupant_created else {}
    lower, source, moment = mod._hinge(
        {"old": "g-1", "new_created": None, "new_displaced_at": stamp}, occ)
    assert moment is None and source != "displaced_at"
    cite = mod._stamp_key("2026-03-01T00:00:00")
    assert mod._classify(cite, lower, moment, cite) == "ambiguous"


def test_text_rows_name_the_stamped_moment(tmp_path, monkeypatch, capsys):
    mod = _stamped_world(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "(hinge displaced_at L=2026-01-02 00:00:00 D=2026-01-04 00:00:00)" in out
    assert "(hinge lower-bound L=2026-01-02 00:00:00)" in out


def test_post_dates_goal_text_by_the_goal_not_the_line(tmp_path, monkeypatch,
                                                       capsys):
    """A goal filed after D in a lane older than L is post; a goal moved into a
    lane newer than D keeps its old creation and is not. Text outside the goals
    keeps the line's stamp, and an event without D dates a goal the same way: one
    filed after its lower bound is ambiguous, never pre (g-374-2825)."""
    mod = _stamped_world(tmp_path, monkeypatch)
    _write(tmp_path / "world" / "aspirations.jsonl", "".join(
        json.dumps(r) + "\n" for r in (
            {"id": "asp-1", "title": "old lane",
             "created_at": "2025-12-15T00:00:00", "goals": [
                 {"id": "g-100-01", "title": "after the move: g-1 and g-5",
                  "created_at": "2026-01-06T00:00:00"},
                 {"id": "g-100-02", "title": "old goal citing g-1",
                  "created_at": "2025-12-20T00:00:00"}]},
            {"id": "asp-2", "title": "new lane citing g-1",
             "created_at": "2026-01-07T00:00:00", "goals": [
                 {"id": "g-200-01", "title": "moved in, cites g-1",
                  "created_at": "2025-12-20T00:00:00"},
                 {"id": "g-200-02", "title": "undated goal citing g-1"}]})))
    ev = _events_by_old(mod, monkeypatch, capsys)
    s = ev["g-1"]["split"]
    # pre: g-1's own id, p-1, . post: , asp-2's title.
    # ambiguous: g-2's self-site, , . undated: node.md.
    assert _buckets(s) == (3, 2, 3, 1)
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s
    # g-5 has no D, so nothing reads post.  (filed 2026-01-06, after g-5's
    # L of 2026-01-02, in a lane from 2025-12-15) was written while both records
    # existed: ambiguous, where its line's stamp alone read it pre.
    assert _buckets(ev["g-5"]["split"]) == (1, 0, 3, 0)


# ---- : the three dating gaps  left -----------------------
# Each skews a bucket without breaking a sum: `pre` read the citing LINE's stamp
# where `post` read the goal's; a board post carries `timestamp` and no `created`,
# so every board citation read undated; and a count over the raw text missed an
# id right after a JSON escape (guard-2180).

def test_a_goal_filed_in_the_window_inside_an_older_lane_is_not_pre(
        tmp_path, monkeypatch, capsys):
    """`pre` means written before the displacement, but it read the LINE's stamp:
    a goal filed after the lower bound inside an older aspiration read pre though
    both records existed when it was written. The goal's own stamp counts too: a
    goal filed in [L, D) is ambiguous, one filed before L stays pre, and the
    lane's own title keeps the line's stamp."""
    mod = _stamped_world(tmp_path, monkeypatch)
    _write(tmp_path / "world" / "aspirations.jsonl", json.dumps(
        {"id": "asp-1", "title": "old lane citing g-1",
         "created_at": "2025-12-15T00:00:00", "goals": [
             {"id": "g-100-01", "title": "filed in the window, cites g-1",
              "created_at": "2026-01-03T00:00:00"},
             {"id": "g-100-02", "title": "filed long ago, cites g-1",
              "created_at": "2025-12-20T00:00:00"}]}) + "\n")
    s = _events_by_old(mod, monkeypatch, capsys)["g-1"]["split"]
    # pre: g-1's own id, p-1, the lane's title, . ambiguous: g-2's
    # self-site (2026-01-02) and  (2026-01-03). undated: node.md.
    assert _buckets(s) == (4, 0, 2, 1)
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s


def test_a_board_post_is_dated_by_its_timestamp(tmp_path, monkeypatch, capsys):
    """A board post carries `timestamp` and no `created`, so every board citation
    read undated and `post` never filled from the board. The stamp dates it like
    any record line: at or after D is post, in [L, D) ambiguous, before L pre, and
    a post with no stamp stays undated. `created` still outranks `timestamp` on a
    row that holds both."""
    mod = _stamped_world(tmp_path, monkeypatch)
    board = tmp_path / "world" / "board"
    _write(board / "coordination-2026-01-05.jsonl", "".join(
        json.dumps(r) + "\n" for r in (
            {"id": "m-1", "timestamp": "2026-01-05T10:00:00",
             "body": "g-1 after the move"},
            {"id": "m-2", "timestamp": "2026-01-03T10:00:00",
             "body": "g-1 in the window"},
            {"id": "m-3", "timestamp": "2025-12-01T10:00:00",
             "body": "g-1 long before"},
            {"id": "m-4", "body": "g-1 with no stamp"})))
    _write(board / "findings.jsonl", json.dumps(
        {"id": "m-5", "timestamp": "2026-01-06T00:00:00",
         "created": "2025-11-01T00:00:00", "body": "g-1 on a row with both"})
        + "\n")
    ev = _events_by_old(mod, monkeypatch, capsys)["g-1"]
    s = ev["split"]
    # _stamped_world alone reads g-1 (2, 2, 2, 3). The board adds post m-1,
    # ambiguous m-2, pre m-3 and m-5 (its `created`, not its later `timestamp`),
    # and undated m-4.
    assert _buckets(s) == (4, 3, 3, 4)
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s
    assert ev["citations"] == 14
    assert "records:coordination-2026-01-05.jsonl(4)" in ev["where"]
    assert sum(_where_counts(ev["where"])) == ev["citations"]


def test_an_id_after_a_json_escape_is_counted_in_its_goal(tmp_path, monkeypatch,
                                                         capsys):
    """An id right after a JSON newline escape has no word boundary in the raw
    text (`n` and `g` are both word characters), though the decoded string holds
    a newline and then the id (guard-2180). Record lines are counted in their
    decoded strings, so that citation is counted, dated by the goal that holds it,
    and the file-level total agrees with the split. An ESCAPED BACKSLASH before
    `ng-1` decodes to a backslash and the word `ng-1`, which is not a citation:
    a count that scans the raw text for escape pairs would take it for one."""
    mod = _stamped_world(tmp_path, monkeypatch)
    _write(tmp_path / "world" / "aspirations.jsonl", json.dumps(
        {"id": "asp-1", "title": "new lane",
         "created_at": "2026-01-07T00:00:00", "goals": [
             {"id": "g-100-01", "title": "see:\ng-1 here",
              "created_at": "2026-01-06T00:00:00"},
             {"id": "g-100-02", "title": "undated goal citing g-1"},
             {"id": "g-100-03", "title": "backslash then ng-1: \\ng-1",
              "created_at": "2026-01-06T00:00:00"}]}) + "\n")
    ev = _events_by_old(mod, monkeypatch, capsys)["g-1"]
    s = ev["split"]
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s
    # pre: g-1's own id, p-1. post: , the hidden cite, filed after D.
    # ambiguous: g-2's self-site, . undated: node.md.  is no cite.
    assert _buckets(s) == (2, 1, 2, 1)
    assert ev["citations"] == 6
    assert sum(_where_counts(ev["where"])) == 6

def test_an_unstamped_lane_dates_by_the_goal_not_the_line(tmp_path, monkeypatch,
                                                          capsys):
    """: an aspiration line with no created/created_at no longer
    forces every citation inside it to undated. _dated_parts stamps the text by
    the goal's own created_at, so a goal filed before the lower bound reads pre
    and one filed after it reads ambiguous: the split the goal's own stamp
    proves, instead of the line's absence. The baseline (_split_world, no D)
    reads (2, 0, 2, 3); the appended unstamped lane adds one pre and one
    ambiguous, never post (the event has no moment)."""
    mod = _split_world(tmp_path, monkeypatch)
    p = tmp_path / "world" / "aspirations.jsonl"
    # g-1 is the displaced ID. Lower bound L = 01-02. Two goals in an unstamped
    # aspiration line (no created/created_at), each with a TITLE citing g-1 (so
    # the line regex sees it): one filed 01-01 (< L, reads pre), one filed
    # 01-05 (> L, reads ambiguous). Baseline g-1: (2, 0, 2, 3); lane adds one
    # pre and one ambiguous, total (3, 0, 3, 3).
    p.write_text(p.read_text(encoding="utf-8") + json.dumps(
        {"id": "asp-9", "title": "unstamped lane", "goals": [
            {"id": "g-900-01", "title": "goal filed before cites g-1",
             "created_at": "2026-01-01T00:00:00"},
            {"id": "g-900-02", "title": "goal filed after cites g-1",
             "created_at": "2026-01-05T00:00:00"}]}) + "\n",
        encoding="utf-8")
    s = _events_by_old(mod, monkeypatch, capsys)["g-1"]["split"]
    assert "line_total_mismatch" not in s and "bucket_sum_mismatch" not in s
    assert _buckets(s) == (3, 0, 3, 3)


# ---- : the trie alternation is the flat one, faster --------------
#
# main() used to compile its ids (101 on the live fleet) as a flat `a|b|c`
# alternation: 29.6 s of regex over the 368 MB the audit sweeps. The trie form
# returns the SAME findall list on every one of the 21,782 live files in 6.7 s
# (one fleet box, 6.8.0-142-generic). A live run cannot pin the part that matters, which
# is ids that are prefixes of one another (`g-1` / `g-1-2`): a trie that loses
# its optional end marker drops the shorter id without raising anything.

# Every branch shape a trie emits: a word that is a proper prefix of another
# across a non-word character (g-1 / g-1-2 / g-1-23) and across a word
# character (rb-1 / rb-12 / rb-123), a chain of single-branch ends (ab / abc /
# abcd), two words that share a prefix and then split (guard-32 / guard-321),
# and regex metacharacters (a.b, a+b) that a missing re.escape turns into
# wildcards.
_PREFIX_IDS = [
    "g-1", "g-1-2", "g-1-23", "g-12", "g-123", "rb-1", "rb-12", "rb-123",
    "guard-32", "guard-321", "ab", "abc", "abcd", "a.b", "a+b", "pt-1", "pt-10",
]


def _flat_regex(words):
    """The pattern main() compiled before : longest word first."""
    return re.compile(r"\b(" + "|".join(
        re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")\b")


def _probe_texts(words):
    """Each word beside a boundary and beside a word character, then in pairs:
    the places where taking the longest word and taking a prefix of it differ."""
    texts = ["", "axb", "aab", "g-1-3", "g-1-2-3", "guard-3210", "rb-1234"]
    for w in words:
        texts += [w, f"x {w} y", f"({w})", f"{w}.", f"{w}-", f"{w}-9", f"{w}-2",
                  f"{w}9", f"{w}_", f"a{w}"]
    for a in words:
        for b in words:
            texts += [f"{a} {b}", f"{a}-{b}", f"{a}{b}", f"{a},{b}"]
    return texts


def test_trie_alternation_matches_the_flat_alternation():
    """The trie regex returns the flat alternation's findall list, text for text,
    on ids that overlap: the shorter id survives, the longer one wins when the
    text carries it, and a metacharacter in an id stays literal."""
    mod = _load()
    flat = _flat_regex(_PREFIX_IDS)
    trie = re.compile(r"\b(" + mod._trie_alternation(_PREFIX_IDS) + r")\b")
    hits = 0
    for text in _probe_texts(_PREFIX_IDS):
        want = flat.findall(text)
        assert trie.findall(text) == want, (
            f"trie and flat alternation disagree on {text!r}: "
            f"trie {trie.findall(text)} != flat {want}")
        hits += len(want)
    assert hits > 5 * len(_PREFIX_IDS)   # positive control: the probe matched
    # two anchors that do not lean on the flat form being right
    assert trie.findall("g-1-2 g-1-3 g-12 g-1234") == ["g-1-2", "g-1", "g-12"]
    assert trie.findall("a.b a+b axb aab") == ["a.b", "a+b"]


def test_trie_alternation_factors_shared_prefixes():
    """Speed is the point of the trie, and equal output does not prove it: a
    helper that hands back the flat alternation passes the test above and brings
    the 31.8 s back. Every shared prefix must be written once: 100 ids that
    share `g-115-` and a hundreds digit come out at 0.22 of the flat source."""
    mod = _load()
    ids = [f"g-115-{n}" for n in range(100, 200)]
    flat = "|".join(re.escape(w) for w in ids)
    assert len(mod._trie_alternation(ids)) < len(flat) // 2


def test_main_compiles_its_pattern_through_the_trie_helper(tmp_path,
                                                           monkeypatch, capsys):
    """main() hands every old id plus the control id to the helper. Going back
    to the flat alternation changes no output, so no other test can see it."""
    mod = _load()
    seen = []
    real = mod._trie_alternation

    def spy(words):
        words = list(words)
        seen.append(sorted(words))
        return real(words)

    monkeypatch.setattr(mod, "_trie_alternation", spy)
    _full_run(tmp_path, monkeypatch, capsys, mod=mod)
    assert seen == [sorted(["g-7", mod.CONTROL_ID])]


# ---- : the skipped names count only below the scanned root -------

def _moved(old, new):
    return json.dumps({"id": new, "title": "moved", "displaced_from": old}) + "\n"


def test_a_root_under_a_temp_folder_is_still_scanned(tmp_path):
    """A folder named temp ABOVE the root is not a reason to skip. Read on the
    absolute path it was, so collect() found no pair and surfaces() no file
    whenever the roots sat under one (tmp_path does, when TMPDIR points into an
    agent's scratch home)."""
    mod = _load()
    world, meta, repo, agents = (tmp_path / "temp" / n for n in
                                 ("world", "meta", "repo", "agents"))
    meta.mkdir(parents=True)
    repo.mkdir(parents=True)
    _write(world / "aspirations.jsonl", _moved("rb-9-old", "rb-9"))
    _write(world / "scripts" / "probe.py", "pass\n")
    pairs, _, _meta, _ = mod.collect(world, meta, agents)
    assert ("rb-9-old", "rb-9") in _pairs(pairs)
    assert [p.name for label, p, _rel in mod.surfaces(world, repo, agents)
            if label == "world-scripts"] == ["probe.py"]


def test_a_temp_folder_inside_a_root_is_still_skipped(tmp_path):
    """The other half: a temp folder BELOW the root stays out of both scans,
    while its siblings outside it are still read (the positive control)."""
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in
                                 ("world", "meta", "repo", "agents"))
    meta.mkdir()
    repo.mkdir()
    _write(world / "aspirations.jsonl", _moved("rb-8-old", "rb-8"))
    _write(world / "temp" / "aspirations.jsonl", _moved("rb-9-old", "rb-9"))
    _write(world / "scripts" / "kept.py", "pass\n")
    _write(world / "scripts" / "temp" / "probe.py", "pass\n")
    pairs, _, _meta, _ = mod.collect(world, meta, agents)
    assert _pairs(pairs) == {("rb-8-old", "rb-8")}
    assert [p.name for label, p, _rel in mod.surfaces(world, repo, agents)
            if label == "world-scripts"] == ["kept.py"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ---- : the window in which a citation can name the moved record ----

def test_the_window_opens_at_the_moved_record_and_closes_at_the_move_or_a_day_later():
    in_window = _load()._in_window
    start = "2026-01-02 00:00:00"
    assert not in_window("2026-01-01 23:59:59", start, None)      # before the moved record existed
    assert in_window(start, start, None) and in_window("2026-01-02 23:59:59", start, None)
    assert not in_window("2026-01-03 00:00:00", start, None)      # STALE_WINDOW_H later
    assert in_window("2026-01-09 00:00:00", start, "2026-01-10 00:00:00")   # a recorded move closes it
    assert not in_window("2026-01-02 02:00:00", start, "2026-01-02 01:00:00")
    assert not in_window(None, start, None) and not in_window(start, None, None)
    # the merge's stamp for a record with no creation field is no calendar time
    assert not in_window("4268-30-91 38:00:00", "4268-30-91 37:87:08", None)


def test_window_where_dates_nested_goals_and_skips_self_references(tmp_path, monkeypatch, capsys):
    mod = _load()
    world, meta, repo, agents = (tmp_path / n for n in ("world", "meta", "repo", "agents"))
    for d in (world, meta, repo, agents):
        d.mkdir()
    _write(world / "guardrails.jsonl",
           json.dumps({"id": "rb-1", "rule": "the old apple rule", "created": "2026-01-01T00:00:00"}) + "\n"
           + json.dumps({"id": "rb-2", "rule": "moved zebra migration note", "displaced_from": "rb-1",
                         "created": "2026-01-01T00:05:00"}) + "\n")
    _write(world / "aspirations.jsonl", json.dumps({
        "id": "asp-1", "title": "old lane", "created": "2025-12-01T00:00:00", "goals": [
            {"id": "g-1-01", "title": "cites rb-1", "created_at": "2026-01-01T01:00:00"},
            {"id": "g-1-02", "title": "cites rb-1 later", "created_at": "2026-05-01T00:00:00"},
            {"id": "g-1-04", "title": "the apple goal", "created_at": "2026-01-01T00:00:00"},
            {"id": "g-1-05", "title": "a zebra migration goal", "displaced_from": "g-1-04",
             "created_at": "2026-01-01T00:10:00"}]}) + "\n")
    monkeypatch.setattr(mod, "_roots", lambda: (world, meta, repo, agents))
    monkeypatch.setattr(sys, "argv", ["displaced-id-audit.py", "--json"])
    mod.main()
    events = {e["old"]: e for e in json.loads(capsys.readouterr().out)["events"]}
    # rb-1: the two goals, the occupant's own id and the moved record's tombstone are cited ...
    assert events["rb-1"]["citations"] == 4
    # ... and only the goal created inside the window counts there
    assert events["rb-1"]["window_where"] == ["records:aspirations.jsonl(1)"]
    # a nested goal naming itself or the id it lost is no citation either
    assert events["g-1-04"]["citations"] == 2
    assert events["g-1-04"]["window_where"] == []
