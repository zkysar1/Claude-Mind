"""Tests for the knowledge-model baseline ratchet ().

The recorder's file name has hyphens, so it is loaded by path. Every test points BASELINES_PATH at a
tmp file, so none reads or writes the real baseline store.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import knowledge_model_census as kmc  # noqa: E402

_spec = importlib.util.spec_from_file_location("knowledge_model_ratchet", SCRIPTS / "knowledge-model-ratchet.py")
ratchet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ratchet)
_REAL_UNLANDED, _REAL_HEAD = ratchet._unlanded, ratchet._head
FUZZY, AS_ZERO = ratchet.FUZZY, ratchet.AS_ZERO


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Each test writes a tmp baseline file, on a tree that counts as landed, as box-a."""
    monkeypatch.setattr(ratchet, "BASELINES_PATH", tmp_path / "audit-baselines.yaml")
    monkeypatch.setattr(ratchet, "_unlanded", lambda root=None: [])
    commits = {"HEAD": "abc123", "origin/main": "main456"}
    monkeypatch.setattr(ratchet, "_head", lambda root=None, ref="HEAD": commits[ref])
    monkeypatch.setattr(ratchet, "box_name", lambda: "box-a")
    monkeypatch.delenv("VERIFY_LEARNING_DRIFT_HARD_GATE", raising=False)
    # One tick per run: two rows written in the same second would leave "this box's newest row" ambiguous.
    clock = iter("2026-12-14T10:%02d:00" % minute for minute in range(60))
    monkeypatch.setattr(ratchet, "_now", lambda: next(clock))


def _reading(fuzzy, as_zero):
    return {"counts": {FUZZY: fuzzy, AS_ZERO: as_zero},
            "sites": {FUZZY: ["s:%d" % i for i in range(fuzzy)], AS_ZERO: ["r:%d" % i for i in range(as_zero)]},
            "population": {"files_scanned": 3, "lines_naming_the_node_finder": 9,
                           "lines_passing_text_to_the_node_finder": 7, "reads_of_the_confidence_key": 4},
            "reported_only": {"computed_as_zero_sites": ["t:1"]}}


def _run(monkeypatch, capsys, fuzzy, as_zero, *argv):
    monkeypatch.setattr(ratchet, "_measure", lambda root=None: _reading(fuzzy, as_zero))
    rc = ratchet.main(["--json", *argv])
    return rc, json.loads(capsys.readouterr().out)


def _stored():
    path = ratchet.BASELINES_PATH
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None


def _checkout(tmp_path, fuzzy=True, display=True, finder=True, mention=True):
    """A throwaway checkout with one planted line of each kind the two scans read."""
    root = tmp_path / "checkout"
    skill = root / ".claude" / "skills" / "x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    lines = []
    if finder:
        lines.append('Bash: tree-find-node.sh --text "{topic}" --top 1')
    if fuzzy:
        lines.append('Bash: tree-find-node.sh --text "{goal.category}" --leaf-only --top 1')
    skill.write_text("\n".join(lines + ["Calls: tree-find-node.sh, tree-update.sh"]) + "\n", encoding="utf-8")
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "retrieve.py").write_text(
        ('out = {"confidence": node.get("confidence", 0)}\n' if display else "")
        + ('shown = node.get("confidence")\n' if mention else "plain = 1\n"), encoding="utf-8")
    (scripts / "tree_match.py").write_text(
        'score += (node.get("confidence") or 0) * weight\n' if mention else "plain = 2\n", encoding="utf-8")
    return root


def _git(repo, *args):
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(repo, message):
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false",
         "commit", "-q", "--no-verify", "-m", message)


