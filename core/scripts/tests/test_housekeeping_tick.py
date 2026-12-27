"""housekeeping-tick.py — hermetic unit tests (P1, 2026-08-21).

Every path is injected (guard-1039: no live daemon, no production store, no
real scratchpad, no real purge). The purge runner is stubbed with a
`python -c` that prints canned JSON; lane functions are exercised against
tmp_path fixtures; do_run's orchestration is tested with monkeypatched lanes
so it never walks the real agents tree.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_housekeeping_tick.py -q
"""
import datetime as dt
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "housekeeping_tick", SCRIPT_DIR / "housekeeping-tick.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


HK = load_mod()

CFG = {"interval_hours": 6, "shadow": True,
       "scratch_session_age_days": 14, "scratch_empty_project_age_days": 30}


def _stub_purge(payload: dict) -> list:
    """A purge-command stub: prints the canned JSON and exits 0."""
    return [sys.executable, "-c",
            f"import json; print(json.dumps({payload!r}))"]


def _age(p: Path, days: float) -> None:
    ts = time.time() - days * 86400
    import os
    for root, dirs, files in os.walk(p):
        for n in files + dirs:
            os.utime(Path(root) / n, (ts, ts))
    os.utime(p, (ts, ts))


# ── gating ──────────────────────────────────────────────────────────────────

def test_is_due_fresh_state_runs():
    assert HK.is_due({}, 6) is True


def test_is_due_recent_stamp_blocks():
    now = dt.datetime(2026, 8, 21, 12, 0, 0)
    state = {"last_run": "2026-08-21T11:00:00"}
    assert HK.is_due(state, 6, now=now) is False


def test_is_due_old_stamp_runs():
    now = dt.datetime(2026, 8, 21, 12, 0, 0)
    state = {"last_run": "2026-08-21T05:59:00"}
    assert HK.is_due(state, 6, now=now) is True


def test_is_due_garbage_stamp_runs():
    assert HK.is_due({"last_run": "not-a-timestamp"}, 6) is True


# ── config natural gate ─────────────────────────────────────────────────────

def test_load_config_missing_block_is_inert(tmp_path):
    p = tmp_path / "aspirations.yaml"
    p.write_text("temp_pressure:\n  warn_threshold: 10\n", encoding="utf-8")
    assert HK.load_config(p) is None


def test_load_config_merges_defaults(tmp_path):
    p = tmp_path / "aspirations.yaml"
    p.write_text("housekeeping_tick:\n  interval_hours: 12\n", encoding="utf-8")
    cfg = HK.load_config(p)
    assert cfg["interval_hours"] == 12
    assert cfg["shadow"] is True                       # default preserved
    assert cfg["scratch_session_age_days"] == 14


# ── lane A verdict classification ───────────────────────────────────────────

def test_lane_a_ok():
    out = HK.run_lane_a(True, purge_cmd=_stub_purge(
        {"would_purge": 3, "citation_lookup": "ok", "decisions_lookup": "ok",
         "files": ["a.log"], "stray_dirs": ["old-run"], "deletion_log": "n/a",
         "dry_run": True}))
    assert out["verdict"] == "ok"
    assert out["would_purge"] == 3
    assert out["stray_dirs"] == ["old-run"]


def test_lane_a_degraded_on_failed_citation_lookup():
    """The silent-zero guard: failed lookup => UNMEASURED, never clean."""
    out = HK.run_lane_a(True, purge_cmd=_stub_purge(
        {"would_purge": 0, "citation_lookup": "failed", "decisions_lookup": "ok",
         "dry_run": True}))
    assert out["verdict"] == "degraded"


@pytest.mark.parametrize("decisions_lookup", ["failed", "n/a", None])
def test_lane_a_degraded_unless_the_decisions_were_read(decisions_lookup):
    """Lanes 1 and 3 delete only reviewed discards; when the decision log could
    not be read they deleted nothing, so a low count is UNMEASURED."""
    payload = {"would_purge": 0, "citation_lookup": "ok", "dry_run": True}
    if decisions_lookup is not None:
        payload["decisions_lookup"] = decisions_lookup
    assert HK.run_lane_a(True, purge_cmd=_stub_purge(payload))["verdict"] == "degraded"


def test_lane_a_degraded_when_deletions_went_unrecorded():
    """Every deletion is recorded with its reason; a failed log is not ok."""
    out = HK.run_lane_a(False, purge_cmd=_stub_purge(
        {"purged": 2, "citation_lookup": "ok", "decisions_lookup": "ok",
         "deletions_logged": 0, "deletion_log": "failed", "dry_run": False}))
    assert out["verdict"] == "degraded" and out["deletion_log"] == "failed"


def test_lane_a_purge_error_on_nonzero_rc():
    out = HK.run_lane_a(True, purge_cmd=[
        sys.executable, "-c", "import sys; sys.exit(1)"])
    assert out["verdict"] == "purge-error"
    assert out["rc"] == 1


def test_lane_a_unparseable_stdout_is_error():
    out = HK.run_lane_a(True, purge_cmd=[
        sys.executable, "-c", "print('not json')"])
    assert out["verdict"] == "purge-error"


# ── lane B scratchpad GC ────────────────────────────────────────────────────

def _fixture_root(tmp_path):
    """A synthetic scratchpad: root/<slug>/ with session dirs + neighbors."""
    root = tmp_path / "claude"
    my = root / HK.project_slug()
    my.mkdir(parents=True)
    # aged, uncited session — the removable shape
    s_old = my / "aaaa1111-dead-beef-0000-000000000001"
    (s_old / "scratchpad").mkdir(parents=True)
    (s_old / "scratchpad" / "junk.txt").write_text("x", encoding="utf-8")
    _age(s_old, 20)
    # aged but CITED session — must survive
    s_cited = my / "bbbb2222-dead-beef-0000-000000000002"
    s_cited.mkdir()
    (s_cited / "evidence.txt").write_text("x", encoding="utf-8")
    _age(s_cited, 20)
    # aged with a top-level RECEIPT — must survive (Lane 3 idiom)
    s_rcpt = my / "cccc3333-dead-beef-0000-000000000003"
    s_rcpt.mkdir()
    (s_rcpt / "RECEIPT.json").write_text("{}", encoding="utf-8")
    _age(s_rcpt, 20)
    # fresh session — must survive (live sessions always have fresh mtimes)
    s_new = my / "dddd4444-dead-beef-0000-000000000004"
    s_new.mkdir()
    (s_new / "wip.txt").write_text("x", encoding="utf-8")
    # empty old project dir — removable, zero loss
    p_empty = root / "C--Some-Old-Project"
    (p_empty / "tasks").mkdir(parents=True)
    _age(p_empty, 40)
    # non-empty other project — REPORT ONLY
    p_other = root / "C--Other-Live-Project"
    p_other.mkdir()
    (p_other / "keep.txt").write_text("x" * 100, encoding="utf-8")
    _age(p_other, 40)
    return root, s_old, s_cited, s_rcpt, s_new, p_empty, p_other


def test_lane_b_shadow_reports_but_deletes_nothing(tmp_path):
    root, s_old, s_cited, s_rcpt, s_new, p_empty, p_other = _fixture_root(tmp_path)
    blob = "cite: bbbb2222-dead-beef-0000-000000000002 in a goal description"
    out = HK.run_lane_b(True, CFG, scratch_root=root, cited_blob=blob)
    assert out["empty_projects_removed_count"] == 1
    assert [d["sid"] for d in out["sessions_removed"]] == [s_old.name]
    assert out["sessions_kept_cited"] == [s_cited.name]
    assert out["sessions_kept_receipt"] == [s_rcpt.name]
    assert out["other_projects_nonempty"] == 1
    # shadow: EVERYTHING still on disk
    for p in (s_old, s_cited, s_rcpt, s_new, p_empty, p_other):
        assert p.exists(), f"shadow mode deleted {p.name}"


def test_lane_b_armed_removes_exactly_the_removable(tmp_path):
    root, s_old, s_cited, s_rcpt, s_new, p_empty, p_other = _fixture_root(tmp_path)
    blob = "cite: bbbb2222-dead-beef-0000-000000000002"
    out = HK.run_lane_b(False, CFG, scratch_root=root, cited_blob=blob)
    assert not s_old.exists(), "aged uncited session must be removed"
    assert not p_empty.exists(), "aged empty project must be removed"
    assert s_cited.exists(), "cited session must survive"
    assert s_rcpt.exists(), "receipted session must survive"
    assert s_new.exists(), "fresh session must survive"
    assert p_other.exists(), "non-empty other project is report-only"
    assert out["shadow"] is False


def test_lane_b_unreadable_blob_fails_closed(tmp_path):
    """'Unknown' and 'nothing cited' must not render identically when the
    consumer deletes on the answer — the purge Lane-2 policy, extended here."""
    root, s_old, *_ = _fixture_root(tmp_path)
    out = HK.run_lane_b(False, CFG, scratch_root=root, cited_blob=None)
    assert out["cited_blob"] == "unreadable"
    assert out["sessions_removed"] == []
    assert s_old.exists(), "fail-closed: no session deletion without the blob"
    # the zero-loss empty-project pass still ran (needs no citations)
    assert out["empty_projects_removed_count"] == 1


def test_lane_b_missing_root_skips(tmp_path):
    out = HK.run_lane_b(True, CFG, scratch_root=tmp_path / "nope", cited_blob="")
    assert out["skipped"] == "no-scratch-root"


def _default_root_env(monkeypatch, tmp_path, uid=4242):
    """Exercise Lane B's DEFAULT root: no scratch_root, no HK_SCRATCH_ROOT."""
    monkeypatch.delenv("HK_SCRATCH_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
    # : the base now resolves through _node_tmpdir(), which reads the
    # ENV in Node's order and never calls tempfile.gettempdir(). Point TMPDIR at
    # tmp_path and clear the two lower-precedence names so the base is
    # unambiguous. The gettempdir patch is KEPT deliberately: it is now inert for
    # this path, so if anything ever reverts to gettempdir() these tests still
    # pass against tmp_path rather than silently sweeping the REAL /tmp.
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.delenv("TEMP", raising=False)
    if os.name == "nt":   # Node's win32 os.tmpdir() reads TEMP, then TMP, and never TMPDIR
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setenv("TMPDIR", str(tmp_path / "tmpdir-decoy"))   # Python's order would take this one
    monkeypatch.setattr(HK.tempfile, "gettempdir", lambda: str(tmp_path))
    if uid is None:
        monkeypatch.delattr(HK.os, "getuid", raising=False)
    else:
        monkeypatch.setattr(HK.os, "getuid", lambda: uid, raising=False)


def test_lane_b_default_root_is_the_per_uid_harness_root(tmp_path, monkeypatch):
    """The harness writes <tmp>/claude-<uid> ()."""
    _default_root_env(monkeypatch, tmp_path)
    p_empty = tmp_path / "claude-4242" / "C--Some-Old-Project"
    (p_empty / "tasks").mkdir(parents=True)
    _age(p_empty, 40)

    out = HK.run_lane_b(True, CFG, cited_blob="")
    assert out["root"] == str(tmp_path / "claude-4242")
    assert "skipped" not in out
    assert out["empty_projects_removed_count"] == 1
    # Positive control: the pre-fix default root on this same layout skips.
    old = HK.run_lane_b(True, CFG, scratch_root=tmp_path / "claude", cited_blob="")
    assert old["skipped"] == "no-scratch-root"


@pytest.mark.parametrize("present, uid, want_root, want_unswept", [
    (["claude"], 4242, "claude", None),                          # older layout only
    (["claude-4242", "claude"], 4242, "claude-4242", ["claude"]),  # both: report the other
    (["claude-0"], None, "claude-0", None),                      # no getuid -> 0, as the CLI
])
def test_lane_b_default_root_resolution(tmp_path, monkeypatch, present, uid,
                                        want_root, want_unswept):
    _default_root_env(monkeypatch, tmp_path, uid=uid)
    for name in present:
        (tmp_path / name).mkdir()
    out = HK.run_lane_b(True, CFG, cited_blob="")
    assert out["root"] == str(tmp_path / want_root)
    assert "skipped" not in out
    assert out.get("unswept_roots") == (
        [str(tmp_path / n) for n in want_unswept] if want_unswept else None)


def test_lane_b_default_root_follows_claude_code_tmpdir(tmp_path, monkeypatch):
    """The CLI's tmp base is CLAUDE_CODE_TMPDIR when set, before the OS temp dir."""
    _default_root_env(monkeypatch, tmp_path)
    (tmp_path / "claude-4242").mkdir()                  # decoy under the OS temp dir
    relocated = tmp_path / "private"
    (relocated / "claude-4242").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(relocated))
    out = HK.run_lane_b(True, CFG, cited_blob="")
    assert out["root"] == str(relocated / "claude-4242")


def test_lane_b_hk_scratch_root_overrides_the_default(tmp_path, monkeypatch):
    _default_root_env(monkeypatch, tmp_path)
    (tmp_path / "claude-4242").mkdir()
    monkeypatch.setenv("HK_SCRATCH_ROOT", str(tmp_path / "explicit"))
    out = HK.run_lane_b(True, CFG, cited_blob="")
    assert out["root"] == str(tmp_path / "explicit")
    assert "root_candidates" not in out


def test_lane_b_never_adopts_another_uids_root(tmp_path, monkeypatch):
    """Lane B deletes under its root, so a claude-* glob would be a hazard."""
    _default_root_env(monkeypatch, tmp_path)
    (tmp_path / "claude-1000").mkdir()
    out = HK.run_lane_b(True, CFG, cited_blob="")
    assert out["skipped"] == "no-scratch-root"
    assert out["root"] == str(tmp_path / "claude-4242")
    assert out["root_candidates"] == [str(tmp_path / "claude-4242"),
                                      str(tmp_path / "claude")]


# ── do_run orchestration ────────────────────────────────────────────────────

def _canned_lanes(monkeypatch, lane_a):
    # Bound on purpose: an unbound do_run never calls run_lane_a (), so
    # the canned lane_a would silently not apply wherever conftest binds no agent.
    monkeypatch.setenv("MIND_AGENT", "testagent")
    monkeypatch.setattr(HK, "run_lane_a", lambda shadow, purge_cmd=None: lane_a)
    monkeypatch.setattr(HK, "run_lane_b",
                        lambda shadow, cfg, scratch_root=None, cited_blob="UNSET",
                        now=None: {"stub": True})
    monkeypatch.setattr(HK, "run_lane_c", lambda agents_root_fn=None: [])


def test_do_run_ok_files_nothing(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "ok", "would_purge": 2})
    calls = []
    rec = HK.do_run(dict(CFG), "test", investigate_fn=lambda r, d: calls.append(r),
                    log_path=tmp_path / "log.jsonl")
    assert rec["verdict"] == "ok"
    assert calls == []
    lines = (tmp_path / "log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["verdict"] == "ok"


def test_do_run_degraded_shadow_records_but_does_not_file(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "degraded", "citation_lookup": "failed"})
    calls = []
    rec = HK.do_run(dict(CFG), "test", investigate_fn=lambda r, d: calls.append(r),
                    log_path=tmp_path / "log.jsonl")
    assert rec["verdict"] == "degraded"
    assert rec["mode"] == "shadow"
    assert calls == [], "shadow mode observes; it must not file goals"


def test_do_run_degraded_armed_files_once(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "degraded", "citation_lookup": "failed"})
    cfg = dict(CFG)
    cfg["shadow"] = False
    calls = []
    rec = HK.do_run(cfg, "test",
                    investigate_fn=lambda r, d: (calls.append(r), {"filed": True})[1],
                    log_path=tmp_path / "log.jsonl")
    assert rec["mode"] == "armed"
    assert calls == ["degraded"], "armed degraded run must file exactly once"
    assert rec["investigate"] == {"filed": True}


# ── unbound ticks () ───────────────────────────────────────────────

