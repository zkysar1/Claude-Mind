"""Pin : a worker Body pulls the framework at the claim, before its goal runs.

The worker loop's Phase -0.3 pull (iteration-push.sh --no-push) is a step the
model runs, and Bodies skip it: measured 2026-09-28, one Body claimed a goal on a
checkout 316 commits behind and another ran a 9 h unit on the same stale code.
aspirations-claim.sh now runs the pull itself for a worker (BODY_WM_PATH set),
before the claim call. These tests pin the four properties that fix depends on:

  * it fires for a worker and never for the reducer (no BODY_WM_PATH);
  * nothing it prints reaches STDOUT, which carries the goal JSON every caller
    parses (guard-3189: banner on stderr, payload on stdout). Since g-375-137 it
    prints nothing at all while the claim is pending: its output is held in
    _CLAIM_HELD_ERR and reaches stderr after the post-claim effects
    (test_claim_closed_pipe_effects.py pins that emission end to end);
  * a failing pull never fails the claim (fail-soft);
  * it runs at top level between the query build and the claim call, so it
    precedes the claim, rather than inside _post_claim_effects (which runs after);
  * when the pull moved HEAD over daemon code, the claim waits (bounded) for the
    restarted daemon before it is sent: a claim POSTed into the post-merge hook's
    restart got an empty reply and failed, 4 of 12 such claims in 48 h (2026-11-21).

Behavioural tests EXTRACT the shell block the script actually runs and execute it
against a stub iteration-push.sh (guard-4323: validate the production code, never
a copy written in the probe).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

SCRIPTS = Path(__file__).resolve().parents[1]
CLAIM_SH = SCRIPTS / "aspirations-claim.sh"
SRC = CLAIM_SH.read_text(encoding="utf-8")

# Any gate line is accepted here on purpose: the behavioural tests below, not
# this pattern, decide whether the gate is right (a mutated gate must fail THEM).
_BLOCK_RE = re.compile(
    # The anchor stops BEFORE the goal-id parenthetical that follows the heading: the seed
    # plant scrubs it, so the id-bearing anchor matches nothing at a plant. `.*?\n` takes the
    # rest of the heading line either way.
    r'# ── WORKER PULL AT THE CLAIM.*?\n'
    r'(if \[[^\n]*\]; then\n.*?\nfi)\n',
    re.S,
)
_CLAIM_CALL = 'RESPONSE="$(rt_call POST /v1/aspirations/claim'
_QUERY_START = 'QUERY="id=${GOAL_ID}&agent=${AGENT}"'


def _shipped_block() -> str:
    m = _BLOCK_RE.search(SRC)
    assert m, (
        "the worker-pull block in aspirations-claim.sh has moved or changed shape; "
        "these tests run the SHIPPED block and cannot fall back to a copy."
    )
    return m.group(1)


def _run(tmp_path: Path, body_wm: str | None, stub_rc: int = 0) -> tuple[subprocess.CompletedProcess, Path]:
    """Run the shipped block with CORE_ROOT pointing at a stub iteration-push.sh."""
    core = tmp_path / "core"
    (core / "scripts").mkdir(parents=True)
    calls = tmp_path / "calls.txt"
    stub = core / "scripts" / "iteration-push.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'echo "STUB-STDOUT line"\n'
        f"exit {stub_rc}\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "BODY_WM_PATH"}
    env["CORE_ROOT"] = str(core)
    if body_wm is not None:
        env["BODY_WM_PATH"] = body_wm
    script = ('CORE_ROOT="$CORE_ROOT"\n' + _shipped_block() + '\necho "BLOCK-RC=$?" >&2\n'
              'printf "HELD<<%s>>\\n" "${_CLAIM_HELD_ERR:-}" >&2\n')
    proc = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    return proc, calls


def test_worker_pulls_with_no_push(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, body_wm="/some/body-wm.yaml")
    assert proc.returncode == 0
    assert calls.exists(), "a worker claim must run the pull"
    assert calls.read_text(encoding="utf-8").split() == ["--no-push"]


def test_pull_output_never_reaches_stdout(tmp_path: Path) -> None:
    proc, _ = _run(tmp_path, body_wm="/some/body-wm.yaml")
    assert proc.stdout == "", "stdout carries the goal JSON; the pull must never print there"
    live, held = proc.stderr.split("HELD<<", 1)
    assert "STUB-STDOUT line" not in live, "the pull's output must be held, not printed live"
    assert "STUB-STDOUT line" in held  # positive control: the stub did print, and it was kept


def test_reducer_never_pulls_here(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, body_wm=None)
    assert proc.returncode == 0
    assert not calls.exists(), "without BODY_WM_PATH (the reducer) the block must not run"


def test_empty_body_wm_path_is_not_a_worker(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, body_wm="")
    assert proc.returncode == 0
    assert not calls.exists()


def test_failed_pull_is_soft(tmp_path: Path) -> None:
    proc, calls = _run(tmp_path, body_wm="/some/body-wm.yaml", stub_rc=7)
    assert calls.exists()
    assert "BLOCK-RC=0" in proc.stderr, "a failing pull must not fail the claim"


OLD_SHA, NEW_SHA = "a" * 40, "b" * 40


def _run_wait(tmp_path: Path, *, body_wm: str | None = "/some/body-wm.yaml", move: bool = True,
              code_changed: bool = True, fresh_at: int = 3, head_known: bool = True,
              bound_s: str | None = None,
              record_sha: str | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    """Run the shipped block with stand-ins for what it reads: HEAD (rt_on_disk_sha),
    the daemon's freshness (rt_daemon_is_fresh, fresh from poll `fresh_at` on), and the
    hook's daemon-code predicate (a stub mind-api-code-changed.sh)."""
    core = tmp_path / "core"
    (core / "scripts").mkdir(parents=True)
    head, polls, pred_args = tmp_path / "head", tmp_path / "polls", tmp_path / "pred-args"
    if head_known:
        head.write_text(OLD_SHA, encoding="utf-8")
    if record_sha is not None:
        # A pull an earlier claim started: it finished and moved HEAD, and no claim
        # has read it yet (core/ is no git dir, so the record sits in CORE_ROOT).
        head.write_text(NEW_SHA, encoding="utf-8")
        (core / "claim-pull.pid").write_text(f"1 {int(time.time())} {record_sha}\n", encoding="utf-8")
        (core / "claim-pull.log").write_text("", encoding="utf-8")
        (core / "claim-pull.rc").write_text("0\n", encoding="utf-8")
    (core / "scripts" / "iteration-push.sh").write_text(
        "#!/usr/bin/env bash\n"
        + (f'printf "%s" "{NEW_SHA}" > "{head}"\n' if move else "")
        + "exit 0\n", encoding="utf-8")
    (core / "scripts" / "mind-api-code-changed.sh").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" >> "{pred_args}"\n'
        f"exit {0 if code_changed else 1}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("BODY_WM_PATH", "CLAIM_RESTART_WAIT_S")}
    env["CORE_ROOT"] = str(core)
    if body_wm is not None:
        env["BODY_WM_PATH"] = body_wm
    if bound_s is not None:
        env["CLAIM_RESTART_WAIT_S"] = bound_s
    prelude = (
        f'rt_on_disk_sha() {{ [ -f "{head}" ] && cat "{head}"; }}\n'
        f'rt_daemon_is_fresh() {{ local n; n=$(( $(cat "{polls}" 2>/dev/null || echo 0) + 1 )); '
        f'echo "$n" > "{polls}"; [ "$n" -ge {fresh_at} ]; }}\n'
    )
    script = ('CORE_ROOT="$CORE_ROOT"\n' + prelude + _shipped_block() + '\necho "BLOCK-RC=$?" >&2\n'
              'printf "HELD<<%s>>\\n" "${_CLAIM_HELD_ERR:-}" >&2\n')
    proc = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=30)
    seen = {
        "polls": int(polls.read_text(encoding="utf-8")) if polls.exists() else 0,
        "pred_args": pred_args.read_text(encoding="utf-8").split() if pred_args.exists() else None,
        "held": proc.stderr.split("HELD<<", 1)[-1],
    }
    return proc, seen


