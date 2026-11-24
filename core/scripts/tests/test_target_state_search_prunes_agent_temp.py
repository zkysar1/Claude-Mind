""": a bare-basename search must not walk an agent's temp/ scratch store."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _target_state as ts


def _tree(tmp_path):
    (tmp_path / "agents" / "a1" / "temp" / "deep").mkdir(parents=True)
    (tmp_path / "agents" / "a1" / "temp" / "deep" / "only-in-temp.sh").write_text("x")
    (tmp_path / "pkg" / "temp").mkdir(parents=True)
    (tmp_path / "pkg" / "temp" / "kept.sh").write_text("x")
    (tmp_path / "pkg" / "real.sh").write_text("x")
    return tmp_path


def test_agent_temp_is_not_searched(tmp_path):
    root = _tree(tmp_path)
    assert ts._resolve_target_paths(root, "only-in-temp.sh") == []


def test_a_repo_temp_dir_is_still_searched(tmp_path):
    root = _tree(tmp_path)
    assert [p.name for p in ts._resolve_target_paths(root, "kept.sh")] == ["kept.sh"]
    assert [p.name for p in ts._resolve_target_paths(root, "real.sh")] == ["real.sh"]