def _lane_a_run(tmp_path, monkeypatch, agent, purge_cmd=None):
    """One ARMED do_run whose lane A, if it is ever called, fails the way the
    real purge does unbound. Returns (record, lane A calls, filings)."""
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    if agent is None:
        monkeypatch.delenv("MIND_AGENT", raising=False)
    else:
        monkeypatch.setenv("MIND_AGENT", agent)
    lane_a_calls = []
    monkeypatch.setattr(HK, "run_lane_a", lambda shadow, purge_cmd=None: (
        lane_a_calls.append(purge_cmd), {"verdict": "purge-error"})[1])
    monkeypatch.setattr(HK, "run_lane_d", lambda cfg, archive_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_e", lambda cfg: {"verdict": "ok"})
    filed = []
    rec = HK.do_run(dict(CFG, shadow=False), "test", purge_cmd=purge_cmd,
                    log_path=tmp_path / "log.jsonl",
                    investigate_fn=lambda r, d: (filed.append(r), {"filed": True})[1])
    return rec, lane_a_calls, filed


def test_do_run_unbound_skips_lane_a_and_files_nothing(tmp_path, monkeypatch, capsys):
    rec, lane_a_calls, filed = _lane_a_run(tmp_path, monkeypatch, agent=None)
    assert lane_a_calls == [], "no bound agent means no temp/ to purge"
    assert rec["verdict"] == "not-applicable-unbound"
    assert rec["lane_a"]["verdict"] == "not-applicable-unbound"
    assert rec["agent"] == "unbound"
    assert filed == [] and "investigate" not in rec
    assert "lane A verdict" not in capsys.readouterr().err


def test_do_run_unbound_skips_lane_m_and_bound_runs_it(tmp_path, monkeypatch):
    """: lane M reads the bound agent's diary, so an unbound tick must not call it."""
    calls = []
    monkeypatch.setattr(HK, "run_lane_m", lambda cfg, **k: (calls.append(1), {"verdict": "clean"})[1])
    rec, _, _ = _lane_a_run(tmp_path, monkeypatch, agent=None)
    assert calls == [] and rec["lane_m"]["verdict"] == "not-applicable-unbound"
    assert "skipped" not in rec["lane_m"], "a skip key would feed the skip-streak detector"
    rec, _, _ = _lane_a_run(tmp_path, monkeypatch, agent="zed")
    assert calls == [1] and rec["lane_m"]["verdict"] == "clean"


def test_do_run_bound_still_runs_lane_a(tmp_path, monkeypatch):
    # POSITIVE CONTROL for the test above: the same armed fixture, agent bound.
    rec, lane_a_calls, filed = _lane_a_run(tmp_path, monkeypatch, agent="testagent")
    assert lane_a_calls == [None]
    assert rec["verdict"] == "purge-error"
    assert filed == ["purge-error"]


def test_do_run_unbound_with_injected_purge_cmd_still_runs_lane_a(tmp_path, monkeypatch):
    rec, lane_a_calls, filed = _lane_a_run(tmp_path, monkeypatch, agent=None,
                                           purge_cmd=["stub-purge"])
    assert lane_a_calls == [["stub-purge"]]
    assert rec["verdict"] == "purge-error"
    assert filed == ["purge-error"]


# ── helpers ─────────────────────────────────────────────────────────────────

def test_lane_b_keeps_receipts_through_the_one_shared_predicate(tmp_path, monkeypatch):
    # Receipt keep decisions use ONE predicate (, findings B6/B7): Lane B
    # calls temp_decisions.is_receipted_dir and keeps no copy of its own. Pinned by
    # identity and by the call (rb-6371): an equal-but-separate copy agrees on every
    # name the day it is written and drifts after.
    import temp_decisions
    assert HK.temp_decisions is temp_decisions
    assert not hasattr(HK, "_has_top_receipt")
    root, s_old, s_cited, s_rcpt, s_new, p_empty, p_other = _fixture_root(tmp_path)
    real, asked = temp_decisions.is_receipted_dir, []
    monkeypatch.setattr(temp_decisions, "is_receipted_dir",
                        lambda p: asked.append(Path(p).name) or real(p))
    out = HK.run_lane_b(True, CFG, scratch_root=root, cited_blob="")
    assert out["sessions_kept_receipt"] == [s_rcpt.name]
    assert {s_old.name, s_rcpt.name} <= set(asked)


def test_receipt_predicate_shapes(tmp_path):
    import temp_decisions
    d = tmp_path / "d"
    d.mkdir()
    assert temp_decisions.is_receipted_dir(d) is False
    (d / "receipt.json").write_text("{}", encoding="utf-8")   # lowercase producer shape
    assert temp_decisions.is_receipted_dir(d) is True
    m = tmp_path / "m"
    m.mkdir()
    (m / ".archive-marker").write_text("", encoding="utf-8")  # Lane B ignored this before 
    assert temp_decisions.is_receipted_dir(m) is True


def test_receipt_predicate_not_nested(tmp_path):
    import temp_decisions
    d = tmp_path / "d"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "RECEIPT.md").write_text("x", encoding="utf-8")
    assert temp_decisions.is_receipted_dir(d) is False, "receipt must be TOP-level (Lane 3 idiom)"


def test_receipt_predicate_any_suffix_but_anchored(tmp_path):
    # RECEIPT.* is a glob, so a slugged RECEIPT.<event>.md is a receipt; the
    # single-extension regex read it as unreceipted (). The anchor
    # still rejects names that only contain the word (guard-2860).
    import temp_decisions
    cases = {"RECEIPT.worktree-cleanup-20261018.md": True, "receipt.tar.gz": True,
             "old-receipt-notes.txt": False, "receipts.csv": False, "my-receipt.json": False}
    for i, (name, want) in enumerate(cases.items()):
        d = tmp_path / f"d{i}"
        d.mkdir()
        (d / name).write_text("x", encoding="utf-8")
        assert temp_decisions.is_receipted_dir(d) is want, name


def test_project_slug_transform():
    # Windows drive path: ':' and '\' each become '-' (C:\a\b → C--a-b, the
    # harness scratchpad dir shape); POSIX absolute path keeps its leading '-'.
    assert HK.project_slug(Path(r"C:\Widgets\Acme-Repo")) == "C--Widgets-Acme-Repo"
    assert HK.project_slug(Path("/home/user/acme-repo")) == "-home-user-acme-repo"


# ── Lane D: transcript archive ──────────────────────────────────────────────

DCFG = dict(CFG, transcript_archive_interval_hours=12)

RECEIPT = {"destination": "s3://b/env/transcripts/BOX", "machine": "BOX",
           "live_files": 1060, "live_bytes": 768_000_000, "archived_count": 3,
           "archived_bytes": 4096, "unchanged_skipped": 1057, "failed_count": 0,
           "failures": [], "newly_deleted_detected": 0, "newly_deleted_sample": [],
           "index_total_entries": 1060, "by_harness": {"claude-code": 3}}


def _stub_archive(payload: dict) -> list:
    return [sys.executable, "-c",
            f"import json; print(json.dumps({payload!r}))"]


def test_lane_d_disabled_when_interval_zero(tmp_path):
    cfg = dict(CFG, transcript_archive_interval_hours=0)
    out = HK.run_lane_d(cfg, state_path=tmp_path / "s.json",
                        archive_cmd=_stub_archive(RECEIPT))
    assert out == {"verdict": "disabled"}, "0 is the operator off-switch"


def test_lane_d_absent_key_is_disabled(tmp_path):
    """A config predating this lane must not start uploading by surprise."""
    out = HK.run_lane_d(dict(CFG), state_path=tmp_path / "s.json",
                        archive_cmd=_stub_archive(RECEIPT))
    assert out["verdict"] == "disabled"


