"""_yaml_dump.dump_text: libyaml's text of a working-memory file reads back as the same data.

g-374-18070: the pure emitter took 9.45 s on a 5.3 MB file whose lock counts as abandoned
after 10 s. What is compared is type and key order, not only ==: True == 1 and 1 == 1.0.
"""
from __future__ import annotations

import ast
import datetime
import random
import re
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(CORE_SCRIPTS.parent.parent))

import _yaml_dump  # noqa: E402
from _yaml_load import safe_load  # noqa: E402

LIBYAML = pytest.mark.skipif(not hasattr(yaml, "CSafeDumper"), reason="this PyYAML has no libyaml")
LONE = "half a pair \ud83d here"

VALUES = {
    "dates": [datetime.date(2026, 12, 25), datetime.datetime(2026, 12, 25, 9, 25, 1),
              "2026-12-25", "2026-12-25T09:25:01", "09:25", "12:30:45"],
    "text like something else": ["1", "1.0", "-0", "0x1f", "0o17", "017", "1e5", "1_000", ".inf", "nan",
                                 "true", "No", "on", "null", "~", "", " ", "=", "<<", "-", "- a", "? a",
                                 "key: value", "a #b", "#b", "&a", "*a", "!a", "!!str a", "%a", "@a", "`a",
                                 "{a", "[a", "'", '"', "\\", "---", "...", "|", ">"],
    "numbers": [0, -1, 10**30, 1.0, 1e100, 0.1, float("inf"), True, False, None],
    "empty": [{}, [], "", None, {"": ""}, [[]], [{}]],
    "white space": [" a", "a ", "a  b", "a\tb", "\ta", "a\nb", "a\n", "\na", "a\n\n", "a\n  b\nc", "a\r\nb", "a\rb"],
    "unicode": ["Zürich", "生活", "🙂 smile", "a\u00a0b", "a\u2028b", "a\u2029b", "a\x85b", "\ufeffa", "a\x00b",
                "a\x07b", "a\x1bb", "a\x7fb", "\ue000", "\uffff", "e\u0301", "\U0010ffff"],
    "long": ["word " * 400, "x" * 5000, ("a: b, " * 60) + "\n" + "c" * 200, "生" * 300, "a\\ " * 100,
             "'\" " * 100, "  lead and trail  " * 20],
}


def shape(value):
    if isinstance(value, dict):
        return ["dict"] + [(shape(k), shape(v)) for k, v in value.items()]
    if isinstance(value, list):
        return ["list"] + [shape(v) for v in value]
    return (type(value).__name__, repr(value))


def reads_back(data):
    text = _yaml_dump.dump_text(data)
    text = text.encode("utf-8").decode("utf-8")  # what the file does to it
    want = shape(data)
    assert shape(yaml.load(text, Loader=yaml.SafeLoader)) == want
    assert shape(safe_load(text)) == want


@pytest.mark.parametrize("name", sorted(VALUES))
def test_each_kind_of_value_reads_back_as_itself(name):
    for value in VALUES[name]:
        reads_back({"slots": {"list": [value], "map": {"v": value}, "top": value}})
        if isinstance(value, str):
            reads_back({value: "as a key"})


def test_key_order_and_a_shared_value_survive():
    shared = {"b": 1, "a": 2}
    reads_back({"z": shared, "a": [shared, shared], "m": {"y": 1, "x": 2, "10": 3, "9": 4}})


def test_random_texts_read_back():
    rng = random.Random(18070)
    pieces = [" ", "  ", "\n", "\t", ": ", " #", "- ", "'", '"', "\\", "%", "é", "生", "🙂", "a", "word", "0", ",",
              "\u2028", "\x85", "\x01", "{", "]", "&", "*", "!", "|", ">", "?", "~", "\r"]
    reads_back([{"t": "".join(rng.choices(pieces, k=rng.randrange(1, 90)))} for _ in range(3000)])


def test_half_a_character_pair_is_still_written_and_read_and_it_is_said_once(monkeypatch, capsys):
    monkeypatch.setattr(_yaml_dump, "_said", set())
    data = {"slots": {"note": LONE, "after": "生活"}}
    text = _yaml_dump.dump_text(data)
    text.encode("utf-8")
    assert shape(safe_load(text)) == shape(data)
    _yaml_dump.dump_text(data)
    assert capsys.readouterr().err.count("slow emitter") == 1


