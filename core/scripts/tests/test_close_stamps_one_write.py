"""The post-status stamps of do_verify ride ONE store rewrite ().

WHY THIS EXISTS. Every `aspirations-update-goal.sh` call is a whole-object rewrite
of the goal store, and a close made one per stamp. A worker close wrote the status
and then five stamps -- outcome_class, completed_by_role, completed_by_harness,
commit_sha, verify_verdict -- six rewrites of the store's hottest key (a drained
close, one more: key_finding). The stamps now QUEUE (`_queue_close_stamp`) and one
flush sends them to the update-goal-fields route (a POST on the aspirations API),
the route g-115-11859 landed: the status write plus ONE call, two rewrites where the
old path read six.

HOW THESE TESTS RUN THE REAL CODE. The stamp section of do_verify is EXTRACTED from
iteration-close.sh at test time, never retyped (guard-920), and run inside a bash
function with stand-ins for what it calls: a recording daemon client (`_rt.py`), a
recording per-field writer (`aspirations-update-goal.sh`), `_runtime.sh`, and
`loop-state-save.sh`. Every record either writer logs is one whole-store rewrite on
the daemon, so the count below is the number of rewrites the section makes. The
section's guards, its values and its `|| echo` envelope are the production lines.

WHAT THEY PIN:
  1. THE COUNT. A worker close's stamps make exactly one rewrite and no per-field
     call; with the status write that is two where the old path read six
     (g-374-495 outcome 2).
  2. THE VALUES. The same fields, the same guards, and a finding that carries
     quotes, backslashes, braces and a newline arrives byte for byte.
  3. THE FAILURE SURFACE. A field the daemon could not write is NAMED, exactly that
     field, and the close goes on (the status is already committed). There is no
     silent fall back to per-field writes (g-374-495 outcome 3).
  4. THE STATIC SHAPE. No stamp keeps a writer of its own, there is one flush, and
     it follows every queue call and the status write.
  5. THE RECURRING CLEAR AND THE ONE RETRY (g-115-9104). A recurring goal reuses its
     id, so a close that harvests no verdict used to leave the previous occurrence's
     on the record. It now sends verify_verdict as null in the SAME batch; a one-shot
     goal's close does not. A lost store lock (write_failed) is retried once after a
     pause and any other refusal is final. The failure message tells a recurring
     goal's reader that an unwritten stamp is last run's value, not absent.
  6. THE DELIVERABLE SHA (g-378-18223). A worker close derives the sha once, from the checkout's
     own unlanded non-merge commit that names the goal, and the status write carries it
     (--commit-sha); a unit that committed nothing registers none, not its box's merge HEAD.

WHICH MUTATION REDDENS WHICH CASE (guard-2435). One mutation shows a file is not vacuous;
it cannot show that each case is load-bearing. Measured 2026-10-14 on an isolated copy of
core/ with mutation-proof-test.sh (restore byte-verified after every mutant), every case
goes red under the mutation beside it. A new case must be red under some mutation: add the
mutation here and re-run them all. (`sibling` = test_post_status_stamps_are_non_fatal.py;
cases are named by a substring of their test name.)

  mutation                                              red cases
  every queue call back to its own per-field write      in_one_rewrite, values_are_the_ones,
                                                        reducer_close, another_goal, drained_close,
                                                        could_not_write, a_200_that, unreachable_daemon,
                                                        own_writer, one_flush, 2 in sibling
  commit_sha's queue call alone back to a write         the same without reducer_close, another_goal
  outcome_class guard loses `status == completed`       not_completed (both params)
  role, harness or sha stamp loses its BODY_ROLE guard  reducer_close, another_goal (3 mutants)
  verdict goal-id comparison removed                    another_goal
  key_finding queue call deleted                        drained_close, one_flush, 2 in sibling
  harness value replaced by a literal                   values_are_the_ones
  verdict sent as text, never parsed                    values_are_the_ones, not_json, only_stamp_is_dropped
  ValueError no longer caught around that parse         not_json, only_stamp_is_dropped
  `if not fields: sys.exit(0)` removed from the flush   only_stamp_is_dropped
  refusal names every field, not the daemon's list      could_not_write
  read-back check removed (`missing = []`)              a_200_that
  unreachable-daemon fallback names removed             unreachable_daemon
  flush made fatal (`|| echo` -> `; :`)                 could_not_write, a_200_that, unreachable_daemon,
                                                        1 in sibling
  harness queue call duplicated                         one_flush

g-115-9104, measured 2026-10-25 the same way (isolated copy, restore byte-verified):

  recurring clear removed (`_VV=null` -> no-op)         recurring_close_that_harvests (both params),
                                                        checkpoint_names_another_goal, clear_does_not_depend
  clear not gated on `IS_RECURRING`                     one_shot_close_with_nothing, verdict_for_another_goal
  clear fires although a verdict was harvested          harvested_a_verdict_stamps_it
  retry guard -> never retry                            lost_store_lock_is_retried, lock_that_stays_lost
  retry guard -> always retry                           any_other_refusal_is_final (both params)
  retry pause removed (`time.sleep(2)`)                 lost_store_lock_is_retried
  recurring note dropped from the failure message       failed_flush_on_a_recurring_goal
  one-shot note dropped from the failure message        failed_flush_on_a_one_shot_goal

g-378-18223, measured 2026-12-12 the same way (a scratch copy of the tree, restore byte-verified
by mutation-partition-proof.sh; the sabotage that reddens the other new files is in theirs):

  derive line replaced by `git rev-parse HEAD`          a_worker_that_left_no_commit
  own-commit test removed from unit_deliverable_sha     a_worker_that_left_no_commit
  `--commit-sha` left off the status write              the_status_write_carries_the_sha
  flag guard -> `if true` (an empty sha is always sent)  the_status_write_carries_no_sha

No single-line mutation isolates `not_completed_clears_nothing`: it pins the `completed` guard
that the verdict block shares with its neighbours, in combination with IS_RECURRING.

Run:
  py -3 -m pytest core/scripts/tests/test_close_stamps_one_write.py -q
"""
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_goal_close_risk_tier import _extract_winpath_def  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import (  # noqa: E402
    FLUSH_HEAD, QUEUE, STATUS_WRITE, WRITER, _do_verify_body)

