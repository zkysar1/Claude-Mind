"""A Body's progress stamp, from the writer to the carrier (, outcome 1).

OUTCOME 1: "the worker heartbeat carrier carries a progress timestamp that advances when the Body
claims a goal and when it closes a unit". The chain has four links, and each is pinned where it lives:

  1. the WRITER   body_progress.py: one line, atomic, never creates the session dir. Section 1.
  2. the SEAMS    aspirations-claim.sh, aspirations-release.sh, iteration-close.sh (do_verify) and
                  body-manifest.py resume_body each call the writer, fail-open and loud. Section 3.
  3. the TICK     heartbeat-tick.sh reads the stamp, plus the manifest's role and started_at, and
                  publishes them in the carrier. Section 2.
  4. the READER   worker_stall.py judges the pair: tests/test_worker_stall.py.

The writer and the tick agree on the file format only because THE TICK READS WHAT THE WRITER WROTE
(test_the_carrier_publishes_what_the_writer_stamped): a change to either side alone fails there. The
claim and release seams run the REAL wrapper beside the REAL writer in a tmp tree and read the stamp
back from disk, so "the seam calls the writer" is shown by the file, not by an argv log.

THE CLOSE SEAM IS PINNED BY TEXT, NOT BY A RUN. The stamp sits in the tail of do_verify, a ~1200-line
function that needs the daemon, so it cannot be driven here the way the claim and release wrappers
can. The idiom is the repo's (test_post_status_stamps_are_non_fatal.py): read the function body and pin
the call, its guard, its fail-open tail and its place after the status write. What that CANNOT see is
a later early `return` between the status write and the tail; the rationale file names it as a
residual (core/config/rationale/worker-progress-stamp.md).

HERMETIC: every tree here is a tmp PROJECT_ROOT, and the tick harness stubs the shared-store writers
(test_body_heartbeat_writer.py explains why). STORAGE_BACKEND=local (guard-955).

MUTATION PROOF (guard-4166), measured 2026-10-29 with core/scripts/mutation-partition-proof.sh, the
unmutated files green first and every target restored byte-identical (restore_failed: []). 30 mutants,
30 killed, each by the tests selected for it:
  body_progress.py (9)    append instead of replace | kind check dropped in stamp | kind check dropped in
                          read | session dir created | agent validator dropped | SID validator dropped |
                          tmp left behind on a failed rename | CLI ignores MIND_SID | missing-dir note dropped
  heartbeat-tick.sh (6)   reads the wrong file | stamp-vs-start compare dropped | timestamp check dropped |
                          kind check dropped | role regex loses its optional quote | started_at fallback dropped
  the seams (15)          claim: stamp removed, env agent stamped instead of the claimant, WARN dropped |
                          release: either success branch unstamped (2), a kept release stamped, WARN dropped |
                          close: SCRIPT_DIR path, DRAIN guard removed, `||` arm replaced, block moved after
                          the checkpoint refresh (flagged `broad`: a block move changes several lines by
                          nature) | resume: progress dropped from the mirror, stamp never taken, failure made
                          fatal, mirror ignores progress
Attribution was measured for the two release branches: the direct-branch mutant reddens only the two
[...-direct] rows and the retry-branch mutant only the two [...-autospawn-retry] rows.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS.parent
for _p in (str(TESTS), str(CORE_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import body_progress as bp  # noqa: E402
import test_body_heartbeat_writer as hw  # noqa: E402  (the tick harness; skips this module while MIND_AGENT is unset)
import test_claim_closed_pipe_effects as cce  # noqa: E402  (the claim harness)
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_body_manifest import SID_A, SID_B, _carrier_doc, _mk_agent, _write_carrier, bm  # noqa: E402
from test_completed_by_harness_stamp import _do_verify_body  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE  # noqa: E402

AGENT = hw.AGENT
SID = hw.SID
# Fixed instants well in the past, so "the carrier's ts is later than the progress" holds at any hour.
STARTED = "2026-03-01T01:00:00"
T1 = "2026-03-01T03:00:00"
T2 = "2026-03-01T05:30:00"


@pytest.fixture(autouse=True)
def dead_daemon_hop(tmp_path_factory, monkeypatch):
    """: BODY_WM_PATH stops at the daemon hop (guard-2617), so a script run here that writes working
    memory through the daemon would write the LIVE one. Point the hop (RT_DIR) at a port nothing serves."""
    rt_dir = tmp_path_factory.mktemp("no-daemon")
    (rt_dir / "daemon.port").write_text("1", encoding="utf-8")
    for name in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG"):   # an inherited one overrides RT_DIR
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RT_DIR", str(rt_dir))
    monkeypatch.setenv("RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("RT_NO_AUTOSPAWN", "1")
    return rt_dir


def test_the_daemon_hop_goes_nowhere(dead_daemon_hop):
    """Positive control for dead_daemon_hop: the runtime the wrappers source reads this dir, and nothing serves it."""
    r = subprocess.run([BASH, "-c", 'source "$1" && printf "%s\n" "$RT_DIR" && { rt_is_up && echo up || echo down; }',
                        "_", (CORE_SCRIPTS / "_runtime.sh").as_posix()], capture_output=True, text=True, timeout=60)
    assert r.stdout.splitlines() == [str(dead_daemon_hop), "down"], r.stdout + r.stderr


def _session(root: Path) -> Path:
    sd = root / "agents" / AGENT / "sessions" / SID
    sd.mkdir(parents=True)
    return sd


# ═══ 1. THE WRITER ═══════════════════════════════════════════════════════════════════════════════

def test_stamp_round_trips_and_each_stamp_replaces_the_last(tmp_path):
    """MUTATION (append instead of replace): the second read returns the FIRST line, (T1, claim)."""
    sd = _session(tmp_path)
    assert bp.stamp(AGENT, SID, "claim", now=T1, project_root=tmp_path) == "stamped"
    assert bp.read(AGENT, SID, tmp_path) == (T1, "claim")
    bp.stamp(AGENT, SID, "close", now=T2, project_root=tmp_path)
    assert bp.read(AGENT, SID, tmp_path) == (T2, "close")
    # ONE line, and nothing else in the dir: no tmp left behind.
    assert (sd / bp.STAMP_FILENAME).read_text(encoding="utf-8") == f"{T2} close\n"
    assert sorted(p.name for p in sd.iterdir()) == [bp.STAMP_FILENAME]


def test_an_unknown_kind_is_refused_and_nothing_is_written(tmp_path):
    """MUTATION (drop the KINDS check): ValueError is not raised and a 'bogus' stamp lands."""
    sd = _session(tmp_path)
    with pytest.raises(ValueError):
        bp.stamp(AGENT, SID, "bogus", project_root=tmp_path)
    assert list(sd.iterdir()) == []


@pytest.mark.parametrize("body", ["", "\n", f"{T1}\n", f"{T1}  \n", f"{T1} bogus\n"],
                         ids=["empty", "blank", "no-kind", "blank-kind", "unknown-kind"])
def test_read_returns_none_for_a_stamp_it_cannot_trust(tmp_path, body):
    """MUTATION (accept any kind): only 'unknown-kind' flips, and it flips to a tuple."""
    sd = _session(tmp_path)
    assert bp.read(AGENT, SID, tmp_path) is None            # no file at all
    (sd / bp.STAMP_FILENAME).write_text(body, encoding="utf-8")
    assert bp.read(AGENT, SID, tmp_path) is None


def test_stamp_never_creates_the_session_dir(tmp_path):
    """MUTATION (mkdir parents before the write): 'agents' appears and the return is 'stamped'."""
    assert bp.stamp(AGENT, SID, "claim", project_root=tmp_path) == "no-session-dir"
    assert not (tmp_path / "agents").exists(), "the writer invented a session dir (path-resolution L1)"
    assert bp.read(AGENT, SID, tmp_path) is None


@pytest.mark.parametrize("agent,sid", [
    ("../x", SID), ("a/b", SID), ("", SID),
    (AGENT, "../../etc"), (AGENT, "a/b"), (AGENT, ""),
])
def test_names_are_validated_before_a_path_is_built(tmp_path, agent, sid):
    """MUTATION (drop either validator): the matching rows stop raising."""
    with pytest.raises(ValueError):
        bp.stamp_path(agent, sid, tmp_path)
    with pytest.raises(ValueError):
        bp.stamp(agent, sid, "claim", project_root=tmp_path)
    assert not (tmp_path / "agents").exists()


def test_a_failed_rename_removes_its_own_tmp_and_keeps_the_previous_stamp(tmp_path, monkeypatch):
    """MUTATION (drop the tmp.unlink() in the OSError arm): the dir keeps a body-progress.tmp.<pid>."""
    sd = _session(tmp_path)
    bp.stamp(AGENT, SID, "claim", now=T1, project_root=tmp_path)

    def refuse(src, dst):
        raise OSError("rename refused")

    monkeypatch.setattr(bp.os, "replace", refuse)
    with pytest.raises(OSError):
        bp.stamp(AGENT, SID, "close", now=T2, project_root=tmp_path)
    assert sorted(p.name for p in sd.iterdir()) == [bp.STAMP_FILENAME]
    assert bp.read(AGENT, SID, tmp_path) == (T1, "claim")


# --- the claim ledger () ------------------------------------------------------------

def test_a_claim_with_a_goal_appends_it_to_the_ledger_beside_the_stamp(tmp_path):
    """MUTATION (replace instead of append): the first goal is gone. MUTATION (skip the ledger): no file.
    MUTATION (write the ledger over the stamp): the stamp file stops being the one line the tick reads."""
    sd = _session(tmp_path)
    assert bp.stamp(AGENT, SID, "claim", now=T1, goal="g-1-1", project_root=tmp_path) == "stamped"
    bp.stamp(AGENT, SID, "claim", now=T2, goal="g-2-2", project_root=tmp_path)
    assert (sd / bp.CLAIMS_FILENAME).read_text(encoding="utf-8") == "g-1-1\ng-2-2\n"
    assert (sd / bp.STAMP_FILENAME).read_text(encoding="utf-8") == f"{T2} claim\n"
    assert bp.read(AGENT, SID, tmp_path) == (T2, "claim")
    assert sorted(p.name for p in sd.iterdir()) == sorted([bp.STAMP_FILENAME, bp.CLAIMS_FILENAME])


def test_a_claim_without_a_goal_writes_no_ledger(tmp_path):
    """Every caller that predates the ledger still stamps exactly as before."""
    sd = _session(tmp_path)
    assert bp.stamp(AGENT, SID, "claim", now=T1, project_root=tmp_path) == "stamped"
    assert [p.name for p in sd.iterdir()] == [bp.STAMP_FILENAME]


@pytest.mark.parametrize("kind,goal", [
    ("release", "g-1-1"), ("close", "g-1-1"), ("resume", "g-1-1"),
    ("claim", ""), ("claim", "g 1"), ("claim", "g-1\n-1"), ("claim", "x" * 129),
], ids=["on-release", "on-close", "on-resume", "empty", "space", "newline", "too-long"])
def test_a_goal_the_ledger_cannot_hold_is_refused_before_anything_is_written(tmp_path, kind, goal):
    """MUTATION (drop the kind check): the first three rows stop raising. MUTATION (drop the shape
    check): the rest stop raising and a stamp lands with no ledger line, or a ledger line breaks in two."""
    sd = _session(tmp_path)
    with pytest.raises(ValueError):
        bp.stamp(AGENT, SID, kind, goal=goal, project_root=tmp_path)
    assert list(sd.iterdir()) == []


def test_a_goal_with_no_session_dir_writes_no_ledger(tmp_path):
    """The writer never invents the session dir, for the stamp or for the ledger."""
    assert bp.stamp(AGENT, SID, "claim", goal="g-1-1", project_root=tmp_path) == "no-session-dir"
    assert not (tmp_path / "agents").exists()


# --- the CLI the shell seams call --------------------------------------------------------------

def _cli(monkeypatch, root, *argv, agent=AGENT, sid=SID):
    monkeypatch.setattr(bp, "_project_root", lambda: root)
    for var, val in (("MIND_AGENT", agent), ("MIND_SID", sid)):
        if val is None:
            monkeypatch.delenv(var, raising=False)
        else:
            monkeypatch.setenv(var, val)
    return bp.main(list(argv))


def test_the_cli_stamps_the_bound_body_and_reads_it_back(tmp_path, monkeypatch, capsys):
    """MUTATION (main() ignores MIND_SID): no stamp file, so the read assertion fails."""
    _session(tmp_path)
    assert _cli(monkeypatch, tmp_path, "stamp", "claim") == 0
    got = bp.read(AGENT, SID, tmp_path)
    assert got is not None and got[1] == "claim"
    capsys.readouterr()
    assert _cli(monkeypatch, tmp_path, "read") == 0
    assert capsys.readouterr().out == f"{got[0]} {got[1]}\n"


def test_cli_read_is_rc1_when_there_is_no_stamp(tmp_path, monkeypatch, capsys):
    _session(tmp_path)
    assert _cli(monkeypatch, tmp_path, "read") == 1
    assert capsys.readouterr().out == ""


def test_an_unbound_caller_stamps_nothing_and_does_not_fail(tmp_path, monkeypatch, capsys):
    """An unbound caller has no Body to stamp, and that is not a failure of whatever called it."""
    _session(tmp_path)
    assert _cli(monkeypatch, tmp_path, "stamp", "claim", sid=None) == 0
    assert "unbound caller" in capsys.readouterr().err
    assert bp.read(AGENT, SID, tmp_path) is None
    assert _cli(monkeypatch, tmp_path, "read", agent=None) == 1


def test_a_missing_session_dir_is_a_loud_no_op(tmp_path, monkeypatch, capsys):
    """MUTATION (drop the stderr note): the caller cannot tell a skipped stamp from a written one."""
    assert _cli(monkeypatch, tmp_path, "stamp", "claim") == 0
    assert "missing" in capsys.readouterr().err
    assert not (tmp_path / "agents").exists()


def test_a_write_failure_is_rc1_and_names_the_reason(tmp_path, monkeypatch, capsys):
    _session(tmp_path)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(bp, "stamp", boom)
    assert _cli(monkeypatch, tmp_path, "stamp", "claim") == 1
    assert "stamp failed: OSError: disk full" in capsys.readouterr().err


def test_the_cli_refuses_a_kind_outside_the_vocabulary(tmp_path, monkeypatch):
    _session(tmp_path)
    with pytest.raises(SystemExit) as exc:
        _cli(monkeypatch, tmp_path, "stamp", "bogus")
    assert exc.value.code == 2
    assert bp.read(AGENT, SID, tmp_path) is None


def test_the_cli_records_the_goal_of_a_claim(tmp_path, monkeypatch):
    """MUTATION (main() drops args.goal): the stamp lands and the ledger is never written."""
    sd = _session(tmp_path)
    assert _cli(monkeypatch, tmp_path, "stamp", "claim", "--goal", "g-9-9") == 0
    assert (sd / bp.CLAIMS_FILENAME).read_text(encoding="utf-8") == "g-9-9\n"
    got = bp.read(AGENT, SID, tmp_path)
    assert got is not None and got[1] == "claim"


def test_the_cli_refuses_a_goal_on_a_release_and_says_why(tmp_path, monkeypatch, capsys):
    """A goal id rides with a claim only. The refusal is rc=1 on stderr, and nothing is written."""
    sd = _session(tmp_path)
    assert _cli(monkeypatch, tmp_path, "stamp", "release", "--goal", "g-9-9") == 1
    assert "stamp failed: ValueError" in capsys.readouterr().err
    assert list(sd.iterdir()) == []


def test_the_script_runs_standalone_the_way_the_shell_seams_call_it(tmp_path):
    """The seams run `<python> core/scripts/body_progress.py stamp <kind>` with the Body's env and
    discard stdout. This runs exactly that against a staged copy: its imports resolve, it stamps, it
    prints nothing on a stamp, and `read` prints the line."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("body_progress.py", "_session_binding.py"):
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    _session(tmp_path)
    env = {**os.environ, "MIND_AGENT": AGENT, "MIND_SID": SID}
    script = str(scripts / "body_progress.py")
    r = subprocess.run([sys.executable, script, "stamp", "release"],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    got = bp.read(AGENT, SID, tmp_path)
    assert got is not None and got[1] == "release"
    r = subprocess.run([sys.executable, script, "read"],
                       capture_output=True, text=True, timeout=60, env=env)
    assert (r.returncode, r.stdout) == (0, f"{got[0]} release\n")


# ═══ 2. THE TICK PUBLISHES IT ════════════════════════════════════════════════════════════════════

def _manifest(adir: Path, *, role="worker", started_at=None, state="active") -> None:
    lines = [f"unit_key: '{SID}'", f"body_state: '{state}'", f"role: '{role}'"]
    if started_at is not None:
        lines.append(f"started_at: '{started_at}'")
    (adir / "sessions" / SID / "body-manifest.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _tick_doc(root: Path, adir: Path) -> dict:
    r = hw._tick(root, adir, sid=SID)
    carrier = hw._carrier(adir)
    assert carrier.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
    return json.loads(carrier.read_text(encoding="utf-8"))


def _progress(doc: dict) -> tuple:
    return doc["last_progress_at"], doc["last_progress_kind"]


def test_the_carrier_publishes_what_the_writer_stamped(tmp_path):
    """THE CONTRACT BETWEEN THE TWO SIDES. The writer is Python and the reader is bash; each kind the
    writer can emit must come out of the tick unchanged.
    MUTATION (tick reads another filename, or its field order): every row comes back empty."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    for kind in bp.KINDS:
        bp.stamp(AGENT, SID, kind, now=T1, project_root=root)
        assert _progress(_tick_doc(root, adir)) == (T1, kind), kind


def test_a_crlf_stamp_still_publishes_its_kind(tmp_path):
    """: a stamp written in Windows text mode ends in CRLF. The tick's `read -r` kept the CR
    on the kind, the kind failed its shape check and was published empty. Reproduces that file on any OS.
    MUTATION (tick stops dropping the trailing CR): the kind comes back ''."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    stamp_file = bp.stamp_path(AGENT, SID, root)
    stamp_file.write_bytes(f"{T1} claim\r\n".encode("utf-8"))
    assert _progress(_tick_doc(root, adir)) == (T1, "claim")


def test_the_writer_emits_a_bare_lf_line_on_every_os(tmp_path):
    """The writer's own half of : bytes on disk, so text-mode newline translation cannot
    add a CR. MUTATION (writer back to write_text): this only reddens on Windows; the reader test
    above is the one that reddens everywhere."""
    root, _adir = hw._stage_root(tmp_path, with_session_dir=True)
    bp.stamp(AGENT, SID, "claim", now=T1, project_root=root)
    assert bp.stamp_path(AGENT, SID, root).read_bytes() == f"{T1} claim\n".encode("utf-8")


def test_the_carrier_progress_advances_on_a_claim_and_again_on_a_close(tmp_path):
    """OUTCOME 1, in one story. A Body that has only started is judged from its start; its claim moves
    the stamp; its close moves it again. `ts` (liveness) is later than all three, which is the whole
    point: a fresh carrier says nothing about progress.
    MUTATION (tick publishes only started_at): the second and third readings stay at STARTED."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    _manifest(adir, started_at=STARTED)
    started = _tick_doc(root, adir)
    bp.stamp(AGENT, SID, "claim", now=T1, project_root=root)
    claimed = _tick_doc(root, adir)
    bp.stamp(AGENT, SID, "close", now=T2, project_root=root)
    closed = _tick_doc(root, adir)

    assert [_progress(d) for d in (started, claimed, closed)] == [
        (STARTED, "start"), (T1, "claim"), (T2, "close")]
    assert STARTED < T1 < T2
    assert all(d["ts"] > d["last_progress_at"] for d in (started, claimed, closed)), (
        "the carrier's liveness stamp must be independent of (and here later than) its progress stamp")


@pytest.mark.parametrize("stamp_at,started_at,expected", [
    ("2026-03-01T03:00:00", "2026-03-01T04:00:00", ("2026-03-01T04:00:00", "start")),
    ("2026-03-01T05:00:00", "2026-03-01T04:00:00", ("2026-03-01T05:00:00", "claim")),
    ("2026-03-01T04:00:00", "2026-03-01T04:00:00", ("2026-03-01T04:00:00", "claim")),
], ids=["stale-stamp-loses-to-a-newer-start", "newer-stamp-wins", "tie-keeps-the-stamp"])
def test_the_later_of_the_stamp_and_started_at_is_published(tmp_path, stamp_at, started_at, expected):
    """A stamp left by an earlier incarnation of the same session dir must not outvote a newer start.
    MUTATION (drop the started_at > stamp comparison): the first row publishes the old stamp."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    _manifest(adir, started_at=started_at)
    bp.stamp(AGENT, SID, "claim", now=stamp_at, project_root=root)
    assert _progress(_tick_doc(root, adir)) == expected


@pytest.mark.parametrize("raw,expected", [
    (b"garbage\n", ("", "")),
    (b"\x00\xff\xfe\n", ("", "")),
    (b"x" * 100_000 + b"\n", ("", "")),
    (b'"}{"sid":"forged"\n', ("", "")),
    (b'2026-03-01T03:00:00"} claim\n', ("", "")),
    (b'2026-03-01T03:00:00 cl"aim\n', ("2026-03-01T03:00:00", "")),
    (b'2026-03-01T03:00:00 claim$(touch /tmp/x)\n', ("2026-03-01T03:00:00", "")),
    (b"", ("", "")),
], ids=["garbage", "binary", "huge", "json-break", "quote-in-timestamp", "quote-in-kind",
        "command-substitution-in-kind", "empty-file"])
def test_a_malformed_stamp_is_published_empty_and_the_carrier_still_parses(tmp_path, raw, expected):
    """The stamp is a file a Body (or anything else with write access) can put anything in, and the tick
    interpolates it into JSON with printf. Whatever it holds, the carrier stays valid JSON, nothing is
    forged, and the unreadable part is published empty: the reader's fail-open direction.
    MUTATION (drop either regex check): the matching rows publish the hostile text or break the JSON."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    (adir / "sessions" / SID / bp.STAMP_FILENAME).write_bytes(raw)
    doc = _tick_doc(root, adir)
    assert doc["sid"] == SID and doc["agent"] == AGENT
    assert _progress(doc) == expected


def test_no_manifest_and_no_stamp_publish_empty_progress_beside_the_old_fields(tmp_path):
    """Fail-open for a Body with nothing to publish, and the pre-existing fields survive the new ones."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    doc = _tick_doc(root, adir)
    assert (doc["role"], *_progress(doc)) == ("", "", "")
    assert {"sid", "agent", "host", "ts", "body_state", "machine_id", "main_base", "harness"} <= set(doc)
    assert doc["body_state"] == "" and doc["sid"] == SID


@pytest.mark.parametrize("role", ["worker", "reducer", "observer"])
def test_the_carrier_publishes_the_role_and_start_the_real_manifest_writer_wrote(tmp_path, role):
    """Through body-manifest.py's own writer and renderer, because a hand-written manifest passes against
    an extractor that cannot read the real quoting (test_body_heartbeat_writer.py's lesson).
    MUTATION (role regex loses the optional quote): the role comes back empty."""
    root, adir = hw._stage_root(tmp_path, with_session_dir=True)
    bm.write_manifest(SID, AGENT, role=role, project_root=root)
    manifest = bm.read_manifest(SID, AGENT, project_root=root)
    assert manifest["role"] == role and manifest["started_at"]
    doc = _tick_doc(root, adir)
    assert doc["role"] == role
    assert _progress(doc) == (manifest["started_at"], "start")


# ═══ 3. THE SEAMS CALL THE WRITER ════════════════════════════════════════════════════════════════

def _stage_writer(scripts: Path, stamper: str | None) -> None:
    """The real writer beside the wrapper, or a stand-in that fails the way a broken one would."""
    if stamper is None:
        for name in ("body_progress.py", "_session_binding.py"):
            shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    else:
        (scripts / "body_progress.py").write_text(stamper, encoding="utf-8", newline="")


EXPLODING_STAMPER = "import sys\nprint('stamper exploded', file=sys.stderr)\nsys.exit(1)\n"


def _seam_env(tmp_path: Path, reply: dict, *, first_rc: str = "", agent: str | None = AGENT) -> dict:
    (tmp_path / "reply.json").write_text(json.dumps(reply), encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("BODY_WM_PATH", "MIND_GOAL_ID", "MIND_AGENT", "MIND_SID", "BODY_ROLE")}
    env.update({
        "MIND_SID": SID,
        "STUB_LAUNCHER": cce.LAUNCHER,
        "STUB_REPLY": str(tmp_path / "reply.json"),
        "STUB_FIRST_RC": first_rc,
        "STUB_COUNT": str(tmp_path / "calls"),
        "LOG_DIR": str(tmp_path / "logs"),
        "PULL_PAD": "0",
    })
    if agent is not None:
        env["MIND_AGENT"] = agent
    (tmp_path / "logs").mkdir(exist_ok=True)
    return env


# --- aspirations-claim.sh ----------------------------------------------------------------------

def _claim(tmp_path: Path, *, stamper: str | None = None, claimant: str | None = None,
           session_agents: tuple = (AGENT,)) -> subprocess.CompletedProcess:
    wrapper = cce._tree(tmp_path, cce.CLAIM.read_text(encoding="utf-8"))
    _stage_writer(wrapper.parent, stamper)
    for who in session_agents:
        (tmp_path / "agents" / who / "sessions" / SID).mkdir(parents=True)
    env = _seam_env(tmp_path, {"ok": True, "goal": {
        "id": cce.GOAL, "title": "T", "claimed_by": claimant or AGENT, "description": "d"}})
    argv = [BASH, str(wrapper), cce.GOAL] + ([claimant] if claimant else [])
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)


def test_a_claim_stamps_the_bound_body(tmp_path):
    """MUTATION (delete the stamp call from _post_claim_effects): no stamp file."""
    proc = _claim(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == cce.GOAL, "the claim must still print the goal"
    got = bp.read(AGENT, SID, tmp_path)
    assert got is not None and got[1] == "claim", got
    assert "progress stamp failed" not in proc.stderr


def test_a_claim_stamps_the_claimants_session_not_the_env_agents(tmp_path):
    """A cross-agent claim (`MIND_AGENT=<owner> aspirations-claim.sh <goal> <self> --source agent`) runs
    under the owner's MIND_AGENT, but the Body claiming is <self> and its session dir is <self>'s.
    MUTATION (stamp under $MIND_AGENT instead of $agent): the claimant's dir stays unstamped."""
    claimant = "zulu"
    proc = _claim(tmp_path, claimant=claimant, session_agents=(AGENT, claimant))
    assert proc.returncode == 0, proc.stderr
    got = bp.read(claimant, SID, tmp_path)
    assert got is not None and got[1] == "claim", got
    assert bp.read(AGENT, SID, tmp_path) is None, "the env agent's session must not be stamped"
    # The ledger follows the stamp: the claimant's session records the goal, the env agent's does not.
    assert _ledger(tmp_path, claimant) == [cce.GOAL]
    assert _ledger(tmp_path, AGENT) == []


def _ledger(root: Path, agent: str = AGENT) -> list:
    path = root / "agents" / agent / "sessions" / SID / bp.CLAIMS_FILENAME
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def test_a_claim_records_its_goal_in_the_claim_ledger(tmp_path):
    """The real wrapper beside the real writer. MUTATION (drop `--goal "$goal_id"` from the wrapper's
    stamp call): the stamp lands and the ledger is never written, so a full capture lane evicts this
    unit's unflagged captures as soon as the next one arrives (g-115-14325)."""
    proc = _claim(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _ledger(tmp_path) == [cce.GOAL]
    assert "progress stamp failed" not in proc.stderr


def test_a_failing_stamp_never_fails_the_claim_and_says_why(tmp_path):
    """MUTATION (drop the `|| echo WARN`): rc becomes 1 under set -e, or the failure goes unsaid."""
    proc = _claim(tmp_path, stamper=EXPLODING_STAMPER)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == cce.GOAL
    assert f"WARN: progress stamp failed for {cce.GOAL}" in proc.stderr
    assert "stamper exploded" in proc.stderr
    assert bp.read(AGENT, SID, tmp_path) is None


# --- aspirations-release.sh --------------------------------------------------------------------

RELEASE = CORE_SCRIPTS / "aspirations-release.sh"
RELEASED = {"ok": True, "goal": {"id": cce.GOAL, "title": "T"}}
KEPT = {"ok": True, "released": False, "goal": {"id": cce.GOAL, "title": "T"}}


def _release(tmp_path: Path, reply: dict, *, first_rc: str = "", stamper: str | None = None,
             agent: str | None = AGENT) -> subprocess.CompletedProcess:
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(RELEASE, scripts / RELEASE.name)
    for helper in ("_goal-arg-normalize.sh", "_argv_strict.sh"):
        shutil.copy2(CORE_SCRIPTS / helper, scripts / helper)
    (scripts / "_runtime.sh").write_text(cce.RUNTIME_STUB, encoding="utf-8", newline="")
    # The clears and the context sensor have their own tests; here they only have to exist and succeed.
    for stub, body in {"team-state-clear-in-flight.sh": "exit 0", "team-state-clear-body-row.sh": "exit 0",
                       "team-state-read.sh": "exit 0", "loop-state-save.sh": "exit 0",
                       "context-budget-banner.sh": "echo 'CTX: stub'"}.items():
        (scripts / stub).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8", newline="")
    _stage_writer(scripts, stamper)
    _session(tmp_path)
    env = _seam_env(tmp_path, reply, first_rc=first_rc, agent=agent)
    return subprocess.run([BASH, str(scripts / RELEASE.name), cce.GOAL],
                          capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)


@pytest.mark.parametrize("first_rc", ["", "3"], ids=["direct", "autospawn-retry"])
@pytest.mark.parametrize("reply", [RELEASED, {**RELEASED, "released": True}],
                         ids=["key-absent-reads-as-released", "released-true"])
def test_a_release_the_daemon_applied_stamps_the_body(tmp_path, first_rc, reply):
    """BOTH success branches of the wrapper (the autospawn retry is the second).
    MUTATION (delete _stamp_progress from either branch): that branch's rows get no stamp."""
    proc = _release(tmp_path, reply, first_rc=first_rc)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == cce.GOAL
    got = bp.read(AGENT, SID, tmp_path)
    assert got is not None and got[1] == "release", got


def test_a_release_the_daemon_kept_stamps_nothing(tmp_path):
    """`released: false` means another session holds the claim, so nothing changed for THIS Body.
    MUTATION (drop the _release_kept_claim test in _stamp_progress): a kept release is stamped."""
    proc = _release(tmp_path, KEPT)
    assert proc.returncode == 0, proc.stderr
    assert bp.read(AGENT, SID, tmp_path) is None


def test_a_release_with_no_bound_agent_stamps_nothing_and_succeeds(tmp_path):
    proc = _release(tmp_path, RELEASED, agent=None)
    assert proc.returncode == 0, proc.stderr
    assert bp.read(AGENT, SID, tmp_path) is None


def test_a_failing_stamp_never_fails_the_release_and_says_why(tmp_path):
    """MUTATION (drop the `|| echo WARN`): rc becomes 1 under set -e, or the failure goes unsaid."""
    proc = _release(tmp_path, RELEASED, stamper=EXPLODING_STAMPER)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == cce.GOAL
    assert f"WARN: progress stamp failed for {cce.GOAL}" in proc.stderr
    assert "stamper exploded" in proc.stderr


# --- iteration-close.sh do_verify (pinned by text; see the module docstring) --------------------

def _close_stamp_lines() -> tuple[list[str], int]:
    lines = _do_verify_body().splitlines()
    hits = [i for i, ln in enumerate(lines)
            if "body_progress.py" in ln and "stamp close" in ln and not ln.strip().startswith("#")]
    assert len(hits) == 1, f"do_verify must stamp a close exactly once, found {len(hits)}"
    return lines, hits[0]


def test_do_verify_stamps_a_close_once_by_the_windows_safe_path():
    """`$CORE_ROOT` is Windows-form after _platform.sh and `$SCRIPT_DIR` is not (iteration-close.sh L123-129:
    python reads /c/... as drive-root-relative and the open silently fails), which is why every sibling
    python3 call in this file goes through `$CORE_ROOT`.
    MUTATION (SCRIPT_DIR form): the path assertion fails."""
    lines, i = _close_stamp_lines()
    assert '"$CORE_ROOT/scripts/body_progress.py"' in lines[i], lines[i]
    assert lines[i].strip().startswith("python3 "), "this file's invariant is python3 (L75)"


def test_the_close_stamp_is_not_taken_on_a_drained_close():
    """A drained close closes ANOTHER session's unit; stamping it would credit this Body with that work.
    MUTATION (remove the -z DRAIN guard): the guard assertion fails."""
    lines, i = _close_stamp_lines()
    assert lines[i - 1].strip() == 'if [[ -z "$DRAIN" ]]; then', lines[i - 1]


def test_the_close_stamp_is_fail_open_and_loud():
    """The close already landed when the stamp runs. MUTATION (drop the `||` arm): set -e would abort a
    landed close, and the recovery trap would offer a revert of a completed goal."""
    lines, i = _close_stamp_lines()
    assert lines[i].rstrip().endswith("\\"), "the call must continue onto its `||` arm"
    arm = lines[i + 1].strip()
    assert arm.startswith("||") and "WARN: progress stamp failed" in arm and arm.endswith(">&2"), arm


def test_the_close_stamp_comes_after_the_status_write_and_before_the_checkpoint_refresh():
    """After the status write, so a close that did not land stamps nothing; before the refresh so the
    tail's last act stays the checkpoint. MUTATION (move the block above the status write): order fails."""
    lines, i = _close_stamp_lines()
    status = next(n for n, ln in enumerate(lines) if STATUS_WRITE in ln)
    # A comment that names the refresh is not the call: skip comment lines, as the stamp search does ().
    refresh = next(n for n, ln in enumerate(lines)
                   if "_checkpoint_refresh verify" in ln and not ln.strip().startswith("#"))
    assert status < i < refresh, (status, i, refresh)


# --- body-manifest.py resume_body --------------------------------------------------------------

OLD = "2026-03-01T00:30:00"


def _parked_worker(root: Path) -> None:
    _mk_agent(root, "alpha", running_sid=SID_B, wm_text="slots: {}\n")
    bm.write_manifest(SID_A, "alpha", role="worker", project_root=root)
    _write_carrier(root, "alpha", SID_A, body_state="active",
                   last_progress_at=OLD, last_progress_kind="claim")
    assert bm.park_body(SID_A, "alpha", project_root=root) == "parked"


def test_resume_stamps_and_mirrors_the_progress_in_the_same_carrier_write(tmp_path):
    """A park is not progress and a resume is. `parked_at` is cleared on resume, so nothing else says the
    Body is awake, and its last claim is hours old. The mirror carries state and progress together so no
    peer ever reads `active` beside the pre-park progress.
    MUTATION (resume_body drops the progress= argument): the carrier keeps OLD/claim."""
    _parked_worker(tmp_path)
    parked = _carrier_doc(tmp_path, "alpha", SID_A)
    assert parked["body_state"] == "parked"
    assert _progress(parked) == (OLD, "claim"), "parking must not move progress"

    assert bm.resume_body(SID_A, "alpha", project_root=tmp_path) == "resumed"

    doc = _carrier_doc(tmp_path, "alpha", SID_A)
    assert doc["body_state"] == "active"
    stamp = bp.read("alpha", SID_A, tmp_path)
    assert stamp is not None and stamp[1] == "resume"
    assert _progress(doc) == stamp, "the carrier must mirror the stamp the resume wrote"
    assert doc["last_progress_at"] > OLD


def test_a_resume_whose_stamp_fails_still_resumes_and_says_so(tmp_path, monkeypatch, capsys):
    """MUTATION (drop the try/except around the stamp): resume_body raises and the Body stays parked."""
    _parked_worker(tmp_path)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(bp, "stamp", boom)
    assert bm.resume_body(SID_A, "alpha", project_root=tmp_path) == "resumed"
    doc = _carrier_doc(tmp_path, "alpha", SID_A)
    assert doc["body_state"] == "active"
    assert _progress(doc) == (OLD, "claim"), "a failed stamp must not invent progress"
    assert "resume progress stamp FAILED" in capsys.readouterr().err
