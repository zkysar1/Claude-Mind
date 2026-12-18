"""test_experience_reconcile_post_merge.py -- .

A box that does not hold an agent's live runner claim cannot write that agent's
experience.jsonl (no_claim), so an experience record written there reaches the
claim-holder as an .md file through git and has no index row until something makes
one. `experience-reconcile.py --post-merge` is that step; iteration-push.sh runs it
after each integrate.

WHAT IS PINNED, and the look-alike control each pin needs (a guard whose silence is
read as "safe" has to be shown able to fire):

  1. An orphan .md that git delivered after the watermark IS registered.
       control: the same file committed BEFORE the watermark is NOT (the legacy
       backlog, whose `created` would be re-stamped to now, stays out of reach).
  2. Only for agents this box holds the live claim for.
       controls: held for one of two agents; "not held"; "unproven" does not advance.
  3. Orphans only: the missing-.md stub branch of the manual sweep is never run.
       control: the manual sweep, same fixture, DOES write the stub.
  4. Never re-registers an archived or already-indexed id (g-115-4570's hazard,
       re-armed here by a new caller).
  5. The watermark advances only after a pass that examined its whole range, so a
       failed append, an unreadable claim table or a held lock retries instead of
       dropping the arrival.
  6. A worker Body never runs it; a held lock skips it; a stale lock does not.
  7. The batch is ONE backend write; the goal index is read only when needed.
  8. A row to defer is logged on a box whose backend refuses paths outside its roots
       (own-cloud), and the pass completes.
        control: in the same pass the index append still goes through that backend.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "experience_reconcile_post_merge",
    Path(__file__).resolve().parents[1] / "experience-reconcile.py",
)
reconcile = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reconcile)

import experience  # noqa: E402  (core/scripts is on sys.path once the script above has loaded)

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _git(repo, *args):
    p = subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def _rows(path):
    p = Path(path)
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = tmp_path
    _git(repo, "init", "-q")
    for agent in ("alpha", "bravo"):
        d = repo / "agents" / agent
        (d / "experience").mkdir(parents=True)
        (d / "experience.jsonl").write_text("", encoding="utf-8")
        (d / "experience-archive.jsonl").write_text("", encoding="utf-8")
        (d / "experience" / ".gitkeep").write_text("", encoding="utf-8")
    monkeypatch.setattr(reconcile, "PROJECT_ROOT", repo)
    monkeypatch.setattr(reconcile, "_agent_dir", lambda name: repo / "agents" / name)
    monkeypatch.setattr(reconcile, "discover_agents", lambda: ["alpha", "bravo"])
    monkeypatch.setattr(reconcile, "load_goal_index", lambda: {})
    monkeypatch.setattr(reconcile, "claim_state", lambda: ("held", {"alpha", "bravo"}))
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)

    ns = SimpleNamespace(repo=repo, wm=repo / ".git" / "er-watermark")
    ns.lock = Path(str(ns.wm) + ".lock")

    def commit(msg="c"):
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--allow-empty", "-m", msg)
        return _git(repo, "rev-parse", "HEAD")

    def md(agent, stem, *, front=True, **fm):
        meta = {"type": "goal_execution", "category": "framework", "goal_id": "g-999-01",
                "date": "2026-10-31", **fm}
        meta = {k: v for k, v in meta.items() if v is not None}
        head = "---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n\n" if front else ""
        p = repo / "agents" / agent / "experience" / f"{stem}.md"
        p.write_text(head + "# A relayed trace\n\nBody.\n", encoding="utf-8")
        return p

    def arrive(agent, stem, **fm):
        md(agent, stem, **fm)
        return commit(f"arrive {stem}")

    def index(agent, name="experience.jsonl"):
        return _rows(repo / "agents" / agent / name)

    def ids(agent, name="experience.jsonl"):
        return [r["id"] for r in index(agent, name)]

    def run(apply=True):
        return reconcile.post_merge_register(repo, ns.wm, apply)

    def seed():
        head = commit("baseline")
        rc, lines = run()
        assert rc == 0 and ns.wm.read_text(encoding="utf-8").strip() == head, lines
        return head

    def head():
        return _git(repo, "rev-parse", "HEAD")

    def wm():
        return ns.wm.read_text(encoding="utf-8").strip() if ns.wm.is_file() else None

    ns.commit, ns.md, ns.arrive, ns.index, ns.ids = commit, md, arrive, index, ids
    ns.run, ns.seed, ns.head, ns.wmval = run, seed, head, wm
    return ns


# --------------------------------------------------------------------------
# 1. The registration, and the backlog it must not sweep
# --------------------------------------------------------------------------

def test_registers_an_orphan_that_git_delivered_after_the_watermark(env):
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    rc, lines = env.run()
    assert rc == 0, lines
    rows = env.index("alpha")
    assert [r["id"] for r in rows] == ["exp-g-999-01-relayed"]
    row = rows[0]
    # the index contract the read side enforces (experience.py REQUIRED_FIELDS), not a private shape
    assert all(row.get(f) for f in experience.REQUIRED_FIELDS), row
    assert row["type"] in experience.VALID_TYPES and row["goal_id"] == "g-999-01"
    assert row["content_path"] == "agents/alpha/experience/exp-g-999-01-relayed.md"
    assert (env.repo / row["content_path"]).is_file()
    assert any("registered 1" in ln and "alpha" in ln for ln in lines), lines
    assert env.wmval() == env.head()


def test_an_orphan_older_than_the_watermark_is_not_swept(env):
    """CONTROL for the test above: same file, committed before the baseline."""
    env.md("alpha", "exp-g-999-02-legacy")
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    rc, lines = env.run()
    assert rc == 0, lines
    assert env.ids("alpha") == ["exp-g-999-01-relayed"], "the legacy orphan must stay an orphan"


def test_first_run_seeds_the_watermark_and_registers_nothing(env):
    env.md("alpha", "exp-g-999-02-legacy")
    head = env.commit("baseline")
    rc, lines = env.run()
    assert rc == 0 and env.wmval() == head
    assert env.ids("alpha") == []
    assert any("seeded" in ln for ln in lines), lines


def test_second_run_is_idempotent(env):
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    assert env.run()[0] == 0
    before = (env.repo / "agents/alpha/experience.jsonl").read_bytes()
    rc, lines = env.run()
    assert rc == 0 and lines == []
    assert (env.repo / "agents/alpha/experience.jsonl").read_bytes() == before


# --------------------------------------------------------------------------
# 2. Only for agents this box holds the live claim for
# --------------------------------------------------------------------------

def test_registers_only_for_the_agent_whose_claim_is_held(env, monkeypatch):
    monkeypatch.setattr(reconcile, "claim_state", lambda: ("held", {"alpha"}))
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    env.arrive("bravo", "exp-g-999-03-other")
    rc, lines = env.run()
    assert rc == 0, lines
    assert env.ids("alpha") == ["exp-g-999-01-relayed"]
    assert env.ids("bravo") == [], "bravo's holder registers bravo's arrivals, not this box"


def test_a_box_holding_no_claim_registers_nothing_and_stays_quiet(env, monkeypatch):
    monkeypatch.setattr(reconcile, "claim_state", lambda: ("not-held", "this box holds no live runner claim"))
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    rc, lines = env.run()
    assert rc == 0 and lines == [], lines
    assert env.ids("alpha") == []
    assert env.wmval() == env.head(), "examined and not this box's to register: nothing to retry"


def test_an_unproven_claim_does_not_advance_so_the_next_call_still_sees_the_arrival(env, monkeypatch):
    env.seed()
    start = env.wmval()
    env.arrive("alpha", "exp-g-999-01-relayed")
    monkeypatch.setattr(reconcile, "claim_state", lambda: ("unproven", "claim provenance transient-error"))
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == [] and env.wmval() == start
    assert any("NOT examined" in ln for ln in lines), lines
    monkeypatch.setattr(reconcile, "claim_state", lambda: ("held", {"alpha"}))   # CONTROL: the retry lands it
    assert env.run()[0] == 0
    assert env.ids("alpha") == ["exp-g-999-01-relayed"]


@pytest.mark.parametrize("answer, verdict", [
    (("local-backend", None), "not-held"),
    (("live-claims", {"alpha"}), "held"),
    (("live-claims", set()), "not-held"),
    (("transient-error", set()), "unproven"),
    (("unknown-machine", set()), "unproven"),
])
def test_claim_state_follows_the_write_fences_own_provenance(monkeypatch, answer, verdict):
    import owncloud_sync
    monkeypatch.setattr(owncloud_sync, "_owned_agents_with_provenance", lambda be=None: (answer[1], answer[0]))
    got, detail = reconcile.claim_state()
    assert got == verdict, (got, detail)
    if verdict == "held":
        assert detail == {"alpha"}


def test_claim_state_unreadable_table_is_unproven_not_not_held(monkeypatch):
    import owncloud_sync

    def boom(be=None):
        raise RuntimeError("ddb unreachable")
    monkeypatch.setattr(owncloud_sync, "_owned_agents_with_provenance", boom)
    got, detail = reconcile.claim_state()
    assert got == "unproven" and "ddb unreachable" in detail


# --------------------------------------------------------------------------
# 3. Orphans only
# --------------------------------------------------------------------------

def test_post_merge_never_writes_the_missing_md_stub_but_the_manual_sweep_does(env):
    row = {"id": "exp-g-999-02-gone", "type": "goal_execution", "category": "framework",
           "summary": "an indexed row whose .md never arrived",
           "content_path": "agents/alpha/experience/exp-g-999-02-gone.md"}
    (env.repo / "agents/alpha/experience.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    stub = env.repo / "agents/alpha/experience/exp-g-999-02-gone.md"
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == ["exp-g-999-02-gone", "exp-g-999-01-relayed"]
    assert not stub.exists(), "a .md may simply not have arrived yet: the stub branch stays manual"
    reconcile.reconcile_agent("alpha", apply=True)                      # CONTROL: the fixture CAN produce one
    assert stub.is_file()


def test_orphans_only_reports_what_it_did_not_evaluate_as_null_not_zero(env):
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    r = reconcile.reconcile_agent("alpha", apply=False, orphans_only=True)
    assert r["before"]["missing_md"] is None and r["before"]["stem_mismatch"] is None
    assert r["before"]["missing_no_path"] is None and r["before"]["orphan_md"] == 1
    manual = reconcile.reconcile_agent("alpha", apply=False)             # CONTROL: the manual shape is unchanged
    assert manual["before"]["missing_md"] == 0 and "backfilled_ids" not in manual


# --------------------------------------------------------------------------
# 4. Archived and already-indexed ids are never re-registered
# --------------------------------------------------------------------------

def test_an_arrival_whose_row_is_in_the_archive_is_not_reregistered(env):
    arow = {"id": "exp-g-999-01-aged", "type": "goal_execution", "category": "framework",
            "summary": "aged", "content_path": "agents/alpha/experience/exp-g-999-01-aged.md", "archived": True}
    (env.repo / "agents/alpha/experience-archive.jsonl").write_text(json.dumps(arow) + "\n", encoding="utf-8")
    env.seed()
    env.arrive("alpha", "exp-g-999-01-aged")
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == []
    assert any("already archived-indexed 1" in ln for ln in lines), lines


def test_an_arrival_that_is_already_indexed_is_silent_and_not_duplicated(env):
    row = {"id": "exp-g-999-01-mine", "type": "goal_execution", "category": "framework",
           "summary": "indexed by experience-add", "content_path": "agents/alpha/experience/exp-g-999-01-mine.md"}
    (env.repo / "agents/alpha/experience.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    env.seed()
    env.arrive("alpha", "exp-g-999-01-mine")        # the claim-holder's own write: .md AND row
    rc, lines = env.run()
    assert rc == 0 and lines == [], "the normal case on the claim-holder is no news"
    assert env.ids("alpha") == ["exp-g-999-01-mine"]


def test_an_unrecoverable_arrival_is_deferred_and_named_not_dropped_silently(env):
    env.seed()
    env.md("alpha", "exp-chat-no-front-matter", front=False)
    env.commit("arrive unrecoverable")
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == []
    assert any("deferred 1" in ln for ln in lines), lines
    assert any("exp-chat-no-front-matter" in ln and "unrecoverable" in ln for ln in lines), lines
    assert (env.repo / "core/logs/experience-reconcile-defer-alpha.jsonl").is_file()


def test_a_row_to_defer_is_logged_where_the_backend_refuses_paths_outside_its_roots(env, monkeypatch):
    """core/logs is box-local. The own-cloud backend raises for a lock or a write under no
    configured root (OwnCloudBackend._rel), and until 2026-12-17 the defer row went through
    it: every pass with a row to defer ended rc 2 with the watermark standing still, on
    every claim holder (g-115-16008)."""
    import _fileops
    from storage_backend import LocalBackend

    class RefusesOutsideItsRoots(LocalBackend):
        def _governed(self, path):
            if (env.repo / "agents") not in Path(path).parents:
                raise ValueError(f"{path} is not under any configured root")

        def acquire_lock(self, lock_path, *args, **kwargs):
            self._governed(lock_path)
            return super().acquire_lock(lock_path, *args, **kwargs)

        def append_jsonl_record(self, path, record):
            self._governed(path)
            return super().append_jsonl_record(path, record)

    backend = RefusesOutsideItsRoots()
    monkeypatch.setattr(_fileops, "get_backend", lambda: backend)
    env.seed()
    env.md("alpha", "exp-chat-no-front-matter", front=False)
    env.arrive("alpha", "exp-g-999-01-relayed")   # CONTROL: the index append goes through that backend
    rc, lines = env.run()
    assert rc == 0, lines
    assert env.ids("alpha") == ["exp-g-999-01-relayed"] and env.wmval() == env.head()
    logged = _rows(env.repo / "core/logs/experience-reconcile-defer-alpha.jsonl")
    assert [r["id"] for r in logged] == ["exp-chat-no-front-matter"], logged


# --------------------------------------------------------------------------
# 5. The watermark moves only after a complete pass
# --------------------------------------------------------------------------

def test_dry_run_writes_nothing_and_leaves_the_watermark_alone(env):
    env.seed()
    start = env.wmval()
    env.arrive("alpha", "exp-g-999-01-relayed")
    rc, lines = env.run(apply=False)
    assert rc == 0 and env.ids("alpha") == [] and env.wmval() == start
    assert any("would register 1" in ln for ln in lines), lines


def test_dry_run_does_not_even_seed(env):
    env.commit("baseline")
    rc, lines = env.run(apply=False)
    assert rc == 0 and env.wmval() is None
    assert any("dry-run" in ln and "seeds" in ln for ln in lines), lines


def test_a_failed_append_does_not_advance_and_the_next_call_retries(env, monkeypatch):
    env.seed()
    start = env.wmval()
    env.arrive("alpha", "exp-g-999-01-relayed")
    real = reconcile.locked_append_jsonl_many

    def boom(path, recs):
        raise RuntimeError("no_claim: simulated lapse")
    monkeypatch.setattr(reconcile, "locked_append_jsonl_many", boom)
    rc, lines = env.run()
    assert rc == 2 and env.ids("alpha") == [] and env.wmval() == start
    assert any("could not register" in ln and "no_claim: simulated lapse" in ln for ln in lines), lines
    monkeypatch.setattr(reconcile, "locked_append_jsonl_many", real)     # CONTROL: nothing was lost
    assert env.run()[0] == 0
    assert env.ids("alpha") == ["exp-g-999-01-relayed"]


def test_an_unresolvable_watermark_warns_and_resets_instead_of_a_silent_zero(env):
    env.seed()
    env.wm.write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
    env.arrive("alpha", "exp-g-999-01-relayed")
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == []
    assert any("WARN base 0123456789ab does not resolve" in ln and "NOT examined" in ln for ln in lines), lines
    assert env.wmval() == env.head()


def test_nothing_added_in_the_range_just_advances(env):
    env.seed()
    (env.repo / "README.md").write_text("x\n", encoding="utf-8")
    head = env.commit("unrelated")
    rc, lines = env.run()
    assert rc == 0 and lines == [] and env.wmval() == head


def test_only_added_exp_md_files_in_an_experience_dir_are_candidates(env):
    env.md("alpha", "exp-g-999-01-old")
    env.seed()
    base = env.head()
    env.md("alpha", "exp-g-999-01-old", summary="edited")       # modified, not added
    (env.repo / "agents/alpha/experience/notes.md").write_text("x\n", encoding="utf-8")   # not exp-*.md
    (env.repo / "agents/alpha/other").mkdir()
    (env.repo / "agents/alpha/other/exp-g-999-09-elsewhere.md").write_text("x\n", encoding="utf-8")
    env.arrive("bravo", "exp-g-999-03-bravo")
    got = reconcile.added_experience_stems(env.repo, base, env.commit("mixed"), ["alpha", "bravo"])
    assert got == {"bravo": {"exp-g-999-03-bravo"}}


# --------------------------------------------------------------------------
# 6. Who may run it, and when
# --------------------------------------------------------------------------

def test_a_worker_body_is_silent_and_writes_nothing(env, monkeypatch):
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    start = env.wmval()
    sess = env.repo / "agents/alpha/sessions/sid-1"
    sess.mkdir(parents=True)
    (sess / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "sid-1")
    monkeypatch.setattr(reconcile, "agent_session_dir", lambda a, s: env.repo / "agents" / a / "sessions" / s)
    assert env.run() == (0, [])
    assert env.ids("alpha") == [] and env.wmval() == start
    (sess / "working-memory.yaml").unlink()                              # CONTROL: no fork file, not a worker
    assert env.run()[0] == 0
    assert env.ids("alpha") == ["exp-g-999-01-relayed"]


def test_a_held_lock_skips_the_run_and_a_stale_one_does_not(env):
    env.seed()
    start = env.wmval()
    env.arrive("alpha", "exp-g-999-01-relayed")
    env.lock.write_text("someone-else", encoding="utf-8")
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == [] and env.wmval() == start
    assert any("holds the lock" in ln for ln in lines), lines
    old = time.time() - 2 * reconcile.POST_MERGE_LOCK_STALE_SECONDS      # CONTROL: a dead run's lock is broken
    os.utime(env.lock, (old, old))
    rc, lines = env.run()
    assert rc == 0 and env.ids("alpha") == ["exp-g-999-01-relayed"], lines
    assert not env.lock.exists(), "the run releases the lock it took"


# --------------------------------------------------------------------------
# 7. Cost: one write per batch, and the goal index only when it is needed
# --------------------------------------------------------------------------

def test_a_surge_is_one_backend_write_not_one_per_record(env, monkeypatch):
    env.seed()
    for i in range(3):
        env.md("alpha", f"exp-g-999-0{i + 1}-surge")
    env.commit("surge")
    real, calls = reconcile.locked_append_jsonl_many, []
    monkeypatch.setattr(reconcile, "locked_append_jsonl_many", lambda p, recs: (calls.append(list(recs)), real(p, recs))[1])
    assert env.run()[0] == 0
    assert len(calls) == 1 and len(calls[0]) == 3, [len(c) for c in calls]
    assert len(env.ids("alpha")) == 3


def test_the_goal_index_is_read_only_for_an_orphan_that_lacks_a_category(env, monkeypatch):
    def forbidden():
        raise AssertionError("load_goal_index called although the front matter carries a category")
    monkeypatch.setattr(reconcile, "load_goal_index", forbidden)
    env.seed()
    env.arrive("alpha", "exp-g-999-01-has-category")
    assert env.run()[0] == 0 and env.ids("alpha") == ["exp-g-999-01-has-category"]

    calls = []
    monkeypatch.setattr(reconcile, "load_goal_index",
                        lambda: calls.append(1) or {"g-999-04": ("asp-999", "recovered-category")})
    env.arrive("alpha", "exp-g-999-04-no-category", category=None, goal_id="g-999-04")   # CONTROL: it IS read when needed
    assert env.run()[0] == 0
    assert calls == [1]
    assert env.index("alpha")[-1]["category"] == "recovered-category"


# --------------------------------------------------------------------------
# CLI wiring
# --------------------------------------------------------------------------

def test_cli_post_merge_requires_a_watermark(env):
    with pytest.raises(SystemExit) as e:
        reconcile.main(["--post-merge", "--repo", str(env.repo)])
    assert e.value.code == 2


def test_cli_post_merge_apply_registers_and_exits_with_the_runs_rc(env, capsys):
    env.seed()
    env.arrive("alpha", "exp-g-999-01-relayed")
    with pytest.raises(SystemExit) as e:
        reconcile.main(["--post-merge", "--apply", "--repo", str(env.repo), "--watermark", str(env.wm)])
    assert e.value.code == 0
    assert "experience-reconcile: alpha:" in capsys.readouterr().out
    assert env.ids("alpha") == ["exp-g-999-01-relayed"]
