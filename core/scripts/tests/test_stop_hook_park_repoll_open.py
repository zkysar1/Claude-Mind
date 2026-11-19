"""A parked worker Body whose park re-poll is OPEN owes a SELECT ().

WHAT THIS PINS
--------------
``body-manifest.py park-due`` answering DUE stamps ``repoll_opened_at``; the next park
stamps ``last_parked_at`` past it and so closes the re-poll (``parked_at`` stands in
before any re-park), the predicate ``parked-body-gate.py`` lets work through on. While
the re-poll is open, stop-hook.sh's park valve BLOCKs the turn-end with a plain-words
rail logged as ``gate=worker-net-repoll-open``, at most twice per re-poll (the record
``sessions/<SID>/repoll-open-blocks`` holds ``<repoll_opened_at> <n>``), and after that
ALLOWs as it did before. Measured case: one worker Body on 2026-11-18 re-armed its
wakeup after seven DUE answers and did no work for five hours.

Two properties the fix depends on are pinned beside the behaviour:
- the BLOCK is NOT counted by the worker fence (its needle is
  ``loop_exhaustion_fence.WORKER_NET_TURN_END``): that count still holds the BLOCKs that
  parked the Body, so counting these would re-park it at once and close the re-poll;
- the rail names no skill (Zak-Code answers a reason that names one by delivering the
  skill's whole body) and arms no wakeup (the Body is mid-turn);
- the rail names the two commands that decide the re-poll, the Phase 0.5 poll and
  ``worker_execute.py claim-top`` (rail v2: v1's abstract "then SELECT" drew rule reads
  and vetting of undetermined rows on both trial Bodies, not claims).
Every stamp the predicate cannot read keeps today's ALLOW.

HARNESS REUSE from test_stop_hook_in_flight_integration: ``_drive`` builds its root at
``<tmp>/hookroot`` and calls ``mutate`` after the root exists, so ``mutate`` is where a
test appends the stamps to the manifest, seeds the budget record and edits the hook.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import loop_exhaustion_fence as lef  # noqa: E402
from test_stop_hook_in_flight_integration import (  # noqa: E402
    AGENT,
    BODY_SID,
    _blocked,
    _drive,
    _hook_log,
)

PARKED = "2026-11-18T07:55:43"
OPENED = "2026-11-18T14:02:23"
OPEN_BLOCK = f"BLOCK gate=worker-net-repoll-open sid={BODY_SID} agent={AGENT} "
PARK_ALLOW = f"ALLOW gate=worker-net-body-parked sid={BODY_SID} agent={AGENT}"

# The fix's own lines, verbatim; the mutation proofs remove exactly these.
PREDICATE = '[[ "$_PK_OPEN" > "$_PK_LAST" ]]'
BUDGET = '[ "$_PK_N" -lt 2 ]'
FALLBACK = ('            [ -n "$_PK_LAST" ] || _PK_LAST="$(sed -n "s/^parked_at: '
            "'\\{0,1\\}\\($_PK_TS\\)'\\{0,1\\}[[:space:]]*\\$/\\1/p\" \"$_PK_BM\" 2>/dev/null"
            ' | head -n 1)"\n')


def _stamps(opened=OPENED, last=PARKED, parked=PARKED) -> str:
    """The manifest fields in the quoted form _render_manifest emits; None omits one."""
    out = ""
    for key, value in (("parked_at", parked), ("last_parked_at", last),
                       ("repoll_opened_at", opened)):
        if value is not None:
            out += f"{key}: '{value}'\n"
    return out


def _edit(*pairs):
    """A hook-source edit; each needle must occur exactly once, so a moved line fails
    loudly instead of leaving a proof that mutates nothing."""
    def edit(src: str) -> str:
        for needle, repl in pairs:
            assert src.count(needle) == 1, (
                f"expected exactly 1 occurrence of {needle!r}; the fix moved, update this proof")
            src = src.replace(needle, repl)
        return src
    return edit


def _session(root: pathlib.Path) -> pathlib.Path:
    return root / "agents" / AGENT / "sessions" / BODY_SID


def _producer_manifest(**stamps) -> str:
    """The whole manifest as body-manifest.py's own renderer writes it (guard-920)."""
    spec = importlib.util.spec_from_file_location("body_manifest", SCRIPTS / "body-manifest.py")
    bm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bm)
    return bm._render_manifest({"sid": BODY_SID, "agent": AGENT, "env_id": "local",
                                "role": "worker", "body_state": "parked", **stamps})


