"""The binding /start writes carries the mode the /start command asked for ().

On 2026-12-27 a served character called "page-reader" got a bare `/start`. The Mind read
the name as a mode, bound the session as reader, primed read-only and ended its turn. It
never ran start-state-writes.sh, whose check (g-374-17946) would have refused, so the
binding write, the first write of a start, asks the same question.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SID = "33333333-3333-3333-3333-333333333333"


def _load_writer():
    spec = importlib.util.spec_from_file_location("session_binding_write", CORE_SCRIPTS / "session-binding-write.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WRITER = _load_writer()


def _root(tmp_path: Path, agent: str, *typed: str) -> Path:
    """A workspace with one agent and, when `typed` is given, a transcript of those /start lines."""
    (tmp_path / "agents" / agent).mkdir(parents=True)
    (tmp_path / "agents" / agent / "local-paths.conf").write_text("WORLD_PATH=/w\n")
    if typed:
        path = tmp_path / ".zakcode" / "transcripts" / f"{SID}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps(
            {"type": "user", "message": {"role": "user", "content": f"/start {args}"}}) + "\n" for args in typed))
    return tmp_path


def _bind(root: Path, agent: str, mode: str, start: bool = True) -> str:
    return WRITER.write_binding(SID, agent, mode, retire_legacy=start, project_root=root).read_text()


def _bindings(root: Path) -> list:
    return list(root.glob("agents/*/sessions/*/binding.yaml"))


@pytest.mark.parametrize("name,wrong", [
    ("page-reader", "reader"), ("grove", "reader"), ("pearl-assistant", "assistant")])
def test_a_bare_start_is_bound_autonomous_whatever_the_name(tmp_path, name, wrong):
    root = _root(tmp_path, name, name)
    with pytest.raises(ValueError, match="asked for 'autonomous'.*--mode autonomous"):
        _bind(root, name, wrong)
    assert _bindings(root) == []
    assert "mode: autonomous\n" in _bind(root, name, "autonomous")


@pytest.mark.parametrize("mode", ["reader", "assistant"])
def test_a_mode_a_person_typed_is_kept(tmp_path, mode):
    root = _root(tmp_path, "page-reader", f"page-reader --mode {mode}")
    assert f"mode: {mode}\n" in _bind(root, "page-reader", mode)


def test_the_newest_start_decides(tmp_path):
    root = _root(tmp_path, "grove", "grove", "grove --mode reader")
    assert "mode: reader\n" in _bind(root, "grove", "reader")


def test_a_stop_lands_its_session_in_another_mode(tmp_path):
    """/stop writes the same file without --retire-legacy, in the session its /start opened."""
    root = _root(tmp_path, "grove", "grove")
    assert "mode: assistant\n" in _bind(root, "grove", "assistant", start=False)


@pytest.mark.parametrize("case", ["none", "garbage", "directory", "other agent"])
def test_a_transcript_that_tells_nothing_refuses_nothing(tmp_path, case):
    root = _root(tmp_path, "grove", *([] if case == "none" else ["other" if case == "other agent" else "grove"]))
    path = root / ".zakcode" / "transcripts" / f"{SID}.jsonl"
    if case == "garbage":
        path.write_bytes(b"\xff\xfe{not json\n[1]\n")
    elif case == "directory":
        path.unlink()
        path.mkdir()
    assert "mode: reader\n" in _bind(root, "grove", "reader")


def test_the_command_refuses_with_rc_2_and_names_the_mode(tmp_path, monkeypatch, capsys):
    root = _root(tmp_path, "page-reader", "page-reader")
    monkeypatch.setattr(WRITER, "_project_root", lambda: root)
    args = ["--sid", SID, "--agent", "page-reader", "--retire-legacy", "--mode"]
    assert WRITER.main([*args, "reader"]) == 2
    assert "asked for 'autonomous'" in capsys.readouterr().err
    assert WRITER.main([*args, "autonomous"]) == 0
