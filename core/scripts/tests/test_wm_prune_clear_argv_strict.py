""" — wm-prune.sh and wm-clear.sh must print usage on --help and REFUSE an unknown flag.

THE DEFECT. Both wrappers ended their arg loop in a catch-all: `*) shift;;` in
wm-prune.sh, `*) SLOT="$1"` in wm-clear.sh. So `wm-prune.sh --help`, typed to read
usage, ran a REAL prune of the live working memory (five recorded events between
2026-10-16 and 2026-11-05, three agents), and `wm-clear.sh --help` cleared a slot
literally named `--help`.

WHY A STUBBED RUNTIME INSTEAD OF AN ENTRY IN test_unknown_flag_refusal.py. That file
runs the REAL wrapper, and its bare-`--help` test would reach a real prune of the
live working memory if this fix were ever reverted. Here each script is copied
beside a stub `_runtime.sh` that records rt_call and does nothing, so a revert turns
these tests red without touching any state.

rc == 2 EXACTLY, not `!= 0`: see the header of _argv_strict.sh.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPTS = PROJECT_ROOT / "core" / "scripts"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

WRAPPERS = ["wm-prune.sh", "wm-clear.sh"]

# A runtime that records every rt_call and does nothing else.
_STUB_RUNTIME = """\
rt_call() { printf '%s\\n' "RT_CALL $*" >> "$STUB_CALLS"; printf '%s' '{"ok":true,"report":{"pruned_items":[]}}'; return 0; }
rt_python_launcher() { printf '%s' "$STUB_PY"; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
rt_url_encode() { printf '%s' "$1"; }
"""


@pytest.fixture
def stub_tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in WRAPPERS + ["_argv_strict.sh"]:
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(_STUB_RUNTIME, encoding="utf-8")
    return tmp_path


def _run(stub_tree, wrapper, argv):
    calls = stub_tree / "calls.log"
    calls.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["STUB_CALLS"] = calls.as_posix()
    env["STUB_PY"] = "py -3" if shutil.which("py") else "python3"
    r = subprocess.run(
        bash_cmd(stub_tree / "core" / "scripts" / wrapper, *argv),
        capture_output=True,
        text=True,
        input="",
        env=env,
        cwd=str(stub_tree),
        timeout=60,
    )
    recorded = [c.strip() for c in calls.read_text(encoding="utf-8").splitlines() if c.strip()]
    return r, recorded


@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_prints_usage_and_never_reaches_the_daemon(stub_tree, wrapper, flag):
    r, calls = _run(stub_tree, wrapper, [flag])
    assert r.returncode == 0, f"{wrapper} {flag} returned {r.returncode}\nstderr={r.stderr!r}"
    assert "Usage:" in r.stdout and "MUTATES" in r.stdout, r.stdout
    assert calls == [], f"{wrapper} {flag} reached the daemon: {calls}"


REFUSED = [
    ("wm-prune.sh", ["--dryrun"]),
    ("wm-prune.sh", ["--dry_run"]),
    ("wm-prune.sh", ["--frobnicate"]),
    ("wm-prune.sh", ["foo"]),
    ("wm-prune.sh", ["--dry-run", "--frobnicate"]),
    ("wm-clear.sh", ["--frobnicate"]),
    ("wm-clear.sh", ["--dry-run"]),
]


@pytest.mark.parametrize(
    "wrapper,argv", REFUSED, ids=[f"{w}-{'_'.join(a)}" for w, a in REFUSED]
)
def test_unknown_argument_is_refused_with_rc_2_and_reaches_nothing(stub_tree, wrapper, argv):
    r, calls = _run(stub_tree, wrapper, argv)
    assert r.returncode == 2, (
        f"{wrapper} {argv} returned {r.returncode}, expected 2.\n"
        f"stdout={r.stdout!r}\nstderr={r.stderr!r}"
    )
    assert calls == [], f"{wrapper} {argv} reached the daemon: {calls}"
    assert "Accepted flags:" in r.stderr, r.stderr


def test_prune_without_flags_still_prunes_once(stub_tree):
    r, calls = _run(stub_tree, "wm-prune.sh", [])
    assert r.returncode == 0, r.stderr
    assert calls == ["RT_CALL POST /v1/wm/prune --query"]


def test_prune_dry_run_still_sends_dry_run_once(stub_tree):
    r, calls = _run(stub_tree, "wm-prune.sh", ["--dry-run"])
    assert r.returncode == 0, r.stderr
    assert calls == ["RT_CALL POST /v1/wm/prune --query dry_run=1"]


def test_clear_with_a_slot_still_clears_that_slot(stub_tree):
    r, calls = _run(stub_tree, "wm-clear.sh", ["refusal_fixture_slot"])
    assert r.returncode == 0, r.stderr
    assert calls == ["RT_CALL POST /v1/wm/clear --query slot=refusal_fixture_slot"]


def test_clear_without_a_slot_still_exits_1(stub_tree):
    r, calls = _run(stub_tree, "wm-clear.sh", [])
    assert r.returncode == 1
    assert calls == []


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_argv_strict_is_sourced_before_runtime(wrapper):
    """If the order flips, a daemon failure masks the refusal."""
    text = (SCRIPTS / wrapper).read_text(encoding="utf-8")
    strict = text.index('source "$CORE_ROOT/scripts/_argv_strict.sh"')
    runtime = text.index('source "$CORE_ROOT/scripts/_runtime.sh"')
    assert strict < runtime


def test_wm_prune_keeps_no_catch_all_swallow_arm():
    lines = (SCRIPTS / "wm-prune.sh").read_text(encoding="utf-8").splitlines()
    assert [ln for ln in lines if ln.strip().startswith("*) shift")] == []


def test_wm_clear_refuses_dash_tokens_before_the_slot_arm():
    text = (SCRIPTS / "wm-clear.sh").read_text(encoding="utf-8")
    assert text.index("-*)") < text.index('*) SLOT="$1"')
