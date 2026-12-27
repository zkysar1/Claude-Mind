"""A worker's closure note rides its status write: one rewrite, not two ().

WHY THIS EXISTS. Every `aspirations-update-goal.sh` call is a whole-object rewrite of the
goal store. A worker close made three: the narrative (worker-loop Phase 3.9, through
closure-evidence-write.sh), the status, and the stamp batch. The status write already
accepts the note as a companion (`--outcome-note-file`, g-358-36), so the narrative now
goes to a FILE and `iteration-close.sh --phase verify --narrative-file` has the shared
producer STAGE it (`closure-evidence-write.sh --stage-file`: every decision it makes is
unchanged, only the last step writes a file, not the store) and lands it on the status
write: the status plus the batch, two rewrites where the old path read three.

HOW THESE TESTS RUN THE REAL CODE. The producer is the real script, run against stand-ins
for the two things it calls (the record query and the writer). The do_verify sections are
EXTRACTED from iteration-close.sh at test time, never retyped (guard-920), and run in the
order do_verify runs them: the staging block, the status write, and the stamp section
test_close_stamps_one_write.py already extracts. A recording writer logs one line per call,
and every call is one whole-store rewrite on the daemon, so the count is what the real
sections make.

WHAT THEY PIN:
  1. THE PRODUCER. A staged note touches the store zero times, holds exactly the text the
     direct write sends (signature included), and is never a stale file: every decline
     leaves no file, even when an earlier call left one behind (guard-7385). A recurring
     goal is still written directly, and a staging failure still lands the narrative.
  2. THE COUNT. A worker close is two rewrites; the old path, three.
  3. THE SAFE EDGES. An existing note still wins. No session id, or a goal the probe calls
     recurring, writes the note the old way and loses nothing. Naming the note twice is
     refused. A file an earlier close left behind is never read as this close's note.
  3b. THE GATE. The closure-evidence gate is handed the staged note, so it judges what will
     land. A refusal of a staged note names the narrative file to fix, not the throwaway copy
     the gate itself points at.
  3c. THE RETRY LINE. It names --narrative-file, hides the staged copy, and reads its new
     variables with defaults, because it runs under `set -u` in harnesses that predate them.
  4. THE STATIC SHAPE. The flag is parsed, the retry line names it, and the worker skill's
     close COMMAND (not the prose around it) hands the narrative over.

WHICH MUTATION REDDENS WHICH CASE (guard-2435). Measured 2026-10-15 in a sandbox copy of core/
(never the live tree: a live daemon runs on that box), baseline 28 passed. All 19 mutants were
killed and every restore was byte-identical by sha256.
  closure-evidence-write.sh
    ignores --stage-file .................... 14 reds: the producer cases and the close cases
    keeps a stale stage file on entry ....... decline_leaves_no_file, unreadable_narrative
    stages for recurring goals .............. recurring_goal_is_written_directly
    drops the note when staging fails ....... staging_failure_falls_back
    stages another text (trailing newline) .. byte_for_byte (both), note_on_the_status_write, +2
  iteration-close.sh
    never hands the staged file on .......... 7 reds, and NOT the count test: the count stays 2
                                              while the note is lost, so only the content, gate,
                                              signed and removal cases see it
    drops the signed marker ................. status_write_tells_the_wrapper
    keeps the staged file after the write ... staged_file_is_removed
    drops the recurring fallback ............ a_note_staged_for_a_goal_the_probe_calls_recurring
    ...or writes the wrong text there ....... the same case
    drops the both-flags refusal ............ naming_the_note_twice
    retry line prints the staged copy ....... retry_line_names_the_narrative_file, flag_is_parsed
    drops the gate-refusal hint ............. refusal_of_a_staged_note_names_the_narrative_file
    removes the `set -u` defaults ........... retry_line_of_a_hand_passed_note, flag_is_parsed
    ignores a missing session id ............ close_without_a_session_id
    leaves a stale file for the producer .... file_an_earlier_close_left_behind
    stages only completed closes ............ not_completed_carries_its_narrative [both]
  worker-loop SKILL.md
    4a command loses --narrative-file ....... worker_skill_hands_the_narrative_to_the_close
    the standalone producer call returns .... the same case

Run:
  py -3 -m pytest core/scripts/tests/test_closure_note_fold.py -q
"""
from __future__ import annotations

import json
import re
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
from _bash_script import run_bash_text  # noqa: E402
import test_worker_closure_evidence as cew  # noqa: E402  (its staged-producer harness)
from test_close_stamps_one_write import (  # noqa: E402  (the stamp section's harness)
    _LSS_STUB, _RT_STUB, _RUNTIME_STUB, _region as _stamp_region, repo)  # noqa: F401
from test_goal_close_risk_tier import _extract_winpath_def  # noqa: E402
from test_iteration_close_drain import RECOVERY, _bash, _line  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import _do_verify_body  # noqa: E402

GID = cew.GID
NARRATIVE = "OUTCOME 1: MET. measured.\n\nsecond paragraph"
OLD_PATH_REWRITES = 3     # the narrative write, the status write, the stamp batch
WORKER = {"BODY_ROLE": "worker", "MIND_AGENT": "agent-x",
          "MIND_SID": "0123abcd4567ef890123abcd4567ef89"}

