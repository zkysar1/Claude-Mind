"""tree-add-child-node: the tree-growth gate's one-command remedy.

The command writes a child node, registers it under its parent and lists it in
the parent's `## Children`. Four test families:

  1. TEXT -- the node text it writes and the pointer it inserts, as pure
     functions: front matter that parses back, LF only, the parent's own
     `## Children` format kept.
  2. FLOW -- the whole command against a fake index (every wrapper call
     replaced) and a temp world: register before the body, never over an
     existing file, a lost reply settled by the read-back, a resume after an
     interruption, and a refusal that leaves nothing behind. Each refusal has a
     control that passes (guard-4374).
  3. POINTER BOUND -- the parent's pointer is skipped when the real
     tree-growth gate would refuse it, or when the parent's local copy is not
     the store's (guard-1050).
  4. PINS + WRAPPER -- the level pairs match their rationale, and the bash
     wrapper runs.

No test reaches a daemon or the real world: conftest pins STORAGE_BACKEND=local,
and WORLD_DIR, resolve_file_path and every wrapper call are replaced.
"""
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "tree-add-child-node.py"
CMD_SH = SCRIPTS / "tree-add-child-node.sh"

_spec = importlib.util.spec_from_file_location("tree_add_child_node", CMD_PY)
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

PARENT_V = "world/knowledge/tree/system/parent-node.md"
PARENT_TEXT = ("---\ntopic: Parent Node\n---\n\n# Parent Node\n\nWhat the parent covers.\n\n"
               "## Decision Rules\n\n- IF a THEN b\n")
BODY = "## What we found\n\n- a measured fact, with its source\n"


# ------------------------------------------------------------------ text


def test_node_text_front_matter_parses_back_and_is_lf():
    text = M.node_text("New Topic", "One line.", BODY, 6, "tree-add-child-node: why", "sid-1",
                       "2026-10-22")
    M.check_front_matter(text, "New Topic", 6, "2026-10-22")
    assert "\r" not in text
    assert text.startswith("---\ntopic: \"New Topic\"\n")
    assert "  session: \"sid-1\"\n" in text
    assert "\n# New Topic\n\nOne line.\n\n## What we found\n" in text
    assert text.endswith("with its source\n")


def test_node_text_keeps_a_body_that_brings_its_own_title():
    text = M.node_text("New Topic", "One line.", "# My Own Title\n\nbody\n", 3, "s", "",
                       "2026-10-22")
    assert "# New Topic" not in text and "One line." not in text
    assert "\n# My Own Title\n\nbody\n" in text
    assert "session:" not in text


def test_add_pointer_appends_a_children_section_when_there_is_none():
    out = M.add_pointer(PARENT_TEXT, "new-topic", "One  line.")
    assert out.endswith("- IF a THEN b\n\n## Children\n\n- **new-topic** -- One line.\n")


def test_add_pointer_joins_the_existing_bullet_list_before_the_next_heading():
    text = ("# P\n\n## Children\n\n- **old-one** -- first\n- **old-two** -- second\n\n"
            "### still children\n\n- **old-three** -- third\n\n## Decision Rules\n\n- rule\n")
    out = M.add_pointer(text, "new-topic", "One line.")
    assert ("- **old-three** -- third\n- **new-topic** -- One line.\n\n## Decision Rules"
            in out)


def test_add_pointer_matches_a_table_with_its_column_count():
    text = ("# P\n\n## Children\n\n| Child | Summary | Owner |\n|---|---|---|\n"
            "| old-one | first | x |\n")
    out = M.add_pointer(text, "new-topic", "a | b")
    assert out.endswith("| old-one | first | x |\n| new-topic | a \\| b |  |\n")


def test_add_pointer_fills_an_empty_section():
    out = M.add_pointer("# P\n\n## Children\n## Next\n", "new-topic", "One line.")
    assert out == "# P\n\n## Children\n\n- **new-topic** -- One line.\n\n## Next\n"


