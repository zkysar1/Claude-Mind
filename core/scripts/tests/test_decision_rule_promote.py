"""decision-rule-promote.py: curate-memory Step 2.5 lists the mature Decision Rules and
promotes the ones the model keeps, through guardrails-add.sh and decision-rule-retire.py's
node write. The tree index, the guardrail store, the lock, the stampers and the store land
are stand-ins; the node files are real files in a temp tree.
"""
import importlib.util
import json
import os
import subprocess
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

_spec = importlib.util.spec_from_file_location("decision_rule_promote", SCRIPTS / "decision-rule-promote.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)
RETIRE = M.load_retire()
CURATE = SCRIPTS.parents[1] / "core" / "config" / "reflect-maintain-modes" / "curate-memory.md"

SID = "sess-now"
R1 = "- IF a probe returns empty THEN run a positive control first — source: g-1-01"
R2 = "- IF the store does not answer THEN retry with backoff — source: g-1-02 — applied: 2 (2026-11-01)"
R3 = """- IF a rule runs on THEN its lines go with it — source: g-1-03
  and keep the detail under it"""
RM = "- IF a rule was promoted THEN skip it — source: g-1-04 [promoted: guard-7]"
RX = "- Always be careful with infrastructure — source: g-1-05"
LANDED = "in the store (read back, md5 match)"


def node_text(session="sess-old", rules=(R1, R2, R3, RM, RX)):
    fm = f"---\ntopic: x\nlast_update_trigger:\n  session: {session}\n---\n" if session else ""
    return (fm + "# Node\n\n```markdown\n## Decision Rules\n\n- IF fenced THEN never a rule\n```\n\n"
            "## Decision Rules\n\n" + "\n".join(rules) + "\n\n## Notes\n\n- not a rule\n")


@pytest.fixture()
def tree(tmp_path):
    root = tmp_path / "world" / "knowledge" / "tree" / "cat"
    root.mkdir(parents=True)

    def make(key, ur=0.5, rc=5, **kw):
        p = root / f"{key}.md"
        p.write_bytes(node_text(**kw).encode("utf-8"))
        return {"key": key, "file": str(p), "utility_ratio": ur, "retrieval_count": rc}
    return make


def scan(leaves, sid=SID):
    return M.scan(leaves, Path, RETIRE, sid)


class Store:
    def __init__(self, rc=0, err=""):
        self.records, self.rc, self.err = [], rc, err

    def __call__(self, record):
        self.records.append(record)
        if self.rc:
            return self.rc, "", self.err
        return 0, json.dumps({**record, "id": f"guard-{100 + len(self.records)}"}, indent=2), ""


@contextmanager
def no_lock(path):
    yield


def apply(ids, res, store, land=lambda p, d: LANDED, stamp_file=lambda p: None):
    out = []
    rc = M.apply(ids, res, retire=RETIRE, add=store, hold=no_lock, stamp_text=lambda b: b,
                 stamp_file=stamp_file, land=land, log=out.append)
    return rc, out


@pytest.mark.parametrize("ur, rc, eligible", [(0.5, 5, True), (0.49, 5, False), (0.5, 4, False),
                                              (None, 9, False), ("0.8", "6", True)])
def test_a_leaf_qualifies_at_half_utility_and_five_retrievals(tree, ur, rc, eligible):
    res = scan([tree("n", ur=ur, rc=rc)])
    assert res["qualifying"] == int(eligible)
    assert [r["rule_first_line"] for r in res["rows"]] == ([R1, R2, R3.split("\n")[0]] if eligible else [])


def test_marked_fenced_and_vague_rules_are_never_rows(tree):
    res = scan([tree("n")])
    assert res["skipped"] == {"marked": 1, "not_if_then": 1}
    assert list(res["marked"].values()) == ["guard-7"]
    assert not any("fenced" in r["rule"] for r in res["rows"])


@pytest.mark.parametrize("session, sid, reason", [(None, SID, "age_unknown"), ("sess-old", "", "age_unknown"),
                                                  (SID, SID, "same_session")])
def test_a_rule_whose_age_cannot_be_shown_is_not_eligible(tree, session, sid, reason):
    res = scan([tree("n", session=session)], sid=sid)
    assert res["rows"] == [] and res["skipped"][reason] == 3


def test_the_guardrail_carries_the_rule_its_condition_and_its_node(tree):
    res = scan([tree("n")])
    store = Store()
    rc, out = apply([r["id"] for r in res["rows"]], res, store)
    assert rc == M.EXIT_OK and len(store.records) == 3
    assert store.records[0] == {"rule": "IF a probe returns empty THEN run a positive control first",
                                "category": "n", "trigger_condition": "a probe returns empty",
                                "source": "auto-promoted from tree node n"}
    assert store.records[1]["rule"] == "IF the store does not answer THEN retry with backoff"
    assert store.records[2]["rule"] == "IF a rule runs on THEN its lines go with it and keep the detail under it"
    assert out[0].startswith("DECISION RULE PROMOTED: IF a probe") and "-> guard-101" in out[0]


def test_apply_marks_each_rule_once_and_a_rerun_adds_nothing(tree):
    leaf = tree("n")
    res = scan([leaf])
    ids = [r["id"] for r in res["rows"]]
    store = Store()
    assert apply(ids, res, store)[0] == M.EXIT_OK
    body = Path(leaf["file"]).read_text(encoding="utf-8")
    assert f"{R1} [promoted: guard-101]" in body and body.count("[promoted:") == 4
    assert ("- IF the store does not answer THEN retry with backoff — source: g-1-02 "
            "[promoted: guard-102] — applied: 2 (2026-11-01)") in body
    again = scan([leaf])
    assert again["rows"] == [] and again["skipped"]["marked"] == 4
    rc, out = apply(ids, again, store)
    assert rc == M.EXIT_OK and len(store.records) == 3 and out[0].startswith("ALREADY PROMOTED")


def test_the_marker_leaves_the_applied_stamp_where_its_readers_look(tree):
    leaf = tree("n", rules=(R2,))
    res = scan([leaf])
    apply([res["rows"][0]["id"]], res, Store())
    line = next(l for l in Path(leaf["file"]).read_text(encoding="utf-8").split("\n") if "promoted" in l)
    assert M.APPLIED.search(line)                                   # decision-rules-increment.py
    cov = importlib.util.spec_from_file_location("cov", SCRIPTS / "decision-rules-coverage.py")
    mod = importlib.util.module_from_spec(cov)
    cov.loader.exec_module(mod)
    assert mod.stamp_of([line]) == (2, "2026-11-01")                # the Step 2.55 census
    assert scan([leaf])["rows"] == []


def test_the_id_survives_an_applied_counter_bump(tree):
    a = scan([tree("a", rules=(R2,))])["rows"][0]["id"]
    b = scan([tree("a", rules=(R2.replace("applied: 2", "applied: 3"),))])["rows"][0]["id"]
    assert a == b


def test_a_store_refusal_leaves_the_rule_unmarked_and_names_the_nearest(tree):
    leaf = tree("n", rules=(R1,))
    before = Path(leaf["file"]).read_bytes()
    res = scan([leaf])
    err = '[store-dupe-warn] advisory\n{"error": "near_duplicate", "nearest_id": "guard-42", "similarity": 0.93}\n'
    store = Store(rc=1, err=err)
    rc, out = apply([res["rows"][0]["id"]], res, store)
    assert rc == M.EXIT_REFUSED and len(store.records) == 1
    assert "near_duplicate of guard-42" in out[0] and "unmarked" in out[0]
    assert Path(leaf["file"]).read_bytes() == before


def test_an_id_the_plan_does_not_list_refuses_the_whole_call(tree):
    leaf = tree("n")
    before = Path(leaf["file"]).read_bytes()
    res = scan([leaf])
    store = Store()
    rc, out = apply([res["rows"][0]["id"], "n:0000000000"], res, store)
    assert rc == M.EXIT_INPUT and store.records == [] and out[-1].startswith("Nothing was written")
    assert Path(leaf["file"]).read_bytes() == before


def test_a_marker_that_does_not_land_is_reported_with_its_guardrail(tree):
    leaf = tree("n", rules=(R1,))
    res = scan([leaf])
    rc, out = apply([res["rows"][0]["id"]], res, Store(), land=lambda p, d: "NOT in the store yet (differs)")
    assert rc == M.EXIT_HALF and "guard-101 was written" in out[0] and "not landed" in out[0]


def test_a_rule_that_changed_before_the_marker_is_not_marked(tree):
    leaf = tree("n", rules=(R1,))
    res = scan([leaf])
    Path(leaf["file"]).write_text(node_text(rules=(R1 + " (edited)",)), encoding="utf-8")
    rc, out = apply([res["rows"][0]["id"]], res, Store())
    assert rc == M.EXIT_HALF and "changed or went away" in out[0]
    assert "[promoted:" not in Path(leaf["file"]).read_text(encoding="utf-8")


def test_a_crlf_node_keeps_its_line_endings_and_lands_the_stamped_bytes(tree):
    leaf = tree("n", rules=(R1,))
    p = Path(leaf["file"])
    p.write_bytes(node_text(rules=(R1,)).replace("\n", "\r\n").encode("utf-8"))
    res = scan([leaf])
    sent = []
    stamp = lambda path: path.write_bytes(path.read_bytes() + b"stamped\r\n")  # noqa: E731
    rc, _ = apply([res["rows"][0]["id"]], res, Store(), land=lambda path, d: sent.append(d) or LANDED,
                  stamp_file=stamp)
    raw = p.read_bytes()
    assert rc == M.EXIT_OK and raw.count(b"\n") == raw.count(b"\r\n") and sent == [raw]


def test_plan_prints_each_id_and_json_parses(tree, capsys):
    res = scan([tree("n"), tree("m", ur=0.1)])
    M.print_plan(res, SID, False)
    text = capsys.readouterr().out.splitlines()
    assert text[0].startswith("decision-rule-promote: 3 eligible rule(s) in 1 qualifying of 2 leaves")
    assert [l.split("\t")[0] for l in text[1:]] == [r["id"] for r in res["rows"]]
    M.print_plan(res, "", True)
    doc = json.loads(capsys.readouterr().out)
    assert doc["eligible"] == 3 and doc["sid"] is None and doc["skipped"]["marked"] == 1


def test_an_unreadable_node_is_reported_and_the_rest_still_scanned(tree):
    good = tree("n")
    res = scan([{"key": "gone", "file": "/nonexistent/x.md", "utility_ratio": 1, "retrieval_count": 9},
                {"key": "nofile", "utility_ratio": 1, "retrieval_count": 9}, good])
    assert [u["node"] for u in res["unreadable"]] == ["gone", "nofile"] and len(res["rows"]) == 3


def test_main_exits_2_on_an_unreadable_tree_index_and_1_on_apply_without_ids(monkeypatch, capsys):
    def boom():
        raise SystemExit(1)
    monkeypatch.setitem(sys.modules, "tree", types.SimpleNamespace(read_tree=boom, get_all_leaves=list))
    assert M.main(["--plan"]) == M.EXIT_TREE
    assert M.main(["--apply"]) == M.EXIT_INPUT


def test_main_plans_from_the_tree_index_with_this_session(tree, monkeypatch, capsys):
    leaf = tree("n")
    monkeypatch.setitem(sys.modules, "tree", types.SimpleNamespace(
        read_tree=lambda: {"nodes": {}}, get_all_leaves=lambda t: [leaf], resolve_node_path=Path))
    monkeypatch.setenv("MIND_SID", SID)
    assert M.main(["--plan", "--json"]) == M.EXIT_OK
    assert json.loads(capsys.readouterr().out)["eligible"] == 3
    monkeypatch.setenv("MIND_SID", "sess-old")
    assert M.main(["--plan", "--json"]) == M.EXIT_OK
    assert json.loads(capsys.readouterr().out)["skipped"]["same_session"] == 3


def test_the_wrapper_follows_the_pattern_and_reaches_the_module():
    sh = (SCRIPTS / "decision-rule-promote.sh").read_text(encoding="utf-8")
    assert 'exec python3 "$CORE_ROOT/scripts/decision-rule-promote.py" "$@"' in sh
    assert "set -euo pipefail" in sh and 'cd "$PROJECT_ROOT"' in sh
    r = subprocess.run([BASH, str(SCRIPTS / "decision-rule-promote.sh"), "--help"], capture_output=True,
                       text=True, env=dict(os.environ, STORAGE_BACKEND="local"), timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--plan" in r.stdout and "--apply" in r.stdout and "--ids" in r.stdout


def test_curate_memory_step_2_5_plans_before_it_applies():
    text = CURATE.read_text(encoding="utf-8")
    start = text.index("### Step 2.5:")
    section = text[start:text.index("\n### ", start + 10)]
    assert section.index("decision-rule-promote.sh --plan") < section.index("decision-rule-promote.sh --apply")
    assert "Read node .md" not in section
