"""/start appends one execution-diary entry right after the RUNNING flip.

The loop-exhaustion fence's streak is "consecutive turn-ends for this SID
since the execution diary last advanced" (compute_streak anchors on the
diary's mtime). `/stop` then `/start` in ONE terminal keeps the Claude Code
SID, so a restart used to inherit the pre-stop streak: measured 2026-09-25, a
12:20Z restart of a stalled reducer was killed by the `stop` rung at turn-end
#13, most of them counted before the restart. One diary append at /start
resets the anchor.

These pins are source-shaped on purpose: the writes live in
`start-state-writes.sh`, which the model executes as ONE call from
start/SKILL.md Step 2, so the executable contract is (a) the append is there,
(b) it comes AFTER the RUNNING flip and its loud halt, (c) its entry_type is
one the diary accepts -- a renamed type would make the append fail silently at
every /start.
"""
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
WRITES = SCRIPTS / "start-state-writes.sh"
SKILL = ROOT / ".claude" / "skills" / "start" / "SKILL.md"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "execution_diary_startpin", str(SCRIPTS / "execution-diary.py")
)
diary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(diary)

APPEND_RE = re.compile(
    r"printf '%s' '(\{\"entry_type\":\"(?P<etype>[a-z_]+)\"[^\']*\})\' \\\n"
    r"\s*\| _cw execution-diary\.sh append"
)


def _lines():
    return WRITES.read_text(encoding="utf-8").splitlines()


def _append_hits():
    """Matches run against the WHOLE script text (the printf and the pipe are
    two lines); the hit index is the printf line's ordinal."""
    text = WRITES.read_text(encoding="utf-8")
    hits = []
    for m in APPEND_RE.finditer(text):
        line_idx = text.count("\n", 0, m.start())
        hits.append((line_idx, m))
    return hits


def test_start_appends_exactly_one_diary_baseline():
    hits = _append_hits()
    assert len(hits) == 1, (
        f"expected exactly one execution-diary append in start-state-writes.sh, "
        f"found {[i for i, _ in hits]}")


def test_append_follows_the_running_flip_and_its_halt():
    lines = _lines()
    flip = [i for i, ln in enumerate(lines)
            if '_cw session-state-set.sh RUNNING' in ln]
    assert len(flip) == 1, f"expected one RUNNING flip call, found {flip}"
    fail = [i for i, ln in enumerate(lines)
            if "_fail 6 \"agent-state\"" in ln and i > flip[0]]
    assert fail, "the RUNNING flip lost its loud-failure _fail 6 block"
    (append_idx, _), = _append_hits()
    assert append_idx > fail[0] > flip[0], (
        "the diary append must come AFTER the flip's fail block so a failed "
        f"flip appends nothing (flip={flip[0]}, fail={fail[0]}, append={append_idx})")


def test_append_entry_type_is_one_the_diary_accepts():
    (_, m), = _append_hits()
    etype = m.group("etype")
    assert etype in diary.VALID_ENTRY_TYPES, (
        f"start-state-writes.sh appends entry_type {etype!r}, which "
        f"execution-diary.py refuses (valid: {sorted(diary.VALID_ENTRY_TYPES)}) "
        "-- the baseline would fail at every /start")


def test_append_is_non_fatal():
    """The fence HOLDS on an unreadable diary, so the append must never halt /start."""
    text = WRITES.read_text(encoding="utf-8")
    (idx, _), = _append_hits()
    lines = _lines()
    # the append's fail-open lives on the line after the pipe
    window = "\n".join(lines[idx: idx + 3])
    assert "|| echo" in window, "the diary baseline append must be non-fatal"


def test_skill_step2_calls_the_writes_script_once():
    """The skill hands the whole sequence to ONE script call; the writes are not
    re-spread across Bash steps again (g-374-2960)."""
    body = SKILL.read_text(encoding="utf-8")
    calls = [ln for ln in body.splitlines()
             if "start-state-writes.sh --agent" in ln]
    assert len(calls) == 1, (
        f"expected exactly one start-state-writes.sh call in start/SKILL.md, "
        f"found {len(calls)}")
    assert "start-state-writes.sh" in calls[0]
