"""Tests for tree-accounting-ratchet — the tree accounting census as an advisory ratchet.

The measurement itself (which tree files are accounted) is pinned in
test_tree_body_presence_audit.py. These tests pin what the ratchet adds on top: the
verdict sequence against a one-way floor, the refusal to record an untrusted reading,
and the FRESH / REGISTERED STUB lines that a stable count can hide. The persist-failure
contract is pinned with the rest of the family in test_ratchet_persist_failure_family.py.

`_measure` and `_deletion_check` are stubbed, so no store, daemon or real baseline file
is touched.
"""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "_tree_accounting_ratchet", SCRIPTS / "tree-accounting-ratchet.py")
tar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tar)


def _reading(unaccounted=(), registered_tombstone=(), fresh=(), unlinked=(), unlinked_why=None):
    reading = {"unaccounted": list(unaccounted),
               "registered_tombstone": list(registered_tombstone),
               "fresh": list(fresh), "fresh_hours": 48,
               "breakdown": {"tombstone": 1416, "receipt": 2, "archive": 3, "retired_key": 1},
               "unlinked": list(unlinked), "unlinked_why": unlinked_why}
    reading["total"] = len(reading["unaccounted"]) + len(reading["registered_tombstone"])
    return reading


def _setup(monkeypatch, tmp_path):
    path = tmp_path / "audit-baselines.yaml"
    monkeypatch.setattr(tar, "BASELINES_PATH", path)
    monkeypatch.setattr(tar, "box_name", lambda: "box-a")
    monkeypatch.setattr(tar, "_deletion_check", lambda: {
        "verdict": "clean", "checked": 0, "in_grace": 0, "grace_minutes": 60})
    monkeypatch.delenv("VERIFY_LEARNING_DRIFT_HARD_GATE", raising=False)
    return path


def _run(monkeypatch, capsys, reading, *argv):
    monkeypatch.setattr(tar, "_measure", lambda: (reading, None))
    rc = tar.main(["--json", *argv])
    return rc, json.loads(capsys.readouterr().out)


def test_verdicts_follow_a_one_way_floor(monkeypatch, capsys, tmp_path):
    path = _setup(monkeypatch, tmp_path)
    five = _reading(unaccounted=[f"f{i}.md" for i in range(5)])
    seven = _reading(unaccounted=[f"f{i}.md" for i in range(7)])
    three = _reading(unaccounted=["f0.md", "f1.md"], registered_tombstone=["n1.md"])

    assert _run(monkeypatch, capsys, five)[1]["verdict"] == "seeded"
    assert _run(monkeypatch, capsys, five)[1]["verdict"] == "stable"
    rc, out = _run(monkeypatch, capsys, seven)
    assert (rc, out["verdict"], out["baseline"]) == (0, "regressed", 5)   # floor never rises
    out = _run(monkeypatch, capsys, three)[1]
    assert (out["verdict"], out["baseline"], out["current"]) == ("ratcheted", 3, 3)

    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[tar.KEY]
    assert entry["baseline"] == 3 and entry["last_verdict"] == "ratcheted"
    assert [r["drift_total"] for r in entry["history"]] == [5, 5, 7, 3]
    assert entry["history"][-1]["hostname"] == "box-a"
    assert entry["history"][-1]["breakdown"]["registered_tombstone"] == 1


def test_an_untrusted_reading_records_nothing(monkeypatch, capsys, tmp_path):
    path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(tar, "_measure", lambda: (None, "the registry baseline degraded: x"))
    assert tar.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "skipped" and "degraded" in out["message"]
    assert not path.exists()


def test_dry_run_compares_but_records_nothing(monkeypatch, capsys, tmp_path):
    path = _setup(monkeypatch, tmp_path)
    _run(monkeypatch, capsys, _reading(unaccounted=["a.md"]))
    before = path.read_text(encoding="utf-8")
    out = _run(monkeypatch, capsys, _reading(unaccounted=["a.md", "b.md"]), "--dry-run")[1]
    assert out["verdict"] == "dry-run" and out["baseline"] == 1
    assert out["since"]["state"] == "worsened"
    assert path.read_text(encoding="utf-8") == before


