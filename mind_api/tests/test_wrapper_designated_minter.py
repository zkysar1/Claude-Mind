"""reasoning-bank-add.sh / guardrails-add.sh through the designated-minter gate ().

The daemon-level suite (test_runtime_store_designated_minter.py) pins the gate. This
one drives the real shell wrappers against the in-process daemon: a non-minter box
exits non-zero with the route on stderr and writes nothing, --override-minter lands
the write and carries its justification (quotes, dollars and backslashes intact) into
the ledger, and a bare flag is a usage error rather than an override.

Mirrors test_wrapper_rbguard.py: each test calls the wrapper via subprocess with env
pointed at the test daemon (isolated tmp dirs, never the live world's stores).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MINTER_ENV = "MIND_API_DESIGNATED_MINTER"

WRAPPERS = [
    pytest.param("guardrails-add.sh", "guardrails.jsonl", id="guardrails"),
    pytest.param("reasoning-bank-add.sh", "reasoning-bank.jsonl", id="reasoning-bank"),
]


def _bash() -> str:
    return shutil.which("bash") or "bash"


def _read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _run_wrapper(project_root: Path, script_name: str, args: list,
                 *, stdin_data: str = ""):
    from mind_api.src import lifecycle

    script = REPO_ROOT / "core" / "scripts" / script_name
    # The fixture daemon publishes its port under lifecycle.runtime_dir, which honors an ambient RUNTIME_DIR (a
    # deployment-shaped run sets one). Pin the wrapper to that dir, and fail when the port file is not there
    # rather than reach this box's live daemon.
    rt_dir = lifecycle.runtime_dir(project_root)
    port_file = rt_dir / "daemon.port"
    assert port_file.is_file(), f"fixture port file missing: {port_file}"
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(rt_dir)
    env["RT_PORT_FILE"] = str(port_file)
    env["MIND_AGENT"] = "alpha"
    env["MIND_RUNTIME_DISABLE_SPAWN"] = "1"
    return subprocess.run(
        [_bash(), script.as_posix()] + args,
        capture_output=True, text=True, timeout=60,
        input=stdin_data, env=env,
    )


def _record_for(script_name: str, tag: str) -> dict:
    # Made-up vocabulary: the near-duplicate refusal must not be what stops a record.
    if script_name == "guardrails-add.sh":
        return {
            "rule": f"before the {tag} zorblax manifold is quindled always bleed "
                    f"the {tag} wumpus line and record the {tag} gauge reading",
            "category": "test-guard",
            "trigger_condition": f"before any {tag} quindle",
            "source": "g-115-14785-wrapper-test",
            "tags": ["minter-test"],
        }
    return {
        "title": f"The {tag} zorblax manifold needs its wumpus line bled first",
        "type": "success",
        "category": "test-cat",
        "content": f"A {tag} quindle run skipped the bleed and the gauge drifted.",
        "applies_to": "framework",
        "tags": ["minter-test"],
    }


@pytest.fixture
def as_box(monkeypatch):
    """Make the in-process daemon answer to a chosen MACHINE_ID and designated minter."""
    import _session_telemetry

    def _set(machine_id, minter):
        monkeypatch.setenv("MACHINE_ID", machine_id)
        monkeypatch.setattr(_session_telemetry, "_MACHINE_ID", None)
        if minter is None:
            monkeypatch.delenv(MINTER_ENV, raising=False)
        else:
            monkeypatch.setenv(MINTER_ENV, minter)
    return _set


@pytest.mark.parametrize("script,store_file", WRAPPERS)
def test_help_documents_the_override_flag(running_daemon, script, store_file):
    root, _ = running_daemon
    r = _run_wrapper(root, script, ["--help"])
    assert r.returncode == 0, r.stderr
    assert "--override-minter" in r.stderr


@pytest.mark.parametrize("args", [
    ["--override-minter"],
    ["--override-minter", ""],
    ["--override-minter", "   "],
], ids=["bare", "empty", "blank"])
@pytest.mark.parametrize("script,store_file", WRAPPERS)
def test_a_flag_without_a_justification_is_a_usage_error(
        running_daemon, as_box, script, store_file, args):
    root, _ = running_daemon
    path = root / "world" / store_file
    as_box("box-two", "box-one")
    before = path.read_bytes()

    r = _run_wrapper(root, script, args, stdin_data=json.dumps(_record_for(script, "alpha")))

    assert r.returncode == 2, f"expected a usage error, got rc={r.returncode}: {r.stderr}"
    assert "--override-minter" in r.stderr and "justification" in r.stderr
    assert r.stdout == ""
    assert path.read_bytes() == before


@pytest.mark.parametrize("script,store_file", WRAPPERS)
def test_a_non_minter_box_exits_nonzero_and_writes_nothing(
        running_daemon, as_box, script, store_file):
    root, _ = running_daemon
    path = root / "world" / store_file
    as_box("box-two", "box-one")
    before = path.read_bytes()
    count = len(_read_jsonl(path))

    r = _run_wrapper(root, script, [], stdin_data=json.dumps(_record_for(script, "beta")))

    assert r.returncode != 0, f"a refused write exited 0: {r.stdout!r} {r.stderr!r}"
    assert r.stdout.strip() == "", "a refused write printed a record on stdout"
    assert "designated_minter_only" in r.stderr
    assert "Encode goal" in r.stderr and "wm-append.sh" in r.stderr
    # the deny text does not teach its own bypass (guard-5502, rb-9686)
    assert "override" not in r.stderr.lower()
    assert path.read_bytes() == before
    assert len(_read_jsonl(path)) == count


@pytest.mark.parametrize("script,store_file", WRAPPERS)
def test_the_flag_lands_the_write_and_logs_its_justification_verbatim(
        running_daemon, as_box, script, store_file):
    root, _ = running_daemon
    path = root / "world" / store_file
    as_box("box-two", "box-one")
    # quoting hazards on purpose: double and single quotes, a dollar, a backslash, a backtick
    why = 'ran by hand: "quoted" word, $HOME, \'single\', back\\slash, `tick`'

    r = _run_wrapper(root, script, ["--override-minter", why],
                     stdin_data=json.dumps(_record_for(script, "gamma")))

    assert r.returncode == 0, f"override did not land: rc={r.returncode} {r.stderr}"
    echoed = json.loads(r.stdout)["id"]
    persisted = [rec for rec in _read_jsonl(path) if rec["id"] == echoed]
    assert len(persisted) == 1
    assert "override_minter" not in persisted[0]
    rows = _read_jsonl(root / "world" / "override-bypass-ledger.jsonl")
    assert len(rows) == 1
    assert rows[0]["gate"] == "designated-minter-gate"
    assert rows[0]["justification"] == why
    assert rows[0]["context"]["record_id"] == persisted[0]["id"]
