"""Tests for execute-retrieve.py (LLM-reduction item 477): runners are injected, no bump,
retrieve or strategy match runs against a live store."""
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
SCRIPT = SCRIPTS / "execute-retrieve.py"
spec = importlib.util.spec_from_file_location("execute_retrieve", SCRIPT)
er = importlib.util.module_from_spec(spec)
spec.loader.exec_module(er)

OK = {
    "tree-retrieval-bump.sh": (0, json.dumps({"result": "ok", "bumped": {"a": 3, "b": 1},
                                              "not_found": []}), ""),
    "retrieve.sh": (0, json.dumps({"reasoning_bank": [{"id": "rb-1"}], "guardrails": []}),
                    "[retrieve] commons-retrieval: no producer\n"),
    "strategy-apply.sh": (0, json.dumps({"matched": [], "count": 0}), ""),
    "tree-read.sh": (0, json.dumps([
        {"key": "a", "file": "a.md", "active_content": "## Decision Rules\n- x",
         "sections_found": ["Decision Rules"]},
        {"key": "b", "file": "b.md", "active_content": None, "sections_found": []}]), ""),
}


class Runner:
    def __init__(self, out=None, raise_on=None):
        self.calls = []
        self.out = dict(OK, **(out or {}))
        self.raise_on = raise_on or {}

    def __call__(self, script, args, timeout):
        self.calls.append((script, list(args), timeout))
        if script in self.raise_on:
            raise self.raise_on[script]
        rc, so, se = self.out[script]
        return subprocess.CompletedProcess([], rc, so, se)


def test_three_calls_in_order_with_the_digest_arguments():
    r = Runner()
    out, err, code = er.retrieve_all("g-7-1", "agent", "framework", "a,b", run=r)
    assert [c[0] for c in r.calls] == ["tree-retrieval-bump.sh", "retrieve.sh",
                                       "strategy-apply.sh"]
    assert r.calls[0][1] == ["--keys", "a,b"]
    assert r.calls[1][1] == ["--supplementary-only", "--category", "framework",
                             "--goal", "g-7-1", "--tree-nodes", "a,b"]
    assert r.calls[2][1] == ["--goal", "g-7-1", "--source", "agent", "--increment"]
    assert [c[2] for c in r.calls] == [er.TIMEOUTS["bump"], er.TIMEOUTS["retrieve"],
                                       er.TIMEOUTS["strategy"]]
    assert code == 0 and out["errors"] == {}
    assert out["bump"]["bumped"] == {"a": 3, "b": 1} and out["bump_rc"] == 0
    assert out["retrieve"]["reasoning_bank"] == [{"id": "rb-1"}] and out["retrieve_rc"] == 0
    assert out["strategy"] == {"matched": [], "count": 0} and out["strategy_rc"] == 0
    assert "active" not in out and "active_rc" not in out, "no flag, no new key"


def test_bump_and_tree_nodes_get_the_same_key_list():
    r = Runner()
    er.retrieve_all("g-7-1", "world", "c", " a, b ,a,, ", run=r)
    assert r.calls[0][1] == ["--keys", "a,b"]
    assert r.calls[1][1][-2:] == ["--tree-nodes", "a,b"]


@pytest.mark.parametrize("nodes", ["", " , ,"])
def test_no_bump_on_an_empty_list(nodes):
    r = Runner()
    out, _, code = er.retrieve_all("g-7-2", "world", "c", nodes, run=r)
    assert [c[0] for c in r.calls] == ["retrieve.sh", "strategy-apply.sh"]
    assert out["bump"] == {"result": "skipped", "reason": "no --tree-nodes"}
    assert out["bump_rc"] is None and "bump" not in out["errors"] and code == 0


@pytest.mark.parametrize("part,script", [("bump", "tree-retrieval-bump.sh"),
                                         ("retrieve", "retrieve.sh"),
                                         ("strategy", "strategy-apply.sh")])