GOAL = "g-999-1"
STAMP_FIELDS = ("outcome_class", "key_finding", "completed_by_role", "completed_by_harness",
                "commit_sha", "verify_verdict")
WORKER_STAMPS = {"outcome_class", "completed_by_role", "completed_by_harness",
                 "commit_sha", "verify_verdict"}
VERDICT = {"q1_passed": True, "q3_scope": "integration"}
# The old path: the status write plus one rewrite per worker stamp. Measured by
# counting the writer calls the section made before  (see the module doc).
OLD_PATH_REWRITES = 6

_REGION_HEAD = "_CLOSE_STAMPS=()"
_FLUSH_IF = "if (( ${#_CLOSE_STAMPS[@]} > 0 )); then"
# No goal id in the anchor: the seed transform strips goal ids from the script's comments, and
# one opens this line, so the anchor is the rest of the line, found anywhere in it.
_REGION_END = "land the verify narrative on the GOAL RECORD."

_RT_STUB = '''\
import json, os, time


def _nap(seconds):
    # The flush pauses before its one retry. Record the pause instead of taking it, so a
    # test sees THAT it waited, and for how long, without sleeping ().
    with open(os.environ["T_LOG"], "a", encoding="utf-8") as f:
        f.write("SLEEP %s\\n" % seconds)


time.sleep = _nap


class RtError(RuntimeError):
    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def aspirations_update_goal_fields(goal_id, fields, source="world"):
    with open(os.environ["T_LOG"], "a", encoding="utf-8") as f:
        f.write("BATCH " + json.dumps({"goal": goal_id, "source": source, "fields": fields},
                                      sort_keys=True) + "\\n")
    mode = os.environ.get("T_MODE", "ok")
    with open(os.environ["T_LOG"], encoding="utf-8") as f:
        attempt = sum(1 for ln in f if ln.startswith("BATCH "))
    if mode == "lock-lost" or (mode == "lock-lost-once" and attempt == 1):
        raise RtError("daemon HTTP 500", 500, json.dumps({
            "error": "write_failed",
            "detail": "Could not acquire lock: world/aspirations.lock",
            "unwritten": sorted(fields)}))
    if mode == "bad-request":
        raise RtError("daemon HTTP 400", 400, json.dumps({
            "error": "invalid_fields",
            "detail": "verify_verdict must be a non-empty JSON object",
            "unwritten": sorted(fields)}))
    if mode == "refuse":
        raise RtError("daemon HTTP 500", 500, json.dumps({
            "error": "update_not_persisted",
            "detail": "update-goal-fields g-999-1: commit_sha did not read back as written",
            "unwritten": ["commit_sha"]}))
    if mode == "unreachable":
        raise RtError("daemon unreachable", None, None)
    goal = dict(fields)
    if mode == "silent-drop":
        goal.pop("commit_sha", None)
    return {"ok": True, "goal": goal}
'''

