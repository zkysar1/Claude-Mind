"""session-binding-read.sh answers the common case without an interpreter ().

Twelve hooks (pulse, the context-reads family, tree-write-fence, the edit gates) call `session-binding-read.sh <sid>`
on every tool call to learn which agent a session belongs to. The call launched two python interpreters, 53 ms of the
80 ms the pulse hook costs. The default form now answers in bash when the resolver would answer the same way without
having to decide anything, and falls through to the resolver otherwise:

  a UUID sid; exactly ONE binding.yaml for it under a name the resolver counts; a flat file in the shape
  session-binding-write.py writes whose session_id and agent lines agree with where it lies; an agent dir with a
  local-paths.conf; an agent name YAML reads as text.

TWO THINGS ARE PINNED, because either alone proves little:

  * AGREEMENT. Every scenario runs the default form (which may take the fast path) and `--field agent` (which never does:
    a field request goes to the resolver) over the same staged tree and requires the same stdout and the same exit code.
    The second run is the old script's behaviour, so this is a differential against the code the fast path replaced.
  * MECHANISM. A `python3` shim first on PATH logs every launch and then runs the real interpreter. A scenario marked
    fast must leave an empty log; every other scenario must leave a non-empty one. Without it a fast path that never
    fires would pass the agreement check by falling through every time.

The scenarios that matter most are the ones where a fast path that is merely plausible gives a DIFFERENT answer from the
resolver: two bindings for one sid (the resolver picks the freshest), an agent line that disagrees with the directory,
a missing local-paths.conf, and an agent called `yes` (YAML parses the text as True, so the resolver rejects the
binding). Each has a mutant in the unit's evidence that turns exactly it red.

The script also carries a hand-kept copy of two constants (`_APD`, `_SDN`), which is only safe while
check-agents-parent-dir-sync.py would notice them drift. The last section pins that registration: the script is a SITES
entry for both constants, and a drifted or deleted constant in a staged copy of the tree makes the checker fail.

Runs under the environment the harness gives a hook, not a hand-run shell's (guard-1742): no MIND_* and no
CLAUDE* variables, so the agent must come from the binding. POSIX only: the shim is a shell script.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the python shim and the glob are POSIX-shell mechanisms")

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
STAGED = ("session-binding-read.sh", "_python_launcher.sh", "_session_binding.py")

SID = "e0f48769-9201-4752-afdb-9185ea625aa1"
OTHER_SID = "11111111-2222-4333-8444-555555555555"


def _binding(sid: str = SID, agent: str = "alpha", started_at: str = "2026-10-17T22:25:16", extra: str = "") -> str:
    """The text session-binding-write.py writes, byte for byte, plus whatever a scenario appends."""
    return (f"session_id: {sid}\nagent: {agent}\nmode: autonomous\nstarted_at: '{started_at}'\n"
            f"started_by: claude-code\n{extra}")


class Tree:
    """A staged project root: the three scripts the reader needs, agent dirs, and a python3 shim that logs launches."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "root"
        self.scripts = self.root / "core" / "scripts"
        self.scripts.mkdir(parents=True)
        for name in STAGED:
            shutil.copy(CORE_SCRIPTS / name, self.scripts / name)
        self.shim_dir = tmp_path / "shim"
        self.shim_dir.mkdir()
        self.shim_log = tmp_path / "python-launches.log"
        shim = self.shim_dir / "python3"
        shim.write_text(f'#!/bin/sh\necho "$@" >> "{self.shim_log}"\nexec "{sys.executable}" "$@"\n')
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def agent(self, name: str, conf: bool = True) -> Path:
        d = self.root / "agents" / name
        d.mkdir(parents=True, exist_ok=True)
        if conf:
            (d / "local-paths.conf").write_text("WORLD_PATH=/w\nMETA_PATH=/m\n", encoding="utf-8")
        return d

    def bind(self, agent: str, text: str, sid: str = SID, conf: bool = True) -> Path:
        d = self.agent(agent, conf) / "sessions" / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "binding.yaml").write_bytes(text.encode("utf-8"))
        return d / "binding.yaml"

    def run(self, *args: str) -> tuple[str, int, int]:
        """(stdout, returncode, python launches) of `session-binding-read.sh *args` under a hook's environment."""
        self.shim_log.write_text("")
        env = {"PATH": f"{self.shim_dir}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"),
               "LANG": os.environ.get("LANG", "C.UTF-8")}
        p = subprocess.run([BASH, (self.scripts / "session-binding-read.sh").as_posix(), *args], env=env,
                           cwd=str(self.root), capture_output=True, text=True, timeout=60)
        launches = len([ln for ln in self.shim_log.read_text().splitlines() if ln.strip()])
        return p.stdout, p.returncode, launches


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path)


