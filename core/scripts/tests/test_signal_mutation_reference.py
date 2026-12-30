"""The Phase 4.1 Block A-D pseudocode lives in the rationale, and the reset check reads the writers.

LLM-reduction item 545 moved the loop digest's Phase 4.1 Block A-D reference
pseudocode (which asks the model for no action; the two bash writers apply it)
word for word to core/config/rationale/signal-mutation.md § Reference, dropped
the iteration-close digest's item 8 (a no-action pointer to its rationale), and
repointed the verify-learning row that guarded the blocked-sleep reset from the
digest text to the two writers' deep branches. These tests pin each home and
show the repointed row fails when either writer loses the reset.

Item 554 repointed the sibling row for the failure-counter reset the same way:
from the digest, whose one hit left is Phase 5.5's circuit-breaker reset, to
goal-failure-counter.py `record`, the reset's writer on a productive close.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
ROOT = SCRIPTS.parents[1]

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

DIGEST = ROOT / "core" / "config" / "aspirations-loop-digest.md"
RATIONALE = ROOT / "core" / "config" / "rationale" / "signal-mutation.md"
CLOSE_DIGEST = ROOT / "core" / "config" / "iteration-close-digest.md"
CLOSE_NOTES = ROOT / "core" / "config" / "rationale" / "iteration-close-digest-notes.md"
REGISTRY = ROOT / "core" / "config" / "verify-learning-checks.jsonl"
WRITERS = ("recurring-loop-state-mutate.py", "loop-state-bump-counters.py")
BLOCKS = ("# Block A —", "# Block B —", "# Block C —", "# Block D —")


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_phase_4_1_names_the_writers_and_the_reference_without_the_pseudocode():
    text = _read(DIGEST)
    phase = text[text.index("  Phase 4.1.  SIGNAL MUTATION"):text.index("  Phase 4.55.")]
    for writer in WRITERS:
        assert f"`{writer}`" in phase
    assert "rationale/signal-mutation.md § Reference" in phase
    assert "violate the LOOP_CONTINUE contract" in phase and "double-count." in phase
    for block in BLOCKS:
        assert block not in text


def test_the_reference_section_holds_all_four_blocks():
    text = _read(RATIONALE)
    ref = text[text.index("## Reference: Blocks A-D as the writers apply them"):
               text.index("## Why four separate blocks")]
    for block in BLOCKS:
        assert block in ref
    assert "session_signals.consecutive_blocked_sleeps = 0" in ref
    assert "IF outcome_class == deep: productive_goals_this_session += 1" in ref


def test_close_digest_drops_item_8_and_its_rationale_keeps_the_hook():
    assert "Outcome-observation hook" not in _read(CLOSE_DIGEST)
    notes = _read(CLOSE_NOTES)
    item8 = notes[notes.index("## Item 8"):]
    assert "outcome-metrics-collect.sh" in item8


def _reset_row_command() -> tuple[str, int]:
    rows = [json.loads(line) for line in _read(REGISTRY).splitlines() if line.strip()]
    hits = [r["raw"] for r in rows
            if r.get("k") == "bash_bare" and 'else:  # deep' in r["raw"]]
    assert len(hits) == 1, hits
    raw = hits[0].strip()
    cmd, expect = raw[len("Bash: "):].split(" → expect >= ")
    return cmd, int(expect)


def _count(cmd: str, cwd: Path) -> int:
    out = subprocess.run([BASH, "-c", cmd], cwd=cwd, capture_output=True, text=True, timeout=60)
    return int(out.stdout.strip() or "0")


def test_reset_row_passes_on_the_writers(tmp_path):
    cmd, expect = _reset_row_command()
    assert _count(cmd, ROOT) >= expect


def _planted_copy(tmp_path: Path, writer: str, old: str, new: str) -> Path:
    dst = tmp_path / writer.replace(".py", "") / "core" / "scripts"
    dst.mkdir(parents=True)
    for w in WRITERS:
        shutil.copy(SCRIPTS / w, dst / w)
    text = (dst / writer).read_text(encoding="utf-8")
    assert text.count(old) == 1
    (dst / writer).write_text(text.replace(old, new), encoding="utf-8")
    return dst.parents[1]


def test_reset_row_fails_when_either_writer_loses_the_deep_reset(tmp_path):
    cmd, expect = _reset_row_command()
    recurring = _planted_copy(tmp_path, WRITERS[0],
                              "\n                consecutive_blocked_sleeps = 0\n", "\n")
    bump = _planted_copy(tmp_path, WRITERS[1], "\n                    cbs = 0\n", "\n")
    assert _count(cmd, recurring) < expect
    assert _count(cmd, bump) < expect


COUNTER = "goal-failure-counter.py"
RECORD_RESET = ('    if outcome == "deep" and goal_id != last and count != 0:\n'
                '        signals["consecutive_goal_failures"] = 0\n'
                '        return True, "reset"\n')


def _counter_row_command() -> tuple[str, int]:
    rows = [json.loads(line) for line in _read(REGISTRY).splitlines() if line.strip()]
    hits = [r["raw"] for r in rows if r.get("k") == "bash_bare" and COUNTER in r["raw"]
            and "consecutive_goal_failures" in r["raw"]]
    assert len(hits) == 1, hits
    cmd, expect = hits[0].strip()[len("Bash: "):].split(" → expect >= ")
    return cmd, int(expect)


def test_counter_reset_row_reads_the_record_reset_not_the_digest(tmp_path):
    cmd, expect = _counter_row_command()
    assert "aspirations-loop-digest.md" not in cmd
    assert RECORD_RESET in _read(SCRIPTS / COUNTER)
    assert _count(cmd, ROOT) >= expect


def test_counter_reset_row_fails_when_record_loses_the_reset(tmp_path):
    cmd, expect = _counter_row_command()
    dst = tmp_path / "core" / "scripts"
    dst.mkdir(parents=True)
    text = _read(SCRIPTS / COUNTER)
    assert text.count(RECORD_RESET) == 1
    (dst / COUNTER).write_text(text.replace(RECORD_RESET, ""), encoding="utf-8")
    # Phase 5.5's `reset` subcommand still zeroes the counter; the row must not count it.
    assert 'signals["consecutive_goal_failures"] = 0' in _read(dst / COUNTER)
    assert _count(cmd, tmp_path) < expect
