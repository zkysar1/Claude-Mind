"""The dispatcher does not start a child whose registry path needles the call's file_path lacks ( U10).

tree-write-fence.sh leaves at once, silent and with no effect, for a path that is not a knowledge-tree node body
(`_in_scope_hint` in the wrapper, `in_scope` in tree_write_fence.py). On the Windows desktop every path arrives as `C:\\...`, which
the wrapper's bash front-end does not serve, so that call pays a python line, a session-binding read and a second python before it
learns the same thing. The registry now carries the scope as `path_needles` and the dispatcher reads it once, on the JSON-decoded
`tool_input.file_path`. Pinned here, against the REAL hint, the REAL python scope and the REAL wrapper:

  * THE PORT. hook_registry.can_fire answers what `in_scope` answers and what the wrapper's own bash hint answers, over curated
    paths (Windows and mixed separators, case, suffixes, newlines, non-ASCII) and seeded random compositions, and declines to judge
    what it cannot read (not JSON, no file_path, a path that is not a string, one over PATH_LIMIT, a lone surrogate), which leaves
    the child in.
  * THE REGISTRY. Only the three PreToolUse `tree-write-fence.sh check` entries, the Read, Grep, Glob and LS rewrite (`read-path-resolve-hook.sh`,
    g-115-8127, g-378-17410, g-391-424) and the three PostToolUse `write-time-lint.sh` entries (g-306-795) declare path needles, and the port reads them. The rewrite's
    needle and the lint's are each a necessary condition of the hook, proved over its own corpus.
  * THE DISPATCHER. A child whose path needles the path lacks is not started, under both harness semantics; the sequential chain
    judges each child on the path the earlier rewrites left; a hook that declares raw needles too is left out when either says so.
  * EQUIVALENCE. Through the real wrapper, the dispatcher answers the same with the path needles as without them and leaves the
    agent's state the same, and the rows that make the fence speak (a node changed under a recorded baseline, once per tool) still speak.
"""
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
import tree_write_fence as fence  # noqa: E402
from _runtime_bash import BASH  # noqa: E402
from test_hook_dispatcher import BEHAVIORS, Rig, payload_for  # noqa: E402

WRAPPER = SCRIPTS / "tree-write-fence.sh"
REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
FENCE_CHECK = "bash $CLAUDE_PROJECT_DIR/core/scripts/tree-write-fence.sh check"
FENCE_TOOLS = ("Write", "Edit", "MultiEdit")
READ_RESOLVE = "bash $CLAUDE_PROJECT_DIR/core/scripts/read-path-resolve-hook.sh"
LINT = "bash $CLAUDE_PROJECT_DIR/core/scripts/write-time-lint.sh"
WORLD_WRITE = "bash $CLAUDE_PROJECT_DIR/core/scripts/bare-bash-world-write-gate.sh"
WORLD_WRITE_NEEDLES = ["scripts/.*\\.py$"]


def _entries(event="PreToolUse"):
    """(matcher, hook) of every registry hook of `event`, in registry order."""
    return [(b["matcher"], h) for b in REGISTRY["hooks"][event] for h in b["hooks"]]


def _fence_hook(tool="Edit"):
    return next(h for m, h in _entries() if m == tool and h["command"] == FENCE_CHECK)


def _spec(tool="Edit"):
    """The row the dispatcher reads for the fence on `tool`: the registry's own, never a copy of its needles."""
    return next(r for r in hr.select_children(REGISTRY, "PreToolUse", tool) if r["command"] == FENCE_CHECK)


def _file_payload(path, tool="Edit", ensure_ascii=True, **tool_input):
    doc = {"session_id": "s-1", "cwd": "/srv/acme-mind", "hook_event_name": "PreToolUse", "tool_name": tool,
           "tool_input": {"file_path": path, "old_string": "a", "new_string": "b", **tool_input}, "tool_use_id": "t-1"}
    return json.dumps(doc, ensure_ascii=ensure_ascii).encode("utf-8")


# --------------------------------------------------------------------------- the port