def _agree(tree: Tree, sid: str, expect_agent: str | None, fast: bool) -> None:
    """The default form and the resolver's own answer (`--field agent`) are the same, and the interpreter ran only if it had to."""
    out, rc, launches = tree.run(sid)
    ref_out, ref_rc, ref_launches = tree.run(sid, "--field", "agent")
    assert ref_launches >= 1, "control: a field request must go to the resolver (the shim is not in effect otherwise)"
    assert (out, rc) == (ref_out, ref_rc), f"fast form {(out, rc)!r} disagrees with the resolver {(ref_out, ref_rc)!r}"
    if expect_agent is None:
        assert (out, rc) == ("", 1)
    else:
        assert (out, rc) == (expect_agent + "\n", 0)
    if fast:
        assert launches == 0, f"expected the bash fast path, but python was launched {launches} time(s)"
    else:
        assert launches >= 1, "expected a fall-through to the resolver, but no interpreter ran: the fast path answered"


# --- the case the fast path exists for -------------------------------------------------------------------------

def test_the_writers_own_file_is_answered_without_an_interpreter(tree):
    tree.bind("alpha", _binding())
    _agree(tree, SID, "alpha", fast=True)


def test_other_agents_without_a_binding_for_the_sid_do_not_matter(tree):
    tree.bind("alpha", _binding())
    tree.agent("bravo")
    tree.bind("echo", _binding(sid=OTHER_SID, agent="echo"), sid=OTHER_SID)
    _agree(tree, SID, "alpha", fast=True)


def test_quoted_values_and_blank_and_null_lines_are_still_a_flat_file(tree):
    tree.bind("alpha", f"session_id: '{SID}'\n\nagent: 'alpha'\nmode:\nstarted_by: ''\n")
    _agree(tree, SID, "alpha", fast=True)


def test_an_uppercase_uuid_is_text_to_yaml_as_well(tree):
    up = SID.upper()
    tree.bind("alpha", _binding(sid=up), sid=up)
    _agree(tree, up, "alpha", fast=True)


def test_a_dir_the_resolver_does_not_count_does_not_make_the_binding_ambiguous(tree):
    tree.bind("alpha", _binding())
    tree.bind("a.b", _binding(agent="a.b"))          # a dot in the name: _valid_agent_name rejects it
    tree.bind("scripts", _binding(agent="scripts"))  # reserved
    _agree(tree, SID, "alpha", fast=True)


# --- where a merely plausible fast path would answer differently from the resolver ------------------------------

def test_two_valid_bindings_for_one_sid_go_to_the_resolver(tree):
    tree.bind("alpha", _binding(started_at="2026-10-17T22:25:16"))
    tree.bind("bravo", _binding(agent="bravo", started_at="2026-10-18T09:00:00"))
    _agree(tree, SID, "bravo", fast=False)           # the freshest started_at wins (), not the first glob hit


def test_a_second_binding_that_the_resolver_would_reject_still_goes_to_the_resolver(tree):
    tree.bind("alpha", _binding())
    tree.bind("bravo", _binding(agent="alpha"))      # the file disagrees with its directory: no match for the resolver
    _agree(tree, SID, "alpha", fast=False)


def test_an_agent_line_that_disagrees_with_the_directory_is_unresolved(tree):
    tree.bind("alpha", _binding(agent="bravo"))
    _agree(tree, SID, None, fast=False)


def test_a_session_id_line_that_disagrees_with_the_directory_is_unresolved(tree):
    tree.bind("alpha", _binding(sid=OTHER_SID))
    _agree(tree, SID, None, fast=False)


def test_an_agent_dir_without_local_paths_conf_is_unresolved(tree):
    tree.bind("alpha", _binding(), conf=False)
    _agree(tree, SID, None, fast=False)


@pytest.mark.parametrize("word", ["yes", "no", "true", "false", "on", "off", "null", "y", "n"])
def test_an_agent_name_yaml_reads_as_a_boolean_or_null_is_not_answered_here(tree, word):
    # PyYAML parses `agent: yes` as True, str(True) != "yes", so the resolver rejects it. A fast path that compared text would not.
    tree.bind(word, _binding(agent=word))
    out, rc, launches = tree.run(SID)
    ref_out, ref_rc, _ = tree.run(SID, "--field", "agent")
    assert (out, rc) == (ref_out, ref_rc)
    assert launches >= 1


def test_an_uppercase_agent_name_is_left_to_the_resolver(tree):
    tree.bind("Alpha", _binding(agent="Alpha"))
    _agree(tree, SID, "Alpha", fast=False)


def test_a_sid_that_is_not_a_uuid_is_left_to_the_resolver(tree):
    sid = "rig-session-0001"
    tree.bind("alpha", _binding(sid=sid), sid=sid)
    _agree(tree, sid, "alpha", fast=False)


def test_a_legacy_active_agent_file_is_left_to_the_resolver(tree):
    tree.agent("alpha")
    (tree.root / f".active-agent-{SID}").write_text("alpha\n", encoding="utf-8")
    _agree(tree, SID, "alpha", fast=False)


def test_no_binding_at_all_is_unresolved(tree):
    tree.agent("alpha")
    _agree(tree, SID, None, fast=False)


# --- files that are not the writer's shape ---------------------------------------------------------------------

