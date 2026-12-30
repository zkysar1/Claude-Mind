"""claim_spill_census.py -- hermetic tests (). Synthetic Body transcripts only: nothing here
touches the archive store or a live harness tree. Each case builds the JSONL a Body harness writes
({type, timestamp, message.content[tool_use | tool_result]}), runs the census over it and asserts the
counts, plus the notice control that refuses to read an unseen notice as a zero.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_claim_spill_census.py -q
"""
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
import claim_spill_census as C  # noqa: E402

SAVED = "/var/tmp/tasks/ab12/output-1.txt"
NOTICE = ("[... the output is 43,154 characters in 178 lines; its first 2,000 characters are shown. "
          "The whole output is in %s: use the Read tool on it (offset/limit), or run grep on it "
          "through the Bash tool. ...]" % SAVED)
CLAIM_TOP = "py -3 core/scripts/worker_execute.py claim-top --top 10"
CLAIM_ONE = "bash core/scripts/aspirations-claim.sh g-100-01 alpha --source world --start"


def spilled(goal="g-100-01"):
    return ("[aspirations-claim] CLAIMED %s for this session (status in-progress).\n%s\n%s"
            % (goal, "x" * 200, NOTICE))


def clean(goal="g-100-01"):
    return "[aspirations-claim] CLAIMED %s for this session (status in-progress).\n{}\nCLAIMED %s" % (goal, goal)


class T:
    """One transcript. call() appends a tool_use row and its tool_result row."""

    def __init__(self):
        self.rows, self.n = [], 0

    def call(self, name, cmd=None, result="ok", ts="2026-12-01T10:00:00", **inp):
        self.n += 1
        i = "t%d" % self.n
        body = {"command": cmd} if cmd is not None else dict(inp)
        self.rows.append({"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": i, "name": name, "input": body}]}})
        self.rows.append({"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": result}]}})
        return self

    def lines(self):
        return [json.dumps(r).encode() for r in self.rows]

    def write(self, path):
        Path(path).write_bytes(b"\n".join(self.lines()) + b"\n")


def run(t, **kw):
    return C.census([("m1", "t.jsonl", [b"\n".join(t.lines())])], **kw)


def test_a_spilled_claim_is_counted_and_its_preview_still_holds_the_claimed_line():
    rep = run(T().call("Bash", CLAIM_TOP, spilled()))
    tot = rep["totals"]
    assert (tot["claims"], tot["spilled"], tot["spilled_with_claimed_line"]) == (1, 1, 1)
    assert tot["claim_after_spill"] == 0 and rep["verdict"] == "MEASURED"


def test_a_notice_only_on_another_tool_seats_the_control_and_is_not_a_claim_spill():
    rep = run(T().call("Bash", "bash core/scripts/goal-selector.sh", spilled()).call("Bash", CLAIM_TOP, clean()))
    assert rep["verdict"] == "MEASURED" and rep["controls"]["notices_any_tool"] == 1
    assert (rep["totals"]["claims"], rep["totals"]["spilled"]) == (1, 0)


def test_the_claim_path_split_separates_claim_top_from_the_direct_claim_script():
    bare = "x" * 200 + "\n" + NOTICE                   # a spilled preview with no verdict in it
    t = (T().call("Bash", CLAIM_TOP, bare)
         .call("Bash", CLAIM_TOP, clean())
         .call("Bash", CLAIM_ONE, spilled()))
    rep = run(t)
    top, one = rep["by_kind"]["claim-top"], rep["by_kind"]["claim.sh"]
    assert (top["claims"], top["spilled"], top.get("spilled_with_claimed_line", 0)) == (2, 1, 0)
    assert (one["claims"], one["spilled"], one["spilled_with_claimed_line"]) == (1, 1, 1)
    assert [e["kind"] for e in rep["spilled_events"]] == ["claim-top", "claim.sh"]
    out = C.render(rep, "zak-code", "dir")
    assert "claim-top 1/2 (0)" in out and "claim.sh 1/1 (1)" in out


def test_no_notice_anywhere_is_unmeasured_never_zero(tmp_path, capsys):
    t = T().call("Bash", CLAIM_TOP, clean())
    rep = run(t)
    assert rep["verdict"] == "UNMEASURED" and rep["totals"]["spilled"] == 0
    d = tmp_path / "tr"
    d.mkdir()
    t.write(d / "a.jsonl")
    assert C.main(["--dir", str(d), "--since", "2026-11-01T00:00:00"]) == 3
    assert "UNMEASURED" in capsys.readouterr().out


def test_a_saved_file_read_before_the_next_claim_is_a_recovery():
    t = (T().call("Bash", CLAIM_TOP, spilled())
         .call("Read", None, "file text", path=SAVED)
         .call("Bash", CLAIM_ONE, clean()))
    tot = run(t)["totals"]
    assert tot["spilled"] == 1 and tot["claim_after_spill"] == 1 and tot["unrecovered"] == 0


def test_entry_brief_before_the_next_claim_is_a_recovery():
    t = (T().call("Bash", CLAIM_TOP, spilled())
         .call("Bash", "py -3 core/scripts/worker_execute.py entry-brief g-100-01", "brief")
         .call("Bash", CLAIM_TOP, clean("g-200-02")))
    assert run(t)["totals"]["unrecovered"] == 0