# Each path is a place where a scope test can go wrong: the suffix, the directory name, the separators, the case, the ends.
CURATED_PATHS = [
    "/a/knowledge/tree/x.md", "/a/knowledge/tree/sub/deep/y.md", "knowledge/tree/x.md", "/a/knowledge/tree.md", "/a/knowledge/tree/.md",
    "/a/knowledge/tree/x.txt", "/a/knowledge/tree/_tree.yaml", "/a/knowledge/tree/x.MD", "/a/knowledge/tree/xmd", "/a/knowledge/tree/x-md",
    "/a/knowledge/tree/x.md.bak", "/a/knowledge/tree/x.md/y.txt", "/a/knowledge/x.md", "/a/knowledge/trees/x.md", "/a/xknowledge/tree/x.md",
    "/a/Knowledge/Tree/x.md", "/a/knowledge//tree/x.md", "/a/knowledge/ tree/x.md", "/a/tree/knowledge/x.md", "/a/b.md/knowledge/tree",
    "C:\\Mind\\world\\knowledge\\tree\\system\\x.md", "C:\\Mind\\world\\knowledge\\tree\\system\\x.txt", "C:\\Mind\\core\\scripts\\x.py",
    "C:/Mind/world/knowledge/tree/x.md", "C:\\Mind/world\\knowledge/tree\\x.md", "\\\\server\\share\\knowledge\\tree\\x.md",
    "/a/knowledge\\tree/x.md", "/a/knowledge/tree/caf\u00e9.md", "/a/caf\u00e9/knowledge/tree/x.md", "/a/knowledge/tree/x.md\n",
    "/a/knowledge/tree/\nx.md", "/a/knowledge/tree\n.md", "/a/knowledge/tree/x.md ", " /a/knowledge/tree/x.md", "/core/scripts/hook_registry.py",
    "/etc/passwd", "relative/readme.md", "x.md", "md", ".md", "knowledge/tree", "knowledge/tree/", "knowledge/tre.md",
    #  defect forms: a Windows host opens the SAME node under spellings a literal glob misses.
    # Each must be IN scope and collapse to ONE key (outcomes 1+2): upper case, a name ending in a dot,
    # an NTFS ::$DATA stream suffix, a \\?\ extended-length prefix.
    "/srv/mind/world/knowledge/tree/system/demo-node.MD",
    "/srv/mind/world/knowledge/tree/system./demo-node.md",
    "/srv/mind/world/knowledge/tree/system/demo-node.md.",
    "/srv/mind/world/knowledge/tree/system/demo-node.md::$DATA",
    "/srv/mind/world/knowledge/tree/system/demo-node.md:stream",
    "\\\\?\\srv\\mind\\world\\knowledge\\tree\\system\\demo-node.md",
]
SEGMENTS = ["", "/", "\\", "a", "world", "C:", "..", "caf\u00e9", " ", "knowledge", "tree", "knowledge/tree", "knowledge\\tree", "Knowledge/Tree",
            "knowledge/trees", "x", "x.md", ".md", ".MD", "md", ".md.bak", "\n", "node"]


def _paths():
    rng = random.Random(20261110)
    generated = ["".join(rng.choice(SEGMENTS) for _ in range(rng.randint(1, 7))) for _ in range(600)]
    return sorted({p for p in CURATED_PATHS + generated if p})  # an empty path is undecided by design: see test_can_fire_rules


def test_the_port_answers_what_the_fences_own_scope_answers():
    paths = _paths()
    spec = _spec()
    assert len(paths) > 400
    for i, path in enumerate(paths):
        want = bool(fence.in_scope(path))
        got = hr.can_fire(spec, _file_payload(path, ensure_ascii=bool(i % 2)))  # the host writes UTF-8; json.dumps' default escapes it
        assert got is want, (path, got, want)
    inside = sum(bool(fence.in_scope(p)) for p in paths)
    assert inside >= 30 and len(paths) - inside >= 300, "a corpus that does not split the scope both ways proves nothing"


