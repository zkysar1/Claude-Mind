"""test_target_state_repo_name_identifiers.py — a repository name is not an identifier.

THE FAILURE (measured 2026-12-19, alpha assistant session 47bd6888, filing a
24-goal plan). Every goal carried one shared provenance line recording which
repository commits had been read. Two of those repository names were CamelCase,
so `extract_targets` took them as class identifiers. With no file path in the
goal text, `extract_and_infer_targets` walked the search roots and found three
handlers that name both repositories (they wire the repositories together; one
belongs to an unrelated service). `probe_target_state` then read 2/2 identifiers
as already present, and the duplication gate refused all seven goals whose
titles had no intent carve-out. They were filed with an audited override
(g-398-14, g-398-15, g-398-16, g-398-17, g-398-19, g-391-337, g-391-340); a
direct gate run showed target_state as the only failing check on each.

A repository name is a location, never a symbol a goal implements, so
`extract_and_infer_targets` drops identifiers equal to a directory directly
under a search root before it infers target files. Explicit target files are
untouched: that path never reads the search roots.

Each test pins one outcome:
  - repo names in a provenance line infer nothing (RED on the unfixed code)
  - class names beside a repo name infer only their own file (RED unfixed: the
    repo-name pair dragged in the handler that names both repositories)
  - without search roots, extract_targets keeps the names (the filter needs roots)
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

TS_PATH = CORE_SCRIPTS / "_target_state.py"
spec = importlib.util.spec_from_file_location("_target_state", TS_PATH)
ts_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ts_mod)

extract_targets = ts_mod.extract_targets
extract_and_infer_targets = ts_mod.extract_and_infer_targets

TITLE = "Copy the default plan into each record at creation"
PROVENANCE = "CONTEXT: code was read at WidgetService a1b2c3d and GadgetLedger e4f5a6b."


def _workspace(tmp_path):
    """A multi-repo workspace: two repos plus a third that names both."""
    ws = tmp_path / "ws"
    (ws / "WidgetService").mkdir(parents=True)
    (ws / "GadgetLedger").mkdir()
    (ws / "Bridge").mkdir()
    (ws / "Bridge" / "handler.py").write_text(
        "TARGETS = ['WidgetService', 'GadgetLedger']\n", encoding="utf-8")
    return ws


def test_repo_names_in_a_provenance_line_infer_nothing(tmp_path):
    ws = _workspace(tmp_path)
    desc = PROVENANCE + " Copy the default plan into each record when it is created."
    ex = extract_and_infer_targets(TITLE, desc, search_roots=[ws])
    assert "WidgetService" not in ex["identifiers"]
    assert "GadgetLedger" not in ex["identifiers"]
    assert ex["target_files"] == []
    assert ex["target_files_inferred"] is False


def test_class_names_beside_a_repo_name_infer_only_their_file(tmp_path):
    ws = _workspace(tmp_path)
    (ws / "WidgetService" / "plans.py").write_text(
        "class PlanCopier:\n    store = RecordStore()\n", encoding="utf-8")
    desc = PROVENANCE + " Make PlanCopier hand each copy to RecordStore."
    ex = extract_and_infer_targets(TITLE, desc, search_roots=[ws])
    assert ex["target_files_inferred"] is True
    assert [Path(p).name for p in ex["target_files"]] == ["plans.py"]
    assert {"PlanCopier", "RecordStore"} <= set(ex["identifiers"])


def test_without_search_roots_extract_targets_keeps_the_names():
    ex = extract_targets(TITLE, PROVENANCE)
    assert {"WidgetService", "GadgetLedger"} <= set(ex["identifiers"])