def test_a_reclaim_of_the_same_goal_with_no_read_is_unrecovered():
    rep = run(T().call("Bash", CLAIM_TOP, spilled()).call("Bash", CLAIM_ONE, clean()))
    assert rep["totals"]["claim_after_spill"] == 1 and rep["totals"]["unrecovered"] == 1
    assert rep["spilled_events"][0]["next_claim"] == "same"


def test_a_claim_of_another_goal_with_no_read_is_unrecovered_and_marked_other():
    rep = run(T().call("Bash", CLAIM_TOP, spilled("g-100-01")).call("Bash", CLAIM_TOP, clean("g-200-02")))
    assert rep["totals"]["unrecovered"] == 1 and rep["spilled_events"][0]["next_claim"] == "other"


def test_the_lookahead_bounds_what_counts_as_the_same_claim_cycle():
    inside = T().call("Bash", CLAIM_TOP, spilled())
    for _ in range(7):
        inside.call("Bash", "echo work", "ok")
    inside.call("Bash", CLAIM_TOP, clean("g-200-02"))
    outside = T().call("Bash", CLAIM_TOP, spilled())
    for _ in range(8):
        outside.call("Bash", "echo work", "ok")
    outside.call("Bash", CLAIM_TOP, clean("g-200-02"))
    assert run(inside)["totals"]["claim_after_spill"] == 1
    assert run(outside)["totals"]["claim_after_spill"] == 0


def test_lines_outside_the_window_are_ignored():
    t = (T().call("Bash", CLAIM_TOP, spilled(), ts="2026-11-01T10:00:00")
         .call("Bash", CLAIM_TOP, clean("g-200-02"), ts="2026-12-01T10:00:00"))
    later = run(t, since="2026-11-15T00:00:00")["totals"]
    earlier = run(t, until="2026-11-15T00:00:00")["totals"]
    assert (later["claims"], later["spilled"]) == (1, 0)
    assert (earlier["claims"], earlier["spilled"]) == (1, 1)


def test_a_search_for_the_claim_script_is_not_a_claim_call_but_a_chained_claim_is():
    t = (T().call("Bash", "grep -n claim-top core/scripts/worker_execute.py", "x")
         .call("Bash", "ssh host ls aspirations-claim.sh", "x")
         .call("Bash", "bash core/scripts/light-prime-recency.sh && " + CLAIM_TOP, clean()))
    assert run(t)["totals"]["claims"] == 1


def test_a_bad_line_is_counted_and_skipped():
    good = b"\n".join(T().call("Bash", CLAIM_TOP, spilled()).lines())
    rep = C.census([("m1", "t.jsonl", [b"not json\n", good])])
    assert rep["controls"]["bad_lines"] == 1 and rep["totals"]["spilled"] == 1


def test_dir_source_reads_jsonl_under_the_directory_and_json_output_parses(tmp_path, capsys):
    d = tmp_path / "home"
    (d / "sub").mkdir(parents=True)
    T().call("Bash", CLAIM_TOP, spilled()).write(d / "sub" / "a.jsonl")
    T().call("Bash", CLAIM_TOP, clean()).write(d / "b.jsonl")
    assert C.main(["--dir", str(d), "--since", "2026-11-01T00:00:00", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["controls"]["transcripts"] == 2 and rep["totals"]["claims"] == 2 and rep["totals"]["spilled"] == 1


def test_archive_source_reads_each_machine_index_and_skips_other_harnesses_and_old_files(tmp_path):
    import transcript_archive as ta
    dest = ta.LocalDestination(tmp_path / "arch", None)

    def put(machine, rel, t, harness="zak-code", mtime=1.8e9):
        key = "transcripts/%s/%s/%s" % (machine, harness, rel)
        p = dest.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        body = b"\n".join(t.lines()) + b"\n"
        p.write_bytes(body)
        return "%s/%s" % (harness, rel), {"archive_key": key, "harness": harness, "mtime": mtime,
                                          "size": len(body), "sha256": "0" * 64, "deleted_at": None}

    by_machine = {
        "m1": dict([put("m1", "a.jsonl", T().call("Bash", CLAIM_TOP, spilled())),
                    put("m1", "d.jsonl", T().call("Bash", CLAIM_TOP, clean()), harness="claude-code.claude-seat")]),
        "m2": dict([put("m2", "b.jsonl", T().call("Bash", CLAIM_TOP, clean())),
                    put("m2", "c.jsonl", T().call("Bash", CLAIM_TOP, spilled()), harness="claude-code"),
                    put("m2", "old.jsonl", T().call("Bash", CLAIM_TOP, spilled()), mtime=1.0)]),
    }
    for m, entries in by_machine.items():
        (dest.root / "transcripts" / m / "_index.json").write_text(json.dumps({"entries": entries}), encoding="utf-8")
    rep = C.census(C.archive_sources(dest, "zak-code", 1.7e9), "2026-11-01T00:00:00")
    assert rep["controls"]["transcripts"] == 2
    assert rep["totals"]["claims"] == 2 and rep["totals"]["spilled"] == 1
    assert sorted(rep["by_machine"]) == ["m1", "m2"]
    rep = C.census(C.archive_sources(dest, "claude-code", 1.7e9), "2026-11-01T00:00:00")
    assert sorted(rep["by_machine"]) == ["m1", "m2"]  # a seat's own settings folder is Claude Code too