_PERFIELD_STUB = '#!/usr/bin/env bash\nprintf "PERFIELD %s\\n" "$*" >> "$T_LOG"\n'

_RUNTIME_STUB = 'rt_judge_provenance() { RT_JUDGE_HARNESS="$T_HARNESS"; }\n'

_LSS_STUB = ('#!/usr/bin/env bash\n'
             'if [ "${1:-}" = "read" ]; then\n'
             '  printf \'{"goal_id": "%s", "phase_progress": %s}\\n\' "$T_VV_GOAL" "$T_VV_JSON"\n'
             'fi\n')


def _lines():
    return _do_verify_body().splitlines()


def _region() -> str:
    """The stamp section of do_verify, from the queue reset to the closure-evidence block."""
    lines = _lines()
    heads = [i for i, ln in enumerate(lines) if ln.strip() == _REGION_HEAD]
    ends = [i for i, ln in enumerate(lines) if _REGION_END in ln]
    assert len(heads) == 1 and len(ends) == 1 and heads[0] < ends[0], (
        f"expected one {_REGION_HEAD!r} before one {_REGION_END!r}; found heads={heads} "
        f"ends={ends}. Re-anchor this test, do not delete it")
    return "\n".join(lines[heads[0]:ends[0]])


def _derive_block() -> str:
    """The sha derivation that sits ABOVE the status write (), extracted whole:
    from the `local` that declares it to the `fi` that closes its one `if`."""
    lines = _lines()
    heads = [i for i, ln in enumerate(lines) if ln.strip() == 'local _close_commit_sha=""']
    assert len(heads) == 1, f"expected one derivation block, found {len(heads)}; re-anchor this test"
    end = next(i for i in range(heads[0], len(lines)) if lines[i] == "    fi")
    return "\n".join(lines[heads[0]:end + 1])


def _status_write_block() -> str:
    """The status write's argv assembly: from `update_cmd=(` to the `fi` that closes the
    NOTE_STAGED branch holding the write itself."""
    lines = _lines()
    heads = [i for i, ln in enumerate(lines) if ln.strip().startswith('update_cmd=("bash"')]
    assert len(heads) == 1, f"expected one update_cmd assembly, found {len(heads)}; re-anchor this test"
    write = next(i for i in range(heads[0], len(lines))
                 if lines[i].strip() == '_write_digest "[iteration-close] status write:" '
                                        '"$GOAL_STATUS" "${update_cmd[@]}"')
    end = next(i for i in range(write, len(lines)) if lines[i].strip() == "fi")
    return "\n".join(lines[heads[0]:end + 1])