# No goal id in an anchor: the seed transform strips goal ids from the script's comments, so
# an anchor that carries one matches nothing in a planted deployment. _RECUR_HEAD is the second
# line of its comment because the first one opens with the id.
_STAGE_HEAD = "# ── Closure narrative rides the status write"
_STAGE_END = "# ── Closure-evidence gate"
_STATUS_HEAD = 'update_cmd=("bash" "$SCRIPT_DIR/aspirations-update-goal.sh"'
_STATUS_END = "# completed_date: NO separate stamp here"
_RECUR_HEAD = "# no slot here. Reachable only when the producer and the probe above disagree"
_RECUR_END = 'bash "$SCRIPT_DIR/aspirations-complete-by.sh" --source "$SOURCE" "$GOAL_ID"'
_GATE_HEAD = ('if [[ ( "$GOAL_STATUS" == "completed" || "$GOAL_STATUS" == "skipped" ) '
              '&& -f "$SCRIPT_DIR/closure-evidence-gate.py" ]]; then')
_GATE_END = "# ── Close-review gate"

# Stands in for closure-evidence-gate.py: logs what it was handed and copies the note file as
# it stood WHEN IT RAN, so a test can tell "the gate judged the staged note" from "the gate
# judged an empty record". Answers with T_GATE_RC (3 = refuse, as the real gate does).
_GATE_STUB = r'''import os, sys
args = sys.argv[1:]
note = ""
if "--outcome-note-file" in args:
    path = args[args.index("--outcome-note-file") + 1]
    note = open(path, encoding="utf-8").read() if os.path.exists(path) else "<<missing>>"
with open(os.environ["T_LOG"], "a", encoding="utf-8") as fh:
    fh.write("GATE " + " ".join(args) + "\n")
with open(os.environ["T_GATE_SAW"], "w", encoding="utf-8") as fh:
    fh.write(note)
rc = int(os.environ.get("T_GATE_RC", "0"))
if rc:
    sys.stderr.write("closure-evidence-gate: REFUSED. (stub)\n")
sys.exit(rc)
'''

# One line per call = one whole-store rewrite. A note that rides a status write is copied
# aside, so a test compares its bytes; a direct outcome_note write is copied aside likewise.
_RECORDER = r'''#!/usr/bin/env bash
pos=(); notefile=""; i=0; args=("$@")
while [ $i -lt $# ]; do
  a="${args[$i]}"
  case "$a" in
    --source|--override-*) i=$((i+2)); continue;;
    --outcome-note-file) notefile="${args[$((i+1))]}"; i=$((i+2)); continue;;
    *) pos+=("$a");;
  esac
  i=$((i+1))
done
field="${pos[1]:-}"
printf 'UPDATE %s signed=%s riding=%s\n' "$field" "${MIND_NOTE_SIGNED:-unset}" "${notefile:+yes}" >> "$T_LOG"
[ -n "$notefile" ] && cat "$notefile" > "$T_RIDING"
[ "$field" = "outcome_note" ] && printf '%s' "${pos[2]:-}" > "$T_DIRECT"
exit "${T_UPDATE_RC:-0}"
'''
_COMPLETE_BY = '#!/usr/bin/env bash\nprintf "COMPLETE-BY\\n" >> "$T_LOG"\n'

# Stands in for stale-summary-source-gate.py: judges every narrative stale (rc 3, the real
# gate's refusal) unless --override-stale-source reaches it, and logs which case it saw.
_SSS_STUB = r'''import os, sys
seen = "--override-stale-source" in sys.argv[1:]
with open(os.environ["T_LOG"], "a", encoding="utf-8") as fh:
    fh.write("SSS " + ("override" if seen else "no-override") + "\n")
if not seen:
    sys.stderr.write("BLOCKED: stub stale narrative\n")
sys.exit(0 if seen else 3)
'''


def _frag(start: str, end: str, *, include_end: bool = False) -> str:
    """A section of do_verify, from the line that starts with `start` to `end`."""
    lines = _do_verify_body().splitlines()
    heads = [i for i, ln in enumerate(lines) if ln.strip().startswith(start)]
    assert len(heads) == 1, f"expected one {start!r} in do_verify, found {len(heads)}; re-anchor"
    ends = [i for i, ln in enumerate(lines)
            if i > heads[0] and ln.strip().startswith(end)]
    assert ends, f"no {end!r} after {start!r}; re-anchor this test, do not delete it"
    return "\n".join(lines[heads[0]:ends[0] + (1 if include_end else 0)])


def _stage_block() -> str:
    return _frag(_STAGE_HEAD, _STAGE_END)


def _status_block() -> str:
    return _frag(_STATUS_HEAD, _STATUS_END)


def _recurring_block() -> str:
    return _frag(_RECUR_HEAD, _RECUR_END, include_end=True)


def _gate_block() -> str:
    return _frag(_GATE_HEAD, _GATE_END)


# ─── 1. the producer: closure-evidence-write.sh --stage-file ──────────────────

