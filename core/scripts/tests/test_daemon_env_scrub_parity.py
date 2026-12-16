"""test_daemon_env_scrub_parity.py -- the spawn scrub covers every key the daemon
self-resolves from .env.local (g-115-14103).

The daemon loads a fixed set of keys from .env.local, _N3_ALLOWED_EXACT in
the daemon's __main__.py, with setdefault, so a value inherited from whatever
shell spawned the daemon BLOCKS the .env.local value for the daemon's whole life
(g-115-2378: a test process respawned the shared daemon carrying
STORAGE_BACKEND=local and the daemon served the wrong backend for about six
minutes). The spawn scrub, daemon_env_key_is_scrubbed in
_daemon_env_scrub.sh, removes those inherited values at both spawn
sites, and its header says it covers that whole set except RUNTIME_DIR. Nothing
pinned that sentence: g-115-14103 found 6 of 22 keys missing from the list, and on
2026-12-14 the count was 8 of 26 (the object-cache pair and its two size knobs,
the pull cadence, the sweep-owner and park switches, the designated minter). The
two call-site tests, test_runtime_spawn_env_scrub.py and
test_daemon_start_env_scrub.py, each hard-code the same 14 names, so a key added
to the daemon alone could not turn either of them red.

WHAT THIS FILE PINS. Both sides are derived from source; neither is a hand-kept list.
  completeness    every key of _N3_ALLOWED_EXACT is scrubbed, except RUNTIME_DIR (the
                  sanctioned per-test isolation override) and the keys the committed
                  settings.json env block also carries. The spawn overlay
                  delivers those, and a scrubbed key is never overlay-filled
                  (g-358-183), so scrubbing one would stop its flip reaching the daemon.
  over-matching   completeness has no power against a scrub that takes too much
                  (guard-1836), so RUNTIME_DIR, the overlay-delivered keys and the
                  documented path channel (WORLD_PATH, META_PATH) are asserted kept.
  call site       the REAL rt_spawn, through the harness of
                  test_runtime_spawn_env_scrub.py, hands the daemon none of the derived
                  keys and still hands it the kept ones.
The predicate itself is executed in bash, not re-stated here.

THE SET IS READ WITH ast, NOT WITH A REGEX. The literal carries long comments that quote
names and phrases, and a raw-text extraction reads each quoted word as a member
(guard-2224): the pin would then demand a scrub for a retired name and stay red for
good. test_extractor_ignores_names_quoted_in_comments runs the loose form beside the
real one on a fixture, so the control cannot pass because its fixture is inert. The
daemon module is parsed, never imported: importing __main__ starts the daemon's
module-level machinery.

Controls live in their own test functions: a control placed after the assertion it
controls never runs when that assertion fails (rb-9019).
"""
from __future__ import annotations

import ast
import functools
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
SCRUB_SH = CORE_SCRIPTS / "_daemon_env_scrub.sh"
MAIN_PY = PROJECT_ROOT / "mind_api" / "src" / "__main__.py"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402
from test_runtime_spawn_env_scrub import (  # noqa: E402  (the harness is shared)
    _env_keys, _run_spawn, _to_bash_path,
)

# Kept on purpose, by the header of _daemon_env_scrub.sh: the per-test isolation
# override and the documented spawn-shell path channel. HOME is a bystander: a scrub
# widened to everything would take it.
KEPT = ("RUNTIME_DIR", "WORLD_PATH", "META_PATH", "HOME")


def n3_allowed_exact(src: str) -> list:
    """The members of the _N3_ALLOWED_EXACT frozenset literal in src, read with ast
    so a name quoted in a comment or docstring can never join the set. A literal of
    any other shape fails loudly: a partial set would make every check below pass
    for the wrong reason."""
    for node in ast.walk(ast.parse(src)):
        if not (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_N3_ALLOWED_EXACT"
                        for t in node.targets)):
            continue
        call = node.value
        assert (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "frozenset" and len(call.args) == 1
                and isinstance(call.args[0], ast.Set)), (
            "_N3_ALLOWED_EXACT is no longer a frozenset({...}) literal; teach "
            "n3_allowed_exact the new shape rather than guessing at it")
        members = []
        for elt in call.args[0].elts:
            assert isinstance(elt, ast.Constant) and isinstance(elt.value, str), (
                "a member of _N3_ALLOWED_EXACT is not a string literal (line "
                f"{elt.lineno}): this pin cannot read it")
            members.append(elt.value)
        return members
    raise AssertionError("no _N3_ALLOWED_EXACT assignment found in the daemon module")