def _flush_block() -> str:
    """Only the flush: from its `if` to the end of the section."""
    region = _region().splitlines()
    starts = [i for i, ln in enumerate(region) if ln.strip() == _FLUSH_IF]
    assert len(starts) == 1, f"expected one flush `if`, found {len(starts)}; re-anchor this test"
    return "\n".join(region[starts[0]:])


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    """A throwaway repository the close derives its sha from (): one commit that
    has reached origin/main, then one of THIS unit's own that has not. It names the goal,
    which is how the close tells the unit's work from whatever else sits on the box."""
    root = tmp_path_factory.mktemp("close-stamps-repo")
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "commit", "-q", "--allow-empty", "-m", f"fix({GOAL}): this unit's own change")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def merge_head_repo(tmp_path_factory):
    """The  shape: HEAD is a LOCAL merge of origin/main, and the one unlanded
    non-merge commit under it belongs to another unit. This unit committed nothing."""
    root = tmp_path_factory.mktemp("close-stamps-merge-head")
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    _git(root, "branch", "-m", "trunk")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "commit", "-q", "--allow-empty", "-m", "chore(g-111-1): another unit's work")
    _git(root, "checkout", "-q", "-b", "side", "refs/remotes/origin/main")
    _git(root, "commit", "-q", "--allow-empty", "-m", "upstream change")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "checkout", "-q", "trunk")
    _git(root, "merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main'",
         "refs/remotes/origin/main")
    return root, _git(root, "rev-parse", "HEAD")


def _sandbox(tmp_path: Path):
    scripts = tmp_path / "scripts"
    core_scripts = tmp_path / "core" / "scripts"
    scripts.mkdir()
    core_scripts.mkdir(parents=True)
    (scripts / "_rt.py").write_text(_RT_STUB, encoding="utf-8")
    # Real bytes, not a stand-in: the section derives its sha by running this module.
    (scripts / "_delivery_gate.py").write_text(
        (Path(__file__).resolve().parents[1] / "_delivery_gate.py").read_text(encoding="utf-8"),
        encoding="utf-8")
    (scripts / "aspirations-update-goal.sh").write_text(_PERFIELD_STUB, encoding="utf-8")
    (scripts / "_runtime.sh").write_text(_RUNTIME_STUB, encoding="utf-8")
    (core_scripts / "loop-state-save.sh").write_text(_LSS_STUB, encoding="utf-8")
    return scripts, tmp_path / "core"


def _run(tmp_path: Path, body: str, preamble: str, **env):
    """Run `body` as do_verify would, under `set -euo pipefail`, inputs through the env."""
    scripts, core = _sandbox(tmp_path)
    log = tmp_path / "rewrites.log"
    harness = "\n".join([
        "set -euo pipefail",
        _extract_winpath_def(),
        _extract("_queue_close_stamp"),
        '_append_recent_completion() { printf "APPEND %s\\n" "$1" >> "$T_LOG"; }',
        # : do_verify now calls _repair_utilization_pending (guarded on
        # BODY_ROLE=worker + completed) inside the extracted stamp region. The sandbox
        # has no helper, so stub it silently: these tests count STORE REWRITES and the
        # repair is not one; the call's presence is pinned structurally in
        # test_utilization_repair_ordering.py.
        '_repair_utilization_pending() { return 0; }',
        f"SCRIPT_DIR={shlex.quote(scripts.as_posix())}",
        f"CORE_ROOT={shlex.quote(core.as_posix())}",
        "IS_RECURRING=false",  # do_verify declares it before the stamps; a preamble may override
        preamble,
        "do_verify_frag() {",
        body,
        "}",
        "do_verify_frag",
        'echo "AFTER"',
    ])
    full_env = {k: v for k, v in os.environ.items() if k != "BODY_ROLE"}
    full_env.update({"T_LOG": str(log), "T_HARNESS": "claude-code", "T_MODE": "ok",
                     "T_VV_GOAL": GOAL, "T_VV_JSON": json.dumps(VERDICT)})
    full_env.update(env)
    # From a file: the harness is about 14 KB, over the 8,186 characters a Windows
    # `bash -c` argument can carry ().
    p = run_bash_text(harness, capture_output=True, text=True, timeout=60, env=full_env)
    records = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return p, records


