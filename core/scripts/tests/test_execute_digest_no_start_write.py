"""The execute digest's Phase 4 makes no status write (LLM-reduction item 431).

core/config/execute-protocol-digest.md Phase 4 still told the model to run
`aspirations-update-goal.sh --source {source} <goal-id> status in-progress` on every
executed goal. g-374-495 folded that write into the claim: `aspirations-claim.sh
--start` flips a pending goal to in-progress in the claim's own store write, and
the loop digest, the execute skill and the worker loop all dropped the separate
write. The digest was missed, so every executed goal paid a second whole-store
rewrite and an echo of the full goal record, and on a cross-agent goal the write
would move a claim that must stay pending (rb-3673).

These tests pin the removal and its premise: both paths that load the digest claim
with --start before they load it, so the claim has already set the status.

Static reads of the repo only: no subprocess, no daemon, no agent state.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DIGEST = REPO / "core" / "config" / "execute-protocol-digest.md"
LOOP_DIGEST = REPO / "core" / "config" / "aspirations-loop-digest.md"
WORKER_LOOP = REPO / ".claude" / "skills" / "worker-loop" / "SKILL.md"
WORKER_EXECUTE = REPO / "core" / "scripts" / "worker_execute.py"


def _read(path):
    return path.read_text(encoding="utf-8")


def _phase4_section():
    text = _read(DIGEST)
    start = text.index("## Phase 4: Mark In-Progress")
    return text[start:text.index("\n## ", start + 1)]


def test_digest_holds_no_status_or_started_write():
    write = re.compile(r"aspirations-update-goal\.sh[^\n]*\b(status\s+in-progress|started)\b")
    hits = [line for line in _read(DIGEST).splitlines() if write.search(line)]
    assert hits == [], (
        "the execute digest writes status in-progress or started again; the claim's "
        f"--start owns both (g-374-495, g-115-10090): {hits}"
    )


def test_phase4_says_the_claim_owns_both_fields():
    section = _phase4_section()
    assert "--start" in section
    assert "`started`" in section and "Write neither." in section
    assert "rb-3673" in section  # a cross-agent claim stays pending


def test_loop_digest_claims_with_start_before_loading_the_digest():
    text = _read(LOOP_DIGEST)
    claim = text.index("aspirations-claim.sh --source {source} --start")
    load = text.index("load-execute-protocol.sh")
    assert claim < load, "the loop must claim with --start before it follows the execute digest"
    assert text.count("load-execute-protocol.sh") == 1


def test_worker_loop_claims_with_start_before_loading_the_digest():
    text = _read(WORKER_LOOP)
    claim = text.index("aspirations-claim.sh <goal-id> <agent> --source <source> --start")
    load = text.index("load-execute-protocol.sh")
    assert claim < load, "the worker must claim with --start before it follows the execute digest"
    # claim-top runs the claim for the worker; its argv carries --start too.
    assert 'args = [goal_id, agent, "--source", source, "--start"]' in _read(WORKER_EXECUTE)
