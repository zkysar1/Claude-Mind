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
At-Stop Mode ran Lanes 1.1 and 1.5 (1.5 moved to the stop skill, below) and Final.5 step 3 only: no guardrail or
reasoning-bank entry made from a member's words, at most two nodes, and no commit or push. The stop skill continues
past the skill's return.

The second review, of that cut, added the rest again: the two-topic cap covers Lane 1.0 and edited nodes as well
as created ones, the Freshness Sweep is skipped, Lane 1.5's relay branch files no goal, Final.5 steps 1-2 run
only where the workspace has a git remote and step 3 runs once, and the journal summary reaches the writer
through a quoted heredoc and `read -r`: one test runs that block from the skill text against hostile text.
The third review added a multi-line case (a second line is dropped and never runs) and the at-stop exception at
step 3's own repair loop.

The second hosted run (2026-11-30) wrote no experience row: the turn compacted 11 s after encode-session loaded,
and the compacted turn carried none of the skill's text, so Lane 1.5 never ran. The row moved to the stop skill.
Its step 1.5 b writes it in one bash call after the journal row and before any skill loads, and At-Stop Mode no
longer runs Lane 1.5. Three tests run that block from the skill text, with the writer stubbed, and check the row
with the real writer's validation.

On 2026-12-26 a stop on a box without the agent's runner claim showed what the block still missed: the add is
refused there, only the .md travels, and it had no front matter to make a row from. It now writes `type` and
`category`, and one test takes a refused note through the claim holder's own registration.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

REPO = Path(__file__).resolve().parents[3]
STOP = REPO / ".claude" / "skills" / "stop" / "SKILL.md"
ENCODE = REPO / ".claude" / "skills" / "encode-session" / "SKILL.md"
ENCODE_MAINTENANCE = REPO / "core" / "config" / "encode-session-lanes" / "maintenance.md"

sys.path.insert(0, str(REPO / "core" / "scripts"))
import experience  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "experience_reconcile", REPO / "core" / "scripts" / "experience-reconcile.py")
reconcile = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reconcile)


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


def _experience_lines() -> list[str]:
    # Step b's code block, fence to fence, so a change to any line inside it still reaches the tests below.
    idle = _idle()
    start = idle.index("```\n", idle.index("b. The experience row")) + len("```\n")
    return idle[start:idle.index("```", start)].splitlines()


def _body_at(lines: list[str], var: str) -> int:
    # Index of the heredoc body line that `read` puts into `var`.
    return next(i for i, line in enumerate(lines) if re.search(rf"\bread\b.*\b{var}\b", line)) + 1


def _record(**extra) -> str:
    # What a model writes into the XJ heredoc; the block puts the stamped id where it reads @ID@.
    rec = {"id": "@ID@", "type": "chat_session", "category": "research",
           "content_path": "agents/tagent/experience/@ID@.md", "summary": "looked one fact up on the web",
           "tree_nodes_related": ["forest-facts"], "tags": ["chat-derived", "at-stop"]}
    rec.update(extra)
    return json.dumps(rec)


# Stands in for experience-add.sh: like the writer, it refuses a record whose content_path is not on disk or whose
# id is already in the store, and otherwise appends the record it read.
_STUB = r'''experience_stub() {
  IFS= read -r rec
  local re_id='"id": "([^"]+)"' re_path='"content_path": "([^"]+)"'
  [[ $rec =~ $re_id ]] || { echo validation_failed; return 1; }
  local id=${BASH_REMATCH[1]}
  { [[ $rec =~ $re_path ]] && [ -f "${BASH_REMATCH[1]}" ]; } || { echo validation_failed; return 1; }
  if [ -f agents/tagent/experience.jsonl ] && grep -qF "\"id\": \"$id\"" agents/tagent/experience.jsonl; then
    echo duplicate_id; return 1
  fi
  printf '%s\n' "$rec" >> agents/tagent/experience.jsonl
}
'''