@pytest.mark.parametrize("label,text,expect", [
    ("comment line", _binding(extra="# a note\n"), "alpha"),
    ("indented key", _binding(extra="extra:\n  nested: 1\n"), "alpha"),
    ("crlf line endings", _binding().replace("\n", "\r\n"), "alpha"),
    ("unterminated quote elsewhere", _binding(extra="note: 'broken\n"), None),
    ("duplicate agent key", _binding() + "agent: bravo\n", None),
    ("duplicate session_id key, same value", _binding() + f"session_id: {SID}\n", "alpha"),
    ("more than sixteen lines", _binding(extra="".join(f"key_{chr(97 + i)}: v\n" for i in range(20))), "alpha"),
    ("key without a space after the colon", f"session_id:{SID}\nagent: alpha\n", None),
    ("no session_id line", "agent: alpha\nmode: autonomous\n", None),
    ("empty file", "", None),
])
def test_a_file_that_is_not_the_writers_shape_goes_to_the_resolver(tree, label, text, expect):
    tree.bind("alpha", text)
    _agree(tree, SID, expect, fast=False)


# --- the forms that were never the fast path's --------------------------------------------------------------------

def test_the_field_and_json_forms_are_the_resolvers_and_unchanged(tree):
    tree.bind("alpha", _binding())
    out, rc, launches = tree.run(SID, "--field", "mode")
    assert (out, rc) == ("autonomous\n", 0) and launches >= 1
    out, rc, launches = tree.run(SID, "--json")
    assert rc == 0 and launches >= 1 and '"agent": "alpha"' in out
    out, rc, launches = tree.run(SID, "--field", "nope")
    assert (out, rc) == ("", 1) and launches >= 1


def test_usage_errors_are_unchanged(tree):
    tree.bind("alpha", _binding())
    assert tree.run()[:2] == ("", 2)
    assert tree.run(SID, "--bogus")[:2] == ("", 2)


def test_the_answer_survives_an_agent_dir_with_a_space_in_the_tree_path(tmp_path):
    t = Tree(tmp_path / "a root with spaces")
    t.bind("alpha", _binding())
    _agree(t, SID, "alpha", fast=True)


# --- the inlined constants are a registered sync site --------------------------------------------------------------

CHECKER = CORE_SCRIPTS / "check-agents-parent-dir-sync.py"
SITE = "core/scripts/session-binding-read.sh"


def _checker_sites():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_agents_parent_dir_sync", CHECKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.CANON_PATH, mod.SITES


def _staged_checker_tree(tmp_path: Path) -> Path:
    """The checker plus every file it reads, copied under a scratch root, so a site can be mutated without touching the real one."""
    canon, sites = _checker_sites()
    real_root = CORE_SCRIPTS.parent.parent
    root = tmp_path / "sync-root"
    for rel in [canon, "core/scripts/check-agents-parent-dir-sync.py", *[path for path, _ in sites]]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(real_root / rel, root / rel)
    return root


def _run_checker(root: Path) -> tuple[str, int]:
    p = subprocess.run([sys.executable, str(root / "core/scripts/check-agents-parent-dir-sync.py")],
                       capture_output=True, text=True, timeout=60)
    return p.stdout, p.returncode


def test_the_script_is_a_registered_sync_site_for_both_constants():
    _, sites = _checker_sites()
    entry = dict(sites).get(SITE)
    assert entry is not None, f"{SITE} inlines _APD and _SDN by hand and must be in check-agents-parent-dir-sync.py SITES"
    assert {key for _, key in entry} == {"AGENTS_PARENT_DIR", "SESSIONS_DIRNAME"}


def test_the_checker_passes_on_a_staged_copy_of_the_real_tree(tmp_path):
    # the control for the mutants below: a drift reported there is the mutation's, not another site's
    root = _staged_checker_tree(tmp_path)
    out, rc = _run_checker(root)
    assert rc == 0 and out.startswith("PASS: all "), out


@pytest.mark.parametrize("pattern,replacement,expect", [
    (r'^_APD="[^"]*"', '_APD="agentz"', 'AGENTS_PARENT_DIR="agentz" drifted'),
    (r'^_SDN="[^"]*"', '_SDN="runs"', 'SESSIONS_DIRNAME="runs" drifted'),
    (r'^_SDN="[^"]*"\n', "", "pattern not found for SESSIONS_DIRNAME"),
], ids=["apd-drifted", "sdn-drifted", "sdn-deleted"])
def test_the_checker_catches_a_drifted_or_missing_constant_in_the_script(tmp_path, pattern, replacement, expect):
    import re
    root = _staged_checker_tree(tmp_path)
    target = root / SITE
    text = target.read_text(encoding="utf-8")
    mutated = re.sub(pattern, replacement, text, flags=re.MULTILINE)
    assert mutated != text, "control: the mutation must change the script"
    target.write_text(mutated, encoding="utf-8")
    out, rc = _run_checker(root)
    assert rc == 1 and SITE in out and expect in out, out