def _hint_admits(paths):
    """What the wrapper's own `_in_scope_hint`, run as written, answers for each path (one bash, NUL-separated, C locale)."""
    text = WRAPPER.read_text(encoding="utf-8")
    found = re.search(r"^_in_scope_hint\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert found, "no _in_scope_hint() function in the wrapper"
    script = found.group(0) + 'while IFS= read -r -d "" p; do if _in_scope_hint "$p"; then printf 1; else printf 0; fi; done < "$1"'
    with tempfile.TemporaryDirectory(prefix="path-needles-hint-") as d:
        names = Path(d) / "paths"
        names.write_bytes(b"".join(p.encode("utf-8") + b"\0" for p in paths))
        hint_sh = Path(d) / "hint.sh"  # a file, not -c: Git Bash on Windows rewrites backslashes in a command-line argument
        hint_sh.write_bytes(script.encode("utf-8"))
        r = subprocess.run([BASH, hint_sh.as_posix(), names.as_posix()], capture_output=True, timeout=120,
                           env={**os.environ, "LC_ALL": "C"})
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    assert len(r.stdout) == len(paths)
    return [c == ord("1") for c in r.stdout]


def test_the_port_answers_what_the_wrappers_bash_hint_answers():
    paths = _paths()
    spec = _spec()
    hint = _hint_admits(paths)
    port = [hr.can_fire(spec, _file_payload(p)) for p in paths]
    assert port == hint, [(p, a, b) for p, a, b in zip(paths, port, hint) if a != b][:5]
    assert True in hint and False in hint


NEEDLES = ["knowledge/tree.*\\.md$"]


def test_can_fire_rules_for_path_needles():
    spec = {"path_needles": NEEDLES}
    inside, outside = "/a/knowledge/tree/x.md", "/a/core/scripts/x.py"
    assert hr.can_fire(spec, _file_payload(inside)) is True
    assert hr.can_fire(spec, _file_payload(outside)) is False
    for unusable in ([], (), "knowledge", 7, ["knowledge", 7], [None], ["a{2}"], ["(unclosed"]):
        assert hr.can_fire({"path_needles": unusable}, _file_payload(outside)) is True, unusable
    assert hr.can_fire({"path_needles": None}, _file_payload(outside)) is True
    assert hr.can_fire({}, _file_payload(outside)) is True and hr.can_fire(None, _file_payload(outside)) is True

    def tool_input(value):
        return json.dumps({"tool_name": "Edit", "tool_input": value}).encode()

    undecided = [
        b"", b"not json", b"[]", b"null", b'"/a/core/x.py"', b"{}", b'{"file_path":"/a/core/x.py"}',  # no tool_input.file_path to read
        tool_input(None), tool_input([]), tool_input("/a/core/x.py"), tool_input({}), tool_input({"file_path": None}),
        tool_input({"file_path": 7}), tool_input({"file_path": ["/a/core/x.py"]}), tool_input({"file_path": ""}),
        tool_input({"file_path": "/" + "a" * hr.PATH_LIMIT}),  # one character past the limit
        b'{"tool_input":{"file_path":"\\ud800x.txt"}}',  # a lone surrogate cannot be spelled as the bytes bash would hold
        _file_payload(outside).decode(),  # a str is no payload
    ]
    for payload in undecided:
        assert hr.can_fire(spec, payload) is True, payload[:80]
    assert hr.can_fire(spec, tool_input({"file_path": "/" + "a" * (hr.PATH_LIMIT - 1)})) is False  # the limit is a ceiling, not a switch
    assert hr.can_fire(spec, bytearray(_file_payload(outside))) is False
    # the path is read from tool_input only: a path anywhere else in the document, or the words in the edit's text, decide nothing
    assert hr.can_fire(spec, _file_payload(outside, new_string="see knowledge/tree/x.md", content="knowledge/tree/y.md")) is False
    assert hr.can_fire(spec, json.dumps({"tool_input": {"file_path": outside}, "file_path": inside}).encode()) is False
    assert hr.can_fire(spec, json.dumps({"tool_input": {"edits": [{"file_path": inside}], "file_path": outside}}).encode()) is False
    # the document is read whole, as json reads it: the last of two equal keys wins, as in the hooks' own python line
    assert hr.can_fire(spec, b'{"tool_input":{"file_path":"/a/knowledge/tree/x.md","file_path":"/a/x.py"}}') is False
    assert hr.can_fire(spec, b'{"tool_input":{"file_path":"/a/x.py","file_path":"/a/knowledge/tree/x.md"}}') is True


def test_a_hook_that_declares_both_kinds_is_left_out_when_either_says_so():
    both = {"needles": ["zzz"], "path_needles": NEEDLES}
    inside, outside = "/a/knowledge/tree/x.md", "/a/core/scripts/x.py"
    assert hr.can_fire(both, _file_payload(inside)) is False  # the path is in scope and the payload lacks the raw needle
    assert hr.can_fire(both, _file_payload(inside, new_string="zzz")) is True
    assert hr.can_fire(both, _file_payload(outside, new_string="zzz")) is False  # the raw needle is there and the path is not in scope
    assert hr.can_fire(both, _file_payload(outside)) is False
    assert hr.can_fire({"needles": ["zzz"], "path_needles": ["a{2}"]}, _file_payload(inside)) is False  # an unreadable list decides nothing
    assert hr.can_fire({"needles": ["a{2}"], "path_needles": NEEDLES}, _file_payload(outside)) is False


def test_the_defect_spellings_collapse_to_one_key_and_fence_under_all_three_layers():
    """ outcome 1+2 sabotage. A Windows host opens the SAME tree node under spellings the file
    system folds — upper case, a name ending in a dot, an NTFS ::$DATA stream suffix, a \\?\\ extended-length
    prefix. Before this goal all of them slipped past the fence and the dispatcher: the bash hint and the
    registry port judged the path by its words as written, so a folded spelling missed the `knowledge/tree`
    marker and the fence silently skipped the node. This test fails if canonicalisation is reverted, by
    asserting, for every defect spelling: (1) the port, the bash hint and the python fence all ADMIT it
    (outcome 1: the same node is fenced under every spelling), and (2) the fence records and checks the
    node under ONE key however it is spelled (outcome 2: a read recorded under one spelling satisfies a
    check under another). The key is `fence._key`; one key per node is the whole of outcome 2."""
    spellings = [
        "/srv/mind/world/knowledge/tree/system/demo-node.md",   # plain
        "/srv/mind/world/knowledge/tree/system/demo-node.MD",   # upper case
        "/srv/mind/world/knowledge/tree/system./demo-node.md",  # directory name ending in a dot
        "/srv/mind/world/knowledge/tree/system/demo-node.md.",  # file name ending in a dot
        "/srv/mind/world/knowledge/tree/system/demo-node.md::$DATA",  # NTFS stream suffix
        "\\\\?\\srv\\mind\\world\\knowledge\\tree\\system\\demo-node.md",  # extended-length prefix
    ]
    spec = _spec()
    keys = set()
    for spelling in spellings:
        # (1) all three layers admit it: port, python fence, and the bash hint over the real wrapper source
        assert hr.can_fire(spec, _file_payload(spelling)) is True, "port left out the defect spelling: " + repr(spelling)
        assert bool(fence.in_scope(spelling)) is True, "fence scoped out the defect spelling: " + repr(spelling)
        # (2) one key per node, however spelled
        keys.add(fence._key(spelling))
    assert len(keys) == 1, "the defect spellings did not collapse to ONE key: " + repr(sorted(keys))

    # the bash hint, run as written over the real wrapper, admits every defect spelling too
    hint = _hint_admits(spellings)
    assert all(hint), "the bash hint left out a defect spelling: " + repr([s for s, h in zip(spellings, hint) if not h])


def test_the_defect_spellings_are_a_real_regression_guard_not_a_free_pass():
    """The negative control: a path that is NOT a tree node stays out under every spelling. Canonicalisation
    must not turn the fence into a blanket-admit gate — the scope marker `knowledge/tree` is still required,
    just matched on the folded form. These stay out, and the three layers agree they stay out. (`knowledge/trees`
    and `xknowledge/tree` are deliberately NOT here: the marker is the loose substring `knowledge/tree`, so
    those keep their existing admitted verdict — tightening it is out of scope for this goal, outcome 4.)"""
    outside = [
        "/srv/mind/world/core/scripts/demo-node.md",       # not under knowledge/tree
        "/srv/mind/world/knowledge/tree/system/x.txt",     # wrong suffix
        "/srv/mind/world/knowledge/tree/system/x.md.bak",  # wrong suffix
        "/srv/mind/world/CORE/scripts/x.md",              # not under knowledge/tree (case-folded still wrong dir)
    ]
    spec = _spec()
    for spelling in outside:
        assert hr.can_fire(spec, _file_payload(spelling)) is False, "port admitted a non-node: " + repr(spelling)
        assert bool(fence.in_scope(spelling)) is False, "fence scoped in a non-node: " + repr(spelling)
    hint = _hint_admits(outside)
    assert not any(hint), "the bash hint admitted a non-node: " + repr([s for s, h in zip(outside, hint) if h])


def test_a_folded_spelling_satisfies_a_record_under_another_spelling():
    """Outcome 2 end to end through the REAL fence: record the node under the plain spelling, check it under a
    folded spelling, and the check must find the baseline (it is the same node). Before canonicalisation the
    folded spelling hashed to a different key and the check returned no_baseline, silently skipping the node.
    The folded file is created so check can hash it; the point is that the KEY collapses, not the hash."""
    import tree_write_fence as F
    with tempfile.TemporaryDirectory() as d:
        store = Path(d) / "store"
        node = Path(d) / "knowledge" / "tree" / "system" / "demo-node.md"
        node.parent.mkdir(parents=True)
        node.write_text("body", encoding="utf-8")
        plain = str(node)
        folded = str(node)[:-3] + ".MD"  # upper-case spelling of the same node
        # the key must collapse (outcome 2's core claim), whatever the file system does with the spelling
        assert F._key(plain) == F._key(folded), "the key did not collapse: " + repr((F._key(plain), F._key(folded)))
        # record under the plain spelling
        r = F.record(plain, store)
        assert r.get("recorded") is True, r
        # make the folded spelling exist on disk so check can hash it (a real Windows host has ONE file,
        # reached under both spellings; here we stand in for that by writing the same body under both)
        Path(folded).write_text("body", encoding="utf-8")
        # check under the folded spelling: same node, same key, same baseline -> it must find it (clean, not no_baseline)
        c = F.check(folded, store)
        assert c.get("verdict") == "clean", "the folded check did not find the plain record: " + repr(c)
        assert c.get("verdict") != "no_baseline", "the folded check returned no_baseline — the key did not collapse: " + repr(c)


def test_only_the_known_entries_declare_path_needles():
    declared = [(event, m, h["command"]) for event in REGISTRY["hooks"] for m, h in _entries(event) if "path_needles" in h]
    assert [d for d in declared if d[2] == FENCE_CHECK] == [("PreToolUse", tool, FENCE_CHECK) for tool in FENCE_TOOLS], (
        "a new declaration needs its own proof that the gate does nothing for a path outside its needles; add it here with the proof")
    # proof: test_bare_bash_world_write_gate.py::test_the_needles_start_it_only_where_it_can_act
    assert [d for d in declared if d[2] == WORLD_WRITE] == [("PreToolUse", tool, WORLD_WRITE) for tool in FENCE_TOOLS], (
        "a new declaration needs its own proof that the gate does nothing for a path outside its needles; add it here with the proof")
    assert [d for d in declared if d[2] not in (FENCE_CHECK, LINT, WORLD_WRITE)] == [
        ("PreToolUse", "Read", READ_RESOLVE),
        ("PreToolUse", "Grep", READ_RESOLVE),
        ("PreToolUse", "Glob", READ_RESOLVE),
        ("PreToolUse", "LS", READ_RESOLVE)
    ], (
        "a new declaration needs its own proof that the gate does nothing for a path outside its needles; add it here with the proof")
    assert [d for d in declared if d[2] == LINT] == [("PostToolUse", tool, LINT) for tool in FENCE_TOOLS], (
        "a new declaration needs its own proof that the gate does nothing for a path outside its needles; add it here with the proof")
    lists = {json.dumps(_fence_hook(t)["path_needles"]) for t in FENCE_TOOLS}
    assert lists == {json.dumps(NEEDLES)}


# the spellings a Read arrives in (the harness expands a relative path to the project literal before any hook runs, )
READ_ROOT = "/srv/acme-mind"
READ_RELS = ["world/x.md", "meta/a/b.yaml", "world//x.md", "world", "meta/", "worldly/x.md", "metadata/x.yaml", "agents/a/world/x.md",
             "core/scripts/x.py", "world/../x.md", "WORLD/x.md", "knowledge/tree/x.md"]
READ_SPELLINGS = [lambda rel: rel, lambda rel: "./" + rel, lambda rel: READ_ROOT + "/" + rel, lambda rel: READ_ROOT + "//" + rel,
                  lambda rel: (READ_ROOT + "/" + rel).replace("/", "\\"), lambda rel: "/other/" + rel]


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "LS"])
def test_the_read_rewrite_does_nothing_for_a_path_its_needles_lack(tool):
    """The path needles of read-path-resolve-hook.py (Read: `(^|/)(world|meta)/`; Grep, Glob and LS: `(^|/)world(/|$)` and `(^|/)meta(/|$)`) are a
    NECESSARY condition of the hook, not its decision (g-115-8127): wherever the hook would act on a path, the needles admit it, so the
    dispatcher never leaves out a call the hook would have rewritten. The hook's own `virtual_parts` answers "would it act", over the fence
    corpus plus the spellings a Read arrives in. Grep, Glob and LS take a DIRECTORY, so for them the bare root is a path the hook acts on and their
    needles end in `(/|$)` to admit it (g-378-17922); a Read of the bare root is not rewritten."""
    spec = next(r for r in hr.select_children(REGISTRY, "PreToolUse", tool) if r["command"] == READ_RESOLVE)
    loaded = importlib.util.spec_from_file_location("read_path_resolve_hook", SCRIPTS / "read-path-resolve-hook.py")
    hook = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(hook)
    paths = sorted(set(_paths()) | {spell(rel) for rel in READ_RELS for spell in READ_SPELLINGS})
    directory = {} if tool == "Read" else {"directory": True}

    def payload(p):
        return _file_payload(p, tool="Read") if tool == "Read" else json.dumps({"tool_input": {"path": p}}).encode()

    acts = {p for p in paths if hook.virtual_parts(p, READ_ROOT, **directory) is not None}
    admitted = {p for p in paths if hr.can_fire(spec, payload(p), tool_name=tool)}
    assert acts <= admitted, sorted(acts - admitted)[:5]
    bare = {"world", "meta/", READ_ROOT + "/world", READ_ROOT + "/meta/"}
    assert (bare <= acts) if directory else not (bare & acts), "only a tool that takes a directory acts on the bare root"
    assert len(acts) >= 8, "a corpus the hook never acts on proves nothing"
    assert acts < admitted and len(paths) - len(admitted) >= 200, "a necessary condition admits more than the hook acts on, and still declines most paths"


