""" — host-level evidence for the per-Body cutover lane.

A box with no live Body and no carrier of its own (a cron tick keeps its checkout
current, nobody can start an agent there) was judged by the newest carrier a long-closed
Body left behind, and read `dormant_host_unproven` once that carrier's base went stale or
predated a seam. The box's own sync tick now pushes refs/hosts/<name>, and the lane reads
that ref as the host's evidence.

Three layers, because each one alone can stay green while the verdict never moves
(guard-1943): the pure decision core (`evaluate_bodies`), the `cmd_check` wiring, and the
real git path, writer to reader, against hermetic tmp repos.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "store_cutover_check_host_refs", SCRIPTS / "store-cutover-check.py")
scc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scc)

NOW = datetime(2026, 11, 6, 12, 0, 0)
OLD = "1" * 40          # the base of a long-closed Body's carrier
NEW = "2" * 40          # the base a host ref reports
OTHER = "3" * 40
COMPLETE = {"complete": True, "read_via": "authoritative", "reason": None}
CLOSED = frozenset({"closed-pending-merge", "merged", "closed-stale", "closed-graceful"})
STALE = 7 * 60          # minutes: just past the 6 h liveness window
LONG = 562 * 60         # a closed Body's carrier, 562 h old


def _ts(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _row(sid, *, agent="alpha", host="box-1", minutes_ago=5, base=OLD, state="active"):
    doc = {"sid": sid, "agent": agent, "host": host, "ts": _ts(minutes_ago),
           "body_state": state}
    if base is not None:
        doc["main_base"] = base
    return {"agent": agent, "sid": sid, "doc": doc}


def _live(host="box-1", base=NEW):
    return _row("5115" * 2, host=host, base=base)


def _gone(host="box-gone", base=OLD, minutes_ago=LONG):
    """The only carrier an agentless host ever had: a closed Body's, weeks old."""
    return _row("c10c" * 2, agent="bravo", host=host, minutes_ago=minutes_ago,
                base=base, state="closed-stale")


def _ref(base, minutes_ago=5):
    """What _read_host_refs returns for one host: the base and its commit date."""
    return {"base": base, "ts": NOW - timedelta(minutes=minutes_ago)}


class _Prover:
    def __init__(self, verdicts=None):
        self.verdicts = verdicts or {}
        self.calls = []

    def __call__(self, base):
        self.calls.append(base)
        return self.verdicts.get(base, {"proven": True, "commit": base[:9],
                                        "committed_at": "2026-11-06T11:00:00+00:00",
                                        "age_days": 0.1})


SEAM_NOT_ANCESTOR = {"proven": False, "reason": "seam_not_ancestor", "commit": OLD[:9]}
STALE_BASE = {"proven": False, "reason": "iteration_commit_stale", "commit": NEW[:9],
              "age_days": 31.0}


def _eval(rows, *, host_refs=None, retired=None, prover=None):
    prover = prover or _Prover({OLD: SEAM_NOT_ANCESTOR})
    return scc.evaluate_bodies(rows, COMPLETE, NOW, prover, CLOSED,
                               retired_hosts=retired, host_refs=host_refs), prover


# --- the verdict: a host ref is the evidence for a host no Body speaks for ----------
def test_a_host_ref_proves_the_agentless_host_its_old_carrier_cannot():
    """The goal's own shape: the host's only carrier is closed and unproven (seam_not_ancestor),
    and the box runs current code. With a fresh host ref it proves, and the carrier is never
    asked about."""
    rows = [_live(), _gone()]
    out, prover = _eval(rows, host_refs={"box-gone": _ref(NEW)})
    assert out["all_proven"] is True and out["reason"] is None
    assert (out["dormant_hosts"], out["dormant_proven"], out["dormant_by_host_ref"]) == (1, 1, 1)
    (ok,) = out["dormant_proven_hosts"]
    assert (ok["host"], ok["evidence"], ok["main_base"]) == ("box-gone", "host_ref", NEW[:9])
    assert out["unproven"] == []
    # The live Body and the host ref share one base: one git proof, and the closed carrier's
    # base (the one that would have blocked) is never asked about.
    assert prover.calls == [NEW]


