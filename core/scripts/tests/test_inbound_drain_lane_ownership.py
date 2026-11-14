"""Lane ownership and the final move for core/scripts/inbound_drain.py ().

THE DEFECT. The drain makes its lanes on first touch, with ``mkdir``, which gives a directory to
whoever runs it. A pass an operator runs as root therefore leaves ``processed/`` as ``0:0``
inside a spool the service account owns. The service's next pass applies a record and then dies
on the final move with PermissionError 13, because that move had no guard, and the record sits in
``processing/`` already applied. Measured on a live spool and replayed with four arms and a
control; the ``test_arm_*`` tests below are that replay.

WHAT IS REAL. The service identity is a subprocess started with ``user=``/``group=`` (the setuid
``setpriv`` does), so no ownership in the arms is a mock. The tests that need it skip, with the
reason, where the runner is not root or cannot run Python as another uid. The final-move tests
and the branch tests need neither, so they run on every runner.

The appliers are the seam, as in test_inbound_drain_engine.py: ``_apply_directive`` is replaced by
a stub that records the record it was given and returns the verdict the test chooses.

THE RECORD A PASS REWRITES (g-363-349, measured as g-363-277). ``_record_outcome`` writes a temp
file, so a pass run as root made it ``0:0``, and the record the service account had queued, at 0600
as the writer queues it, could no longer be read by that account. The last section of this file
replays that with the same real uids, then a link planted where the temp name was and a platform
with no ``os.fchown``; those two need no root. ``_apply_knowledge`` is the seam there.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

DRAIN_PATH = Path(__file__).resolve().parents[1] / "inbound_drain.py"
SERVICE_ID = 54321  # the account that owns the spool; it need not exist in the passwd file
OTHER_ID = 54322  # a third account, for a directory that is neither root's nor the service's


def _load_drain():
    spec = importlib.util.spec_from_file_location("inbound_drain_lane_ownership_under_test", DRAIN_PATH)
    assert spec and spec.loader, f"cannot load {DRAIN_PATH}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


drain = _load_drain()

# One child for every arm: it loads the drain module BY PATH as whichever process it runs as,
# does one thing to a spool, and prints what happened as one JSON line.
_CHILD = textwrap.dedent('''\
    import importlib.util, json, os, sys
    from pathlib import Path
    sys.dont_write_bytecode = True
    module_path, op, env_dir = sys.argv[1:4]
    spec = importlib.util.spec_from_file_location("drain_as_a_child", module_path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    env = Path(env_dir)
    out = {"euid": os.geteuid()}
    applied = []
    try:
        if op == "probe":
            out["ok"] = True
        elif op == "lane":
            m._lane(env, "processed")
            out["ok"] = True
        elif op == "move":
            rec = env / "processing" / "rec-move.json"
            rec.write_text("{}")
            m._move(rec, m._lane(env, "processed"))
            out["ok"] = True
        elif op == "drain":
            def applier(record, source, asp_id, **kw):
                applied.append(record["n"])
                return m.PROCESSED, "applied by the stub"
            m._apply_directive = applier
            res = m._drain_records(env, apply=True, source="world", asp_id="asp-363",
                                   max_records=0, tmp_age_min=60, spool_root=env.parent)
            out.update(ok=True, processed=res["processed"], unmoved=res["unmoved"],
                       entries=[[e["file"], e.get("unmoved")] for e in res["records"]])
        elif op == "knowledge":
            m._handles_provisioned = lambda: True
            def knowledge(record, *, spool_root, retention_dir=None, report=None):
                return m.PROCESSED, "applied by the stub"
            m._apply_knowledge = knowledge
            res = m._drain_records(env, apply=True, source="world", asp_id="asp-363",
                                   max_records=0, tmp_age_min=60, spool_root=env.parent)
            out.update(ok=True, processed=res["processed"], unmoved=res["unmoved"],
                       errors=[e["outcome_error"] for e in res["records"] if e.get("outcome_error")])
        elif op == "read":
            out.update(ok=True, sizes={p.name: len(p.read_bytes())
                                       for p in sorted((env / "processed").iterdir())})
    except OSError as exc:
        out.update(ok=False, errno=exc.errno, error=type(exc).__name__)
    out["applied"] = applied
    print(json.dumps(out))
''')


def run_as(op, env, *, root):
    """Run ``op`` on ``env`` as root or as the service account; return the child's report."""
    who = {} if root else {"user": SERVICE_ID, "group": SERVICE_ID, "extra_groups": []}
    proc = subprocess.run([sys.executable, "-c", _CHILD, str(DRAIN_PATH), op, str(env)],
                          capture_output=True, text=True, timeout=120, **who)
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        raise AssertionError(f"child ({op}, root={root}) rc={proc.returncode}: {proc.stderr[-600:]}")
    return json.loads(lines[-1])


