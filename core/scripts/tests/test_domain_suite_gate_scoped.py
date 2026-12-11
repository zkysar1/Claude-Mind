"""Pins the SCOPED close run of core/scripts/domain-suite-gate.py ().

The whole world suite took 1,436 to 1,502 s and hit the gate's 1,500 s bound on 38 of 53 closes (2026-11-24..26), so
most closes that changed a world script waited 25 min for no verdict. A scoped close runs only the test files that name
a changed file (run-scoped-suite.py's rule) through the runner hook's DOMAIN_TESTS_ONLY. These tests pin what it runs,
that a new red still refuses, that the per-box baseline is never rewritten by a subset, and when it falls back to the
whole suite. It is the default since g-378-17242: the switch set to anything but 1 asks for the whole suite.
In-process: a fresh import of the gate with its telemetry captured, a tmp world, and a stub runner hook
that records the selection it was handed. No store, no daemon.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
GATE = CORE_SCRIPTS / "domain-suite-gate.py"

# Prints the runner's SCOPED line when handed a selection (unless told to behave like an older runner), records what it
# was handed, and fails the units named in HOOK_RED, in the runner's own `[i/N] FAIL <unit> (rc=1)` shape.
STUB_HOOK = """#!/usr/bin/env bash
printf '%s\\n' "${DOMAIN_TESTS_ONLY-UNSET}" >> "$HOOK_SEEN"
if [ -n "${DOMAIN_TESTS_ONLY:-}" ] && [ -z "${HOOK_IGNORES_SCOPE:-}" ]; then
  echo "domain-tests: SCOPED by DOMAIN_TESTS_ONLY to 1 python + 1 shell file(s)"
fi
if [ -n "${HOOK_RED:-}" ]; then
  for r in $HOOK_RED; do echo "[1/1] FAIL $r (rc=1)"; done
  exit 1
