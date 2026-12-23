"""negation-gates: aspirations-verify Q2's three negation gates on one claim.

run_gates() takes the run and classify functions, so most tests pass fakes; the
end-to-end tests run the real gates under pytest, where _gate_log is a no-op.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "negation-gates.py"
CMD_SH = SCRIPTS / "negation-gates.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-verify" / "SKILL.md"

spec = importlib.util.spec_from_file_location("negation_gates", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Fake:
    def __init__(self, results, probe=None):
        self.results, self.probe, self.calls = results, probe, []

    def __call__(self, script, args):
        self.calls.append((script, args))
        if script == "jsonl-field-probe.py":
            return self.probe
        return self.results[script]


def gate(trigger=None, block=False):
    return {"trigger_matched": trigger, "would_block": block, "reason": "r" if block else "",
            "gate_error": None}


QUIET = {m.GATES["knowledge"]: gate(), m.GATES["infra"]: gate(), m.GATES["zero-count"]: gate()}


def test_no_trigger_passes_and_skips_the_infra_gate():
    run = Fake(QUIET)
    rows, _ = m.run_gates("the build passed", run=run, classify=lambda c: (None, False))
    assert m.verdict(rows) == "PASS"
    assert [c[0] for c in run.calls] == [m.GATES["knowledge"], m.GATES["zero-count"]]


def test_infra_claim_runs_the_infra_gate_and_its_block_counts():
    res = dict(QUIET, **{m.GATES["infra"]: gate("is down", block=True)})
    run = Fake(res)
    rows, _ = m.run_gates("the daemon is down", signals=1, run=run,
                          classify=lambda c: ("is down", True))
    assert m.verdict(rows) == "FAIL"
    infra = [r for r in rows if r["gate"] == "infra"][0]
    assert infra["blocks"] and infra["reason"] == "r"
    args = [a for s, a in run.calls if s == m.GATES["infra"]][0]
    assert args[args.index("--signals-count") + 1] == "1"


def test_knowledge_claim_never_calls_the_infra_gate():
    res = dict(QUIET, **{m.GATES["knowledge"]: gate("doesn't exist", block=True)})
    run = Fake(res)
    rows, _ = m.run_gates("X doesn't exist", run=run, classify=lambda c: ("doesn't exist", False))
    assert m.GATES["infra"] not in [c[0] for c in run.calls]
    infra = [r for r in rows if r["gate"] == "infra"][0]
    assert infra["not_run"] == "a knowledge claim" and not infra["blocks"]
    assert m.verdict(rows) == "FAIL"


def test_probe_runs_first_and_feeds_the_zero_count_gate():
    run = Fake(QUIET, probe={"field_present": False})
    m.run_gates("0 records have a.b", probe_file="f.jsonl", probe_field="a.b", run=run,
                classify=lambda c: (None, False))
    assert [c[0] for c in run.calls][-2:] == ["jsonl-field-probe.py", m.GATES["zero-count"]]
    zargs = run.calls[-1][1]
    assert zargs[zargs.index("--probe-result") + 1] == "missing"


def test_unreadable_probe_raises():
    run = Fake(QUIET, probe={"oops": 1})
    try:
        m.run_gates("0 records have a.b", probe_file="f", probe_field="a.b", run=run,
                    classify=lambda c: (None, False))
    except m.Unreadable:
        return
    raise AssertionError("expected Unreadable")


def test_override_goes_to_one_gate_only():
    run = Fake(QUIET)
    m.run_gates("c", overrides={"zero-count": "fp"}, run=run, classify=lambda c: (None, False))
    by = dict(run.calls)
    assert by[m.GATES["zero-count"]][-2:] == ["--override", "fp"]
    assert "--override" not in by[m.GATES["knowledge"]]


def test_real_gates_end_to_end(tmp_path, capsys):
    assert m.main(["--claim-text", "the build passed"]) == 0
    assert capsys.readouterr().out.startswith("VERDICT: PASS")
    assert m.main(["--claim-text", "the service is down", "--signals-count", "1"]) == 1
    assert "infra      BLOCKS" in capsys.readouterr().out
    f = tmp_path / "p.jsonl"
    f.write_text('{"a": {"b": 1}}\n', encoding="utf-8")
    assert m.main(["--claim-text", "0 records have a.b set", "--probe-file", str(f),
                   "--probe-field", "a.b", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "PASS" and out["probe_field_present"] is True


def test_usage_errors():
    assert m.main(["--claim-text", "c", "--override", "bogus=x"]) == 2
    assert m.main(["--claim-text", "c", "--override", "infra="]) == 2
    assert m.main(["--claim-text", "c", "--probe-file", "f"]) == 2


def test_infra_classifier_matches_the_gate():
    classify = m._infra_classifier()
    assert classify("the daemon is down") == ("is down", True)
    assert classify("X doesn't exist") == ("doesn't exist", False)
    assert classify("all good") == (None, False)


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--probe-field" in proc.stdout


def test_skill_q2_calls_the_combined_command():
    text = SKILL.read_text(encoding="utf-8")
    q2 = text[text.index("**Q2 NEGATIVE CHECK**"):text.index("**Q3 INTEGRATION SCOPE**")]
    assert "bash core/scripts/negation-gates.sh --claim-text" in q2