@pytest.mark.parametrize("tool", FENCE_TOOLS)
def test_the_write_time_lint_says_nothing_for_a_path_its_needles_lack(tool):
    """The path needles of write-time-lint.sh (a skill's SKILL.md, an agent's self.md, a plan file) are a NECESSARY condition of the lint, not
    its decision (g-306-795): its own `rule_for` reads the canonical text the needles read, with patterns no wider than theirs, so wherever the
    lint would speak the needles admit the path and the dispatcher never leaves out a write the lint had something to say about. Over the
    fence corpus and the lint's own paths and near misses, in the spellings a path arrives in with this project's root among them, because a
    skill must also sit in this project's skills directory."""
    spec = next(r for r in hr.select_children(REGISTRY, "PostToolUse", tool) if r["command"] == LINT)
    loaded = importlib.util.spec_from_file_location("write_time_lint", SCRIPTS / "write-time-lint.py")
    lint = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(lint)
    ag = Path(lint.AGENTS_PARENT_DIR).name
    rels = [".claude/skills/prime/SKILL.md", ".claude/skills/prime/Skill.MD", ".claude/skills/SKILL.md", ".claude/skills/a/b/SKILL.md",
            ".claude/skills/prime/../prime/SKILL.md", "x/../.claude/skills/prime/SKILL.md", ".claude/skills//prime/SKILL.md",
            ".claude/skills/./prime/SKILL.md", ".claude/skill/prime/SKILL.md", "x.claude/skills/prime/SKILL.md", ".claude/skills/prime/SKILL.md.",
            ".claude/skills/prime/SKILL.md.bak", f"{ag}/a/self.md", f"{ag}/a/SELF.MD", f"{ag}/self.md", f"{ag}/a/b/self.md", f"x{ag}/a/self.md",
            f"{ag}/a/myself.md", f"{ag}/a/self.md.", f"{ag}/a/./self.md", f"{ag}//a/self.md", f"{ag}/a/../b/self.md", ".claude/plans/p.md",
            ".claude-second/plans/p.md", ".claude/plans/sub/p.md", ".claude/plans/P.MD", ".claude/plan/p.md", "docs/plans/p.md",
            "x.claude/plans/p.md", ".claude/plans/p.markdown", ".claude/plans/.md", ".claude/plans//p.md", ".claude/plans/../plans/p.md"]
    root = lint.SKILLS_DIR.parent.parent.as_posix()
    spellings = READ_SPELLINGS + [lambda rel: root + "/" + rel, lambda rel: root + "//" + rel, lambda rel: (root + "/" + rel).replace("/", "\\")]
    paths = sorted(set(_paths()) | {spell(rel) for rel in READ_RELS + rels for spell in spellings})
    acts = {p for p in paths if lint.rule_for(p) is not None}
    admitted = {p for p in paths if hr.can_fire(spec, _file_payload(p, tool=tool), tool_name=tool)}
    assert acts <= admitted, sorted(acts - admitted)[:5]
    assert {lint.rule_for(p) for p in acts} == {"skill", "self", "plan"}, "a corpus one rule never acts on proves nothing for that rule"
    assert acts < admitted and len(paths) - len(admitted) >= 200, "a necessary condition admits more than the lint acts on, and still declines most paths"