fi
echo "domain-tests: 1/1 unit(s) passed"
exit 0
"""


def _gate(monkeypatch, tmp_path):
    monkeypatch.setenv("DOMAIN_SUITE_LOG_DIR", str(tmp_path / "retained"))
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.delenv("DOMAIN_TESTS_ONLY", raising=False)
    for k in ("HOOK_RED", "HOOK_IGNORES_SCOPE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOOK_SEEN", str(tmp_path / "hook-seen.txt"))
    spec = importlib.util.spec_from_file_location("domain_suite_gate_scoped_under_test", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls: list[dict] = []
    mod._gate_log = lambda *a, **k: calls.append({"args": a, "kwargs": k})
    mod._telemetry = calls
    return mod


def _world(tmp_path: Path) -> Path:
    """foo.sh is named by test_foo.sh, bar.py is imported by test_bar.py, lonely.py is named by no test."""
    world = tmp_path / "world"
    scripts = world / "scripts"
    tests = scripts / "tests"
    tests.mkdir(parents=True)
    (scripts / "foo.sh").write_text("#!/usr/bin/env bash\necho foo\n", encoding="utf-8")
    (scripts / "bar.py").write_text("VALUE = 1\n", encoding="utf-8")
    (scripts / "lonely.py").write_text("VALUE = 2\n", encoding="utf-8")
    (tests / "test_foo.sh").write_text('#!/usr/bin/env bash\nbash "$(dirname "$0")/../foo.sh"\n', encoding="utf-8")
    (tests / "test_bar.py").write_text("import bar\n\ndef test_bar():\n    assert bar.VALUE == 1\n", encoding="utf-8")
    (tests / "test_other.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    (scripts / "run-domain-tests.sh").write_text(STUB_HOOK, encoding="utf-8")
    old = time.time() - 7 * 24 * 3600
    for p in scripts.rglob("*"):
        if p.is_file():
            os.utime(p, (old, old))
    return world


def _baseline(world: Path, failing: list[str]) -> bytes:
    doc = {"recorded_at": "2026-11-20T00:00:00", "agent": "t", "runner": "scripts/run-domain-tests.sh", "rc": 0,
           "failing": failing, "seconds": 1410}
    (world / "domain-suite-baseline.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return (world / "domain-suite-baseline.json").read_bytes()


def _change(world: Path, rel: str) -> None:
    p = world / "scripts" / rel
    p.write_text(p.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")


def _close(mod, world: Path, capsys, monkeypatch, scoped: str | None = "1", **kw):
    if scoped is None:
        monkeypatch.delenv(mod.SCOPE_SWITCH, raising=False)
    else:
        monkeypatch.setenv(mod.SCOPE_SWITCH, scoped)
    since = datetime.now() - timedelta(hours=1)
    rc = mod.evaluate("g-999-01", "world", since, None, 120, world, ledger=world / "no-edit-log.jsonl", **kw)
    out = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert len(out) == 1, out
    return rc, json.loads(out[0])


def _seen(tmp_path: Path) -> list[str]:
    p = tmp_path / "hook-seen.txt"
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def test_a_scoped_close_runs_only_the_tests_that_name_the_changed_file(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = _baseline(world, [])
    _change(world, "foo.sh")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert _seen(tmp_path) == ["test_foo.sh"]
    assert doc["reason"].startswith("scoped to 1 of 3 test files: ")
    extra = mod._telemetry[-1]["kwargs"]["extra"]
    assert extra["scoped_selected"] == 1 and extra["scoped_of"] == 3 and extra["scoped_unmapped"] == 0
    assert (world / "domain-suite-baseline.json").read_bytes() == before, "a scoped run must not rewrite the baseline"


def test_an_import_selects_the_test_and_a_changed_test_selects_itself(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _baseline(world, [])
    _change(world, "bar.py")
    _change(world, "tests/test_other.py")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert sorted(_seen(tmp_path)[0].split()) == ["test_bar.py", "test_other.py"]


def test_a_new_red_among_the_selected_tests_still_refuses_the_close(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = _baseline(world, [])
    _change(world, "foo.sh")
    monkeypatch.setenv("HOOK_RED", "tests/test_foo.sh")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 1 and doc["decision"] == "block"
    assert doc["reason"].startswith("scoped to 1 of 3 test files: ") and "NEW red" in doc["reason"]
    assert (world / "domain-suite-baseline.json").read_bytes() == before


def test_a_red_already_in_the_baseline_passes_and_the_baseline_is_not_rewritten(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = _baseline(world, ["tests/test_foo.sh", "tests/test_unrelated.sh"])
    _change(world, "foo.sh")
    monkeypatch.setenv("HOOK_RED", "tests/test_foo.sh")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert "pre-existing" in doc["reason"] and "baseline unchanged: a scoped run" in doc["reason"]
    # A whole run would ratchet test_unrelated.sh out of the baseline; a subset never saw it, so it must stay.
    assert (world / "domain-suite-baseline.json").read_bytes() == before


def _sweep(world: Path) -> None:
    """A lint that globs every script beside it, the shape of test_scripts_no_bare_bash_argv0.py: it names none."""
    p = world / "scripts" / "tests" / "test_sweep.py"
    p.write_text("from pathlib import Path\n\nSCRIPTS = Path(__file__).resolve().parent.parent\n\n\n"
                 "def test_sweep():\n    assert list(SCRIPTS.glob('*.py'))\n", encoding="utf-8")
    old = time.time() - 7 * 24 * 3600
    os.utime(p, (old, old))


def test_a_test_that_sweeps_every_script_runs_in_every_scoped_close(tmp_path, monkeypatch, capsys):
    """guard-7862: a lint over every script names none of them, so the naming rule alone never runs it. On 2026-11-26 a
    world script spawned a bare bash and the sweep that catches it was red in the whole suite, while a scoped close of
    that script ran only the test that named it."""
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _sweep(world)
    _baseline(world, [])
    _change(world, "foo.sh")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert sorted(_seen(tmp_path)[0].split()) == ["test_foo.sh", "test_sweep.py"]
    assert doc["reason"].startswith("scoped to 2 of 4 test files: ")
    _change(world, "lonely.py")  # named by no test: the sweep is the only check it gets
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass" and "test_sweep.py" in _seen(tmp_path)[-1].split()


def test_a_change_no_test_names_runs_nothing_and_says_so(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _baseline(world, [])
    _change(world, "lonely.py")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "noop"
    assert doc["reason"].startswith("scoped: no domain test names") and doc["unmapped"] == ["lonely.py"]
    assert _seen(tmp_path) == [], "nothing may run"


@pytest.mark.parametrize("rel", ["tests/conftest.py", "run-domain-tests.sh"])
def test_a_change_that_shapes_every_unit_runs_the_whole_suite(tmp_path, monkeypatch, capsys, rel):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    conftest = world / "scripts" / "tests" / "conftest.py"
    conftest.write_text("# fixtures\n", encoding="utf-8")
    old = time.time() - 7 * 24 * 3600
    os.utime(conftest, (old, old))  # unchanged unless this case changes it
    _baseline(world, [])
    _change(world, "foo.sh")
    _change(world, rel)
    if rel == "run-domain-tests.sh":  # keep the stub working after the change
        (world / "scripts" / rel).write_text(STUB_HOOK, encoding="utf-8")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert _seen(tmp_path) == ["UNSET"]
    assert not doc["reason"].startswith("scoped")


@pytest.mark.parametrize("switch", ["1", None])
def test_a_box_with_no_baseline_runs_the_whole_suite_and_seeds_it(tmp_path, monkeypatch, capsys, switch):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    rc, doc = _close(mod, world, capsys, monkeypatch, scoped=switch)
    assert rc == 0 and doc["decision"] == "pass"
    assert _seen(tmp_path) == ["UNSET"]
    assert (world / "domain-suite-baseline.json").is_file()


def test_a_runner_that_ignores_the_selection_is_judged_as_the_whole_run_it_was(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = _baseline(world, ["tests/test_unrelated.sh"])
    _change(world, "foo.sh")
    monkeypatch.setenv("HOOK_IGNORES_SCOPE", "1")
    rc, doc = _close(mod, world, capsys, monkeypatch)
    assert rc == 0 and doc["decision"] == "pass"
    assert _seen(tmp_path) == ["test_foo.sh"]  # handed the selection, but it did not say SCOPED
    assert not doc["reason"].startswith("scoped")
    assert "scoped_selected" not in (mod._telemetry[-1]["kwargs"]["extra"] or {})
    assert (world / "domain-suite-baseline.json").read_bytes() != before, "a whole run ratchets the baseline"


@pytest.mark.parametrize("switch", [None, "", "1"])
def test_scoped_is_the_default_when_the_switch_is_unset(tmp_path, monkeypatch, capsys, switch):
    """: every other test sets the switch, so the default production takes (unset) is pinned here."""
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = _baseline(world, [])
    _change(world, "foo.sh")
    if switch is None:
        monkeypatch.delenv(mod.SCOPE_SWITCH, raising=False)
    else:
        monkeypatch.setenv(mod.SCOPE_SWITCH, switch)
    since = datetime.now() - timedelta(hours=1)
    rc = mod.evaluate("g-999-01", "world", since, None, 120, world, ledger=world / "no-edit-log.jsonl")
    cap = capsys.readouterr()
    doc = json.loads([ln for ln in cap.out.splitlines() if ln.strip()][-1])
    assert rc == 0 and doc["decision"] == "pass"
    assert doc["reason"].startswith("scoped to 1 of 3 test files"), doc["reason"]
    assert _seen(tmp_path) == ["test_foo.sh"], "the default run is the scoped one"
    assert (world / "domain-suite-baseline.json").read_bytes() == before
    assert "no domain test names" not in cap.err, "every changed file is named by a test here"


@pytest.mark.parametrize("off", ["0", "false", "off"])
def test_the_switch_set_to_anything_but_1_runs_the_whole_suite_and_an_inherited_selection_never_narrows_it(
        tmp_path, monkeypatch, capsys, off):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _baseline(world, [])
    _change(world, "foo.sh")
    monkeypatch.setenv("DOMAIN_TESTS_ONLY", "test_other.py")  # leaked from the caller's environment
    rc, doc = _close(mod, world, capsys, monkeypatch, scoped=off)
    assert rc == 0 and doc["decision"] == "pass"
    assert _seen(tmp_path) == ["UNSET"]
    assert not doc["reason"].startswith("scoped")


def test_a_scoped_close_says_which_changed_files_no_test_names(tmp_path, monkeypatch, capsys):
    """A scoped close names the changed files no test covers, so its green cannot read as a whole-suite green."""
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _baseline(world, [])
    _change(world, "foo.sh")
    _change(world, "lonely.py")  # named by no test
    monkeypatch.delenv(mod.SCOPE_SWITCH, raising=False)
    since = datetime.now() - timedelta(hours=1)
    rc = mod.evaluate("g-999-01", "world", since, None, 120, world, ledger=world / "no-edit-log.jsonl")
    cap = capsys.readouterr()
    assert rc == 0
    assert "no domain test names 1 of them (lonely.py)" in cap.err, cap.err
    assert _seen(tmp_path) == ["test_foo.sh"]


def test_the_pre_suite_exit_runs_nothing_and_says_whether_the_suite_is_scoped(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _baseline(world, [])
    _change(world, "foo.sh")
    monkeypatch.setenv(mod.SCOPE_SWITCH, "1")
    since = datetime.now() - timedelta(hours=1)
    rc = mod.evaluate("g-999-01", "world", since, None, 120, world, ledger=world / "no-edit-log.jsonl",
                      pre_suite_exit=True)
    assert rc == mod.PRE_SUITE_EXIT
    assert "(scoped to 1 of 3 test files)" in capsys.readouterr().err
    assert _seen(tmp_path) == []
