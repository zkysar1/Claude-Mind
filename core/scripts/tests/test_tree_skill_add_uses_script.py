"""/tree add in the tree skill calls tree-add-child-node.sh instead of a hand procedure.

The skill used to have the model compute the child's path from the parent, write
the front matter by hand (with the full $MIND_SID) and compose a tree-update.sh
--batch of add-child + propagate. tree-add-child-node.sh does all of that in one
command and adds the parent's `## Children` pointer. These tests pin the skill to
that command and check that every flag the skill names is one the command takes.
"""
import importlib.util
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
SKILL = REPO / ".claude" / "skills" / "tree" / "SKILL.md"
CMD_PY = SCRIPTS / "tree-add-child-node.py"


def _section():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("## Sub-Command: /tree add ")
    end = text.index("\n## Sub-Command:", start + 1)
    return text[start:end]


def _parser_flags():
    spec = importlib.util.spec_from_file_location("tree_add_child_node", CMD_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}

    class Stop(Exception):
        pass

    import argparse

    real = argparse.ArgumentParser.parse_args

    def grab(self, argv=None, namespace=None):
        seen["flags"] = set(self._option_string_actions)
        raise Stop

    argparse.ArgumentParser.parse_args = grab
    try:
        try:
            mod.main([])
        except Stop:
            pass
    finally:
        argparse.ArgumentParser.parse_args = real
    return seen["flags"]


def test_add_section_calls_the_one_command():
    sec = _section()
    assert "bash core/scripts/tree-add-child-node.sh --parent <parent> --key <key>" in sec


def test_add_section_no_longer_hand_composes_the_write():
    sec = _section()
    assert "tree-update.sh --batch" not in sec
    assert '"op": "add-child"' not in sec
    assert "Write {child_path}" not in sec
    assert "child_path =" not in sec


def test_every_flag_the_section_names_is_one_the_command_takes():
    sec = _section()
    named = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", sec))
    assert named, "the section names no flags"
    unknown = named - _parser_flags()
    assert not unknown, "flags the command does not take: %s" % sorted(unknown)


def test_flag_check_catches_an_unknown_flag():
    # control: the same check fails on a flag the command does not have
    assert "--capability-level" not in _parser_flags()
    assert "--poignancy" in _parser_flags()