def test_without_a_host_ref_the_same_host_reads_unproven_by_its_old_carrier():
    """The control, byte for byte the reading the goal measured before the change: same rows,
    no host ref (never read, and read-but-empty)."""
    for refs in (None, {}):
        out, _ = _eval([_live(base=NEW), _gone()], host_refs=refs)
        assert out["all_proven"] is False and out["reason"] == "dormant_host_unproven", refs
        (who,) = out["unproven"]
        assert (who["host"], who["reason"], who["evidence"]) == (
            "box-gone", "seam_not_ancestor", "body_carrier"), refs
        assert who["dormant"] is True and who["age_min"] == LONG
        assert (out["dormant_hosts"], out["dormant_proven"], out["dormant_by_host_ref"]) == (1, 0, 0)
        assert out["dormant_proven_hosts"] == []


def test_a_host_ref_decides_over_the_carrier_in_both_directions():
    """The ref speaks for the host, so a stale ref blocks a host whose old carrier proves."""
    prover = _Prover({NEW: STALE_BASE})            # the ref's base is stale; the carrier's (OLD) proves
    out, _ = _eval([_live(base=OTHER), _gone(base=OLD)], host_refs={"box-gone": _ref(NEW)},
                   prover=prover)
    assert out["all_proven"] is False and out["reason"] == "dormant_host_unproven"
    (who,) = out["unproven"]
    assert (who["host"], who["evidence"], who["reason"]) == (
        "box-gone", "host_ref", "iteration_commit_stale")
    assert who["ref"] == "refs/hosts/box-gone" and who["main_base"] == NEW[:9]
    assert OLD not in prover.calls, "the carrier was consulted although the host has a ref"
    assert out["dormant_proven_hosts"] == []


def test_a_malformed_host_ref_base_is_no_main_base_and_never_reaches_the_prover():
    for bad in ("", "HEAD", "origin/main", "abc", "g" * 40, "A" * 40, NEW + "\n--upload-pack=x"):
        prover = _Prover()
        out, _ = _eval([_live(base=NEW)], host_refs={"box-x": {"base": bad, "ts": NOW}},
                       prover=prover)
        assert out["reason"] == "dormant_host_unproven", repr(bad)
        assert out["unproven"][0]["reason"] == "no_main_base", repr(bad)
        assert bad not in prover.calls, repr(bad)


def test_a_host_that_only_ever_reported_a_ref_is_judged_too():
    """No carrier ever named this host, so before the change it did not exist for the lane.
    A ref makes it a host the lane must prove, in both directions."""
    out, _ = _eval([_live(base=NEW)], host_refs={"box-new": _ref(NEW)},
                   prover=_Prover())
    assert out["all_proven"] is True
    assert (out["dormant_hosts"], out["dormant_proven"]) == (1, 1)
    out, _ = _eval([_live(base=NEW)], host_refs={"box-new": _ref(OLD)})
    assert out["reason"] == "dormant_host_unproven"
    assert out["unproven"][0]["host"] == "box-new"


def test_a_host_with_a_live_body_is_spoken_for_by_it_whatever_its_host_ref_says():
    prover = _Prover({OTHER: SEAM_NOT_ANCESTOR})
    out, prover = _eval([_live(host="box-1", base=NEW)], host_refs={"box-1": _ref(OTHER)},
                        prover=prover)
    assert out["all_proven"] is True and out["dormant_hosts"] == 0
    assert OTHER not in prover.calls, "a live Body's host ref was judged"
    # and the other way round: a proving ref does not launder a live unproven Body
    out, _ = _eval([_live(host="box-1", base=OLD)], host_refs={"box-1": _ref(NEW)})
    assert out["reason"] == "per_body_reader_unproven" and out["dormant_hosts"] == 0


