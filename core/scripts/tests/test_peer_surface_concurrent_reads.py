"""peer-surface.sh makes its three daemon reads at the same time ().

/prime's peer summary spent most of a run on three daemon reads made one after
another: team-state, then the 7-day coordination and findings windows (19-26 s a
run on a loaded Windows box, 2026-10-29). They now start together, each into its
own file, while the registry and self-identity parse runs, and the files are read
back in the order the sequential version used.

The script runs here in a tmp tree against stand-ins: stub team-state-read.sh and
board-read.sh answer from files the test writes (nothing reaches a daemon), and a
stub peer_surface.py records what it is handed. SEQUENTIAL is the script before
the change (7446c5f9a5, comment lines dropped), kept as the oracle:

  * peer_surface.py gets the same stdin bytes and PEER_* values from both, for a
    realistic case and for cases on the edges of the read-back: a reply with no
    trailing newline, one ending in CRLF, reads that fail, a team-state read that
    prints JSON and still exits non-zero. The stubs see the same calls;
  * the reads overlap: each stub waits until all three have started, so a read
    made alone records a timeout. SEQUENTIAL records two, the positive control;
  * a run leaves no temp dir behind, and a failed mktemp prints a visible line and
    reads nothing, rather than reporting a quiet channel.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

# Registry files in the shapes the parse meets: CRLF (a core.autocrlf checkout), LF with
# a comment and padded values, and one with no environment_id (skipped).
REGISTRY = {
    "self-env.yaml": b"environment_id: self-env\r\nbackend: own-cloud\r\n",
    "peer-env.yaml": b"# a peer\nenvironment_id:   peer-env\nbackend:  local\n",
    "no-id.yaml": b"backend: local\n",
}

SEQUENTIAL = r"""#!/usr/bin/env bash
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

WINDOW="168h"
WINDOW_LABEL="7d"
AS_JSON=""
while [ $# -gt 0 ]; do
    case "$1" in
        --window) WINDOW="${2:-168h}"; WINDOW_LABEL="$WINDOW"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --json)   AS_JSON="1"; shift ;;
        *)        shift ;;
    esac
done

cd "${PROJECT_ROOT:-$SCRIPT_DIR/../..}" 2>/dev/null || true

REGISTRY="{}"
if [ -d core/config/environments ]; then
    REGISTRY=$(
        for f in core/config/environments/*.yaml; do
            [ -f "$f" ] || continue
            eid=$(grep -m1 '^environment_id:' "$f" 2>/dev/null | sed 's/^environment_id:[[:space:]]*//')
            bk=$(grep -m1 '^backend:' "$f" 2>/dev/null | sed 's/^backend:[[:space:]]*//')
            [ -n "$eid" ] && printf '%s\t%s\n' "$eid" "$bk"
        done | $PYLAUNCH -c '
import sys, json
out = {}
for line in sys.stdin:
    parts = line.rstrip("\n").split("\t")
    if parts and parts[0]:
        out[parts[0]] = parts[1] if len(parts) > 1 else ""
print(json.dumps(out))
' 2>/dev/null
    )
    [ -n "$REGISTRY" ] || REGISTRY="{}"
fi

SELF_ENV="${ENVIRONMENT_ID:-}"
if [ -z "$SELF_ENV" ] && [ -f .env.local ]; then
    SELF_ENV=$(grep -m1 '^ENVIRONMENT_ID=' .env.local 2>/dev/null | cut -d= -f2- | tr -d '"'"'"' \r')
fi