def _close(tmp_path, repo, *, status="completed", role="worker", drain="", key_finding="",
           recurring=False, **env):
    root, _sha = repo
    preamble = "\n".join([
        f'GOAL_ID="{GOAL}"; SOURCE="world"; OUTCOME="deep"; GOAL_STATUS="$T_STATUS"',
        'DRAIN="$T_DRAIN"; KEY_FINDING="$T_KF"; IS_RECURRING="$T_RECURRING"',
        f"PROJECT_ROOT={shlex.quote(root.as_posix())}",
        'if [ -n "$T_ROLE" ]; then BODY_ROLE="$T_ROLE"; fi',
    ])
    return _run(tmp_path, _derive_block() + "\n" + _region(), preamble,
                T_STATUS=status, T_ROLE=role,
                T_DRAIN=drain, T_KF=key_finding,
                T_RECURRING="true" if recurring else "false", **env)


def _kinds(records):
    return [r.split(" ", 1)[0] for r in records]


def _batch(records):
    (rec,) = [r for r in records if r.startswith("BATCH ")]
    return json.loads(rec[len("BATCH "):])


# ─── 1. the count ─────────────────────────────────────────────────────────

def test_a_worker_closes_its_stamps_in_one_rewrite_where_the_old_path_made_five(tmp_path, repo):
    p, records = _close(tmp_path, repo)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stdout + p.stderr
    assert _kinds(records) == ["BATCH"], (
        f"a worker close's stamps made {len(records)} store rewrite(s): {_kinds(records)}. "
        f"The target is ONE batch call and no per-field call (g-374-495)")
    batch = _batch(records)
    assert set(batch["fields"]) == WORKER_STAMPS
    assert batch["goal"] == GOAL and batch["source"] == "world"
    status_writes = sum(1 for ln in _lines()
                        if STATUS_WRITE in ln and not ln.strip().startswith("#"))
    assert status_writes == 1, "do_verify must write the status exactly once"
    assert status_writes + len(records) == 2 < OLD_PATH_REWRITES


def test_the_values_are_the_ones_the_guards_decide(tmp_path, repo):
    _p, records = _close(tmp_path, repo)
    fields = _batch(records)["fields"]
    assert fields["outcome_class"] == "deep"
    assert fields["completed_by_role"] == "worker"
    assert fields["completed_by_harness"] == "claude-code"
    assert fields["commit_sha"] == repo[1] and re.fullmatch(r"[0-9a-f]{40}", fields["commit_sha"])
    assert fields["verify_verdict"] == VERDICT, "the verdict must arrive as a JSON object"


def test_a_worker_that_left_no_commit_of_its_own_registers_no_sha(tmp_path, merge_head_repo):
    """, settled by . HEAD here is a local merge of origin/main and the
    only unlanded non-merge commit under it is another unit's. The close used to register that
    merge head as this goal's deliverable; the delivery gate then read it as stranded work and
    held the goal's dependents behind commits that were never theirs to wait for."""
    p, records = _close(tmp_path, merge_head_repo)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stdout + p.stderr
    fields = _batch(records)["fields"]
    assert "commit_sha" not in fields, f"registered {fields.get('commit_sha')} for a unit with no commit"
    assert set(fields) == WORKER_STAMPS - {"commit_sha"}, "the other stamps must still land"


def _status_write(tmp_path, sha):
    """Run the REAL argv assembly of the status write with the derived sha as given."""
    preamble = "\n".join([
        f'GOAL_ID="{GOAL}"; SOURCE="world"; GOAL_STATUS="completed"',
        'OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_RESIDUAL=""',
        'OUTCOME_NOTE_FILE=""; NOTE_STAGED=0',
        '_close_commit_sha="$T_SHA"',
        '_write_digest() { printf "STATUSWRITE %s\\n" "$*" >> "$T_LOG"; }',
    ])
    p, records = _run(tmp_path, _status_write_block(), preamble, T_SHA=sha)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stdout + p.stderr
    (rec,) = [r for r in records if r.startswith("STATUSWRITE ")]
    return rec