def test_lane_d_not_due_within_interval(tmp_path):
    sp = tmp_path / "s.json"
    now = dt.datetime(2026, 9, 3, 12, 0, 0)
    sp.write_text(json.dumps({"last_transcript_archive":
                              (now - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")}),
                  encoding="utf-8")
    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=_stub_archive(RECEIPT), now=now)
    assert out["verdict"] == "not-due"


def test_lane_d_due_runs_and_stamps(tmp_path):
    sp = tmp_path / "s.json"
    now = dt.datetime(2026, 9, 3, 12, 0, 0)
    sp.write_text(json.dumps({"last_run": "keep-me", "last_transcript_archive":
                              (now - dt.timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%S")}),
                  encoding="utf-8")
    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=_stub_archive(RECEIPT), now=now)
    assert out["verdict"] == "ok"
    assert out["archived_count"] == 3 and out["unchanged_skipped"] == 1057
    st = json.loads(sp.read_text(encoding="utf-8"))
    assert st["last_transcript_archive"] == "2026-09-03T12:00:00"
    assert st["last_run"] == "keep-me", "must merge, never clobber the tick stamp"


def test_lane_d_partial_still_stamps(tmp_path):
    sp = tmp_path / "s.json"
    r = dict(RECEIPT, failed_count=2, failures=[{"key": "a"}, {"key": "b"}])
    out = HK.run_lane_d(DCFG, state_path=sp, archive_cmd=_stub_archive(r))
    assert out["verdict"] == "partial" and len(out["failures"]) == 2
    assert json.loads(sp.read_text(encoding="utf-8"))["last_transcript_archive"]


def test_lane_d_timeout_does_not_stamp(tmp_path, monkeypatch):
    sp = tmp_path / "s.json"
    monkeypatch.setattr(HK, "LANE_D_TIMEOUT", 1)
    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=[sys.executable, "-c", "import time; time.sleep(20)"])
    assert out["verdict"] == "timeout"
    assert not sp.exists(), "an unreachable backend must retry next tick"


def test_lane_d_unparseable_does_not_stamp(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=[sys.executable, "-c", "print('not json')"])
    assert out["verdict"] == "unparseable"
    assert not sp.exists()


def test_lane_d_spawn_error_does_not_stamp(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_d(DCFG, state_path=sp, archive_cmd=["/no/such/binary-xyz"])
    assert out["verdict"] == "spawn-error"
    assert not sp.exists()


def test_lane_d_refuses_real_archiver_under_pytest(tmp_path, monkeypatch):
    """No archive_cmd + inside pytest ⇒ never shell out to the production path.

    PYTEST_CURRENT_TEST is pinned explicitly rather than inherited from the
    ambient runner (guard-4522): the branch under test is env-dependent, so a
    test that reads the env instead of setting it asserts nothing about the
    branch when the runner changes.
    """
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    out = HK.run_lane_d(DCFG, state_path=tmp_path / "s.json")
    assert out == {"verdict": "skipped-under-pytest"}


def test_lane_d_explicit_cmd_bypasses_the_pytest_guard(tmp_path, monkeypatch):
    """The guard must gate only the DEFAULT command, never an injected one."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    out = HK.run_lane_d(DCFG, state_path=tmp_path / "s.json",
                        archive_cmd=_stub_archive(RECEIPT))
    assert out["verdict"] == "ok"


def test_lane_d_is_not_gated_by_shadow(tmp_path):
    """shadow arms DELETERS; lane D only copies. Parity here would be a bug."""
    out = HK.run_lane_d(dict(DCFG, shadow=True), state_path=tmp_path / "s.json",
                        archive_cmd=_stub_archive(RECEIPT))
    assert out["verdict"] == "ok"


def test_do_run_records_lane_d(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_d",
                        lambda cfg, archive_cmd=None: {"verdict": "ok", "archived_count": 7})
    rec = HK.do_run(dict(DCFG), "test", log_path=tmp_path / "log.jsonl")
    assert rec["lane_d"] == {"verdict": "ok", "archived_count": 7}
    assert json.loads((tmp_path / "log.jsonl").read_text(encoding="utf-8"))["lane_d"]["archived_count"] == 7


# ── skip streaks () ─────────────────────────────────────────────────

def _skip_run(tmp_path, monkeypatch, prior, reason="no-scratch-root", ticks=4,
              shadow=True):
    """Seed the ledger with `prior` records whose lane B skipped for `reason`,
    then run one tick whose lane B skips for "no-scratch-root"."""
    log = tmp_path / "log.jsonl"
    with open(log, "w", encoding="utf-8") as fh:
        for _ in range(prior):
            fh.write(json.dumps({"ts": "t", "lane_b": {"skipped": reason}}) + "\n")
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_b",
                        lambda shadow, cfg, scratch_root=None: {"skipped": "no-scratch-root"})
    monkeypatch.setattr(HK, "run_lane_d", lambda cfg, archive_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_e", lambda cfg: {"verdict": "ok"})
    calls = []
    cfg = dict(CFG, skip_streak_ticks=ticks, shadow=shadow)
    rec = HK.do_run(cfg, "test", log_path=log,
                    investigate_fn=lambda r, d: (calls.append(r), {"filed": True})[1])
    return rec, calls, log


def test_skip_streak_at_threshold_files_once_even_in_shadow(tmp_path, monkeypatch):
    rec, calls, log = _skip_run(tmp_path, monkeypatch, prior=3)
    assert rec["skip_streaks"] == [{"lane": "lane_b", "field": "skipped",
                                    "reason": "no-scratch-root", "ticks": 4}]
    assert calls == ["lane_b.skipped=no-scratch-root"]
    assert rec["investigate_skip_streak"] == {"filed": True}
    last = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert last["skip_streaks"] == rec["skip_streaks"]


def test_skip_streak_one_tick_short_stays_quiet(tmp_path, monkeypatch):
    # POSITIVE CONTROL for the test above: the same fixture, one record short.
    rec, calls, _ = _skip_run(tmp_path, monkeypatch, prior=2)
    assert "skip_streaks" not in rec and calls == []


def test_skip_streak_broken_by_a_different_reason(tmp_path, monkeypatch):
    rec, calls, _ = _skip_run(tmp_path, monkeypatch, prior=3,
                              reason="project-dir-not-found")
    assert "skip_streaks" not in rec and calls == []


def test_skip_streak_zero_disables(tmp_path, monkeypatch):
    rec, calls, _ = _skip_run(tmp_path, monkeypatch, prior=30, ticks=0)
    assert "skip_streaks" not in rec and calls == []


def test_tail_records_reads_only_the_last_n_across_blocks(tmp_path):
    log = tmp_path / "log.jsonl"
    pad = "x" * 70000              # each line outgrows one 64 KiB read from the end
    with open(log, "w", encoding="utf-8") as fh:
        for i in range(10):
            fh.write(json.dumps({"i": i, "pad": pad}) + "\n")
        fh.write("not json\n")
        fh.write(json.dumps({"i": 10}) + "\n")
    # The window is the last 3 LINES: the malformed one is dropped and NOT
    # back-filled with record 8, and the partial line the backward read starts
    # mid-way through is never returned.
    assert [r["i"] for r in HK._tail_records(log, 3)] == [9, 10]
    assert [r["i"] for r in HK._tail_records(log, 4)] == [8, 9, 10]
    assert HK._tail_records(tmp_path / "absent.jsonl", 3) == []


# ── : the tmp base must resolve the way Node's os.tmpdir() does ──
# Lane B sweeps a root the HARNESS (Node) created, so Python's tempfile
# .gettempdir() is the wrong resolver on two independent axes. Both tests below
# assert against run_lane_b's OWN resolved root_candidates -- the production
# path -- not against the helper in isolation.


def _lane_b_base(monkeypatch, env: dict, uid=4242):
    """Run run_lane_b with a fully-controlled env and return its tmp base."""
    monkeypatch.delenv("HK_SCRATCH_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
    monkeypatch.setattr(HK.os, "getuid", lambda: uid, raising=False)
    for name in ("TMPDIR", "TMP", "TEMP"):
        if env.get(name) is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, env[name])
    out = HK.run_lane_b(True, CFG, cited_blob="")
    # root_candidates is [<base>/claude-<uid>, <base>/claude]; the base is the parent.
    return str(Path(out["root_candidates"][0]).parent)


@pytest.mark.skipif(os.name == "nt", reason="POSIX-only order: Node's win32 os.tmpdir() reads TEMP before TMP, "
                    "as Python does, so this env does not split the two resolvers there")
def test_lane_b_base_prefers_tmp_over_temp_like_node(tmp_path, monkeypatch):
    """TMPDIR unset, TEMP and TMP both set -> Node takes TMP, Python takes TEMP.

    This is the ORDER axis. Python's list is TMPDIR, TEMP, TMP; Node's is
    TMPDIR, TMP, TEMP -- the middle two are swapped, so this env is exactly
    where the two resolvers disagree.
    """
    want = tmp_path / "nodeTMP"
    other = tmp_path / "pyTEMP"
    want.mkdir()
    other.mkdir()
    base = _lane_b_base(monkeypatch, {"TMPDIR": None, "TMP": str(want),
                                      "TEMP": str(other)})
    assert base == str(want), (
        "run_lane_b took TEMP -- that is tempfile.gettempdir()'s order, not "
        "Node's, so Lane B would sweep a root the harness never created")


@pytest.mark.skipif(os.name == "nt", reason="POSIX-only: Node's win32 os.tmpdir() never reads TMPDIR")
def test_lane_b_base_keeps_an_unwritable_tmpdir_like_node(tmp_path, monkeypatch):
    """TMPDIR set but unwritable -> Node keeps it, gettempdir() falls through.

    This is the WRITABILITY axis, independent of order: the env here is
    unambiguous (only TMPDIR is set) and the resolvers STILL disagree, because
    gettempdir() probes for writability and silently drops to /tmp.
    """
    unwritable = tmp_path / "unwritable-tmpdir"   # deliberately never created
    base = _lane_b_base(monkeypatch, {"TMPDIR": str(unwritable), "TMP": None,
                                      "TEMP": None})
    assert base == str(unwritable), (
        "run_lane_b dropped an unwritable TMPDIR -- that is gettempdir()'s "
        "writability fallback, which Node does not perform")


def test_node_tmpdir_strips_a_trailing_separator_but_not_a_root(monkeypatch):
    """Node strips trailing separators UNLESS the path is a root."""
    name = "TEMP" if os.name == "nt" else "TMPDIR"   # the name Node's os.tmpdir() reads first on this platform
    for other in ("TMPDIR", "TMP", "TEMP"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "/tmp/withslash/")
    assert HK._node_tmpdir() == "/tmp/withslash"
    monkeypatch.setenv(name, "/")
    assert HK._node_tmpdir() == "/", "a root must not be stripped to empty"

    # THE OTHER ROOT SHAPE, which this test's NAME has always promised and its
    # BODY did not cover. An emptiness test cannot reach it: "C:\\" strips to
    # "C:", which is TRUTHY, so the falsy branch that rescues "/" never fires.
    # FAILS against the pre-fix rstrip-only form (measured: it returned "C:"),
    # which is what makes this assertion evidence rather than decoration.
    monkeypatch.setenv(name, "C:\\")
    assert HK._node_tmpdir() == "C:\\", (
        "a Windows drive root must not be reduced to the DRIVE-RELATIVE 'C:' "
        "-- PureWindowsPath('C:') / 'claude-0' is 'C:claude-0', is_absolute() "
        "False, so Lane B would sweep the per-drive cwd, not the drive root")

    # NEGATIVE CONTROL for the guard's REACH: a bare "C:" carried no trailing
    # separator, so Node strips nothing and neither may we. Without this, a fix
    # that unconditionally re-appended "\\" to any drive-shaped result would
    # pass the assertion above while corrupting a path nobody asked it to touch.
    monkeypatch.setenv(name, "C:")
    assert HK._node_tmpdir() == "C:", "nothing was stripped, so nothing is owed back"


def test_node_tmpdir_falls_back_when_every_name_is_unset(monkeypatch):
    """All three unset -> /tmp on POSIX, %SystemRoot%\\temp on Windows. On POSIX the one case where the two
    resolvers AGREE, which is why the bug was invisible on the authoring box (cc-05 has
    all four vars unset)."""
    for name in ("TMPDIR", "TMP", "TEMP"):
        monkeypatch.delenv(name, raising=False)
    if os.name == "nt":   # Node's win32 fallback is %SystemRoot%\temp
        monkeypatch.setenv("SystemRoot", "D:\\WinRoot")
        assert HK._node_tmpdir() == "D:\\WinRoot\\temp"
    else:
        assert HK._node_tmpdir() == "/tmp"


def test_the_gettempdir_form_fails_both_cases(tmp_path, monkeypatch):
    """MUTATION CONTROL (verification outcome 1, guard-6701).

    Loads a THROWAWAY copy of the module with the pre-fix `gettempdir()` form
    substituted in, and asserts it gets the WRONG base in BOTH cases the two
    tests above pin -- rather than sabotaging the real file in place. If either
    half of this ever passes, the two resolvers have stopped disagreeing on that
    axis and the corresponding test above proves nothing.

    It does NOT stub `gettempdir`: it clears `tempfile.tempdir` (the memo
    `gettempdir()` fills on first call) so the mutant runs Python's REAL
    resolution against the same env. Stubbing the return value would only prove
    the mutant returns what the test handed it.
    """
    import importlib.util as _ilu
    src = (SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8")
    mutated = src.replace(
        'base = os.environ.get("CLAUDE_CODE_TMPDIR") or _node_tmpdir()',
        'base = os.environ.get("CLAUDE_CODE_TMPDIR") or tempfile.gettempdir()')
    assert mutated != src, "the mutation anchor did not match -- control is inert"

    target = tmp_path / "hk_mutated.py"
    target.write_text(mutated, encoding="utf-8")
    spec = _ilu.spec_from_file_location("hk_mutated", target)
    mut = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mut)

    def _mutant_base(env):
        monkeypatch.delenv("HK_SCRATCH_ROOT", raising=False)
        monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
        monkeypatch.setattr(mut.os, "getuid", lambda: 4242, raising=False)
        for name in ("TMPDIR", "TMP", "TEMP"):
            if env.get(name) is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, env[name])
        monkeypatch.setattr(mut.tempfile, "tempdir", None)   # drop the memo
        out = mut.run_lane_b(True, CFG, cited_blob="")
        return str(Path(out["root_candidates"][0]).parent)

    # ORDER axis: Python takes TEMP where Node takes TMP.
    want = tmp_path / "nodeTMP"
    other = tmp_path / "pyTEMP"
    want.mkdir()
    other.mkdir()
    assert _mutant_base({"TMPDIR": None, "TMP": str(want), "TEMP": str(other)}) \
        == str(other), (
        "the pre-fix form did NOT take TEMP, so it does not discriminate and "
        "the order test above is not pinning anything")

    # WRITABILITY axis: gettempdir() drops an unwritable TMPDIR, Node keeps it.
    unwritable = tmp_path / "unwritable-tmpdir"   # deliberately never created
    assert _mutant_base({"TMPDIR": str(unwritable), "TMP": None, "TEMP": None}) \
        != str(unwritable), (
        "the pre-fix form KEPT an unwritable TMPDIR, so it does not "
        "discriminate and the writability test above is not pinning anything")
# ── : lane E stale files in SHADOW, on its own origin signal ──────────

def test_lane_e_stale_files_in_shadow_on_its_own_filer(tmp_path, monkeypatch):
    """Fails if the `if not shadow` gate around the lane E filing returns: every
    box runs shadow, so that gate made a measured stale seed file nowhere."""
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_d", lambda cfg, archive_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_e",
                        lambda cfg: {"verdict": "stale", "publish_due": "yes"})
    filed = []
    monkeypatch.setattr(HK, "file_mind_seed_stale_investigate",
                        lambda r, d: (filed.append(r), {"filed": True})[1])
    rec = HK.do_run(dict(CFG), "test", log_path=tmp_path / "log.jsonl")
    assert rec["mode"] == "shadow"
    assert filed == ["mind-seed-publish-stale"]
    assert rec["investigate_lane_e"] == {"filed": True}


def test_lane_e_ok_files_nothing_in_shadow(tmp_path, monkeypatch):
    """Positive control for the test above: only a measured stale files."""
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_d", lambda cfg, archive_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_e",
                        lambda cfg: {"verdict": "ok", "publish_due": "no"})
    filed = []
    monkeypatch.setattr(HK, "file_mind_seed_stale_investigate",
                        lambda r, d: (filed.append(r), {"filed": True})[1])
    rec = HK.do_run(dict(CFG), "test", log_path=tmp_path / "log.jsonl")
    assert filed == [] and "investigate_lane_e" not in rec


QUEUE_FILE = "aspirations" ".jsonl"      # the name _recent_investigate_exists reads


def _queue_with(tmp_path, goal):
    d = tmp_path / "q"
    d.mkdir()
    (d / QUEUE_FILE).write_text(
        json.dumps({"id": "asp-1", "goals": [goal]}) + "\n", encoding="utf-8")
    return d


def _ten_days_ago():
    return (dt.datetime.now() - dt.timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S")


def test_lane_e_old_open_duplicate_suppresses_on_the_shared_predicate(tmp_path, monkeypatch):
    sig = HK.MIND_SEED_STALE_ORIGIN_SIGNAL
    q = _queue_with(tmp_path, {"id": "g-1", "status": "pending",
                               "created_at": _ten_days_ago(), "origin_signal": sig})
    monkeypatch.setattr(HK, "WORLD_DIR", str(q))
    monkeypatch.setattr(HK, "AGENT_DIR", None)
    # 10 days old, far outside the 48h window: only the open-status predicate
    # can see it, and lane E needs no flag of its own to get it ().
    assert HK._recent_investigate_exists(sig) is True


def test_lane_e_old_closed_goal_does_not_suppress(tmp_path, monkeypatch):
    sig = HK.MIND_SEED_STALE_ORIGIN_SIGNAL
    q = _queue_with(tmp_path, {"id": "g-1", "status": "completed",
                               "created_at": _ten_days_ago(), "origin_signal": sig})
    monkeypatch.setattr(HK, "WORLD_DIR", str(q))
    monkeypatch.setattr(HK, "AGENT_DIR", None)
    assert HK._recent_investigate_exists(sig) is False


# ── filer attribution: an unbound tick must name its own box () ─────
#
# The retired placeholder token is ASSEMBLED FROM FRAGMENTS, never written as a
# source literal. test_no_placeholder_token_in_source scans housekeeping-tick.py,
# and this test file sits in the same tree — a literal fixture here would become a
# genuine violation in the file that holds it, and the only escapes are a
# self-exclusion (a permanent blind spot over exactly the file most likely to
# contain the pattern) or a scan surface narrowed to dodge its own tests. Both are
# worse than one join (guard-1855).
RETIRED_PLACEHOLDER = "<" + "see description" + ">"


def test_filer_id_names_agent_and_host_when_unbound(monkeypatch):
    """The unbound tick is the ORDINARY case for the cadence runner."""
    monkeypatch.delenv("MIND_AGENT", raising=False)
    filer = HK._filer_id()
    host = __import__("socket").gethostname()
    assert filer == f"unbound@{host}"
    assert host in filer                      # the box is named, not implied
    assert RETIRED_PLACEHOLDER not in filer


def test_filer_id_names_the_bound_agent_and_host(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "echo")
    host = __import__("socket").gethostname()
    assert HK._filer_id() == f"echo@{host}"


def test_no_placeholder_token_in_source():
    """Reverting the fix puts the token back and fails HERE.

    Whole-file scan, no exclusions: the fix removed the token from the two
    filers AND declined to quote it in the new helper's docstring, so zero is
    honestly achievable across the entire file.
    """
    src = (SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8")
    assert RETIRED_PLACEHOLDER not in src


@pytest.mark.parametrize("filer_fn,dedup_signal", [
    ("file_investigate", "ORIGIN_SIGNAL"),
    ("file_skip_streak_investigate", "SKIP_STREAK_ORIGIN_SIGNAL"),
])
def test_filer_description_names_host_and_resolved_ledger(
        monkeypatch, tmp_path, filer_fn, dedup_signal):
    """Both filers: the description must say WHICH box and WHICH ledger.

    `_add_goal` is monkeypatched to capture, so no goal is ever filed and the
    test never shells out to aspirations-add-goal.sh.
    """
    monkeypatch.delenv("MIND_AGENT", raising=False)
    ledger = tmp_path / "housekeeping-unbound.jsonl"
    monkeypatch.setenv("HK_LOG_PATH", str(ledger))
    monkeypatch.setattr(HK, "_recent_investigate_exists", lambda *a, **k: False)
    captured = {}
    monkeypatch.setattr(HK, "_add_goal", lambda payload: captured.setdefault("p", payload))

    getattr(HK, filer_fn)("some-reason", "some-detail")

    desc = captured["p"]["description"]
    host = __import__("socket").gethostname()
    assert host in desc, "description must name the filing box"
    assert str(ledger) in desc, "description must name the RESOLVED ledger path"
    assert RETIRED_PLACEHOLDER not in desc
    # The self-referential form is gone: the filer id resolves to a real
    # agent@host pair, so the reader is never pointed back at this text.
    assert f"unbound@{host}" in desc


# ── open-goal dedup () ─────────────────────────────────────────────

def _one_goal_queue(tmp_path, monkeypatch, status, age_hours, signal=None):
    """A world queue holding one goal with the origin_signal, and no agent queue."""
    created = (dt.datetime.now() - dt.timedelta(hours=age_hours)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    goal = {"id": "g-999-01", "status": status, "created_at": created,
            "origin_signal": signal or HK._box_signal(HK.SKIP_STREAK_ORIGIN_SIGNAL)}
    (tmp_path / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-999", "goals": [goal]}) + "\n", encoding="utf-8")
    monkeypatch.setattr(HK, "WORLD_DIR", str(tmp_path))     # guard-2102
    monkeypatch.setattr(HK, "AGENT_DIR", None)


def _add_goal_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(HK, "_add_goal",
                        lambda payload: calls.append(payload) or {"filed": True})
    return calls


STALE = HK.DEDUP_HOURS + 24


def test_open_goal_past_the_window_suppresses_skip_streak_filing(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "pending", STALE)
    calls = _add_goal_calls(monkeypatch)
    out = HK.file_skip_streak_investigate("lane_b.skipped=no-scratch-root", "[]")
    assert out == {"filed": False, "suppressed": "recent-duplicate"}
    assert calls == []


@pytest.mark.parametrize("status", ["in-progress", "blocked"])
def test_every_open_status_suppresses_past_the_window(tmp_path, monkeypatch, status):
    _one_goal_queue(tmp_path, monkeypatch, status, STALE)
    assert HK._recent_investigate_exists(HK._box_signal(HK.SKIP_STREAK_ORIGIN_SIGNAL)) is True


def test_closed_goal_past_the_window_allows_refiling(tmp_path, monkeypatch):
    # POSITIVE CONTROL: closing the goal releases the suppression (guard-3419).
    _one_goal_queue(tmp_path, monkeypatch, "completed", STALE)
    calls = _add_goal_calls(monkeypatch)
    out = HK.file_skip_streak_investigate("lane_b.skipped=no-scratch-root", "[]")
    assert out == {"filed": True}
    assert [c["origin_signal"] for c in calls] == [HK._box_signal(HK.SKIP_STREAK_ORIGIN_SIGNAL)]


# ── box-qualified keys () ────────────────────────────────────────

@pytest.mark.parametrize("filer_fn,base", [
    ("file_investigate", "ORIGIN_SIGNAL"),
    ("file_skip_streak_investigate", "SKIP_STREAK_ORIGIN_SIGNAL"),
    ("file_scratch_leak_investigate", "SCRATCH_LEAK_ORIGIN_SIGNAL"),
    ("file_future_clock_investigate", "FUTURE_CLOCK_ORIGIN_SIGNAL"),
])
def test_per_box_candidate_suppresses_its_own_box_only(tmp_path, monkeypatch, filer_fn, base):
    key = getattr(HK, base)
    monkeypatch.setattr(HK.socket, "gethostname", lambda: "box-a")
    _one_goal_queue(tmp_path, monkeypatch, "candidate", STALE, signal=f"{key}@box-a")
    calls = _add_goal_calls(monkeypatch)
    assert getattr(HK, filer_fn)("reason", "detail")["filed"] is False
    assert calls == []
    monkeypatch.setattr(HK.socket, "gethostname", lambda: "box-b")
    assert getattr(HK, filer_fn)("reason", "detail") == {"filed": True}
    assert [c["origin_signal"] for c in calls] == [f"{key}@box-b"]


def test_fleet_key_keeps_its_three_open_statuses(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "candidate", STALE,
                    signal=HK.MIND_SEED_STALE_ORIGIN_SIGNAL)
    assert HK._recent_investigate_exists(HK.MIND_SEED_STALE_ORIGIN_SIGNAL) is False


def test_closed_goal_inside_the_window_still_suppresses(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "completed", 1)
    assert HK._recent_investigate_exists(HK._box_signal(HK.SKIP_STREAK_ORIGIN_SIGNAL)) is True


def test_open_goal_under_another_signal_does_not_suppress(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "pending", STALE, signal=HK._box_signal(HK.ORIGIN_SIGNAL))
    calls = _add_goal_calls(monkeypatch)
    assert HK.file_skip_streak_investigate("lane_b.skipped=x", "[]") == {"filed": True}
    assert len(calls) == 1


def test_lane_a_filer_shares_the_open_goal_suppression(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "pending", STALE, signal=HK._box_signal(HK.ORIGIN_SIGNAL))
    calls = _add_goal_calls(monkeypatch)
    assert HK.file_investigate("purge-error", "{}") == {
        "filed": False, "suppressed": "recent-duplicate"}
    assert calls == []


# ── _state_path: the unbound branch () ─────────────────────────────

def _unbound(monkeypatch, tmp_path):
    """Make HK look like a tick spawned with no agent binding.

    SCRIPT_DIR is redirected so the box-local stamp lands in tmp_path/logs and
    never touches the real core/logs/ (guard-1039: no production paths).
    """
    monkeypatch.delenv("HK_STATE_PATH", raising=False)
    monkeypatch.setattr(HK, "AGENT_DIR", None)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path / "scripts")
    return tmp_path / "logs" / "housekeeping-tick-state-unbound.json"


def test_state_path_unbound_is_box_local_never_none(monkeypatch, tmp_path):
    """The pre-fix `return None` is what this pins.

    load_state(None) answers {} and save_state(None) is a silent no-op, so a
    None here disengages EVERY interval gate in this module on the unbound
    path -- do_tick's `interval_hours` and lane D's
    `transcript_archive_interval_hours` alike -- with no error and no log
    line. Measured on cc-05 over 24h (g-358-179): 57 executed unbound ticks,
    lane_d on all 57, 8,109,400,693 bytes of transcript re-PUT, while the
    BOUND path on the same box ran lane_d twice and skipped twice.
    """
    expected = _unbound(monkeypatch, tmp_path)

    sp = HK._state_path()

    assert sp is not None, "an unbound tick must still have a stamp to gate on"
    assert sp == expected
    assert sp.is_absolute(), "a shared resolver returns an absolute Path (guard-552)"


def test_state_path_unbound_stamp_is_per_machine_not_per_agent(monkeypatch, tmp_path):
    """The filename carries no agent component, deliberately.

    Lane D archives transcripts/<machine>/, so its effect is a property of the
    BOX. Resolving this through the agent fall-through would bind an unbound
    tick to whichever agent dir sorts first on a multi-agent box (guard-4048),
    and naming it after an agent would re-introduce the per-agent multiplier
    the bound stamp already has (guard-2585, guard-6523).
    """
    _unbound(monkeypatch, tmp_path)
    monkeypatch.setenv("MIND_AGENT", "alpha")

    assert "alpha" not in HK._state_path().name
    assert HK._state_path().name == "housekeeping-tick-state-unbound.json"


def test_state_path_precedence_env_then_agent_then_box(monkeypatch, tmp_path):
    """Positive control for the two branches the fallback must NOT swallow."""
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path / "scripts")

    monkeypatch.setattr(HK, "AGENT_DIR", str(tmp_path / "agents" / "alpha"))
    monkeypatch.delenv("HK_STATE_PATH", raising=False)
    assert HK._state_path() == tmp_path / "agents" / "alpha" / "session" / \
        "housekeeping-tick-state.json"

    monkeypatch.setenv("HK_STATE_PATH", str(tmp_path / "explicit.json"))
    assert HK._state_path() == tmp_path / "explicit.json", \
        "the env override outranks a bound AGENT_DIR"

    monkeypatch.setattr(HK, "AGENT_DIR", None)
    assert HK._state_path() == tmp_path / "explicit.json", \
        "and it outranks the box-local fallback too"


def test_unbound_double_lane_d_runs_at_most_once(monkeypatch, tmp_path):
    """The goal's verification outcome, end to end.

    Two back-to-back unbound lane-D runs with NO injected state_path: the
    first archives and stamps, the second reads that stamp back off the
    box-local file and returns not-due. Against the pre-fix `_state_path()`
    both return `ok`, which is exactly the 57-in-24h shape.
    """
    expected = _unbound(monkeypatch, tmp_path)
    now = dt.datetime(2026, 9, 17, 12, 0, 0)

    first = HK.run_lane_d(DCFG, archive_cmd=_stub_archive(RECEIPT), now=now)
    second = HK.run_lane_d(DCFG, archive_cmd=_stub_archive(RECEIPT),
                           now=now + dt.timedelta(hours=3))

    assert first["verdict"] == "ok"
    assert second["verdict"] == "not-due"
    assert second["interval_hours"] == 12
    assert expected.is_file(), "the stamp must actually persist to disk"
    assert json.loads(expected.read_text(encoding="utf-8"))[
        "last_transcript_archive"] == "2026-09-17T12:00:00"


def test_unbound_lane_d_is_due_again_after_the_interval(monkeypatch, tmp_path):
    """Positive control for the guard above: the throttle must EXPIRE.

    A fix that pinned the unbound path to not-due forever would pass the
    regression test and silently disable transcript archiving on every
    assistant box.
    """
    _unbound(monkeypatch, tmp_path)
    now = dt.datetime(2026, 9, 17, 12, 0, 0)

    HK.run_lane_d(DCFG, archive_cmd=_stub_archive(RECEIPT), now=now)
    later = HK.run_lane_d(DCFG, archive_cmd=_stub_archive(RECEIPT),
                          now=now + dt.timedelta(hours=13))

    assert later["verdict"] == "ok"


# ── Lane D: the MACHINE stamp () ────────────────────────────────────
#
# Lane D's effect is per machine; the per-binding stamp is per agent (bound) or
# per box (unbound), so one box's several clocks each archived once per interval.
# These tests drive the REAL resolvers (SCRIPT_DIR and AGENT_DIR redirected, no
# injected stamp path) so the property under test is the one production has.

def _counting_archive(payload: dict, counter: Path) -> list:
    """_stub_archive that also appends one byte to `counter` per spawn.

    Counts archives instead of inferring them from verdicts: a gate that
    returned `ok` twice and a gate that spawned twice are different bugs.
    """
    return [sys.executable, "-c",
            f"import json; open({str(counter)!r}, 'a').write('x'); "
            f"print(json.dumps({payload!r}))"]


def _clock(monkeypatch, tmp_path, agent):
    """Point HK at one clock of a single box: a bound agent, or None = unbound.

    SCRIPT_DIR is redirected so every clock shares tmp_path/logs, the way every
    clock on a real box shares core/logs/ (guard-1039: no production paths).
    """
    monkeypatch.delenv("HK_STATE_PATH", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path / "scripts")
    monkeypatch.setattr(HK, "AGENT_DIR",
                        None if agent is None else str(tmp_path / "agents" / agent))


def test_two_clocks_of_one_box_archive_once_per_interval(monkeypatch, tmp_path):
    """Goal check 1: the bound and unbound `_state_path()` branches, one interval.

    Two agents' bound clocks and the unbound clock of ONE box, no injected stamp
    path. Each had its own empty per-binding stamp, so before the machine stamp
    all three archived (up to N bound + 1 unbound). Counted by spawn.
    """
    counter = tmp_path / "spawns"
    cmd = _counting_archive(RECEIPT, counter)
    now = dt.datetime(2026, 10, 13, 12, 0, 0)

    _clock(monkeypatch, tmp_path, "alpha")
    first = HK.run_lane_d(DCFG, archive_cmd=cmd, now=now)
    _clock(monkeypatch, tmp_path, "bravo")
    second = HK.run_lane_d(DCFG, archive_cmd=cmd, now=now + dt.timedelta(hours=1))
    _clock(monkeypatch, tmp_path, None)
    third = HK.run_lane_d(DCFG, archive_cmd=cmd, now=now + dt.timedelta(hours=2))

    assert first["verdict"] == "ok"
    for later in (second, third):
        assert later["verdict"] == "not-due" and later["scope"] == "machine"
        assert later["interval_hours"] == 12
    assert counter.read_text() == "x", "exactly one archive spawn for the box"


def test_per_binding_gate_stays_primary_and_keeps_its_answer_shape(tmp_path):
    """A fresh per-binding stamp answers FIRST, in the shape callers already read.

    The machine layer is additional (guard-718). Pinning the exact dict, with no
    `scope` key and the PRIMARY's `last` even when the machine stamp differs, is
    what stops a refactor folding the two into one answer and dropping the
    primary gate.
    """
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps({"last_transcript_archive": "2026-10-13T09:00:00"}),
                  encoding="utf-8")
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_transcript_archive": "2026-10-13T08:00:00"}),
        encoding="utf-8")
    counter = tmp_path / "spawns"

    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=_counting_archive(RECEIPT, counter),
                        now=dt.datetime(2026, 10, 13, 12, 0, 0))

    assert out == {"verdict": "not-due", "last": "2026-10-13T09:00:00",
                   "interval_hours": 12.0}
    assert not counter.exists()


def test_machine_stamp_alone_gates_when_the_per_binding_stamp_is_empty(tmp_path):
    sp = tmp_path / "s.json"                    # never written: a clock that has not archived
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_transcript_archive": "2026-10-13T09:00:00"}),
        encoding="utf-8")
    counter = tmp_path / "spawns"

    out = HK.run_lane_d(DCFG, state_path=sp,
                        archive_cmd=_counting_archive(RECEIPT, counter),
                        now=dt.datetime(2026, 10, 13, 12, 0, 0))

    assert out == {"verdict": "not-due", "scope": "machine",
                   "last": "2026-10-13T09:00:00", "interval_hours": 12.0}
    assert not counter.exists()
    assert not sp.exists(), "the read-only gate must not create the per-binding stamp"


@pytest.mark.parametrize("age_minutes,due", [(12 * 60 - 1, False), (12 * 60, True)])
def test_machine_stamp_expires_at_the_interval(tmp_path, age_minutes, due):
    """Positive control: the machine throttle must EXPIRE, on the primary's `<`."""
    now = dt.datetime(2026, 10, 13, 12, 0, 0)
    stamp = (now - dt.timedelta(minutes=age_minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_transcript_archive": stamp}), encoding="utf-8")

    out = HK.run_lane_d(DCFG, state_path=tmp_path / "s.json",
                        archive_cmd=_stub_archive(RECEIPT), now=now)

    assert (out["verdict"] == "ok") is due


def test_a_run_writes_both_stamps_and_the_machine_one_carries_a_single_key(tmp_path):
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps({"last_run": "keep-me"}), encoding="utf-8")

    out = HK.run_lane_d(DCFG, state_path=sp, archive_cmd=_stub_archive(RECEIPT),
                        now=dt.datetime(2026, 10, 13, 12, 0, 0))

    assert out["verdict"] == "ok" and "machine_stamp" not in out
    per_binding = json.loads(sp.read_text(encoding="utf-8"))
    machine = json.loads((tmp_path / HK.MACHINE_STATE_NAME).read_text(encoding="utf-8"))
    assert per_binding == {"last_run": "keep-me",
                           "last_transcript_archive": "2026-10-13T12:00:00"}
    assert machine == {"last_transcript_archive": "2026-10-13T12:00:00"}, \
        "one gate reads this file; a second riding on it is a deliberate change (rb-11211)"


@pytest.mark.parametrize("shape", ["timeout", "unparseable", "spawn-error"])
def test_a_failed_attempt_stamps_neither_scope(tmp_path, monkeypatch, shape):
    cmds = {"timeout": [sys.executable, "-c", "import time; time.sleep(20)"],
            "unparseable": [sys.executable, "-c", "print('not json')"],
            "spawn-error": ["/no/such/binary-xyz"]}
    monkeypatch.setattr(HK, "LANE_D_TIMEOUT", 1)
    sp = tmp_path / "s.json"

    out = HK.run_lane_d(DCFG, state_path=sp, archive_cmd=cmds[shape])

    assert out["verdict"] == shape
    assert not sp.exists() and not (tmp_path / HK.MACHINE_STATE_NAME).exists(), \
        "an unreachable backend must retry at the next tick, on either clock"


def test_an_unwritable_machine_stamp_is_reported_not_silent(tmp_path, monkeypatch):
    """save_state swallows a failed write; the read-back is what makes it visible."""
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")   # a FILE where a directory is needed
    monkeypatch.setattr(HK, "_machine_state_path",
                        lambda state_path=None: blocker / HK.MACHINE_STATE_NAME)
    sp = tmp_path / "s.json"

    out = HK.run_lane_d(DCFG, state_path=sp, archive_cmd=_stub_archive(RECEIPT))

    assert out["verdict"] == "ok"
    assert out["machine_stamp"] == "unwritten"
    assert json.loads(sp.read_text(encoding="utf-8"))["last_transcript_archive"], \
        "the per-binding gate stays in force when the machine layer cannot persist"


def test_machine_state_path_is_box_local_whatever_the_binding(monkeypatch, tmp_path):
    """Goal check 2: the layer must not depend on world-synced or per-agent state."""
    expected = tmp_path / "logs" / "housekeeping-tick-machine-state.json"

    for agent in (None, "alpha", "bravo"):
        _clock(monkeypatch, tmp_path, agent)
        monkeypatch.setenv("MIND_AGENT", agent or "")
        p = HK._machine_state_path()
        assert p == expected, f"the {agent!r} clock resolved a different stamp"
        assert p.is_absolute()
        if agent:
            assert tmp_path / "agents" / agent not in p.parents, \
                "never inside an agent dir: those travel with the agent store"
    assert expected.name != "housekeeping-tick-state-unbound.json"


def test_machine_state_path_follows_a_pinned_per_binding_stamp(monkeypatch, tmp_path):
    """A test or operator that redirects the one stamp can never write the real other."""
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path / "scripts")
    monkeypatch.setenv("HK_STATE_PATH", str(tmp_path / "env" / "s.json"))

    assert HK._machine_state_path() == tmp_path / "env" / HK.MACHINE_STATE_NAME
    assert HK._machine_state_path(tmp_path / "arg" / "s.json") == \
        tmp_path / "arg" / HK.MACHINE_STATE_NAME, "an explicit state_path outranks the env"

    monkeypatch.delenv("HK_STATE_PATH")
    assert HK._machine_state_path() == tmp_path / "logs" / HK.MACHINE_STATE_NAME


def test_each_stamp_has_exactly_one_writer():
    """Goal outcome 3 (guard-155): the performer of the action is the sole writer.

    Counts non-comment assignments to the key across the whole module, then pins
    them to run_lane_d. A third writer (a tick-side pre-stamp, say) would let a
    stamp lie about whether the archive ran.
    """
    import inspect
    import re
    pat = re.compile(r'^(?!\s*#).*?(\w+)\["last_transcript_archive"\]\s*=(?!=)', re.M)
    whole = pat.findall((SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8"))
    in_lane = pat.findall(inspect.getsource(HK.run_lane_d))
    assert sorted(whole) == sorted(in_lane) == ["fresh", "mfresh"], \
        f"expected one writer per stamp, both in run_lane_d; got {whole} / {in_lane}"


# ── lane F: this machine's stale-process report (2026-11-05) ────────────────

FCFG = dict(CFG, stale_scan_interval_hours=6)
SCAN_OK = {"timestamp": "2026-11-05T12:00:00", "total_processes_scanned": 283,
           "do_not_kill_size": 8, "candidate_count": 0, "candidates": []}
SCAN_TWO = dict(SCAN_OK, candidate_count=2, candidates=[
    {"tier": "B-orphan", "agent": None, "job_id": None, "pid": 4101,
     "type": "hook-python", "launched_at": "2026-11-05T06:00:00",
     "elapsed_hours": 6.0, "threshold_hours": 0.5, "cmdline": "python.exe " + "x" * 300,
     "reason": "unregistered hook-python running 6.0h (> 0.5h threshold)"},
    {"tier": "A-registered", "agent": "alpha", "job_id": "j-1", "pid": 4102,
     "type": "default", "launched_at": "2026-11-04T20:00:00",
     "elapsed_hours": 16.0, "threshold_hours": 12, "cmdline": "bash run.sh",
     "reason": "registered default running 16.0h (> 12h threshold)"}])
NOTICE_NOW = dt.datetime(2026, 11, 5, 18, 0, 0)


def _stub_scan(report: Path, entry) -> list:
    """The scanner's contract: append ONE json.dumps record to the report (none
    when `entry` is None), print prose, exit 0 either way."""
    return [sys.executable, "-c",
            "import json, sys; e = json.loads(sys.argv[2]); "
            "e is None or open(sys.argv[1], 'a', encoding='utf-8').write(json.dumps(e) + chr(10)); "
            "print('=== stale-jobs-scan report ===')",
            str(report), json.dumps(entry)]


def _machine(tmp_path) -> dict:
    return json.loads((tmp_path / HK.MACHINE_STATE_NAME).read_text(encoding="utf-8"))


def test_lane_f_disabled_when_interval_zero(tmp_path):
    rp = tmp_path / "r.jsonl"
    out = HK.run_lane_f(dict(FCFG, stale_scan_interval_hours=0), state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out == {"verdict": "disabled"}, "0 is the operator off-switch"
    assert not rp.exists(), "a disabled lane must not run the scanner"


def test_lane_f_measured_ok_stamps_the_machine_stamp_only(tmp_path):
    sp, rp = tmp_path / "s.json", tmp_path / "r.jsonl"
    out = HK.run_lane_f(FCFG, state_path=sp, scan_cmd=_stub_scan(rp, SCAN_OK),
                        report_path=rp, now=dt.datetime(2026, 11, 5, 12, 0, 0))
    assert out["verdict"] == "ok" and out["candidate_count"] == 0 and out["candidates"] == []
    assert out["total_processes_scanned"] == 283 and out["report_ts"] == "2026-11-05T12:00:00"
    assert _machine(tmp_path) == {"last_stale_scan": "2026-11-05T12:00:00"}
    assert not sp.exists(), "a process table is per MACHINE; the per-binding stamp is not lane F's"


def test_lane_f_merges_into_the_machine_stamp_lane_d_keeps(tmp_path):
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_transcript_archive": "2026-11-05T09:00:00"}), encoding="utf-8")
    rp = tmp_path / "r.jsonl"
    HK.run_lane_f(FCFG, state_path=tmp_path / "s.json", scan_cmd=_stub_scan(rp, SCAN_OK),
                  report_path=rp, now=dt.datetime(2026, 11, 5, 12, 0, 0))
    assert _machine(tmp_path) == {"last_transcript_archive": "2026-11-05T09:00:00",
                                  "last_stale_scan": "2026-11-05T12:00:00"}, \
        "must merge, never clobber lane D's stamp"


def test_lane_f_reports_candidates_compactly(tmp_path):
    rp = tmp_path / "r.jsonl"
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_TWO), report_path=rp)
    assert out["verdict"] == "candidates" and out["candidate_count"] == 2
    first = out["candidates"][0]
    assert set(first) == {"tier", "type", "pid", "elapsed_hours", "threshold_hours", "cmdline"}
    assert first["pid"] == 4101 and len(first["cmdline"]) == 120
    assert _machine(tmp_path)["last_stale_scan"], "a finding is a measured answer: it stamps"


def test_lane_f_reads_the_record_this_run_appended_not_an_older_one(tmp_path):
    """An older record with candidates must not stand in for a run that measured clean."""
    rp = tmp_path / "r.jsonl"
    rp.write_text(json.dumps(SCAN_TWO) + "\n", encoding="utf-8")
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out["verdict"] == "ok"


def test_lane_f_a_run_that_appends_nothing_is_unmeasured_and_unstamped(tmp_path):
    """The scanner exits 0 either way, so only a NEW record is a measurement; a record
    already in the file must not be read as this run's answer."""
    rp = tmp_path / "r.jsonl"
    rp.write_text(json.dumps(SCAN_OK) + "\n", encoding="utf-8")
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, None), report_path=rp)
    assert out["verdict"] == "no-new-record" and out["rc"] == 0
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists(), "an unmeasured run retries next tick"


@pytest.mark.parametrize("age_minutes,due", [(6 * 60 - 1, False), (6 * 60, True)])
def test_lane_f_machine_stamp_gates_and_expires_at_the_interval(tmp_path, age_minutes, due):
    now = dt.datetime(2026, 11, 5, 12, 0, 0)
    stamp = (now - dt.timedelta(minutes=age_minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_stale_scan": stamp}), encoding="utf-8")
    rp = tmp_path / "r.jsonl"
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp, now=now)
    assert (out["verdict"] == "ok") is due
    if not due:
        assert out == {"verdict": "not-due", "scope": "machine", "last": stamp,
                       "interval_hours": 6.0}
        assert not rp.exists(), "a not-due lane must not run the scanner"


@pytest.mark.parametrize("shape", ["timeout", "spawn-error"])
def test_lane_f_a_failed_attempt_does_not_stamp(tmp_path, monkeypatch, shape):
    cmds = {"timeout": [sys.executable, "-c", "import time; time.sleep(20)"],
            "spawn-error": ["/no/such/binary-xyz"]}
    monkeypatch.setattr(HK, "LANE_F_TIMEOUT", 1)
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json", scan_cmd=cmds[shape],
                        report_path=tmp_path / "r.jsonl")
    assert out["verdict"] == shape
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_f_refuses_the_real_scanner_under_pytest(tmp_path, monkeypatch):
    """PYTEST_CURRENT_TEST pinned, not inherited (guard-4522)."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json", report_path=tmp_path / "r.jsonl")
    assert out == {"verdict": "skipped-under-pytest"}


def test_lane_f_is_not_gated_by_shadow(tmp_path):
    """shadow arms DELETERS; lane F's one stop has its own switch. Parity here would be a bug."""
    rp = tmp_path / "r.jsonl"
    out = HK.run_lane_f(dict(FCFG, shadow=True), state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out["verdict"] == "ok"


def _fake_scanner(tmp_path, monkeypatch, rp) -> Path:
    """A scanner where the lane looks for it, recording its argv."""
    argv_file = tmp_path / "argv.txt"
    (tmp_path / "stale-jobs-scan.sh").write_bytes((
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{argv_file.as_posix()}'\n"
        f"printf '%s\\n' '{json.dumps(SCAN_OK)}' >> '{rp.as_posix()}'\n").encode("utf-8"))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    return argv_file


@pytest.mark.parametrize("switch, sub", [(False, "report"), (None, "report"),
                                         ("false", "report"), (True, "reap-orphans")])
def test_lane_f_command_is_report_or_the_one_reap_and_never_scan(tmp_path, monkeypatch,
                                                                 switch, sub):
    """The property this lane must never lose: it runs the scanner's `report`, which
    kills nothing, or with its own switch on `reap-orphans`, which stops only console
    helpers nothing live uses (owner approval 2026-12-15). Never `scan`."""
    rp = tmp_path / "r.jsonl"
    argv_file = _fake_scanner(tmp_path, monkeypatch, rp)
    cfg = {k: v for k, v in FCFG.items() if k != "stale_reap_confident_orphans"}
    if switch is not None:
        cfg["stale_reap_confident_orphans"] = switch
    out = HK.run_lane_f(cfg, state_path=tmp_path / "s.json", report_path=rp)
    assert argv_file.read_text(encoding="utf-8").split() == [sub]
    assert out["verdict"] == "ok"


def test_the_reap_switch_ships_on_and_the_lane_says_what_was_stopped(tmp_path):
    assert HK.DEFAULTS["stale_reap_confident_orphans"] is True
    rp = tmp_path / "r.jsonl"
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, dict(SCAN_OK, reaped=3)), report_path=rp)
    assert out["reaped"] == 3


def test_lane_f_runs_one_at_a_time_on_a_machine(tmp_path):
    """Two sessions that start together must not both scan: the second would log
    stops it did not make. A held lock answers `running` and stamps nothing."""
    rp = tmp_path / "r.jsonl"
    lock = tmp_path / HK.LANE_F_LOCK_NAME
    lock.write_text("1 held\n", encoding="utf-8")
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert (out["verdict"], out["scope"]) == ("running", "machine")
    assert not rp.exists(), "the scanner must not have started"
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()
    lock.unlink()
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out["verdict"] == "ok"
    assert not lock.exists(), "a finished run leaves no lock"


def test_lane_f_replaces_the_lock_of_a_run_that_was_killed(tmp_path):
    rp = tmp_path / "r.jsonl"
    lock = tmp_path / HK.LANE_F_LOCK_NAME
    lock.write_text("1 held\n", encoding="utf-8")
    old = HK.time.time() - HK.LANE_F_TIMEOUT - 60
    HK.os.utime(lock, (old, old))
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out["verdict"] == "ok"
    assert not lock.exists()


def test_lane_f_does_not_repeat_a_scan_that_finished_while_it_took_the_lock(tmp_path, monkeypatch):
    rp = tmp_path / "r.jsonl"

    def took(lock, ttl_s):
        HK.save_state(tmp_path / HK.MACHINE_STATE_NAME, {"last_stale_scan": "2026-12-15T10:00:00"})
        return None

    monkeypatch.setattr(HK, "_take_lane_s_lock", took)
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json",
                        scan_cmd=_stub_scan(rp, SCAN_OK), report_path=rp)
    assert out["verdict"] == "not-due"
    assert not rp.exists(), "the scanner must not have started"


def test_lane_f_needs_no_world(tmp_path, monkeypatch):
    """The scanner ships with the framework (), so a box whose world
    never wrote one still gets a report."""
    rp = tmp_path / "r.jsonl"
    _fake_scanner(tmp_path, monkeypatch, rp)
    monkeypatch.setattr(HK, "WORLD_DIR", None)
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json", report_path=rp)
    assert out["verdict"] == "ok"


def test_lane_f_a_missing_scanner_is_unmeasured_and_unstamped(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    out = HK.run_lane_f(FCFG, state_path=tmp_path / "s.json", report_path=tmp_path / "r.jsonl")
    assert out["verdict"] == "no-new-record" and out["rc"] != 0
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_do_run_records_lane_f(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_f",
                        lambda cfg: {"verdict": "candidates", "candidate_count": 1})
    rec = HK.do_run(dict(FCFG), "test", log_path=tmp_path / "log.jsonl")
    assert rec["lane_f"] == {"verdict": "candidates", "candidate_count": 1}
    assert rec["verdict"] == "ok", "lane F reports on its own channel, never lane A's"
    logged = json.loads((tmp_path / "log.jsonl").read_text(encoding="utf-8"))
    assert logged["lane_f"]["candidate_count"] == 1


def test_last_stale_scan_has_exactly_one_writer():
    """The performer is the sole writer (guard-155): only run_lane_f stamps the key."""
    import inspect
    import re
    pat = re.compile(r'^(?!\s*#).*?(\w+)\["last_stale_scan"\]\s*=(?!=)', re.M)
    whole = pat.findall((SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8"))
    in_lane = pat.findall(inspect.getsource(HK.run_lane_f))
    assert whole == in_lane == ["fresh"], f"got {whole} / {in_lane}"


def _report(tmp_path, *entries) -> Path:
    rp = tmp_path / "r.jsonl"
    rp.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return rp


def test_stale_notice_is_silent_without_a_report(tmp_path):
    assert HK.stale_notice(report_path=tmp_path / "absent.jsonl", now=NOTICE_NOW) is None


def test_stale_notice_is_silent_when_the_latest_record_is_clean(tmp_path):
    """The LATEST record decides: candidates in an older one are history."""
    rp = _report(tmp_path, SCAN_TWO, SCAN_OK)
    assert HK.stale_notice(report_path=rp, now=NOTICE_NOW) is None


@pytest.mark.parametrize("ts", ["2026-11-04T17:59:59", "not-a-time"])
def test_stale_notice_is_silent_on_an_old_or_unreadable_report(tmp_path, ts):
    rp = _report(tmp_path, dict(SCAN_TWO, timestamp=ts))
    assert HK.stale_notice(report_path=rp, now=NOTICE_NOW) is None


def test_stale_notice_names_the_count_and_kinds_of_a_fresh_finding(tmp_path):
    rp = _report(tmp_path, SCAN_OK, SCAN_TWO)
    line = HK.stale_notice(report_path=rp, now=NOTICE_NOW)
    assert line.startswith("[stale-processes]")
    assert "(2026-11-05T12:00:00) listed 2 stale candidate(s): default, hook-python." in line
    assert "go-ahead" in line and "guard-725" in line


def test_cli_stale_notice_prints_the_line_and_nothing_else(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["housekeeping-tick.py", "--stale-notice"])
    monkeypatch.setattr(HK, "stale_notice", lambda: "[stale-processes] x")
    assert HK.main() == 0
    assert capsys.readouterr().out == "[stale-processes] x\n"
    monkeypatch.setattr(HK, "stale_notice", lambda: None)
    assert HK.main() == 0
    assert capsys.readouterr().out == ""


def test_orchestrator_filter_skips_python_only_on_a_literal_zero():
    """sessionstart-orchestrator Step 2.71 skips the 3 s Python start only when the
    last record reads a zero count in the scanner's json.dumps form. Pin both
    halves of that coupling: the step still carries the pattern, and json.dumps
    still produces it for zero and only for zero."""
    text = (SCRIPT_DIR / "sessionstart-orchestrator.sh").read_text(encoding="utf-8")
    assert "*'\"candidate_count\": 0,'*" in text and "--stale-notice" in text
    assert '"candidate_count": 0,' in json.dumps(SCAN_OK)
    assert '"candidate_count": 0,' not in json.dumps(SCAN_TWO)
    assert '"candidate_count": 0,' not in json.dumps(dict(SCAN_TWO, candidate_count=10))


# ── Lane G: this machine's machine-local stores () ─────────────────

GCFG = dict(CFG, local_store_sweep_interval_hours=24)
SWEEP_OK = {
    "swept": 3, "apply": True, "machine_local": True, "shared_skipped": 90, "unclassified": [],
    "reports": [
        {"path": "w/changelog.jsonl", "action": "rotated", "applied": True, "dropped": 7},
        {"path": "m/changelog.jsonl", "action": "within-bound", "applied": False, "dropped": 0},
        {"path": "w/presence/a.jsonl", "action": "refused-no-recovery-layer",
         "applied": False, "dropped": 0}]}
SWEEP_ERROR = dict(SWEEP_OK, reports=SWEEP_OK["reports"] + [
    {"path": "w/hot.jsonl", "action": "error", "error": "Could not acquire lock"}])
SWEEP_UNPLACED = dict(SWEEP_OK, unclassified=[{"path": "w/x.jsonl", "error": "RuntimeError: no"}])


def _stub_sweep(body) -> list:
    """The sweep's contract: one JSON document on stdout, exit 0 whatever happened."""
    return [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", json.dumps(body)]


def test_lane_g_disabled_when_interval_zero(tmp_path):
    out = HK.run_lane_g(dict(GCFG, local_store_sweep_interval_hours=0),
                        state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(SWEEP_OK))
    assert out == {"verdict": "disabled"}
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_g_clean_sweep_summarises_and_stamps_the_machine_stamp_only(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_g(GCFG, state_path=sp, sweep_cmd=_stub_sweep(SWEEP_OK),
                        now=dt.datetime(2026, 11, 6, 12, 0, 0))
    assert out["verdict"] == "ok"
    assert out["actions"] == {"rotated": 1, "within-bound": 1, "refused-no-recovery-layer": 1}
    assert out["records_moved"] == 7
    assert (out["swept"], out["shared_skipped"]) == (3, 90)
    assert "skipped" not in out, "a clean sweep must not read as a skip"
    assert _machine(tmp_path) == {"last_local_store_sweep": "2026-11-06T12:00:00"}
    assert not sp.exists(), "the box's effect takes the box's stamp, never the binding's"


def test_lane_g_merges_into_the_machine_stamp_the_other_lanes_keep(tmp_path):
    msp = tmp_path / HK.MACHINE_STATE_NAME
    msp.write_text(json.dumps({"last_stale_scan": "2026-11-06T01:00:00"}), encoding="utf-8")
    HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(SWEEP_OK))
    machine = _machine(tmp_path)
    assert machine["last_stale_scan"] == "2026-11-06T01:00:00"
    assert "last_local_store_sweep" in machine


@pytest.mark.parametrize("body,detail", [(SWEEP_ERROR, "errors"), (SWEEP_UNPLACED, "unclassified")])
def test_lane_g_a_store_it_cannot_vouch_for_does_not_stamp(tmp_path, body, detail):
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(body))
    assert out["verdict"] == "store-errors"
    assert out[detail], "the record must name what failed"
    assert out["records_moved"] == 7, "work a partly failed sweep did still counts"
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_g_a_refused_store_does_not_hold_the_stamp_back(tmp_path):
    """No retry changes a recovery-layer refusal, so it must not turn every tick into
    a sweep of a box whose other stores are clean. g-115-13537 owns the refusal."""
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(SWEEP_OK))
    assert out["actions"]["refused-no-recovery-layer"] == 1
    assert "last_local_store_sweep" in _machine(tmp_path)


@pytest.mark.parametrize("age_hours,due", [(23, False), (24, True), (25, True)])
def test_lane_g_machine_stamp_gates_and_expires_at_the_interval(tmp_path, age_hours, due):
    now = dt.datetime(2026, 11, 6, 12, 0, 0)
    last = (now - dt.timedelta(hours=age_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(
        json.dumps({"last_local_store_sweep": last}), encoding="utf-8")
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(SWEEP_OK),
                        now=now)
    if due:
        assert out["verdict"] == "ok"
    else:
        assert out == {"verdict": "not-due", "scope": "machine", "last": last,
                       "interval_hours": 24.0}


@pytest.mark.parametrize("shape", ["timeout", "spawn-error", "unparseable"])
def test_lane_g_a_failed_attempt_does_not_stamp_and_reads_as_a_skip(tmp_path, monkeypatch, shape):
    cmds = {"timeout": [sys.executable, "-c", "import time; time.sleep(20)"],
            "spawn-error": ["/no/such/binary-xyz"],
            "unparseable": [sys.executable, "-c", "print('not json')"]}
    monkeypatch.setattr(HK, "LANE_G_TIMEOUT", 1)
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=cmds[shape])
    assert out["verdict"] == shape
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()
    assert HK._skip_reasons({"lane_g": out}) == {("lane_g", "skipped"): shape}


def test_lane_g_refuses_the_real_sweep_under_pytest(tmp_path, monkeypatch):
    """PYTEST_CURRENT_TEST pinned, not inherited (guard-4522)."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json")
    assert out == {"verdict": "skipped-under-pytest"}


def test_lane_g_is_not_gated_by_shadow(tmp_path):
    """shadow ships true on every box, so a gated lane would never bound anything."""
    out = HK.run_lane_g(dict(GCFG, shadow=True), state_path=tmp_path / "s.json",
                        sweep_cmd=_stub_sweep(SWEEP_OK))
    assert out["verdict"] == "ok"


def test_lane_g_default_command_sweeps_only_machine_local_stores(tmp_path, monkeypatch):
    """The property this lane must never lose: without --machine-local it would run the
    fleet sweep from every box, and every box would rewrite every shared store."""
    argv_file = tmp_path / "argv.txt"
    (tmp_path / "jsonl-hygiene.sh").write_bytes((
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{argv_file.as_posix()}'\n"
        f"printf '%s' '{json.dumps(SWEEP_OK)}'\n").encode("utf-8"))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json")
    assert argv_file.read_text(encoding="utf-8").split() == ["sweep", "--machine-local", "--apply"]
    assert out["verdict"] == "ok"


def test_do_run_records_lane_g_on_its_own_channel(tmp_path, monkeypatch):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_f", lambda cfg: {"verdict": "not-due"})
    monkeypatch.setattr(HK, "run_lane_g",
                        lambda cfg: {"verdict": "store-errors", "skipped": "store-errors"})
    rec = HK.do_run(dict(GCFG), "test", log_path=tmp_path / "log.jsonl")
    assert rec["lane_g"]["verdict"] == "store-errors"
    assert rec["verdict"] == "ok", "lane G reports on its own channel, never lane A's"
    logged = json.loads((tmp_path / "log.jsonl").read_text(encoding="utf-8"))
    assert logged["lane_g"]["skipped"] == "store-errors"


def test_last_local_store_sweep_has_exactly_one_writer():
    """The performer is the sole writer (guard-155): only run_lane_g stamps the key."""
    import inspect
    import re
    pat = re.compile(r'^(?!\s*#).*?(\w+)\["last_local_store_sweep"\]\s*=(?!=)', re.M)
    whole = pat.findall((SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8"))
    in_lane = pat.findall(inspect.getsource(HK.run_lane_g))
    assert whole == in_lane == ["fresh"], f"got {whole} / {in_lane}"


def test_lane_g_reports_a_stamp_that_did_not_land(tmp_path, monkeypatch):
    """save_state swallows a failed write: an unlanded stamp re-runs the sweep every tick."""
    monkeypatch.setattr(HK, "save_state", lambda *a, **k: None)
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(SWEEP_OK))
    assert out["verdict"] == "ok"
    assert out["machine_stamp"] == "unwritten"


def test_lane_g_counts_only_the_records_a_store_really_moved(tmp_path):
    body = dict(SWEEP_OK, reports=SWEEP_OK["reports"] + [
        {"path": "w/held.jsonl", "action": "rotated", "applied": False, "dropped": 9}])
    out = HK.run_lane_g(GCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep(body))
    assert out["records_moved"] == 7, "a report that was not applied moved nothing"


# ── Lane S: this machine's session scratch (one temp home 2026-11-09; the whole machine 2026-12-12) ──

SCFG = dict(CFG, scratch_leak_window_hours=24, scratch_sweep_interval_hours=12)
SWEEP_DOC = {"meta": {"corpus": {"control_ok": True, "files": 10},
                      "live": {"available": True, "source": "proc"},
                      "archive": {"ok": True, "why": None, "cap_gib": 2.0},
                      "graveyard": {"runs": 0, "files": 0, "disk_bytes": 0,
                                    "errors": 0, "applied": False},
                      "archive_gc": {"runs": 0, "files": 0, "disk_bytes": 0,
                                     "errors": 0, "applied": True}},
             "totals": {"delete": {"entries": 2, "files": 5, "bytes": 50, "disk_bytes": 64},
                        "keep-recent": {"entries": 1, "files": 1, "bytes": 1, "disk_bytes": 4}},
             "agents": {"alpha": {"apply": {"moved": 2, "archived": 0, "not_moved": 0, "deferred": 0}},
                        "bravo": {"apply": {"moved": 0, "archived": 0, "not_moved": 0, "deferred": 0}}},
             "apply": {"planned": 2, "moved": 2, "archived": 0, "moved_files": 5, "moved_disk_bytes": 64,
                       "unlogged": 0, "deferred": 0, "empty_roots_removed": ["alpha:sid-1"],
                       "not_moved": [], "run_dirs": ["a", "b"]},
             "entries": []}


def _stub_sweep_doc(doc: dict, rc: int = 0) -> list:
    """A sweep-command stub: prints the canned document and exits rc."""
    return [sys.executable, "-c",
            f"import json, sys; print(json.dumps({doc!r})); sys.exit({rc})"]


def test_lane_s_disabled_when_interval_zero(tmp_path):
    out = HK.run_lane_s(dict(SCFG, scratch_sweep_interval_hours=0), state_path=tmp_path / "s.json",
                        sweep_cmd=_stub_sweep_doc(SWEEP_DOC))
    assert out == {"verdict": "disabled"}
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_s_reports_the_sweep_and_stamps_the_machine_stamp_only(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_s(SCFG, state_path=sp, sweep_cmd=_stub_sweep_doc(SWEEP_DOC),
                        now=dt.datetime(2026, 12, 12, 12, 0, 0))
    assert out["verdict"] == "ok" and "dry_run" not in out
    assert out["totals"]["delete"] == {"entries": 2, "disk_bytes": 64}
    assert out["citation_control_ok"] is True and out["live_scan"] is True
    assert out["archive_ok"] is True
    assert out["agents"] == {"alpha": {"moved": 2, "archived": 0, "not_moved": 0, "deferred": 0}}
    assert out["apply"]["moved"] == 2 and out["apply"]["empty_roots_removed"] == 1
    assert "run_dirs" not in out["apply"], "a ledger line stays small: the receipts name the run dirs"
    assert "skipped" not in out
    assert _machine(tmp_path) == {"last_scratch_sweep": "2026-12-12T12:00:00"}
    assert not sp.exists(), "the box's effect takes the box's stamp, never the binding's"
    assert not (tmp_path / HK.LANE_S_LOCK_NAME).exists(), "the lock is released when the run ends"


def test_lane_s_is_not_due_inside_the_interval_and_runs_again_after_it(tmp_path):
    sp = tmp_path / "s.json"
    t0 = dt.datetime(2026, 12, 12, 12, 0, 0)
    assert HK.run_lane_s(SCFG, state_path=sp, sweep_cmd=_stub_sweep_doc(SWEEP_DOC), now=t0)["verdict"] == "ok"
    # Inside the 12 h window the sweep must not start: this command reads as a spawn-error if it does.
    again = HK.run_lane_s(SCFG, state_path=sp, sweep_cmd=["/no/such/binary-xyz"],
                          now=t0 + dt.timedelta(hours=11))
    assert again == {"verdict": "not-due", "scope": "machine", "last": "2026-12-12T12:00:00",
                     "interval_hours": 12}
    later = HK.run_lane_s(SCFG, state_path=sp, sweep_cmd=_stub_sweep_doc(SWEEP_DOC),
                          now=t0 + dt.timedelta(hours=13))
    assert later["verdict"] == "ok"
    assert _machine(tmp_path)["last_scratch_sweep"] == "2026-12-13T01:00:00"


def test_lane_s_merges_into_the_machine_stamp_the_other_lanes_keep(tmp_path):
    msp = tmp_path / HK.MACHINE_STATE_NAME
    msp.write_text(json.dumps({"last_stale_scan": "2026-12-12T01:00:00"}), encoding="utf-8")
    HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(SWEEP_DOC))
    machine = _machine(tmp_path)
    assert machine["last_stale_scan"] == "2026-12-12T01:00:00"
    assert "last_scratch_sweep" in machine


def test_lane_s_in_use_entries_are_partial_not_a_skip(tmp_path):
    doc = dict(SWEEP_DOC, apply=dict(SWEEP_DOC["apply"], not_moved=[{"item": "sid/a", "outcome": "in use"}]))
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(doc, rc=4))
    assert out["verdict"] == "partial"
    assert "skipped" not in out, "an entry in use waits for the next sweep; it is not a skip"
    assert out["apply"]["not_moved"] == [{"item": "sid/a", "outcome": "in use"}]
    assert out["apply"]["not_moved_total"] == 1
    assert "last_scratch_sweep" in _machine(tmp_path), "an immediate retry would leave the same entry"


def test_lane_s_entries_left_unstarted_by_the_time_budget_do_not_stamp(tmp_path):
    doc = dict(SWEEP_DOC, apply=dict(SWEEP_DOC["apply"], deferred=7))
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(doc, rc=4))
    assert out["verdict"] == "partial" and out["apply"]["deferred"] == 7
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists(), "the next tick carries on; it does not wait out the interval"


def test_lane_s_the_ledger_keeps_only_a_few_unmoved_entries(tmp_path):
    many = [{"item": "sid/e%d" % i, "outcome": "in use"} for i in range(40)]
    doc = dict(SWEEP_DOC, apply=dict(SWEEP_DOC["apply"], not_moved=many))
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(doc, rc=4))
    assert len(out["apply"]["not_moved"]) == 5 and out["apply"]["not_moved_total"] == 40


def test_lane_s_names_the_agents_a_run_left_over_budget_and_counts_those_it_measured(tmp_path):
    gib = 2 ** 30
    budget = {"alpha": {"budget_bytes": 10 * gib, "disk_bytes": 30 * gib, "after_bytes": 12 * gib, "pressed": 3},
              "bravo": {"budget_bytes": 10 * gib, "disk_bytes": 30 * gib, "after_bytes": 10 * gib, "pressed": 5},
              "echo": {"budget_bytes": 0, "disk_bytes": 99 * gib, "after_bytes": 99 * gib, "pressed": 0}}
    doc = dict(SWEEP_DOC, meta=dict(SWEEP_DOC["meta"], budget=budget))
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(doc))
    assert out["over_budget"] == {"alpha": {"after_gib": 12.0, "budget_gib": 10.0}}, "bravo fits exactly; echo has no budget"
    assert out["budget_agents"] == 2, "a clean row says how many agents it measured (guard-3489)"
    (tmp_path / "plain").mkdir()
    plain = HK.run_lane_s(SCFG, state_path=tmp_path / "plain" / "s.json", sweep_cmd=_stub_sweep_doc(SWEEP_DOC))
    assert plain["over_budget"] == {} and plain["budget_agents"] == 0


def test_lane_s_refused_apply_reads_as_a_skip_and_does_not_stamp(tmp_path):
    why = "the citation scan could not be verified (control token not found)"
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json",
                        sweep_cmd=_stub_sweep_doc(dict(SWEEP_DOC, apply=None, refused=why), rc=3))
    assert out["verdict"] == "refused" and out["apply"] is None
    assert HK._skip_reasons({"lane_s": out}) == {("lane_s", "skipped"): why}
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


@pytest.mark.parametrize("shape", ["timeout", "spawn-error", "sweep-error"])
def test_lane_s_a_run_that_measured_nothing_reads_as_a_skip_and_frees_the_lock(tmp_path, monkeypatch, shape):
    cmds = {"timeout": [sys.executable, "-c", "import time; time.sleep(20)"],
            "spawn-error": ["/no/such/binary-xyz"],
            "sweep-error": [sys.executable, "-c", "print('not json')"]}
    monkeypatch.setattr(HK, "LANE_S_TIMEOUT", 1)
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=cmds[shape])
    assert out["verdict"] == shape
    assert HK._skip_reasons({"lane_s": out}) == {("lane_s", "skipped"): shape}
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()
    assert not (tmp_path / HK.LANE_S_LOCK_NAME).exists(), "a failed run must not hold the lock"


def test_lane_s_a_failed_exit_with_a_document_is_still_a_sweep_error(tmp_path):
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(SWEEP_DOC, rc=1))
    assert out["verdict"] == out["skipped"] == "sweep-error"
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_s_refuses_the_real_sweep_under_pytest(tmp_path, monkeypatch):
    """PYTEST_CURRENT_TEST pinned, not inherited (guard-4522)."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    assert HK.run_lane_s(SCFG, state_path=tmp_path / "s.json") == {"verdict": "skipped-under-pytest"}


def test_lane_s_default_command_sweeps_every_agent_and_applies(tmp_path, monkeypatch):
    argv_file = tmp_path / "argv.json"
    (tmp_path / "session-scratch-sweep.py").write_text(
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"print(json.dumps({SWEEP_DOC!r}))\n", encoding="utf-8")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    monkeypatch.delenv("MIND_AGENT", raising=False)        # a tick with no bound agent sweeps the machine all the same
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json")
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert argv[:4] == ["--all-agents", "--apply", "--format", "json"] and "--agent" not in argv
    assert argv[argv.index("--time-budget-s") + 1] == str(max(60, HK.LANE_S_TIMEOUT - 300))
    assert out["verdict"] == "ok"


@pytest.mark.parametrize("keep_days, flag", [(None, None), (0, None), (7, "7.0")])
def test_lane_s_default_command_asks_for_tomb_expiry_only_once_it_is_armed(tmp_path, monkeypatch, keep_days, flag):
    """scratch_retire_tomb_keep_days ships 0: lane X's tombs stay until someone arms the deletion (guard-1301)."""
    argv_file = tmp_path / "argv.json"
    (tmp_path / "session-scratch-sweep.py").write_text(
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"print(json.dumps({SWEEP_DOC!r}))\n", encoding="utf-8")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    cfg = SCFG if keep_days is None else dict(SCFG, scratch_retire_tomb_keep_days=keep_days)
    assert HK.run_lane_s(cfg, state_path=tmp_path / "s.json")["verdict"] == "ok"
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    if flag is None:
        assert "--retire-tomb-days" not in argv
    else:
        assert argv[argv.index("--retire-tomb-days") + 1] == flag


def test_lane_s_reports_a_stamp_that_did_not_land(tmp_path, monkeypatch):
    """save_state swallows a failed write: an unlanded stamp re-runs the sweep every tick."""
    monkeypatch.setattr(HK, "save_state", lambda *a, **k: None)
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(SWEEP_DOC))
    assert out["verdict"] == "ok" and out["machine_stamp"] == "unwritten"


def test_last_scratch_sweep_has_exactly_one_writer():
    """The performer is the sole writer (guard-155): only run_lane_s stamps the key."""
    import inspect
    import re
    pat = re.compile(r'^(?!\s*#).*?(\w+)\["last_scratch_sweep"\]\s*=(?!=)', re.M)
    whole = pat.findall((SCRIPT_DIR / "housekeeping-tick.py").read_text(encoding="utf-8"))
    in_lane = pat.findall(inspect.getsource(HK.run_lane_s))
    assert whole == in_lane == ["fresh"], f"got {whole} / {in_lane}"


def test_take_lane_s_lock_is_exclusive(tmp_path):
    lock = tmp_path / "l.lock"
    assert HK._take_lane_s_lock(lock, 60) is None
    held = HK._take_lane_s_lock(lock, 60)
    assert held is not None and held["held_for_s"] >= 0 and lock.exists()


def test_lane_s_does_not_start_while_another_sweep_of_the_machine_runs(tmp_path):
    lock = tmp_path / HK.LANE_S_LOCK_NAME
    lock.write_text("123 2026-12-12T11:59:00\n", encoding="utf-8")
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=["/no/such/binary-xyz"])
    assert out["verdict"] == "running" and out["scope"] == "machine" and "skipped" not in out
    assert lock.exists(), "the run that holds the lock keeps it"
    assert not (tmp_path / HK.MACHINE_STATE_NAME).exists()


def test_lane_s_replaces_the_lock_of_a_run_that_was_killed(tmp_path):
    lock = tmp_path / HK.LANE_S_LOCK_NAME
    lock.write_text("123 2026-12-12T00:00:00\n", encoding="utf-8")
    old = time.time() - (HK.LANE_S_TIMEOUT + 60)
    os.utime(lock, (old, old))
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=_stub_sweep_doc(SWEEP_DOC))
    assert out["verdict"] == "ok"
    assert not lock.exists()


