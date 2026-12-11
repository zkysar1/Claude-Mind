"""The start skill's RUNNING+autonomous branch must SAY that a second terminal joins a
live reducer as a Worker Body -- and no sentence in the file may end mid-clause.

Why this exists (2026-08-29, alpha, coach on zc-03): a size trim of start/SKILL.md
(g-115-7706, 89,106 -> 63,468 B) cut nine sentences mid-clause. The one that mattered
was line 245: "live reducer runner detected (scenario 1). This second" -- and then
nothing. What followed were the two ALTERNATIVE commands a human may type (take over /
observer window), so a model reading literally printed those options and ended the
turn. A 27B model refused the worker join 2 of 3 times on the same input; the one
success guessed the missing continuation. The intent (bare `/start <agent>` while a
reducer runs = join as worker, commits 14acd1663 / 548b65661) was never in the text.

The CROSS-box branch had the same cut (2026-09-23, alpha-next on zc-01): the acquire
step read "ACQUIRE_RC=4 otherwise ->" and then nothing, followed by the join message AND
the `--reducer-only` refusal with its options. A 35B met rc=4 on a bare `/start alpha`,
printed the refusal and ended the turn: 34 iterations, 76 minutes, no worker. The
verdict script that maps the rc (runner-claim-acquire-verdict.sh, 2026-09-10) existed
and had no call site.

Checks, all on the file as shipped:
  1. STRUCTURAL -- the `fresh` paragraph names the Worker Body and tells the reader to
     proceed to the activation sequence BEFORE the alternatives are listed; the
     cross-box acquire step acts on the verdict script's word, sends `join-as-worker`
     to the CW sequence, and keeps the refusal under `refuse`.
  2. FRAGMENTS -- no prose line ends in a dangling function word or arrow right before
     a blank line (outside fences, tables, headings). Measured across all 78 skills the same
     day: this heuristic hit exactly the nine trimmed fragments plus two legitimate
     lines in OTHER skills, so it is scoped to this file, where the ceiling pressure
     that produced the cuts is highest.
  3. JOIN -- the cross-box join runs start-join-worker.sh as ONE call with a 600000 ms
     timeout, and halts on its non-zero rc before the worker loop (g-375-223: a turn that
     ended between the old one-step-per-model-step CW-pre..CW2 left the session unheld).
     The script's own order -- init-mind.sh after the binding, halting when it fails
     (g-115-13654, 2026-10-29: a worker never runs /boot, so on a fresh box nothing pulled
     meta/ or world/'s marker and the first SELECT died on goal-selector's `meta tier NOT
     READY`) -- is pinned by test_start_join_worker.py.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[3] / ".claude" / "skills" / "start" / "SKILL.md"
WRITES = Path(__file__).resolve().parents[3] / "core" / "scripts" / "start-state-writes.sh"
sys.path.insert(0, str(SKILL.parents[3] / "core" / "scripts"))

import runner_claim_acquire as rca  # noqa: E402

_DANGLING = re.compile(
    r"[ (](the|of|is|a|an|and|or|to|for|with|second|live|either|write|mode|half|this|"
    r"that|in|on|at|by|from|which|when|before|after|not|be|has|have|are|was|→)$"
)


def _fresh_paragraph(text: str) -> str:
    start = text.index("**IF output is `fresh`**")
    end = text.index("**To take over the reducer role instead**", start)
    return text[start:end]


def test_fresh_branch_tells_the_second_terminal_to_join_as_a_worker() -> None:
    para = _fresh_paragraph(SKILL.read_text(encoding="utf-8"))
    assert "Worker Body" in para, "the join is not stated before the alternatives"
    assert "Proceed to the **Worker Body Activation" in para
    assert "do NOT print a refusal" in para
    assert "DO NOT auto-recover" in para


def _acquire_step(text: str) -> str:
    # : the acquire sequence moved from start/SKILL.md into
    # start-state-writes.sh (the skill's Step 2 is ONE call); the verdict
    # branches live in the script, the CW routing in the skill.
    script = WRITES.read_text(encoding="utf-8")
    start = script.index("_cw runner-claim.sh acquire")
    end = script.index("fail-open intermediates", start)
    return script[start:end]


def test_cross_box_acquire_joins_as_a_worker_and_refuses_only_under_reducer_only() -> None:
    step = _acquire_step(WRITES.read_text(encoding="utf-8"))
    assert "runner-claim-acquire-verdict.sh" in step, "the rc is read by hand again"
    # The words the script branches on are the ones the verdict script prints.
    for verdict in (rca.PROCEED, rca.HALT, rca.JOIN_AS_WORKER, rca.REFUSE):
        assert verdict in step, f"no branch for the verdict {verdict!r}"
    join = step.index(rca.JOIN_AS_WORKER)
    refuse = step.index(rca.REFUSE)
    assert join < refuse
    # The skill routes the join-as-worker exit to the CW sequence and keeps the
    # refusal under exit 11 (both live in the Step 2 exit-code table now).
    skill = SKILL.read_text(encoding="utf-8")
    assert "run CW-pre..CW3" in skill
    assert "10" in skill and "11" in skill


_JOIN = "bash core/scripts/start-join-worker.sh --agent <agent-name>"
_JOIN_TIMEOUT = "600000 ms timeout"
_JOIN_HALT = "HALT on non-zero `JOIN_RC`"


def _join_problems(text: str) -> list[str]:
    """What is wrong with the cross-box join step, or [] when it is right."""
    start = text.index("**CW-pre")
    join = text[start : text.index("**CW3**", start)]
    if _JOIN not in join:
        return ["no step before the worker loop runs start-join-worker.sh"]
    at = join.index(_JOIN)
    problems = []
    if _JOIN_TIMEOUT not in join[:at]:
        problems.append("the join call has no 600000 ms timeout (a 120 s default kills init-mind.sh)")
    if _JOIN_HALT not in join[at:]:
        problems.append("a failed join does not halt before the worker loop")
    return problems


def test_cross_box_join_runs_the_join_script_before_the_worker_loop() -> None:
    assert _join_problems(SKILL.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("cut", [_JOIN, _JOIN_TIMEOUT, _JOIN_HALT])
def test_join_check_fails_on_a_join_without_each_part(cut: str) -> None:
    text = SKILL.read_text(encoding="utf-8")
    without = text.replace(cut, "")
    assert without != text, "nothing was removed, so this control proves nothing"
    assert _join_problems(without), f"the check passes a join without {cut!r}"


def test_no_sentence_is_cut_mid_clause() -> None:
    lines = SKILL.read_text(encoding="utf-8").splitlines()
    in_fence = False
    prev = ""
    offenders: list[str] = []
    for n, line in enumerate(lines, start=1):
        if re.match(r"^ *```", line):
            in_fence = not in_fence
        if (
            not in_fence
            and prev
            and line == ""
            and not prev.startswith("#")
            and not re.match(r"^ *\|", prev)
            and _DANGLING.search(prev)
        ):
            offenders.append(f"{n - 1}: {prev.strip()}")
        prev = line
    assert not offenders, "sentence fragments before a blank line:\n" + "\n".join(offenders)