# The writer on a box that does not hold the agent's runner claim: it stores nothing.
_REFUSING_STUB = "experience_stub() { cat > /dev/null; echo no_claim; return 1; }\n"

# What step b puts above the note: the two fields a row is made from when only the file reaches the claim holder.
_FRONT_MATTER = "---\ntype: chat_session\ncategory: research\n---\n"


def _run_experience_block(cwd: Path, note: str, record: str, stub: str = _STUB) -> subprocess.CompletedProcess:
    # Runs step b's block exactly as the skill prints it, in the given directory: the two heredoc bodies hold the
    # given note and record, the placeholders name a test agent, slug and category, and the writer is a stub.
    lines = _experience_lines()
    note_at, record_at = _body_at(lines, "XM"), _body_at(lines, "XJ")
    body = [note if i == note_at else record if i == record_at else
            line.replace("<agent>", "tagent").replace("<slug>", "pin").replace("<category>", "research")
                .replace("bash core/scripts/experience-add.sh", "experience_stub")
            for i, line in enumerate(lines)]
    # Run from a file, not -c: from a native Windows python, MSYS bash halves every backslash pair in
    # a -c script (guard-7532), so the heredocs would not hold the bytes given here.
    script = cwd / "step-b.sh"
    script.write_bytes((stub + "\n".join(body)).encode("utf-8"))
    return subprocess.run([BASH, script.name], cwd=cwd, capture_output=True, text=True, timeout=30)


def _saved(cwd: Path) -> list[Path]:
    return sorted((cwd / "agents" / "tagent" / "experience").glob("*.md"))


def test_step_0_5_turns_the_save_flag_into_save_first():
    step = _section(_text(STOP), "**Step 0.5: Parse arguments**", "**Step 0.6:")
    assert "`--save`" in step
    assert "save_first = true" in step


def test_the_idle_branch_saves_before_its_mode_change_and_only_on_the_flag():
    idle = _section(_text(STOP), "### IDLE (assistant or reader mode)", "### UNINITIALIZED")
    save_at = idle.index("save_first")
    journal_at = idle.index("journal-append.sh")
    experience_at = idle.index("experience-add.sh")
    encode_at = idle.index("`encode-session` with args `--quick --at-stop`")
    mode_set_at = idle.index("session-mode-set.sh")
    # The gate comes first, then the two one-call rows (journal, then experience) before the encode pass loads,
    # and all of them before the mode change (encode-session refuses reader mode).
    assert save_at < journal_at < experience_at < encode_at < mode_set_at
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


def test_the_stop_step_writes_the_experience_row_before_any_skill_loads():
    #  O2, second hosted run (2026-11-30): the stop turn compacted 11 s after encode-session loaded and
    # never reached Lane 1.5, so the row is written by the stop skill itself, before that load.
    step_b = _flat(_section(_idle(), "b. The experience row", "c. Skill: `encode-session`"))
    assert "one bash call, before any skill loads" in step_b
    # The row keys on what the session did, never on what a lane writes later in the same stop (rb-102248).
    assert "skip the call only when it did none of these" in step_b
    # The writer's id pattern refuses capitals and spaces, so the skill binds the slug's form (rb-1182), and the
    # block stamps the id itself, so a second save never reuses one.
    assert "Fill `<slug>` with lowercase words joined by `-`" in step_b
    lines = _experience_lines()
    assert lines[0] == 'XI="exp-encode-session-$(date -u +%Y-%m-%d-%H%M%S)-<slug>"'
    assert 'XJ="${XJ//@ID@/$XI}"' in lines
    record = json.loads(lines[_body_at(lines, "XJ")])
    assert experience.REQUIRED_FIELDS <= set(record)
    assert record["type"] == "chat_session" and record["type"] in experience.VALID_TYPES
    assert record["id"] == "@ID@" and record["content_path"] == "agents/<agent>/experience/@ID@.md"
    assert {"chat-derived", "at-stop"} <= set(record["tags"])
    assert "tree_nodes_related" in record


