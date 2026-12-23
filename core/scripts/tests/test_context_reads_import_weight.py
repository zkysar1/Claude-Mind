"""What an import of the context-reads engine brings with it, and the Scope it still builds ().

Every context-reads child imports core/scripts/context_reads.py, two of them on each Read, and the hook dispatcher is to
import it too once it answers those hooks in its own process (it is started with "python -S"). dataclasses (which imports
inspect) and typing were most of what the import cost, for one class and one alias: measured 2026-12-16 on a Windows box,
inside a "python -S" process that already held the dispatcher, 41 rounds, the arms interleaved, the import took 100 ms
(median) with them and 35 ms without.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import context_reads as cr  # noqa: E402

HEAVY = ["dataclasses", "inspect", "typing"]
_PROBE = ("import json, sys\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "%s\n"
          "print(json.dumps([m for m in json.loads(sys.argv[2]) if m in sys.modules]))\n")


def _loaded_after(statement: str) -> list:
    """Which of HEAVY a bare interpreter (-S, as the dispatcher is started) holds after the statement."""
    proc = subprocess.run([sys.executable, "-S", "-c", _PROBE % statement, str(SCRIPTS), json.dumps(HEAVY)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_engine_imports_without_dataclasses_inspect_or_typing():
    assert _loaded_after("import context_reads") == []
    # control: the probe names these modules when something does import them, so the empty list above is a reading
    assert _loaded_after("import context_reads, dataclasses, inspect, typing") == HEAVY


def test_a_scope_takes_the_arguments_it_took_as_a_dataclass_and_compares_as_it_did(tmp_path):
    """Five arguments in this order, by place or by name; equal by value over every field; not hashable."""
    root, world, agent = tmp_path / "p", tmp_path / "w", tmp_path / "p" / "agents" / "alpha"
    by_place = cr.Scope(root, world, agent, "alpha", ("/x",))
    by_name = cr.Scope(project_root=root, world_dir=world, agent_dir=agent, agent_name="alpha", agent_write_roots=("/x",))
    assert by_place == by_name and not (by_place != by_name)
    assert by_place != cr.Scope(root, world, agent, "bravo", ("/x",))
    assert by_place != cr.Scope(root, world, agent, "alpha", ())
    assert (by_place == object()) is False
    with pytest.raises(TypeError):
        hash(by_place)
    fields = ("project_root", "world_dir", "agent_dir", "agent_name", "agent_write_roots", "config_dir", "conventions_dir",
              "domain_conventions_dir", "session_dir", "sessions_root", "tracked_prefixes", "tracked_files",
              "advisory_extra_prefixes", "identity_files")
    assert repr(by_place) == "Scope(%s)" % ", ".join("%s=%r" % (k, getattr(by_place, k)) for k in fields)

    config = root / "core" / "config"
    assert (by_place.config_dir, by_place.conventions_dir) == (config, config / "conventions")
    assert by_place.domain_conventions_dir == world / "conventions"
    assert (by_place.session_dir, by_place.sessions_root) == (agent / "session", agent / "sessions")
    assert by_place.tracked_prefixes == [str(config), str(root / ".claude" / "skills"),
                                         str(world / "knowledge" / "tree"), str(world / "conventions")]
    assert by_place.tracked_files == [str(agent / "session" / "aspirations-compact.json"),
                                      str(agent / "session" / "aspirations-compact-summary.json")]
    assert by_place.advisory_extra_prefixes == [str(root / "core" / "scripts")]
    assert by_place.identity_files == [str(agent / "self.md"), str(world / "program.md")]
    assert by_place.tree_prefix == str(world / "knowledge" / "tree").replace("\\", "/")

    bare = cr.Scope(root)
    assert (bare.world_dir, bare.agent_dir, bare.agent_name, bare.agent_write_roots) == (None, None, None, ())
    assert (bare.domain_conventions_dir, bare.session_dir, bare.sessions_root, bare.tree_prefix) == (None, None, None, None)
    assert bare.tracked_files == [] and bare.tracked_prefixes == [str(config), str(root / ".claude" / "skills")]
    assert bare.identity_files == []

    assert cr.Scope.from_paths(project_root=str(root), world=str(world), agent=str(agent), agent_name="alpha",
                               agent_write_roots=["/x"]) == by_place