def test_the_status_write_carries_the_sha_the_close_derived(tmp_path):
    """ outcome 1, the call-shape half: the sha is IN the status write's argv, because
    the stamp queued after it is flushed too late for the gate that runs inside that write."""
    sha = "a1b2c3d" + "0" * 33
    rec = _status_write(tmp_path, sha)
    assert rec.endswith(f"{GOAL} status completed --commit-sha {sha}"), rec


def test_the_status_write_carries_no_sha_when_the_close_derived_none(tmp_path):
    rec = _status_write(tmp_path, "")
    assert "--commit-sha" not in rec and rec.endswith(f"{GOAL} status completed"), rec


def test_a_reducer_close_stamps_the_outcome_and_the_verdict_and_never_writes_more_than_once(
        tmp_path, repo):
    p, records = _close(tmp_path, repo, role="")
    assert p.returncode == 0, p.stderr
    assert _kinds(records) == ["BATCH"]
    assert set(_batch(records)["fields"]) == {"outcome_class", "verify_verdict"}


def test_a_verdict_for_another_goal_is_not_stamped(tmp_path, repo):
    _p, records = _close(tmp_path, repo, role="", T_VV_GOAL="g-000-0")
    assert _kinds(records) == ["BATCH"]
    assert set(_batch(records)["fields"]) == {"outcome_class"}


@pytest.mark.parametrize("status", ["blocked", "skipped"])
def test_a_close_that_is_not_completed_makes_no_write_at_all(tmp_path, repo, status):
    p, records = _close(tmp_path, repo, status=status)
    assert p.returncode == 0 and records == [], records


def test_a_drained_close_carries_its_finding_verbatim_in_the_same_write(tmp_path, repo):
    finding = 'C:\\new\\path "quoted" {braces}\nsecond line'
    p, records = _close(tmp_path, repo, drain="true", key_finding=finding)
    assert p.returncode == 0, p.stderr
    assert _kinds(records).count("BATCH") == 1 and "PERFIELD" not in _kinds(records)
    assert _batch(records)["fields"]["key_finding"] == finding
    assert _kinds(records).count("APPEND") == 1, "the team-state row is still written in place"


# ─── 2. the failure surface ───────────────────────────────────────────────

def test_a_field_the_daemon_could_not_write_is_named_and_the_close_goes_on(tmp_path, repo):
    p, records = _close(tmp_path, repo, T_MODE="refuse")
    assert p.returncode == 0 and "AFTER" in p.stdout, "a failed stamp aborted the close"
    assert f"close stamps NOT written for {GOAL}: commit_sha --" in p.stderr, p.stderr
    assert f"close stamps failed for {GOAL} (non-fatal" in p.stderr
    assert _kinds(records) == ["BATCH"], "a refusal must not fall back to per-field writes"


def test_a_200_that_does_not_carry_a_field_is_named_too(tmp_path, repo):
    p, _records = _close(tmp_path, repo, T_MODE="silent-drop")
    assert p.returncode == 0 and "AFTER" in p.stdout
    assert f"close stamps NOT confirmed for {GOAL}: commit_sha" in p.stderr, p.stderr


def test_an_unreachable_daemon_names_every_stamp_and_the_close_goes_on(tmp_path, repo):
    p, _records = _close(tmp_path, repo, T_MODE="unreachable")
    assert p.returncode == 0 and "AFTER" in p.stdout
    assert f"close stamps NOT written for {GOAL}: " + ", ".join(sorted(WORKER_STAMPS)) in p.stderr