def _run(tmp_path, stamps=None, budget=None, edit=None, rendered=None):
    """One parked turn-end in the production shape (env scrubbed, no runner file).
    `rendered` replaces the fixture manifest whole; otherwise `stamps` are appended.
    No trial flag is written: the rail has been on for every Body since its rollout."""
    stamps = _stamps() if stamps is None else stamps

    def mutate(src: str) -> str:
        root = tmp_path / "hookroot"
        manifest = _session(root) / "body-manifest.yaml"
        assert manifest.is_file(), "_drive no longer writes the Body manifest before mutate"
        if rendered is not None:
            manifest.write_text(rendered, encoding="utf-8")
        else:
            with manifest.open("a", encoding="utf-8") as f:
                f.write(stamps)
        if budget is not None:
            (_session(root) / "repoll-open-blocks").write_text(budget, encoding="utf-8")
        return edit(src) if edit else src

    proc, _shard, root = _drive(tmp_path, closing=False, scrub_env=True, runner_file=False,
                                body_state="parked", mutate=mutate)
    assert proc.returncode == 0, f"hook must fail-open: {proc.stderr[-2000:]}"
    return proc, root


def _record(root) -> str:
    p = _session(root) / "repoll-open-blocks"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _assert_open_block(proc, root, n):
    log = _hook_log(root)
    assert _blocked(proc), f"an open re-poll's turn-end was ALLOWED.\nstdout:\n{proc.stdout}\nlog:\n{log}"
    assert f"{OPEN_BLOCK}n={n} opened={OPENED}" in log, f"the BLOCK was not logged as n={n}; log:\n{log}"
    assert PARK_ALLOW not in log, f"the park valve also ALLOWed; log:\n{log}"
    assert lef.WORKER_NET_TURN_END not in log, (
        f"the BLOCK reads as a worker-net BLOCK, which the worker fence counts; log:\n{log}")
    assert '"wakeup"' not in proc.stdout, f"a blocked turn armed or cancelled a wakeup:\n{proc.stdout}"
    assert "Skill(" not in proc.stdout, f"the rail must name no skill:\n{proc.stdout}"
    for step in ("py -3 core/scripts/worker_reducer_liveness.py",
                 "py -3 core/scripts/worker_execute.py claim-top --top 10",
                 "an undetermined row is claimable"):
        assert step in proc.stdout, f"the rail must name {step!r}:\n{proc.stdout}"
    assert _record(root) == f"{OPENED} {n}\n", f"budget record: {_record(root)!r}"


def _assert_todays_allow(proc, root):
    log = _hook_log(root)
    assert not _blocked(proc), f"the turn-end was BLOCKED.\nstdout:\n{proc.stdout}\nlog:\n{log}"
    assert PARK_ALLOW in log, f"the park valve did not ALLOW; log:\n{log}"
    assert "repoll-open" not in log, f"the new BLOCK fired; log:\n{log}"
    assert '"wakeup"' in proc.stdout and '"delay_seconds": 3600' in proc.stdout, (
        f"the park valve no longer arms its re-poll:\n{proc.stdout}")


# ── the BLOCK and its budget ────────────────────────────────────────────────

def test_an_open_repoll_blocks_the_turn_end(tmp_path):
    proc, root = _run(tmp_path)
    _assert_open_block(proc, root, 1)


def test_the_second_turn_end_of_one_repoll_is_blocked_again(tmp_path):
    proc, root = _run(tmp_path, budget=f"{OPENED} 1\n")
    _assert_open_block(proc, root, 2)