@pytest.mark.parametrize("failure", ["oserror", "timeout", "not_json", "rc1"])
def test_one_failed_part_leaves_the_others_and_is_reported(part, script, failure):
    raise_on, out_over = {}, {}
    if failure == "oserror":
        raise_on[script] = OSError("no such file")
    elif failure == "timeout":
        raise_on[script] = subprocess.TimeoutExpired(script, 1)
    elif failure == "not_json":
        out_over[script] = (0, "Traceback: half a line", "")
    else:
        out_over[script] = (1, "", "goal unreadable: g-7-3\n")
    r = Runner(out=out_over, raise_on=raise_on)
    out, _, _ = er.retrieve_all("g-7-3", "world", "c", "a", run=r)
    assert len(r.calls) == 3
    assert out[part] is None, "an unread part is null, never an empty result"
    msg = out["errors"][part]
    expected = {"oserror": "not run (OSError: no such file)",
                "timeout": "unknown (timed out after %ds)" % er.TIMEOUTS[part],
                "not_json": "unknown (rc=0, output is not a JSON object)",
                "rc1": "rc=1: goal unreadable: g-7-3"}[failure]
    assert msg == expected
    assert set(out["errors"]) == {part}
    for other in {"bump", "retrieve", "strategy"} - {part}:
        assert out[other] is not None and out[other + "_rc"] == 0


def test_a_non_zero_part_keeps_the_json_it_printed():
    partial = json.dumps({"result": "partial", "bumped": {"a": 2}, "not_found": ["zz"]})
    r = Runner(out={"tree-retrieval-bump.sh": (3, partial, "")})
    out, _, code = er.retrieve_all("g-7-4", "world", "c", "a,zz", run=r)
    assert out["bump_rc"] == 3 and out["bump"]["not_found"] == ["zz"]
    assert out["errors"]["bump"] == "rc=3: no stderr" and code == 0


@pytest.mark.parametrize("rc", [0, 1, 7, 3])
def test_exit_code_is_retrieve_sh_s(rc):
    so = json.dumps({"guardrails": []}) if rc == 0 else ""
    r = Runner(out={"retrieve.sh": (rc, so, "x\n"),
                    "strategy-apply.sh": (1, "", "goal unreadable\n")})
    _, _, code = er.retrieve_all("g-7-5", "world", "c", "a", run=r)
    assert code == rc


@pytest.mark.parametrize("raise_on,over", [
    ({"retrieve.sh": subprocess.TimeoutExpired("retrieve.sh", 1)}, {}),
    ({"retrieve.sh": OSError("gone")}, {}),
    ({}, {"retrieve.sh": (0, "", "")}),
    ({}, {"retrieve.sh": (0, "[1, 2]", "")}),
])
def test_an_unread_retrieve_never_exits_zero(raise_on, over):
    _, _, code = er.retrieve_all("g-7-6", "world", "c", "a", run=Runner(over, raise_on))
    assert code == er.UNREADABLE_RETRIEVE_RC == 7


# --- --active-content (LLM-reduction item 531): Step 3's read rides this call -------------

def test_active_content_reads_the_same_keys_first_in_the_list_form():
    r = Runner()
    out, _, code = er.retrieve_all("g-7-1", "agent", "framework", " a, b ,a", run=r,
                                   active_content=True)
    assert [c[0] for c in r.calls] == ["tree-read.sh", "tree-retrieval-bump.sh",
                                       "retrieve.sh", "strategy-apply.sh"]
    assert r.calls[0][1] == ["--active-content", "a,b,"]
    assert r.calls[0][2] == er.TIMEOUTS["active"]
    assert code == 0 and out["errors"] == {} and out["active_rc"] == 0
    assert [row["key"] for row in out["active"]] == ["a", "b"]
    assert out["active"][0]["active_content"].startswith("## Decision Rules")
    assert out["active"][1]["active_content"] is None


def test_one_key_still_gets_a_list():
    one = json.dumps([{"key": "a", "file": "a.md", "active_content": None,
                       "sections_found": []}])
    r = Runner(out={"tree-read.sh": (0, one, "")})
    out, _, _ = er.retrieve_all("g-7-1", "world", "c", "a", run=r, active_content=True)
    assert r.calls[0][1] == ["--active-content", "a,"]
    assert out["active"] == json.loads(one) and "active" not in out["errors"]


