"""Pin the dedup consult in recurring-close.sh's refuse-guard ().

The defect these tests exist for: the refuse-guard read `expires_at` ALONE. An
expired foreign payload was overwritten freely — narrower than the consumer.
Since g-115-13639 the consumer (Phase -0.5c.2) asks spark-fire-dedup before it
clears an expired DEEP payload, so one that aged out unconsumed (a held spark)
is STILL OWED there; overwriting it on expiry alone cancelled the owed spark
with nothing reporting it. The guard now matches the consumer: an expired DEEP
foreign payload is overwritten ONLY when spark-fire-dedup says skip (a record
holds that its spark fired); while it says fire (no record) the guard refuses.

Strategy — EXTRACT-AND-RUN, not source-grep. These tests slice the REAL
`write_phase6_sentinel` function out of recurring-close.sh at test time and
execute it against stub wm-read.sh / wm-set.sh, so the refusal predicate under
test is the production code, and the dedup consult runs the REAL
spark-fire-dedup.py. A grep assertion cannot express the two branches at all.

Cross-refs:
  - g-115-16199 (this fix — expired deep payload consulted against dedup)
  - g-115-13639 (the consumer-side dedup consult that widened the obligation)
  - guard-2104 (refuse-loudly; the guard these tests extend)
  - core/scripts/spark-fire-dedup.py check (exit 0 = fire, exit 1 = skip)
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
RECURRING_CLOSE_SH = CORE_SCRIPTS / "recurring-close.sh"

from _bash_helpers import BASH  # rb-1472

_START_ANCHOR = "write_phase6_sentinel() {"
_END_ANCHOR = "\nwrite_phase6_sentinel\n"


def _extract_fn() -> str:
    """Slice the REAL write_phase6_sentinel function out of recurring-close.sh.

    Executing the extracted lines — rather than a hand-copied reproduction — is
    what makes this a test of production code. The anchors are the declaration
    and the bare call site; either drifting fails loudly here.
    """
    src = RECURRING_CLOSE_SH.read_text(encoding="utf-8").splitlines()
    start = end = None
    for i, line in enumerate(src):
        if line.strip() == _START_ANCHOR.strip() and start is None:
            start = i
        elif line.strip() == "write_phase6_sentinel" and start is not None:
            end = i
            break
    assert start is not None, (
        f"START anchor {_START_ANCHOR!r} not found in {RECURRING_CLOSE_SH} — "
        "the function was moved/renamed; update the anchor"
    )
    assert end is not None, (
        "END anchor (the bare `write_phase6_sentinel` call) not found after the "
        "declaration in recurring-close.sh"
    )
    body = "\n".join(src[start:end])
    assert "spark-fire-dedup.py" in body, (
        "extracted function no longer consults spark-fire-dedup.py — the "
        "g-115-16199 guard was removed or moved; review this test"
    )
    return body


def _chmod_x(p: Path) -> None:
    p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _run(fn_body: str, *, slot_payload: str, fired_map: str,
         diary: str = "", goal_id: str = "g-MINE-01", agent: str = "tst",
         stub_dedup: str = "") -> subprocess.CompletedProcess:
    """Execute the extracted write_phase6_sentinel against stub wm wrappers.

    slot_payload: what the stub wm-read.sh serves for pending_phase_6_spark.
    fired_map: what the stub wm-read.sh serves for spark_fired_session.
    diary: content for the execution-diary.jsonl the real dedup may corroborate
           against ("" = no diary file).
    stub_dedup: when set, replaces spark-fire-dedup.py in the stub script dir
           with this bash stub (used to drive the fail-closed branch).
    """
    td = Path(tempfile.mkdtemp(prefix="p6dedup-"))
    wm_set_stdin = td / "wm_set_stdin.json"
    try:
        stub_dir = td / "scripts"
        stub_dir.mkdir()

        # Stub wm-read.sh: serves the slot and the fired map by slot name.
        read_stub = stub_dir / "wm-read.sh"
        read_stub.write_text(
            "#!/usr/bin/env bash\n"
            f'if [[ "$1" == "pending_phase_6_spark" ]]; then '
            f'printf "%s" {json.dumps(slot_payload)}; exit 0; fi\n'
            f'if [[ "$1" == "spark_fired_session" ]]; then '
            f'printf "%s" {json.dumps(fired_map)}; exit 0; fi\n'
            'printf "null"\n'
        )
        _chmod_x(read_stub)

        # Capture wm-set.sh writes (the overwrite is what the tests observe).
        wmset = stub_dir / "wm-set.sh"
        wmset.write_text(
            "#!/usr/bin/env bash\n"
            f'cat > {json.dumps(str(td / "wm_set_stdin.json"))}\n'
        )
        _chmod_x(wmset)

        # python3 shim -> this interpreter (the function resolves PYLAUNCH via
        # rt_python_launcher; the shim keeps that deterministic).
        py3 = stub_dir / "python3"
        py3.write_text(
            "#!/usr/bin/env bash\n"
            f'exec {json.dumps(sys.executable)} "$@"\n'
        )
        _chmod_x(py3)

        if stub_dedup:
            dedup = stub_dir / "spark-fire-dedup.py"
            dedup.write_text(stub_dedup)
            _chmod_x(dedup)
        else:
            os.symlink(CORE_SCRIPTS / "spark-fire-dedup.py",
                       stub_dir / "spark-fire-dedup.py")

        # Fake project root: agents/<agent>/session/execution-diary.jsonl.
        proj = td / "proj"
        (proj / "agents" / agent / "session").mkdir(parents=True)
        if diary:
            (proj / "agents" / agent / "session" / "execution-diary.jsonl"
             ).write_text(diary, encoding="utf-8")

        # A source file recurring_tally.read_goal can open and return None from.
        src = td / "src.jsonl"
        src.write_text("[]\n", encoding="utf-8")

        # fn_body IS the function definition; define it, then CALL it. (A bare
        # wrapper that only defines would run nothing — the bug this caught.)
        prog = fn_body + "\nwrite_phase6_sentinel\n"
        env = dict(os.environ)
        env["SCRIPT_DIR"] = str(stub_dir)
        env["PROJECT_ROOT"] = str(proj)
        env["MIND_AGENT"] = agent
        env["GOAL_ID"] = goal_id
        env["SOURCE"] = "world"
        env["OUTCOME"] = "deep"
        env["SUMMARY"] = "a deep framework close"
        env["SRC_FILE"] = str(src)
        env["PYLAUNCH"] = str(py3)
        r = subprocess.run(
            [BASH, "-c", prog], env=env,
            capture_output=True, text=True, timeout=60,
        )
        # Return the run PLUS the captured overwrite payload (None when the
        # guard refused, i.e. no wm-set write happened).
        r._wm_set_payload = (
            wm_set_stdin.read_text(encoding="utf-8")
            if wm_set_stdin.exists() else None
        )
        return r
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _expired_deep_payload(goal_id: str, *, set_at: str | None = None) -> str:
    """A foreign DEEP sentinel that aged out unconsumed (the  shape).

    set_at defaults to 14 hours ago: far enough back that ANY recorded fire for
    this goal falls inside the lifted upper bound (consumed_at = now) but well
    outside a stale window — the record's presence is what decides the verdict.
    """
    now = datetime.now()
    set_at = set_at or (now - timedelta(hours=14)).isoformat(timespec="seconds")
    return json.dumps({
        "goal_id": goal_id,
        "outcome": "deep",
        "source": "world",
        "summary": "held spark",
        "set_at": set_at,
        "expires_at": (now - timedelta(hours=8)).isoformat(timespec="seconds"),
        "occurrence_started_at": (now - timedelta(hours=14)).isoformat(timespec="seconds"),
    })


# ─── behavioral: both branches of the new predicate ─────────────────────────


def test_expired_deep_foreign_sentinel_with_no_record_is_refused():
    """Branch (a): expired DEEP foreign payload, dedup says FIRE -> REFUSE.

    Pre-fix this shape was overwritten on expiry alone, silently cancelling the
    owed spark. Post-fix the guard consults the dedup record and keeps the
    obligation alive: no wm-set write, a loud refusal naming the foreign goal.
    """
    r = _run(_extract_fn(),
             slot_payload=_expired_deep_payload("g-OTHER-01"),
             fired_map="{}")
    assert r.returncode == 0, f"block exited non-zero: {r.returncode}; stderr={r.stderr!r}"
    assert "REFUSING to overwrite pending_phase_6_spark" in r.stderr, (
        "the guard must refuse loudly (guard-2104); stderr was: " + r.stderr[:400]
    )
    assert "g-OTHER-01" in r.stderr, (
        "the refusal must name the foreign obligation it is protecting"
    )
    assert r._wm_set_payload is None, (
        "no wm-set write may happen while the obligation stands"
    )


def test_expired_deep_foreign_sentinel_with_fired_record_is_overwritten():
    """Branch (b): expired DEEP foreign payload, dedup says SKIP -> OVERWRITE.

    The record holds that the foreign goal's spark fired, so nothing is owed and
    the slot may be reclaimed for THIS close. The real spark-fire-dedup.py runs:
    the record is stamped now, well inside the window the guard brackets around
    the aged set_at via --consumed-at.
    """
    fired = json.dumps({"g-OTHER-01": datetime.now().isoformat(timespec="seconds")})
    r = _run(_extract_fn(),
             slot_payload=_expired_deep_payload("g-OTHER-01"),
             fired_map=fired)
    assert r.returncode == 0, f"block exited non-zero: {r.returncode}; stderr={r.stderr!r}"
    assert "REFUSING" not in r.stderr, (
        "a fired foreign obligation must NOT be protected; stderr was: "
        + r.stderr[:400]
    )
    assert r._wm_set_payload is not None, (
        "the slot must be reclaimed for THIS close once the spark fired"
    )
    payload = json.loads(r._wm_set_payload)
    assert payload.get("goal_id") == "g-MINE-01", (
        "the overwritten payload must carry THIS close's goal, got: "
        + repr(payload.get("goal_id"))
    )


def test_expired_routine_foreign_sentinel_is_overwritten_without_consulting_dedup():
    """Routine owes no spark: an expired ROUTINE foreign payload is overwritten
    freely, exactly as before the fix — no dedup consult, no refusal.

    The stub dedup here always says fire; if the guard consulted it for a
    routine payload, this test would see the refusal instead of the write.
    """
    now = datetime.now()
    payload = json.dumps({
        "goal_id": "g-OTHER-02",
        "outcome": "routine",
        "source": "world",
        "summary": "routine close",
        "set_at": (now - timedelta(hours=14)).isoformat(timespec="seconds"),
        "expires_at": (now - timedelta(hours=8)).isoformat(timespec="seconds"),
    })
    r = _run(_extract_fn(), slot_payload=payload, fired_map="{}",
             stub_dedup="#!/usr/bin/env bash\necho fire\nexit 0\n")
    assert r.returncode == 0, f"block exited non-zero: {r.returncode}; stderr={r.stderr!r}"
    assert "REFUSING" not in r.stderr, (
        "an expired routine payload owes no spark and must not be refused"
    )


def test_dedup_probe_error_fails_closed_to_refusal():
    """The fail-closed branch: a broken dedup probe (here: the stub exits
    non-zero with no verdict) keeps the obligation alive. The safe direction is
    to protect, never to cancel on a broken probe.
    """
    r = _run(_extract_fn(),
             slot_payload=_expired_deep_payload("g-OTHER-03"),
             fired_map="{}",
             stub_dedup="#!/usr/bin/env bash\necho 'boom' >&2\nexit 2\n")
    assert r.returncode == 0, f"block exited non-zero: {r.returncode}; stderr={r.stderr!r}"
    assert "REFUSING to overwrite pending_phase_6_spark" in r.stderr, (
        "a broken dedup probe must fail closed to refusal; stderr was: "
        + r.stderr[:400]
    )


# ─── structural: the consult is wired, not inert ────────────────────────────


def test_the_guard_consults_the_real_dedup_with_consumed_at():
    """WIRING pin: the production block must call spark-fire-dedup.py check and
    pass --consumed-at, the same lifted upper bound the consumer uses (g-115-13639).
    Without it a stale record could not lift the bound for an aged sentinel and
    branch (b) would silently regress to branch (a).
    """
    body = _extract_fn()
    assert "spark-fire-dedup.py" in body, "the guard must consult spark-fire-dedup.py"
    assert '"check"' in body or "'check'" in body, "the guard must call the check subcommand"
    assert "--consumed-at" in body, (
        "the guard must pass --consumed-at so the upper bound lifts to the "
        "consultation moment, matching Phase -0.5c.2"
    )
    assert "--sentinel-set-at" in body, (
        "the guard must pass the sentinel's set_at so dedup is consumption-based"
    )


if __name__ == "__main__":
    sys.exit(0 if not subprocess.call([sys.executable, "-m", "pytest", __file__, "-v"]) else 1)