def test_add_pointer_returns_none_when_the_child_is_already_named():
    text = "# P\n\n## Children\n\n- **new-topic** -- already here\n"
    assert M.add_pointer(text, "new-topic", "x") is None
    assert M.add_pointer(text, "new", "x") is not None      # a prefix is not a match


def test_virtual_path_takes_every_spelling_the_gate_and_shells_print(tmp_path):
    world = tmp_path / "World"
    concrete = str(world / "knowledge" / "tree" / "a.md")
    assert M.virtual_path(concrete, world) == "world/knowledge/tree/a.md"
    assert M.virtual_path(concrete.replace("\\", "/"), world) == "world/knowledge/tree/a.md"
    assert M.virtual_path("world/knowledge/tree/a.md", world) == "world/knowledge/tree/a.md"
    if sys.platform == "win32":
        assert M.virtual_path("\\\\?\\" + concrete, world) == "world/knowledge/tree/a.md"
    with pytest.raises(M.Refused):
        M.virtual_path(str(tmp_path / "elsewhere" / "a.md"), world)


def test_telemetry_text_drops_what_windows_corrupts():
    assert M.telemetry_text('split "x" {a}\\\\b  c') == "split x a b c"


# ------------------------------------------------------------------ flow


class FakeIndex:
    """The index as the wrappers would report it. register() lands the child."""

    def __init__(self, world):
        self.world = world
        self.nodes = {"parent-node": {"file": PARENT_V, "children": []}}
        self.registered = []
        self.register_result = (0, "[]")
        self.land_on_register = True

    def read_node(self, key):
        n = self.nodes.get(key)
        return json.loads(json.dumps(n)) if n is not None else None

    def child_file(self, parent, key):
        return self.nodes[parent]["file"][:-3] + "/" + key + ".md"

    def key_for_file(self, vfile):
        hits = [k for k, n in self.nodes.items() if n["file"] == vfile]
        if len(hits) != 1:
            raise M.Refused("not one node")
        return hits[0]

    def register(self, parent, child, reason, no_dedup):
        self.registered.append({"parent": parent, "child": child, "no_dedup": no_dedup})
        if self.land_on_register:
            self.add(parent, child["key"])
        result = self.register_result
        if isinstance(result, BaseException):
            raise result
        return result

    def add(self, parent, key):
        self.nodes[key] = {"file": self.child_file(parent, key), "children": []}
        self.nodes[parent]["children"].append(key)


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    parent = w / "knowledge" / "tree" / "system" / "parent-node.md"
    parent.parent.mkdir(parents=True)
    parent.write_bytes(PARENT_TEXT.encode("utf-8"))
    index = FakeIndex(w)
    monkeypatch.setattr(M, "WORLD_DIR", w)
    monkeypatch.setattr(M, "resolve_file_path", lambda v: w / v[len("world/"):])
    for name in ("read_node", "child_file", "key_for_file", "register"):
        monkeypatch.setattr(M, name, getattr(index, name))
    monkeypatch.setattr(M, "store_state", lambda path, data=None: "local")
    monkeypatch.setattr(M, "push", lambda path: pytest.fail("no push on a local backend"))
    monkeypatch.setenv("MIND_SID", "sid-test")
    index.parent = parent
    index.child = w / "knowledge" / "tree" / "system" / "parent-node" / "new-topic.md"
    return index


def _cli(monkeypatch, capsys, body, *extra, parent=("--parent", "parent-node")):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(body.encode("utf-8"))))
    rc = M.main([*parent, "--key", "new-topic", "--summary", "One line.",
                 "--poignancy", "6", *extra])
    out = capsys.readouterr().out
    return rc, json.loads(out)


