"""cleanup-stale-bindings.sh reads an agent's body-heartbeat carriers in ONE pass.

The orphan-carrier reconcile ran `find <carrier> -mmin -60` and `grep <carrier>` once per carrier
whose session dir was gone, and a carrier is never deleted once reconciled, so the cost grew with
the pile: 72 carriers took about 9 s of every SessionStart and every turn-end on a Windows desktop
(g-115-14343, measured 2026-11-05), where one spawn costs tens of milliseconds. The pass now runs
one find and one grep per agent, over all its carriers, the first time an orphan turns up, and
looks each carrier up in their output.

Three things are pinned, and they need each other:
  - COST: with several orphans, the one-pass `find` and the `grep` each see exactly ONE call, and
    a per-carrier `find` runs only for the carrier that reaches the reconcile. Exactly, not "at
    most": zero would mean the shims were never reached and the count is vacuous.
  - DECISIONS: of six carriers, only the stale orphan that reads `active` reaches the reconcile.
    The fresh one is refused (the safety gate), the closed ones are filtered, and the one with a
    live session dir belongs to the other sweep. body-manifest.py is not in the sandbox, so a
    carrier that reaches the reconcile shows as the script's own "reconcile failed for <sid>"
    warning, which names exactly the carriers the decision let through.
  - THE GATE AT THE ACT: the lists are read once, so a carrier written after that read still
    reads stale in them. It must be refused by the freshness check that runs just before the
    reconcile, as it was when every carrier ran its own `find`.

Sandbox: test_cleanup_stale_bindings_quarantine_g115_12044.py's `box`. The bash that runs the
sweep: test_cleanup_stale_bindings_find_failure_g115_13630.py's `_shim_bash` (Git's bin\\bash.exe
launcher puts /usr/bin ahead of PATH, so a shim is only reached under the raw usr\\bin\\bash.exe).
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_find_failure_g115_13630 import _shim_bash  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import SID, _age, box  # noqa: E402,F401

STALE_ACTIVE = "sid-orphan-stale-active"
STALE_CLOSED = ("sid-orphan-closed-1", "sid-orphan-closed-2", "sid-orphan-closed-3")
FRESH_ACTIVE = "sid-orphan-fresh-active"


def _carrier(session: Path, sid: str, state: str, days: float | None) -> None:
    p = session / f"body-heartbeat-{sid}.json"
    p.write_text(json.dumps({"sid": sid, "body_state": state}), encoding="utf-8")
    if days is not None:
        _age(p, days)


def _recording_shims(root: Path, record: Path, touch_after_pass: Path | None = None) -> Path:
    """`find` and `grep` that append one line to `record` per call naming a carrier, then run the
    real tool. A `find` over the whole session dir (it carries -maxdepth) records `find-pass`, one
    naming a single carrier records `find`. With `touch_after_pass`, the shim touches that carrier
    right after the pass returns, as a Body writing between the read and the reconcile would. The
    real tools' paths are resolved once, here; looking them up on PATH inside the shim can re-run
    the shim itself (the note on _shim in the g115_13630 test). Written as bytes: a CRLF shebang
    does not run under Windows bash."""
    d = root / "hbshim"
    d.mkdir()
    rec = record.as_posix()
    for tool in ("find", "grep"):
        real = subprocess.run([BASH, "-c", f"type -P {tool}"], capture_output=True, text=True,
                              check=True).stdout.strip()
        if tool == "grep":
            body = (
                "#!/usr/bin/env bash\n"
                f'case " $* " in *body-heartbeat-*) printf "grep\\n" >> "{rec}";; esac\n'
                f'exec "{real}" "$@"\n'
            )
        else:
            touch = (f'case " $* " in *" -maxdepth "*body-heartbeat-*) '
                     f'touch "{touch_after_pass.as_posix()}";; esac\n') if touch_after_pass else ""
            body = (
                "#!/usr/bin/env bash\n"
                'case " $* " in *body-heartbeat-*) '
                'case " $* " in *" -maxdepth "*) k=find-pass;; *) k=find;; esac\n'
                f'    printf "%s\\n" "$k" >> "{rec}";; esac\n'
                f'out="$("{real}" "$@")"; rc=$?\n'
                f"{touch}"
                '[ -n "$out" ] && printf "%s\\n" "$out"\n'
                "exit $rc\n"
            )
        f = d / tool
        f.write_bytes(body.encode("utf-8"))
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


def _sweep(root: Path, shim: Path) -> subprocess.CompletedProcess:
    bash, after_shim = _shim_bash()
    env = dict(os.environ, PATH=os.pathsep.join([shim.as_posix(), *after_shim, os.environ["PATH"]]))
    return subprocess.run([bash, str(root / "core" / "scripts" / "cleanup-stale-bindings.sh")],
                          cwd=root, capture_output=True, text=True, timeout=120, env=env)


def _live_dir_carrier(box: Path) -> None:
    """The box's session dir is 3 days old, so the session-dir sweep would reap it first and turn its
    carrier into an orphan. A file written now keeps that dir live (Signal 1), which is the case this
    carrier stands for: a Body whose session dir still exists."""
    (box / "agents" / "alpha" / "sessions" / SID / "scratch" / "fresh.txt").write_text(
        "live", encoding="utf-8")
    _carrier(box / "agents" / "alpha" / "session", SID, "active", 3)


def _populate(box: Path) -> None:
    session = box / "agents" / "alpha" / "session"
    _carrier(session, STALE_ACTIVE, "active", 3)
    for sid in STALE_CLOSED:
        _carrier(session, sid, "closed", 3)
    _carrier(session, FRESH_ACTIVE, "active", None)
    _live_dir_carrier(box)


def test_one_find_and_one_grep_for_all_of_an_agents_carriers(box):
    _populate(box)
    record = box / "calls.txt"
    r = _sweep(box, _recording_shims(box, record))
    assert r.returncode == 0, r.stderr
    calls = record.read_text(encoding="utf-8").split() if record.exists() else []
    assert calls.count("find-pass") == 1, (calls, r.stderr)
    assert calls.count("grep") == 1, (calls, r.stderr)
    # The one per-carrier find is the gate re-asked for STALE_ACTIVE, the only carrier that reaches
    # the reconcile; with the old shape this was one find for each of the five orphans.
    assert calls.count("find") == 1, (calls, r.stderr)


def test_only_the_stale_active_orphan_reaches_the_reconcile(box):
    _populate(box)
    r = _sweep(box, _recording_shims(box, box / "calls.txt"))
    assert r.returncode == 0, r.stderr
    reached = [sid for sid in (STALE_ACTIVE, FRESH_ACTIVE, SID, *STALE_CLOSED)
               if f"reconcile failed for {sid} " in r.stderr]
    assert reached == [STALE_ACTIVE], r.stderr


def test_a_carrier_written_after_the_pass_is_refused_at_the_reconcile(box):
    """STALE_ACTIVE is stale when the pass reads the lists and is written right after, so the lists
    let it through. The recorded per-carrier `find` proves it got past both of them; the missing
    warning proves the gate re-asked there refused it."""
    _populate(box)
    carrier = box / "agents" / "alpha" / "session" / f"body-heartbeat-{STALE_ACTIVE}.json"
    record = box / "calls.txt"
    r = _sweep(box, _recording_shims(box, record, touch_after_pass=carrier))
    assert r.returncode == 0, r.stderr
    calls = record.read_text(encoding="utf-8").split() if record.exists() else []
    assert calls.count("find-pass") == 1 and calls.count("find") == 1, (calls, r.stderr)
    assert f"reconcile failed for {STALE_ACTIVE} " not in r.stderr, r.stderr


def test_an_agent_with_no_orphan_spawns_nothing(box):
    """The steady state the old comment promised, and now delivers: every carrier has a live dir."""
    _live_dir_carrier(box)
    record = box / "calls.txt"
    r = _sweep(box, _recording_shims(box, record))
    assert r.returncode == 0, r.stderr
    assert not record.exists() or not record.read_text(encoding="utf-8").strip(), (
        record.read_text(encoding="utf-8"))