@pytest.fixture(scope="module")
def service():
    """Skip, with the reason, unless this runner is root AND can start Python as the service uid."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        pytest.skip("the ownership arms need a runner that is root: nobody else can show them")
    try:
        run_as("probe", Path("/"), root=False)
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
        pytest.skip(f"cannot run Python as uid {SERVICE_ID} on this runner: {exc}")


@pytest.fixture
def spool(service):
    """A spool directory the service account owns, inside a directory it can walk to."""
    base = Path(tempfile.mkdtemp(prefix="drain-lane-own-"))
    os.chmod(base, 0o755)
    root = base / "spool"
    root.mkdir()
    os.chown(root, SERVICE_ID, SERVICE_ID)
    try:
        yield root
    finally:
        shutil.rmtree(base, ignore_errors=True)


def make_env(spool, name, lanes=("inbound", "processing")):
    env = spool / name
    env.mkdir()
    os.chown(env, SERVICE_ID, SERVICE_ID)
    for lane in lanes:
        (env / lane).mkdir()
        os.chown(env / lane, SERVICE_ID, SERVICE_ID)
    return env


def owner(path):
    st = os.lstat(path)
    return (st.st_uid, st.st_gid)


def queue(env, n, *, chown_to=None):
    rec = env / "inbound" / f"2026-10-29T21-00-0{n}-rec{n}.json"
    rec.write_text(json.dumps({"kind": "directive", "n": n, "text": "replay"}), encoding="utf-8")
    if chown_to is not None:
        os.chown(rec, chown_to, chown_to)
    return rec


# --- the four arms, real root and a real second uid ---------------------------------------


def test_arm_1_control_a_lane_the_service_owns_takes_the_move(spool):
    env = make_env(spool, "env1", lanes=("inbound", "processing", "processed"))
    out = run_as("move", env, root=False)
    assert out["ok"], out
    assert (env / "processed" / "rec-move.json").is_file()


def test_arm_2_a_lane_root_made_refuses_the_service(spool):
    """The failure the fix exists for, and the control for arms 3 and 4: without it they would
    pass in an environment where the service could write anywhere."""
    env = make_env(spool, "env2")
    (env / "processed").mkdir()
    os.chmod(env / "processed", 0o755)
    assert owner(env / "processed") == (0, 0)
    out = run_as("move", env, root=False)
    assert (out["ok"], out.get("errno"), out.get("error")) == (False, 13, "PermissionError")


def test_arm_3_root_makes_a_new_lane_owned_by_the_owner_of_the_spool_directory(spool):
    env = make_env(spool, "env3")
    out = run_as("lane", env, root=True)
    assert out["ok"] and out["euid"] == 0, out
    assert owner(env / "processed") == (SERVICE_ID, SERVICE_ID), (
        "a lane root creates must belong to the owner of the directory it lives in")


def test_arm_4_the_service_then_moves_into_the_lane_root_made(spool):
    env = make_env(spool, "env4")
    run_as("lane", env, root=True)
    out = run_as("move", env, root=False)
    assert out["ok"], out
    assert (env / "processed" / "rec-move.json").is_file()


# --- what else the helper does, and refuses to do, as real root ---------------------------


def test_every_directory_a_call_creates_belongs_to_the_owner_and_the_identity_comes_back(spool):
    """One mkdir -p made by the owner, so the middle directory is the owner's too, and root is
    root again afterwards."""
    env = make_env(spool, "env5")
    before = (os.geteuid(), os.getegid())
    drain._ensure_dir(env / "a" / "b")
    assert (os.geteuid(), os.getegid()) == before, "the pass kept the owner's identity"
    assert owner(env / "a") == owner(env / "a" / "b") == (SERVICE_ID, SERVICE_ID)


def test_a_lane_that_already_exists_keeps_its_owner(spool):
    """An existing lane is not touched. One root made earlier is the operator's to correct
    (g-374-449): healing it would be a chown, and the pass chowns nothing."""
    env = make_env(spool, "env6", lanes=("inbound", "processing", "processed", "rejected"))
    os.chown(env / "processed", 0, 0)
    os.chown(env / "rejected", OTHER_ID, OTHER_ID)
    run_as("lane", env, root=True)
    drain._lane(env, "rejected")
    assert owner(env / "processed") == (0, 0)
    assert owner(env / "rejected") == (OTHER_ID, OTHER_ID)


def test_nothing_is_chowned_so_a_planted_link_changes_no_owner(spool, monkeypatch):
    """The spool belongs to the account the pass serves, so that account can plant a link where a
    lane will go, and a root chown would follow it (guard-7754). The pass chowns nothing at all."""
    victim = spool.parent / "victim"
    victim.mkdir()
    env = make_env(spool, "env7")
    os.symlink(victim, env / "processed")

    def off_limits(*args, **kwargs):
        raise AssertionError("the lane helper must not chown anything")

    for name in ("chown", "lchown", "fchown"):
        monkeypatch.setattr(os, name, off_limits)
    drain._ensure_dir(env / "processed")
    drain._ensure_dir(env / "inbound" / "x")
    assert owner(victim) == (0, 0)


def test_a_pass_that_cannot_take_the_owners_identity_makes_nothing_and_raises(spool, monkeypatch):
    """Fail closed. A box without the right to change identity must not fall back to a root-made
    lane: that is the defect, and it would sit there as an existing lane for the next pass."""
    env = make_env(spool, "env8")
    before = (os.geteuid(), os.getegid())

    def refuse(uid):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "seteuid", refuse)
    with pytest.raises(PermissionError):
        drain._ensure_dir(env / "processed")
    assert not (env / "processed").exists()
    assert (os.geteuid(), os.getegid()) == before


def test_the_identity_comes_back_when_the_owner_cannot_make_the_directory(spool):
    """The owner cannot write its own spool directory, so the mkdir fails the way the owner's
    would (root's would have succeeded); root must still be root afterwards, or every later step
    of the pass runs as the owner."""
    env = make_env(spool, "env9")
    os.chmod(env, 0o555)
    before = (os.geteuid(), os.getegid())
    with pytest.raises(PermissionError):
        drain._ensure_dir(env / "processed")
    assert (os.geteuid(), os.getegid()) == before
    assert not (env / "processed").exists()


def test_a_root_pass_then_a_service_pass_leaves_every_record_in_processed(spool):
    env = make_env(spool, "env10")
    queue(env, 1, chown_to=SERVICE_ID)
    first = run_as("drain", env, root=True)
    queue(env, 2, chown_to=SERVICE_ID)
    second = run_as("drain", env, root=False)
    assert (first["ok"], first["unmoved"]) == (True, 0), first
    assert (second["ok"], second["processed"], second["unmoved"]) == (True, 1, 0), second
    assert second["applied"] == [2]
    assert len(os.listdir(env / "processed")) == 2
    assert os.listdir(env / "processing") == []


def test_a_pass_over_a_lane_root_made_earlier_reports_unmoved_instead_of_aborting(spool):
    """The live shape, with the real PermissionError: the lane exists and is root's, so the
    service applies each record and cannot move it. Both are applied, both are named, and the
    pass reached the second record, which an abort at the first would not have."""
    env = make_env(spool, "env11")
    (env / "processed").mkdir()
    queue(env, 1, chown_to=SERVICE_ID)
    queue(env, 2, chown_to=SERVICE_ID)
    out = run_as("drain", env, root=False)
    assert out["ok"], out
    assert out["applied"] == [1, 2]
    assert (out["processed"], out["unmoved"]) == (2, 2)
    assert all("PermissionError" in why for _, why in out["entries"]), out["entries"]
    assert len(os.listdir(env / "processing")) == 2
    assert os.listdir(env / "processed") == []


# --- a failed final move, on every runner -------------------------------------------------


@pytest.fixture
def lone_env(tmp_path, monkeypatch):
    env = tmp_path / "spool" / "env-under-test"
    (env / "inbound").mkdir(parents=True)
    applied = []

    def applier(record, source, asp_id, **kw):
        applied.append(record["n"])
        return drain.PROCESSED, "applied by the stub"

    monkeypatch.setattr(drain, "_apply_directive", applier)
    return env, applied


def run_pass(env):
    return drain._drain_records(env, apply=True, source="world", asp_id="asp-363",
                                max_records=0, tmp_age_min=60, spool_root=env.parent)


def break_the_final_move(monkeypatch, lane, exc):
    """Fail every move INTO ``lane`` and leave the claim, which goes to processing/, alone."""
    real = drain._move

    def move(src, dest_dir):
        if Path(dest_dir).name == lane:
            raise exc
        return real(src, dest_dir)

    monkeypatch.setattr(drain, "_move", move)


def test_a_failed_final_move_is_reported_and_the_pass_goes_on(lone_env, monkeypatch):
    env, applied = lone_env
    queue(env, 1)
    queue(env, 2)
    break_the_final_move(monkeypatch, "processed", PermissionError(13, "Permission denied"))
    res = run_pass(env)
    assert applied == [1, 2], "the second record was never reached: the first move aborted the pass"
    assert (res["claimed"], res["processed"], res["failed"], res["unmoved"]) == (2, 2, 0, 2)
    assert all("PermissionError" in e["unmoved"] for e in res["records"])
    assert len(os.listdir(env / "processing")) == 2, "an applied record was lost or moved"
    assert os.listdir(env / "processed") == []


def test_a_pass_whose_moves_all_work_reports_none_unmoved(lone_env):
    env, applied = lone_env
    queue(env, 1)
    queue(env, 2)
    res = run_pass(env)
    assert (res["processed"], res["unmoved"]) == (2, 0)
    assert all("unmoved" not in e for e in res["records"])
    assert os.listdir(env / "processing") == []


def test_a_refused_record_whose_move_fails_is_reported_the_same_way(lone_env, monkeypatch):
    env, _ = lone_env
    monkeypatch.setattr(drain, "_apply_directive", lambda *a, **k: (drain.REJECTED, "duplicate"))
    queue(env, 1)
    break_the_final_move(monkeypatch, "rejected", OSError(28, "No space left on device"))
    res = run_pass(env)
    assert (res["rejected"], res["unmoved"]) == (1, 1)
    assert "No space left on device" in res["records"][0]["unmoved"]


def _main(env, *flags):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = drain.main(["--root", str(env.parent), "--environment-key", env.name, "--apply",
                         "--aspiration", "asp-363", *flags])
    return rc, out.getvalue()


def test_an_unmoved_record_makes_the_pass_exit_2_and_is_on_both_lines(lone_env, monkeypatch):
    env, _ = lone_env
    queue(env, 1)
    break_the_final_move(monkeypatch, "processed", PermissionError(13, "Permission denied"))
    rc, text = _main(env)
    assert rc == 2, "a record left claimed must not report success"
    assert " unmoved=1 " in text
    assert "[left in processing/: PermissionError" in text


def test_a_clean_pass_exits_0_and_prints_unmoved_0(lone_env):
    env, _ = lone_env
    queue(env, 1)
    rc, text = _main(env)
    assert rc == 0
    assert " unmoved=0 " in text and "left in processing/" not in text


def test_the_json_document_carries_the_count_and_the_reason(lone_env, monkeypatch):
    env, _ = lone_env
    queue(env, 1)
    break_the_final_move(monkeypatch, "processed", PermissionError(13, "Permission denied"))
    rc, text = _main(env, "--json")
    (result,) = json.loads(text)["environments"]
    assert result["unmoved"] == 1
    assert "PermissionError" in result["records"][0]["unmoved"]


# --- the helper's branches, on every runner -----------------------------------------------


def forbid_identity_changes(monkeypatch):
    def forbidden(*args):
        raise AssertionError("this pass must not change identity")

    monkeypatch.setattr(os, "seteuid", forbidden, raising=False)
    monkeypatch.setattr(os, "setegid", forbidden, raising=False)


def pretend_owned_by_another(monkeypatch, directory, uid=4242, gid=4343):
    """Make os.stat report ``directory`` as owned by an account that is not root, whoever the
    runner is. Without it a root runner's temp directory is root's, root has nobody to become,
    and a test that forbids the identity change passes for the wrong reason."""
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if isinstance(path, (str, os.PathLike)) and Path(path) == directory:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, gid,
                                   st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
        return st

    monkeypatch.setattr(os, "stat", stat)


def test_a_pass_that_is_not_root_never_takes_another_identity(tmp_path, monkeypatch):
    pretend_owned_by_another(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    forbid_identity_changes(monkeypatch)
    assert drain._lane(tmp_path, "processed").is_dir()


def test_root_takes_no_identity_for_a_lane_that_exists(tmp_path, monkeypatch):
    (tmp_path / "processed").mkdir()
    pretend_owned_by_another(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    forbid_identity_changes(monkeypatch)
    assert drain._lane(tmp_path, "processed").is_dir()


def test_a_directory_made_in_one_the_pass_owns_is_made_without_changing_identity(tmp_path, monkeypatch):
    """Runs as whoever the runner is: root making it in a directory root owns, or a user making
    it in its own. Neither has anyone to become."""
    forbid_identity_changes(monkeypatch)
    drain._ensure_dir(tmp_path / "a" / "b")
    assert (tmp_path / "a" / "b").is_dir()


def test_a_platform_with_no_geteuid_makes_the_directory_as_it_always_did(tmp_path, monkeypatch):
    """Windows has no os.geteuid and no root to be; the directory is made without a call to it."""
    pretend_owned_by_another(monkeypatch, tmp_path)
    monkeypatch.delattr(os, "geteuid", raising=False)
    forbid_identity_changes(monkeypatch)
    drain._ensure_dir(tmp_path / "a" / "b")
    assert (tmp_path / "a" / "b").is_dir()


def test_root_takes_the_owners_group_then_user_and_gives_them_back_in_the_other_order(tmp_path, monkeypatch):
    """The order is not decoration: once the user is the owner's, root's right to change the group
    is gone, and giving the user back first is what lets the group come back."""
    calls = []
    pretend_owned_by_another(monkeypatch, tmp_path, uid=4242, gid=4343)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "getegid", lambda: 7, raising=False)
    monkeypatch.setattr(os, "setegid", lambda gid: calls.append(("setegid", gid)), raising=False)
    monkeypatch.setattr(os, "seteuid", lambda uid: calls.append(("seteuid", uid)), raising=False)
    lane = drain._lane(tmp_path, "processed")
    assert lane.is_dir()
    assert calls == [("setegid", 4343), ("seteuid", 4242), ("seteuid", 0), ("setegid", 7)]


# --- the record a pass rewrites keeps its owner and its mode () ------------------

posix_only = pytest.mark.skipif(not hasattr(os, "fchown"),
                                reason="mode bits and descriptor calls are POSIX: nothing to show elsewhere")


def queue_knowledge(env, *, owner=None, mode=0o600):
    """A member's edit as the writer queues it: 0600 unless the test says otherwise."""
    rec = env / "inbound" / "2026-11-13T09-00-01-know1.json"
    rec.write_text(json.dumps({"kind": "knowledge", "handle": "h-replay", "op": "edit",
                               "text": "replay text", "base": "",
                               "queued_at": "2026-11-13T09:00:01+00:00"}), encoding="utf-8")
    if owner is not None:
        os.chown(rec, owner, owner)
    os.chmod(rec, mode)
    return rec


def the_one_record_in(lane):
    """The only record a lane holds, and its (uid, gid, mode)."""
    (record,) = lane.iterdir()
    st = os.lstat(record)
    return record, (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def test_a_root_pass_hands_the_rewritten_record_back_to_the_account_that_queued_it(spool):
    """The defect: the temp file is the pass's own, so a root pass left the record 0:0 and the
    account that queued it, which owns the lane, could no longer read it (g-363-277)."""
    env = make_env(spool, "env12")
    queue_knowledge(env, owner=SERVICE_ID, mode=0o600)
    out = run_as("knowledge", env, root=True)
    assert out["ok"] and out["euid"] == 0, out
    assert (out["processed"], out["unmoved"], out["errors"]) == (1, 0, []), out
    record, who = the_one_record_in(env / "processed")
    assert who == (SERVICE_ID, SERVICE_ID, 0o600)
    assert json.loads(record.read_text(encoding="utf-8"))["outcome"]["result"] == "applied"
    read = run_as("read", env, root=False)
    assert read["ok"], f"the account that queued the record cannot read it after a root pass: {read}"
    assert read["sizes"] == {record.name: record.stat().st_size}
    assert os.listdir(env / "processing") == []


def test_a_pass_that_is_not_root_rewrites_a_record_another_account_queued_and_keeps_its_mode(spool):
    """A pass that is not root cannot give a file away, so the refusal is tolerated: the outcome
    lands, the mode is kept, and the record belongs to the account that ran the pass, as before."""
    env = make_env(spool, "env13")
    queue_knowledge(env, owner=OTHER_ID, mode=0o644)
    out = run_as("knowledge", env, root=False)
    assert out["ok"] and out["euid"] == SERVICE_ID, out
    assert (out["processed"], out["unmoved"], out["errors"]) == (1, 0, []), out
    record, who = the_one_record_in(env / "processed")
    assert who == (SERVICE_ID, SERVICE_ID, 0o644)
    assert json.loads(record.read_text(encoding="utf-8"))["outcome"]["result"] == "applied"


def a_claimed_record_and_a_victim(tmp_path, monkeypatch, *, queuer=None):
    """A claimed record at 0777 (the queuer's choice, which a chmod through a link would copy),
    a victim file at 0600, and a mkstemp that puts a link to the victim where the temp name was."""
    claimed = tmp_path / "processing" / "rec.json"
    claimed.parent.mkdir()
    claimed.write_text("{}", encoding="utf-8")
    if queuer is not None:
        os.chown(claimed, queuer, queuer)
    os.chmod(claimed, 0o777)
    guarded = tmp_path / "guarded"
    guarded.mkdir()
    os.chmod(guarded, 0o700)
    victim = guarded / "victim.txt"
    victim.write_text("not the drain's to touch", encoding="utf-8")
    os.chmod(victim, 0o600)
    real = tempfile.mkstemp

    def mkstemp_then_swap(*args, **kwargs):
        fd, name = real(*args, **kwargs)
        os.unlink(name)
        os.symlink(victim, name)
        return fd, name

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp_then_swap)
    return claimed, victim


@posix_only
def test_a_link_planted_where_the_temp_file_was_is_not_followed(tmp_path, monkeypatch):
    """Runs on every POSIX runner. A path-based chmod on the temp name follows a link put there
    after mkstemp and changes the file it points at; the open descriptor cannot be redirected
    (guard-7754). The link is what lands in the lane either way, so the proof is the victim's mode."""
    claimed, victim = a_claimed_record_and_a_victim(tmp_path, monkeypatch)
    drain._record_outcome(claimed, {"kind": "knowledge"}, {"result": "applied"})
    assert os.path.islink(claimed), "the swap did not reach the lane, so this arm proves nothing"
    assert stat.S_IMODE(os.lstat(victim).st_mode) == 0o600


def test_a_root_pass_does_not_give_a_planted_links_target_to_the_account_that_queued_the_record(
        service, tmp_path, monkeypatch):
    """The sharper half, and the one the descriptor exists for now that the pass gives files away:
    a chown by NAME would follow the link and hand a file root owns to the account that queued
    the record (guard-7754). Needs a root runner, like the arms above that chown."""
    claimed, victim = a_claimed_record_and_a_victim(tmp_path, monkeypatch, queuer=SERVICE_ID)
    drain._record_outcome(claimed, {"kind": "knowledge"}, {"result": "applied"})
    assert os.path.islink(claimed), "the swap did not reach the lane, so this arm proves nothing"
    st = os.lstat(victim)
    assert (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (0, 0, 0o600)


@pytest.fixture
def knowledge_env(tmp_path, monkeypatch):
    env = tmp_path / "spool" / "env-under-test"
    (env / "inbound").mkdir(parents=True)
    monkeypatch.setattr(drain, "_handles_provisioned", lambda: True)
    monkeypatch.setattr(drain, "_apply_knowledge",
                        lambda record, **kw: (drain.PROCESSED, "applied by the stub"))
    return env


@posix_only
def test_a_pass_keeps_the_mode_of_the_record_it_rewrites(knowledge_env):
    """The half of the rewrite that was always there, on whoever runs the suite: the temp file is
    made private, so a record queued at 0644 only keeps 0644 if the mode is put back."""
    queue_knowledge(knowledge_env, mode=0o644)
    res = run_pass(knowledge_env)
    assert (res["claimed"], res["processed"], res["unmoved"]) == (1, 1, 0)
    assert "outcome_error" not in res["records"][0], res["records"][0]
    record, who = the_one_record_in(knowledge_env / "processed")
    assert who[2] == 0o644
    assert json.loads(record.read_text(encoding="utf-8"))["outcome"]["result"] == "applied"


@posix_only
def test_a_platform_with_no_fchown_copies_the_mode_by_path_and_the_pass_completes(knowledge_env, monkeypatch):
    """Windows has neither call. Both are deleted from ``os`` here, as the replay did: the pass
    must finish, with the outcome in the record, its mode kept and no outcome_error."""
    monkeypatch.delattr(os, "fchown")
    monkeypatch.delattr(os, "fchmod")
    queue_knowledge(knowledge_env, mode=0o640)
    res = run_pass(knowledge_env)
    assert (res["claimed"], res["processed"], res["unmoved"]) == (1, 1, 0)
    assert "outcome_error" not in res["records"][0], res["records"][0]
    record, who = the_one_record_in(knowledge_env / "processed")
    assert who[2] == 0o640
    assert json.loads(record.read_text(encoding="utf-8"))["outcome"]["result"] == "applied"