def test_happy_path_registers_writes_and_points(world, monkeypatch, capsys):
    rc, res = _cli(monkeypatch, capsys, BODY, "--reason", "moved out of the parent")
    assert rc == 0 and res["ok"] is True and res["registration"] == "new"
    (call,) = world.registered
    assert call["parent"] == "parent-node" and call["no_dedup"] is False
    assert call["child"] == {"key": "new-topic", "summary": "One line.", "poignancy": 6,
                             "capability_level": "EXPLORE", "confidence": 0.30}
    data = world.child.read_bytes()
    assert b"\r" not in data and res["bytes"] == len(data)
    text = data.decode("utf-8")
    assert '  source: "tree-add-child-node: moved out of the parent"\n' in text
    assert '  session: "sid-test"\n' in text
    assert res["file"] == "world/knowledge/tree/system/parent-node/new-topic.md"
    assert res["store"].startswith("local backend")
    assert res["pointer"].startswith("added")
    assert world.parent.read_text(encoding="utf-8").endswith(
        "## Children\n\n- **new-topic** -- One line.\n")


def test_parent_file_resolves_the_parent_key(world, monkeypatch, capsys):
    rc, res = _cli(monkeypatch, capsys, BODY, parent=("--parent-file", str(world.parent)))
    assert rc == 0 and res["parent"] == "parent-node"


def test_verified_enters_at_calibrate(world, monkeypatch, capsys):
    rc, _ = _cli(monkeypatch, capsys, BODY, "--verified")
    assert rc == 0
    child = world.registered[0]["child"]
    assert (child["capability_level"], child["confidence"]) == ("CALIBRATE", 0.55)


def test_an_existing_key_is_refused_and_nothing_is_written(world, monkeypatch, capsys):
    world.nodes["new-topic"] = {"file": "world/knowledge/tree/other/new-topic.md", "children": []}
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 1 and "already exists" in res["refused"]
    assert world.registered == [] and not world.child.exists()


def test_an_unregistered_file_at_the_path_is_never_overwritten(world, monkeypatch, capsys):
    world.child.parent.mkdir(parents=True)
    world.child.write_bytes(b"someone's unregistered knowledge\n")
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 1 and "never overwritten" in res["refused"]
    assert world.child.read_bytes() == b"someone's unregistered knowledge\n"
    assert world.registered == []


def test_a_refused_registration_leaves_nothing_behind(world, monkeypatch, capsys):
    world.land_on_register = False
    world.register_result = (1, json.dumps({"error": "dedup_reject", "detail": "old-one"}))
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 1 and "dedup_reject" in res["refused"]
    assert not world.child.exists()
    assert world.parent.read_bytes() == PARENT_TEXT.encode("utf-8")


def test_a_lost_reply_whose_registration_landed_still_writes_the_body(world, monkeypatch, capsys):
    world.register_result = subprocess.TimeoutExpired("tree-update.sh", 150)
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 0 and res["registration"] == "new"
    assert world.child.exists()


def test_an_unconfirmed_registration_is_incomplete_not_refused(world, monkeypatch, capsys):
    world.land_on_register = False
    world.register_result = (1, "tree-update.sh: daemon unreachable")
    monkeypatch.setattr(M, "READBACK_WAIT", 0)
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 3 and "Run the same command again" in res["incomplete"]
    assert not world.child.exists()


def test_a_registered_key_without_a_body_resumes_at_the_body(world, monkeypatch, capsys):
    world.add("parent-node", "new-topic")
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 0 and res["registration"] == "resumed"
    assert world.registered == [] and world.child.exists()


def test_empty_stdin_and_front_matter_are_refused(world, monkeypatch, capsys):
    rc, res = _cli(monkeypatch, capsys, "  \n")
    assert rc == 1 and "stdin is empty" in res["refused"]
    rc, res = _cli(monkeypatch, capsys, "---\ntopic: x\n---\nbody\n")
    assert rc == 1 and "front matter" in res["refused"]
    assert world.registered == []


def test_a_bad_key_is_refused(world, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(BODY.encode("utf-8"))))
    rc = M.main(["--parent", "parent-node", "--key", "New_Topic", "--summary", "x",
                 "--poignancy", "5"])
    assert rc == 1 and "kebab-case" in json.loads(capsys.readouterr().out)["refused"]


def test_an_overlong_key_is_refused(world, monkeypatch, capsys):
    """A key over MAX_KEY_LEN is refused before any write (: Windows path limit)."""
    long_key = "a" * (M.MAX_KEY_LEN + 1)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(BODY.encode("utf-8"))))
    rc = M.main(["--parent", "parent-node", "--key", long_key, "--summary", "x",
                 "--poignancy", "5"])
    assert rc == 1
    refused = json.loads(capsys.readouterr().out)["refused"]
    assert "characters" in refused and str(M.MAX_KEY_LEN) in refused
    assert world.registered == []