def test_an_rc1_list_keeps_its_rows_and_names_the_unread_keys():
    rows = [{"key": "a", "file": "a.md", "active_content": None, "sections_found": []},
            {"key": "zz", "error": "node_not_found"}]
    r = Runner(out={"tree-read.sh": (1, json.dumps(rows),
                                     "--active-content: 1 of 2 keys not read: zz "
                                     "(node_not_found)\n")})
    out, _, code = er.retrieve_all("g-7-2", "world", "c", "a,zz", run=r, active_content=True)
    assert out["active"] == rows and out["active_rc"] == 1
    assert out["errors"]["active"] == ("rc=1: --active-content: 1 of 2 keys not read: zz "
                                       "(node_not_found)")
    assert code == 0 and len(r.calls) == 4


@pytest.mark.parametrize("nodes", ["", " , ,"])
def test_active_content_is_skipped_on_an_empty_list(nodes):
    r = Runner()
    out, _, code = er.retrieve_all("g-7-2", "world", "c", nodes, run=r, active_content=True)
    assert "tree-read.sh" not in [c[0] for c in r.calls]
    assert out["active"] == {"result": "skipped", "reason": "no --tree-nodes"}
    assert out["active_rc"] is None and "active" not in out["errors"] and code == 0


@pytest.mark.parametrize("raise_on,over,expected", [
    ({"tree-read.sh": OSError("no such file")}, {}, "not run (OSError: no such file)"),
    ({"tree-read.sh": subprocess.TimeoutExpired("tree-read.sh", 1)}, {},
     "unknown (timed out after 120s)"),
    ({}, {"tree-read.sh": (0, "", "")}, "unknown (rc=0, output is not a JSON list)"),
    ({}, {"tree-read.sh": (0, "[]", "")}, "unknown (the rows do not match the keys)"),
    ({}, {"tree-read.sh": (0, json.dumps({"key": "a", "active_content": "x"}), "")},
     "unknown (rc=0, output is not a JSON list)"),
    ({}, {"tree-read.sh": (0, json.dumps([{"key": "b", "active_content": None}]), "")},
     "unknown (the rows do not match the keys)"),
    ({}, {"tree-read.sh": (2, "", "--active-content: no node key\n")},
     "rc=2: --active-content: no node key"),
    ({}, {"tree-read.sh": (3, json.dumps([{"key": "a", "active_content": None}]), "")},
     "rc=3: no stderr"),
])
def test_an_unread_active_part_is_null_never_an_empty_list(raise_on, over, expected):
    r = Runner(out=over, raise_on=raise_on)
    out, _, code = er.retrieve_all("g-7-3", "world", "c", "a", run=r, active_content=True)
    assert out["active"] is None, "an unread node list is null, never []"
    assert out["errors"]["active"] == expected
    assert set(out["errors"]) == {"active"} and code == 0
    assert [c[0] for c in r.calls][1:] == ["tree-retrieval-bump.sh", "retrieve.sh",
                                          "strategy-apply.sh"]


@pytest.mark.parametrize("rc", [0, 1, 7])
def test_the_active_part_never_changes_the_exit_code(rc):
    so = json.dumps({"guardrails": []}) if rc == 0 else ""
    r = Runner(out={"retrieve.sh": (rc, so, "x\n"), "tree-read.sh": (1, "", "boom\n")})
    out, _, code = er.retrieve_all("g-7-5", "world", "c", "a", run=r, active_content=True)
    assert code == rc and out["active"] is None


