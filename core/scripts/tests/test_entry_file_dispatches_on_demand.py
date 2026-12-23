"""test_entry_file_dispatches_on_demand.py — LLM-reduction item 463.

aspirations/SKILL.md carried the bodies of Phase -0.5a (background agent result
collection) and Phase -0.5c (compact checkpoint processing) on every loop
iteration, though the entry battery (Phase -0.5a0) already checks both files and
prints a `pending_agents` or `compact_checkpoint` line only when one exists. The
bodies moved word for word to
core/config/orchestrator-branches/entry-file-dispatches.md; the skill keeps a
pointer that names both phases in their old order, says when to read the file,
and quotes the two commands so a failed Read still leaves the fallback runnable.
The battery's two dispatch strings now name the file and section.

These tests pin that split: the pointer (both phase names in order, the file,
the trigger, the two commands, the precision_manifest token vlc's >= 3 SKILL
count needs); the file (both bodies, its trigger, its caller); the skill no
longer holding the bodies; both battery rows naming the file and still printed
when their file exists; the file fitting its hot-path set's new-file cap.
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "aspirations" / "SKILL.md"
BRANCH_REL = "core/config/orchestrator-branches/entry-file-dispatches.md"
BRANCH = REPO / BRANCH_REL
SCRIPTS = REPO / "core" / "scripts"
BATTERY = SCRIPTS / "orchestrator-entry-battery.py"

# Body lines that moved word for word from the skill to the branch file.
MOVED = (
    "# Phase -0.5a: Background Agent Result Collection",
    "IF agents/<agent>/session/pending-agents.yaml EXISTS:  # battery: pending_agents line",
    "# list --json prunes stale agents (past timeout_minutes) before returning.",
    "FOR EACH non-stale agent: collect results, deregister. IF none pending: clear.",
    "# Phase -0.5c: Compact Checkpoint Processing",
    "# Full protocol: core/config/conventions/compact-recovery.md",
    "IF agents/<agent>/session/compact-checkpoint.yaml EXISTS:  # battery: compact_checkpoint line",
    "# Step 1: Restore ALL WM slots from checkpoint",
    "# Step 2: Process encoding queue (precision-first — queue items contain precision_manifests)",
    "# Step 3: One-shot consumption — the script deletes the checkpoint on clean paths",
)


def _pointer(body):
    start = body.index("# Phase -0.5a (pending-agents.yaml) and Phase -0.5c")
    end = body.index("# Phase -0.5c.1: Stranded-Claim Sweep", start)
    return body[start:end]


def test_skill_points_at_branch_file_between_the_battery_and_the_sweep():
    body = SKILL.read_text(encoding="utf-8")
    pointer = _pointer(body)
    flat = " ".join(line.lstrip("# ").strip() for line in pointer.splitlines())
    # Checklist ARa3 14: Phase -0.5a between Phase -0.5 and Phase -0.5c.
    assert body.index("# Phase -0.5: Session Marker") < body.index(pointer)
    assert flat.index("Phase -0.5a") < flat.index("Phase -0.5c")
    assert body.index("# Phase -0.5a0: Orchestrator Entry Battery") < body.index(pointer)
    assert BRANCH_REL in flat
    assert "pending_agents / compact_checkpoint line" in flat
    assert "the battery errored and that file exists" in flat
    # The fallback stays runnable without the file.
    assert "`pending-agents.sh list --json`" in flat
    assert "`compact-restore-slots.sh`" in flat
    assert "budget: min(5, queue_length)" in flat
    # vlc 4288 counts SKILL files naming precision_manifest (>= 3).
    assert "precision_manifest" in flat


def test_branch_file_holds_both_bodies():
    text = BRANCH.read_text(encoding="utf-8")
    for literal in MOVED + (
        "Bash: `pending-agents.sh list --json`",
        "Bash: `compact-restore-slots.sh`",
        "Process encoding queue (budget: min(5, queue_length)).",
        "## Phase -0.5a",
        "## Phase -0.5c",
    ):
        assert literal in text, literal
    assert text.index("## Phase -0.5a") < text.index("## Phase -0.5c")
    assert ".claude/skills/aspirations/SKILL.md" in text  # names its caller
    assert "`pending_agents` or `compact_checkpoint` line" in text  # when to read it
    # The duplicate short Step 3 was dropped, not moved.
    assert "handled by the script (g-115-962)" not in text


def test_skill_no_longer_carries_the_bodies():
    body = SKILL.read_text(encoding="utf-8")
    for literal in MOVED + ("handled by the script (g-115-962)",):
        assert literal not in body, literal


def _battery():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("oeb_item463", BATTERY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_battery_rows_name_the_branch_file():
    rows = {r["name"]: r for r in _battery().ENTRY_CHECKS}
    for name, phase in (("pending_agents", "-0.5a"), ("compact_checkpoint", "-0.5c")):
        row = rows[name]
        assert row["kind"] == "file"
        assert row["phase"] == phase
        assert row["skill_section"].startswith(f"{BRANCH_REL} § Phase {phase} "), row["skill_section"]
        assert "aspirations/SKILL.md" not in row["skill_section"]
    assert rows["pending_agents"]["rel"] == "pending-agents.yaml"
    assert rows["compact_checkpoint"]["rel"] == "compact-checkpoint.yaml"
    assert "pending-agents.sh list --json" in rows["pending_agents"]["skill_section"]
    assert "compact-restore-slots.sh" in rows["compact_checkpoint"]["skill_section"]


def test_battery_prints_the_new_dispatch_when_the_file_exists(tmp_path, monkeypatch, capsys):
    oeb = _battery()
    import _paths
    import body_manners

    state = tmp_path / "agents" / "testagent" / "session"
    state.mkdir(parents=True)
    markers = {}
    for tier in ("world", "agent", "meta"):
        d = tmp_path / "markers" / tier
        d.mkdir(parents=True)
        (d / ".initialized").touch()
        markers[tier] = d / ".initialized"
    monkeypatch.setattr(oeb, "_init_marker_paths", lambda agent: dict(markers))
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: state)
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    (state / "pending-agents.yaml").write_text("agents: []\n", encoding="utf-8")
    (state / "compact-checkpoint.yaml").write_text("slots: {}\n", encoding="utf-8")
    wm = tmp_path / "wm.yaml"
    wm.write_text("slots: {}\n", encoding="utf-8")

    assert oeb.run("testagent", str(wm), False) == 0
    out = capsys.readouterr().out
    lines = [l for l in out.splitlines() if l.startswith("▸ ENTRY:")]
    assert [l.split()[2] for l in lines] == ["pending_agents", "compact_checkpoint"], out
    assert f"→ dispatch: {BRANCH_REL} § Phase -0.5a " in lines[0]
    assert f"→ dispatch: {BRANCH_REL} § Phase -0.5c " in lines[1]


def test_branch_file_fits_its_new_file_cap():
    assert len(BRANCH.read_bytes()) <= 8192