def test_a_key_at_the_cap_is_accepted(world, monkeypatch, capsys):
    """A key exactly MAX_KEY_LEN long passes the cap (boundary control)."""
    at_cap = "a" * M.MAX_KEY_LEN
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(BODY.encode("utf-8"))))
    rc = M.main(["--parent", "parent-node", "--key", at_cap, "--summary", "x",
                 "--poignancy", "5"])
    assert rc == 0


def test_dry_run_writes_nothing(world, monkeypatch, capsys):
    rc, res = _cli(monkeypatch, capsys, BODY, "--dry-run")
    assert rc == 0 and res["dry_run"] is True and res["pointer"] == "would add"
    assert "## What we found" in res["text"]
    assert world.registered == [] and not world.child.exists()
    assert world.parent.read_bytes() == PARENT_TEXT.encode("utf-8")


# --------------------------------------------------------- pointer bound


def test_the_pointer_is_skipped_when_the_gate_would_refuse_it(world, monkeypatch, capsys):
    """A parent over the Read cap may not grow, so it gets no pointer; the real gate decides."""
    big = PARENT_TEXT + "x" * 58_000 + "\n"
    world.parent.write_bytes(big.encode("utf-8"))
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 0 and world.child.exists()
    assert res["pointer"].startswith("skipped: the tree-growth gate would refuse it (ceiling)")
    assert world.parent.read_bytes() == big.encode("utf-8")


def test_the_pointer_is_skipped_when_the_parent_is_not_the_stores_copy(world, monkeypatch, capsys):
    def state(path, data=None):
        return "differs" if Path(path) == world.parent else "local"
    monkeypatch.setattr(M, "store_state", state)
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 0 and world.child.exists()
    assert "guard-1050" in res["pointer"]
    assert world.parent.read_bytes() == PARENT_TEXT.encode("utf-8")


def test_a_crlf_parent_stays_crlf(world, monkeypatch, capsys):
    world.parent.write_bytes(PARENT_TEXT.replace("\n", "\r\n").encode("utf-8"))
    rc, res = _cli(monkeypatch, capsys, BODY)
    assert rc == 0 and res["pointer"].startswith("added")
    data = world.parent.read_bytes()
    assert data.endswith(b"## Children\r\n\r\n- **new-topic** -- One line.\r\n")
    assert b"\n" not in data.replace(b"\r\n", b"")


# --------------------------------------------------------- pins + wrapper


def test_the_level_pairs_match_their_rationale():
    text = (REPO / "core/config/rationale/tree-node-initial-level.md").read_text(encoding="utf-8")
    for level, confidence in (M.LEVEL_NEW, M.LEVEL_VERIFIED):
        assert "| %s %.2f |" % (level, confidence) in text


def test_the_wrapper_prints_usage_through_bash(tmp_path):
    import os
    (tmp_path / "meta").mkdir()
    (tmp_path / "agent" / "session").mkdir(parents=True)
    env = dict(os.environ, MIND_WORLD=str(tmp_path), MIND_META=str(tmp_path / "meta"),
               MIND_AGENT_DIR=str(tmp_path / "agent"), MIND_AGENT="childprobe",
               STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True,
                       env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--parent-file" in r.stdout and "--poignancy" in r.stdout


def test_land_uses_this_modules_push_and_store_state(monkeypatch, tmp_path):
    # push and store_state come from _store_land; land must reach them through this module,
    # where tests stand them in
    states, pushed = iter(["absent", "match"]), []
    monkeypatch.setattr(M, "store_state", lambda path, data=None: next(states))
    monkeypatch.setattr(M, "push", lambda path: pushed.append(path) or "pushed")
    p = tmp_path / "n.md"
    assert M.land(p, b"x") == "in the store (read back, md5 match)" and pushed == [p]