def _produce(tmp_path: Path, *, stage_args=True, text=NARRATIVE, existing_note="",
             recurring=False, achieved=0, worker=False, stage_name="staged.txt",
             summary_file=None, pre_existing=None):
    """Run the staged producer once. Returns (proc, store writes, the stage path)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = cew._stage(tmp_path)
    (script.parent / "_body_stamp.py").write_text(
        (SCRIPTS / "_body_stamp.py").read_text(encoding="utf-8"), encoding="utf-8")
    note = tmp_path / "n.txt"
    note.write_text(text, encoding="utf-8")
    staged = tmp_path / stage_name
    if pre_existing is not None:
        staged.write_text(pre_existing, encoding="utf-8")
    args = ["--goal", GID, "--source", "world",
            "--summary-file", str(summary_file or note), "--prefix", "[worker-loop] close:"]
    if stage_args:
        args += ["--stage-file", str(staged)]
    env = cew._env(tmp_path, existing_note, recurring, achieved)
    if worker:
        env.update(WORKER)
    proc = subprocess.run([BASH, script.as_posix()] + args, capture_output=True, text=True,
                          env=env, timeout=120)
    return proc, cew._note_writes(tmp_path), staged


def _written_value(writes):
    (argv,) = writes
    return argv[argv.index("outcome_note") + 1]


def test_a_staged_note_never_touches_the_store_and_the_file_holds_the_narrative(tmp_path):
    proc, writes, staged = _produce(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert writes == [], f"staging made {len(writes)} store write(s): {writes}"
    # : the staged file holds the FINAL summary, which carries the
    # one-shot auto-mark block (); this test pins the narrative.
    assert cew._unmarked(staged.read_text(encoding="utf-8")) == NARRATIVE, "the staged file altered the narrative"
    assert "STAGED" in proc.stdout, proc.stdout
    # Positive control: without --stage-file the same call writes (so 'no write' is not vacuous).
    proc, writes, staged = _produce(tmp_path / "direct", stage_args=False)
    assert proc.returncode == 0, proc.stderr
    assert len(writes) == 1 and not staged.exists()


@pytest.mark.parametrize("worker", [True, False])
def test_the_staged_text_is_byte_for_byte_what_the_direct_write_sends(tmp_path, worker):
    _, _, staged = _produce(tmp_path / "staged", worker=worker)
    _, writes, _ = _produce(tmp_path / "direct", stage_args=False, worker=worker)
    sent = _written_value(writes)
    assert cew._unmarked(staged.read_text(encoding="utf-8")) == cew._unmarked(sent)
    if worker:
        # The signing ran in BOTH, so the equality above is not two unsigned strings.
        assert cew._unmarked(sent).rsplit("\n", 1)[-1].startswith("Auto-signed:"), sent
    else:
        assert cew._unmarked(sent) == NARRATIVE


def test_a_decline_leaves_no_file_even_when_an_earlier_call_left_one(tmp_path):
    """guard-7385: the consumer tests that THIS call wrote, so a skipped write must not
    leave an earlier goal's note where the close will read it."""
    stale = "A DIFFERENT GOAL'S NOTE"
    proc, writes, staged = _produce(tmp_path, existing_note="hand-written, richer",
                                    pre_existing=stale)
    assert proc.returncode == 0, proc.stderr
    assert writes == [] and not staged.exists(), "an existing note must win AND leave no file"
    assert "never clobber" in proc.stderr
    # Positive control: the same stale file with no existing note is REPLACED, not kept.
    proc, _, staged = _produce(tmp_path / "ctl", pre_existing=stale)
    assert cew._unmarked(staged.read_text(encoding="utf-8")) == NARRATIVE


def test_an_unreadable_narrative_leaves_no_file_either(tmp_path):
    proc, writes, staged = _produce(tmp_path, summary_file=tmp_path / "missing.txt",
                                    pre_existing="STALE")
    assert proc.returncode == 0
    assert writes == [] and not staged.exists()
    assert "not readable" in proc.stderr


def test_a_recurring_goal_is_written_directly_because_its_status_carries_no_note(tmp_path):
    proc, writes, staged = _produce(tmp_path, recurring=True, achieved=1)
    assert proc.returncode == 0, proc.stderr
    assert len(writes) == 1, "a recurring goal's note must still be written"
    assert not staged.exists()


def test_a_staging_failure_falls_back_to_the_direct_write(tmp_path):
    """The narrative must land even when the stage path is unusable."""
    proc, writes, _ = _produce(tmp_path, stage_name="no-such-dir/staged.txt")
    assert proc.returncode == 0, proc.stderr
    assert len(writes) == 1 and cew._unmarked(_written_value(writes)) == NARRATIVE
    assert "could not stage" in proc.stderr


def test_the_flag_passed_last_with_no_value_does_not_hang(tmp_path):
    script = cew._stage(tmp_path)
    proc = subprocess.run([BASH, script.as_posix(), "--goal", GID, "--stage-file"],
                          capture_output=True, text=True, env=cew._env(tmp_path), timeout=15)
    assert proc.returncode in (0, 2), proc.stderr


# ─── 2. do_verify: the staging block, the status write, the count ─────────────