def test_a_live_unproven_body_still_outranks_a_dormant_host_in_the_reason():
    out, _ = _eval([_live(host="box-1", base=OLD), _gone()],
                   host_refs={"box-gone": _ref(OLD)})
    assert out["reason"] == "per_body_reader_unproven"
    assert [u.get("dormant", False) for u in out["unproven"]] == [False, True]
    assert out["unproven"][1]["evidence"] == "host_ref"


# --- retired hosts stay exempt, on the same terms as before ---------------------------
def test_a_retired_host_stays_exempt_when_everything_it_published_predates_retirement():
    refs = {"box-gone": _ref(OLD, minutes_ago=LONG)}
    retired = {"box-gone": NOW - timedelta(minutes=30)}
    blocked, _ = _eval([_live(base=NEW), _gone()], host_refs=refs)
    assert blocked["reason"] == "dormant_host_unproven"          # control: no marker, it blocks
    out, prover = _eval([_live(base=NEW), _gone()], host_refs=refs, retired=retired)
    assert out["all_proven"] is True and out["unproven"] == []
    assert out["retired_hosts_skipped"] == ["box-gone"] and out["dormant_hosts"] == 0
    assert OLD not in prover.calls


def test_a_host_that_reported_after_it_was_retired_is_judged_again():
    retired = {"box-gone": NOW - timedelta(minutes=120)}
    out, _ = _eval([_live(base=NEW), _gone()],
                   host_refs={"box-gone": _ref(OLD, minutes_ago=5)}, retired=retired)
    assert out["reason"] == "dormant_host_unproven"
    assert out["unproven"][0]["retired_marker_voided"] is True
    assert out["retired_hosts_skipped"] == []


def test_a_carrier_newer_than_retirement_voids_it_even_when_the_host_ref_is_older():
    """Retired means NOTHING the host published is newer than retired_at, carrier and ref alike."""
    retired = {"box-gone": NOW - timedelta(minutes=LONG - 60)}
    carrier = _gone(minutes_ago=LONG - 120)                     # newer than retired_at
    out, _ = _eval([_live(base=NEW), carrier],
                   host_refs={"box-gone": _ref(OLD, minutes_ago=LONG)}, retired=retired)
    assert out["retired_hosts_skipped"] == []
    assert out["reason"] == "dormant_host_unproven"


def test_a_host_ref_with_an_unreadable_date_never_exempts_a_retired_host():
    out, _ = _eval([_live(base=NEW), _gone()],
                   host_refs={"box-gone": {"base": OLD, "ts": None}},
                   retired={"box-gone": NOW + timedelta(days=1)})
    assert out["retired_hosts_skipped"] == []
    assert out["reason"] == "dormant_host_unproven"


# --- nothing changes for a lane that has no host refs -------------------------------------
def test_absent_empty_and_unread_host_refs_leave_every_legacy_field_unchanged():
    rows = [_live(base=NEW), _gone(), _row("d9d9" * 2, host="box-2", minutes_ago=STALE, base=NEW)]
    legacy = scc.evaluate_bodies(rows, COMPLETE, NOW, _Prover({OLD: SEAM_NOT_ANCESTOR}), CLOSED)
    new_keys = {"dormant_proven_hosts", "host_refs_read", "host_refs_seen", "dormant_by_host_ref"}
    for refs in (None, {}):
        out = scc.evaluate_bodies(rows, COMPLETE, NOW, _Prover({OLD: SEAM_NOT_ANCESTOR}), CLOSED,
                                  host_refs=refs)
        assert {k: v for k, v in out.items() if k not in new_keys} == \
               {k: v for k, v in legacy.items() if k not in new_keys}, refs
    assert legacy["host_refs_read"] is False
    assert scc.evaluate_bodies(rows, COMPLETE, NOW, _Prover(), CLOSED, host_refs={})["host_refs_read"] is True