ROSTER=$(bash core/scripts/team-state-read.sh --json 2>/dev/null | $PYLAUNCH -c '
import sys, json
try:
    d = json.load(sys.stdin)
    print(",".join(sorted((d.get("agent_status") or {}).keys())))
except Exception:
    print("")
' 2>/dev/null) || ROSTER=""

BOARD=$(
    for ch in coordination findings; do
        bash core/scripts/board-read.sh --channel "$ch" --since "$WINDOW" --json 2>/dev/null
    done
)

printf '%s\n' "$BOARD" | \
    PEER_SELF_ENV="$SELF_ENV" PEER_REGISTRY="$REGISTRY" PEER_ROSTER="$ROSTER" \
    PEER_WINDOW="$WINDOW_LABEL" PEER_JSON="$AS_JSON" \
    $PYLAUNCH core/scripts/peer_surface.py 2>/dev/null

exit 0
"""

# One stand-in daemon read. It logs its call, marks that it started, optionally waits
# until all three reads have started (at most STUB_BARRIER seconds, then it logs a
# timeout), optionally lists TMPDIR while the run is live, optionally holds its answer
# back (STUB_DELAY), then prints the answer the test wrote and exits with its code.
_STUB_BODY = r"""
printf '%s\n' "$name $ARGS" >> "$STUB_DIR/calls"
: > "$STUB_DIR/started-$name"
if [ -n "${STUB_BARRIER:-}" ]; then
    end=$((SECONDS + STUB_BARRIER))
    until [ -e "$STUB_DIR/started-team-state" ] && [ -e "$STUB_DIR/started-coordination" ] \
            && [ -e "$STUB_DIR/started-findings" ]; do
        if [ "$SECONDS" -ge "$end" ]; then printf '%s\n' "$name" >> "$STUB_DIR/timeouts"; break; fi
        sleep 0.05
    done
fi
[ -n "${STUB_LIST_TMP:-}" ] && ls -A "$TMPDIR" >> "$STUB_DIR/tmp-during"
[ -n "${STUB_DELAY:-}" ] && sleep "$STUB_DELAY"
[ -f "$STUB_DIR/out-$name" ] && cat "$STUB_DIR/out-$name"
rc=0
[ -f "$STUB_DIR/rc-$name" ] && rc=$(<"$STUB_DIR/rc-$name")
exit "$rc"
"""
TEAM_STATE_READ = '#!/usr/bin/env bash\nARGS="$*"\nname=team-state\n' + _STUB_BODY
BOARD_READ = ('#!/usr/bin/env bash\nARGS="$*"\nname=""\n'
              'while [ $# -gt 0 ]; do [ "$1" = --channel ] && name=$2; shift; done\n' + _STUB_BODY)
CAPTURE = r'''import json, os, sys
rec = {k: os.environ.get(k) for k in ("PEER_SELF_ENV", "PEER_REGISTRY", "PEER_ROSTER", "PEER_WINDOW", "PEER_JSON")}
rec["stdin"] = sys.stdin.buffer.read().hex()
with open(os.environ["STUB_CAPTURE"], "w", encoding="utf-8") as fh:
    json.dump(rec, fh, sort_keys=True)
print("peer_surface stand-in ran")
'''

ROWS_C = (b'{"id": "msg-1", "author": "agent@peer-env", "channel": "coordination", "text": "a"}\n'
          b'{"id": "msg-2", "author": "alpha", "channel": "coordination", "text": "b"}\n')
ROWS_F = b'{"id": "msg-3", "author": "agent@peer-env", "channel": "findings", "text": "c"}\n'

CASES = {
    # What /prime sees on a box like this one: a registry, the identity from a quoted
    # CRLF .env.local, JSONL replies and a roster.
    "registry-and-env-local": dict(
        registry=True, env_local=b'FOO=1\r\nENVIRONMENT_ID="self-env"\r\nBAR=2\r\n',
        environment_id=None, args=[], delay=None,
        out={"team-state": b'{"agent_status": {"bravo": {}, "alpha": {}}}\n',
             "coordination": ROWS_C, "findings": ROWS_F},
        rc={}),
    # The edges of the read-back: a reply with no trailing newline, then one ending in
    # CRLF; a team-state read that prints JSON and still fails (the sequential pipeline
    # dropped that roster); the identity from the environment; --window and --json.
    # The delay holds every read back past the local parse, so a script that did not
    # wait for them would read empty files.
    "edge-replies": dict(
        registry=False, env_local=None, environment_id="peer-env-from-env",
        args=["--window", "24h", "--json"], delay="1.5",
        out={"team-state": b'{"agent_status": {"alpha": {}}}',
             "coordination": b'{"id": "c1"}\n{"id": "c2"}', "findings": b'{"id": "f1"}\r\n{"id": "f2"}\r\n'},
        rc={"team-state": 1}),
    # Every read fails and prints nothing usable; no registry and no .env.local.
    "everything-fails": dict(
        registry=False, env_local=None, environment_id=None, args=[], delay=None,
        out={"team-state": b"not json"}, rc={"team-state": 1, "coordination": 1, "findings": 1}),
}

_SCRUB = ("PROJECT_ROOT", "ENVIRONMENT_ID", "TMPDIR")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _tree(base: Path, script: str | None, case: dict) -> Path:
    """A project root holding the script under test, its launcher helper and the stubs.

    script=None copies the real peer-surface.sh byte for byte."""
    root = base / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    if script is None:
        shutil.copyfile(SCRIPTS / "peer-surface.sh", scripts / "peer-surface.sh")
    else:
        _write(scripts / "peer-surface.sh", script)
    shutil.copyfile(SCRIPTS / "_python_launcher.sh", scripts / "_python_launcher.sh")
    _write(scripts / "team-state-read.sh", TEAM_STATE_READ)
    _write(scripts / "board-read.sh", BOARD_READ)
    _write(scripts / "peer_surface.py", CAPTURE)
    if case["registry"]:
        reg = root / "core" / "config" / "environments"
        reg.mkdir(parents=True)
        for name, data in REGISTRY.items():
            (reg / name).write_bytes(data)
    if case["env_local"] is not None:
        (root / ".env.local").write_bytes(case["env_local"])
    return root


def _run(base: Path, script: str | None, case: dict, *, barrier: int | None = None,
         tmpdir: Path | None = None, list_tmp: bool = False) -> dict:
    root = _tree(base, script, case)
    stub = base / "stub"
    stub.mkdir()
    for name, data in case["out"].items():
        (stub / f"out-{name}").write_bytes(data)
    for name, rc in case["rc"].items():
        _write(stub / f"rc-{name}", str(rc))
    if tmpdir is None:
        tmpdir = base / "tmp"
        tmpdir.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k not in _SCRUB and not k.startswith(("PEER_", "STUB_"))}
    env.update(PROJECT_ROOT=root.as_posix(), STUB_DIR=stub.as_posix(),
               STUB_CAPTURE=(stub / "capture.json").as_posix(), TMPDIR=tmpdir.as_posix())
    if case["environment_id"] is not None:
        env["ENVIRONMENT_ID"] = case["environment_id"]
    if case["delay"]:
        env["STUB_DELAY"] = case["delay"]
    if barrier is not None:
        env["STUB_BARRIER"] = str(barrier)
    if list_tmp:
        env["STUB_LIST_TMP"] = "1"
    # Files, not pipes: a Git-Bash child's pipes outlive a subprocess timeout (guard-4375).
    with open(base / "stdout", "wb") as out, open(base / "stderr", "wb") as err:
        p = subprocess.run([BASH, str(root / "core" / "scripts" / "peer-surface.sh"), *case["args"]],
                           stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, cwd=root,
                           timeout=300)

    def lines(name):
        f = stub / name
        return f.read_text(encoding="utf-8").splitlines() if f.exists() else None

    capture = stub / "capture.json"
    return {"rc": p.returncode, "stdout": (base / "stdout").read_bytes(),
            "capture": json.loads(capture.read_text(encoding="utf-8")) if capture.exists() else None,
            "calls": sorted(lines("calls") or []), "timeouts": lines("timeouts"),
            "tmp_during": lines("tmp-during"),
            "tmp_after": sorted(e.name for e in tmpdir.iterdir()) if tmpdir.exists() else None}


@pytest.mark.parametrize("name", sorted(CASES))
def test_inputs_match_the_sequential_version(name, tmp_path):
    case = CASES[name]
    old = _run(tmp_path / "sequential", SEQUENTIAL, case)
    new = _run(tmp_path / "concurrent", None, case)
    assert old["rc"] == new["rc"] == 0
    assert old["capture"] is not None, "the oracle never reached peer_surface.py"
    assert new["capture"] == old["capture"]
    assert new["stdout"] == old["stdout"]
    assert new["calls"] == old["calls"] and len(new["calls"]) == 3


def test_the_realistic_case_values(tmp_path):
    """The values themselves, so a stub that broke both arms alike cannot pass."""
    new = _run(tmp_path, None, CASES["registry-and-env-local"])
    cap = new["capture"]
    assert cap["PEER_SELF_ENV"] == "self-env"
    assert cap["PEER_ROSTER"] == "alpha,bravo"
    # Only the CRLF file's key is pinned, and only up to the CR: the shell decides whether
    # that file's key and backend keep their trailing CR (MSYS command substitution strips
    # the CRLF, Linux bash leaves the CR for python to carry into both). The equivalence
    # test holds both arms to the same value either way.
    reg = json.loads(cap["PEER_REGISTRY"])
    assert reg["peer-env"] == "local" and "self-env" in {k.rstrip("\r") for k in reg} and len(reg) == 2
    assert bytes.fromhex(cap["stdin"]) == ROWS_C + ROWS_F
    assert cap["PEER_WINDOW"] == "7d" and not cap["PEER_JSON"]


# Long enough for three background launches on a loaded box; a read made alone then
# fails the test after this many seconds rather than hanging it.
BARRIER_S = 30


def test_the_three_reads_overlap(tmp_path):
    new = _run(tmp_path, None, CASES["everything-fails"], barrier=BARRIER_S)
    assert new["rc"] == 0
    assert new["timeouts"] is None, f"a read ran alone: {new['timeouts']}"
    assert len(new["calls"]) == 3


def test_the_sequential_version_does_not_overlap(tmp_path):
    """Positive control for the barrier: reads made one after another time out."""
    old = _run(tmp_path, SEQUENTIAL, CASES["everything-fails"], barrier=1)
    assert old["rc"] == 0
    assert old["timeouts"] == ["team-state", "coordination"]


def test_a_run_leaves_no_temp_dir(tmp_path):
    new = _run(tmp_path, None, CASES["everything-fails"], barrier=BARRIER_S, list_tmp=True)
    assert new["rc"] == 0
    assert new["tmp_during"], "the reads' dir was not under TMPDIR while they ran"
    assert new["tmp_after"] == []


def test_no_temp_dir_prints_a_line_and_reads_nothing(tmp_path):
    new = _run(tmp_path, None, CASES["everything-fails"], tmpdir=tmp_path / "missing")
    assert new["rc"] == 0
    assert b"Peers: not checked" in new["stdout"]
    assert new["calls"] == [] and new["capture"] is None