def test_main_passes_the_flag(monkeypatch, capsys):
    r = Runner()
    monkeypatch.setattr(er, "make_runner", lambda: r)
    code = er.main(["--goal", "g-7-8", "--source", "world", "--category", "c",
                    "--tree-nodes", "a,b", "--active-content"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["active_rc"] == 0 and r.calls[0][0] == "tree-read.sh"


def test_stdout_is_one_json_object_and_retrieve_stderr_is_on_stderr():
    r = Runner(out={"strategy-apply.sh": (0, "not json", "")})
    out, err, _ = er.retrieve_all("g-7-7", "world", "c", "a", run=r)
    so, se = io.StringIO(), io.StringIO()
    er.emit(out, err, stdout=so, stderr=se)
    lines = so.getvalue().splitlines()
    assert len(lines) == 1 and json.loads(lines[0]) == out
    assert "[retrieve] commons-retrieval: no producer\n" in se.getvalue()
    assert ("execute-retrieve: strategy: unknown (rc=0, output is not a JSON object)\n"
            in se.getvalue())
    assert "[retrieve]" not in so.getvalue()


def test_main_end_to_end_with_an_injected_runner(monkeypatch, capsys):
    r = Runner(out={"retrieve.sh": (1, "", "daemon 4xx\n")})
    monkeypatch.setattr(er, "make_runner", lambda: r)
    code = er.main(["--goal", "g-7-8", "--source", "world", "--category", "c",
                    "--tree-nodes", "a"])
    cap = capsys.readouterr()
    assert code == 1
    out = json.loads(cap.out)
    assert out["retrieve"] is None and out["retrieve_rc"] == 1
    assert out["bump_rc"] == 0 and out["strategy_rc"] == 0
    assert "daemon 4xx" in cap.err and "execute-retrieve: retrieve: rc=1: daemon 4xx" in cap.err


@pytest.mark.parametrize("argv", [[], ["--goal", "g", "--source", "world"],
                                  ["--goal", "g", "--source", "both", "--category", "c"]])
def test_bad_arguments_exit_2_and_run_nothing(argv, monkeypatch, capsys):
    r = Runner()
    monkeypatch.setattr(er, "make_runner", lambda: r)
    assert er.main(argv) == 2 and r.calls == []


def test_selftest_passes(tmp_path):
    env = dict(os.environ, TMPDIR=str(tmp_path))
    p = subprocess.run([sys.executable, str(SCRIPT), "--selftest"], capture_output=True,
                       text=True, env=env)
    assert p.returncode == 0 and "selftest: OK" in p.stdout, (p.stdout, p.stderr)
    assert list(tmp_path.iterdir()) == [], "the selftest leaves no file behind"


def test_a_child_does_not_inherit_the_wrappers_path_flag(tmp_path, monkeypatch):
    """execute-retrieve.sh sources _platform.sh, which exports MSYS_NO_PATHCONV=1; retrieve.sh does not
    source it, so on Windows the inherited flag lost its record-prov write with no error."""
    (tmp_path / "retrieve.sh").write_bytes(
        b'#!/usr/bin/env bash\necho "flag=${MSYS_NO_PATHCONV-unset} kept=$ER_PROBE"\n')
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setenv("ER_PROBE", "x")
    r = er.make_runner(tmp_path)("retrieve.sh", [], 60)
    assert (r.returncode, r.stdout) == (0, "flag=unset kept=x\n"), r


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "execute-retrieve.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/execute-retrieve.py" "$@"'):
        assert line in text.splitlines()
    if os.name != "nt":
        assert os.stat(sh).st_mode & 0o777 == 0o755
        assert os.stat(SCRIPT).st_mode & 0o777 == 0o644


def test_digest_makes_the_one_call():
    text = (REPO / "core" / "config" / "execute-protocol-digest.md").read_text(encoding="utf-8")
    step4 = text[text.index("# Step 4:"):text.index("# Step 4a:")]
    step4b = text[text.index("# Step 4b:"):text.index("# Step 5:")]
    assert ("Bash: execute-retrieve.sh --goal {goal.id} --source {source} --category "
            "{goal.category} --tree-nodes \"{primary_nodes, comma-joined}\"") in step4
    assert "Bash: retrieve.sh" not in text
    assert "Bash: strategy-apply.sh" not in text
    assert "strategy_rc 1" in step4b and "--goal-category {goal.category}" in step4b
    assert "`strategy` null: \"not read ({errors.strategy})\" instead" in step4b
    assert "▸ Supplementary:" in step4
    step3 = text[text.index("# Step 3: Read tree node"):text.index("# Step 4:")]
    assert "add --active-content to Step 4's call" in step3
    assert "No `active` list:" in step3, "today's separate read stays as the fallback"
    assert "--tree-nodes \"{primary_nodes, comma-joined}\" [--active-content per Step 3]" in step4