def test_text_output_names_fresh_files_and_registered_stubs(monkeypatch, capsys, tmp_path):
    """A stable count can hide one lost node behind one archive moved out, so the
    fresh writes and registered stubs are printed whatever the verdict."""
    _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(tar, "_measure", lambda: (_reading(
        unaccounted=["a.md", "new.md"], registered_tombstone=["n1.md"], fresh=["new.md"]), None))
    assert tar.main([]) == 0
    text = capsys.readouterr().out
    assert "SEEDED: tree_unaccounted_files=3" in text
    assert "FRESH: 1 unaccounted file(s) written in the last 48h: new.md" in text
    assert "REGISTERED STUB: n1.md" in text


def test_hard_gate_fails_only_a_regression(monkeypatch, capsys, tmp_path):
    _setup(monkeypatch, tmp_path)
    _run(monkeypatch, capsys, _reading(unaccounted=["a.md"]))
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    assert _run(monkeypatch, capsys, _reading(unaccounted=["a.md"]))[0] == 0
    assert _run(monkeypatch, capsys, _reading(unaccounted=["a.md", "b.md"]))[0] == 1


def _audit_stdout(orphans):
    return json.dumps({"backend": "own-cloud", "orphans_only": True, "orphans": orphans})


def test_measure_refuses_a_degraded_or_failed_audit(monkeypatch):
    acct = {"tombstone": 2, "receipt": 0, "archive": 0, "unaccounted": ["a.md"],
            "fresh_unaccounted": [], "fresh_hours": 48, "registered_tombstone": ["n1.md"]}
    replies = {
        "ok": (0, _audit_stdout({"registry_source": "local+remote", "accounting": acct})),
        "degraded": (0, _audit_stdout({"registry_source":
                                       "local (remote registry unreadable: AccessDenied)",
                                       "accounting": acct})),
        "errored": (0, _audit_stdout({"error": "RuntimeError: SlowDown"})),
        "crashed": (1, ""),
    }
    for case, (rc, stdout) in replies.items():
        monkeypatch.setattr(tar.subprocess, "run", lambda cmd, *a, rc=rc, stdout=stdout, **k:
                            subprocess.CompletedProcess(cmd, rc, stdout, "boom"))
        reading, why = tar._measure()
        if case == "ok":
            assert why is None and reading["total"] == 2
        else:
            assert reading is None and why, case


def _present(*paths, archived=()):
    return {"verdict": "present", "checked": len(paths), "in_grace": 0, "grace_minutes": 60,
            "present": [{"path": p, "id": f"del-{i}", "deleted_at": "2026-10-20T10:00:00",
                         "by": "alpha", "last_modified": "2026-10-22 09:00:00+00:00",
                         "etag": "e", "archived_bytes": p in archived}
                        for i, p in enumerate(paths)],
            "errors": []}


def test_a_deleted_file_back_in_the_store_is_loud_and_never_moves_the_floor(
        monkeypatch, capsys, tmp_path):
    """rb-8533: a fixable danger is printed, not ratcheted. The census verdict, the
    baseline and the hard gate read the tree count alone."""
    path = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(tar, "_deletion_check", lambda: _present(
        "knowledge/tree/a.md", "knowledge/tree/b.md", archived={"knowledge/tree/a.md"}))
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    rc, out = _run(monkeypatch, capsys, _reading(unaccounted=["x.md"]))
    assert (rc, out["verdict"], out["baseline"]) == (0, "seeded", 1)
    assert out["deletion_record"]["verdict"] == "present"
    assert "deletion" not in path.read_text(encoding="utf-8")

    assert tar.main([]) == 0
    text = capsys.readouterr().out
    assert "] STABLE: tree_unaccounted_files=1" in text
    assert ("DELETED BUT PRESENT: 2 file(s) recorded deleted in world/deletions.jsonl are in "
            "the store again, 1 of them the archived bytes.") in text
    assert ("  knowledge/tree/a.md (deleted as del-0 at 2026-10-20T10:00:00Z; store copy "
            "last modified 2026-10-22 09:00:00+00:00; the archived bytes)") in text
    assert "  knowledge/tree/b.md (deleted as del-1" in text
    assert "; not provably the archived bytes)" in text
    assert "none back" not in text

    lines = tar._deletion_lines(_present(*[f"p{i}.md" for i in range(23)]))
    assert len(lines) == 22 and lines[-1] == "  ... and 3 more (--json lists every one)"