def test_a_verdict_that_is_not_json_is_dropped_by_name_and_the_rest_still_land(tmp_path):
    flush = _flush_block()
    preamble = "\n".join([f'GOAL_ID="{GOAL}"; SOURCE="world"',
                          "_CLOSE_STAMPS=(verify_verdict 'not json' outcome_class deep)"])
    p, records = _run(tmp_path, flush, preamble)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stderr
    assert f"verify_verdict is not JSON, dropped for {GOAL}" in p.stderr
    assert _batch(records)["fields"] == {"outcome_class": "deep"}


def test_a_queue_whose_only_stamp_is_dropped_calls_nothing(tmp_path):
    """The flush's own empty-fields exit. The shell-side `(( n > 0 ))` cannot cover
    it: the queue is NOT empty here, yet nothing survives the verdict drop, and the
    daemon answers an empty `fields` with 400 invalid_body -- a spurious "NOT
    written" warning on every close that queued only a bad verdict. (A literally
    empty queue is the shell guard's case; the Python exit makes that guard
    redundant, so no test can tell it from a missing one.)"""
    preamble = "\n".join([f'GOAL_ID="{GOAL}"; SOURCE="world"',
                          "_CLOSE_STAMPS=(verify_verdict 'not json')"])
    p, records = _run(tmp_path, _flush_block(), preamble)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stderr
    assert f"verify_verdict is not JSON, dropped for {GOAL}" in p.stderr
    assert records == [], records


# ─── 3. the static shape ──────────────────────────────────────────────────

def test_no_stamp_keeps_a_writer_of_its_own():
    own = [(f, ln.strip()) for ln in _lines() if not ln.strip().startswith("#")
           for f in STAMP_FIELDS if f in ln and WRITER in ln]
    assert not own, (
        f"{own}: a stamp is written by its own {WRITER} call again, one more store "
        f"rewrite per close (g-374-495)")


def test_one_flush_follows_every_queue_call_and_the_status_write():
    lines = _lines()
    flushes = [i for i, ln in enumerate(lines) if FLUSH_HEAD in ln]
    assert len(flushes) == 1, f"expected exactly one flush of the queued stamps, found {len(flushes)}"
    queued = {f: [i for i, ln in enumerate(lines)
                  if f in ln and QUEUE in ln and not ln.strip().startswith("#")]
              for f in STAMP_FIELDS}
    assert all(len(v) == 1 for v in queued.values()), queued
    status = next(i for i, ln in enumerate(lines)
                  if STATUS_WRITE in ln and not ln.strip().startswith("#"))
    assert status < min(v[0] for v in queued.values()), "a stamp is queued before the status write"
    assert max(v[0] for v in queued.values()) < flushes[0], "the flush runs before the last stamp is queued"


# ─── 4. a recurring goal that harvests nothing, and the one retry () ─

def _fields(records):
    return _batch(records)["fields"]


def _batches(records):
    return [json.loads(r[len("BATCH "):]) for r in records if r.startswith("BATCH ")]


@pytest.mark.parametrize("empty", ["{}", "null"])
def test_a_recurring_close_that_harvests_no_verdict_clears_the_previous_one(tmp_path, repo, empty):
    """A recurring goal reuses its id, so the goal-id match cannot tell this occurrence from
    the last. A close that ran no verify used to stamp nothing and leave LAST run's verdict on
    the record. It now sends null, in the same one write."""
    p, records = _close(tmp_path, repo, recurring=True, T_VV_JSON=empty)
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stderr
    assert _kinds(records) == ["BATCH"], "the clear must ride the one flush, not add a rewrite"
    fields = _fields(records)
    assert "verify_verdict" in fields and fields["verify_verdict"] is None, fields
    assert set(fields) == WORKER_STAMPS


def test_a_recurring_close_whose_checkpoint_names_another_goal_clears_too(tmp_path, repo):
    _p, records = _close(tmp_path, repo, recurring=True, T_VV_GOAL="g-000-0")
    assert _kinds(records) == ["BATCH"]
    assert _fields(records)["verify_verdict"] is None


