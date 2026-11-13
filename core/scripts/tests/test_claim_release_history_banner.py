"""test_claim_release_history_banner.py -- the claim banner tells the claimer a
goal's put-back history (g-374-85).

Bug shape: a goal's `release_negatives` (who put it back, how often, why) rides
the claim response, but nothing printed it, so a claimer arrived without its
history unless it happened to read that field (guard-6100). The claim banner in
`aspirations-claim.sh` already surfaces the notes; this pins the release-history
line that rides the same block.

What this pins:
  * the banner prints the count, the kind mix, the agent and box spread and the
    NEWEST entry (by `at`, not by position), plus a diagnosis line from 3 up;
  * it is silent where there is no history, and fails open on malformed entries;
  * stdout stays empty -- it is the goal JSON every caller parses (guard-3189);
  * the block survives bash. The REAL snippet is cut out of the script and run
    through bash exactly as the script runs it, because one stray double quote,
    dollar sign, backtick or backslash inside the double-quoted `-c` string
    truncates the code silently with exit 0 and empty output (rb-3607);
  * the line reaches the caller through the REAL claim (TestThroughTheRealClaim):
    the whole wrapper in test_claim_closed_pipe_effects' stub tree, where the
    banner runs inside _post_claim_effects and _claim_emit prints what that
    captured, so a wiring change that drops the line shows up there and not in
    the snippet tests.

The mutation control is in-memory (no file is ever sabotaged): the sabotaged
text must lose the banner, which proves the positive assertions can go red. The
same control runs through the real claim.

Run: py -3 -m pytest core/scripts/tests/test_claim_release_history_banner.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import BASH  # noqa: E402
from test_claim_closed_pipe_effects import GOAL, LAUNCHER, _tree  # noqa: E402  (imported, not copied: a second stub set would drift)

if " " in sys.executable:  # the snippet word-splits $(rt_python_launcher), as production does
    pytest.skip("interpreter path contains a space", allow_module_level=True)

CLAIM_SH = CORE_SCRIPTS / "aspirations-claim.sh"
ANCHOR = "FIELDS = ('description', 'progress_note', 'outcome_note')"
OPEN = "printf '%s' \"$response\" | $(rt_python_launcher) -c \""
CLOSE = '\n" || true'
HOSTILE = ('"', "$", "`", "\\")


def extract_snippet(text: str) -> str:
    """The banner's shell snippet: from its printf line through the closing quote."""
    anchor = text.index(ANCHOR)
    start = text.rindex(OPEN, 0, anchor)
    end = text.index(CLOSE, anchor) + len(CLOSE)
    return text[start:end]


def run_snippet(snippet: str, goal: dict):
    script = 'rt_python_launcher() { echo "$PYBIN"; }\nresponse="$RESP"\n' + snippet + "\n"
    env = dict(os.environ, RESP=json.dumps({"goal": goal}), PYBIN=sys.executable)
    p = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert p.stdout == "", "the banner must never write to stdout (it is the goal JSON)"
    return p.returncode, p.stderr


def banner(goal: dict) -> str:
    rc, err = run_snippet(extract_snippet(CLAIM_SH.read_text(encoding="utf-8")), goal)
    assert rc == 0, err
    return err


def entry(agent="alpha", box="cc-01", kind="progress", reason="did a part", hours_ago=2.0, **extra):
    at = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"agent": agent, "box": box, "kind": kind, "reason": reason, "at": at, **extra}


def goal(negatives=None, **fields):
    g = {"goal_id": "g-test-1", "description": "d"}
    if negatives is not None:
        g["release_negatives"] = negatives
    g.update(fields)
    return g


def without_the_block(text: str) -> str:
    """The wrapper text with the release-history block cut out (in memory only)."""
    end = "pass                             # fail-open: a banner must never cost a claim\n"
    start = text.index("try:\n    rn = g.get('release_negatives')")
    gutted = text[:start] + text[text.index(end, start) + len(end):]
    assert gutted != text
    return gutted