def _sandbox(tmp_path: Path):
    """One `core/scripts` holds everything: the producer finds its siblings (the record
    query, the writer, the signer) at <its own root>/core/scripts, and a layout that put
    them anywhere else made its probe see no note at all, silently."""
    core_scripts = tmp_path / "core" / "scripts"
    scripts = core_scripts
    core_scripts.mkdir(parents=True)
    helper = SCRIPTS / "closure-evidence-write.sh"
    (scripts / "closure-evidence-write.sh").write_text(helper.read_text(encoding="utf-8"),
                                                       encoding="utf-8")
    # record_echo_digest.py: the status write's output passes through it (_write_digest).
    for name in ("_python_launcher.sh", "_body_stamp.py", "record_echo_digest.py"):
        (scripts / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"),
                                    encoding="utf-8")
    (scripts / "aspirations-query.sh").write_text(cew.STUB_QUERY, encoding="utf-8")
    (scripts / "aspirations-update-goal.sh").write_text(_RECORDER, encoding="utf-8")
    (scripts / "aspirations-complete-by.sh").write_text(_COMPLETE_BY, encoding="utf-8")
    (scripts / "_rt.py").write_text(_RT_STUB, encoding="utf-8")
    (scripts / "_runtime.sh").write_text(_RUNTIME_STUB, encoding="utf-8")
    (scripts / "closure-evidence-gate.py").write_text(_GATE_STUB, encoding="utf-8")
    (tmp_path / "core" / "logs").mkdir()     # the gate block appends its stdout to $CORE_ROOT/logs/
    (core_scripts / "loop-state-save.sh").write_text(_LSS_STUB, encoding="utf-8")
    for f in list(scripts.iterdir()) + list(core_scripts.iterdir()):
        f.chmod(0o755)
    return scripts, tmp_path / "core"


def _close(tmp_path: Path, repo, *, fold=True, blocks=("stage", "status", "stamps"),
           sid=WORKER["MIND_SID"], agent="agent-x", status="completed", existing_note="",
           record_recurring=False, is_recurring="false", onf="", update_rc="0", gate_rc="0",
           producer_stub=False, pre_staged=None, stale_gate_stub=False, override_stale=None,
           narrative_text=NARRATIVE, gates=False):
    """Run do_verify's sections in the order do_verify runs them.

    fold=False is the OLD worker close: worker-loop Phase 3.9 called the producer
    directly (a store write) and the close carried no narrative file.
    narrative_text=None leaves the narrative file unwritten (a Body that skipped 3.9).
    """
    root, _sha = repo
    tmp_path.mkdir(parents=True, exist_ok=True)
    scripts, core = _sandbox(tmp_path)
    if gates:  # the producer and the stored-note check import gates.closure_evidence ()
        (scripts / "gates").mkdir()
        for name in ("__init__.py", "closure_evidence.py"):
            (scripts / "gates" / name).write_text(
                (SCRIPTS / "gates" / name).read_text(encoding="utf-8"), encoding="utf-8")
    if stale_gate_stub:
        (scripts / "stale-summary-source-gate.py").write_text(_SSS_STUB, encoding="utf-8")
    narrative = tmp_path / "narrative.md"
    if narrative_text is not None:
        narrative.write_text(narrative_text, encoding="utf-8")
    agents = tmp_path / "agents"
    if producer_stub:      # a producer that declines without touching anything
        (scripts / "closure-evidence-write.sh").write_text("#!/usr/bin/env bash\nexit 0\n",
                                                           encoding="utf-8")
    if pre_staged is not None and sid:
        left = agents / agent / "temp" / "scratch" / sid / f"closure-note-staged-{GID}.txt"
        left.parent.mkdir(parents=True, exist_ok=True)
        left.write_text(pre_staged, encoding="utf-8")
    log = tmp_path / "rewrites.log"
    riding, direct = tmp_path / "riding.txt", tmp_path / "direct.txt"

    body = []
    if not fold:
        body.append('bash "$SCRIPT_DIR/closure-evidence-write.sh" --goal "$GOAL_ID" '
                    '--source world --summary-file "$T_NARR" --prefix "[worker-loop] close:"')
    if "stage" in blocks:
        body.append(_stage_block())
        body.append('echo "ONF=[$OUTCOME_NOTE_FILE] STAGED=$NOTE_STAGED"')
    if "gate" in blocks:
        body.append(_gate_block())
    if "recurring" in blocks:
        body.append('if [[ "$IS_RECURRING" == "true" ]]; then\n' + _recurring_block() + "\nfi")
        body.append('echo "AFTER-RECURRING ONF=[$OUTCOME_NOTE_FILE] STAGED=$NOTE_STAGED"')
    if "status" in blocks:
        body.append(_status_block())
    if "stamps" in blocks:
        body.append(_stamp_region())

    preamble = "\n".join([
        f'GOAL_ID="{GID}"; SOURCE="world"; OUTCOME="deep"; GOAL_STATUS="$T_STATUS"',
        'DRAIN=""; KEY_FINDING=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""',
        'OVERRIDE_RESIDUAL=""; OUTCOME_NOTE_FILE="$T_ONF"; NOTE_STAGED=0',
        # do_verify derives the deliverable sha before the status write reads it ();
        # this harness runs neither, so it plays a close that found no commit of its own.
        '_close_commit_sha=""',
        f'NARRATIVE_FILE="{narrative.as_posix()}"' if fold else 'NARRATIVE_FILE=""',
        'AGENT="$T_AGENT"; IS_RECURRING="$T_IS_REC"',
        'SUMMARY="one line"; OVERRIDE_CLOSURE_EVIDENCE=""',
        f"PROJECT_ROOT={shlex.quote(root.as_posix())}",
        'agent_session_dir() { printf "%s/%s/sessions/%s" "$T_AGENTS" "$1" "$2"; }',
        'agent_dir() { printf "%s/%s" "$T_AGENTS" "$1"; }',
        f"OVERRIDE_STALE_SOURCE={shlex.quote(override_stale)}" if override_stale is not None else ":",
    ])
    harness = "\n".join([
        "set -euo pipefail",
        'python3() { "$PY_REAL" "$@"; }',     # the gate block calls bare python3
        _extract_winpath_def(),
        _extract("_queue_close_stamp"),
        # The status write runs through the real helper, which keeps the write's exit code.
        _extract("_write_digest"),
        # The refusal's stored-note line: the real record probe, through the real producer's
        # --probe-only, reads the stub query's EXISTING_NOTE.
        _extract("_probe_goal_outcome_note"),
        _extract("_narrative_blocked_by_stored_note"),
        _extract("_narrative_blocked_line"),
        '_probe_is_recurring() { printf "%s" "$T_IS_REC"; }',
        '_append_recent_completion() { printf "APPEND %s\\n" "$1" >> "$T_LOG"; }',
        # : do_verify's stamp region (appended below via _stamp_region) now
        # calls _repair_utilization_pending (guarded on BODY_ROLE=worker + completed).
        # The sandbox has no helper; stub it silently so the region runs to completion.
        '_repair_utilization_pending() { return 0; }',
        f"SCRIPT_DIR={shlex.quote(scripts.as_posix())}",
        f"CORE_ROOT={shlex.quote(core.as_posix())}",
        preamble,
        "do_verify_frag() {",
        *body,
        "}",
        "do_verify_frag",
        'echo "AFTER"',
    ])
    # BODY_ROLE is EXPORTED, as bash-agent-inject.py does on a worker's fork path: the
    # producer is a child process and signs only when it sees it.
    env = {k: v for k, v in os.environ.items() if k not in ("BODY_ROLE", "MIND_SID")}
    env.update({
        "BODY_ROLE": "worker",
        "T_LOG": str(log), "T_RIDING": str(riding), "T_DIRECT": str(direct),
        "T_HARNESS": "claude-code", "T_MODE": "ok", "T_VV_GOAL": GID,
        "T_VV_JSON": json.dumps({"q1_passed": True, "q3_scope": "integration"}),
        "T_STATUS": status, "T_ONF": onf, "T_NARR": str(narrative),
        "T_AGENTS": str(agents), "T_AGENT": agent, "T_IS_REC": is_recurring,
        "T_UPDATE_RC": update_rc, "T_GATE_RC": gate_rc,
        "T_GATE_SAW": str(tmp_path / "gate-saw.txt"),
        "UPDATE_SINK": str(tmp_path / "update-argv.txt"), "QGID": GID,
        "PY_REAL": sys.executable, "EXISTING_NOTE": existing_note,
        "Q_RECURRING": "true" if record_recurring else "false", "Q_ACHIEVED": "0",
        "MIND_AGENT": WORKER["MIND_AGENT"],
    })
    if sid:
        env["MIND_SID"] = sid
    # From a file: the harness is about 18 KB, over the 8,186 characters a Windows
    # `bash -c` argument can carry ().
    p = run_bash_text(harness, capture_output=True, text=True, timeout=120, env=env)
    records = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    # The one session-scratch home (temp-store.md), where do_verify stages the note.
    staged = agents / agent / "temp" / "scratch" / (sid or "-") / f"closure-note-staged-{GID}.txt"
    return p, records, {"riding": riding, "direct": direct, "staged": staged, "log": log,
                        "gate_saw": tmp_path / "gate-saw.txt"}


