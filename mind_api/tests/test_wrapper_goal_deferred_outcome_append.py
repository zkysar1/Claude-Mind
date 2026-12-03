"""End-to-end test for goal-deferred-outcome-append.sh against a real daemon ().

The writer sends {"append": <entry>} through aspirations-update-goal.sh and the daemon composes the
list under the goal lock. This file runs the real chain (goal-deferred-outcome-append.sh ->
aspirations-update-goal.sh and aspirations-query.sh -> daemon) against a seeded carrier and reads the
field back from the fixture's aspirations.jsonl, never from the script's own reply. The verification
branches that a healthy daemon cannot reach (a lagging read, a failed write that landed) are pinned
with a stubbed store in core/scripts/tests/test_goal_deferred_outcome_append.py.

Strategy as in test_wrapper_goal_field_append.py: running_daemon spawns a daemon in a tmp project_root
and RT_DIR points the wrappers at it.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from mind_api.tests.test_wrapper_aspirations_update_goal import _read_goal, _seed_goal
from mind_api.tests.test_wrapper_aspirations_update_goal import _run as _update

REPO_ROOT = Path(__file__).resolve().parents[2]
APPEND_WRAPPER = REPO_ROOT / "core" / "scripts" / "goal-deferred-outcome-append.sh"
FROM = "g-377-07"
TEXT = "the live run reads the withhold line"
ANSWER_KEYS = {"disposition", "evidence", "re_deferred_to", "addressed_at", "addressed_by"}


def _env(project_root: Path) -> dict:
    env = os.environ.copy()
    env["MIND_AGENT"] = "alpha"
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(project_root / "mind_api" / "state")
    # The script resolves a world at import: give it the fixture daemon's, so a box with none configured reads the same.
    env["MIND_WORLD"] = (project_root / "world").as_posix()
    env["MIND_META"] = (project_root / "meta").as_posix()
    env.pop("MIND_SID", None)  # not a worker Body
    return env


def _append(project_root: Path, carrier: str, *args: str, stdin: str | None = None):
    proc = subprocess.run(
        [shutil.which("bash") or "bash", APPEND_WRAPPER.as_posix(), carrier, *args],
        env=_env(project_root), input=stdin, capture_output=True, text=True, check=False, timeout=120,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _flags(from_goal: str = FROM, index: int | None = 2, text: str = TEXT):
    flags = ["--from-goal", from_goal]
    if index is not None:
        flags += ["--outcome-index", str(index)]
    return flags + ["--text", text]


def _stored(project_root: Path, carrier: str):
    return (_read_goal(project_root, carrier) or {}).get("deferred_outcomes")


def test_a_deferral_lands_and_the_reply_names_what_landed(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    rc, out, err = _append(project_root, carrier, *_flags())
    assert rc == 0, f"exit {rc}: stderr={err}"
    reply = json.loads(out)
    assert reply["ok"] is True and reply["changed"] is True
    assert reply["goal_id"] == carrier and reply["field"] == "deferred_outcomes" and reply["entry_count"] == 1
    assert reply["confirm_read"].startswith("agreed"), reply["confirm_read"]
    stored = _stored(project_root, carrier)
    assert stored == [reply["entry"]]
    entry = stored[0]
    assert (entry["from_goal"], entry["outcome_index"], entry["text"], entry["deferred_by"]) == (FROM, 2, TEXT, "alpha")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", entry["deferred_at"]), entry["deferred_at"]
    assert not (set(entry) & ANSWER_KEYS), "a new entry carries no answer"


def test_who_and_when_can_be_stated(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    rc, _, err = _append(project_root, carrier, *_flags(), "--deferred-by", "bravo",
                         "--deferred-at", "2026-11-24T10:00:00")
    assert rc == 0, err
    entry = _stored(project_root, carrier)[0]
    assert (entry["deferred_by"], entry["deferred_at"]) == ("bravo", "2026-11-24T10:00:00")


def test_an_entry_without_an_outcome_index_is_keyed_by_its_text(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    assert _append(project_root, carrier, *_flags(index=None))[0] == 0
    assert "outcome_index" not in _stored(project_root, carrier)[0]
    rc, _, err = _append(project_root, carrier, *_flags(index=None, text="reworded"))  # another outcome
    assert rc == 0, err
    rc, _, err = _append(project_root, carrier, *_flags(index=None))  # the same text again
    assert rc == 5 and "already holds an entry from g-377-07 (this text)" in err, err
    assert len(_stored(project_root, carrier)) == 2


HARD_TEXT = ('line one: "quoted" and \'single\', a $(date) and ' + "\x60backticks\x60" +
             ', a back\\slash, \u00fcn\u00efcode \u2713\n\nline three')


def test_text_from_a_file_arrives_byte_exact(running_daemon, tmp_path):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    payload = tmp_path / "g-115-15631-outcome.txt"
    payload.write_bytes((HARD_TEXT + "\n").encode("utf-8"))
    rc, _, err = _append(project_root, carrier, "--from-goal", FROM, "--text-file", str(payload))
    assert rc == 0, err
    assert _stored(project_root, carrier)[0]["text"] == HARD_TEXT  # the trailing newline is not part of it


@pytest.mark.skipif(os.name != "nt", reason="the /c/... argument shape exists only under Git Bash on Windows")
def test_text_from_a_file_given_as_an_msys_path_is_read(running_daemon, tmp_path):
    # _env sets MSYS_NO_PATHCONV=1, the shape the loop runs in, so Git Bash hands python the /c/...
    # spelling unconverted and Windows python alone would read it as C:\c\... (rb-12388).
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    payload = tmp_path / "g-115-15631-outcome.txt"
    payload.write_bytes((TEXT + "\n").encode("utf-8"))
    drive, rest = os.path.splitdrive(str(payload.resolve()))
    msys = "/" + drive.rstrip(":").lower() + rest.replace("\\", "/")
    rc, _, err = _append(project_root, carrier, "--from-goal", FROM, "--text-file", msys)
    assert rc == 0, f"exit {rc}: {err}"
    assert _stored(project_root, carrier)[0]["text"] == TEXT


def test_text_from_stdin_arrives_byte_exact(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    rc, _, err = _append(project_root, carrier, "--from-goal", FROM, "--text-stdin", stdin=HARD_TEXT)
    assert rc == 0, err
    assert _stored(project_root, carrier)[0]["text"] == HARD_TEXT


@pytest.mark.parametrize("flags, fragment", [
    (["--from-goal", "not-a-goal", "--text", TEXT], "not a goal id"),
    (["--from-goal", FROM, "--outcome-index", "0", "--text", TEXT], "1-based integer"),
    (["--from-goal", FROM, "--text", "   "], "text is missing or empty"),
    (["--from-goal", FROM, "--deferred-by", " ", "--text", TEXT], "deferred_by is missing or empty"),
])
def test_a_malformed_entry_is_refused_and_nothing_is_written(running_daemon, flags, fragment):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    rc, out, err = _append(project_root, carrier, *flags)
    assert rc == 5, f"exit {rc}: {err}"
    assert fragment in err and "nothing was written" in err, err
    assert _stored(project_root, carrier) is None
    assert _append(project_root, carrier, *_flags())[0] == 0  # control: the same carrier takes a good entry


def test_a_repeat_is_refused_and_nothing_is_written(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    assert _append(project_root, carrier, *_flags())[0] == 0
    held = _stored(project_root, carrier)
    rc, out, err = _append(project_root, carrier, *_flags(text="reworded"), "--deferred-by", "bravo")
    assert rc == 5, f"exit {rc}: {err}"
    assert "already holds an entry from g-377-07 (outcome 2)" in err and "nothing was written" in err, err
    assert _stored(project_root, carrier) == held
    assert _append(project_root, carrier, *_flags(index=3))[0] == 0  # control: another outcome of that goal
    assert len(_stored(project_root, carrier)) == 2


def test_an_unknown_or_abbreviated_flag_is_refused_before_anything_is_written(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    for bad in (["--bogus", "x"], ["--deferred", "bravo"]):  # the second abbreviates --deferred-by
        rc, _, err = _append(project_root, carrier, *_flags(), *bad)
        assert rc == 2, f"{bad}: exit {rc}: {err}"
    rc, _, err = _append(project_root, carrier, *_flags(), "--text-file", "x.txt")  # two text sources
    assert rc == 2, err
    assert _stored(project_root, carrier) is None
    assert _append(project_root, carrier, *_flags())[0] == 0  # control: no bad flag


def test_a_first_argument_that_is_not_a_goal_id_is_a_usage_error(running_daemon):
    project_root, _ = running_daemon
    rc, _, err = _append(project_root, "not-a-goal", *_flags())
    assert rc == 2 and "is not a goal id" in err, err


def test_a_carrier_nothing_has_is_a_failed_write(running_daemon):
    project_root, _ = running_daemon
    rc, _, err = _append(project_root, "g-999-99", *_flags())
    assert rc == 6 and "goal_not_found" in err, f"exit {rc}: {err}"


def test_a_carrier_in_the_agent_queue_is_written_there(running_daemon):
    project_root, port = running_daemon
    qs = urllib.parse.urlencode({"asp_id": "asp-100", "source": "agent"})
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add-goal?{qs}", method="POST",
        data=json.dumps({"id": "g-100-70", "title": "Agent-queue carrier", "status": "pending",
                         "origin_signal": "user_directive"}).encode("utf-8"))
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
    rc, _, err = _append(project_root, "g-100-70", *_flags(), "--source", "agent")
    assert rc == 0, err
    agent_file = project_root / "agents" / "alpha" / "aspirations.jsonl"
    goals = [g for line in agent_file.read_text(encoding="utf-8").splitlines() if line.strip()
             for g in json.loads(line).get("goals", [])]
    assert [g["deferred_outcomes"][0]["text"] for g in goals if g["id"] == "g-100-70"] == [TEXT]


def test_a_daemon_without_the_append_form_refuses_loudly_and_writes_nothing(running_daemon, monkeypatch):
    # A daemon started before  hands {"append": ...} to the whole-list check. The writer must say
    # so, and must not have written anything.
    from mind_api.src.endpoints import aspirations_write
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    monkeypatch.setattr(aspirations_write, "_deferred_outcomes_resolve_append", lambda value, stored: (value, []))
    rc, _, err = _append(project_root, carrier, *_flags())
    assert rc == 5, f"exit {rc}: {err}"
    assert "predates the append form" in err and "mind-api-start.sh --restart" in err, err
    assert _stored(project_root, carrier) is None
    monkeypatch.undo()
    assert _append(project_root, carrier, *_flags())[0] == 0  # control: the daemon that has the form


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_appends_both_land_in_either_order(running_daemon, order):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    pair = [_flags(from_goal="g-377-10"), _flags(from_goal="g-377-11")]
    for i in order:
        assert _append(project_root, carrier, *pair[i])[0] == 0
    assert [e["from_goal"] for e in _stored(project_root, carrier)] == [pair[i][1] for i in order]


def _together(project_root: Path, carrier: str, argsets):
    """Start every append at the same instant, one thread and one process each; (rc, out, err) per set."""
    barrier = threading.Barrier(len(argsets))
    results = [None] * len(argsets)

    def go(i, args):
        barrier.wait()
        results[i] = _append(project_root, carrier, *args)

    threads = [threading.Thread(target=go, args=(i, a)) for i, a in enumerate(argsets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
    return results


def test_appenders_that_arrive_together_all_land(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    argsets = [_flags(from_goal=f"g-377-{n}") for n in range(10, 15)]
    results = _together(project_root, carrier, argsets)
    assert [r[0] for r in results] == [0] * 5, [r[2] for r in results]
    stored = _stored(project_root, carrier)
    assert sorted(e["from_goal"] for e in stored) == [f"g-377-{n}" for n in range(10, 15)]
    assert len(stored) == 5, "an entry landed twice or an append overwrote another"


def test_one_obligation_appended_by_several_writers_at_once_lands_exactly_once(running_daemon):
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    argsets = [_flags() + ["--deferred-by", f"agent-{n}"] for n in range(4)]
    results = _together(project_root, carrier, argsets)
    assert sorted(r[0] for r in results) == [0, 5, 5, 5], [r[2] for r in results]
    assert len(_stored(project_root, carrier)) == 1


def _preflight_line(project_root: Path, carrier: str) -> dict:
    """The verify pre-flight's deferred-outcomes line, read through the real per-goal query against the fixture daemon."""
    spec = importlib.util.spec_from_file_location("verify_preflight", REPO_ROOT / "core" / "scripts" / "verify-preflight.py")
    vp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vp)

    def run(argv, stdin=None):
        proc = subprocess.run(argv, input=stdin, capture_output=True, text=True, env=_env(project_root),
                              cwd=str(REPO_ROOT), timeout=120)
        return proc.returncode, proc.stdout, proc.stderr

    return vp.check_deferred_outcomes(carrier, "world", run)


def test_the_preflight_line_reads_what_the_append_script_stored(running_daemon):
    """The whole chain: append script -> daemon -> the per-goal query the verify pre-flight reads.
    The line is FAIL while the entry has no disposition and PASS once it has one (g-115-15631)."""
    project_root, port = running_daemon
    carrier = _seed_goal(project_root, port)
    assert _preflight_line(project_root, carrier)["state"] == "SKIPPED"  # no entry yet: the read works and finds none
    assert _append(project_root, carrier, *_flags())[0] == 0
    d = _preflight_line(project_root, carrier)
    assert d["state"] == "FAIL", d
    assert d["findings"] == [f'entry 1: from {FROM} outcome 2: no disposition yet. "{TEXT}"']
    answered = [{**_stored(project_root, carrier)[0], "disposition": "met", "evidence": "measured. Source: the run log"}]
    rc, _out, err = _update(["--source", "world", "--value-stdin", carrier, "deferred_outcomes"],
                            project_root=project_root, stdin=json.dumps(answered))
    assert rc == 0, err
    d = _preflight_line(project_root, carrier)
    assert (d["state"], d["data"]) == ("PASS", {"entries": 1, "unaddressed": 0}), d