def test_lane_s_a_lock_it_cannot_make_means_no_sweep(tmp_path, monkeypatch):
    def boom(lock, ttl_s):
        raise PermissionError("read-only logs dir")
    monkeypatch.setattr(HK, "_take_lane_s_lock", boom)
    out = HK.run_lane_s(SCFG, state_path=tmp_path / "s.json", sweep_cmd=["/no/such/binary-xyz"])
    assert out["verdict"] == out["skipped"] == "lock-error"


def _lane_s_run(tmp_path, monkeypatch, agent, cfg=None):
    """One do_run with lanes A-C canned. Returns (record, the cfgs lane S was handed)."""
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    if agent is None:
        monkeypatch.delenv("MIND_AGENT", raising=False)
    else:
        monkeypatch.setenv("MIND_AGENT", agent)
    got = []
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: (
        got.append(cfg), {"verdict": "ok"})[1])
    rec = HK.do_run(dict(cfg or SCFG), "test", log_path=tmp_path / "log.jsonl")
    return rec, got


def test_do_run_lane_s_runs_on_a_tick_with_no_bound_agent(tmp_path, monkeypatch):
    rec, got = _lane_s_run(tmp_path, monkeypatch, agent=None)
    assert len(got) == 1, "the sweep covers the machine, so the tick's binding does not matter"
    assert rec["lane_s"] == {"verdict": "ok"}