def _kinds(records):
    """The rewrites, by what each one writes: `UPDATE status`, `UPDATE outcome_note`, `BATCH`."""
    return [" ".join(r.split(" ")[:2]) if r.startswith("UPDATE") else r.split(" ")[0]
            for r in records if r.startswith(("UPDATE", "BATCH", "COMPLETE-BY"))]


def test_a_worker_close_is_two_rewrites_where_the_old_path_made_three(tmp_path, repo):
    p, records, _ = _close(tmp_path / "new", repo)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE status", "BATCH"], (
        f"the folded close made {len(_kinds(records))} rewrite(s): {records}")
    old_p, old_records, _ = _close(tmp_path / "old", repo, fold=False)
    assert old_p.returncode == 0, old_p.stdout + old_p.stderr
    assert _kinds(old_records) == ["UPDATE outcome_note", "UPDATE status", "BATCH"], old_records
    assert len(_kinds(old_records)) == OLD_PATH_REWRITES
    assert len(_kinds(records)) < len(_kinds(old_records))


def test_the_note_on_the_status_write_is_the_note_the_old_path_wrote(tmp_path, repo):
    """Same fixture, both paths, worker role: the bytes must match, signature included."""
    p, records, new = _close(tmp_path / "new", repo)
    assert p.returncode == 0, p.stdout + p.stderr
    riding = new["riding"].read_text(encoding="utf-8")
    # as_posix: the script joins its Windows root to forward-slash segments.
    assert f"ONF=[{new['staged'].as_posix()}] STAGED=1" in p.stdout.replace("\\", "/"), p.stdout
    op, _, old = _close(tmp_path / "old", repo, fold=False)
    assert op.returncode == 0, op.stdout + op.stderr
    direct = old["direct"].read_text(encoding="utf-8")
    # : the folded close passes --closing-status, so its mark records the
    # status it closes with; the old path could only record the status the goal held
    # before the close. That one token is the intended difference.
    status_token = re.compile(r"closeStatus=[a-z-]+")
    same = lambda text: status_token.sub("closeStatus=X", cew._no_ts(text))
    assert same(riding) == same(direct), "the folded note is not the note the old path wrote"
    assert "closeStatus=completed" in riding, riding
    # : the auto-mark block now rides the END (), so the
    # signature is no longer the last line; _unmarked pins the narrative+signature.
    assert cew._unmarked(riding).startswith(NARRATIVE) and cew._unmarked(riding).rsplit("\n", 1)[-1].startswith("Auto-signed:")


