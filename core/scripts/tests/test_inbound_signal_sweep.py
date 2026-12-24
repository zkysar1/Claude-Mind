"""inbound-signal-sweep: the mechanical half of /aspirations-execute Phase 3.97.

Every test injects the command runner, so none reads the board or team-state
or writes the diary.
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

CMD_PY = SCRIPTS / "inbound-signal-sweep.py"
CMD_SH = SCRIPTS / "inbound-signal-sweep.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"

spec = importlib.util.spec_from_file_location("inbound_signal_sweep", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

POSTS = [{"id": "p1", "author": "alpha", "text": "mine"},
         {"id": "p2", "author": "bravo@other-world", "text": "heads up: store migration at noon"}]
STATUS = {
    "alpha": {"in_flight": {"goal_id": "g-7-1"}},
    "bravo": {"in_flight": None, "in_flight_bodies": {"sid-1": {"goal_id": "g-9-3"}, "sid-2": {"goal_id": "g-7-9"}}},
    "charlie": {"in_flight": {"goal_id": "g-2-2"}},
    "delta": {"in_flight": {"goal_id": "g-7-1"}},
}


class Fake:
    def __init__(self, posts=POSTS, status=STATUS, fail=()):
        self.posts, self.status, self.fail, self.calls = posts, status, fail, []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script in self.fail:
            return 1, "", "down"
        if script == "board-read.sh":
            # board-read.sh --json prints JSONL, one object per line (guard-726).
            return 0, "".join(json.dumps(p) + "\n" for p in self.posts), ""
        if script == "team-state-read.sh":
            return 0, json.dumps(self.status), ""
        if script == "retrieve.sh":
            return 0, json.dumps({"guardrails": ["guard-1"]}), ""
        return 0, "", ""


def test_keeps_other_agents_posts_and_reads_both_claim_surfaces():
    f = Fake()
    r = m.sweep("g-7-1", "infra", ["g-9-3"], "alpha", run=f)
    kinds = [(s["type"], s.get("id") or s.get("agent")) for s in r["signals"]]
    assert ("board_post", "p2") in kinds and ("board_post", "p1") not in kinds
    texts = [s["text"] for s in r["signals"] if s["type"] == "partner_overlap"]
    assert "bravo claims g-9-3, which this goal is blocked by" in texts      # from in_flight_bodies
    assert "bravo claims g-7-9 in the same aspiration" in texts
    assert "delta claims this same goal" in texts
    assert not any(t.startswith("charlie") or t.startswith("alpha") for t in texts)
    assert r["query"].startswith("infra heads up") and len(r["query"]) <= len("infra ") + 200
    assert r["retrieved"] == {"guardrails": ["guard-1"]}
    diary = [c for c in f.calls if c[0] == "execution-diary.sh"][0]
    assert json.loads(diary[2]) == {"entry_type": "observation", "goal_id": "g-7-1",
                                    "content": "Inbound signal sweep: %d signals, retrieved context" % r["count"]}
    retrieve = [c for c in f.calls if c[0] == "retrieve.sh"][0][1]
    assert retrieve[-3:] == ("--depth", "shallow", "--read-only")


def test_reads_a_single_post_from_the_jsonl_board_read_prints():
    r = m.sweep("g-7-1", "infra", [], "alpha", run=Fake(posts=[POSTS[1]]))
    assert r["errors"] == []
    assert [s["id"] for s in r["signals"] if s["type"] == "board_post"] == ["p2"]


def test_no_signals_runs_no_retrieval_and_writes_nothing():
    f = Fake(posts=[{"author": "alpha", "text": "x"}], status={"alpha": {"in_flight": {"goal_id": "g-7-1"}}})
    r = m.sweep("g-7-1", "infra", [], "alpha", run=f)
    assert r["count"] == 0 and [c[0] for c in f.calls] == ["board-read.sh", "team-state-read.sh"]


def test_failed_probes_are_noted_not_fatal():
    f = Fake(fail=("board-read.sh", "team-state-read.sh"))
    r = m.sweep("g-7-1", "", [], "alpha", run=f)
    assert r["count"] == 0 and len(r["errors"]) == 2


def test_main_is_fail_open_and_exits_0(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def boom(*a, **k):
        raise RuntimeError("unexpected")
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = m.main(["--goal", "g-7-1"], run=boom)
    assert rc == 0 and json.loads(buf.getvalue())["errors"]


def test_main_parses_blocked_by(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    buf = io.StringIO()
    with redirect_stdout(buf):
        m.main(["--goal", "g-1-1", "--blocked-by", "g-9-3, g-2-2"], run=Fake(posts=[]))
    goals = {s["goal_id"] for s in json.loads(buf.getvalue())["signals"]}
    assert goals == {"g-9-3", "g-2-2"}


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--blocked-by" in proc.stdout


def test_skill_phase_3_97_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("## Phase 3.97"):text.index("## Phase 4:")]
    assert "bash core/scripts/inbound-signal-sweep.sh --goal" in s
    assert "retrieve-before-deciding.md" in s
    assert "release-and-reclaim" in s
    assert "partner_in_flight=" not in s