def _repo(tmp_path):
    """The fixture checkout, committed, with its origin/main ref at HEAD: a landed tree."""
    root = _checkout(tmp_path)
    (root / "notes").mkdir()
    (root / "notes" / "outside.md").write_text("not under a scanned directory\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "core.autocrlf", "false")
    _commit(root, "seed")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


# ---- what is measured ------------------------------------------------------------------------------

def test_measure_counts_one_planted_site_of_each_kind(tmp_path):
    assert ratchet._measure(_checkout(tmp_path)) == {
        "counts": {FUZZY: 1, AS_ZERO: 1},
        "sites": {FUZZY: [".claude/skills/x/SKILL.md:2"], AS_ZERO: ["core/scripts/retrieve.py:1"]},
        "population": {"files_scanned": 3, "lines_naming_the_node_finder": 3,
                       "lines_passing_text_to_the_node_finder": 2, "reads_of_the_confidence_key": 3},
        "reported_only": {"computed_as_zero_sites": ["core/scripts/tree_match.py:1"]},
    }


def test_measure_reads_zero_once_both_sites_are_gone_and_still_proves_it_read(tmp_path):
    got = ratchet._measure(_checkout(tmp_path, fuzzy=False, display=False))
    assert got["counts"] == {FUZZY: 0, AS_ZERO: 0}
    assert got["population"]["lines_passing_text_to_the_node_finder"] == 1
    assert got["population"]["reads_of_the_confidence_key"] == 2


def test_measure_refuses_a_scan_where_no_line_passes_text_to_the_finder(tmp_path):
    """One line still NAMES the finder (the Calls line): naming it is not calling it."""
    with pytest.raises(kmc.Unreadable, match="blind"):
        ratchet._measure(_checkout(tmp_path, fuzzy=False, finder=False))


def test_measure_refuses_emitter_files_that_never_read_the_confidence_key(tmp_path):
    with pytest.raises(kmc.Unreadable, match="blind"):
        ratchet._measure(_checkout(tmp_path, display=False, mention=False))


def test_measure_refuses_a_checkout_missing_an_emitter_file(tmp_path):
    root = _checkout(tmp_path)
    (root / "core" / "scripts" / "tree_match.py").unlink()
    with pytest.raises(kmc.Unreadable, match="missing"):
        ratchet._measure(root)


def test_measure_reads_this_checkout():
    """The control on the real tree. The counts move as the plan lands, so only their presence is pinned."""
    got = ratchet._measure()
    assert set(got["counts"]) == set(ratchet.RATCHETS)
    assert got["population"]["lines_passing_text_to_the_node_finder"] > 0
    assert got["population"]["reads_of_the_confidence_key"] > 0


def test_the_key_names_are_pinned():
    """Renaming a key orphans its stored history, so the names are spelled out here."""
    assert set(ratchet.RATCHETS) == {"knowledge_model_fuzzy_category_sites",
                                     "knowledge_model_confidence_as_zero_sites"}


def test_a_blind_scan_exits_2_and_writes_nothing(monkeypatch, capsys):
    def blind(root=None):
        raise kmc.Unreadable("no line passes --text to the node finder in 3 files: the scan is blind, not clean")

    monkeypatch.setattr(ratchet, "_measure", blind)
    assert ratchet.main(["--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the scan is blind, not clean" in captured.err
    assert not ratchet.BASELINES_PATH.exists()


def test_without_a_meta_path_a_recording_run_exits_2_and_a_dry_run_still_reports(monkeypatch, capsys):
    monkeypatch.setattr(ratchet, "BASELINES_PATH", None)
    monkeypatch.setattr(ratchet, "_measure", lambda root=None: _reading(10, 1))
    assert ratchet.main(["--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "no META path" in captured.err
    assert ratchet.main(["--json", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "dry-run"


def test_the_module_loads_where_no_meta_path_is_configured(monkeypatch):
    import _paths
    monkeypatch.setattr(_paths, "META_DIR", None)
    spec = importlib.util.spec_from_file_location("knowledge_model_ratchet_no_meta",
                                                  SCRIPTS / "knowledge-model-ratchet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.BASELINES_PATH is None


def test_head_reads_the_commit_of_the_ref_it_is_asked_for(tmp_path):
    root = _repo(tmp_path)
    here = _git(root, "rev-parse", "HEAD")
    ahead = _git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "one commit ahead")
    _git(root, "update-ref", "refs/remotes/origin/main", ahead)
    assert ahead and ahead != here
    assert (_REAL_HEAD(root), _REAL_HEAD(root, "origin/main")) == (here, ahead)
    assert _REAL_HEAD(root, "refs/heads/no-such-branch") is None


# ---- verdicts and what is written -------------------------------------------------------------------

def test_the_verdict_walk_seeds_holds_refuses_to_rise_and_ratchets(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "seeded"
    assert {key: got["verdict"] for key, got in out["keys"].items()} == {FUZZY: "seeded", AS_ZERO: "seeded"}
    assert all(got["recorded"] for got in out["keys"].values())

    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "stable"
    assert not any(got["recorded"] for got in out["keys"].values())
    assert out["message"] == "every reading is unchanged for this box; nothing was written"

    rc, out = _run(monkeypatch, capsys, 12, 1)
    assert rc == 0 and out["verdict"] == "regressed"
    assert (out["keys"][FUZZY]["verdict"], out["keys"][FUZZY]["baseline"], out["keys"][FUZZY]["recorded"]) \
        == ("regressed", 10, True)
    assert (out["keys"][AS_ZERO]["verdict"], out["keys"][AS_ZERO]["recorded"]) == ("stable", False)

    rc, out = _run(monkeypatch, capsys, 4, 0)
    assert rc == 0 and out["verdict"] == "ratcheted"
    stored = _stored()
    assert stored[FUZZY]["baseline"] == 4 and stored[FUZZY]["last_verdict"] == "ratcheted"
    assert [row["drift_total"] for row in stored[FUZZY]["history"]] == [10, 12, 4]
    assert [row["verdict"] for row in stored[FUZZY]["history"]] == ["seeded", "regressed", "ratcheted"]
    assert stored[AS_ZERO]["baseline"] == 0
    assert [row["drift_total"] for row in stored[AS_ZERO]["history"]] == [1, 0]


def test_an_unchanged_reading_leaves_the_file_untouched(monkeypatch, capsys):
    _run(monkeypatch, capsys, 10, 1)
    before, written_at = ratchet.BASELINES_PATH.read_bytes(), ratchet.BASELINES_PATH.stat().st_mtime_ns
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "stable"
    assert ratchet.BASELINES_PATH.read_bytes() == before
    assert ratchet.BASELINES_PATH.stat().st_mtime_ns == written_at


def test_both_keys_land_in_one_locked_write_beside_another_lane(monkeypatch, capsys):
    ratchet.BASELINES_PATH.write_text(yaml.safe_dump({"another_lane": {"baseline": 7, "history": []}}),
                                      encoding="utf-8")
    calls, real = [], ratchet.locked_modify_yaml

    def spy(path, modifier, **kwargs):
        calls.append((path, kwargs))
        return real(path, modifier, **kwargs)

    monkeypatch.setattr(ratchet, "locked_modify_yaml", spy)
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "seeded"
    assert calls == [(ratchet.BASELINES_PATH, {"initial": {}, "skip_if_unchanged": True})]
    stored = _stored()
    assert stored["another_lane"] == {"baseline": 7, "history": []}
    for key, count in ((FUZZY, 10), (AS_ZERO, 1)):
        assert stored[key] == {
            "baseline": count, "scope": ratchet.SCOPE, "last_recorded": "2026-12-14T10:00:00",
            "last_verdict": "seeded",
            "history": [{"recorded_at": "2026-12-14T10:00:00", "drift_total": count, "verdict": "seeded",
                         "hostname": "box-a", "breakdown": {"head": "main456", "dirty": 0}}],
        }


def test_a_second_box_records_its_first_reading_at_the_same_count(monkeypatch, capsys):
    _run(monkeypatch, capsys, 10, 1)
    monkeypatch.setattr(ratchet, "box_name", lambda: "box-b")
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "stable"
    assert all(got["recorded"] for got in out["keys"].values())
    assert [row["hostname"] for row in _stored()[FUZZY]["history"]] == ["box-a", "box-b"]


def test_a_box_whose_count_did_not_move_writes_no_row_after_a_peer_lowered_the_floor(monkeypatch, capsys):
    _run(monkeypatch, capsys, 10, 1)  # box-a seeds
    monkeypatch.setattr(ratchet, "box_name", lambda: "box-b")
    _run(monkeypatch, capsys, 4, 0)  # box-b, on a newer tree, lowers both floors
    before = ratchet.BASELINES_PATH.read_bytes()
    monkeypatch.setattr(ratchet, "box_name", lambda: "box-a")
    rc, out = _run(monkeypatch, capsys, 10, 1)  # box-a has not pulled: the count of its own last row
    assert rc == 0 and out["verdict"] == "regressed"
    assert not any(got["recorded"] for got in out["keys"].values())
    assert ratchet.BASELINES_PATH.read_bytes() == before


def test_history_keeps_the_last_fifty_rows(monkeypatch, capsys):
    old = [{"recorded_at": "2026-11-01T00:%02d:00" % i, "drift_total": 10, "verdict": "stable",
            "hostname": "box-z"} for i in range(50)]
    ratchet.BASELINES_PATH.write_text(yaml.safe_dump({FUZZY: {"baseline": 10, "history": old}}), encoding="utf-8")
    _run(monkeypatch, capsys, 10, 1)
    history = _stored()[FUZZY]["history"]
    assert len(history) == 50
    assert history[0] == old[1] and history[-1]["hostname"] == "box-a"


def test_history_keeps_the_newest_fifty_rows_when_a_merge_left_them_out_of_time_order(monkeypatch, capsys):
    """A cross-box merge stores the union in content order, so the tail of the list is not the newest rows."""
    rows = [{"recorded_at": "2026-11-01T00:%02d:00" % i, "drift_total": 10, "verdict": "stable",
             "hostname": "box-z"} for i in range(50)]
    merged = rows[25:] + rows[:25]
    ratchet.BASELINES_PATH.write_text(yaml.safe_dump({FUZZY: {"baseline": 10, "history": merged}}), encoding="utf-8")
    _run(monkeypatch, capsys, 10, 1)
    history = _stored()[FUZZY]["history"]
    assert len(history) == 50 and history[-1]["hostname"] == "box-a"
    assert rows[0] not in history and all(row in history for row in rows[1:])


def test_a_recorded_row_names_the_origin_main_commit_it_describes(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and (out["head"], out["origin_main"]) == ("abc123", "main456")
    for key in ratchet.RATCHETS:
        assert _stored()[key]["history"][-1]["breakdown"] == {"head": "main456", "dirty": 0}


# ---- a tree its peers do not carry -------------------------------------------------------------------

def test_an_unlanded_tree_prints_its_reading_and_records_nothing(monkeypatch, capsys):
    why = "2 file(s) under the scanned directories differ from origin/main (first: core/scripts/x.py)"
    monkeypatch.setattr(ratchet, "_unlanded", lambda root=None: [why])
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    rc, out = _run(monkeypatch, capsys, 99, 9)
    assert rc == 0
    assert out["verdict"] == "unlanded" and out["unlanded"] == [why]
    assert out["message"].startswith("nothing recorded because " + why)
    assert out["current"]["counts"] == {FUZZY: 99, AS_ZERO: 9}
    assert {got["verdict"] for got in out["keys"].values()} == {"unlanded"}
    assert not any(got["recorded"] for got in out["keys"].values())
    assert not ratchet.BASELINES_PATH.exists()


def test_an_unlanded_tree_cannot_move_a_stored_baseline(monkeypatch, capsys):
    _run(monkeypatch, capsys, 10, 1)
    before = ratchet.BASELINES_PATH.read_bytes()
    monkeypatch.setattr(ratchet, "_unlanded", lambda root=None: ["1 untracked file(s) sit in the scanned directories"])
    rc, out = _run(monkeypatch, capsys, 3, 0)
    assert rc == 0 and out["verdict"] == "unlanded"
    assert out["keys"][FUZZY]["baseline"] == 10 and out["keys"][FUZZY]["current"] == 3
    assert ratchet.BASELINES_PATH.read_bytes() == before


def test_an_unlanded_tree_above_the_stored_floor_reads_regressed_and_records_nothing(monkeypatch, capsys):
    _run(monkeypatch, capsys, 10, 1)
    before = ratchet.BASELINES_PATH.read_bytes()
    why = "1 file(s) under the scanned directories differ from origin/main (first: core/scripts/x.py)"
    monkeypatch.setattr(ratchet, "_unlanded", lambda root=None: [why])
    rc, out = _run(monkeypatch, capsys, 12, 1)
    assert rc == 0 and out["verdict"] == "regressed" and out["unlanded"] == [why]
    assert out["message"].startswith("1 of 2 count(s) sit above the stored floor on this tree "
                                     "(knowledge_model_fuzzy_category_sites); nothing recorded because " + why)
    got = out["keys"][FUZZY]
    assert (got["verdict"], got["baseline"], got["current"], got["recorded"]) == ("regressed", 10, 12, False)
    assert got["message"].startswith("WARN: grew from baseline 10 to 12 (+2)")
    assert got["message"].endswith(" Nothing was written.")
    assert out["keys"][AS_ZERO]["verdict"] == "unlanded"  # at its floor: no failure, and no write
    assert ratchet.main([]) == 0
    assert capsys.readouterr().out.startswith("[knowledge-model-ratchet] REGRESSED: 1 of 2 count(s) sit above")
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    assert _run(monkeypatch, capsys, 12, 1)[0] == 1
    rc, out = _run(monkeypatch, capsys, 12, 1, "--dry-run")  # a dry run only reports
    assert rc == 0 and out["verdict"] == "dry-run" and out["keys"][FUZZY]["verdict"] == "dry-run"
    assert ratchet.BASELINES_PATH.read_bytes() == before


def test_an_unlanded_tree_that_cannot_read_its_floor_exits_2_and_a_dry_run_still_reports(monkeypatch, capsys):
    ratchet.BASELINES_PATH.write_text("knowledge_model_fuzzy_category_sites: [10\n", encoding="utf-8")
    before = ratchet.BASELINES_PATH.read_bytes()
    monkeypatch.setattr(ratchet, "_unlanded", lambda root=None: ["1 untracked file(s) sit in the scanned directories"])
    monkeypatch.setattr(ratchet, "_measure", lambda root=None: _reading(12, 1))
    assert ratchet.main(["--json"]) == 2
    printed = capsys.readouterr()
    assert printed.out == "" and "could not be read" in printed.err
    rc, out = _run(monkeypatch, capsys, 12, 1, "--dry-run")
    assert rc == 0 and out["keys"][FUZZY]["baseline"] is None
    assert ratchet.BASELINES_PATH.read_bytes() == before


def test_unlanded_is_empty_for_the_tree_at_origin_main_whatever_changes_outside_the_scan(tmp_path):
    root = _repo(tmp_path)
    assert _REAL_UNLANDED(root) == []
    (root / "notes" / "outside.md").write_text("changed, and not scanned\n", encoding="utf-8")
    (root / "notes" / "new.md").write_text("untracked, and not scanned\n", encoding="utf-8")
    assert _REAL_UNLANDED(root) == []
    assert _REAL_HEAD(root) == _git(root, "rev-parse", "HEAD")


def test_unlanded_names_a_changed_scanned_file(tmp_path):
    root = _repo(tmp_path)
    (root / "core" / "scripts" / "retrieve.py").write_text("changed = 1\n", encoding="utf-8")
    reasons = _REAL_UNLANDED(root)
    assert len(reasons) == 1
    assert reasons[0] == ("1 file(s) under the scanned directories differ from origin/main "
                          "(first: core/scripts/retrieve.py)")


def test_unlanded_names_a_commit_origin_main_does_not_carry(tmp_path):
    root = _repo(tmp_path)
    (root / ".claude" / "skills" / "x" / "SKILL.md").write_text("rewritten\n", encoding="utf-8")
    _commit(root, "local only")
    reasons = _REAL_UNLANDED(root)
    assert len(reasons) == 1 and ".claude/skills/x/SKILL.md" in reasons[0]


def test_unlanded_names_an_untracked_file_in_a_scanned_directory(tmp_path):
    root = _repo(tmp_path)
    (root / "core" / "scripts" / "new_helper.py").write_text("x = 1\n", encoding="utf-8")
    reasons = _REAL_UNLANDED(root)
    assert reasons == ["1 untracked file(s) sit in the scanned directories (first: core/scripts/new_helper.py)"]


def test_unlanded_treats_an_origin_main_it_cannot_read_as_unlanded(tmp_path):
    root = _repo(tmp_path)
    _git(root, "update-ref", "-d", "refs/remotes/origin/main")
    reasons = _REAL_UNLANDED(root)
    assert len(reasons) == 1 and reasons[0].startswith("git could not compare this tree with origin/main")


# ---- a write that does not land ---------------------------------------------------------------------

def test_a_write_that_fails_after_the_modifier_ran_reports_error_for_every_key(monkeypatch, capsys):
    def failing(path, modifier, **kwargs):
        modifier({})  # the modifier fills its report, and then the write is lost
        raise OSError("disk full")

    monkeypatch.setattr(ratchet, "locked_modify_yaml", failing)
    monkeypatch.setattr(ratchet, "_measure", lambda root=None: _reading(10, 1))
    rc = ratchet.main(["--json"])
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert rc == 2 and out["verdict"] == "error"
    assert "nothing was persisted" in out["message"] and "disk full" in out["message"]
    for key in ratchet.RATCHETS:
        got = out["keys"][key]
        assert (got["verdict"], got["baseline"], got["recorded"]) == ("error", None, False)
        assert "the computed verdict was 'seeded'; it did NOT take effect" in got["message"]
    assert "could not persist baseline" in captured.err
    assert not ratchet.BASELINES_PATH.exists()


def test_a_lock_that_fails_before_the_modifier_ran_still_reports_every_key(monkeypatch, capsys):
    def failing(path, modifier, **kwargs):
        raise TimeoutError("lock busy")

    monkeypatch.setattr(ratchet, "locked_modify_yaml", failing)
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 2 and out["verdict"] == "error"
    assert {key: got["message"] for key, got in out["keys"].items()} == {
        FUZZY: "nothing was persisted", AS_ZERO: "nothing was persisted"}


def test_a_retried_modifier_reports_only_its_last_attempt(monkeypatch, capsys):
    """The lock's conflict retry calls the modifier again with a fresher file (guard-2544)."""
    def retrying(path, modifier, **kwargs):
        modifier({})  # attempt 1: no baseline yet, so both keys read seeded
        modifier({FUZZY: {"baseline": 3, "history": []},  # attempt 2: a peer wrote in between
                  AS_ZERO: {"baseline": 1, "history": [{"recorded_at": "2026-12-01T00:00:00", "drift_total": 1,
                                                        "verdict": "seeded", "hostname": "box-a"}]}})

    monkeypatch.setattr(ratchet, "locked_modify_yaml", retrying)
    rc, out = _run(monkeypatch, capsys, 10, 1)
    assert rc == 0 and out["verdict"] == "regressed"
    assert set(out["keys"]) == set(ratchet.RATCHETS)
    assert (out["keys"][FUZZY]["verdict"], out["keys"][FUZZY]["baseline"]) == ("regressed", 3)
    assert (out["keys"][AS_ZERO]["verdict"], out["keys"][AS_ZERO]["recorded"]) == ("stable", False)


# ---- flags, exit codes, the report -------------------------------------------------------------------

def test_a_dry_run_writes_nothing_and_does_not_ask_git(monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise AssertionError("a dry run must neither compare the tree nor write")

    monkeypatch.setattr(ratchet, "_unlanded", refuse)
    monkeypatch.setattr(ratchet, "locked_modify_yaml", refuse)
    rc, out = _run(monkeypatch, capsys, 10, 1, "--dry-run")
    assert rc == 0 and out["verdict"] == "dry-run" and out["unlanded"] == []
    assert out["message"] == "nothing was written (dry run)"
    got = out["keys"][FUZZY]
    assert (got["verdict"], got["baseline"], got["current"], got["recorded"]) == ("dry-run", None, 10, False)
    assert not ratchet.BASELINES_PATH.exists()


def test_a_dry_run_shows_the_stored_baseline(monkeypatch, capsys):
    ratchet.BASELINES_PATH.write_text(yaml.safe_dump({FUZZY: {"baseline": 12, "history": []}}), encoding="utf-8")
    before = ratchet.BASELINES_PATH.read_bytes()
    rc, out = _run(monkeypatch, capsys, 10, 1, "--dry-run")
    assert rc == 0
    assert out["keys"][FUZZY]["message"] == "current=10 prior_baseline=12 (no write)"
    assert out["keys"][AS_ZERO]["message"] == "current=1 prior_baseline=None (no write)"
    assert ratchet.BASELINES_PATH.read_bytes() == before


def test_the_hard_gate_exits_1_on_a_regression_and_on_nothing_else(monkeypatch, capsys):
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    assert _run(monkeypatch, capsys, 10, 1)[0] == 0  # seeded
    assert _run(monkeypatch, capsys, 10, 1)[0] == 0  # stable
    rc, out = _run(monkeypatch, capsys, 10, 2)
    assert rc == 1 and out["verdict"] == "regressed"
    assert _stored()[AS_ZERO]["baseline"] == 1  # the floor did not rise
    rc, out = _run(monkeypatch, capsys, 9, 1)
    assert rc == 0 and out["verdict"] == "ratcheted"


def test_the_text_report_names_each_key_and_what_is_not_ratcheted(monkeypatch, capsys):
    monkeypatch.setattr(ratchet, "_measure", lambda root=None: _reading(10, 1))
    assert ratchet.main([]) == 0
    text = capsys.readouterr().out
    assert text.startswith("[knowledge-model-ratchet] SEEDED: 2 of 2 reading(s) recorded")
    assert "  knowledge_model_fuzzy_category_sites: SEEDED current=10 baseline=10 recorded=yes" in text
    assert "  knowledge_model_confidence_as_zero_sites: SEEDED current=1 baseline=1 recorded=yes" in text
    assert "  not ratcheted: 1 read(s) compute with an unknown confidence as 0" in text
    assert ("  read from abc123: 3 files scanned, 7 lines passing --text to the node finder (9 naming it), "
            "4 reads of the confidence key") in text


def test_the_shell_wrapper_runs_a_dry_run_over_this_checkout(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("no bash on PATH")
    env = dict(os.environ)
    env.update({"MIND_WORLD": tmp_path.as_posix(), "MIND_META": (tmp_path / "meta").as_posix(),
                "STORAGE_BACKEND": "local"})
    wrapper = (SCRIPTS / "knowledge-model-ratchet.sh").as_posix()
    proc = subprocess.run([bash, wrapper, "--dry-run", "--json"], env=env, capture_output=True, text=True,
                          timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["verdict"] == "dry-run"
    assert set(out["keys"]) == set(ratchet.RATCHETS)
    assert not (tmp_path / "meta" / "audit-baselines.yaml").exists()
