"""Tests for post-edit-debt.py (respond Step 6.5). No live working memory: every
wrapper call goes through an injected runner."""
import importlib.util
import json
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ped", HERE.parent / "post-edit-debt.py")
ped = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ped)

ROOTS = [("world", Path("/w")), ("agents", Path("/p/agents")), ("", Path("/p"))]
TODAY = date(2026, 12, 19)


class WM:
    def __init__(self, debt=None, fail=()):
        self.debt = debt or []
        self.fail = set(fail)
        self.calls = []
        self.appended = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append(script)
        if script in self.fail:
            return 1, "", "boom"
        if script == "wm-read.sh":
            return 0, json.dumps(self.debt), ""
        if script == "wm-append.sh":
            self.appended.append(json.loads(stdin))
        return 0, "", ""


def run(edits, wm, **kw):
    return ped.file_debt(edits, wm, today=TODAY, roots=ROOTS, workspace="", **kw)


def test_rules_table_skips_and_flags():
    cases = {
        "/w/knowledge/tree/x.md": "skip", "/w/board/general.jsonl": "skip",
        "/w/changelog.jsonl": "skip", "/p/agents/alpha/self.md": "skip",
        "/p/core/scripts/out.log": "skip",
        "/p/core/scripts/x.py": "flag", "/p/core/config/y.md": "flag",
        "/p/.claude/skills/s/SKILL.md": "flag", ".claude/rules/r.md": "flag",
        "/w/conventions/c.md": "flag", "/w/scripts/d.sh": "flag",
        "/p/README.md": "unclassified", "/elsewhere/z.txt": "unclassified",
    }
    for path, want in cases.items():
        assert ped.classify(path, ROOTS, "")[0] == want, path


def test_product_workspace_is_flagged():
    assert ped.classify("/srv/app/src/a.java", ROOTS, "/srv/app") == ("flag", "product workspace (AGENT_WRITE_PATH)")


def test_files_one_null_key_entry_per_flagged_path_and_a_diary_line():
    wm = WM()
    r = run([{"path": "/p/core/scripts/x.py", "summary": "retry fix"},
             {"path": "/w/board/general.jsonl"}], wm)
    assert r["filed"] == ["/p/core/scripts/x.py"] and len(r["skipped"]) == 1
    (e,) = wm.appended
    assert e == {"node_key": None, "reason": "post-edit reconciliation: /p/core/scripts/x.py",
                 "source_goal": "respond-step-6.5", "priority": "MEDIUM", "created": "2026-12-19",
                 "edited_path": "/p/core/scripts/x.py", "edit_summary": "retry fix"}
    assert wm.calls == ["wm-read.sh", "wm-append.sh", "execution-diary.sh"]


def test_open_debt_for_the_same_path_is_not_filed_again():
    wm = WM(debt=[{"node_key": None, "edited_path": "/p/core/config/y.md"},
                  {"node_key": None, "edited_path": "/p/core/scripts/x.py", "resolved": True}])
    r = run([{"path": "/p/core/config/y.md"}, {"path": "/p/core/scripts/x.py"}], wm)
    assert r["already_open"] == ["/p/core/config/y.md"]
    assert r["filed"] == ["/p/core/scripts/x.py"]


def test_flag_true_files_an_unclassified_path_but_never_overrides_a_skip():
    wm = WM()
    r = run([{"path": "/p/README.md", "flag": True}, {"path": "/p/agents/a/self.md", "flag": True},
             {"path": "/p/docs/notes.md"}], wm)
    assert r["filed"] == ["/p/README.md"]
    assert [s["path"] for s in r["skipped"]] == ["/p/agents/a/self.md"]
    assert [u["path"] for u in r["unclassified"]] == ["/p/docs/notes.md"]


def test_nothing_flagged_writes_nothing():
    wm = WM()
    r = run([{"path": "/w/knowledge/tree/a.md"}], wm)
    assert wm.calls == [] and r["filed"] == []


def test_dry_run_classifies_without_writing():
    wm = WM()
    r = run([{"path": "/p/core/scripts/x.py"}], wm, dry_run=True)
    assert r["flagged"] == ["/p/core/scripts/x.py"] and wm.calls == []


def test_write_errors_are_reported_and_fail_open():
    wm = WM(fail={"wm-read.sh", "wm-append.sh"})
    r = run([{"path": "/p/core/scripts/x.py"}], wm)
    assert r["filed"] == [] and len(r["errors"]) == 2
    assert "execution-diary.sh" in wm.calls


def test_main_rejects_bad_input_and_accepts_the_edits_object(capsys):
    assert ped.main([], run=WM(), stdin="not json") == 2
    capsys.readouterr()
    assert ped.main(["--dry-run"], run=WM(), stdin='{"edits": [{"path": ".claude/skills/s/SKILL.md"}]}') == 0
    assert json.loads(capsys.readouterr().out)["flagged"] == [".claude/skills/s/SKILL.md"]