def test_do_run_lane_s_is_not_held_back_by_shadow(tmp_path, monkeypatch):
    rec, got = _lane_s_run(tmp_path, monkeypatch, agent="alpha")
    assert rec["mode"] == "shadow", "shadow still holds back lanes A and B"
    assert len(got) == 1 and got[0]["scratch_sweep_interval_hours"] == 12


@pytest.mark.parametrize("verdict, warns", [
    ("ok", False), ("partial", False), ("refused", False), ("disabled", False), ("not-due", False),
    ("running", False), ("skipped-under-pytest", False),
    ("sweep-error", True), ("timeout", True), ("spawn-error", True), ("lock-error", True)])
def test_do_run_lane_s_warns_only_when_scratch_went_unswept(tmp_path, monkeypatch, capsys, verdict, warns):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": verdict})
    HK.do_run(dict(SCFG), "test", log_path=tmp_path / "log.jsonl")
    assert ("lane S verdict=" in capsys.readouterr().err) is warns


def test_the_shipped_config_turns_lane_s_on():
    cfg = HK.load_config()
    assert cfg is not None
    assert cfg["scratch_sweep_interval_hours"] > 0, "lane S must run on a box that ships this config"
    assert HK.DEFAULTS["scratch_sweep_interval_hours"] > 0, "a box whose config lags still sweeps"