def test_daemon_code_pull_waits_for_the_restarted_daemon(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, fresh_at=3)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["polls"] == 3, "the claim must poll until the daemon serves the new HEAD, then stop"
    # guard-7852: one argument, BASE, and it is the HEAD from BEFORE the pull
    assert seen["pred_args"] == [OLD_SHA]
    assert "the claim waited" in seen["held"]
    assert proc.stdout == ""


def test_a_reused_pull_still_waits_for_the_restart_it_started(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, fresh_at=3, record_sha=OLD_SHA)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["pred_args"] == [OLD_SHA], "the base is the HEAD from before that earlier pull"
    assert seen["polls"] == 3


def test_pull_that_did_not_move_head_never_waits(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, move=False)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["polls"] == 0 and seen["pred_args"] is None
    assert "daemon code" not in seen["held"]


def test_merge_without_daemon_code_never_waits(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, code_changed=False)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["pred_args"] == [OLD_SHA]  # positive control: the predicate was asked
    assert seen["polls"] == 0, "no restart was started, so there is nothing to wait for"


def test_unknown_pre_pull_head_never_waits(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, head_known=False)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["polls"] == 0 and seen["pred_args"] is None


def test_wait_is_bounded_and_the_claim_still_goes(tmp_path: Path) -> None:
    import time
    t0 = time.monotonic()
    proc, seen = _run_wait(tmp_path, fresh_at=10**6, bound_s="2")
    assert "BLOCK-RC=0" in proc.stderr, "a daemon that never turns fresh must not fail the claim"
    assert time.monotonic() - t0 < 15
    assert seen["polls"] >= 1
    assert "sent anyway" in seen["held"]


