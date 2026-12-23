"""A call the harness refused is carried into the post-compaction banner ().

The record shapes are the ones Claude Code 2.1.354 wrote for a deny rule on a
file write, a deny rule on a command, a built-in safety check and a hook gate
(measured on g-378-19629).
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
import _paths  # noqa: E402

TARGET = CORE_SCRIPTS / "postcompact-restore.py"

RULE_WRITE = {"decision": "reject", "source": "config", "reasonType": "rule", "reasonCode": "rule:flagSettings"}
RULE_BASH = {"decision": "reject", "source": "config", "reasonType": "subcommandResults", "reasonCode": "rule:projectSettings"}
SAFETY = {"decision": "reject", "source": "config", "reasonType": "safetyCheck", "reasonCode": "safetyCheck"}
HOOK = {"decision": "reject", "source": "hook", "reasonType": "hook"}
ACCEPT = {"decision": "accept", "source": "config", "reasonType": "rule"}


def _load(monkeypatch, tmp_path):
    agent_dir = tmp_path / "agents" / "refusedagent"
    (agent_dir / "session").mkdir(parents=True)
    world_dir = tmp_path / "world"
    world_dir.mkdir()
    monkeypatch.setenv("MIND_AGENT", "refusedagent")
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("LOOP_PROFILE", raising=False)
    monkeypatch.setattr(_paths, "AGENT_DIR", agent_dir)
    monkeypatch.setattr(_paths, "WORLD_DIR", world_dir)
    spec = importlib.util.spec_from_file_location("pcr_refused", TARGET)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "CHECKPOINT_PATH", agent_dir / "session" / "compact-checkpoint.yaml")
    monkeypatch.setattr(mod, "ITERATION_CKPT_PATH", agent_dir / "session" / "iteration-checkpoint.json")
    return mod


def _call(uid, name, args, decision):
    """The assistant tool_use record and the user tool_result record of one call."""
    use = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": uid, "name": name, "input": args}]}}
    result = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": uid, "is_error": decision["decision"] == "reject",
         "content": "x"}]}, "permissionDecision": decision}
    return [use, result]


def _transcript(tmp_path, *calls, name="t.jsonl"):
    path = tmp_path / name
    records = [r for call in calls for r in call]
    lines = ["not json", json.dumps({"type": "user", "message": {"role": "user", "content": "\"tool_use\""}})]
    path.write_text("\n".join(lines + [json.dumps(r) for r in records]) + "\n", encoding="utf-8")
    return path


def test_refusals_are_listed_with_command_shape_and_rule(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    path = _transcript(
        tmp_path,
        _call("u1", "Write", {"file_path": "/store/guarded.yaml", "content": "secret-body"}, RULE_WRITE),
        _call("u2", "Bash", {"command": "cp a.yaml\n  /store/guarded.yaml"}, RULE_BASH),
        _call("u3", "Bash", {"command": "rm -rf scratch"}, SAFETY),
        _call("u4", "Read", {"file_path": "/repo/already-read.md"}, HOOK),
        _call("u5", "Bash", {"command": "echo allowed-call"}, ACCEPT),
    )

    block = mod._refused_calls_block(str(path))

    assert "  - Write: /store/guarded.yaml  [rule:flagSettings]" in block
    assert "  - Bash: cp a.yaml /store/guarded.yaml  [rule:projectSettings]" in block
    assert "  - Bash: rm -rf scratch  [safetyCheck]" in block
    assert "already-read.md" not in block  # a hook gate asks for a corrected retry
    assert "allowed-call" not in block
    assert "secret-body" not in block  # only the path or command, never the payload


def test_a_repeat_is_listed_once_and_the_cap_keeps_the_newest(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    calls = [_call(f"u{i}", "Bash", {"command": f"step-{i:02d}"}, RULE_BASH) for i in range(10)]
    calls.append(_call("again", "Bash", {"command": "step-00"}, RULE_BASH))

    block = mod._refused_calls_block(str(_transcript(tmp_path, *calls)))

    assert block.count("step-00") == 1  # the repeat moved step-00 to the newest end
    assert "(2 older ones not shown)" in block
    assert "step-01" not in block and "step-02" not in block
    assert "step-03" in block and "step-09" in block


def test_only_the_tail_of_a_long_transcript_is_read(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    old = _call("u1", "Bash", {"command": "old-refusal " + "x" * 400}, RULE_BASH)
    new = _call("u2", "Bash", {"command": "new-refusal"}, RULE_BASH)
    path = _transcript(tmp_path, old, new)
    tail = sum(len(json.dumps(r)) + 1 for r in new) + 20  # reaches back into the old result

    block = mod._refused_calls_block(str(path), scan_bytes=tail)

    assert "new-refusal" in block
    assert "old-refusal" not in block


def test_nothing_to_say(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    clean = _transcript(tmp_path, _call("u1", "Bash", {"command": "ls"}, ACCEPT))

    assert mod._refused_calls_block("") == ""
    assert mod._refused_calls_block(str(tmp_path / "absent.jsonl")) == ""
    assert mod._refused_calls_block(str(clean)) == ""


@pytest.mark.parametrize("branch", ["delegate", "game-character"])
def test_every_banner_is_preceded_by_the_block(monkeypatch, tmp_path, capsys, branch):
    mod = _load(monkeypatch, tmp_path)
    path = _transcript(tmp_path, _call("u1", "Write", {"file_path": "/store/guarded.yaml"}, RULE_WRITE))
    if branch == "delegate":  # main() returns at its first branch
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "isSidechain": True}) + "\n")
    else:
        monkeypatch.setenv("LOOP_PROFILE", "game-character")
    monkeypatch.setenv("MIND_TRANSCRIPT_PATH", str(path))

    mod.main()

    out = capsys.readouterr().out
    assert "REFUSED CALLS" in out and "/store/guarded.yaml" in out
    assert out.index("REFUSED CALLS") < out.index("=== CONTEXT RESTORED")