def claim(tmp_path, record: dict, text: str | None = None):
    """One claim of GOAL through the REAL wrapper, in test_claim_closed_pipe_effects'
    tree: the wrapper beside the real helpers it sources, a stub _runtime.sh whose
    rt_call answers with `record`, and stub effect scripts. -> (proc, logs dir)."""
    wrapper = _tree(tmp_path, text if text is not None else CLAIM_SH.read_text(encoding="utf-8"))
    logs = tmp_path / "logs"
    logs.mkdir()
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"ok": True, "goal": dict(
        {"id": GOAL, "title": "T", "claimed_by": "alpha"}, **record)}), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha",
        "STORAGE_BACKEND": "local",
        "STUB_LAUNCHER": LAUNCHER,
        "STUB_REPLY": str(reply),
        "STUB_FIRST_RC": "",
        "STUB_COUNT": str(tmp_path / "calls"),
        "LOG_DIR": str(logs),
        "PULL_PAD": "0",
    })
    proc = subprocess.run([BASH, str(wrapper), GOAL], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path), env=env)
    return proc, logs


def test_snippet_has_no_bash_hostile_characters():
    snippet = extract_snippet(CLAIM_SH.read_text(encoding="utf-8"))
    body = snippet[len(OPEN):-len(CLOSE)]
    assert body.lstrip("\n").startswith("import json, sys")
    assert [c for c in HOSTILE if c in body] == []


def test_silent_without_history():
    assert banner(goal()) == ""
    assert banner(goal([])) == ""
    assert banner(goal("oops")) == ""


def test_banner_reports_count_mix_spread_and_newest_by_time():
    negatives = [
        entry("alpha", "b1", "progress", "first", 50),
        entry("echo", "b3", None, "newest reason text", 1.5),  # newest, deliberately mid-list
        entry("bravo", "b2", "role", "second", 30),
        entry("alpha", "b1", "progress", "third", 10),
    ]
    err = banner(goal(negatives))
    assert "PUT BACK 4 TIME(S)" in err
    assert "progress 2" in err and "role 1" in err and "untyped 1" in err
    assert "3 agent(s), 3 box(es)" in err
    assert re.search(r"Newest: echo@b3 kind=untyped 1\.[45] h ago: newest reason text", err), err
    assert "diagnosis, not a verdict" in err


def test_no_diagnosis_line_below_three():
    err = banner(goal([entry(), entry(hours_ago=3)]))
    assert "PUT BACK 2 TIME(S)" in err
    assert "diagnosis" not in err


def test_age_reads_in_days_past_two_days():
    err = banner(goal([entry(hours_ago=24 * 10)]))
    assert re.search(r"kind=progress 10 d ago", err), err


def test_store_cap_is_marked_open_ended():
    assert "PUT BACK 20+ TIME(S)" in banner(goal([entry(hours_ago=i + 1) for i in range(20)]))
    assert "PUT BACK 19 TIME(S)" in banner(goal([entry(hours_ago=i + 1) for i in range(19)]))


def test_reason_is_one_line_and_truncated():
    err = banner(goal([entry(reason="line one\n\nline two " + "x" * 400)]))
    main = [ln for ln in err.splitlines() if "PUT BACK" in ln]
    assert len(main) == 1 and "line one line two" in main[0]
    assert "x" * 100 in main[0] and "x" * 161 not in main[0]


def test_undated_entry_still_prints():
    err = banner(goal([{"agent": "alpha", "box": "cc-01", "kind": "other", "reason": "no timestamp"}]))
    assert "PUT BACK 1 TIME(S)" in err and "no timestamp" in err
    assert " ago" not in err and "Traceback" not in err


def test_malformed_entries_fail_open():
    junk = ["junk", 7, None, {"agent": ["unhashable"], "box": {"x": 1}, "kind": 3, "reason": None, "at": 12345}]
    err = banner(goal(junk))
    assert "PUT BACK 1 TIME(S)" in err and "(no reason recorded)" in err
    assert "Traceback" not in err


