"""audit-skill-gap-forge-claims.py: phantom forges, dangling gap_refs, pending delivery and finding scope ()."""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "audit-skill-gap-forge-claims.py"
_spec = importlib.util.spec_from_file_location("audit_forge_claims", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def run(gaps, skills, present=()):
    return mod.audit({"gaps": gaps}, {"skills": skills}, lambda n: n in present)


def test_consistent_registry_is_clean():
    f, c = run([{"id": "gap-001", "status": "forged", "forged_into": "s1"}],
               {"s1": {"gap_ref": "gap-001"}}, present={"s1"})
    assert f == [] and c["forged_claims"] == 1 and c["gap_refs"] == 1


def test_forged_status_without_forged_into_is_a_phantom():
    f, _ = run([{"id": "gap-002", "status": "forged"}], {})
    assert len(f) == 1 and "gap-002" in f[0] and "names no forged_into" in f[0]


def test_forged_into_missing_from_registry_and_skill_md_is_two_findings():
    f, _ = run([{"id": "gap-011", "status": "registered", "forged_into": "ship-x"}], {})
    assert len(f) == 2 and all("gap-011" in x for x in f)


def test_annotated_forged_into_resolves_on_its_leading_name():
    f, _ = run([{"id": "gap-074", "status": "forged",
                 "forged_into": "env-list-baseline (extension: world/scripts/x.sh)"}],
               {"env-list-baseline": {}}, present={"env-list-baseline"})
    assert f == []


def test_dangling_gap_ref_is_reported_and_zero_padding_is_not_applied():
    f, _ = run([{"id": "gap-012"}], {"s1": {"gap_ref": "gap-12"}})
    assert len(f) == 1 and "DANGLING REF" in f[0] and "gap-12" in f[0]


def test_null_gap_ref_is_ignored():
    f, c = run([{"id": "gap-001"}], {"s1": {"gap_ref": None}, "s2": {}})
    assert f == [] and c["gap_refs"] == 0


def test_forged_gap_named_back_by_a_skill_with_a_body_is_not_a_phantom():
    # 24 of the 25 gaps a forward-only reading flagged on 2026-11-24 were of this kind ().
    f, c = run([{"id": "gap-020", "status": "forged"}], {"s1": {"gap_ref": "gap-020"}}, present={"s1"})
    assert f == [] and c["forged_claims"] == 1


def test_back_link_needs_the_naming_skills_body():
    f, _ = run([{"id": "gap-020", "status": "forged"}], {"s1": {"gap_ref": "gap-020"}})
    assert len(f) == 1 and "gap-020" in f[0] and "PHANTOM FORGE" in f[0]


def test_back_link_to_another_gap_does_not_clear_a_phantom():
    f, _ = run([{"id": "gap-020", "status": "registered"}, {"id": "gap-021", "status": "forged"}],
               {"s1": {"gap_ref": "gap-020"}}, present={"s1"})
    assert len(f) == 1 and "gap-021" in f[0] and "PHANTOM FORGE" in f[0]


def test_untracked_body_is_reported_with_the_fix_and_the_incident():
    f = mod.audit_tracked({"skills": {"s1": {}, "s2": {}}}, lambda n: True, {"s1"})
    assert len(f) == 1 and "UNTRACKED BODY" in f[0] and "s2" in f[0]
    assert "git add .claude/skills/s2/" in f[0] and "g-115-2373" in f[0]


def test_tracked_axis_skips_a_skill_with_no_body_and_a_non_repo():
    # a missing body is the ghost axis, not this one; None means project_root is no git work tree
    assert mod.audit_tracked({"skills": {"s1": {}}}, lambda n: False, set()) == []
    assert mod.audit_tracked({"skills": {"s1": {}}}, lambda n: True, None) == []


def test_tracked_skill_bodies_reads_the_git_index(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for n in ("a", "b"):
        (tmp_path / ".claude" / "skills" / n).mkdir(parents=True)
        (tmp_path / ".claude" / "skills" / n / "SKILL.md").write_text("x")
    subprocess.run(["git", "add", "--", ".claude/skills/a/SKILL.md"], cwd=tmp_path, check=True)
    assert mod.tracked_skill_bodies(tmp_path) == {"a"}


def test_tracked_skill_bodies_is_none_outside_a_work_tree(tmp_path):
    assert mod.tracked_skill_bodies(tmp_path) is None


def test_cli_exit_codes(tmp_path):
    g = tmp_path / "g.yaml"; s = tmp_path / "s.yaml"; d = tmp_path / "skills"
    g.write_text(yaml.safe_dump({"gaps": [{"id": "gap-001", "status": "forged", "forged_into": "s1"}]}))
    s.write_text(yaml.safe_dump({"skills": {"s1": {"gap_ref": "gap-001"}}}))
    (d / "s1").mkdir(parents=True); (d / "s1" / "SKILL.md").write_text("x")
    ok = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert ok.returncode == 0 and "PASS" in ok.stdout, ok.stderr
    (d / "s1" / "SKILL.md").unlink()
    bad = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert bad.returncode == 1 and "PHANTOM FORGE" in bad.stderr
    g.write_text(yaml.safe_dump({"gaps": []})); s.write_text(yaml.safe_dump({"skills": {}}))
    empty = subprocess.run([sys.executable, str(SCRIPT), str(g), str(s), str(d)], capture_output=True, text=True)
    assert empty.returncode == 2, "an empty scan must not read as a pass"


# --- age gate (D2) and finding scope (D1): a forge in flight is not a phantom, and only the stores' own
# findings may move a shared floor.

TODAY = date(2026, 11, 24)
TIP = int(datetime(2026, 11, 24, 13, 23, 41, tzinfo=timezone.utc).timestamp())
WORKER = ("refs/workers/alpha/sid", TIP)  # what worker_ref_bodies() returns for a body at a worker ref's tip


def audit_at(gaps, skills, present=(), where=None):
    return mod.audit({"gaps": gaps}, {"skills": skills}, lambda n: n in present, where=where, today=TODAY)


def _fresh(forged="2026-11-24"):
    return ([{"id": "gap-030", "status": "forged", "forged_into": "fresh"}],
            {"fresh": {"gap_ref": "gap-030", "forged_date": forged}})


def test_a_body_on_a_worker_ref_inside_the_window_is_pending_not_a_phantom():
    gaps, skills = _fresh()
    f, _ = audit_at(gaps, skills, where={"fresh": WORKER})
    assert len(f) == 1 and f[0].startswith("PENDING DELIVERY") and f[0].scope == mod.BOX
    assert "gap-030" in f[0] and "refs/workers/alpha/sid" in f[0] and "2026-11-24T13:23:41Z" in f[0]


def test_the_same_skill_on_no_worker_ref_is_a_phantom_at_once():
    gaps, skills = _fresh()
    for where in (None, {}):
        f, _ = audit_at(gaps, skills, where=where)
        assert len(f) == 1 and f[0].startswith("PHANTOM FORGE") and f[0].scope == mod.BOX
        assert ".claude/skills/fresh/SKILL.md" in f[0]


def test_the_age_out_turns_a_pending_body_back_into_a_phantom():
    for days, kind in ((mod.PENDING_DAYS, "PENDING DELIVERY"), (mod.PENDING_DAYS + 1, "PHANTOM FORGE")):
        gaps, skills = _fresh(forged=(TODAY - timedelta(days=days)).isoformat())
        f, _ = audit_at(gaps, skills, where={"fresh": WORKER})
        assert len(f) == 1 and f[0].startswith(kind), (days, f)


def test_forged_date_shapes_an_absent_or_unreadable_one_can_never_be_pending():
    gaps, skills = _fresh()
    for value, kind in ((None, "PHANTOM FORGE"), ("not a date", "PHANTOM FORGE"), (12, "PHANTOM FORGE"),
                        (TODAY, "PENDING DELIVERY"), (datetime(2026, 11, 24, 8, 0), "PENDING DELIVERY"),
                        ("2026-11-24T08:00:00", "PENDING DELIVERY")):
        skills["fresh"]["forged_date"] = value
        f, _ = audit_at(gaps, skills, where={"fresh": WORKER})
        assert len(f) == 1 and f[0].startswith(kind), (value, f)
    del skills["fresh"]["forged_date"]
    f, _ = audit_at(gaps, skills, where={"fresh": WORKER})
    assert len(f) == 1 and f[0].startswith("PHANTOM FORGE")


def test_a_skill_the_registry_does_not_know_cannot_be_pending():
    # forged_into names no registry row: no forged_date to age and nothing in flight, so both findings stand.
    f, _ = audit_at([{"id": "gap-040", "status": "forged", "forged_into": "ghost"}], {}, where={"ghost": WORKER})
    assert [x.scope for x in f] == [mod.STORE, mod.BOX] and all(x.startswith("PHANTOM FORGE") for x in f)


def test_a_gap_named_only_by_a_skill_whose_body_is_in_flight_is_pending():
    gaps = [{"id": "gap-020", "status": "forged"}]
    skills = {"s1": {"gap_ref": "gap-020", "forged_date": "2026-11-24"}}
    f, _ = audit_at(gaps, skills, where={"s1": WORKER})
    assert len(f) == 1 and f[0].startswith("PENDING DELIVERY") and "gap-020" in f[0] and "s1" in f[0]
    f, _ = audit_at(gaps, skills)
    assert len(f) == 1 and f[0].startswith("PHANTOM FORGE") and f[0].scope == mod.BOX


def test_scope_says_what_a_finding_depends_on():
    gaps = [{"id": "gap-001", "status": "forged"},                               # no registry row names it: stores
            {"id": "gap-002", "status": "registered", "forged_into": "ghost"}]   # not in the registry: stores; no body: box
    f, _ = audit_at(gaps, {"s1": {"gap_ref": "gap-99"}})                         # gap-99 is no gap: stores
    assert [(x.split(":")[0], x.scope) for x in f] == [
        ("PHANTOM FORGE", mod.STORE), ("PHANTOM FORGE", mod.STORE), ("PHANTOM FORGE", mod.BOX), ("DANGLING REF", mod.STORE)]
    assert all(isinstance(x, str) for x in f)


def test_an_untracked_body_is_box_scope():
    f = mod.audit_tracked({"skills": {"s1": {}}}, lambda n: True, set())
    assert len(f) == 1 and f[0].scope == mod.BOX


def _git(cwd, *args, when=None):
    env = dict(os.environ)
    if when:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                          env=env).stdout.strip()


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "base.txt").write_text("base")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _add_body(repo, name, when=None):
    body = repo / ".claude" / "skills" / name / "SKILL.md"
    body.parent.mkdir(parents=True, exist_ok=True)
    body.write_text("x")
    _git(repo, "add", "--", str(body.relative_to(repo)))
    _git(repo, "commit", "-q", "-m", f"forge {name}", when=when)
    return _git(repo, "rev-parse", "HEAD")


