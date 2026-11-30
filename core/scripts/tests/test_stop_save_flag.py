"""Pins for `/stop <agent> --save`: a chat (assistant) session saves what it learned before it stops ().

A host that serves a Mind ends a chat run by queuing `/stop <agent>`; the stop skill's IDLE branch then set the
mode, closed the telemetry record and removed the binding, and nothing wrote what the session had researched.
These tests read the two skill files and fail on the text before the fix:

- Step 0.5 turns `--save` into `save_first`;
- the IDLE branch, gated on `save_first`, writes the journal row (journal-append.sh) and then runs
  `encode-session --quick --at-stop`, both before its `session-mode-set.sh` step;
- encode-session counts research as encodable, and under `--at-stop` creates the node it would only have
  proposed (tree-add-child-node.sh), because no one reads a proposal after the session's last turn.

The independent review of that first version added the rest. The pass runs inside the host's stop reserve, so
At-Stop Mode runs Lanes 1.1 and 1.5 and Final.5 step 3 only: no guardrail or reasoning-bank entry made from a
member's words, at most two nodes, and no commit or push. The stop skill continues past the skill's return.

The second review, of that cut, added the rest again: the two-topic cap covers Lane 1.0 and edited nodes as well
as created ones, the Freshness Sweep is skipped, Lane 1.5's relay branch files no goal, Final.5 steps 1-2 run
only where the workspace has a git remote and step 3 runs once, and the journal summary reaches the writer
through a quoted heredoc and `read -r`: one test runs that block from the skill text against hostile text.
The third review added a multi-line case (a second line is dropped and never runs) and the at-stop exception at
step 3's own repair loop.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

REPO = Path(__file__).resolve().parents[3]
STOP = REPO / ".claude" / "skills" / "stop" / "SKILL.md"
ENCODE = REPO / ".claude" / "skills" / "encode-session" / "SKILL.md"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, start_heading: str, end_heading: str) -> str:
    start = text.index(start_heading)
    end = text.index(end_heading, start + len(start_heading))
    return text[start:end]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _idle() -> str:
    return _section(_text(STOP), "### IDLE (assistant or reader mode)", "### UNINITIALIZED")


def _journal_block(idle: str) -> str:
    start = idle.index("IFS= read -r JS <<'SAVED_AT_STOP'")
    end = idle.index("|| true", start) + len("|| true")
    return idle[start:end]


def _run_journal_block(summary: str) -> subprocess.CompletedProcess:
    # Runs the block exactly as the skill prints it, with the summary in place of its placeholder and the writer
    # stubbed to print the --summary it receives.
    block = _journal_block(_idle())
    placeholder = re.search(r"chat session saved at its stop: <[^>\n]*>", block).group(0)
    script = block.replace(placeholder, summary).replace("bash core/scripts/journal-append.sh", "journal_stub")
    stub = 'journal_stub() { while [ $# -gt 0 ]; do [ "$1" = --summary ] && printf %s "$2"; shift; done; }\n'
    return subprocess.run([BASH, "-c", stub + script], capture_output=True, text=True, timeout=30)


def test_step_0_5_turns_the_save_flag_into_save_first():
    step = _section(_text(STOP), "**Step 0.5: Parse arguments**", "**Step 0.6:")
    assert "`--save`" in step
    assert "save_first = true" in step


def test_the_idle_branch_saves_before_its_mode_change_and_only_on_the_flag():
    idle = _section(_text(STOP), "### IDLE (assistant or reader mode)", "### UNINITIALIZED")
    save_at = idle.index("save_first")
    journal_at = idle.index("journal-append.sh")
    encode_at = idle.index("`encode-session` with args `--quick --at-stop`")
    mode_set_at = idle.index("session-mode-set.sh")
    # The gate comes first, the one-call journal row before the encode pass, and both before the mode change
    # (encode-session refuses reader mode).
    assert save_at < journal_at < encode_at < mode_set_at
    # The step only runs for an assistant session: a reader session writes nothing. The whole conjunction is
    # pinned, so dropping the mode clause fails even while the word "assistant" stays elsewhere on the line.
    assert "IF `save_first` AND the step-1 mode is `assistant`" in idle


def test_the_journal_row_is_written_by_the_one_call_writer_and_never_blocks_the_stop():
    idle = _section(_text(STOP), "### IDLE (assistant or reader mode)", "### UNINITIALIZED")
    call = next(line for line in idle.splitlines() if "journal-append.sh" in line)
    assert "--outcome-class routine" in call
    assert call.rstrip().endswith("|| true")


def test_encode_session_names_the_at_stop_mode():
    text = _text(ENCODE)
    subcommands = _section(text, "## Sub-commands", "## Relay Mode")
    assert "--quick --at-stop" in subcommands


def test_research_is_not_pure_q_and_a():
    triage = _section(_text(ENCODE), "5. Triage:", "## Lane 1:")
    head = triage.split("Print:", 1)[0]
    assert "no research" in head
    assert re.search(r"web search or fetch", head)


def test_at_stop_creates_the_node_it_would_propose():
    lane = _section(_text(ENCODE), "### 1.1 Knowledge Tree", "### 1.2 Reasoning Bank")
    propose_at = lane.index("PROPOSE creating it")
    create_at = lane.index("WITH --at-stop, CREATE it instead")
    assert propose_at < create_at
    assert "tree-add-child-node.sh --parent" in lane[create_at:]


def test_at_stop_keeps_the_research_as_an_experience_row():
    lane = _section(_text(ENCODE), "### 1.5 Experience Archive", "### 1.6 Knowledge-Debt Sweep")
    condition = lane.split("experience_id =", 1)[0]
    assert "WITH --at-stop" in condition
    #  O2 (2026-11-29): a session writes what its member asks it to keep when it is asked, so at the
    # stop Lane 1.1 finds that research covered and writes nothing; the row must not hang on Lane 1.1.
    assert "or the session wrote them earlier" in _flat(condition)


def test_the_at_stop_head_carries_lane_1_5_before_the_replay_cut():
    # A compaction replays only the first ~20 KB of an invoked skill (measured cuts 18,767 to 21,295 bytes,
    # tree node skill-replay-head-cut-after-compaction), Lane 1.5 starts past that, and the  O2 stop
    # turn compacted mid-save. So the At-Stop Mode section, inside the lowest cut, says what Lane 1.5 keeps and
    # tells a compacted session to read it again.
    text = _text(ENCODE)
    mode = _flat(_section(text, "## At-Stop Mode", "## Phase 0"))
    assert "or the session wrote them earlier" in mode
    assert "Read § 1.5 of this file before Phase Final" in mode
    assert len(text[: text.index("## Phase 0")].encode("utf-8")) < 18_767


def test_the_stop_continues_after_the_encode_pass_returns():
    idle = _section(_text(STOP), "### IDLE (assistant or reader mode)", "### UNINITIALIZED")
    encode_at = idle.index("`encode-session` with args `--quick --at-stop`")
    continue_at = idle.index("continue with step 2: the stop is not finished")
    # The instruction sits with the call, before step 2 itself, or a model that reads the skill's own summary as
    # the turn's end skips the telemetry close and the binding removal.
    assert encode_at < continue_at < idle.index("session-mode-set.sh")


def test_the_journal_summary_reaches_the_writer_through_a_quoted_heredoc():
    idle = _idle()
    block = _journal_block(idle)
    lines = block.splitlines()
    # The delimiter is quoted (nothing in the body expands) and closes alone at column 0, or the heredoc never
    # closes; the writer takes the variable, never the chat text inline.
    assert lines[0] == "IFS= read -r JS <<'SAVED_AT_STOP'"
    assert "SAVED_AT_STOP" in lines
    assert lines[-1].startswith("bash core/scripts/journal-append.sh ")
    assert lines[-1].endswith('--summary "$JS" || true')
    assert "--summary '" not in idle


def test_the_journal_block_passes_hostile_text_through_unparsed(tmp_path):
    # The summary must arrive byte for byte, and nothing in it may run (the first cut's single quotes ran a $(...)
    # between two apostrophes).
    marker = tmp_path / "ran"
    hostile = (f"chat session saved at its stop: it's \"done\", don't $(touch {marker}) `touch {marker}` "
               f"; touch {marker} ) $HOME back\\slash")
    out = _run_journal_block(hostile)
    assert out.returncode == 0, out.stderr
    assert out.stdout == hostile
    assert not marker.exists()


def test_a_second_summary_line_is_dropped_and_never_runs(tmp_path):
    # Only the first line reaches the writer and no later line runs. Only a line that is exactly the delimiter
    # would end the heredoc early, which is why the skill says never a newline.
    marker = tmp_path / "ran"
    first = "chat session saved at its stop: first line"
    out = _run_journal_block(f"{first}\ntouch {marker}\n$(touch {marker})")
    assert out.returncode == 0, out.stderr
    assert out.stdout == first
    assert not marker.exists()
    assert "never a newline" in _flat(_idle())


def test_at_stop_mode_runs_only_the_save_lanes():
    mode = _section(_text(ENCODE), "## At-Stop Mode", "## Phase 0")
    runs = _flat(_section(mode, "- **Runs:**", "- **Skips:**"))
    for part in ("Phase 0", "Phase 1", "Lanes 1.0 and 1.1 for at most two topics", "Lane 1.5",
                 "Phase Final's read-back", "Final.5 steps 1-2 only where `git remote get-url origin` succeeds",
                 "Final.5 step 3 once, with no repair"):
        assert part in runs, part
    for skipped in ("1.2", "1.3", "1.4", "1.6", "Lane 2", "Freshness"):
        assert skipped not in runs, skipped
    skips = _flat(mode.split("- **Skips:**", 1)[1])
    for part in ("the Freshness Sweep", "1.2-1.4", "1.6", "Lanes 2-7", "Lane 1.5's relay goal"):
        assert part in skips, part
    assert "never a guardrail, a reasoning-bank entry or a goal" in skips


def test_each_skipped_lane_says_so_where_it_starts():
    # The mode is stated once, and each lane it skips repeats it in its heading (guard-387), so a model that
    # reads lane by lane meets the skip at the lane.
    text = _text(ENCODE)
    for heading in ("### 1.2 Reasoning Bank", "### 1.3 Guardrails", "### 1.4 Pattern Signatures",
                    "### 1.6 Knowledge-Debt Sweep", "## Lane 2: Out-of-Cycle Work", "## Lane 3: Unblock Re-probe"):
        line = next(line for line in text.splitlines() if line.startswith(heading))
        assert "skipped --at-stop" in line, line
    assert any(line.startswith("THEN (skipped --at-stop) — Tree Freshness Sweep") for line in text.splitlines())
    final5 = _flat(_section(text, "### Phase Final.5", "```"))
    assert ("With --at-stop, run steps 1-2 only where `git remote get-url origin` succeeds, and step 3 once, "
            "with no repair") in final5
    # The repair loop inside step 3's own comment carries the same exception, for a model that reads the block alone.
    step3 = _flat(re.sub(r"(?m)^#", "", _section(text, "# 3. OWN-CLOUD ONLY", "rc=2 (blind)")))
    assert "re-run until OK, and say so in the summary (--at-stop: no repair, name it)" in step3


def test_at_stop_caps_lanes_1_0_and_1_1_at_two_topics():
    # The cap sits on each lane's loop, so it binds an edited node as well as a created one.
    text = _text(ENCODE)
    retrieval = _flat(_section(text, "### 1.0 Pre-Encoding Retrieval", "Bash: retrieve.sh"))
    assert "WITH --at-stop, only the at most two topics Lane 1.1 will write" in retrieval
    lane = _section(text, "### 1.1 Knowledge Tree", "### 1.2 Reasoning Bank")
    loop = _flat(lane[:lane.index("IF a node exists")])
    assert "WITH --at-stop, at most two, the most used first: one node each, edited or created" in loop


def test_at_stop_files_no_relay_goal_from_chat_text():
    lane = _section(_text(ENCODE), "### 1.5 Experience Archive", "### 1.6 Knowledge-Debt Sweep")
    branch = _flat(lane[lane.index("NO_CLAIM BRANCH"):lane.index("1. ON THE HOLDER")])
    assert "WITH --at-stop: print NOT ENCODED experience:<experience_id> (no_claim at stop)" in branch
    assert "keep the .md and file nothing" in branch