def test_a_blind_deletion_check_says_unchecked_on_every_path(monkeypatch, capsys, tmp_path):
    """guard-2113: a check that could not see never reads as clean, including when the
    census itself was skipped."""
    _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(tar, "_deletion_check", lambda: {"verdict": "blind", "why": "no store"})
    monkeypatch.setattr(tar, "_measure", lambda: (None, "the audit exited 1: boom"))
    assert tar.main([]) == 0
    text = capsys.readouterr().out
    assert "] SKIPPED:" in text
    assert "deletion record: UNCHECKED (no store) -- blind, not clean" in text

    monkeypatch.setattr(tar, "_measure", lambda: (_reading(unaccounted=["a.md"]), None))
    assert tar.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deletion_record"]["verdict"] == "blind"

    unanswered = {"verdict": "blind", "checked": 2, "present": [],
                  "errors": [{"path": "a.md", "error": "TimeoutError"}] * 2}
    assert tar._deletion_lines(unanswered) == [
        "deletion record: UNCHECKED (2 HEAD(s) went unanswered) -- blind, not clean"]
    assert tar._deletion_lines({"verdict": "clean", "checked": 4, "in_grace": 1,
                                "grace_minutes": 60, "record_in_store": True}) == [
        "deletion record: 4 recorded delete(s) checked in the store, none back; "
        "1 inside the 60-min grace"]
    assert tar._deletion_lines({"verdict": "clean", "checked": 0, "in_grace": 0,
                                "record_in_store": False}) == [
        "deletion record: 0 recorded delete(s) checked in the store, none back; "
        "the store holds no deletions.jsonl yet"]
    # n/a is neither clean nor blind: a box with no store records no delete
    assert tar._deletion_lines({"verdict": "n/a", "why": "no own-cloud store backend"}) == [
        "deletion record: n/a (no own-cloud store backend)"]


def test_deletion_check_takes_the_report_or_says_why_there_is_none(monkeypatch):
    """Every verdict world-delete --check reports comes back as is, whatever its exit
    code (1 present, 6 blind). No report at all is blind, with the child's own words."""
    seen = []
    replies = {
        "clean": (0, json.dumps({"verdict": "clean", "checked": 3})),
        "present": (1, json.dumps({"verdict": "present", "present": []})),
        "blind": (6, json.dumps({"verdict": "blind", "why": "no store"})),
        "usage": (2, ""),
        "no-verdict": (0, json.dumps({"checked": 3})),
        "not-json": (0, "Traceback (most recent call last)"),
    }
    for case, (rc, stdout) in replies.items():
        def fake(cmd, *a, rc=rc, stdout=stdout, **k):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, rc, stdout, "boom")
        monkeypatch.setattr(tar.subprocess, "run", fake)
        doc = tar._deletion_check()
        if case in ("clean", "present", "blind"):
            assert doc["verdict"] == case, case
        else:
            assert doc["verdict"] == "blind" and f"exited {rc}" in doc["why"], case
    assert seen[0][1:] == [str(tar.DELETE_CHECK), "--check", "--json"]
    assert tar.DELETE_CHECK.is_file()

    for exc in (OSError("no interpreter"), subprocess.TimeoutExpired("x", 900)):
        def boom(*a, exc=exc, **k):
            raise exc
        monkeypatch.setattr(tar.subprocess, "run", boom)
        doc = tar._deletion_check()
        assert doc["verdict"] == "blind" and "did not run" in doc["why"]


# ── tree_unlinked_files (): a second key, same floor, the census untouched ──