def test_the_shipped_config_leaves_lane_x_tombs_alone():
    """The tomb expiry deletes, so it ships OFF until a restore from a real tomb is verified (guard-1301)."""
    assert HK.DEFAULTS["scratch_retire_tomb_keep_days"] == 0
    assert not (HK.load_config() or {}).get("scratch_retire_tomb_keep_days")


# ── Lane L: scratch leak census ─────────────────────────────────────────────

def _write(p: Path, mtime: float) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    os.utime(p, (mtime, mtime))
    return p


def _lane_l(tmp_path, now, scratchpad_root=None, since=None):
    """run_lane_l over tmp_path/agents, its stamp in tmp_path/state. `since`
    pre-seeds the first-run stamp; None leaves the lane to write it."""
    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    sp = tmp_path / "state" / "s.json"
    if since is not None:
        sp.parent.mkdir(parents=True, exist_ok=True)
        (sp.parent / HK.MACHINE_STATE_NAME).write_text(json.dumps({
            "scratch_leak_since": dt.datetime.fromtimestamp(since).strftime("%Y-%m-%dT%H:%M:%S")}),
            encoding="utf-8")
    return HK.run_lane_l(SCFG, scratchpad_root, agents_root_fn=lambda: agents,
                         state_path=sp, now=now)


