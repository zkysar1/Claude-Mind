"""Tests for generation-file.py (generate-domain-goals Phases 5-6). Injected runner, temp files only."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("gf", HERE.parent / "generation-file.py")
gf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gf)


def cand(ref, verdict="VERIFIED", category="onboarding", **kw):
    return {"ref": ref, "title": f"Ship {ref}", "description": f"why {ref}", "priority": "HIGH",
            "category": category, "intended_agent": "alpha", "work_class": "feature",
            "acceptance": [f"{ref} visible in a session"], "verdict": verdict, **kw}


PACKAGE = {"raw_count": 9, "candidates": [cand("a"), cand("b", "WRONG"), cand("c", "PARTIAL", "billing"),
                                          cand("d", override_duplication="differs from g-1-2"), cand("e")]}


class Runner:
    def __init__(self, statuses=None, rc=0, missing=(), out=None, post_rc=0):
        self.statuses, self.rc, self.missing, self.out, self.post_rc = statuses or {}, rc, set(missing), out, post_rc
        self.calls, self.plan = [], None

    def __call__(self, script, *args, stdin=None, timeout=0):
        self.calls.append((script, args, stdin))
        if script == "aspirations-file-goalset.sh":
            self.plan = json.loads(Path(args[0]).read_text())
            if self.out is not None:
                return self.rc, self.out, "boom"
            goals = []
            for i, g in enumerate(self.plan["goals"], 1):
                st = self.statuses.get(g["ref"], "filed")
                row = {"ref": g["ref"], "status": st}
                if st in ("filed", "present", "landed"):
                    row["goal_id"] = f"g-310-{i:02d}"
                else:
                    row.update(error="goal_duplication_blocked", failing_checks=["title"],
                               matches=[{"goal_id": "g-9-9"}])
                goals.append(row)
            return self.rc, json.dumps({"plan_id": self.plan["plan_id"], "goals": goals}, indent=2) + "\nsummary line\n", ""
        if script == "aspirations-query.sh":
            gid = args[2]
            return 0, "[]" if gid in self.missing else json.dumps([{"id": gid}]), ""
        if script == "board-post.sh":
            return self.post_rc, "msg-77\n", ""
        raise AssertionError(script)


def test_files_survivors_up_to_the_batch_target(tmp_path):
    r = Runner()
    out = tmp_path / "goal-generation.json"
    res = gf.file_run(PACKAGE, "asp-310", "recurring_cadence:g-002-05", 3, out, run=r, today="2026-12-19")
    plan = r.plan
    assert plan["plan_id"] == "generation-2026-12-19-asp-310" and plan["aspiration"] == "asp-310"
    assert plan["defaults"] == {"participants": ["agent"], "status": "pending",
                                "origin_signal": "recurring_cadence:g-002-05"}
    assert [g["ref"] for g in plan["goals"]] == ["a", "c", "d"]
    assert plan["goals"][0]["verification"] == {"outcomes": ["a visible in a session"], "checks": []}
    assert plan["goals"][2]["override_duplication"] == "differs from g-1-2" and "verdict" not in plan["goals"][0]
    assert res["held_tier2"] == ["e"]
    assert res["counts"] == {"raw": 9, "verified": 4, "filed": 3, "refused": 0, "tier2": 1}
    assert res["lanes"] == ["billing", "onboarding"] and res["id_range"] == "g-310-01..g-310-03"
    assert res["goalset_rc"] == 0


def test_refusals_are_reported_with_matches(tmp_path):
    r = Runner(statuses={"c": "refused"}, rc=4)
    res = gf.file_run(PACKAGE, "asp-310", "user_directive", 3, tmp_path / "p.json", run=r)
    assert res["refused"] == [{"ref": "c", "status": "refused", "failing_checks": ["title"],
                               "matches": [{"goal_id": "g-9-9"}], "error": "goal_duplication_blocked"}]
    assert res["counts"]["filed"] == 2 and res["goalset_rc"] == 4


def test_readback_names_missing_ids(tmp_path):
    r = Runner(missing={"g-310-02"})
    res = gf.file_run(PACKAGE, "asp-310", "user_directive", 3, tmp_path / "p.json", run=r)
    assert res["readback"] == {"sampled": ["g-310-01", "g-310-02", "g-310-03"], "missing": ["g-310-02"]}
    full = [c for c in r.calls if c[0] == "aspirations-query.sh"][0][1]
    assert full == ("--goal-field", "id", "g-310-01", "--full")


def test_package_is_persisted_and_announced(tmp_path):
    out = tmp_path / "temp" / "goal-generation-2026-12-19.json"
    r = Runner()
    res = gf.file_run(PACKAGE, "asp-310", "user_directive", 3, out, run=r, note="Killed b: already exists.")
    saved = json.loads(out.read_text())
    assert saved["result"]["filed"] == res["filed"] and [c["ref"] for c in saved["tier2"]] == ["e"]
    assert res["announcement"].splitlines()[0] == ("Goal generation: 9 raw -> 4 verified -> 3 filed "
                                                   "(0 refused by the duplication gate, 1 held as tier 2).")
    assert "Killed b: already exists." in res["announcement"]
    posted = gf.announce(out, run=r)
    assert posted == {"posted": True, "rc": 0, "output": "msg-77"}
    post = [c for c in r.calls if c[0] == "board-post.sh"][0]
    assert post[1] == ("--channel", "coordination", "--type", "status", "--tags", "product,generation")
    assert post[2].startswith("Goal generation:")


def test_dry_run_reads_nothing_back(tmp_path):
    r = Runner(statuses={"a": "would-file", "c": "would-file", "d": "would-file"})
    res = gf.file_run(PACKAGE, "asp-310", "user_directive", 3, tmp_path / "p.json", run=r, dry_run=True)
    assert "--dry-run" in [c for c in r.calls if c[0] == "aspirations-file-goalset.sh"][0][1]
    assert res["filed"] == [] and res["refused"] == [] and res["readback"]["sampled"] == []


def test_unreadable_goalset_answer_raises(tmp_path):
    with pytest.raises(RuntimeError):
        gf.file_run(PACKAGE, "asp-310", "user_directive", 3, tmp_path / "p.json", run=Runner(rc=1, out="plan invalid"))


def test_bad_package_is_refused(tmp_path):
    with pytest.raises(ValueError):
        gf.file_run({"candidates": "nope"}, "asp-1", "user_directive", 3, tmp_path / "p.json", run=Runner())


def test_announce_is_fail_soft(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"result": {}}))
    assert gf.announce(p, run=Runner())["posted"] is False
    p.write_text(json.dumps({"result": {"announcement": "x"}}))
    assert gf.announce(p, run=Runner(post_rc=1))["posted"] is False
    assert gf.main(["announce", "--package-out", str(tmp_path / "missing.json")]) == 0