def test_notes_banner_is_kept_and_comes_first():
    err = banner(goal([entry()], progress_note="prior work", outcome_note=""))
    assert "READ THESE BEFORE ANALYSING" in err and "PUT BACK 1 TIME(S)" in err
    assert err.index("READ THESE BEFORE ANALYSING") < err.index("PUT BACK")


def test_sabotage_is_detected():
    """In-memory mutation control: the assertions above must be able to go red."""
    text = CLAIM_SH.read_text(encoding="utf-8")
    g = goal([entry(), entry(hours_ago=3), entry(hours_ago=5)])

    # (a) a stray double quote inside the python body: bash truncates the code
    # silently -- no banner at all, and the structural check names the culprit.
    needle = "why = ' '.join("
    assert text.count(needle) == 1
    broken = text.replace(needle, 'why = "" or \' \'.join(', 1)
    assert broken != text
    body = extract_snippet(broken)[len(OPEN):-len(CLOSE)]
    assert '"' in body
    _, err = run_snippet(extract_snippet(broken), g)
    assert "[aspirations-claim] PUT BACK" not in err
    assert "SyntaxError" in err  # the whole block died, which is the failure being pinned

    # (b) the release-history block removed: no banner.
    _, err = run_snippet(extract_snippet(without_the_block(text)), dict(g, progress_note="prior work"))
    assert "[aspirations-claim] PUT BACK" not in err
    assert "READ THESE BEFORE ANALYSING" in err  # only the release-history part is gone


class TestThroughTheRealClaim:
    """The whole wrapper: the banner runs inside _post_claim_effects, its output is
    captured, and _claim_emit prints it on stderr after the goal JSON on stdout."""

    def test_a_put_back_goal_prints_its_history_and_stdout_stays_the_goal_json(self, tmp_path):
        record = {"release_negatives": [
            entry("alpha", "b1", "progress", "first installment", 30),
            entry("echo", "b3", "role", "newest reason text", 1.5),  # newest, deliberately mid-list
            entry("alpha", "b2", "progress", "second installment", 10),
        ]}
        proc, _logs = claim(tmp_path, record)
        assert proc.returncode == 0, proc.stderr
        assert "PUT BACK 3 TIME(S)" in proc.stderr
        assert "progress 2" in proc.stderr and "role 1" in proc.stderr
        assert re.search(r"Newest: echo@b3 kind=role 1\.[45] h ago: newest reason text", proc.stderr), proc.stderr
        assert "diagnosis, not a verdict" in proc.stderr
        goal_out = json.loads(proc.stdout)
        assert (goal_out["id"], goal_out["claimed_by"]) == (GOAL, "alpha")
        assert "PUT BACK" not in proc.stdout

    def test_a_goal_without_history_prints_no_put_back_line(self, tmp_path):
        proc, _logs = claim(tmp_path, {})
        assert proc.returncode == 0, proc.stderr
        assert "PUT BACK" not in proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL

    @pytest.mark.parametrize("junk", ["oops", {"agent": "alpha"}, ["x", 7, None]])
    def test_a_corrupt_history_field_claims_normally(self, tmp_path, junk):
        proc, _logs = claim(tmp_path, {"release_negatives": junk})
        assert proc.returncode == 0, proc.stderr
        assert "PUT BACK" not in proc.stderr and "Traceback" not in proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL

    def test_the_wrapper_without_the_block_prints_no_put_back_line(self, tmp_path):
        """Sensitivity: same record, same harness, only the block differs."""
        record = {"release_negatives": [entry(), entry(hours_ago=3), entry(hours_ago=5)]}
        proc, _logs = claim(tmp_path, record, text=without_the_block(CLAIM_SH.read_text(encoding="utf-8")))
        assert proc.returncode == 0, proc.stderr
        assert "PUT BACK" not in proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL
