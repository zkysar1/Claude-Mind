"""test_read_path_resolve_hook.py -- : a Read of world/... or meta/... resolves.

Read world/conventions/foo.md used to answer "File does not exist": the Read tool resolves a relative
path against the project checkout, and world/ and meta/ are EXTERNAL roots named in
<agent>/local-paths.conf. read-path-resolve-hook.py (PreToolUse[Read]) rewrites the file_path.

Claude Code expands a relative file_path to an absolute one before any hook runs (measured 2026-12-04,
g-115-8127: world/x.md, ./world/x.md and <project>/world/x.md all arrive as <project>/world/x.md), so
the hook is tested on that spelling first and on the relative one second.

One pin shape, shared with the vessel resolver (Zak-Code virtual_paths.py, g-379-11): both prefixes
resolve, every other path passes through, and the hook stays fail-open.

  1  world/ and meta/ resolve to the configured roots, as expanded and as typed; other Read fields survive
  2  a backslash-spelled path resolves like the slash spelling
  3  pass-through: every other path, and any path outside the project, leaves no output
  4  a literal file that exists is read as before; a root that IS the project's own directory is a no-op
  5  other tools (Write, Edit, MultiEdit, ...) are never rewritten
  6  fail-open: garbage stdin, no PROJECT_ROOT, no agent, no conf, an unset root
  7  parity with _paths.resolve_file_path on the same two roots
  8  registry wiring: the LAST child of the Read entry (rb-12604); its path_needles are a necessary condition
  9  a bare world or meta directory resolves for Grep, Glob and LS, the tools that take a DIRECTORY (g-378-17922); Read is unchanged
  10 LS, the listing tool of the sequential harness, resolves like Grep and Glob and keeps its other field (g-391-424)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
CORE_SCRIPTS = HERE.parent
REPO = CORE_SCRIPTS.parent.parent
HOOK_PY = CORE_SCRIPTS / "read-path-resolve-hook.py"
HOOK_SH = CORE_SCRIPTS / "read-path-resolve-hook.sh"
REGISTRY = REPO / "core" / "config" / "hook-registry.json"

sys.path.insert(0, str(CORE_SCRIPTS))


@pytest.fixture()
def project(tmp_path):
    """A project checkout with one agent whose local-paths.conf names two external roots."""
    root = tmp_path / "proj"
    world = tmp_path / "ext" / "world"
    meta = tmp_path / "ext" / "meta"
    (root / "agents" / "alpha").mkdir(parents=True)
    world.mkdir(parents=True)
    meta.mkdir(parents=True)
    (root / "agents" / "alpha" / "local-paths.conf").write_text(
        'WORLD_PATH="%s"\nMETA_PATH="%s"\n' % (world, meta), encoding="utf-8")
    return SimpleNamespace(root=str(root), world=str(world), meta=str(meta))


def run_hook(project, file_path, tool="Read", agent="alpha", with_root=True, sid="sid-test", raw=None, **extra):
    """Run the hook body with a synthetic payload; return the completed process."""
    env = {k: v for k, v in os.environ.items() if k not in ("PROJECT_ROOT", "MIND_AGENT", "MIND_SID")}
    if with_root:
        env["PROJECT_ROOT"] = project.root
    if agent:
        env["MIND_AGENT"] = agent
    text = raw if raw is not None else json.dumps(
        {"tool_name": tool, "tool_input": dict({"file_path": file_path}, **extra), "session_id": sid})
    return subprocess.run([sys.executable, str(HOOK_PY)], input=text, capture_output=True, text=True,
                          env=env, timeout=120)


def run_dir_hook(project, path, tool="Grep", **kw):
    """The hook body on a Grep or Glob payload: the directory travels in tool_input.path and there is no file_path key
    (measured 2026-12-09, g-378-17410)."""
    raw = json.dumps({"tool_name": tool, "tool_input": {"pattern": "x", "path": path}, "session_id": "sid-test"})
    return run_hook(project, "", raw=raw, **kw)


def rewritten(proc):
    """The updatedInput of a rewrite, or None when the hook approved without a mutation."""
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "allow"
    return out["updatedInput"]


def expect(root, rest):
    return root.rstrip("/\\") + "/" + rest


def lit(project, rest):
    """The spelling Claude Code hands a hook for a Read of the relative path rest: the project's own literal path."""
    return project.root + "/" + rest


def test_world_and_meta_resolve_to_the_configured_roots(project):
    w = rewritten(run_hook(project, lit(project, "world/conventions/foo.md")))
    m = rewritten(run_hook(project, lit(project, "meta/strategies/bar.yaml")))
    assert w == {"file_path": expect(project.world, "conventions/foo.md")}
    assert m == {"file_path": expect(project.meta, "strategies/bar.yaml")}


def test_the_relative_spelling_resolves_too(project):
    # a harness that does not expand a relative path hands the hook the spelling the model typed
    assert rewritten(run_hook(project, "world/conventions/foo.md")) == {"file_path": expect(project.world, "conventions/foo.md")}
    assert rewritten(run_hook(project, "meta/x.yaml")) == {"file_path": expect(project.meta, "x.yaml")}


def test_other_read_fields_survive_the_rewrite(project):
    got = rewritten(run_hook(project, lit(project, "world/knowledge/tree/x.md"), offset=40, limit=25, pages="1-2"))
    assert got == {"file_path": expect(project.world, "knowledge/tree/x.md"), "offset": 40, "limit": 25, "pages": "1-2"}


def test_backslash_spelling_resolves_like_the_slash_spelling(project):
    win = lit(project, "world/conventions/foo.md").replace("/", "\\")
    assert rewritten(run_hook(project, win)) == {"file_path": expect(project.world, "conventions/foo.md")}


@pytest.mark.parametrize("rel", [
    "agents/alpha/self.md",                 # an ordinary project path
    "core/scripts/x.py",
    "worldly/foo.md",                       # a longer first segment
    "metadata/foo.md",
    "world",                                # nothing after the prefix
    "meta",
    "world/",
    "world//",
    "world/../agents/alpha/self.md",        # a rewrite never leaves the configured root
    "world/a/../b.md",
    "meta/../world/x.md",
    "agents/alpha/world/x.md",              # a world/ below another directory is not the project's own
])
def test_every_other_path_passes_through_untouched(project, rel):
    for spelling in (rel, lit(project, rel)):
        proc = run_hook(project, spelling)
        assert rewritten(proc) is None and proc.stdout == "", spelling


def test_a_path_outside_the_project_passes_through_untouched(project):
    for path in ("/abs/path/world/conventions/foo.md", "C:/work/world/foo.md",
                 expect(project.world, "conventions/foo.md"),    # the configured root itself: the common, already-correct spelling
                 expect(project.meta, "x.yaml"), ""):
        assert rewritten(run_hook(project, path)) is None, path


def test_a_literal_file_that_exists_is_read_as_before(project):
    d = Path(project.root) / "world" / "conventions"
    d.mkdir(parents=True)
    (d / "foo.md").write_text("literal", encoding="utf-8")
    assert rewritten(run_hook(project, lit(project, "world/conventions/foo.md"))) is None
    assert rewritten(run_hook(project, "world/conventions/foo.md")) is None
    # only a Read that would have failed is rewritten: a sibling that does not exist still resolves
    assert rewritten(run_hook(project, lit(project, "world/conventions/other.md"))) == {
        "file_path": expect(project.world, "conventions/other.md")}


def test_a_root_that_is_the_projects_own_directory_is_a_no_op(project):
    (Path(project.root) / "agents" / "alpha" / "local-paths.conf").write_text(
        'WORLD_PATH="%s/world"\n' % project.root, encoding="utf-8")
    assert rewritten(run_hook(project, lit(project, "world/x.md"))) is None


@pytest.mark.parametrize("tool", ["Grep", "Glob", "LS"])
@pytest.mark.parametrize("prefix", ["world", "meta"])
def test_a_bare_root_resolves_for_the_tools_that_take_a_directory(project, tool, prefix):
    """Grep, Glob and LS take a DIRECTORY, so path=world names the root itself. With nothing after the prefix it was never
    rewritten and the call answered 'Path not found' (g-378-17922). Every spelling of the bare root resolves, and the
    other fields of the call travel with it."""
    want = {"pattern": "x", "path": getattr(project, prefix)}
    for spelling in (prefix, prefix + "/", project.root + "/" + prefix, project.root + "//" + prefix + "/",
                     (project.root + "/" + prefix).replace("/", "\\")):
        assert rewritten(run_dir_hook(project, spelling, tool=tool)) == want, spelling


@pytest.mark.parametrize("tool", ["Grep", "Glob", "LS"])
@pytest.mark.parametrize("path", ["worldly", "metadata", "notworld", "WORLD", "agents/alpha/world", "../world", "world/../meta"])
def test_a_directory_that_is_not_the_bare_root_passes_through_untouched(project, tool, path):
    for spelling in (path, project.root + "/" + path):
        proc = run_dir_hook(project, spelling, tool=tool)
        assert rewritten(proc) is None and proc.stdout == "", spelling


@pytest.mark.parametrize("tool", ["Grep", "Glob", "LS"])
def test_a_bare_root_that_exists_literally_or_is_the_projects_own_directory_is_left_alone(project, tool):
    (Path(project.root) / "world").mkdir()
    assert rewritten(run_dir_hook(project, "world", tool=tool)) is None  # the literal directory exists: searched as before
    assert rewritten(run_dir_hook(project, "meta", tool=tool)) == {"pattern": "x", "path": project.meta}  # its sibling does not
    (Path(project.root) / "world").rmdir()
    (Path(project.root) / "agents" / "alpha" / "local-paths.conf").write_text(
        'WORLD_PATH="%s/world"\n' % project.root, encoding="utf-8")
    assert rewritten(run_dir_hook(project, "world", tool=tool)) is None  # the configured root IS the project's own directory


def test_a_listing_resolves_and_keeps_its_other_field(project):
    """LS is the sequential harness's listing tool: it carries the directory in `path` as typed, beside `include_ignored`, and with no
    path it lists the project folder (g-391-424)."""
    def ls(**tool_input):
        return rewritten(run_hook(project, "", raw=json.dumps({"tool_name": "LS", "tool_input": tool_input, "session_id": "sid-test"})))

    assert ls(path="world/knowledge/tree", include_ignored=True) == {"path": expect(project.world, "knowledge/tree"), "include_ignored": True}
    assert ls(path=lit(project, "meta/strategies")) == {"path": expect(project.meta, "strategies")}
    assert ls() is None and ls(path="") is None and ls(path="core/scripts") is None


def test_a_bare_root_fails_open_without_project_root_agent_or_conf(project):
    assert rewritten(run_dir_hook(project, "world", with_root=False)) is None
    assert rewritten(run_dir_hook(project, "world", agent=None)) is None
    assert rewritten(run_dir_hook(project, "world", agent="ghost")) is None
    # the control: the same call with all three present resolves, so the three Nones above are the fail-open and not a dead hook
    assert rewritten(run_dir_hook(project, "world")) == {"pattern": "x", "path": project.world}


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "Grep", "Bash"])
def test_other_tools_are_never_rewritten(project, tool):
    # Write and Edit have their own gate (path-resolution-hook.py denies a literal virtual-prefix target on
    # purpose), and Claude Code checks an Edit target exists before any hook runs.
    assert rewritten(run_hook(project, lit(project, "world/conventions/foo.md"), tool=tool)) is None


def test_fail_open_on_garbage_stdin_and_a_missing_payload(project):
    for raw in ("", "not json", "[]", "null", '{"tool_name": "Read"}', '{"tool_name": "Read", "tool_input": "world/x"}'):
        proc = run_hook(project, "", raw=raw)
        assert proc.returncode == 0 and proc.stdout == "", raw


def test_fail_open_without_project_root_agent_conf_or_root(project):
    target = lit(project, "world/x.md")
    assert rewritten(run_hook(project, target, with_root=False)) is None
    assert rewritten(run_hook(project, target, agent=None)) is None       # no agent bound to the session
    assert rewritten(run_hook(project, target, agent="ghost")) is None    # an agent with no local-paths.conf
    (Path(project.root) / "agents" / "alpha" / "local-paths.conf").write_text(
        'META_PATH="%s"\n' % project.meta, encoding="utf-8")              # WORLD_PATH unset
    assert rewritten(run_hook(project, target)) is None
    assert rewritten(run_hook(project, lit(project, "meta/x.md"))) == {"file_path": expect(project.meta, "x.md")}


def test_resolution_matches_paths_resolve_file_path(project):
    """The contract is _paths.resolve_file_path's: a drift between the two fails here."""
    env = dict(os.environ, MIND_WORLD=project.world, MIND_META=project.meta, PYTHONPATH=str(CORE_SCRIPTS))
    for virtual in ("world/a/b.md", "meta/c/d.yaml"):
        proc = subprocess.run(
            [sys.executable, "-c", "import sys, _paths; print(_paths.resolve_file_path(sys.argv[1]))", virtual],
            capture_output=True, text=True, env=env, cwd=str(REPO), timeout=120)
        assert proc.returncode == 0, proc.stderr
        want = Path(proc.stdout.strip().splitlines()[-1])
        got = rewritten(run_hook(project, lit(project, virtual)))
        assert Path(got["file_path"]) == want, (virtual, got, want)


