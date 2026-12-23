"""Tests for exec-reflection-record.py. The wrappers are faked and the experience
directory is a tmp_path; no store, journal or daemon is touched."""
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "exec-reflection-record.py"
_spec = importlib.util.spec_from_file_location("exec_reflection_record", SCRIPT)
err = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(err)

D = {"title": "Retry logic", "category": "infra", "signals": ["surprise", "mistake"],
     "pattern": "sig-42 matched", "contradiction": "none", "goals_created": ["Investigate: x"],
     "takeaway": "retries hid the timeout", "tree_nodes_related": ["deploy-retries"]}


class Fake:
    def __init__(self, add_rc=0, journal_out="[journal-append] ok: goal=g-1-01"):
        self.calls, self.add_rc, self.journal_out = [], add_rc, journal_out

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "experience-add.sh":
            return self.add_rc, "{}", "" if self.add_rc == 0 else "Missing required fields"
        assert script == "journal-append.sh"
        return 0, self.journal_out + "\n", ""


def go(tmp_path, d=D, **kw):
    root = tmp_path
    exp = root / "agents" / "alpha" / "experience"
    return err.record("g-1-01", dict(d), exp_dir=exp, root=root, today="2026-12-20", **kw), exp


def test_writes_the_file_first_then_the_record_then_the_journal(tmp_path):
    f = Fake()
    (rc, out), exp = go(tmp_path, run=f)
    assert rc == 0 and out["experience"] == "archived" and out["journal"] == "ok"
    md = (exp / "exp-exec-g-1-01.md").read_text(encoding="utf-8")
    assert md.startswith("---\ntype: execution_reflection\ngoal_id: g-1-01\ncategory: infra\nsignals: [surprise, mistake]\n")
    for head in ("## Signals", "## Pattern Signature", "## Contradiction Detection", "## Goals Created", "## Key Takeaway"):
        assert head in md
    body = json.loads(f.calls[0][2])
    assert body == {"id": "exp-exec-g-1-01", "type": "execution_reflection", "category": "infra",
                    "summary": "Exec reflection on g-1-01: surprise, mistake -> retries hid the timeout",
                    "goal_id": "g-1-01", "content_path": "agents/alpha/experience/exp-exec-g-1-01.md",
                    "tree_nodes_related": ["deploy-retries"]}


def test_journal_goes_through_journal_append_as_a_reflection_row(tmp_path):
    f = Fake()
    go(tmp_path, run=f)
    script, args, _ = f.calls[-1]
    a = list(args)
    assert script == "journal-append.sh" and a[a.index("--entry-kind") + 1] == "reflection"
    assert a[a.index("--outcome-class") + 1] == "deep"
    lines = [a[i + 1] for i, x in enumerate(a) if x == "--line"]
    assert lines == ["Signals: surprise, mistake", "Pattern: sig-42 matched", "Contradiction: none",
                     "Goals created: 1 (Investigate: x)", "Experience: exp-exec-g-1-01"]


def test_an_existing_file_is_kept_and_not_re_added(tmp_path):
    exp = tmp_path / "agents" / "alpha" / "experience"
    exp.mkdir(parents=True)
    (exp / "exp-exec-g-1-01.md").write_text("mine", encoding="utf-8")
    f = Fake()
    (rc, out), _ = go(tmp_path, run=f)
    assert out["experience"] == "kept" and (exp / "exp-exec-g-1-01.md").read_text(encoding="utf-8") == "mine"
    assert [c[0] for c in f.calls] == ["journal-append.sh"]


def test_a_refused_record_still_journals_with_no_experience_id(tmp_path):
    f = Fake(add_rc=1)
    (rc, out), _ = go(tmp_path, run=f)
    assert rc == 0 and out["experience"] == "FAILED" and "Missing" in out["experience_error"]
    assert "Experience: none" in f.calls[-1][1]


def test_a_journal_that_did_not_write_is_reported(tmp_path):
    (rc, out), _ = go(tmp_path, run=Fake(journal_out="[journal-append] skipped: goal=g-1-01"))
    assert rc == 0 and out["journal"] == "FAILED"


def test_missing_fields_and_dry_run_write_nothing(tmp_path):
    f = Fake()
    (rc, out), exp = go(tmp_path, d={"title": "x"}, run=f)
    assert rc == 2 and "category" in out["error"] and f.calls == [] and not exp.exists()
    (rc, out), exp = go(tmp_path, run=f, dry_run=True)
    assert rc == 0 and out["dry_run"] and f.calls == [] and not exp.exists()
    assert out["body"]["id"] == "exp-exec-g-1-01"


def test_no_experience_journals_only(tmp_path):
    f = Fake()
    (rc, out), exp = go(tmp_path, d={"title": "Retry logic", "signals": ["surprise"]}, run=f, no_experience=True)
    assert rc == 0 and out["experience"] == "none" and out["journal"] == "ok" and not exp.exists()
    assert [c[0] for c in f.calls] == ["journal-append.sh"]
    assert "Experience: none — no learning occurred" in f.calls[0][1]