def _entries_without_time(path, key):
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[key]
    return {**{k: v for k, v in entry.items() if k != "last_recorded"},
            "history": [{k: v for k, v in r.items() if k != "recorded_at"}
                        for r in entry["history"]]}


def test_the_unlinked_key_seeds_and_ratchets_and_the_census_keeps_its_meaning(
        monkeypatch, capsys, tmp_path):
    path = _setup(monkeypatch, tmp_path)
    first = _run(monkeypatch, capsys, _reading(unaccounted=["a.md", "b.md"],
                                               unlinked=["x.md", "y.md", "z.md"]))[1]
    second = _run(monkeypatch, capsys, _reading(unaccounted=["a.md", "b.md"],
                                                unlinked=["x.md", "y.md"]))[1]
    assert (first["verdict"], second["verdict"]) == ("seeded", "stable")
    assert [r["unlinked_ratchet"]["verdict"] for r in (first, second)] == ["seeded", "ratcheted"]
    assert (second["unlinked_ratchet"]["baseline"], second["unlinked"]) == (2, ["x.md", "y.md"])
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[tar.UNLINKED_KEY]
    assert [r["drift_total"] for r in entry["history"]] == [3, 2]

    # The census entry is exactly what the same readings record with no unlinked key at all.
    alone = tmp_path / "alone"
    alone.mkdir()
    monkeypatch.setattr(tar, "BASELINES_PATH", alone / "audit-baselines.yaml")
    for _ in range(2):
        _run(monkeypatch, capsys, _reading(unaccounted=["a.md", "b.md"], unlinked_why="older audit"))
    assert tar.UNLINKED_KEY not in yaml.safe_load(tar.BASELINES_PATH.read_text(encoding="utf-8"))
    assert _entries_without_time(path, tar.KEY) == _entries_without_time(tar.BASELINES_PATH, tar.KEY)


def test_an_unseen_link_records_nothing_for_the_unlinked_key(monkeypatch, capsys, tmp_path):
    path = _setup(monkeypatch, tmp_path)
    _run(monkeypatch, capsys, _reading(unlinked=["x.md"]))
    out = _run(monkeypatch, capsys, _reading(
        unaccounted=["a.md"], unlinked=["x.md", "y.md"],
        unlinked_why="1 registered body(ies) could not be read, so a link may be unseen"))[1]
    assert out["verdict"] == "regressed"                      # the census still records
    assert out["unlinked_ratchet"]["verdict"] == "skipped"
    assert "could not be read" in out["unlinked_ratchet"]["message"]
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))[tar.UNLINKED_KEY]
    assert (entry["baseline"], len(entry["history"])) == (1, 1)


def test_measure_carries_the_link_scan_and_distrusts_an_unread_body(monkeypatch):
    acct = {"tombstone": 0, "receipt": 0, "archive": 0, "unaccounted": ["a.md"],
            "fresh_unaccounted": [], "fresh_hours": 48, "registered_tombstone": []}
    cases = {"read": ({"unlinked": ["x.md"], "link_scan_unreadable": 0}, None),
             "unread": ({"unlinked": ["x.md"], "link_scan_unreadable": 2}, "2 registered"),
             "older": ({}, "no unlinked list")}
    for case, (extra, why) in cases.items():
        stdout = _audit_stdout({"registry_source": "local", "accounting": {**acct, **extra}})
        monkeypatch.setattr(tar.subprocess, "run", lambda cmd, *a, stdout=stdout, **k:
                            subprocess.CompletedProcess(cmd, 0, stdout, ""))
        reading, untrusted = tar._measure()
        assert untrusted is None and reading["total"] == 1, case
        if why is None:
            assert (reading["unlinked"], reading["unlinked_why"]) == (["x.md"], None), case
        else:
            assert why in reading["unlinked_why"], case


