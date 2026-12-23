"""create-aspiration Steps 3 and 4a orient on the tree without loading all of it.

Both steps used to `world-cat.sh knowledge/tree/_tree.yaml`: every node with its
counters plus the entity index, on a real tree well over a thousand nodes, to
answer "where are the gaps?" and "what is already known?". Phase B still reads
the whole file, because it scans the entity index for data sources.
Now Step 3 takes the per-L1 table (`tree-read.sh --stats --by-l1`) and the
nodes nearest the aspiration's direction (`tree-find-node.sh --top 5`), and
Step 4a the nearest nodes alone.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "create-aspiration" / "SKILL.md"
# its from-self phases load on demand (item 96)
FROM_SELF = ROOT / "core" / "config" / "create-aspiration-from-self-phases.md"
SCRIPTS = ROOT / "core" / "scripts"


def _section(start: str, end: str, path: Path = SKILL) -> str:
    text = path.read_text(encoding="utf-8")
    return text.split(start, 1)[1].split(end, 1)[0]


def test_step3_reads_l1_table_and_nearest_nodes():
    step = _section("**Research depth scales with scope.**", "### Step 3.5")
    assert "world-cat.sh knowledge/tree/_tree.yaml" not in step
    assert "tree-read.sh --stats --by-l1" in step
    assert re.search(r'tree-find-node\.sh --text "<[^>]+>" --top 5', step)


def test_step4a_reads_nearest_nodes_only():
    step = _section("### Step 4a: Domain Context Scan", "### Step 4a.5")
    assert "_tree.yaml" not in step
    assert re.search(r'tree-find-node\.sh --text "<aspiration title>" --top 5', step)


def test_phase_b_keeps_the_entity_index_read():
    # Phase B looks for data sources named in node summaries and the entity
    # index, which neither projection carries.
    phase = _section("Phase B — Data acquisition scan:", "Phase C", FROM_SELF)
    assert "world-cat.sh knowledge/tree/_tree.yaml" in phase


def _accepted(wrapper: str) -> str:
    text = (SCRIPTS / wrapper).read_text(encoding="utf-8")
    return re.search(r'_ACCEPTED_FLAGS="([^"]*)"', text).group(1)


def test_the_calls_use_flags_the_wrappers_accept():
    assert "--stats" in _accepted("tree-read.sh") and "--by-l1" in _accepted("tree-read.sh")
    find = _accepted("tree-find-node.sh")
    assert "--text" in find and "--top" in find


def test_wrappers_refuse_an_unknown_flag_before_any_daemon_call():
    # The shared strict-argv refusal runs before the daemon, so a misspelled
    # flag in either step fails loudly instead of returning a whole tree.
    for wrapper in ("tree-read.sh", "tree-find-node.sh"):
        p = subprocess.run([BASH, (SCRIPTS / wrapper).as_posix(), "--no-such-flag"],
                           capture_output=True, text=True, timeout=60, cwd=ROOT)
        assert p.returncode != 0
