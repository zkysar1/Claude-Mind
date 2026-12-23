"""tool-result-surprise: the mechanical half of /respond Sub-step 7.5e.

Every test injects the command runner, so none writes working memory or the diary.
"""
import importlib.util
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "tool-result-surprise.py"
CMD_SH = SCRIPTS / "tool-result-surprise.sh"
SKILL = REPO / ".claude" / "skills" / "respond" / "SKILL.md"

spec = importlib.util.spec_from_file_location("tool_result_surprise", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Rec:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, json.loads(stdin) if stdin else None))
        return (1 if (args and args[0] in self.fail) else 0), "", ""


def f(kind, topic="t", node="svc-node"):
    return {"kind": kind, "topic": topic, "observed": "8081", "tree_said": "8080",
            "node_key": node, "observation": "port moved"}


def test_scores_filters_and_dual_writes():
    r = Rec()
    out = m.record([f("port_url", "port"), f("missing_field", "field", node=None), f("silent_empty", "empty")],
                   run=r, today=date(2026, 12, 19))
    assert out["written"] == 2 and [s["topic"] for s in out["skipped_below_floor"]] == ["empty"]
    debts = [c[2] for c in r.calls if c[1] == ("knowledge_debt",)]
    assert debts[0] == {"node_key": "svc-node", "reason": "tool-result-surprise: port — observed 8081, tree said 8080",
                        "source_goal": "respond-step-7.5e", "priority": "HIGH", "created": "2026-12-19"}
    assert debts[1]["priority"] == "MEDIUM" and debts[1]["node_key"] is None
    obs = [c[2] for c in r.calls if c[1] == ("sensory_buffer",)][0]
    assert obs["scores"]["surprise"] == 0.8 and obs["replay_priority"] == "high_surprise"
    assert obs["target_article"] == "svc-node" and obs["observation"] == "port moved"
    diary = [c for c in r.calls if c[0] == "execution-diary.sh"][0][2]
    assert diary == {"entry_type": "observation", "content": "Step 7.5e tool-result-surprise: 2 findings dual-written"}


def test_schema_is_high_and_unknown_kind_is_reported():
    out = m.record([f("schema"), f("vibes")], run=Rec())
    assert out["kept"][0]["knowledge_debt"]["priority"] == "HIGH" and len(out["unrecognized_kind"]) == 1


def test_nothing_kept_writes_nothing():
    r = Rec()
    out = m.record([f("other"), f("silent_empty")], run=r)
    assert out["written"] == 0 and r.calls == []


def test_append_failure_is_noted_in_output_and_diary():
    r = Rec(fail=("sensory_buffer",))
    out = m.record([f("port_url")], run=r)
    assert out["errors"] and "1 append errors" in [c for c in r.calls if c[0] == "execution-diary.sh"][0][2]["content"]


def test_dry_run_writes_nothing(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([f("port_url")])))
    r = Rec()
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert m.main(["--dry-run"], run=r) == 0
    assert r.calls == [] and json.loads(buf.getvalue())["written"] == 1


def test_main_fail_open_and_usage(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([f("port_url")])))
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert m.main([], run=boom) == 0
    assert json.loads(buf.getvalue())["errors"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert m.main([], run=Rec()) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--dry-run" in proc.stdout


def test_skill_7_5e_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("### Sub-step 7.5e"):text.index("### Sub-step 7.5f")]
    assert "bash core/scripts/tool-result-surprise.sh" in s
    assert "7.5a-d" in s and "Step 6.5" in s
    assert '"repetition_strength": 0.1' not in s
