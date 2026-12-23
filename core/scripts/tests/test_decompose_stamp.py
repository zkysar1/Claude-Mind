"""decompose-stamp: the mechanical half of /decompose Step 5.

Working memory is read through an injected runner, so no test reads live state.
"""
import importlib.util
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "decompose-stamp.py"
CMD_SH = SCRIPTS / "decompose-stamp.sh"
SKILL = REPO / ".claude" / "skills" / "decompose" / "SKILL.md"

spec = importlib.util.spec_from_file_location("decompose_stamp", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def sg(title, **kw):
    d = {"title": title, "description": "d", "category": "c", "skill": "/tree",
         "verification": {"outcomes": ["o"], "checks": ["k"], "preconditions": []}}
    d.update(kw)
    return d


def wm(debts, rc=0):
    def run(script, *args, stdin=None):
        assert (script, args) == ("wm-read.sh", ("knowledge_debt", "--json"))
        return rc, json.dumps(debts), ""
    return run


def call(subs, *argv, run=None, monkeypatch=None):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(subs)))
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = m.main(list(argv), run=run)
    return rc, json.loads(buf.getvalue()) if buf.getvalue().strip() else None


def test_stamps_ids_fields_and_the_sequential_chain(monkeypatch):
    subs = [sg("First step"), sg("Second", participants=["agent", "user"]), sg("Third", blocked_by=[])]
    rc, r = call(subs, "--parent", "g-003-01", "--depth", "1", "--sequential", run=wm([]), monkeypatch=monkeypatch)
    a, b, c = r["stamped"]
    assert rc == 0 and [x["id"] for x in r["stamped"]] == ["g-003-01-a", "g-003-01-b", "g-003-01-c"]
    assert a["depth"] == 1 and a["parent_goal"] == "g-003-01" and a["status"] == "pending"
    assert a["origin_signal"] == "decomposition:g-003-01"
    assert (a["achievedCount"], a["currentStreak"], a["longestStreak"]) == (0, 0, 0)
    assert a["participants"] == ["agent"] and b["participants"] == ["agent", "user"]
    assert a["blocked_by"] == [] and b["blocked_by"] == ["g-003-01-a"]
    assert c["blocked_by"] == []  # an explicit blocked_by overrides the chain


def test_parallel_sub_goals_have_no_chain(monkeypatch):
    rc, r = call([sg("a"), sg("b")], "--parent", "g-1-1-a", "--depth", "2", run=wm([]), monkeypatch=monkeypatch)
    assert [x["blocked_by"] for x in r["stamped"]] == [[], []]
    assert r["stamped"][1]["id"] == "g-1-1-a-b"


def test_knowledge_debt_matches_word_bounded_and_separator_blind(monkeypatch):
    debts = [{"node_key": "retry-policy"}, {"node_key": "auth"}, {"reason": "no key"}]
    subs = [sg("Fix the retry policy for uploads"), sg("Author the docs")]
    rc, r = call(subs, "--parent", "g-1-1", "--depth", "1", run=wm(debts), monkeypatch=monkeypatch)
    assert r["stamped"][0]["closes_knowledge_debt"] == ["retry-policy"]
    assert r["stamped"][1]["closes_knowledge_debt"] == []  # "auth" is not a word in "Author"


def test_unreadable_working_memory_leaves_debt_empty_with_a_note(monkeypatch):
    rc, r = call([sg("a")], "--parent", "g-1-1", "--depth", "1", run=wm([], rc=1), monkeypatch=monkeypatch)
    assert rc == 0 and r["stamped"][0]["closes_knowledge_debt"] == [] and "unreadable" in r["note"]


def test_rule_checks_refuse_and_stamp_nothing(monkeypatch):
    bad = [sg("a", skill=""), sg("b", verification={"outcomes": [], "checks": ["k"]}),
           sg("c", verification={"outcomes": ["o"], "checks": ["k"],
                                 "preconditions": [{"type": "goal_completed_after", "goal_id": "g-9-9"}]})]
    rc, r = call(bad, "--parent", "g-1-1", "--depth", "1", run=wm([]), monkeypatch=monkeypatch)
    assert rc == 1 and r["stamped"] == [] and len(r["problems"]) == 3
    rc, r = call([sg(str(i)) for i in range(6)], "--parent", "g-1-1", "--depth", "1", run=wm([]),
                 monkeypatch=monkeypatch)
    assert rc == 1 and "split the parent" in r["problems"][0]


def test_bad_stdin_is_a_usage_error(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert m.main(["--parent", "g", "--depth", "1"], run=wm([])) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--sequential" in proc.stdout


def test_skill_step_5_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("## Step 5: Recursive Decomposition"):text.index("### Sub-Goal Generation Rules")]
    assert "bash core/scripts/decompose-stamp.sh --parent" in s
    assert "infer_skill" in s and "decomposition:<parent_goal_id>" in s
    assert "sg.achievedCount = 0" not in s
