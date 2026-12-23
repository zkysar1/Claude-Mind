"""idea-clusters: /aspirations-evolve Step 3's Idea goal signal check, by script.

Pins the "Idea:" title prefix (a mid-title match is not an idea), the terminal
statuses left out, grouping by category with the aspiration id as fallback,
the threshold and the largest-first order, that an unreadable query exits 2
with an error instead of an empty result, and that evolve calls the script.
No daemon: rows come from a file or the query helper is replaced.
"""

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("ic", SCRIPTS / "idea-clusters.py")
ic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ic)


def _row(gid, title, status="pending", category="", asp="asp-1"):
    return {"goal_id": gid, "asp_id": asp, "source": "world", "title": title,
            "status": status, "category": category}


def test_prefix_and_terminal_statuses():
    rows = [
        _row("g-1-1", "Idea: cache the tree", category="retrieval"),
        _row("g-1-2", "Investigate: why the Idea: tag drifts", category="retrieval"),
        _row("g-1-3", "idea: lower case counts", category="retrieval"),
        _row("g-1-4", "Idea: done already", status="completed", category="retrieval"),
        _row("g-1-5", "Idea: split", status="decomposed", category="retrieval"),
        _row("g-1-6", "Idea: blocked still open", status="blocked", category="retrieval"),
    ]
    out = ic.cluster(rows, 3)
    assert out["idea_count"] == 3
    assert [g["goal_id"] for g in out["clusters"][0]["goals"]] == ["g-1-1", "g-1-3", "g-1-6"]


def test_grouping_threshold_and_order():
    rows = [_row(f"g-2-{i}", f"Idea: a{i}", category="alpha") for i in range(3)]
    rows += [_row(f"g-3-{i}", f"Idea: b{i}", category="beta") for i in range(4)]
    rows += [_row(f"g-4-{i}", f"Idea: c{i}", category="gamma") for i in range(2)]
    rows += [_row(f"g-5-{i}", f"Idea: d{i}", asp="asp-9") for i in range(3)]
    out = ic.cluster(rows, 3)
    assert out["idea_count"] == 12 and out["threshold"] == 3
    assert [(c["category"], c["count"]) for c in out["clusters"]] == [
        ("beta", 4), ("alpha", 3), ("aspiration asp-9", 3)]
    assert len(ic.cluster(rows, 2)["clusters"]) == 4


def test_rows_file_cli(tmp_path, capsys):
    f = tmp_path / "rows.json"
    f.write_text(json.dumps([_row(f"g-6-{i}", f"Idea: x{i}", category="k") for i in range(3)]))
    assert ic.main(["--rows-file", str(f)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["clusters"][0]["category"] == "k" and out["clusters"][0]["count"] == 3


def test_unreadable_query_is_an_error(tmp_path, capsys, monkeypatch):
    for text in ("not json", json.dumps({"error": "no_store"}), json.dumps({"rows": []})):
        f = tmp_path / "bad.json"
        f.write_text(text)
        assert ic.main(["--rows-file", str(f)]) == 2
        assert "error" in json.loads(capsys.readouterr().out)

    def boom():
        raise RuntimeError("aspirations-query exit 1: daemon down")
    monkeypatch.setattr(ic, "query_rows", boom)
    assert ic.main([]) == 2
    assert "daemon down" in json.loads(capsys.readouterr().out)["error"]


def test_evolve_calls_the_script():
    skill = (REPO / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    assert "Bash: idea-clusters.sh" in skill
    assert "Scan active aspirations for accumulated idea goals" not in skill
