"""test_context_budget_read_helper.py: the shared per-session budget resolver ().

`context-budget-banner.sh` already carried the per-session rule (commit 40b10f27db);
this pins the SAME rule for every OTHER reader, now routed through
`core/scripts/_context_budget_read.py`:

  - resolve_budget_path prefers sessions/<SID>/context-budget.json when it exists,
    and falls back to session/context-budget.json otherwise (with and without a sid);
  - read_budget refuses the agent-wide copy when it is stamped with ANOTHER
    session's id while a sid was supplied (the last-writer bug this goal fixes);
  - a reading that names no session is used as before (older writers);
  - a sid that is not a path segment never reaches sessions/ (traversal guard);
  - two sessions each read their OWN reading whichever wrote last, through the
    routed consumer compaction_primer.arm() — the two-session integration test.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_context_budget_read_helper.py -q
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
HELPER = SCRIPTS / "_context_budget_read.py"

SID_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _load_helper():
    spec = importlib.util.spec_from_file_location("_context_budget_read_under_test", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cb = _load_helper()


def _agent(tmp_path: Path, *sids: str) -> Path:
    agent = tmp_path / "agents" / "testagent"
    (agent / "session").mkdir(parents=True)
    for sid in sids:
        (agent / "sessions" / sid).mkdir(parents=True)
    return agent


def _seed(path: Path, zone: str, sid: str | None = None) -> None:
    doc = {"zone": zone, "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
           "headroom_tokens": 100000, "pct_to_autocompact": 50}
    if sid is not None:
        doc["session_id"] = sid
    path.write_text(json.dumps(doc), encoding="utf-8")


# ---- resolve_budget_path --------------------------------------------------------


def test_resolve_prefers_the_per_session_copy(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "fresh", SID_B)
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    assert cb.resolve_budget_path(agent, SID_A) == agent / "sessions" / SID_A / "context-budget.json"


def test_resolve_falls_back_to_the_agent_wide_file_without_a_copy(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "fresh", SID_A)
    assert cb.resolve_budget_path(agent, SID_A) == agent / "session" / "context-budget.json"


def test_resolve_without_a_sid_is_the_agent_wide_path_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "fresh", SID_A)
    assert cb.resolve_budget_path(agent, None) == agent / "session" / "context-budget.json"


def test_resolve_defaults_to_the_ayoai_sid_env(tmp_path, monkeypatch):
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    monkeypatch.setenv("MIND_SID", SID_A)
    assert cb.resolve_budget_path(agent) == agent / "sessions" / SID_A / "context-budget.json"


def test_resolve_none_agent_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    assert cb.resolve_budget_path(None, SID_A) is None


def test_a_sid_that_is_no_path_segment_never_reaches_sessions(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "fresh", SID_A)
    # Traversal attempt: the per-session branch must not fire even if such a
    # directory could exist; the agent-wide path is the answer.
    assert cb.resolve_budget_path(agent, "../" + SID_A) == agent / "session" / "context-budget.json"


# ---- read_budget ---------------------------------------------------------------


def test_read_returns_the_per_session_copy_whichever_wrote_last(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A, SID_B)
    _seed(agent / "session" / "context-budget.json", "normal", SID_B)  # B wrote last
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    doc = cb.read_budget(agent, SID_A)
    assert doc is not None and doc["zone"] == "tight" and doc["session_id"] == SID_A, doc


def test_read_refuses_another_sessions_agent_wide_reading(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A, SID_B)
    _seed(agent / "session" / "context-budget.json", "normal", SID_B)  # no copy for A
    assert cb.read_budget(agent, SID_A) is None


def test_read_uses_an_unstamped_agent_wide_reading_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "fresh")  # older writer, no session_id
    doc = cb.read_budget(agent, SID_A)
    assert doc is not None and doc["zone"] == "fresh", doc


def test_read_returns_none_when_nothing_exists(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    assert cb.read_budget(agent, SID_A) is None


def test_read_zone_returns_the_zone_or_none(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    assert cb.read_zone(agent, SID_A) == "tight"
    assert cb.read_zone(agent, SID_B) is None


# ---- two-session integration through the routed consumer -----------------------


def _load_primer():
    path = SCRIPTS / "compaction_primer.py"
    spec = importlib.util.spec_from_file_location("compaction_primer_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_primer_arm_uses_each_session_own_budget_reading(tmp_path, monkeypatch):
    """Two sessions, one agent-wide file holding B's reading: A's arm must not
    fire on B's zone. This is the routed-reader integration test for g-378-19367."""
    monkeypatch.delenv("MIND_SID", raising=False)
    m = _load_primer()
    agent = _agent(tmp_path, SID_A, SID_B)
    now = datetime.now()
    fresh = (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S")

    # A's own reading is TIGHT (would arm); the agent-wide file holds B's NORMAL.
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    (agent / "sessions" / SID_A / "context-budget.json").write_text(json.dumps({
        "zone": "tight", "session_id": SID_A, "updated_at": fresh,
        "headroom_tokens": 5000, "pct_to_autocompact": 95}), encoding="utf-8")
    _seed(agent / "session" / "context-budget.json", "normal", SID_B)

    r = m.arm(agent / "session", now=now, sid=SID_A)
    assert r["state"] == "armed" and r["zone"] == "tight", r
    assert r["sid"] == SID_A

    # B, with no copy of its own and the agent-wide file stamped with B's own id,
    # still reads the agent-wide file (that IS its reading): normal -> not armed.
    r2 = m.arm(agent / "session", now=now + timedelta(seconds=1), sid=SID_B)
    assert r2["state"] == "cleared" or r2["state"] == "idle", r2

    # C: no per-session copy, agent-wide stamped with ANOTHER session -> unknown,
    # the primer changes nothing (the safe failure).
    r3 = m.arm(agent / "session", now=now + timedelta(seconds=2), sid=SID_A)
    # A has its own copy, so it still arms; the refuse path is pinned separately:
    assert r3["state"] == "armed" and r3["zone"] == "tight", r3


def test_primer_arm_refuses_an_unstamped_another_session_reading(tmp_path, monkeypatch):
    """The refuse branch: agent-wide stamped with B, caller is A, A has no copy."""
    monkeypatch.delenv("MIND_SID", raising=False)
    m = _load_primer()
    agent = _agent(tmp_path, SID_A)
    now = datetime.now()
    fresh = (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S")
    _seed(agent / "session" / "context-budget.json", "tight", SID_B)

    r = m.arm(agent / "session", now=now, sid=SID_A)
    assert r["state"] == "unknown" and r["why"] == "missing-or-unreadable", r


# ---- the status command --------------------------------------------------------


def _load_status(monkeypatch, agent):
    """status.py with this agent bound and the collectors that ask the daemon or the world stubbed."""
    spec = importlib.util.spec_from_file_location("status_under_test", SCRIPTS / "status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "AGENT_DIR", agent)
    monkeypatch.setattr(mod, "WORLD_DIR", None)
    for name, value in {"collect_session": {"state": "IDLE", "mode": "assistant", "persona": "true"},
                        "collect_team_state": {}, "collect_pipeline_counts": {},
                        "collect_handoffs_inbound": {"count": 0, "oldest_age_hours": None, "ids": [], "top": []}}.items():
        monkeypatch.setattr(mod, name, lambda v=value: v)
    return mod


def test_status_reports_this_sessions_own_reading(tmp_path, monkeypatch):
    """The collector read $MIND_SID without importing os, so `status.sh` ended in a NameError for every
    bound agent, and /boot's `status.sh --field handoffs_inbound` read UNKNOWN."""
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "normal", SID_B)
    _seed(agent / "sessions" / SID_A / "context-budget.json", "tight", SID_A)
    monkeypatch.setenv("MIND_SID", SID_A)
    m = _load_status(monkeypatch, agent)
    s = m.build_status()
    assert s["context"]["zone"] == "tight", s["context"]
    assert json.loads(m.render_field(s, "handoffs_inbound"))["count"] == 0
    assert "Context zone:      tight" in m.render_pretty(s)


def test_status_says_unknown_where_the_only_reading_is_another_sessions(tmp_path, monkeypatch):
    agent = _agent(tmp_path, SID_A)
    _seed(agent / "session" / "context-budget.json", "normal", SID_B)  # no copy for A
    monkeypatch.setenv("MIND_SID", SID_A)
    m = _load_status(monkeypatch, agent)
    assert m.build_status()["context"]["zone"] is None
    monkeypatch.delenv("MIND_SID")  # a caller that names no session gets the agent-wide reading, as before
    assert m.build_status()["context"]["zone"] == "normal"