def test_lane_l_first_run_stamps_and_never_counts_older_writes(tmp_path):
    now = time.time()
    _write(tmp_path / "agents/a1/sessions/sid1/scratch/old.log", now - 3600)
    out = _lane_l(tmp_path, now)
    assert out["verdict"] == "clean" and out["new_files"] == 0
    state = json.loads((tmp_path / "state" / HK.MACHINE_STATE_NAME).read_text(encoding="utf-8"))
    assert "scratch_leak_since" in state


def test_lane_l_counts_writes_after_the_stamp_in_every_retired_home(tmp_path):
    now = time.time()
    for rel in ("agents/a1/sessions/sid1/scratch/run.log",
                "agents/a2/session/scratch/deep/x.json",
                f"pad/{HK.project_slug()}/sid9/scratchpad/notes.txt"):
        _write(tmp_path / rel, now - 600)
    out = _lane_l(tmp_path, now, scratchpad_root=str(tmp_path / "pad"), since=now - 7200)
    assert out["verdict"] == "leak" and out["new_files"] == 3
    assert len(out["where"]) == 3


def test_lane_l_does_not_count_the_one_home_session_state_or_older_writes(tmp_path):
    # Negative control for the test above: the same tree shapes, nothing counts.
    now = time.time()
    _write(tmp_path / "agents/a1/temp/scratch/sid1/run.log", now - 600)
    _write(tmp_path / "agents/a1/sessions/sid1/binding.yaml", now - 600)
    _write(tmp_path / "agents/a1/sessions/sid1/scratch/before.log", now - 9000)
    out = _lane_l(tmp_path, now, since=now - 7200)
    assert out["verdict"] == "clean" and out["new_files"] == 0


def test_lane_l_window_bounds_an_old_stamp(tmp_path):
    now = time.time()
    _write(tmp_path / "agents/a1/sessions/sid1/scratch/old.log", now - 30 * 3600)
    _write(tmp_path / "agents/a1/sessions/sid1/scratch/new.log", now - 3600)
    out = _lane_l(tmp_path, now, since=now - 72 * 3600)
    assert out["new_files"] == 1
    assert out["where"][0]["sample"].endswith("new.log")


def test_lane_l_a_forged_future_mtime_counts_by_its_write_time_not_its_stamp(tmp_path):
    #  / : fixture trees stamped 2027-01-15 and 2030-03-17 read as new on
    # every tick until those dates. The window bounds when a file was WRITTEN: counted the day it
    # lands, clean three days on.
    now = time.time()
    _write(tmp_path / "agents/a1/sessions/sid1/scratch/fx/future.jsonl", now + 400 * 86400)
    assert _lane_l(tmp_path, now, since=now - 7200)["new_files"] == 1
    out = _lane_l(tmp_path, now + 3 * 86400, since=now - 7200)
    assert out["verdict"] == "clean" and out["new_files"] == 0


def _junction_stand_in(monkeypatch):
    """A real directory named link that _is_junction reports as a junction: what os.scandir
    shows for a Windows junction (is_dir with follow_symlinks=False true, is_symlink false),
    reproduced on any platform. The real junction is the Windows-only test below."""
    monkeypatch.setattr(HK, "_is_junction", lambda e: e.name == "link")


def test_new_files_never_walks_into_a_junction(tmp_path, monkeypatch):
    _junction_stand_in(monkeypatch)
    now = time.time()
    root = tmp_path / "scratch"
    _write(root / "link" / "inner" / "target-new.log", now - 60)
    os.utime(root / "link", (now - 9000, now - 9000))            # the link itself is old
    assert HK._new_files(root, now - 3600, now) == (0, 0.0, None)


def test_new_files_counts_a_new_junction_as_one_entry(tmp_path, monkeypatch):
    _junction_stand_in(monkeypatch)
    now = time.time()
    root = tmp_path / "scratch"
    _write(root / "link" / "a.log", now - 9000)
    _write(root / "link" / "b.log", now - 9000)
    os.utime(root / "link", (now - 60, now - 60))                # the link itself is new
    n, newest, sample = HK._new_files(root, now - 3600, now)
    assert n == 1 and sample == str(root / "link")


def test_new_files_counts_a_symlink_as_one_entry_and_never_follows_it(tmp_path):
    now = time.time()
    target = tmp_path / "elsewhere"
    _write(target / "deep" / "new.log", now - 60)
    root = tmp_path / "scratch"
    root.mkdir()
    link = root / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
        os.utime(link, (now - 9000, now - 9000), follow_symlinks=False)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create or age a symlink here")
    assert HK._new_files(root, now - 3600, now) == (0, 0.0, None)     # an old link: its target is not read
    os.utime(link, (now - 60, now - 60), follow_symlinks=False)
    n, newest, sample = HK._new_files(root, now - 3600, now)
    assert n == 1 and sample == str(link)                        # a new link: one entry