def test_after_two_blocks_the_valve_allows_as_before(tmp_path):
    proc, root = _run(tmp_path, budget=f"{OPENED} 2\n")
    _assert_todays_allow(proc, root)


def test_a_new_repoll_starts_a_new_budget(tmp_path):
    proc, root = _run(tmp_path, budget="2026-11-18T13:00:32 2\n")
    _assert_open_block(proc, root, 1)


def test_an_unreadable_budget_record_counts_as_spent(tmp_path):
    proc, root = _run(tmp_path, budget=f"{OPENED} x\n")
    _assert_todays_allow(proc, root)


def test_parked_at_stands_in_when_the_body_never_re_parked(tmp_path):
    proc, root = _run(tmp_path, stamps=_stamps(last=None))
    _assert_open_block(proc, root, 1)


# ── the seam: the stamps exactly as the producer renders them ───────────────

def test_an_open_repoll_rendered_by_the_producer_blocks(tmp_path):
    text = _producer_manifest(parked_at=PARKED, last_parked_at=PARKED, repoll_opened_at=OPENED)
    proc, root = _run(tmp_path, rendered=text)
    _assert_open_block(proc, root, 1)


def test_a_re_park_rendered_by_the_producer_closes_it(tmp_path):
    text = _producer_manifest(parked_at=PARKED, last_parked_at="2026-11-18T14:05:00",
                              repoll_opened_at=OPENED)
    proc, root = _run(tmp_path, rendered=text)
    _assert_todays_allow(proc, root)


# ── controls: today's ALLOW stands ──────────────────────────────────────────

def test_a_re_park_after_the_repoll_closes_it(tmp_path):
    proc, root = _run(tmp_path, stamps=_stamps(last="2026-11-18T14:05:00"))
    _assert_todays_allow(proc, root)


def test_a_re_park_in_the_same_second_closes_it(tmp_path):
    """Strictly later, as parked-body-gate.py reads it."""
    proc, root = _run(tmp_path, stamps=_stamps(last=OPENED))
    _assert_todays_allow(proc, root)


def test_a_park_with_no_repoll_stamp_is_allowed(tmp_path):
    proc, root = _run(tmp_path, stamps=_stamps(opened=None))
    _assert_todays_allow(proc, root)


@pytest.mark.parametrize("opened", ["2026-11-18 14:02:23", "soon", "", "2026-11-18T14:02"],
                         ids=["space", "word", "empty", "no-seconds"])
def test_a_malformed_repoll_stamp_is_allowed(tmp_path, opened):
    proc, root = _run(tmp_path, stamps=_stamps(opened=opened))
    _assert_todays_allow(proc, root)


def test_no_park_stamp_at_all_is_allowed(tmp_path):
    proc, root = _run(tmp_path, stamps=_stamps(last=None, parked=None))
    _assert_todays_allow(proc, root)


# ── mutation proofs: each line is what makes its case pass ──────────────────

def test_mutation_neutralizing_the_predicate_turns_the_open_case_red(tmp_path):
    proc, _root = _run(tmp_path, edit=_edit((PREDICATE, "false")))
    assert not _blocked(proc), (
        "the open re-poll was still BLOCKED with the predicate neutralized: something "
        f"else blocks it, so the positive test is not testing this branch.\n{proc.stdout}")


def test_mutation_dropping_the_budget_turns_the_spent_case_red(tmp_path):
    proc, _root = _run(tmp_path, budget=f"{OPENED} 2\n", edit=_edit((BUDGET, "true")))
    assert _blocked(proc), (
        "a spent budget still ALLOWed with the budget test removed: the spent-budget "
        f"control passes for another reason.\n{proc.stdout}")


def test_mutation_dropping_the_parked_at_fallback_turns_its_case_red(tmp_path):
    proc, _root = _run(tmp_path, stamps=_stamps(last=None), edit=_edit((FALLBACK, "")))
    assert not _blocked(proc), (
        "a Body with only parked_at was still BLOCKED without the fallback line: the "
        f"fallback case passes for another reason.\n{proc.stdout}")
