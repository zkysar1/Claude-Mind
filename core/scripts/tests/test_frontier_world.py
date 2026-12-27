"""_frontier_world.py: skip a frontier-origin-only test in a world that is not the frontier ()."""
import pytest

import _frontier_world as fw


def _world(tmp_path, text):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "compatibility.yaml").write_text(text, encoding="utf-8")
    return tmp_path


def test_read_role_returns_the_declared_role(tmp_path):
    assert fw.read_role(_world(tmp_path, "self_role: downstream\n")) == "downstream"


@pytest.mark.parametrize("text", ["", "self_role: 3\n", "self_role: [a]\n", "other: x\n", "{{{ not yaml"])
def test_read_role_is_none_for_anything_unreadable(tmp_path, text):
    assert fw.read_role(_world(tmp_path, text)) is None


def test_read_role_is_none_when_the_file_is_absent(tmp_path):
    assert fw.read_role(tmp_path) is None


@pytest.mark.parametrize("role", [None, "frontier"])
def test_the_frontier_and_an_unreadable_world_run_the_test(role):
    assert fw.skip_reason(role) is None


@pytest.mark.parametrize("role", ["downstream", "seed"])
def test_any_other_role_skips_and_names_itself(role):
    assert role in fw.skip_reason(role)


def test_a_checkout_with_no_world_skips_and_says_so(tmp_path):
    assert fw.no_world_configured(None, None)
    assert fw.no_world_configured(tmp_path / "world", tmp_path)
    assert "no world is configured" in fw.skip_reason(fw.NO_WORLD)


def test_a_configured_world_is_never_read_as_no_world(tmp_path):
    """Even with an unreadable role, and even when only another tier is a throwaway."""
    assert not fw.no_world_configured(tmp_path / "real-world", None)
    assert not fw.no_world_configured(tmp_path / "real-world", tmp_path / "throwaway")


@pytest.mark.parametrize("role, skipped", [(fw.NO_WORLD, True), (None, False), ("downstream", False), ("frontier", False)])
def test_requires_configured_world_skips_only_where_there_is_none(monkeypatch, role, skipped):
    monkeypatch.setattr(fw, "world_self_role", lambda: role)
    assert fw.requires_configured_world("x").mark.args == (skipped,)


def test_the_mark_follows_the_world_role(monkeypatch):
    monkeypatch.setattr(fw, "world_self_role", lambda: "downstream")
    skip = fw.requires_frontier_world("reads the frontier catalog").mark
    assert skip.name == "skipif" and skip.args == (True,)
    assert "reads the frontier catalog" in skip.kwargs["reason"] and "downstream" in skip.kwargs["reason"]
    monkeypatch.setattr(fw, "world_self_role", lambda: "frontier")
    assert fw.requires_frontier_world("x").mark.args == (False,)
    monkeypatch.setattr(fw, "world_self_role", lambda: None)
    assert fw.requires_frontier_world("x").mark.args == (False,)


@pytest.mark.parametrize("role, present, skipped", [
    ("frontier", False, False), (None, False, False), ("downstream", True, False),
    ("downstream", False, True), ("seed", False, True), (fw.NO_WORLD, True, True)])
def test_a_missing_world_path_skips_only_away_from_the_frontier(tmp_path, role, present, skipped):
    if present:
        (tmp_path / "scripts").mkdir()
    reason = fw.missing_path_reason(role, tmp_path, "scripts")
    assert (reason is not None) is skipped, reason