def test_is_junction_reads_the_reparse_tag(monkeypatch):
    """The predicate itself, on any platform: only the mount-point tag is a junction. Off
    Windows the stat module has no such constant (g-115-14901 read the AttributeError on Linux, Python 3.12.3),
    so the test supplies the Windows SDK values [UNVERIFIED -- model prior]."""
    import stat as _stat
    mount_point = getattr(_stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    symlink = getattr(_stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
    monkeypatch.setattr(HK.stat, "IO_REPARSE_TAG_MOUNT_POINT", mount_point, raising=False)

    class _Entry:
        def __init__(self, st):
            self._st = st

        def stat(self, follow_symlinks=True):
            assert follow_symlinks is False
            return self._st

    def tagged(tag):
        return _Entry(type("St", (), {"st_reparse_tag": tag})())

    assert HK._is_junction(tagged(mount_point)) is True
    assert HK._is_junction(tagged(symlink)) is False
    assert HK._is_junction(tagged(0)) is False
    assert HK._is_junction(tagged(None)) is False
    assert HK._is_junction(_Entry(object())) is False            # no tag at all: any non-Windows stat


WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="directory junctions exist only on Windows")


@WINDOWS_ONLY
def test_new_files_on_a_real_junction(tmp_path):
    """The real thing, made as the sweep tests make one. A junction's own time is its creation
    time: a cutoff after it leaves the link out, and a target file newer than that cutoff shows
    whether the walk went in."""
    import _winapi
    now = time.time()
    target = tmp_path / "target"
    _write(target / "deep" / "future.log", now + 7200)
    root = tmp_path / "scratch"
    root.mkdir()
    _winapi.CreateJunction(str(target), str(root / "link"))
    assert HK._new_files(root, now + 3600, now) == (0, 0.0, None)     # never walked
    n, newest, sample = HK._new_files(root, now - 3600, now)
    assert n == 1 and sample == str(root / "link")               # one entry, by its own time


def test_lane_l_reads_the_layout_names_from_the_constants(tmp_path, monkeypatch):
    """Rename the layout and lane L follows the constants, not the old spelling."""
    monkeypatch.setattr(HK, "SESSIONS_DIRNAME", "runs")
    monkeypatch.setattr(HK, "SESSION_DIRNAME", "state")
    now = time.time()
    _write(tmp_path / "agents/a1/runs/sid1/scratch/run.log", now - 600)
    _write(tmp_path / "agents/a2/state/scratch/x.json", now - 600)
    _write(tmp_path / "agents/a3/sessions/sid1/scratch/old-name.log", now - 600)   # no longer a home
    out = _lane_l(tmp_path, now, since=now - 7200)
    assert out["verdict"] == "leak" and out["new_files"] == 2
    owners = sorted(Path(w["dir"]).relative_to(tmp_path / "agents").parts[0] for w in out["where"])
    assert owners == ["a1", "a2"]


def test_lane_l_disabled_when_window_zero(tmp_path):
    out = HK.run_lane_l(dict(SCFG, scratch_leak_window_hours=0), None,
                        agents_root_fn=lambda: tmp_path, state_path=tmp_path / "s.json")
    assert out == {"verdict": "disabled"}


def test_lane_l_refuses_the_real_tree_under_pytest(tmp_path, monkeypatch):
    """PYTEST_CURRENT_TEST pinned, not inherited (guard-4522)."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    assert HK.run_lane_l(SCFG, None) == {"verdict": "skipped-under-pytest"}
    assert HK.run_lane_l(SCFG, None, agents_root_fn=lambda: tmp_path) == {
        "verdict": "skipped-under-pytest"}, "naming the tree but not the stamp is not enough"


def _lane_l_run(tmp_path, monkeypatch, lane_l):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_l", lambda cfg, root: lane_l)
    filed = []
    rec = HK.do_run(dict(SCFG), "test", log_path=tmp_path / "log.jsonl",
                    investigate_fn=lambda r, d: (filed.append(r), {"filed": True})[1])
    return rec, filed


def test_do_run_lane_l_leak_files_once_even_in_shadow(tmp_path, monkeypatch):
    rec, filed = _lane_l_run(tmp_path, monkeypatch, {
        "verdict": "leak", "new_files": 2, "where": [{"dir": "d", "files": 2}]})
    assert rec["mode"] == "shadow"
    assert filed == ["2 new file(s)"] and rec["investigate_lane_l"] == {"filed": True}
    assert rec["verdict"] == "ok", "lane L reports on its own channel, never lane A's"


def test_do_run_lane_l_clean_files_nothing(tmp_path, monkeypatch):
    rec, filed = _lane_l_run(tmp_path, monkeypatch,
                             {"verdict": "clean", "new_files": 0, "where": []})
    assert filed == [] and "investigate_lane_l" not in rec


def test_scratch_leak_filer_dedups_on_its_own_signal(monkeypatch):
    seen = []
    monkeypatch.setattr(HK, "_recent_investigate_exists", lambda sig: (seen.append(sig), True)[1])
    assert HK.file_scratch_leak_investigate("1 new file(s)", "[]")["filed"] is False
    assert seen == [HK._box_signal(HK.SCRATCH_LEAK_ORIGIN_SIGNAL)]


def test_scratch_leak_filer_payload_names_the_one_home(monkeypatch):
    monkeypatch.setattr(HK, "_recent_investigate_exists", lambda sig: False)
    sent = []
    monkeypatch.setattr(HK, "_add_goal", lambda payload: (sent.append(payload), {"filed": True})[1])
    HK.file_scratch_leak_investigate("3 new file(s)", "[...]")
    p = sent[0]
    assert p["origin_signal"] == HK._box_signal(HK.SCRATCH_LEAK_ORIGIN_SIGNAL)
    assert p["title"].startswith("Investigate: ") and "3 new file(s)" in p["title"]
    assert "temp/scratch/<SID>/" in p["description"]


# ── Lane M: a flagged row files ONE Investigate that quotes the rows () ──

_LANE_M_FLAGGED = {
    "verdict": "flagged", "rows_scanned": 40, "rows_flagged": 1,
    "feeds": {"groom_ledger": {"rows_scanned": 40, "rows_flagged": 1}},   # run_lane_m always emits it
    "sample": [{"feed": "groom_ledger", "ts": "2026-11-04T10:33:56", "goal_id": "g-9-9", "tokens": ["10:41"],
                "context": "Probe 10:41Z read the queue"}]}


def _lane_m_run(tmp_path, monkeypatch, lane_m):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_m", lambda cfg: lane_m)
    filed = []
    rec = HK.do_run(dict(SCFG), "test", log_path=tmp_path / "log.jsonl",
                    investigate_fn=lambda r, d: (filed.append((r, d)), {"filed": True})[1])
    return rec, filed


def test_do_run_lane_m_flag_files_once_even_in_shadow_and_quotes_the_rows(tmp_path, monkeypatch):
    rec, filed = _lane_m_run(tmp_path, monkeypatch, _LANE_M_FLAGGED)
    assert rec["mode"] == "shadow" and rec["investigate_lane_m"] == {"filed": True}
    reason, detail = filed[0]
    assert len(filed) == 1 and reason == "1 of 40 row(s)"
    assert 'groom_ledger row 2026-11-04T10:33:56 (g-9-9): 10:41 in "...Probe 10:41Z read the queue..."' in detail
    assert rec["verdict"] == "ok", "lane M reports on its own channel, never lane A's"


def test_do_run_lane_m_clean_or_error_files_nothing(tmp_path, monkeypatch):
    for lane_m in ({"verdict": "clean", "rows_scanned": 9, "rows_flagged": 0, "sample": []},
                   {"verdict": "error", "skipped": "error", "error": "diary: wrapper down"}):
        rec, filed = _lane_m_run(tmp_path, monkeypatch, lane_m)
        assert filed == [] and "investigate_lane_m" not in rec


def test_future_clock_filer_dedups_on_its_own_signal(monkeypatch):
    seen = []
    monkeypatch.setattr(HK, "_recent_investigate_exists", lambda sig: (seen.append(sig), True)[1])
    assert HK.file_future_clock_investigate("1 of 9 row(s)", "- row")["filed"] is False
    assert seen == [HK._box_signal(HK.FUTURE_CLOCK_ORIGIN_SIGNAL)]
    assert len({HK.ORIGIN_SIGNAL, HK.SKIP_STREAK_ORIGIN_SIGNAL, HK.MIND_SEED_STALE_ORIGIN_SIGNAL,
                HK.SCRATCH_LEAK_ORIGIN_SIGNAL, HK.FUTURE_CLOCK_ORIGIN_SIGNAL}) == 5


def test_future_clock_filer_payload_quotes_the_rows_and_names_the_hypothesis(monkeypatch):
    monkeypatch.setattr(HK, "_recent_investigate_exists", lambda sig: False)
    sent = []
    monkeypatch.setattr(HK, "_add_goal", lambda payload: (sent.append(payload), {"filed": True})[1])
    HK.file_future_clock_investigate("2 of 80 row(s)", "- diary row 2026-11-04T10:33:56: 10:41")
    p = sent[0]
    assert p["origin_signal"] == HK._box_signal(HK.FUTURE_CLOCK_ORIGIN_SIGNAL) and p["participants"] == ["agent"]
    assert p["title"].startswith("Investigate: ") and "2 of 80 row(s)" in p["title"]
    assert "- diary row 2026-11-04T10:33:56: 10:41" in p["description"]
    assert "hypothesis" in p["description"]


# ── Lane M files one goal per FEED; a row the shared ledger shows every box files once () ──

_DIARY_ROW = {"feed": "diary", "ts": "2026-11-04T10:33:56", "goal_id": "g-9-8", "tokens": ["10:41"],
              "context": "Probe 10:41Z read the queue"}
_LEDGER_ROW = _LANE_M_FLAGGED["sample"][0]


def _flag(*rows, **feeds):
    """A flagged lane M record shaped as run_lane_m returns it: totals, the sample, per-feed counts."""
    return {"verdict": "flagged", "sample": list(rows), "feeds": feeds,
            "rows_scanned": sum(f["rows_scanned"] for f in feeds.values()),
            "rows_flagged": sum(f["rows_flagged"] for f in feeds.values())}


def _shared_world(tmp_path, monkeypatch):
    """ONE world queue that every simulated box reads, as the fleet's is: a goal one box files lands in it
    as a candidate, the tier the filers' own goals wait in (g-115-16567). Returns the payloads filed."""
    queue = tmp_path / "aspirations.jsonl"
    queue.write_text(json.dumps({"id": "asp-999", "goals": []}) + "\n", encoding="utf-8")
    monkeypatch.setattr(HK, "WORLD_DIR", str(tmp_path))     # guard-2102
    monkeypatch.setattr(HK, "AGENT_DIR", None)
    filed = []

    def add_goal(payload):
        filed.append(payload)
        asp = json.loads(queue.read_text(encoding="utf-8"))
        asp["goals"].append({"id": "g-999-%02d" % len(filed), "status": "candidate",
                             "created_at": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                             "origin_signal": payload["origin_signal"]})
        queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
        return {"filed": True}

    monkeypatch.setattr(HK, "_add_goal", add_goal)
    return filed


def _tick_on(box, lane_m, tmp_path, monkeypatch):
    """One do_run on the named box that reads lane_m, filing through the real filers."""
    monkeypatch.setattr(HK.socket, "gethostname", lambda: box)
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_m", lambda cfg: lane_m)
    return HK.do_run(dict(SCFG), "test", log_path=tmp_path / f"{box}.jsonl")


def test_a_ledger_row_every_box_scans_files_one_goal(tmp_path, monkeypatch):
    """Every box's tick flags the SAME ledger row, because the ledger is one shared store. Under a key that
    named the filing box that was one goal per box: seven Investigates for one row (g-115-16837)."""
    filed = _shared_world(tmp_path, monkeypatch)
    flag = _flag(_LEDGER_ROW, groom_ledger={"rows_scanned": 40, "rows_flagged": 1})
    boxes = ("box-a", "box-b", "box-c")
    for box in boxes:
        _tick_on(box, flag, tmp_path, monkeypatch)
    assert [p["origin_signal"] for p in filed] == [HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL]
    assert not any(box in filed[0]["origin_signal"] for box in boxes)


def test_a_diary_hit_files_under_the_box_key_and_another_boxs_still_files(tmp_path, monkeypatch):
    filed = _shared_world(tmp_path, monkeypatch)
    flag = _flag(_DIARY_ROW, diary={"rows_scanned": 20, "rows_flagged": 1})
    for box in ("box-a", "box-a", "box-b"):             # box-a's second tick meets its own open candidate
        _tick_on(box, flag, tmp_path, monkeypatch)
    assert [p["origin_signal"] for p in filed] == [
        f"{HK.FUTURE_CLOCK_ORIGIN_SIGNAL}@box-a", f"{HK.FUTURE_CLOCK_ORIGIN_SIGNAL}@box-b"]


def test_the_ledger_key_counts_a_stale_candidate_as_open(tmp_path, monkeypatch):
    _one_goal_queue(tmp_path, monkeypatch, "candidate", STALE, signal=HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL)
    calls = _add_goal_calls(monkeypatch)
    assert HK.file_future_clock_ledger_investigate("1 of 9 row(s)", "- row") == {
        "filed": False, "suppressed": "recent-or-open-duplicate"}
    assert calls == []
    # POSITIVE CONTROL: closed and past the window, the same goal no longer suppresses (guard-3419).
    _one_goal_queue(tmp_path, monkeypatch, "completed", STALE, signal=HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL)
    assert HK.file_future_clock_ledger_investigate("1 of 9 row(s)", "- row") == {"filed": True}
    assert [c["origin_signal"] for c in calls] == [HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL]


def test_a_run_that_flags_both_feeds_files_each_with_its_own_rows_and_counts(tmp_path, monkeypatch):
    flag = _flag(_DIARY_ROW, _LEDGER_ROW, diary={"rows_scanned": 20, "rows_flagged": 1},
                 groom_ledger={"rows_scanned": 40, "rows_flagged": 2})
    rec, filed = _lane_m_run(tmp_path, monkeypatch, flag)
    assert [reason for reason, _ in filed] == ["1 of 20 row(s)", "2 of 40 row(s)"]
    assert "diary row" in filed[0][1] and "groom_ledger row" not in filed[0][1]
    assert "groom_ledger row" in filed[1][1] and "diary row" not in filed[1][1]
    assert rec["investigate_lane_m"] == {"filed": True}
    assert rec["investigate_lane_m_groom_ledger"] == {"filed": True}


def test_the_ledger_key_is_bare_distinct_and_a_sanctioned_origin_signal():
    from gates.origin_signal import is_valid
    keys = {HK.ORIGIN_SIGNAL, HK.SKIP_STREAK_ORIGIN_SIGNAL, HK.MIND_SEED_STALE_ORIGIN_SIGNAL,
            HK.SCRATCH_LEAK_ORIGIN_SIGNAL, HK.FUTURE_CLOCK_ORIGIN_SIGNAL, HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL}
    assert len(keys) == 6 and "@" not in HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL
    assert is_valid(HK.FUTURE_CLOCK_LEDGER_ORIGIN_SIGNAL), "an unsanctioned prefix is silently substituted (guard-2329)"


# ── Lane T: throwaway agent dirs tests left under the agents root () ──

T_CFG = {"throwaway_agent_dir_age_days": 3}


def _agent_dir(root: Path, name: str, *, self_md=False,
               files=("session/working-memory.yaml",), age_days=10.0) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    for rel in files:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{name}:{rel}\n", encoding="utf-8")
    if self_md:
        (d / "self.md").write_text("---\n---\n# Self\n", encoding="utf-8")
    if age_days:
        _age(d, age_days)
    return d


def _run_t(tmp_path, root, tracked=lambda d: 0, cfg=T_CFG):
    return HK.run_lane_t(cfg, agents_root_fn=lambda: root,
                         graveyard=tmp_path / "grave", tracked_fn=tracked)


def test_lane_t_disabled_when_age_is_zero(tmp_path):
    out = _run_t(tmp_path, tmp_path, cfg={"throwaway_agent_dir_age_days": 0})
    assert out == {"verdict": "disabled"}


def test_lane_t_never_touches_the_real_agents_root_under_pytest():
    assert HK.run_lane_t(T_CFG) == {"verdict": "skipped-under-pytest"}


def test_lane_t_archives_verifies_then_removes_an_aged_throwaway_dir(tmp_path):
    root = tmp_path / "agents"
    stray = _agent_dir(root, "_qsbg-test-123",
                       files=("session/background-jobs.yaml", "session/x.log"))
    real = _agent_dir(root, "alpha", self_md=True)
    out = _run_t(tmp_path, root)
    assert out["verdict"] == "ok" and out["removed"] == ["_qsbg-test-123"]
    assert not stray.exists() and real.is_dir()
    event = Path(out["archive"])
    assert event.parent == tmp_path / "grave"
    assert ((event / "_qsbg-test-123" / "session" / "x.log").read_text(encoding="utf-8")
            == "_qsbg-test-123:session/x.log\n")
    receipt = json.loads((event / "RECEIPT.json").read_text(encoding="utf-8"))
    [entry] = receipt["dirs"]
    assert entry["name"] == "_qsbg-test-123"
    assert entry["result"] == "removed after a verified archive"
    assert {r["path"] for r in entry["contents"]} == {"session/background-jobs.yaml",
                                                      "session/x.log"}
    assert receipt["status"] == "1 of 1 removed"


def test_lane_t_keeps_every_dir_that_does_not_qualify_and_says_why(tmp_path):
    root = tmp_path / "agents"
    _agent_dir(root, "alpha", self_md=True)
    _agent_dir(root, "testagent")                 # the suite's sanctioned fixture
    _agent_dir(root, "unknown")                   # may hold misattributed real writes
    _agent_dir(root, "_mw2-test-9", age_days=0)   # a running test's dir is fresh
    _agent_dir(root, "_owned-by-git")
    out = _run_t(tmp_path, root, tracked=lambda d: 2 if d.name == "_owned-by-git" else 0)
    reasons = {k["name"]: k["reason"] for k in out["kept"]}
    assert out["verdict"] == "ok" and out["removed"] == [] and out["archive"] is None
    assert "alpha" not in reasons, "an agent with a self.md is not even reported"
    assert reasons["testagent"] == reasons["unknown"] == "no self.md, but not a throwaway name"
    assert reasons["_mw2-test-9"] == "touched within 3 days"
    assert reasons["_owned-by-git"] == "git tracks 2 file(s) here"
    for name in ("alpha", "testagent", "unknown", "_mw2-test-9", "_owned-by-git"):
        assert (root / name).is_dir()
    assert not (tmp_path / "grave").exists()


def test_lane_t_git_unable_to_answer_keeps_the_dir(tmp_path):
    root = tmp_path / "agents"
    d = _agent_dir(root, "_gate_test_throwaway_agent_")
    out = _run_t(tmp_path, root, tracked=lambda d: None)
    assert d.is_dir() and out["removed"] == []
    assert out["kept"] == [{"name": "_gate_test_throwaway_agent_",
                            "reason": "git could not say whether it tracks files here"}]


@pytest.mark.parametrize("name", ["test-agent", "dbg-attr-agent"])
def test_lane_t_sweeps_the_legacy_names(tmp_path, name):
    root = tmp_path / "agents"
    _agent_dir(root, name)
    out = _run_t(tmp_path, root)
    assert out["removed"] == [name] and not (root / name).exists()


def test_lane_t_removes_nothing_the_archive_check_does_not_pass(tmp_path, monkeypatch):
    import destructive_op_gate as dog
    seen = []
    monkeypatch.setattr(dog, "verify_archive",
                        lambda t, a: (seen.append((t, a)), (False, "a file differs"))[1])
    root = tmp_path / "agents"
    d = _agent_dir(root, "_idletick-26780")
    out = _run_t(tmp_path, root)
    assert d.is_dir() and out["verdict"] == "partial" and out["removed"] == []
    assert out["failed"] == [{"name": "_idletick-26780", "stage": "verify",
                              "error": "a file differs"}]
    assert seen == [(str(d), out["archive"])]
    receipt = json.loads((Path(out["archive"]) / "RECEIPT.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "0 of 1 removed"
    assert receipt["dirs"][0]["result"].startswith("kept: archive not verified")


def test_lane_t_a_file_written_after_the_copy_blocks_the_delete(tmp_path, monkeypatch):
    # The delete is scoped by what was archived, never by the directory (guard-6946):
    # the REAL verifier re-reads the target, so a late file fails it.
    import destructive_op_gate as dog
    real_verify = dog.verify_archive

    def late_writer(target, archive):
        (Path(target) / "session" / "late.txt").write_text("after the copy", encoding="utf-8")
        return real_verify(target, archive)

    monkeypatch.setattr(dog, "verify_archive", late_writer)
    root = tmp_path / "agents"
    d = _agent_dir(root, "_cr_session_routing_test_agent_")
    out = _run_t(tmp_path, root)
    assert d.is_dir() and (d / "session" / "late.txt").is_file()
    assert out["removed"] == [] and out["failed"][0]["stage"] == "verify"


def test_lane_t_never_follows_or_removes_a_symlinked_dir(tmp_path):
    root = tmp_path / "agents"
    root.mkdir()
    elsewhere = _agent_dir(tmp_path, "_elsewhere")
    link = root / "_linked"
    try:
        link.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this box cannot create a directory symlink")
    out = _run_t(tmp_path, root)
    assert out["kept"] == [{"name": "_linked", "reason": "a symlink: never followed or removed"}]
    assert link.is_symlink() and elsewhere.is_dir() and out["removed"] == []


def test_lane_t_a_fault_reads_as_error_and_removes_nothing(tmp_path):
    root = tmp_path / "agents"
    d = _agent_dir(root, "_qsbg-test-7")

    def boom(_d):
        raise PermissionError("denied")

    out = _run_t(tmp_path, root, tracked=boom)
    assert out == {"verdict": "error", "error": "PermissionError: denied"}
    assert d.is_dir()


def test_lane_t_git_helper_counts_tracked_files():
    # Positive control for the default tracked_fn: core/scripts is tracked.
    assert HK._git_tracked_count(SCRIPT_DIR) > 0


def test_do_run_carries_lane_t_on_its_own_channel(tmp_path, monkeypatch, capsys):
    _canned_lanes(monkeypatch, {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": "ok"})
    lane_t = {"verdict": "partial", "removed": [],
              "failed": [{"name": "_x", "stage": "verify", "error": "e"}]}
    monkeypatch.setattr(HK, "run_lane_t", lambda cfg: lane_t)
    rec = HK.do_run(dict(SCFG), "test", log_path=tmp_path / "log.jsonl",
                    investigate_fn=lambda r, d: {"filed": True})
    assert rec["lane_t"] == lane_t
    assert rec["verdict"] == "ok", "lane T reports on its own channel, never lane A's"
    assert "lane T verdict=partial" in capsys.readouterr().err


# ── Lane O: the tick's own lock must not be the lock the sweep takes ─────────

def _lane_o_sweep_stub(script_lock: Path) -> list:
    """Stands in for temp-orphan-archive.py: it refuses (as the real script does)
    when its own lock, core/logs/temp-archive.lock, is already held."""
    code = ("import json, os, sys\n"
            "if os.path.exists(sys.argv[1]):\n"
            "    print(json.dumps({'error': \"lock-held: {'held_for_s': 0}\"})); sys.exit(3)\n"
            "print(json.dumps({'mode': 'APPLY', 'agents': {},"
            " 'summary': {'moved': 0, 'left': 0, 'deferred': 0}}))\n")
    return [sys.executable, "-c", code, str(script_lock)]


def test_lane_o_does_not_hold_the_lock_its_own_sweep_takes(tmp_path):
    # In production the machine state lives in core/logs/, beside the sweep's lock
    # core/logs/temp-archive.lock; the state path here puts both in tmp_path.
    sp = tmp_path / "housekeeping-state.json"
    msp = HK._machine_state_path(sp)
    script_lock = msp.parent / "temp-archive.lock"
    out = HK.run_lane_o({"temp_orphan_archive_interval_hours": 24}, state_path=sp,
                        sweep_cmd=_lane_o_sweep_stub(script_lock))
    assert out["verdict"] == "ok", out
    assert HK.load_state(msp).get("last_temp_orphan_archive")
    assert not script_lock.exists()