@LIBYAML
def test_libyaml_writes_and_the_slow_emitter_does_not_run(monkeypatch):
    used = []
    real = yaml.dump
    monkeypatch.setattr(yaml, "dump", lambda data, *a, **k: used.append(k["Dumper"]) or real(data, *a, **k))
    _yaml_dump.dump_text({"a": "b"})
    assert used == [yaml.CSafeDumper]


def test_without_libyaml_the_file_is_written_and_it_is_said_once(monkeypatch, capsys):
    monkeypatch.delattr(yaml, "CSafeDumper", raising=False)
    monkeypatch.setattr(_yaml_dump, "_said", set())
    reads_back(VALUES)
    _yaml_dump.dump_text({"a": 1})
    assert capsys.readouterr().err.count("no libyaml") == 1


def test_what_no_reader_can_load_is_refused_not_written():
    with pytest.raises(yaml.YAMLError):
        _yaml_dump.dump_text({"a": object()})


def test_the_service_and_the_script_write_the_same_bytes(tmp_path):
    import wm
    from mind_api.src.endpoints import wm_write
    data = {"slots": VALUES, "note": LONE}
    wm.write_yaml(tmp_path / "script.yaml", data)
    wm_write._write_wm(tmp_path / "service.yaml", data)
    script = (tmp_path / "script.yaml").read_bytes()
    assert script == (tmp_path / "service.yaml").read_bytes()
    assert shape(wm.read_yaml(tmp_path / "script.yaml")) == shape(data)


# -- every program that touches the file ----------------------------------------
# Found by reading the sources, not from a list: a list cannot name the writer it forgot (two were).

REPO = CORE_SCRIPTS.parent.parent
NAMES_THE_FILE = re.compile(r"working-memory\.yaml|wm_path|WM_PATH")  # also inside a longer name
#: What puts the text into the file: the helper itself, or the one writer of the scripts and that of the service.
WRITES = {"dump_text", "write_yaml", "_write_wm"}
#: Programs that name the file and dump YAML, but not into it. Add one only after reading where its text goes.
DUMPS_ELSEWHERE = {
    "core/scripts/_yaml_dump.py": "the helper itself",
    "core/scripts/_fileops.py": "locked_write_yaml and locked_modify_yaml, which use libyaml",
    "core/scripts/framework_pull.py": "the release record",
    "core/scripts/precompact-checkpoint.py": "the compact checkpoint",
    "mind_api/src/endpoints/wm.py": "the text of an answer, no file",
}


def _programs():
    for top in ("core", "mind_api/src", ".claude"):
        for path in sorted((REPO / top).rglob("*.py")):
            source = path.read_text(encoding="utf-8", errors="replace")
            if "tests" not in path.parts and NAMES_THE_FILE.search(source):
                yield path.relative_to(REPO).as_posix(), ast.parse(source)


def _yaml_calls(tree, names):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr in names and isinstance(n.func.value, ast.Name) and n.func.value.id.strip("_") == "yaml"]


def _writes(tree):
    """Is one of WRITES called, plain or as wm.write_yaml?"""
    return any(isinstance(n, ast.Call) and ast.unparse(n.func).removeprefix("wm.") in WRITES for n in ast.walk(tree))


def test_every_writer_of_the_file_uses_the_helper():
    trees = dict(_programs())
    own = {p for p, t in trees.items() if _yaml_calls(t, ("dump", "safe_dump", "dump_all", "safe_dump_all"))}
    assert own == set(DUMPS_ELSEWHERE)
    writers = {p for p, t in trees.items() if _writes(t)}
    assert {"core/scripts/wm.py", "mind_api/src/endpoints/wm_write.py", "core/scripts/goal-failure-counter.py",
            "core/scripts/signal-liveness-canary.py", "core/scripts/body-merge.py"} <= writers  # the search does find writers


def test_no_writer_reads_the_file_with_the_slow_loader_while_it_holds_the_lock():
    """The pure loader needs 4 s for a 5 MB file, loop_state_cas_retry reads twice, and the lock lasts 10 s."""
    slow = []
    for path, tree in _programs():
        if _writes(tree):
            slow += ["%s:%d" % (path, c.lineno) for c in _yaml_calls(tree, ("safe_load", "load"))
                     if "cfg_path" not in ast.unparse(c)]  # a small config file
    assert slow == []
