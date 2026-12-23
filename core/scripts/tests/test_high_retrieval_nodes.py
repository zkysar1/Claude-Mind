"""high-retrieval-nodes: the reconciliation passes' node list, by script.

Pins the order (rank of the first experience naming a node), dedup, the
per-node experience count and highest retrieval_count, string/missing/bad
tree_nodes_related and retrieval_stats shapes, an unreadable store as an error
(never an empty list), --top passed to the reader, and that execute Phase 4.5
calls the script, only when one of its two reconciliation branches fires. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("hrn", SCRIPTS / "high-retrieval-nodes.py")
hrn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hrn)


def _e(nodes, rc):
    return {"id": "exp-x", "tree_nodes_related": nodes, "retrieval_stats": {"retrieval_count": rc}}


def test_order_dedup_and_counts():
    recs = [_e(["a/b", "c"], 40), _e(["c", "d", "c"], 30), _e("a/b", 9),
            {"id": "exp-y"}, {"tree_nodes_related": ["e"], "retrieval_stats": None}, "junk"]
    out = hrn.nodes(recs)
    assert [r["node"] for r in out] == ["a/b", "c", "d", "e"]
    assert out[0] == {"node": "a/b", "experiences": 2, "max_retrieval_count": 40}
    assert out[1] == {"node": "c", "experiences": 2, "max_retrieval_count": 40}
    assert out[3]["max_retrieval_count"] == 0


def test_cli_and_errors(monkeypatch, tmp_path, capsys):
    seen = []
    monkeypatch.setattr(hrn.subprocess, "run", lambda cmd, **k: seen.append(cmd) or SimpleNamespace(
        returncode=0, stdout=json.dumps([_e(["n1"], 5)]), stderr=""))
    assert hrn.main(["--top", "7"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"nodes": [{"node": "n1", "experiences": 1, "max_retrieval_count": 5}], "experiences_read": 1}
    assert "7" in [str(x) for x in seen[0]]
    for text in ("not json", json.dumps({"error": "down"}), json.dumps({"a": 1})):
        f = tmp_path / "r.json"
        f.write_text(text)
        assert hrn.main(["--records-file", str(f)]) == 2
        assert "error" in json.loads(capsys.readouterr().out)
    monkeypatch.setattr(hrn.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="daemon down"))
    assert hrn.main([]) == 2
    assert "daemon down" in json.loads(capsys.readouterr().out)["error"]


def test_execute_calls_the_script():
    text = (REPO / ".claude/skills/aspirations-execute/SKILL.md").read_text(encoding="utf-8")
    assert "Bash: high-retrieval-nodes.sh --top 10" in text
    assert "experience-read.sh --most-retrieved 10" not in text


def test_execute_reads_only_when_a_branch_fires():
    # Only the two reconciliation branches use the list, so the read sits under their union.
    text = (REPO / ".claude/skills/aspirations-execute/SKILL.md").read_text(encoding="utf-8")
    gate = "IF external_changes OR a hypothesis was CORRECTED:\n    Bash: high-retrieval-nodes.sh --top 10"
    assert gate in text
    assert text.count("high-retrieval-nodes.sh") == 1
    assert text.index(gate) < text.index("IF external_changes:  #") < text.index(
        "ELIF goal resolved a hypothesis with outcome CORRECTED:")