# --- the wiring: the verdict follows the ref ------------------------------------------------
def _wire(monkeypatch, *, carriers, proven_bases, host_refs=None, fetch_ok=True, spy=None):
    monkeypatch.setattr(scc, "_fetch_origin_main", lambda: True)
    monkeypatch.setattr(scc, "_fetch_worker_refs", lambda: True)
    monkeypatch.setattr(scc, "_head_commit", lambda: "deadbee")
    monkeypatch.setattr(scc, "_read_team_state", lambda: (
        {"agent_status": {"alpha": {"last_active": "2026-11-06T11:00:00"}}}, None))
    monkeypatch.setattr(scc, "derive_proof", lambda *a, **k: {
        "proven": True, "commit": "abc", "committed_at": "2026-11-06T00:00:00", "age_days": 0.1})
    monkeypatch.setattr(scc, "_local_report", lambda *a, **k: {"seam_present": True, "reason": None})
    monkeypatch.setattr(scc, "_symbol_report", lambda *a, **k: {"symbol_present": True})
    monkeypatch.setattr(scc, "_enumerate_body_carriers", lambda: (carriers, COMPLETE, CLOSED))
    monkeypatch.setattr(scc, "_prove_main_base", lambda base, *a, **k: (
        {"proven": True, "commit": base[:9]} if base in proven_bases
        else {"proven": False, "reason": "seam_not_ancestor", "commit": base[:9]}))

    def fetch():
        if spy is not None:
            spy.append("fetch")
        return fetch_ok

    def read():
        if spy is not None:
            spy.append("read")
        return {} if host_refs is None else host_refs

    monkeypatch.setattr(scc, "_fetch_host_refs", fetch)
    monkeypatch.setattr(scc, "_read_host_refs", read)