def test_every_declared_path_needle_list_is_readable_by_the_port():
    for _event, _m, hook in [(e, m, h) for e in REGISTRY["hooks"] for m, h in _entries(e) if "path_needles" in h]:
        assert hr.compile_needles(hook["path_needles"]) is not None, hook["command"]


def test_the_post_side_record_entries_are_untouched():
    """`tree-write-fence.sh record` is wired to PostToolUse; the post side belongs to ."""
    record = [h for _m, h in _entries("PostToolUse") if h["command"].endswith("tree-write-fence.sh record")]
    assert record and all("path_needles" not in h and "needles" not in h for h in record)


def test_select_children_carries_path_needles_and_nothing_else_changes():
    for tool in FENCE_TOOLS:
        rows = hr.select_children(REGISTRY, "PreToolUse", tool)
        declared = {r["command"]: r["path_needles"] for r in rows if "path_needles" in r}
        assert declared == {FENCE_CHECK: NEEDLES, WORLD_WRITE: WORLD_WRITE_NEEDLES}, tool
        assert all(set(r) <= {"command", "timeout", "needles", "path_needles", "silent_when", "in_process", "answers_on"} for r in rows)
    bare = {"hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5}]}]}}
    assert hr.select_children(bare, "PreToolUse", "Edit") == [{"command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5}]


# --------------------------------------------------------------------------- the dispatcher


class PathRig(Rig):
    behaviors = {**BEHAVIORS, "to_node": {"set_input": {"file_path": "knowledge/tree/n.md"}}}


@pytest.fixture
def rig(tmp_path):
    return PathRig(tmp_path / "rig")


def _dispatch(rig, hooks, semantics, path, tool="Edit", needles=None, path_needles=None, raw=None):
    """Run the dispatcher over scripted children. path_needles / needles: {behaviour: value} written onto that hook. `raw` replaces the
    payload bytes. The envelope's cwd is a fixed neutral path: a temp dir's spelling could hold a needle."""
    reg = rig.registry([(tool, hooks)])
    for h, name in zip(reg["hooks"]["PreToolUse"][0]["hooks"], hooks):
        if name in (path_needles or {}):
            h["path_needles"] = path_needles[name]
        if name in (needles or {}):
            h["needles"] = needles[name]
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    payload = raw if raw is not None else json.dumps(payload_for(tool, {"file_path": path, "old_string": "a", "new_string": "b"}, cwd=str(rig.root))).encode()
    code, out, err, anomalies = hd.dispatch("pre", payload, reg, env, semantics)
    return code, (json.loads(out) if out else None), anomalies


@pytest.mark.parametrize("tool", FENCE_TOOLS)
@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_child_whose_path_needles_the_path_lacks_is_not_started(rig, semantics, tool):
    _dispatch(rig, ["ok", "ok2", "see"], semantics, "/srv/core/scripts/x.py", tool=tool, path_needles={"ok": NEEDLES, "see": ["scripts/"]})
    assert sorted(rig.names()) == ["ok2", "see"]  # ok wants a tree node and this is a script; ok2 declares nothing; see matched scripts/
    _dispatch(rig, ["ok", "ok2"], semantics, "C:\\Mind\\world\\knowledge\\tree\\system\\x.md", tool=tool, path_needles={"ok": NEEDLES})
    assert sorted(rig.names()) == ["ok", "ok2"]  # a Windows path is read as the hook reads it


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_child_whose_path_needle_the_path_holds_is_started_and_still_denies(rig, semantics):
    code, doc, _ = _dispatch(rig, ["ok", "deny"], semantics, "/srv/w/knowledge/tree/a/n.md", path_needles={"deny": NEEDLES, "ok": ["zzz"]})
    assert rig.names() == ["deny"]
    assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_every_child_skipped_answers_nothing(rig, semantics):
    code, doc, anomalies = _dispatch(rig, ["deny", "adv"], semantics, "/srv/core/x.py", path_needles={"deny": NEEDLES, "adv": NEEDLES})
    assert (code, doc, anomalies) == (0, None, []) and rig.names() == []


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
@pytest.mark.parametrize("path_needles", [[], "knowledge", ["knowledge", 7], ["a{2}"], ["(unclosed"], None])
def test_path_needles_the_port_cannot_use_leave_the_child_in(rig, semantics, path_needles):
    _dispatch(rig, ["ok"], semantics, "/srv/core/x.py", path_needles={"ok": path_needles})
    assert rig.names() == ["ok"]


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
@pytest.mark.parametrize("raw", [b'{"tool_name":"Edit"}', b'{"tool_name":"Edit","tool_input":{"old_string":"a"}}',
                                 b'{"tool_name":"Edit","tool_input":{"file_path":7}}', b'{"tool_name":"Edit","tool_input":{"file_path":""}}'])
def test_a_payload_without_a_plain_path_leaves_the_child_in(rig, semantics, raw):
    _dispatch(rig, ["ok"], semantics, "", path_needles={"ok": NEEDLES}, raw=raw)
    assert rig.names() == ["ok"]


def test_the_sequential_chain_judges_a_child_on_the_path_the_rewrite_before_it_left_and_the_parallel_one_on_the_original(rig):
    """`to_node` rewrites file_path to a relative tree node, which the chain hands on made absolute; `setpath` rewrites it to rel/other.txt."""
    _dispatch(rig, ["to_node", "see"], "sequential", "/srv/core/x.py", path_needles={"see": NEEDLES})
    assert rig.names() == ["to_node", "see"]  # the original path is outside; what the next child would read is a node
    _dispatch(rig, ["to_node", "see"], "parallel", "/srv/core/x.py", path_needles={"see": NEEDLES})
    assert rig.names() == ["to_node"]  # every parallel child reads the original payload
    _dispatch(rig, ["setpath", "see"], "sequential", "/srv/w/knowledge/tree/n.md", path_needles={"see": NEEDLES})
    assert rig.names() == ["setpath"]  # the original is a node and the rewrite is not
    _dispatch(rig, ["setpath", "see"], "parallel", "/srv/w/knowledge/tree/n.md", path_needles={"see": NEEDLES})
    assert sorted(rig.names()) == ["see", "setpath"]


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
@pytest.mark.parametrize("tool", ["Grep", "Glob", "LS"])
def test_the_directory_of_a_tool_that_takes_one_is_judged_under_both_semantics(rig, semantics, tool):
    """These tools carry a directory in `path` and no `file_path`, so can_fire has to be told which tool called. The one-after-another chain did
    not tell it, could then not judge the call, and started the child for every directory (g-391-424)."""
    for path, started in (("core/scripts", []), ("worldly", []), ("world", ["ok"]), ("/srv/acme-mind/meta/a", ["ok"])):
        raw = json.dumps(payload_for(tool, {"path": path}, cwd=str(rig.root))).encode()
        _dispatch(rig, ["ok"], semantics, "", tool=tool, path_needles={"ok": ["(^|/)world(/|$)", "(^|/)meta(/|$)"]}, raw=raw)
        assert rig.names() == started, path


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_hook_with_both_kinds_runs_only_when_neither_says_it_cannot_act(rig, semantics):
    _dispatch(rig, ["ok"], semantics, "/srv/w/knowledge/tree/n.md", needles={"ok": ["zzz"]}, path_needles={"ok": NEEDLES})
    assert rig.names() == []
    _dispatch(rig, ["ok"], semantics, "/srv/w/knowledge/tree/n.md", needles={"ok": ["old_string"]}, path_needles={"ok": NEEDLES})
    assert rig.names() == ["ok"]
    _dispatch(rig, ["ok"], semantics, "/srv/core/x.py", needles={"ok": ["old_string"]}, path_needles={"ok": NEEDLES})
    assert rig.names() == []


def test_explain_prints_the_path_needles(tmp_path, capsys):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [
        {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5, "path_needles": NEEDLES},
        {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/y.sh"}]}]}}), encoding="utf-8")
    assert hd.main(["explain", "pre", "Edit"], {"HOOK_DISPATCHER_REGISTRY": str(path)}) == 0
    rows = json.loads(capsys.readouterr().out)["children"]
    assert rows[0]["path_needles"] == NEEDLES and "path_needles" not in rows[1]


# --------------------------------------------------------------------------- equivalence on the real wrapper

NODE_BODY = "---\ntopic: demo\n---\n\n# Demo Node\n\n## Section\noriginal\n"


class FenceWorld:
    """A throwaway agent directory and one tree node, prepared the same way for the run with the path needles and the run without."""

    def __init__(self, root):
        self.root = Path(root)
        self.agent = self.root / "agent"
        (self.agent / "session").mkdir(parents=True)
        self.node = self.root / "world" / "knowledge" / "tree" / "system" / "demo-node.md"
        self.node.parent.mkdir(parents=True)
        self.node.write_text(NODE_BODY, encoding="utf-8")
        # guard-1742: the harness injects no MIND_AGENT into an Edit hook; the test seam below stands in for the binding it resolves.
        # The seam is the agent THIS checkout is bound to (conftest fills MIND_AGENT when the shell has none), never a name baked in from
        # the authoring box: agents/<name>/local-paths.conf is gitignored, and a fence child run as an agent without one writes a _paths
        # WARN to stderr that the run with the path needles (child left out) cannot, so two cases read red on every other checkout ().
        if not os.environ.get("MIND_AGENT"):  # no agents/<name>/local-paths.conf here (a clean clone, CI): a KeyError said nothing of why
            pytest.skip("the fence seam needs the agent this checkout is bound to, and conftest found none (g-115-14795)")
        self.env = {**os.environ, "CLAUDE_PROJECT_DIR": str(ROOT), "MIND_AGENT_DIR": str(self.agent), "MIND_AGENT": os.environ["MIND_AGENT"]}
        self.record(self.node)  # the baseline a later check compares with
        self.node.write_text(NODE_BODY + "\n## Added by another writer\nB\n", encoding="utf-8")  # ... and the writer that landed in between

    def record(self, path):
        r = subprocess.run([BASH, str(WRAPPER), "record"], input=_file_payload(str(path), tool="Edit"), capture_output=True, env=self.env, timeout=60)
        assert r.returncode == 0, r.stderr

    def state(self):
        """{relative path: parsed content with times dropped and this world's root replaced}, for every file the fence may write."""
        out = {}
        for p in sorted(self.agent.rglob("*")):
            if p.is_file():
                text = p.read_text(encoding="utf-8").replace(str(self.root), "<W>")
                if p.suffix in (".json", ".jsonl"):
                    text = re.sub(r'"(at|ts|observed_at)": "[^"]*"', '"\\1": "<T>"', text)
                out[p.relative_to(self.agent).as_posix()] = text
        return out

    def dispatch(self, tool, payload, with_needles):
        hook = dict(_fence_hook(tool))
        if not with_needles:
            hook.pop("path_needles")
        registry = {"schema": 1, "hooks": {"PreToolUse": [{"matcher": tool, "hooks": [hook]}]}}
        code, out, err, anomalies = hd.dispatch("pre", payload, registry, self.env, "parallel")
        # the banner names the second the baseline was taken, which differs between the two runs of a case
        scrub = lambda b: re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?", b"<T>", b.replace(str(self.root).encode(), b"<W>"))  # noqa: E731
        return code, scrub(out), scrub(err), [a["kind"] for a in anomalies]


def _cases():
    """(id, tool, path or a function of the world, the fence is left out, the fence speaks). A path of None leaves file_path out."""
    node = lambda w: str(w.node)  # noqa: E731
    return [
        ("script path", "Edit", "/srv/acme/core/scripts/x.py", True, False),
        ("windows script path", "Edit", "C:\\Mind\\core\\scripts\\x.py", True, False),
        ("tree index", "Write", lambda w: str(w.node.parent.parent / "_tree.yaml"), True, False),
        ("tree node, wrong suffix", "Write", lambda w: str(w.node) + ".txt", True, False),
        # : the canonicaliser folds case, so an upper-case .MD spelling of a tree node is IN scope -- the path needle
        # admits it (left_out False). The fence still says nothing (the .MD file is absent on this filesystem, so check reads
        # unreadable/clean, not DIVERGED), so speaks stays False.
        ("tree node, upper-case suffix", "Edit", lambda w: str(w.node)[:-3] + ".MD", False, False),
        ("a directory called x.md under the tree", "MultiEdit", lambda w: str(w.node.parent / "x.md" / "y.txt"), True, False),
        ("non-ASCII path", "Edit", "/srv/caf\u00e9/core/x.py", True, False),
        ("relative path", "Edit", "core/scripts/x.py", True, False),
        ("node, changed under its baseline", "Edit", node, False, True),
        ("node, changed under its baseline, MultiEdit", "MultiEdit", node, False, True),
        ("node, changed under its baseline, Write", "Write", node, False, True),
        ("windows node path, no baseline", "Edit", "C:\\Mind\\world\\knowledge\\tree\\system\\x.md", False, False),
        ("relative node path, no such file", "Edit", "knowledge/tree/system/none.md", False, False),
        ("no file_path", "Edit", None, False, False),
    ]


def _case_payload(world, tool, path):
    if path is None:
        return json.dumps({"session_id": "s-1", "tool_name": tool, "tool_input": {"old_string": "a"}}).encode()
    return _file_payload(path(world) if callable(path) else path, tool=tool)


def _run_case(root, tool, path, with_needles):
    """(payload, the dispatcher's answer, the agent's state before, after) in a world built fresh at `root` and removed after, so the two
    runs of a case share every path: the fence names its baseline files after the path it fences."""
    world = FenceWorld(root)
    try:
        before = world.state()
        payload = _case_payload(world, tool, path)
        return payload, world.dispatch(tool, payload, with_needles), before, world.state()
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("name,tool,path,left_out,speaks", _cases(), ids=[c[0] for c in _cases()])
def test_the_dispatcher_answers_the_same_with_the_path_needles_as_without(tmp_path, name, tool, path, left_out, speaks):
    root = tmp_path / "world"
    payload, got, before, after = _run_case(root, tool, path, True)
    payload_again, want, _before, after_without = _run_case(root, tool, path, False)
    assert payload == payload_again
    assert got == want, "%s: the path needles changed the answer" % name
    assert after == after_without, "%s: the path needles changed what the fence wrote" % name
    assert hr.can_fire(_spec(tool), payload) is (not left_out), "%s: the case is not the one it says it is" % name
    if left_out:
        assert got[:3] == (0, b"", b"") and after == before  # the child the dispatcher left out says and writes nothing
    if speaks:
        assert b"CONFLICT" in got[2] and "session/tree-write-conflicts.jsonl" in after, "the control row did not make the fence speak"


def test_the_cases_include_a_skip_a_run_and_the_fence_speaking_on_every_tool():
    cases = _cases()
    assert any(c[3] for c in cases) and any(not c[3] for c in cases) and any(c[4] for c in cases)
    assert {c[1] for c in cases} == set(FENCE_TOOLS) and {c[1] for c in cases if c[4]} == set(FENCE_TOOLS)
    assert {c[1] for c in cases if c[3]} == set(FENCE_TOOLS)