def test_at_stop_mode_leaves_the_experience_row_to_the_stop_step():
    # The compacted turn of that run carried none of encode-session's text, so a head that tells a compacted
    # session to read § 1.5 again could not help. The mode says where the row comes from, and Lane 1.5 stays out.
    text = _text(ENCODE)
    mode = _flat(_section(text, "## At-Stop Mode", "## Phase 0"))
    assert "**The experience row is /stop's:** its step 1.5 b writes it before this skill loads" in mode
    assert "Lane 1.5 does not run here" in mode
    assert "Read § 1.5" not in mode
    # Where a harness does replay a skill's head after a compaction, the mode's rules sit inside the lowest
    # measured cut (18,767 bytes, tree node skill-replay-head-cut-after-compaction).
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


def test_the_experience_block_writes_the_note_then_the_row_and_counts_it(tmp_path):
    # Run as printed: the .md first (the writer refuses a content_path not on disk), then the add, then the count
    # that says whether the row landed. The row passes the real writer's checks.
    note = "asked for the tallest tree; found it on the web; tree note forest-facts holds it"
    out = _run_experience_block(tmp_path, note, _record())
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines()[-1] == "1"
    [md] = _saved(tmp_path)
    assert re.fullmatch(r"exp-encode-session-\d{4}-\d{2}-\d{2}-\d{6}-pin", md.stem)
    assert md.read_text(encoding="utf-8") == _FRONT_MATTER + note + "\n"
    row = json.loads((tmp_path / "agents/tagent/experience.jsonl").read_text(encoding="utf-8"))
    assert row["id"] == md.stem and row["content_path"] == f"agents/tagent/experience/{md.stem}.md"
    row["content_path"] = str(tmp_path / row["content_path"])
    experience.validate_record(row)