def _fresh(sid, **kw):
    row = _row(sid, **kw)
    row["doc"]["ts"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return row


def _run(capsys, cfg):
    rc = scc.cmd_check(cfg)
    return rc, json.loads(capsys.readouterr().out)


def _carriers():
    return [_fresh("5115" * 2, host="box-1", base=NEW),
            _row("c10c" * 2, agent="bravo", host="box-gone", minutes_ago=LONG,
                 base=OLD, state="closed-stale")]


def test_cmd_check_reads_safe_for_an_agentless_host_proven_by_its_host_ref(monkeypatch, capsys):
    """The goal's outcome 2 in miniature: both opted-in stores read SAFE while the host's
    only carrier is unproven, because the ref proves it, and the report names the evidence."""
    refs = {"box-gone": {"base": NEW, "ts": datetime.now()}}
    for store in ("deletion_record", "composite"):
        _wire(monkeypatch, carriers=_carriers(), proven_bases={NEW}, host_refs=refs)
        rc, out = _run(capsys, dict(scc.STORES[store]))
        assert rc == 0 and out["verdict"] == "SAFE", (store, out.get("reason"))
        pb = out["per_body"]
        assert pb["all_proven"] is True and pb["dormant_by_host_ref"] == 1
        assert [(h["host"], h["evidence"]) for h in pb["dormant_proven_hosts"]] == [
            ("box-gone", "host_ref")]
        assert out["host_refs_fetch_ok"] is True


def test_cmd_check_without_the_host_ref_is_unsafe_as_before(monkeypatch, capsys):
    _wire(monkeypatch, carriers=_carriers(), proven_bases={NEW}, host_refs={})
    rc, out = _run(capsys, dict(scc.STORES["deletion_record"]))
    assert rc == 2 and out["verdict"] == "UNSAFE" and out["reason"] == "dormant_host_unproven"
    assert out["per_body"]["unproven"][0]["evidence"] == "body_carrier"


def test_cmd_check_a_failed_host_ref_fetch_reads_no_refs_and_falls_back_to_the_carrier(
        monkeypatch, capsys):
    """A stale local copy of a withdrawn ref is the one failure that would read as evidence,
    so a failed fetch must not read the local refs at all (the spy proves it)."""
    spy = []
    refs = {"box-gone": {"base": NEW, "ts": datetime.now()}}
    _wire(monkeypatch, carriers=_carriers(), proven_bases={NEW}, host_refs=refs,
          fetch_ok=False, spy=spy)
    rc, out = _run(capsys, dict(scc.STORES["deletion_record"]))
    assert rc == 2 and out["reason"] == "dormant_host_unproven"
    assert spy == ["fetch"], "refs were read after a failed fetch"
    assert out["host_refs_fetch_ok"] is False and out["per_body"]["host_refs_read"] is False


def test_cmd_check_a_store_without_the_lane_neither_fetches_nor_reads_host_refs(monkeypatch, capsys):
    spy = []
    _wire(monkeypatch, carriers=_carriers(), proven_bases={NEW}, spy=spy)
    cfg = dict(scc.STORES["composite"])
    cfg.pop("per_body_carriers")
    rc, out = _run(capsys, cfg)
    assert spy == [] and out["host_refs_fetch_ok"] is None and "per_body" not in out


def test_the_guidance_names_the_host_ref_where_an_operator_reads_it(monkeypatch, capsys):
    _wire(monkeypatch, carriers=_carriers(), proven_bases={NEW}, host_refs={})
    _, out = _run(capsys, dict(scc.STORES["deletion_record"]))
    assert "refs/hosts/<host>" in out["guidance"] and "retired_hosts" in out["guidance"]


# --- the real git path, writer to reader ------------------------------------------------------
def _git(repo, *args, check=True, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=check, env=env)


def _out(repo, *args):
    return _git(repo, *args).stdout.strip()


def _commit(repo, rel, content, msg):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", msg, "--", rel)


@pytest.fixture
def fleet(tmp_path):
    """origin + the box under test (`box`, runs the tick) + the box that runs the check (`reader`)."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    out = {"origin": origin}
    for name in ("box", "reader"):
        c = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(origin), str(c)],
                       capture_output=True, text=True, check=True)
        _git(c, "config", "user.name", f"t-{name}")
        _git(c, "config", "user.email", f"{name}@test.local")
        out[name] = c
    _commit(out["box"], "consumer.py", "# seam\n", "the seam")
    _git(out["box"], "push", "-q", "-u", "origin", "main")
    out["seam"] = _out(out["box"], "rev-parse", "HEAD")
    _git(out["reader"], "pull", "-q", "origin", "main")
    _git(out["reader"], "branch", "-q", "--set-upstream-to=origin/main", "main")
    return out


def _tick(box, name="box-a"):
    env = os.environ.copy()
    env.update(STORAGE_BACKEND="local", ITERATION_PUSH_HOST_REF_NAME=name)
    return subprocess.run([BASH, (SCRIPTS / "iteration-push.sh").as_posix(), "--repo", str(box),
                           "--ff-only", "--fetch-interval-min", "0"],
                          capture_output=True, text=True, timeout=120, env=env)


def _at_reader(monkeypatch, fleet):
    monkeypatch.setattr(scc, "PROJECT_ROOT", fleet["reader"])


def test_a_tick_report_is_fetched_read_and_proven_by_the_real_predicate(monkeypatch, fleet):
    """Writer and reader share one namespace and one transport (guard-2469): the ref is made by
    the real tick, fetched by the real fetch, read by the real reader and proven by the real
    predicate. The reader's checkout is a different clone from the reporting box's."""
    r = _tick(fleet["box"])
    assert r.returncode == 0, r.stderr
    _at_reader(monkeypatch, fleet)
    assert scc._fetch_host_refs() is True
    refs = scc._read_host_refs()
    assert set(refs) == {"box-a"}
    assert refs["box-a"]["base"] == _out(fleet["box"], "rev-parse", "HEAD")
    assert isinstance(refs["box-a"]["ts"], datetime)
    scc._git("fetch", "origin", "main")

    def prove(base):
        return scc._prove_main_base(base, fleet["seam"], ["consumer.py"], datetime.now())

    live = _fresh("5115" * 2, host="box-1", base=refs["box-a"]["base"])
    out = scc.evaluate_bodies([live], COMPLETE, datetime.now(), prove, CLOSED, host_refs=refs)
    assert out["all_proven"] is True, out
    (ok,) = out["dormant_proven_hosts"]
    assert (ok["host"], ok["evidence"]) == ("box-a", "host_ref")
    # Control on the same path: a seam the reported base does not contain is refused by the
    # same predicate, so the green above is not the predicate being unreachable.
    empty_tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    orphan = _out(fleet["reader"], "commit-tree", "-m", "orphan", empty_tree)
    out = scc.evaluate_bodies(
        [live], COMPLETE, datetime.now(),
        lambda base: scc._prove_main_base(base, orphan, ["consumer.py"], datetime.now()),
        CLOSED, host_refs=refs)
    # The live Body shares the reported base, so it fails the same predicate and outranks the
    # host in the reason; the host's own row must still be there, with the predicate's reason.
    assert out["all_proven"] is False
    rows = {u["host"]: u for u in out["unproven"]}
    assert rows["box-a"]["evidence"] == "host_ref"
    assert rows["box-a"]["reason"] == "seam_not_ancestor"
    assert out["dormant_proven_hosts"] == []


def test_a_withdrawn_host_ref_stops_proving_after_the_next_fetch_and_a_worker_ref_survives(
        monkeypatch, fleet):
    """The prune is what makes deleting a ref on origin withdraw its evidence, and the
    refspec confines it: a worker carrier ref held locally is untouched (guard-3660)."""
    assert _tick(fleet["box"], "box-a").returncode == 0
    assert _tick(fleet["box"], "box-b").returncode == 0
    head = _out(fleet["box"], "rev-parse", "HEAD")
    _git(fleet["box"], "push", "-q", "origin", f"{head}:refs/workers/alpha/sid-1")
    _at_reader(monkeypatch, fleet)
    _git(fleet["reader"], "fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    assert scc._fetch_host_refs() is True
    assert set(scc._read_host_refs()) == {"box-a", "box-b"}
    _git(fleet["origin"], "update-ref", "-d", "refs/hosts/box-b")
    assert scc._fetch_host_refs() is True
    assert set(scc._read_host_refs()) == {"box-a"}
    assert _out(fleet["reader"], "rev-parse", "--verify", "refs/workers/alpha/sid-1") == head


def test_the_fetch_reports_failure_when_origin_cannot_be_reached(monkeypatch, fleet):
    _at_reader(monkeypatch, fleet)
    _git(fleet["reader"], "remote", "set-url", "origin", str(fleet["origin"]) + ".gone")
    assert scc._fetch_host_refs() is False


def test_the_reader_ignores_nested_and_non_commit_names_and_never_proves_a_non_commit(
        monkeypatch, fleet):
    _at_reader(monkeypatch, fleet)
    head = _out(fleet["reader"], "rev-parse", "HEAD")
    p = subprocess.run(["git", "-C", str(fleet["reader"]), "hash-object", "-w", "--stdin"],
                       input="not a commit\n", capture_output=True, text=True, check=True)
    blob = p.stdout.strip()
    _git(fleet["reader"], "update-ref", "refs/hosts/ok", head)
    _git(fleet["reader"], "update-ref", "refs/hosts/nested/deeper", head)
    _git(fleet["reader"], "update-ref", "refs/hosts/blobby", blob)
    refs = scc._read_host_refs()
    assert set(refs) == {"ok", "blobby"}, "a nested name is not a host this lane's writer makes"
    assert refs["ok"]["ts"] is not None
    assert refs["blobby"]["ts"] is None
    proof = scc._prove_main_base(refs["blobby"]["base"], fleet["seam"], ["consumer.py"], datetime.now())
    assert proof["proven"] is False and proof["reason"] == "main_base_unreadable"
