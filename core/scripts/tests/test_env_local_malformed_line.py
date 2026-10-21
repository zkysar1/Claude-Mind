"""A malformed .env.local line must not abort or leak through a sourcing site ().

Sourcing a dotenv file runs every line as shell. A line whose name is not a
shell identifier (`01_KEY=value`) is not an assignment: bash runs it as a
command, fails rc=127, and prints `01_KEY=value: command not found` to stderr,
value included. Under `set -e` that aborts the script. liveness-check.sh exited
127 on every probe until the 2026-10-17 rename, and the stderr line carried the
credential value.

Every `.env.local` sourcing statement under core/scripts is DISCOVERED (by
content, never by line number), and its PRODUCTION text is run verbatim under
`set -euo pipefail` against a fixture file holding one malformed line with a
canary value between valid lines. A new sourcing site is therefore tested the
day it lands. A site whose path variable the harness does not redirect is
refused, never run: running it would source the REAL .env.local.

The positive control proves the fixture still triggers the defect on this bash,
so a green run here is not vacuous.
"""
from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

CANARY = "canary-g38304-7f3a9c"
FIXTURE = (
    "GOOD_BEFORE=alpha-ok\n"
    f"01_MALFORMED_KEY={CANARY}\n"
    "WORLD_PATH=/fixture/world\n"
    "META_PATH=/fixture/meta\n"
    "GOOD_AFTER=omega-ok\n"
)
# Path variables the harness points at the fixture dir. Anything else is refused.
REDIRECTED = ("PROJECT_ROOT", "_MD_DIR")

_SOURCE = re.compile(
    r'(?:^|[;&|(]|\bthen\b|\bdo\b)\s*(?:source|\.)\s+"?\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?/\.env\.local'
)


def _sites():
    found = []
    for path in sorted(SCRIPTS.rglob("*.sh")):
        if "tests" in path.relative_to(SCRIPTS).parts:
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lstrip().startswith("#"):
                continue
            m = _SOURCE.search(line)
            if m:
                found.append((path.name, m.group(1), line.strip()))
    return found


SITES = _sites()


def _run(statement: str, tmp_path: pathlib.Path):
    (tmp_path / ".env.local").write_bytes(FIXTURE.encode())
    harness = tmp_path / "harness.sh"
    harness.write_bytes(
        (
            "set -euo pipefail\n"
            "set -a\n"
            f"{statement}\n"
            "set +a\n"
            "printf 'GOOD_AFTER=%s\\n_MD_WORLD=%s\\n_MD_META=%s\\n' "
            '"${GOOD_AFTER:-}" "${_MD_WORLD:-}" "${_MD_META:-}"\n'
        ).encode()
    )
    env = {k: v for k, v in os.environ.items()
           if k not in ("GOOD_BEFORE", "GOOD_AFTER", "_MD_WORLD", "_MD_META")}
    for var in REDIRECTED:
        env[var] = tmp_path.as_posix()
    return subprocess.run([BASH, harness.as_posix()], capture_output=True, env=env, timeout=60)


def test_discovery_finds_the_known_sites():
    names = {name for name, _, _ in SITES}
    # An empty selection is not a pass: a refactor that breaks discovery must fail here.
    assert {"liveness-check.sh", "jsonl-hygiene.sh"} <= names, SITES


def test_fixture_triggers_the_defect_on_this_bash(tmp_path):
    proc = _run('. "$PROJECT_ROOT/.env.local"', tmp_path)
    assert proc.returncode != 0, "the bare form no longer fails: the fixture is vacuous"
    assert CANARY.encode() in proc.stderr, "the bare form no longer leaks: the fixture is vacuous"


@pytest.mark.parametrize("name,var,statement", SITES, ids=[f"{n}:{v}" for n, v, _ in SITES])
def test_sourcing_site_survives_a_malformed_line(name, var, statement, tmp_path):
    assert var in REDIRECTED, (
        f"{name} sources .env.local through ${var}, which this harness does not redirect; "
        "add it to REDIRECTED before this site can be tested"
    )
    proc = _run(statement, tmp_path)
    assert proc.returncode == 0, (name, proc.returncode, proc.stderr[-300:])
    assert proc.stderr == b"", (name, proc.stderr[-300:])
    assert CANARY.encode() not in proc.stdout
    out = dict(line.split("=", 1) for line in proc.stdout.decode().splitlines() if "=" in line)
    # A valid line AFTER the malformed one was still loaded.
    assert (out.get("GOOD_AFTER") == "omega-ok"
            or out.get("_MD_WORLD") == "/fixture/world"
            or out.get("_MD_META") == "/fixture/meta"), (name, out)