def test_reducer_never_waits(tmp_path: Path) -> None:
    proc, seen = _run_wait(tmp_path, body_wm=None)
    assert "BLOCK-RC=0" in proc.stderr
    assert seen["polls"] == 0 and seen["pred_args"] is None


def test_block_runs_before_the_claim_at_top_level() -> None:
    block_at = SRC.index(_shipped_block())
    query_at = SRC.index(_QUERY_START)
    claim_at = SRC.index(_CLAIM_CALL)
    # _post_claim_effects is DEFINED above the query build and runs after the claim,
    # so "before the claim call" alone would not rule out a block inside it.
    # SRC.index finds the FIRST claim call; the second one is the retry after a
    # daemon autospawn, which runs after the first and so after the pull too.
    assert query_at < block_at < claim_at


def _run_record(tmp_path: Path, record: str) -> tuple[subprocess.CompletedProcess, bool]:
    """Run the shipped block over a pull record a previous claim left behind. `record` is
    bash that writes it, with $REC the record's path and $NOW the epoch. -> (proc, pulled)."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    core = tmp_path / "core"
    (core / "scripts").mkdir(parents=True)
    calls = tmp_path / "calls.txt"
    (core / "scripts" / "iteration-push.sh").write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{calls}"\necho NEW-PULL-OUTPUT\n',
        encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CLAIM_PULL_WAIT_S"}
    env.update({"CORE_ROOT": str(core), "BODY_WM_PATH": "/some/body-wm.yaml"})
    script = (f'CORE_ROOT="$CORE_ROOT"\nREC="{tmp_path}/.git/claim-pull"; NOW=$(date +%s)\n'
              + record + "\n" + _shipped_block()
              + '\n[ -z "${SLEEPER:-}" ] || kill "$SLEEPER"\n'
              + 'printf "HELD<<%s>>\\n" "${_CLAIM_HELD_ERR:-}" >&2\n'
              + 'ls "$REC".* >&2 2>/dev/null || echo NO-RECORD >&2\n')
    proc = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    return proc, calls.exists()


_FINISHED = ('echo "1 $NOW " > "$REC.pid"; echo OLD-PULL-OUTPUT > "$REC.log"; echo 0 > "$REC.rc"')


def test_a_recently_finished_pull_is_this_claims_pull(tmp_path: Path) -> None:
    proc, pulled = _run_record(tmp_path, _FINISHED)
    assert not pulled and "OLD-PULL-OUTPUT" in proc.stderr
    assert "NO-RECORD" in proc.stderr, "a consumed record is removed"


def test_a_pull_finished_long_ago_is_run_again(tmp_path: Path) -> None:
    proc, pulled = _run_record(tmp_path, _FINISHED + '\ntouch -d "@$((NOW - 3600))" "$REC.rc"')
    assert pulled and "NEW-PULL-OUTPUT" in proc.stderr
    assert "OLD-PULL-OUTPUT" not in proc.stderr


def test_a_dead_pull_record_is_run_again(tmp_path: Path) -> None:
    proc, pulled = _run_record(tmp_path, 'true & wait; echo "$! $NOW " > "$REC.pid"')
    assert pulled and "NEW-PULL-OUTPUT" in proc.stderr


def test_a_pull_running_over_an_hour_is_not_waited_for(tmp_path: Path) -> None:
    proc, pulled = _run_record(
        tmp_path, 'sleep 30 >/dev/null 2>&1 & SLEEPER=$!; echo "$SLEEPER $((NOW - 4000)) " > "$REC.pid"')
    assert not pulled, "a second pull would collide with the running one"
    assert "has run over an hour" in proc.stderr and proc.returncode == 0