def test_a_recurring_close_that_harvested_a_verdict_stamps_it_and_does_not_clear(tmp_path, repo):
    _p, records = _close(tmp_path, repo, recurring=True)
    assert _fields(records)["verify_verdict"] == VERDICT


def test_a_one_shot_close_with_nothing_to_harvest_leaves_the_field_alone(tmp_path, repo):
    """The complement: absent already means absent on a goal that closes once, and a null
    written onto every such record would add a key nobody asked for."""
    _p, records = _close(tmp_path, repo, recurring=False, T_VV_JSON="{}")
    assert "verify_verdict" not in _fields(records)


def test_the_clear_does_not_depend_on_who_closes(tmp_path, repo):
    p, records = _close(tmp_path, repo, role="", recurring=True, T_VV_JSON="{}")
    assert p.returncode == 0, p.stderr
    assert _fields(records) == {"outcome_class": "deep", "verify_verdict": None}


@pytest.mark.parametrize("status", ["blocked", "skipped"])
def test_a_recurring_close_that_is_not_completed_clears_nothing(tmp_path, repo, status):
    p, records = _close(tmp_path, repo, status=status, recurring=True, T_VV_JSON="{}")
    assert p.returncode == 0 and records == [], records


def test_a_failed_flush_on_a_recurring_goal_says_the_old_value_stays(tmp_path, repo):
    """The old message told every reader "an unwritten stamp stays absent", which is false for
    a recurring goal: the record keeps the PREVIOUS occurrence's value, and the message was
    the one place a reader would have learned to doubt it."""
    p, _records = _close(tmp_path, repo, recurring=True, T_MODE="refuse")
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stderr
    assert f"close stamps failed for {GOAL} (non-fatal" in p.stderr
    assert f"{GOAL} is RECURRING, so an unwritten stamp is NOT absent" in p.stderr, p.stderr
    assert "PREVIOUS occurrence" in p.stderr and "guard-6077" in p.stderr
    assert "stays absent" not in p.stderr


def test_a_failed_flush_on_a_one_shot_goal_still_says_absent(tmp_path, repo):
    p, _records = _close(tmp_path, repo, recurring=False, T_MODE="refuse")
    assert "an unwritten stamp stays absent = unknown" in p.stderr, p.stderr
    assert "RECURRING" not in p.stderr


def test_a_lost_store_lock_is_retried_once_after_a_pause_and_the_stamps_land(tmp_path, repo):
    p, records = _close(tmp_path, repo, T_MODE="lock-lost-once")
    assert p.returncode == 0 and "AFTER" in p.stdout, p.stderr
    assert _kinds(records) == ["BATCH", "SLEEP", "BATCH"], _kinds(records)
    assert "NOT written" not in p.stderr and "stamps failed" not in p.stderr, p.stderr
    first, second = _batches(records)
    assert first == second, "the retry must send the same batch, not a different one"
    assert 0 < float(records[1].split()[1]) <= 10, "the retry waits, and not for long"


def test_a_lock_that_stays_lost_gets_exactly_one_retry_and_is_then_named(tmp_path, repo):
    p, records = _close(tmp_path, repo, T_MODE="lock-lost")
    assert p.returncode == 0 and "AFTER" in p.stdout, "a lost lock aborted the close"
    assert _kinds(records) == ["BATCH", "SLEEP", "BATCH"], _kinds(records)
    assert f"close stamps NOT written for {GOAL}: " in p.stderr
    assert "Could not acquire lock" in p.stderr, p.stderr
    assert f"close stamps failed for {GOAL} (non-fatal" in p.stderr


@pytest.mark.parametrize("mode", ["refuse", "bad-request"])
def test_any_other_refusal_is_final_and_is_not_retried(tmp_path, repo, mode):
    """A 400 or a failed read-back would repeat, so waiting and sending it again only delays
    the message. Only write_failed (the lock) is worth a second try."""
    p, records = _close(tmp_path, repo, T_MODE=mode)
    assert p.returncode == 0 and "AFTER" in p.stdout
    assert _kinds(records) == ["BATCH"], _kinds(records)