def test_worker_ref_bodies_reads_the_tip_of_worker_refs_only(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    forged = _add_body(repo, "fresh", when="2026-11-20T10:00:00+00:00")
    _git(repo, "update-ref", "refs/workers/alpha/old", forged)
    newer = _add_body(repo, "other-skill", when="2026-11-22T10:00:00+00:00")  # its tip still carries fresh
    _git(repo, "update-ref", "refs/workers/alpha/new", newer)
    elsewhere = _add_body(repo, "elsewhere", when="2026-11-23T10:00:00+00:00")
    _git(repo, "update-ref", "refs/heads/not-a-worker", elsewhere)              # control: not a refs/workers ref
    _git(repo, "reset", "-q", "--hard", base)                                   # the tree carries none of them
    found = mod.worker_ref_bodies(repo, ["fresh", "other-skill", "elsewhere", "absent"])
    assert set(found) == {"fresh", "other-skill"}, found
    assert found["fresh"] == ("refs/workers/alpha/new", int(datetime(2026, 11, 22, 10, tzinfo=timezone.utc).timestamp()))
    assert found["other-skill"][0] == "refs/workers/alpha/new"


def test_worker_ref_bodies_does_not_count_a_body_the_tip_deleted(tmp_path):
    repo = _repo(tmp_path)
    added = _add_body(repo, "gone")
    _git(repo, "rm", "-q", "--", ".claude/skills/gone/SKILL.md")
    _git(repo, "commit", "-q", "-m", "delete gone")
    _git(repo, "update-ref", "refs/workers/alpha/after-delete", _git(repo, "rev-parse", "HEAD"))
    assert mod.worker_ref_bodies(repo, ["gone"]) == {}
    _git(repo, "update-ref", "refs/workers/alpha/at-add", added)  # control: a tip that still carries it finds it
    assert list(mod.worker_ref_bodies(repo, ["gone"])) == ["gone"]


def test_worker_ref_bodies_edges(tmp_path):
    (tmp_path / "plain").mkdir()
    assert mod.worker_ref_bodies(tmp_path / "plain", ["fresh"]) is None          # no work tree: the axis is skipped
    repo = _repo(tmp_path)
    assert mod.worker_ref_bodies(repo, []) == {}                                  # nothing asked
    assert mod.worker_ref_bodies(repo, ["fresh"]) == {}                           # no worker ref at all
    assert mod.worker_ref_bodies(repo, ["a b", "../x", "", "x\ny", None]) == {}   # not skill names: never reach git
    with pytest.raises(RuntimeError):
        mod.worker_ref_bodies(tmp_path / "missing-dir", ["fresh"])                # unreadable is not a vacuous pass


def test_audit_live_two_way_a_worker_ref_makes_a_missing_body_pending_and_removing_it_a_phantom(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/workers/alpha/s1", _add_body(repo, "fresh"))
    _git(repo, "reset", "-q", "--hard", base)
    today = date.today()
    gaps = {"gaps": [{"id": "gap-030", "status": "forged", "forged_into": "fresh"}]}
    skills = {"skills": {"fresh": {"gap_ref": "gap-030", "forged_date": today.isoformat()}}}
    exists = lambda n: (repo / ".claude" / "skills" / n / "SKILL.md").is_file()  # noqa: E731
    f, _ = mod.audit_live(gaps, skills, exists, repo, today=today)
    assert [x.split(":")[0] for x in f] == ["PENDING DELIVERY"]
    _git(repo, "update-ref", "-d", "refs/workers/alpha/s1")
    f, _ = mod.audit_live(gaps, skills, exists, repo, today=today)
    assert [x.split(":")[0] for x in f] == ["PHANTOM FORGE"] and f[0].scope == mod.BOX


def test_cli_pending_is_a_note_that_does_not_fail_but_a_defect_does(tmp_path, monkeypatch, capsys):
    g, s = tmp_path / "g.yaml", tmp_path / "s.yaml"
    g.write_text(yaml.safe_dump({"gaps": [{"id": "gap-001"}]}))
    s.write_text(yaml.safe_dump({"skills": {"s1": {}}}))
    pending = mod.Finding("PENDING DELIVERY: gap-030 forged_into=fresh: skill fresh has no SKILL.md in this tree", mod.BOX)
    defect = mod.Finding("DANGLING REF: forged skill s1 gap_ref=gap-99 is not an id in skill-gaps.yaml", mod.STORE)
    monkeypatch.setattr(mod, "audit_live", lambda *a, **k: ([pending], {"gaps": 1, "skills": 1}))
    assert mod.main(["x", str(g), str(s)]) == 0
    out = capsys.readouterr()
    assert "PASS" in out.out and "NOTE: PENDING DELIVERY" in out.out
    monkeypatch.setattr(mod, "audit_live", lambda *a, **k: ([pending, defect], {"gaps": 1, "skills": 1}))
    assert mod.main(["x", str(g), str(s)]) == 1
    out = capsys.readouterr()
    assert "FAIL: 1 forge-claim" in out.err and "DANGLING REF" in out.err and "NOTE: PENDING DELIVERY" in out.out
