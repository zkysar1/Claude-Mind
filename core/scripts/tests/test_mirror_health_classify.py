"""`mirror-health.sh --classify`: one call that classifies every streak path.

/reconcile-owncloud-conflicts Step 0 had the model cat the streaks file and run
one `py -3 -c "... merge_handler_for(...)"` per path, then Step 1 cat the file
again. --classify asks the same lookup --refreezes uses (mirror_health
._merge_lookup, one source) about every int-valued entry in one process. These
tests pin: class a/b/unknown, the refusing flag read from the handler's code,
the reserved alert key skipped, a blind input exiting 2 with no list, nothing
written, and the unchanged _handler_registered contract.
"""
import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("_mh_classify_uut",
                                               SCRIPTS / "mirror_health.py")
mh = importlib.util.module_from_spec(_spec)
sys.modules["_mh_classify_uut"] = mh
_spec.loader.exec_module(mh)

import coordination_merge as cm  # noqa: E402

NODE = "world/knowledge/tree/system/x.md"
PLAIN = "world/conventions/zz-not-a-store-q7.md"


def _streaks(tmp_path, monkeypatch, data):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    (tmp_path / "owncloud-conflict-streaks.json").write_text(
        data if isinstance(data, str) else json.dumps(data))


def test_real_lookup_gives_class_a_with_name_and_class_b():
    rows = mh.classify_paths([(NODE, 5), (PLAIN, 3)], mh._merge_lookup())
    assert rows[0] == {"path": NODE, "count": 5, "handler": "merge_tree_node_md",
                       "refusing_handler": True, "class": "a"}
    assert rows[1] == {"path": PLAIN, "count": 3, "handler": None,
                       "refusing_handler": False, "class": "b"}


def test_a_raising_lookup_is_unknown_with_its_error():
    def boom(path):
        raise RuntimeError("no such root")
    (row,) = mh.classify_paths([(PLAIN, 4)], boom)
    assert row["class"] == "unknown" and row["handler"] is None
    assert row["refusing_handler"] is None and "no such root" in row["error"]


def test_refusal_is_read_from_the_code_not_a_list():
    """Positive control over the real registry: every registered handler gets a
    True/False answer, the tree-node handler refuses, and a plain line-union
    does not."""
    handlers = {h.__name__: h for h in cm._HANDLERS.values()}
    handlers["merge_tree_node_md"] = cm.merge_handler_for(NODE)  # branch 6
    answers = {n: mh._can_refuse(h) for n, h in handlers.items()}
    assert None not in answers.values(), answers
    assert answers["merge_tree_node_md"] is True
    assert False in answers.values()


def test_can_refuse_skips_nested_defs_and_sees_a_bare_return():
    def nested_only(a, b):
        def helper():
            return None
        return a + b

    def bare(a, b):
        if a:
            return
        return b

    assert mh._can_refuse(nested_only) is False
    assert mh._can_refuse(bare) is True
    assert mh._can_refuse(lambda a, b: None) is None
    assert mh._can_refuse(len) is None


def test_handler_registered_contract_is_unchanged(monkeypatch):
    assert mh._handler_registered(NODE) is True
    assert mh._handler_registered(PLAIN) is False

    def no_module():
        raise ImportError("coordination_merge")
    monkeypatch.setattr(mh, "_merge_lookup", no_module)
    assert mh._handler_registered(NODE) is None


def test_cli_classifies_every_int_entry_and_writes_nothing(tmp_path, monkeypatch,
                                                           capsys):
    _streaks(tmp_path, monkeypatch, {PLAIN: 3, NODE: 9, "world/a.md": 1,
                                     "#alerted": {NODE: "2026-12-20T06:00:00"}})
    before = sorted(p.name for p in tmp_path.iterdir())
    assert mh.main(["--classify", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["source"] == "streaks" and isinstance(out["age_min"], float)
    assert [r["path"] for r in out["paths"]] == [NODE, PLAIN, "world/a.md"]
    assert [r["count"] for r in out["paths"]] == [9, 3, 1]
    assert out["counts"] == {"a": 1, "b": 2, "unknown": 0}
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_cli_text_names_class_handler_and_refusal(tmp_path, monkeypatch, capsys):
    _streaks(tmp_path, monkeypatch, {NODE: 9, PLAIN: 3})
    assert mh.main(["--classify"]) == 0
    out = capsys.readouterr().out
    assert "2 path(s) in the streaks file" in out
    assert "class a 1, b 1, unknown 0" in out
    assert f"a  merge_tree_node_md (can refuse)  {NODE}" in out
    assert f"b  no handler  {PLAIN}" in out


def test_empty_streaks_is_an_empty_list_not_an_error(tmp_path, monkeypatch, capsys):
    _streaks(tmp_path, monkeypatch, {})
    assert mh.main(["--classify", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["paths"] == []


def test_unreadable_streaks_exit_2_with_no_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    for data in (None, "", "{not json", "[1, 2]"):
        if data is not None:
            _streaks(tmp_path, monkeypatch, data)
        assert mh.main(["--classify", "--json"]) == 2
        cap = capsys.readouterr()
        assert cap.out == ""
        assert "nothing classified" in cap.err


def test_missing_coordination_merge_exits_2_not_all_unknown(tmp_path, monkeypatch,
                                                            capsys):
    _streaks(tmp_path, monkeypatch, {PLAIN: 3})

    def no_module():
        raise ImportError("No module named 'coordination_merge'")
    monkeypatch.setattr(mh, "_merge_lookup", no_module)
    assert mh.main(["--classify"]) == 2
    cap = capsys.readouterr()
    assert cap.out == "" and "cannot import coordination_merge" in cap.err


def test_path_flag_classifies_without_the_streaks_file(tmp_path, monkeypatch,
                                                       capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    assert mh.main(["--classify", "--path", NODE, "--path", PLAIN, "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["source"] == "paths" and out["age_min"] is None
    assert [(r["path"], r["class"], r["count"]) for r in out["paths"]] == [
        (NODE, "a", None), (PLAIN, "b", None)]
    assert mh.main(["--path", NODE]) == 2


def test_skill_steps_0_and_1_read_the_call():
    text = (ROOT / ".claude/skills/reconcile-owncloud-conflicts/SKILL.md"
            ).read_text(encoding="utf-8")
    step0 = text.split("## Step 0", 1)[1].split("\n## ", 1)[0]
    step1 = text.split("### Step 1", 1)[1].split("\n### ", 1)[0]
    assert "mirror-health.sh --classify" in step0
    assert "py -3 -c" not in step0
    assert "cat mind_api/state/owncloud-conflict-streaks.json" not in step1