@functools.lru_cache(maxsize=1)
def _real_n3() -> tuple:
    return tuple(n3_allowed_exact(MAIN_PY.read_text(encoding="utf-8")))


def _settings_env_keys() -> set:
    env = json.loads(SETTINGS.read_text(encoding="utf-8")).get("env") or {}
    return set(env)


def _scrubbed(names) -> set:
    """The subset of names the REAL daemon_env_key_is_scrubbed says it scrubs."""
    script = (
        f'source "{_to_bash_path(SCRUB_SH)}"\n'
        'for k in "$@"; do if daemon_env_key_is_scrubbed "$k"; then echo "$k"; fi; done\n'
    )
    r = subprocess.run([GIT_BASH, "-c", script, "probe", *names],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return set(r.stdout.split())


def _split() -> tuple:
    """(keys that must be scrubbed, keys the overlay delivers), both sorted."""
    n3 = set(_real_n3())
    exempt = n3 & _settings_env_keys()
    return sorted(n3 - {"RUNTIME_DIR"} - exempt), sorted(exempt)


def test_the_allow_list_literal_parsed_and_is_not_empty():
    """The anti-vacuity floors (guard-1638): an extraction that silently found
    nothing would make every other case here pass."""
    n3 = _real_n3()
    assert len(n3) >= 20 and {"STORAGE_BACKEND", "RUNTIME_DIR"} <= set(n3), (
        f"the allow-list parse looks wrong: {len(n3)} members, {sorted(n3)[:5]}...")
    assert _settings_env_keys(), "anti-vacuity: the repo settings env block is empty"


_FIXTURE = '''
_N3_ALLOWED_EXACT = frozenset({
    "REAL_ONE",
    # a retired key, "PHANTOM_KEY", is only mentioned in this comment
    "REAL_TWO",
})
'''


def test_extractor_ignores_names_quoted_in_comments():
    """guard-2224: the real extraction ignores a quoted name in a comment, and the
    loose raw-text form WOULD have been fooled by this very fixture."""
    assert n3_allowed_exact(_FIXTURE) == ["REAL_ONE", "REAL_TWO"]
    assert "PHANTOM_KEY" in re.findall(r'"([A-Z0-9_]+)"', _FIXTURE), (
        "control: the loose form must read the phantom, or this fixture is inert")


def test_the_probe_can_say_yes_and_no():
    """The controls of the two cases below, in their own function (rb-9019): the bash
    probe reports a key the scrub takes and withholds one it does not."""
    says = _scrubbed(["STORAGE_BACKEND", "HOME"])
    assert "STORAGE_BACKEND" in says, "control: the probe cannot say yes"
    assert "HOME" not in says, "control: the probe cannot say no"


def test_every_key_the_daemon_self_resolves_is_scrubbed():
    must, _ = _split()
    missing = [k for k in must if k not in _scrubbed(must)]
    assert not missing, (
        f"daemon_env_key_is_scrubbed does not scrub {missing}, yet the daemon reads "
        "each from .env.local with setdefault, so a value inherited from the spawning "
        "shell would beat it for the daemon's whole life (g-115-2378). Add each name "
        "to the storage/config case of daemon_env_key_is_scrubbed in "
        "core/scripts/_daemon_env_scrub.sh, or, when the spawn overlay delivers it, "
        "to the committed .claude/settings.json env block (g-115-14103).")


def test_the_scrub_leaves_the_sanctioned_keeps_alone():
    """guard-1836: completeness cannot see over-matching, so these must NOT match."""
    _, exempt = _split()
    keep = sorted(set(KEPT) | set(exempt))
    wrongly = sorted(set(keep) & _scrubbed(keep))
    assert not wrongly, (
        f"the scrub takes {wrongly}: RUNTIME_DIR is the per-test isolation override, "
        "WORLD_PATH and META_PATH are the documented spawn-shell path channel, and a "
        "key the settings overlay delivers is never filled once it is scrubbed")


def test_rt_spawn_hands_the_daemon_none_of_the_derived_keys():
    """The call site, not only the predicate: the REAL rt_spawn, every derived key
    exported by the poking shell, and the kept ones beside them."""
    must, exempt = _split()
    keep = ["RUNTIME_DIR", *exempt]
    exports = "".join(f'export {k}="1"\n' for k in [*must, *keep])
    keys = _env_keys(_run_spawn(exports))
    leaked = [k for k in must if k in keys]
    assert not leaked, f"rt_spawn handed the daemon keys it resolves for itself: {leaked}"
    lost = [k for k in keep if k not in keys]
    assert not lost, f"rt_spawn took keys it must leave alone: {lost}"
    assert "PATH" in keys, "sanity: capture missing PATH -- harness broken"