def _read_children(matcher="Read"):
    reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    blocks = [b for b in reg["hooks"]["PreToolUse"] if b.get("matcher") == matcher]
    assert len(blocks) == 1
    return blocks[0]["hooks"]


def test_registered_last_on_read_with_path_needles_as_a_necessary_condition():
    import hook_registry
    kids = _read_children()
    mine = [k for k in kids if k["command"].endswith("core/scripts/read-path-resolve-hook.sh")]
    assert len(mine) == 1 and kids[-1] is mine[0], "gates first, the rewriter last (rb-12604)"
    assert (CORE_SCRIPTS / "read-path-resolve-hook.sh").is_file() and HOOK_PY.is_file()
    assert mine[0]["timeout"] >= 15

    def fires(path, tool="Read"):
        return hook_registry.can_fire(mine[0], json.dumps({"tool_name": tool, "tool_input": {"file_path": path if tool == "Read" else None, "path": path if tool != "Read" else None}}).encode())

    # a necessary condition, not the decision: the expanded literal AND the real configured root both carry a
    # world/ or meta/ segment, so both start the process, and the hook itself leaves the second alone
    for path in ("world/x.md", "meta/x.yaml", "/opt/p/world/x.md", "/opt/p/meta/a/b.md", "C:\\p\\meta\\x.md",
                 "/opt/p/.data/world/a/b.md"):
        assert fires(path, "Read"), path
    for path in ("agents/alpha/self.md", "/opt/p/core/scripts/x.py", "worldly/x.md", "/opt/p/metadata/x",
                 "/opt/p/worldview/x.md", "meta", "world"):
        assert not fires(path, "Read"), path


def test_registered_last_on_grep_with_path_needles_as_a_necessary_condition():
    import hook_registry
    kids = _read_children(matcher="Grep")
    mine = [k for k in kids if k["command"].endswith("core/scripts/read-path-resolve-hook.sh")]
    assert len(mine) == 1 and kids[-1] is mine[0], "gates first, the rewriter last (rb-12604)"
    assert (CORE_SCRIPTS / "read-path-resolve-hook.sh").is_file() and HOOK_PY.is_file()
    assert mine[0]["timeout"] >= 15

    def fires(path):
        return hook_registry.can_fire(mine[0], json.dumps({"tool_name": "Grep", "tool_input": {"path": path}}).encode(), tool_name="Grep")

    # the bare root is a path these two tools take, so the needle admits it as well ()
    for path in ("world/", "meta/a/b/", "/opt/p/world/conventions", "world/conventions/", "world", "meta", "/opt/p/world", "C:\\p\\meta"):
        assert fires(path), path
    for path in ("agents/alpha/", "/opt/p/core/scripts/", "worldly/", "metadata/", "worldly", "metadata", "/opt/p/worldview"):
        assert not fires(path), path


@pytest.mark.parametrize("tool", ["Glob", "LS"])
def test_registered_last_on_glob_and_ls_with_path_needles_as_a_necessary_condition(tool):
    import hook_registry
    kids = _read_children(matcher=tool)
    mine = [k for k in kids if k["command"].endswith("core/scripts/read-path-resolve-hook.sh")]
    assert len(mine) == 1 and kids[-1] is mine[0], "gates first, the rewriter last (rb-12604)"
    assert (CORE_SCRIPTS / "read-path-resolve-hook.sh").is_file() and HOOK_PY.is_file()
    assert mine[0]["timeout"] >= 15

    def fires(path):
        return hook_registry.can_fire(mine[0], json.dumps({"tool_name": tool, "tool_input": {"path": path}}).encode(), tool_name=tool)

    for path in ("world/", "meta/", "/opt/p/world/knowledge", "world/**", "world", "meta", "/opt/p/meta"):
        assert fires(path), path
    for path in ("agents/alpha/", "/opt/p/core/", "notworld/", "metadata/", "notworld", "metadata", "worldly"):
        assert not fires(path), path


def test_wrapper_text_is_fail_open_and_sentinel_first():
    lines = [l for l in HOOK_SH.read_text(encoding="utf-8").splitlines() if l.strip() and not l.lstrip().startswith("#")]
    assert lines[0].startswith("{ _HF_DIR="), "the hook-fire-audit sentinel is the first executable line"
    assert lines[-1] == "exit 0"
    assert "2>/dev/null" in "\n".join(lines) and "read-path-resolve-hook.py" in "\n".join(lines)