def test_the_stale_source_override_reaches_the_producer(tmp_path, repo):
    """iteration-close.sh accepts --override-stale-source; the staging block must hand it to
    the producer, the site that judges the narrative file, or the override does nothing."""
    p, records, _ = _close(tmp_path, repo, blocks=("stage",), stale_gate_stub=True,
                           override_stale="pytest: written before a release and re-claim")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "SSS override" in records, records
    assert "STAGED=1" in p.stdout, p.stdout + p.stderr


def test_without_the_override_a_stale_narrative_stages_nothing(tmp_path, repo):
    """Positive control for the case above: the same stub declines when no override is passed."""
    p, records, _ = _close(tmp_path, repo, blocks=("stage",), stale_gate_stub=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "SSS no-override" in records, records
    assert "STAGED=0" in p.stdout and "refusing stale narrative source" in p.stderr, p.stdout + p.stderr


def test_the_status_write_tells_the_wrapper_the_staged_note_is_already_signed(tmp_path, repo):
    """Without this the wrapper signs a worker's note a second time ()."""
    _, records, _ = _close(tmp_path / "new", repo)
    (status,) = [r for r in records if r.startswith("UPDATE status")]
    assert "signed=1" in status and "riding=yes" in status, status
    _, old_records, _ = _close(tmp_path / "old", repo, fold=False)
    (old_status,) = [r for r in old_records if r.startswith("UPDATE status")]
    assert "signed=unset" in old_status and "riding=" in old_status and "riding=yes" not in old_status


def test_the_staged_file_is_removed_once_the_status_write_landed(tmp_path, repo):
    p, _, new = _close(tmp_path, repo)
    assert p.returncode == 0, p.stdout + p.stderr
    assert not new["staged"].exists(), "a consumed note must not linger in the session scratch"


def test_a_failed_status_write_leaves_the_narrative_unwritten_and_the_file_in_place(tmp_path, repo):
    p, records, new = _close(tmp_path, repo, update_rc="1")
    assert p.returncode != 0 and "AFTER" not in p.stdout
    assert _kinds(records) == ["UPDATE status"], records
    assert new["staged"].exists(), "the retry must still find what was staged"


def test_an_existing_note_still_wins_and_nothing_rides_the_status_write(tmp_path, repo):
    p, records, new = _close(tmp_path, repo, existing_note="hand-written, richer")
    assert p.returncode == 0, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE status", "BATCH"], records
    (status,) = [r for r in records if r.startswith("UPDATE status")]
    assert "riding=yes" not in status and "signed=unset" in status, status
    assert "ONF=[] STAGED=0" in p.stdout and not new["staged"].exists()
    assert "never clobber" in p.stderr


def test_a_close_without_a_session_id_writes_the_note_the_old_way(tmp_path, repo):
    p, records, new = _close(tmp_path, repo, sid="")
    assert p.returncode == 0, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE outcome_note", "UPDATE status", "BATCH"], records
    assert new["direct"].read_text(encoding="utf-8").startswith(NARRATIVE)


def test_a_goal_the_producer_calls_recurring_is_written_directly_and_nothing_is_staged(tmp_path, repo):
    p, records, new = _close(tmp_path, repo, record_recurring=True, is_recurring="true",
                             blocks=("stage", "recurring"))
    assert p.returncode == 0, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE outcome_note", "COMPLETE-BY"], records
    assert "STAGED=0" in p.stdout and not new["staged"].exists()


def test_a_note_staged_for_a_goal_the_probe_calls_recurring_is_not_lost(tmp_path, repo):
    """The producer said one-shot, the local probe said recurring: complete-by has no
    companion note, so the narrative is written the old way, BEFORE complete-by."""
    p, records, new = _close(tmp_path, repo, record_recurring=False, is_recurring="true",
                             blocks=("stage", "recurring"))
    assert p.returncode == 0, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE outcome_note", "COMPLETE-BY"], records
    assert "AFTER-RECURRING ONF=[] STAGED=0" in p.stdout
    assert new["direct"].read_text(encoding="utf-8").startswith(NARRATIVE)
    assert not new["staged"].exists()


def test_a_file_an_earlier_close_left_behind_is_never_read_as_this_closes_note(tmp_path, repo):
    """The producer is replaced by one that declines without touching anything, and a file from
    an earlier refused close sits at the stage path. The close removes it before calling the
    producer and tests for it after, so what it finds is this call's or nothing (guard-7385).
    Without the close's own removal the old file lands as this goal's note."""
    p, _records, new = _close(tmp_path, repo, blocks=("stage",), producer_stub=True,
                              pre_staged="STALE note from an earlier, refused close")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "ONF=[] STAGED=0" in p.stdout, p.stdout
    assert not new["staged"].exists()


def test_naming_the_note_twice_is_refused_and_writes_nothing(tmp_path, repo):
    p, records, _ = _close(tmp_path, repo, onf=str(tmp_path / "other.txt"))
    assert p.returncode != 0 and "AFTER" not in p.stdout
    assert "both name this close's note" in p.stderr
    assert records == []


@pytest.mark.parametrize("status", ["blocked", "skipped"])
def test_a_close_that_is_not_completed_carries_its_narrative_too(tmp_path, repo, status):
    """A blocked or skipped close's narrative records WHY, as the old note write did."""
    p, records, new = _close(tmp_path, repo, status=status, blocks=("stage", "status"))
    assert p.returncode == 0, p.stdout + p.stderr
    assert _kinds(records) == ["UPDATE status"] and "riding=yes" in records[0]
    assert new["riding"].read_text(encoding="utf-8").startswith(NARRATIVE)


# ─── 3b. the closure-evidence gate reads the note that will land ──────────────

def test_the_closure_evidence_gate_judges_the_staged_note_not_an_empty_record(tmp_path, repo):
    """ORDER, pinned by what the gate SAW: the narrative is staged before the gate runs and
    the gate is handed that file, so it judges the note the status write will land. A gate
    that ran first would judge the record's empty note and refuse every worker close
    (rb-12921, guard-129)."""
    p, records, new = _close(tmp_path, repo, blocks=("stage", "gate"))
    assert p.returncode == 0, p.stdout + p.stderr
    (call,) = [r for r in records if r.startswith("GATE ")]
    toks = call.split()
    handed = toks[toks.index("--outcome-note-file") + 1]
    assert Path(handed).name == new["staged"].name, call
    saw = new["gate_saw"].read_text(encoding="utf-8")
    assert saw == new["staged"].read_text(encoding="utf-8") and saw.startswith(NARRATIVE), saw


def test_a_refusal_of_a_staged_note_names_the_narrative_file_to_fix(tmp_path, repo):
    """The gate saw --outcome-note-file, so its own refusal names the throwaway staged copy and
    says to replace the record's note. Following that edits a file the retry deletes, or
    passes both flags into this script's own refusal. The close adds the line that is true."""
    p, records, _ = _close(tmp_path, repo, blocks=("stage", "gate"), gate_rc="3")
    assert p.returncode != 0 and "AFTER" not in p.stdout
    assert "REFUSED — CLOSURE EVIDENCE" in p.stderr
    narrative = (tmp_path / "narrative.md").as_posix()
    assert f"fix the rows in {narrative} and re-run this same close" in p.stderr, p.stderr
    assert "cannot be combined with --narrative-file" in p.stderr
    assert "Your --narrative-file was not read" not in p.stderr
    assert not [r for r in records if r.startswith(("UPDATE", "BATCH"))], records


def test_a_refusal_with_nothing_staged_gives_no_staging_advice(tmp_path, repo):
    """An existing note wins and nothing is staged, so the gate's own advice (fix the stored
    note in place) is the true one. The close must not contradict it."""
    p, _records, _ = _close(tmp_path, repo, blocks=("stage", "gate"), gate_rc="3",
                            existing_note="hand-written, richer")
    assert p.returncode != 0
    assert "REFUSED — CLOSURE EVIDENCE" in p.stderr
    assert "staged from your --narrative-file" not in p.stderr
    assert "Your --narrative-file was not read" not in p.stderr


def test_a_refusal_after_a_stored_note_blocked_the_narrative_says_the_file_was_not_used(tmp_path, repo):
    """The producer never overwrites a one-time goal's stored note, so a readable narrative is
    not staged and the gate judges the stored note. Below the gate's own advice (fix the stored
    note), the close says the file was not used and how to make it the note. Measured
    2026-11-26: a worker Body re-ran such a close 6 times over 7 h without that line."""
    p, records, _ = _close(tmp_path, repo, blocks=("stage", "gate"), gate_rc="3",
                           existing_note="TEARDOWN done; tests pass")
    assert p.returncode != 0 and "AFTER" not in p.stdout
    assert "STAGED=0" in p.stdout and "never clobber" in p.stderr, p.stdout + p.stderr
    narrative = (tmp_path / "narrative.md").as_posix()
    assert f"Your --narrative-file was not used: {GID} already holds an outcome_note" in p.stderr, p.stderr
    assert f"--outcome-note-file {narrative} in place of --narrative-file" in p.stderr
    assert "Your --narrative-file was not read" not in p.stderr
    assert not [r for r in records if r.startswith(("UPDATE", "BATCH"))], records
    # The control: a refused STAGED note (no stored note) gets the staging line, not this one.
    p, _records, _ = _close(tmp_path / "staged", repo, blocks=("stage", "gate"), gate_rc="3")
    assert "staged from your --narrative-file" in p.stderr and "was not used" not in p.stderr


@pytest.mark.parametrize("narrative_text", [None, ""], ids=["missing", "empty"])
def test_a_refusal_after_an_unread_narrative_names_the_unread_file(tmp_path, repo, narrative_text):
    """The producer declines a missing or empty file with one line that names --summary-file,
    and the gate then judges the record's note or the summary and names a missing table. The
    close names the file the closer passed. Measured 2026-11-25: 6 such refusals in 3 days on
    11 worker Bodies, recovered in 4.5 min to over an hour."""
    p, records, _ = _close(tmp_path, repo, blocks=("stage", "gate"), gate_rc="3",
                           narrative_text=narrative_text)
    assert p.returncode != 0 and "AFTER" not in p.stdout
    assert "STAGED=0" in p.stdout and "REFUSED — CLOSURE EVIDENCE" in p.stderr, p.stdout + p.stderr
    narrative = (tmp_path / "narrative.md").as_posix()
    assert f"Your --narrative-file was not read: {narrative} is missing or empty" in p.stderr, p.stderr
    assert "staged from your --narrative-file" not in p.stderr
    assert not [r for r in records if r.startswith(("UPDATE", "BATCH"))], records


def test_a_release_only_note_is_written_over_by_the_closing_narrative(tmp_path, repo):
    """: the record still reads open while the narrative is staged, so do_verify
    states the status it is about to write; the release blocks stay below the narrative."""
    release = cew._release("released at a gate")
    p, records, files = _close(tmp_path, repo, blocks=("stage", "status"), existing_note=release,
                               gates=True)
    assert p.returncode == 0 and "STAGED=1" in p.stdout, p.stdout + p.stderr
    riding = files["riding"].read_text(encoding="utf-8")
    assert riding.startswith(NARRATIVE), riding
    assert riding.rstrip("\n").endswith(release), riding
    assert "closeStatus=completed" in riding
    assert _kinds(records) == ["UPDATE status"], records


# ─── 3c. the retry line the EXIT trap prints after a refused close ────────────

def _retry(onf: str = "", extra: str = ""):
    """(the `Retry:` line, all of stderr). `extra` assigns the variables under test; empty
    leaves them UNSET, as every harness written before this flag existed does."""
    harness = f"""
set -uo pipefail
GOAL_ID="g-999-1"; GOAL_STATUS="completed"; SOURCE="world"; OUTCOME="deep"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE="$T_ONF"; _CURRENT_PHASE="verify"
DRAIN=""; KEY_FINDING=""
{extra}
_probe_goal_status() {{ printf '%s' "in-progress"; }}
{_extract(RECOVERY)}
{RECOVERY} 1
"""
    p = _bash(harness, T_ONF=onf)
    return _line(p.stderr, "Retry:"), p.stderr


def test_the_retry_line_names_the_narrative_file_and_hides_the_staged_copy():
    retry, err = _retry(onf="/x/staged.txt", extra='NARRATIVE_FILE="/x/narrative.md"; NOTE_STAGED=1')
    assert retry and "--narrative-file '/x/narrative.md'" in retry, err
    assert "--outcome-note-file" not in retry, retry


def test_the_retry_line_of_a_hand_passed_note_is_unchanged_and_needs_no_new_variable():
    """The recovery text runs under `set -u`, and the six tests this replaced a fix for died
    on `NARRATIVE_FILE: unbound variable`: a new variable it reads must have a default."""
    retry, err = _retry(onf="/x/hand.txt")
    assert "unbound variable" not in err, err
    assert retry and "--outcome-note-file '/x/hand.txt'" in retry, err
    assert "--narrative-file" not in retry, retry


# ─── 4. the static shape ──────────────────────────────────────────────────────

def test_the_flag_is_parsed_and_the_retry_line_names_it():
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    assert "--narrative-file) NARRATIVE_FILE=" in src
    assert '--narrative-file "${NARRATIVE_FILE:-}"\n' in src, "the retry line must name the narrative file"
    assert '"${NOTE_STAGED:-0}" -eq 0 ]] && _given+=(--outcome-note-file' in src, (
        "the retry line must not print the staged temp path as a user-supplied note")


def test_the_worker_skill_hands_the_narrative_to_the_close_instead_of_writing_it():
    text = (SCRIPTS.parent.parent / ".claude" / "skills" / "worker-loop"
            / "SKILL.md").read_text(encoding="utf-8")
    # The COMMAND, not the prose around it: comments elsewhere in the skill name the flag too,
    # so a search of the whole text would stay green with the flag gone from the call itself.
    lines = text.splitlines()
    (head,) = [i for i, ln in enumerate(lines)
               if ln.startswith("Bash: bash core/scripts/iteration-close.sh --phase verify")]
    command = [lines[head]]
    while command[-1].rstrip().endswith("\\"):
        command.append(lines[head + len(command)])
    assert any("--narrative-file" in ln for ln in command), (
        "worker-loop Phase 4a's close command no longer passes the narrative: " + " ".join(command))
    standalone = [ln for ln in text.splitlines()
                  if ln.lstrip().startswith("Bash: bash core/scripts/closure-evidence-write.sh")]
    assert standalone == [], (
        "worker-loop still calls the producer as its own store write: " + repr(standalone))