def _registry_arms():
    """The `"] VERDICT:"` patterns the verify-learning check for this ratchet matches
    anywhere in its output, read from the live registry row."""
    rows = [json.loads(line) for line in (SCRIPTS.parent / "config" / "verify-learning-checks.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()]
    raw = [r["raw"] for r in rows if r.get("i") == "tree-accounting-ratchet"]
    assert len(raw) == 1, "the tree-accounting-ratchet registry row is missing or doubled"
    arms = re.findall(r'\*"(\] [A-Z]+:)"\*', raw[0])
    assert set(arms) >= {"] STABLE:", "] RATCHETED:", "] SEEDED:", "] SKIPPED:"}, arms
    return arms


def test_the_unlinked_line_never_answers_the_verify_learning_check(monkeypatch, capsys, tmp_path):
    """The check is a `case` over the WHOLE output, so a second line in the "] VERDICT:"
    shape would pass a REGRESSED census whenever this key read STABLE or SEEDED."""
    arms = _registry_arms()
    path = _setup(monkeypatch, tmp_path)
    regressed_census = _reading(unaccounted=["a.md", "b.md"])
    for prior, unlinked, why, shown in ((None, ["x.md"], None, "SEEDED"),
                                        (5, ["x.md"] * 5, None, "STABLE"),
                                        (5, ["x.md"] * 3, None, "RATCHETED"),
                                        (5, [f"u{i}.md" for i in range(12)], None, "REGRESSED"),
                                        (5, [], "older audit", "SKIPPED")):
        seeded = {tar.KEY: {"baseline": 1, "history": []}}
        if prior is not None:
            seeded[tar.UNLINKED_KEY] = {"baseline": prior, "history": []}
        path.write_text(yaml.safe_dump(seeded), encoding="utf-8")
        monkeypatch.setattr(tar, "_measure", lambda r={**regressed_census, "unlinked": unlinked,
                                                       "unlinked_why": why}: (r, None))
        assert tar.main([]) == 0
        text = capsys.readouterr().out
        assert "] REGRESSED: tree_unaccounted_files=2" in text
        assert f"{tar.UNLINKED_KEY}" in text and f": {shown}," in text
        assert not [a for a in arms if a in text], (shown, text)
    assert text.count("\nUNLINKED: ") == 0                    # skipped lists nothing
    path.write_text(yaml.safe_dump({tar.UNLINKED_KEY: {"baseline": 5, "history": []}}),
                    encoding="utf-8")
    monkeypatch.setattr(tar, "_measure", lambda: (_reading(
        unlinked=[f"u{i}.md" for i in range(12)]), None))
    tar.main([])
    lines = capsys.readouterr().out.splitlines()
    assert sum(1 for line in lines if line.startswith("UNLINKED: ")) == 10
    assert "  ... and 2 more (--json lists every one)" in lines


def test_a_failed_write_reports_error_for_both_keys(monkeypatch, capsys, tmp_path):
    """ for the second key: the modifier fills both results before the write."""
    _setup(monkeypatch, tmp_path)

    def _fails_after(path, fn, initial=None):
        fn(dict(initial or {}))
        raise OSError("disk full")

    monkeypatch.setattr(tar, "locked_modify_yaml", _fails_after)
    out = _run(monkeypatch, capsys, _reading(unaccounted=["a.md"], unlinked=["x.md"]))[1]
    link = out["unlinked_ratchet"]
    assert (out["verdict"], link["verdict"], link["baseline"]) == ("error", "error", None)
    assert "FAILED" in link["message"] and "'seeded'" in link["message"]
    out = _run(monkeypatch, capsys, _reading(unlinked_why="older audit"))[1]
    assert (out["verdict"], out["unlinked_ratchet"]["verdict"]) == ("error", "skipped")


def test_the_unlinked_key_never_trips_the_hard_gate(monkeypatch, capsys, tmp_path):
    """The hard gate waits until a metric has matured (audit-baselines.md)."""
    _setup(monkeypatch, tmp_path)
    _run(monkeypatch, capsys, _reading(unaccounted=["a.md"], unlinked=["x.md"]))
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    rc, out = _run(monkeypatch, capsys, _reading(unaccounted=["a.md"], unlinked=["x.md", "y.md"]))
    assert (rc, out["verdict"], out["unlinked_ratchet"]["verdict"]) == (0, "stable", "regressed")