def test_a_note_whose_row_was_refused_is_registered_by_the_claim_holder(tmp_path, monkeypatch):
    # A note that reaches the holder as a file is examined once by its integrate lane: a note without a type
    # it defers for good, so the chat's record is never found again.
    out = _run_experience_block(tmp_path, "asked for one fact; found it", _record(), stub=_REFUSING_STUB)
    assert "no_claim" in out.stdout
    agent_dir = tmp_path / "agents" / "tagent"
    assert len(_saved(tmp_path)) == 1 and not (agent_dir / "experience.jsonl").exists()
    (agent_dir / "experience.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(reconcile, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(reconcile, "_agent_dir", lambda name: agent_dir)
    monkeypatch.setattr(reconcile, "load_goal_index", lambda: {})
    actions = reconcile.reconcile_agent("tagent", apply=False)["actions"]
    assert (actions["jsonl_records_backfilled"], actions["deferred"]) == (1, 0)


def test_a_second_save_the_same_day_lands_its_own_row(tmp_path):
    # The writer refuses a duplicate id, and an earlier row would still make the count read 1, so each save stamps
    # its own id (the independent review of 2026-11-30 found the date-and-slug id reused).
    first = _run_experience_block(tmp_path, "first save", _record())
    time.sleep(1.1)
    second = _run_experience_block(tmp_path, "second save", _record())
    assert first.returncode == 0 and second.returncode == 0, (first.stderr, second.stderr)
    assert first.stdout.splitlines()[-1] == "1" and second.stdout.splitlines()[-1] == "1"
    mds = _saved(tmp_path)
    assert [md.read_text(encoding="utf-8") for md in mds] == [_FRONT_MATTER + "first save\n",
                                                              _FRONT_MATTER + "second save\n"]
    rows = (tmp_path / "agents/tagent/experience.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(row)["id"] for row in rows] == [md.stem for md in mds]


def test_the_experience_block_passes_hostile_text_through_unparsed(tmp_path):
    # Both lines arrive byte for byte and nothing in them runs, as with the journal row.
    marker = tmp_path / "ran"
    hostile = f"it's \"done\", don't $(touch {marker}) `touch {marker}` ; touch {marker} ) $HOME back\\slash"
    record = _record(summary=hostile)
    out = _run_experience_block(tmp_path, hostile, record)
    assert out.returncode == 0, out.stderr
    [md] = _saved(tmp_path)
    assert md.read_text(encoding="utf-8") == _FRONT_MATTER + hostile + "\n"
    stored = (tmp_path / "agents/tagent/experience.jsonl").read_text(encoding="utf-8")
    assert stored == record.replace("@ID@", md.stem) + "\n"
    assert not marker.exists()


def test_a_second_experience_note_line_is_dropped_and_never_runs(tmp_path):
    marker = tmp_path / "ran"
    first = "asked for one fact; found it"
    out = _run_experience_block(tmp_path, f"{first}\ntouch {marker}\n$(touch {marker})", _record())
    assert out.returncode == 0, out.stderr
    [md] = _saved(tmp_path)
    assert md.read_text(encoding="utf-8") == _FRONT_MATTER + first + "\n"
    assert out.stdout.splitlines()[-1] == "1"
    assert not marker.exists()


def test_at_stop_mode_runs_only_the_save_lanes():
    mode = _section(_text(ENCODE), "## At-Stop Mode", "## Phase 0")
    runs = _flat(_section(mode, "- **Runs:**", "- **Skips:**"))
    for part in ("Phase 0", "Phase 1", "Lanes 1.0 and 1.1 for at most two topics",
                 "Phase Final's read-back", "Final.5 steps 1-2 only where `git remote get-url origin` succeeds",
                 "Final.5 step 3 once, with no repair"):
        assert part in runs, part
    for skipped in ("1.2", "1.3", "1.4", "1.5", "1.6", "Lane 2", "Freshness"):
        assert skipped not in runs, skipped
    skips = _flat(mode.split("- **Skips:**", 1)[1])
    for part in ("the Freshness Sweep", "1.2-1.6", "Lanes 2-7"):
        assert part in skips, part
    assert "never a guardrail, a reasoning-bank entry or a goal" in skips


def test_each_skipped_lane_says_so_where_it_starts():
    # The mode is stated once, and each lane it skips repeats it in its heading (guard-387), so a model that
    # reads lane by lane meets the skip at the lane. Lanes 1.6, 2 and 3 live in the maintenance lanes file
    # (LLM-reduction item 63), so their headings are read from there.
    text = _text(ENCODE) + "\n" + _text(ENCODE_MAINTENANCE)
    for heading in ("### 1.2 Reasoning Bank", "### 1.3 Guardrails", "### 1.4 Pattern Signatures",
                    "### 1.5 Experience Archive", "### 1.6 Knowledge-Debt Sweep", "## Lane 2: Out-of-Cycle Work",
                    "## Lane 3: Unblock Re-probe"):
        line = next(line for line in text.splitlines() if line.startswith(heading))
        assert "skipped --at-stop" in line, line
    assert any(line.startswith("THEN (skipped --at-stop) — Tree Freshness Sweep") for line in text.splitlines())
    final5 = _flat(_section(text, "### Phase Final.5", "```"))
    assert ("With --at-stop, run steps 1-2 only where `git remote get-url origin` succeeds, and step 3 once, "
            "with no repair") in final5
    # The readback's rc-1 repair instruction carries the same exception, for a model that reads it alone.
    step3 = _flat(_section(text, "**readback rc 1", "**rc 2 (blind)**"))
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
    # At the stop a no_claim refusal ends the row: the .md stays and nothing is filed, so no goal is made from a
    # member's chat text. Lane 1.5, whose relay branch files a goal, does not run at the stop and keeps no
    # at-stop branch of its own.
    step_b = _flat(_section(_idle(), "b. The experience row", "c. Skill: `encode-session`"))
    assert "If the writer answers `no_claim`, keep the .md and file nothing; never retry the add" in step_b
    lane = _section(_text(ENCODE), "### 1.5 Experience Archive", "### 1.6 Knowledge-Debt Sweep").splitlines()
    assert lane[0].endswith("(skipped --at-stop: /stop step 1.5 b keeps the row)")
    assert "at-stop" not in "\n".join(lane[1:])
