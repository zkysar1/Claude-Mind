"""Tests for hand-command-audit.py ().

Layer-C detective for the fourth capability-routing lane: command blocks handed
to the user in chat prose. The predicate's whole value is its SPECIFICITY —
agents post fenced command blocks constantly as evidence and illustration, so a
detective that flags every fence is one nobody reads. These pin the three
exclusions as hard as the one inclusion.

Pattern: importlib + sys.path (the script name has hyphens), per
test_goal_pickup_coordination_check.py.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "hand-command-audit.py"


def _load():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("hand_command_audit", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load()


# ── the one inclusion ────────────────────────────────────────────────────────

def test_flags_command_handed_to_user():
    text = ("The anchor file is missing. You can run this on that machine:\n\n"
            "```bash\nssh operator.example.com 'cat > /opt/app/anchor.json'\n```\n")
    hits = M.find_handoffs(text)
    assert len(hits) == 1
    assert "ssh operator.example.com" in hits[0]["command"]
    assert hits[0]["cue"].lower().startswith("you can run")


def test_flags_unlabeled_fence_when_body_is_shellish():
    # An unlabeled fence still counts when the body looks like a command —
    # authors routinely omit the language tag.
    text = "Please run the following:\n\n```\nsudo systemctl restart app\n```"
    assert len(M.find_handoffs(text)) == 1


# ── the three exclusions, which are what make it readable ────────────────────

def test_ignores_evidence_block_the_agent_ran_itself():
    """'Here is what I ran' is not routing. This is the common case by far."""
    text = ("I verified the deploy:\n\n```bash\naws lambda get-function "
            "--function-name Foo\n```\nIt returned success.")
    assert M.find_handoffs(text) == []


def test_ignores_command_the_user_explicitly_asked_for():
    """Answering a direct request is not routing work away."""
    text = ("You asked what command would I run to check it. Here is the "
            "command:\n\n```bash\ngit status\n```")
    assert M.find_handoffs(text) == []


def test_ignores_sanctioned_bang_prefix_form():
    """`! <cmd>` runs IN-session and lands output in the conversation — it is
    the sanctioned form for genuinely interactive things, not a handoff."""
    text = "Please run this in the session:\n\n```bash\n! gcloud auth login\n```"
    assert M.find_handoffs(text) == []


def test_ignores_fence_with_no_handoff_cue_nearby():
    text = "The config looks like this:\n\n```bash\nexport FOO=bar\n```"
    assert M.find_handoffs(text) == []


def test_ignores_non_shell_fence():
    text = "You can run it like this:\n\n```json\n{\"a\": 1}\n```"
    assert M.find_handoffs(text) == []


# ── the zero must be interpretable ───────────────────────────────────────────

def test_zero_carries_its_denominator(tmp_path):
    """A 0 with no denominator is indistinguishable from a scan that read
    nothing. The report must say how many blocks it actually looked at."""
    import subprocess
    rows = [{"type": "assistant", "timestamp": "2026-08-08T02:00:00",
             "message": {"content": [{"type": "text",
                                      "text": "I checked it and it was fine."}]}}]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), "--transcript", str(p), "--json"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["handoffs_found"] == 0
    assert out["assistant_text_blocks_scanned"] == 1
    assert out["interpretable"] is True


def test_empty_scan_is_not_interpretable(tmp_path):
    """No assistant blocks read => interpretable False, so a vacuous zero can
    never be mistaken for a clean audit."""
    import subprocess
    p = tmp_path / "empty.jsonl"
    p.write_text("", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), "--transcript", str(p), "--json"],
                       capture_output=True, text=True, timeout=120)
    out = json.loads(r.stdout)
    assert out["handoffs_found"] == 0
    assert out["interpretable"] is False


def test_tool_calls_are_not_assistant_text(tmp_path):
    """The lane is PROSE. A tool_use block is already covered by the three
    gated surfaces and must not be double-counted here."""
    import subprocess
    rows = [{"type": "assistant", "timestamp": "2026-08-08T02:00:00",
             "message": {"content": [{"type": "tool_use", "name": "Bash",
                                      "input": {"command": "sudo rm -rf /tmp/x"}}]}}]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), "--transcript", str(p), "--json"],
                       capture_output=True, text=True, timeout=120)
    out = json.loads(r.stdout)
    assert out["assistant_text_blocks_scanned"] == 0
    assert out["handoffs_found"] == 0

# ── : the byte prefilter and the saved offsets ────────────────────

def _handed_row(cmd="sudo systemctl restart foo"):
    return {"type": "assistant", "timestamp": "2026-12-09T02:00:00",
            "message": {"content": [{"type": "text",
                                     "text": "You'll need to run this on your machine:\n```bash\n" + cmd + "\n```"}]}}


def _run_dir(tmp_path, state, *extra):
    import subprocess
    r = subprocess.run([sys.executable, str(SCRIPT), "--project-dir", str(tmp_path / "proj"),
                        "--state-file", str(state), "--json", *extra],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _lines(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def test_incremental_run_finds_a_handed_block_then_reads_only_new_bytes(tmp_path):
    (tmp_path / "proj").mkdir()
    t = tmp_path / "proj" / "s.jsonl"
    t.write_text(_lines(_handed_row()), encoding="utf-8")
    state = tmp_path / "state.json"
    first = _run_dir(tmp_path, state)
    assert first["handoffs_found"] == 1  # positive control: the handed block is still found
    second = _run_dir(tmp_path, state)
    assert second["handoffs_found"] == 0 and second["bytes_scanned"] == 0
    assert second["interpretable"] is True  # a zero that names what it did not read
    with t.open("a", encoding="utf-8") as f:
        f.write(_lines(_handed_row("sudo reboot")))
    third = _run_dir(tmp_path, state)
    assert third["handoffs_found"] == 1 and third["bytes_scanned"] > 0


def test_a_block_straddling_the_saved_offset_is_reported_exactly_once(tmp_path):
    (tmp_path / "proj").mkdir()
    t = tmp_path / "proj" / "s.jsonl"
    full = _lines(_handed_row("sudo rm -rf /var/x"))
    cut = len(full) // 2
    t.write_text(full[:cut], encoding="utf-8")  # a half-written final line
    state = tmp_path / "state.json"
    a = _run_dir(tmp_path, state)
    assert a["handoffs_found"] == 0  # not decoded, not counted, not lost
    with t.open("a", encoding="utf-8") as f:
        f.write(full[cut:])
    b = _run_dir(tmp_path, state)
    assert b["handoffs_found"] == 1  # found whole, once
    assert _run_dir(tmp_path, state)["handoffs_found"] == 0  # never twice


def test_a_shrunk_transcript_is_read_again_from_the_start(tmp_path):
    (tmp_path / "proj").mkdir()
    t = tmp_path / "proj" / "s.jsonl"
    t.write_text(_lines(_handed_row(), _handed_row("sudo reboot")), encoding="utf-8")
    state = tmp_path / "state.json"
    assert _run_dir(tmp_path, state)["handoffs_found"] == 2
    t.write_text(_lines(_handed_row("sudo halt")), encoding="utf-8")  # shorter than the saved offset
    assert _run_dir(tmp_path, state)["handoffs_found"] == 1


def test_full_ignores_and_leaves_the_saved_offsets(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "s.jsonl").write_text(_lines(_handed_row()), encoding="utf-8")
    state = tmp_path / "state.json"
    assert _run_dir(tmp_path, state, "--full")["handoffs_found"] == 1
    assert not state.exists()
    assert _run_dir(tmp_path, state, "--full")["handoffs_found"] == 1


def test_prefilter_skips_lines_that_cannot_be_assistant_records(tmp_path):
    mod = _load()
    p = tmp_path / "t.jsonl"
    p.write_text(_lines({"type": "user", "message": {"content": "hi"}}, _handed_row()), encoding="utf-8")
    blocks, end = mod.scan_assistant_text(p, 0)
    assert len(blocks) == 1 and end == p.stat().st_size

