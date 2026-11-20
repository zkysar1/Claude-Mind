"""test_check_upstream.py — Wave 2 downstream-listener coverage (daemon-safe).

Two layers, mirroring test_release.py:

  1. Pure-lib unit tests for the Wave-2 classification/chain functions in
     _release_lib.py (releases_above, classify_update chain-walk, upstream_role)
     + the classify-chain CLI (env-driven, parse-or-fail exit 2).
  2. Black-box subprocess tests of check-upstream.sh in SAFE modes only:
       - frontier short-circuit against a tmp frontier overlay (read-only, no network),
       - MIND_WORLD-redirected downstream overlays + a file:// feed (curl reads a
         local tmp RELEASES.json) exercising every exit code (0/2/4/5) and the
         config-error paths.
     Sections 1-7 NEVER --auto-apply (no snapshot tag, no IDLE gate), NEVER hit the
     network, and NEVER mutate the real repo. MIND_WORLD redirects only the
     overlay; CHECK_UPSTREAM_URL pins the feed to a local file:// URL.
  3. Section 8 runs --auto-apply --dry-run (the snapshot tag sits after the dry-run
     exit) from a RELOCATED project root, to pin the two questions the IDLE gate asks.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _release_lib as L  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

CHECK_SH = CORE_SCRIPTS / "check-upstream.sh"
LIB = CORE_SCRIPTS / "_release_lib.py"
INIT_PY = PROJECT_ROOT / "mind_api" / "src" / "__init__.py"
# Connection-refused on a closed port → deterministic, fast fail-closed.
DEAD_URL = "http://127.0.0.1:9/no-such-feed"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _local_version() -> str:
    for line in INIT_PY.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            return line.split('"')[1]
    raise AssertionError("no __version__ in real __init__.py")


def _below(version: str):
    """A strictly-lower semver than `version`, or None if none exists (0.0.0)."""
    maj, mn, pa = L.parse_version(version)
    if pa > 0:
        return f"{maj}.{mn}.{pa - 1}"
    if mn > 0:
        return f"{maj}.{mn - 1}.0"
    if maj > 0:
        return f"{maj - 1}.0.0"
    return None


def _feed(entries):
    """Serialize a RELEASES.json array (newest-first) to JSON text."""
    import json
    return json.dumps(entries, indent=2)


def _entry(version, prev, breaking=False, cross_world=False, recipe=None):
    return {
        "version": version, "previous_version": prev, "breaking": breaking,
        "cross_world": cross_world, "summary": "t",
        "upgrade_recipe": recipe, "rollback_recipe": None, "min_source": prev,
    }


def _write_overlay(world: Path, *, self_role=None, with_sources_url=None):
    (world / "config").mkdir(parents=True, exist_ok=True)
    lines = []
    if self_role is not None:
        lines.append(f"self_role: {self_role}")
    if with_sources_url is not None:
        lines += ["sources:", "  frontier:", f'    releases_url: "{with_sources_url}"']
    (world / "config" / "compatibility.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_check(*args, world=None, url=None, extra_env=None):
    env = os.environ.copy()
    if world is not None:
        env["MIND_WORLD"] = str(world)
    if url is not None:
        env["CHECK_UPSTREAM_URL"] = url
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [BASH, str(CHECK_SH), *args],
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT),
    )


def lib_classify(upstream_path: Path, local: str):
    env = os.environ.copy()
    env["UPSTREAM_RELEASES_PATH"] = str(upstream_path)
    env["LOCAL_VERSION"] = local
    return subprocess.run(
        [sys.executable, str(LIB), "classify-chain"],
        capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT),
    )


# ===========================================================================
# 1. Pure-lib: releases_above
# ===========================================================================
def test_releases_above_sorts_oldest_first():
    rel = [_entry("0.5.0", "0.4.0"), _entry("0.4.0", "0.3.0"), _entry("0.3.0", None)]
    above = L.releases_above(rel, "0.3.0")
    assert [e["version"] for e in above] == ["0.4.0", "0.5.0"]  # apply order


def test_releases_above_excludes_local_and_below():
    rel = [_entry("0.3.0", "0.2.0"), _entry("0.2.0", "0.1.0"), _entry("0.1.0", None)]
    assert [e["version"] for e in L.releases_above(rel, "0.2.0")] == ["0.3.0"]


def test_releases_above_raises_on_missing_version():
    with pytest.raises(ValueError):
        L.releases_above([{"breaking": False}], "0.1.0")


def test_releases_above_raises_on_bad_version():
    with pytest.raises(ValueError):
        L.releases_above([_entry("not-semver", None)], "0.1.0")


# ===========================================================================
# 2. Pure-lib: classify_update (chain-walk)
# ===========================================================================
def test_classify_no_updates():
    rel = [_entry("0.2.0", "0.1.0"), _entry("0.1.0", None)]
    c = L.classify_update(rel, "0.2.0")
    assert c["has_updates"] is False and c["count"] == 0 and c["latest"] is None


def test_classify_non_breaking():
    rel = [_entry("0.3.0", "0.2.0"), _entry("0.2.0", None)]
    c = L.classify_update(rel, "0.2.0")
    assert c["has_updates"] and c["breaking"] is False and c["latest"] == "0.3.0"


def test_classify_chain_walk_any_breaking_is_breaking():
    """A breaking release in the MIDDLE makes the WHOLE update breaking — no
    leapfrogging a breaking change even to a non-breaking latest."""
    rel = [
        _entry("0.5.0", "0.4.0", breaking=False),
        _entry("0.4.0", "0.3.0", breaking=True, recipe="core/config/upgrade-recipes/v0.4.0.sh"),
        _entry("0.3.0", None),
    ]
    c = L.classify_update(rel, "0.3.0")
    assert c["breaking"] is True and c["count"] == 2 and c["latest"] == "0.5.0"


def test_classify_upgrade_recipes_only_breaking_in_apply_order():
    rel = [
        _entry("0.6.0", "0.5.0", breaking=True, recipe="r6"),
        _entry("0.5.0", "0.4.0", breaking=False),
        _entry("0.4.0", "0.3.0", breaking=True, recipe="r4"),
        _entry("0.3.0", None),
    ]
    c = L.classify_update(rel, "0.3.0")
    # apply order is oldest-first: r4 (0.4.0) before r6 (0.6.0); 0.5.0 has no recipe.
    assert c["upgrade_recipes"] == ["r4", "r6"]


# ===========================================================================
# 3. Pure-lib: upstream_role
# ===========================================================================
CHAIN = ["frontier", "seed", "downstream"]


@pytest.mark.parametrize("self_role,expected", [
    ("frontier", None), ("seed", "frontier"), ("downstream", "seed"), ("bogus", None),
])
def test_upstream_role(self_role, expected):
    assert L.upstream_role(CHAIN, self_role) == expected


# ===========================================================================
# 4. classify-chain CLI (env-driven; parse-or-fail exit 2)
# ===========================================================================
def test_cli_classify_no_updates(tmp_path):
    f = tmp_path / "u.json"
    f.write_text(_feed([_entry("0.2.0", "0.1.0"), _entry("0.1.0", None)]), encoding="utf-8")
    r = lib_classify(f, "0.2.0")
    assert r.returncode == 0, r.stderr
    assert "HAS_UPDATES=0" in r.stdout and "UPSTREAM_NEWEST=0.2.0" in r.stdout


def test_cli_classify_non_breaking(tmp_path):
    f = tmp_path / "u.json"
    f.write_text(_feed([_entry("0.3.0", "0.2.0"), _entry("0.2.0", None)]), encoding="utf-8")
    r = lib_classify(f, "0.2.0")
    assert r.returncode == 0, r.stderr
    assert "HAS_UPDATES=1" in r.stdout and "BREAKING=0" in r.stdout
    assert "COUNT=1" in r.stdout and "LATEST=0.3.0" in r.stdout and "VERSIONS=0.3.0" in r.stdout


def test_cli_classify_breaking(tmp_path):
    f = tmp_path / "u.json"
    f.write_text(_feed([
        _entry("1.0.0", "0.2.0", breaking=True, recipe="core/config/upgrade-recipes/v1.0.0.sh"),
        _entry("0.2.0", None),
    ]), encoding="utf-8")
    r = lib_classify(f, "0.2.0")
    assert r.returncode == 0, r.stderr
    assert "BREAKING=1" in r.stdout
    assert "UPGRADE_RECIPES=core/config/upgrade-recipes/v1.0.0.sh" in r.stdout


def test_cli_classify_empty_feed_exit2(tmp_path):
    f = tmp_path / "u.json"
    f.write_text("[]", encoding="utf-8")
    r = lib_classify(f, "0.2.0")
    assert r.returncode == 2  # fail-closed: cannot classify => potential breaking


def test_cli_classify_malformed_feed_exit2(tmp_path):
    f = tmp_path / "u.json"
    f.write_text("[ {bad json", encoding="utf-8")
    r = lib_classify(f, "0.2.0")
    assert r.returncode == 2


def test_cli_classify_missing_file_exit2(tmp_path):
    r = lib_classify(tmp_path / "nope.json", "0.2.0")
    assert r.returncode == 2


# ===========================================================================
# 5. check-upstream.sh — frontier short-circuit + arg handling (tmp frontier overlay)
# ===========================================================================
def test_shell_frontier_short_circuit(tmp_path):
    """A self_role: frontier overlay — no upstream, exit 0, and NO network fetch is
    attempted (the short-circuit precedes the curl). The overlay is built here, not read
    from the deployment: its role is frontier in the dev repo and seed or downstream
    wherever the framework is planted, so asserting on the real one held only in dev."""
    _write_overlay(tmp_path, self_role="frontier")
    r = run_check(world=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "frontier" in (r.stdout + r.stderr).lower()


def test_shell_diagnose_frontier(tmp_path):
    _write_overlay(tmp_path, self_role="frontier")
    r = run_check("--diagnose", world=tmp_path)
    assert r.returncode == 0, r.stderr


def test_shell_unknown_arg_exit1():
    r = run_check("--bogus")
    assert r.returncode == 1


def test_shell_help_exit0():
    r = run_check("--help")
    assert r.returncode == 0


# ===========================================================================
# 6. check-upstream.sh — downstream exit-code mapping (MIND_WORLD + file:// feed)
# ===========================================================================
def _file_url(p: Path) -> str:
    # Path.as_uri() yields a curl-readable file:///C:/... (Windows) or file:///... (POSIX).
    return p.resolve().as_uri()


def test_shell_downstream_dead_url_exit2(tmp_path):
    """Fetch failure is FAIL-CLOSED (exit 2 — treat as potential breaking)."""
    _write_overlay(tmp_path, self_role="seed")
    r = run_check(world=tmp_path, url=DEAD_URL)
    assert r.returncode == 2
    assert "FAIL-CLOSED" in r.stderr


def test_shell_downstream_malformed_feed_exit2(tmp_path):
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"; feed.write_text("[ {bad", encoding="utf-8")
    r = run_check(world=tmp_path, url=_file_url(feed))
    assert r.returncode == 2
    # Pin the PARSE-failure path (the feed WAS fetched then failed to parse) —
    # so a silent curl/file:// fetch failure can't make this pass vacuously.
    assert "malformed" in r.stderr.lower()


def test_shell_downstream_up_to_date_exit0(tmp_path):
    local = _local_version()
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"
    feed.write_text(_feed([_entry(local, _below(local))]), encoding="utf-8")
    r = run_check(world=tmp_path, url=_file_url(feed))
    assert r.returncode == 0, r.stderr
    assert "up to date" in r.stdout


def test_shell_downstream_non_breaking_exit0(tmp_path):
    local = _local_version()
    newer = L.bump_version(local, "minor")
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"
    feed.write_text(_feed([_entry(newer, local), _entry(local, None)]), encoding="utf-8")
    r = run_check(world=tmp_path, url=_file_url(feed))
    assert r.returncode == 0, r.stderr
    assert "non-breaking" in r.stdout


def test_shell_downstream_breaking_exit4(tmp_path):
    local = _local_version()
    major = L.bump_version(local, "major")
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"
    feed.write_text(_feed([
        _entry(major, local, breaking=True, recipe="core/config/upgrade-recipes/v-x.sh"),
        _entry(local, None),
    ]), encoding="utf-8")
    r = run_check(world=tmp_path, url=_file_url(feed))
    assert r.returncode == 4
    assert "BREAKING" in r.stdout


def test_shell_invariant_violation_exit5(tmp_path):
    """CW2: local exceeds upstream latest => exit 5 (the downstream is somehow
    AHEAD of its upstream — a chain inversion that must be surfaced loudly)."""
    local = _local_version()
    below = _below(local)
    if below is None:
        pytest.skip("local version is 0.0.0 — no strictly-lower version to test with")
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"
    feed.write_text(_feed([_entry(below, None)]), encoding="utf-8")
    r = run_check(world=tmp_path, url=_file_url(feed))
    assert r.returncode == 5
    assert "INVARIANT VIOLATION" in r.stderr


def test_shell_downstream_diagnose_exit0(tmp_path):
    """--diagnose on a DOWNSTREAM role exercises the real diagnose-report path
    (check-upstream.sh lines ~122-128) — not the frontier short-circuit that
    test_shell_diagnose_frontier hits. Reports state, exits 0, mutates nothing."""
    local = _local_version()
    newer = L.bump_version(local, "minor")
    _write_overlay(tmp_path, self_role="seed")
    feed = tmp_path / "u.json"
    feed.write_text(_feed([_entry(newer, local), _entry(local, None)]), encoding="utf-8")
    r = run_check("--diagnose", world=tmp_path, url=_file_url(feed))
    assert r.returncode == 0, r.stderr
    assert "DIAGNOSE" in r.stdout          # the real diagnose handler ran
    assert local in r.stdout               # local version reported in the diagnostic


# ===========================================================================
# 7. check-upstream.sh — config-error paths (exit 1)
# ===========================================================================
def test_shell_no_self_role_exit1(tmp_path):
    _write_overlay(tmp_path)  # empty overlay — no self_role
    r = run_check(world=tmp_path, url=DEAD_URL)
    assert r.returncode == 1


def test_shell_bad_role_not_in_chain_exit1(tmp_path):
    _write_overlay(tmp_path, self_role="nonsense-role")
    r = run_check(world=tmp_path, url=DEAD_URL)
    assert r.returncode == 1


def test_shell_no_url_configured_exit1(tmp_path):
    """self_role=seed but neither CHECK_UPSTREAM_URL nor sources.frontier.releases_url
    is set => no upstream feed to check => config error exit 1."""
    _write_overlay(tmp_path, self_role="seed")  # no sources block
    r = run_check(world=tmp_path)  # no url override
    assert r.returncode == 1


# ===========================================================================
# 8. check-upstream.sh --auto-apply --dry-run: the BOX question ()
# ===========================================================================
# The IDLE gate reads agent-state, which is REDUCER-owned: a box whose only Body is a worker reads
# IDLE on every agent while that Body loops (guard-5821). So the gate ALSO asks box-busy.sh, over the
# tree the state loop reads, and proceeds only on a PRINTED NONE_SEEN with exit 1. Every case runs the
# REAL gate from a relocated project root (guard-2693: a gate that derives its root from its own
# location is tested by copying it, never by pointing the live one at a fake tree). The cases that
# run the REAL probe stage the carriers a Body leaves; the ones that need an instrument failing on
# demand replace the staged box-busy.sh with a stand-in. Each refusal case asserts its verdict word
# and not only exit 1, which is also a config error and a crash (rb-8913), and keeps the state loop
# PASSING so the refusal measured is this gate's and not an earlier one's (guard-4238).
STAGED_SCRIPTS = ("check-upstream.sh", "_paths.sh", "_python_launcher.sh", "_release_lib.py",
                  "box-busy.sh", "box_busy.py", "worker_stall.py")
STAGED_AGENT = "gate-agent"
STAGED_LOCAL = "1.2.3"
BODY_STATE = {"live": "active", "parked": "parked", "closed": "closed-pending-merge"}


def _stage_root(tmp_path: Path, *, agents: bool = True, state: str = "IDLE") -> Path:
    """A project root of its own: the gate, the probe and what they read, plus one agent whose
    agent-state reads `state` (the loop's input). No Body is staged here."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in STAGED_SCRIPTS:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (root / "core" / "config").mkdir()
    shutil.copy2(CORE_SCRIPTS.parent / "config" / "compatibility.yaml", root / "core" / "config" / "compatibility.yaml")
    (root / "mind_api" / "src").mkdir(parents=True)
    (root / "mind_api" / "src" / "__init__.py").write_text(f'__version__ = "{STAGED_LOCAL}"\n', encoding="utf-8")
    if agents:
        adir = root / "agents" / STAGED_AGENT
        (adir / "session").mkdir(parents=True)
        (adir / "local-paths.conf").write_text("", encoding="utf-8")  # marks a real agent dir
        (adir / "session" / "agent-state").write_text(state, encoding="utf-8")
    return root


def _stage_body(root: Path, sid: str, kind: str = "live", **fields) -> None:
    """Leave on the box what a Body leaves: a heartbeat carrier naming this host (kind live, parked
    or closed), or only the per-session tick file (kind tick). box_busy reads exactly these names."""
    base = root / "agents" / STAGED_AGENT
    if kind == "tick":
        tick = base / "sessions" / sid / "body-heartbeat"
        tick.parent.mkdir(parents=True, exist_ok=True)
        tick.write_text("", encoding="utf-8")
        return
    carrier = {"sid": sid, "agent": STAGED_AGENT, "host": socket.gethostname(), "body_state": BODY_STATE[kind],
               "ts": dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}
    carrier.update(fields)
    (base / "session" / f"body-heartbeat-{sid}.json").write_text(json.dumps(carrier), encoding="utf-8")


def _run_gate(root: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    """The relocated check-upstream.sh --auto-apply --dry-run against a feed with one non-breaking update."""
    world = tmp_path / "world"
    _write_overlay(world, self_role="seed")
    feed = tmp_path / "feed.json"
    newer = L.bump_version(STAGED_LOCAL, "minor")
    feed.write_text(_feed([_entry(newer, STAGED_LOCAL), _entry(STAGED_LOCAL, None)]), encoding="utf-8")
    meta = tmp_path / "meta"
    meta.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.pop("MIND_SID", None)
    env.update({"STORAGE_BACKEND": "local", "MIND_AGENT": STAGED_AGENT,
                "MIND_AGENT_DIR": str(root / "agents" / STAGED_AGENT),
                "MIND_WORLD": str(world), "MIND_META": str(meta),
                "CHECK_UPSTREAM_URL": _file_url(feed)})
    return subprocess.run([BASH, str(root / "core" / "scripts" / "check-upstream.sh"), "--auto-apply", "--dry-run"],
                          capture_output=True, text=True, env=env, cwd=str(root), timeout=120)


def _refused(r: subprocess.CompletedProcess, shown: str) -> None:
    """The refusal is the BOX gate's: its text, the verdict it read, and no dry-run exit reached."""
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "box-busy.sh did not report NONE_SEEN" in r.stderr, r.stderr
    assert shown in r.stderr, r.stderr
    assert "refusing auto-apply" in r.stderr
    assert "[dry-run]" not in r.stdout


def _proceeded(r: subprocess.CompletedProcess) -> None:
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "[dry-run] OK" in r.stdout


@pytest.mark.parametrize("body", ["live", "parked", "tick"])
def test_auto_apply_is_refused_while_a_Body_is_live_though_every_agent_state_reads_IDLE(tmp_path, body):
    root = _stage_root(tmp_path)  # the worker-only box: nothing writes RUNNING
    _stage_body(root, "cb47721d", body)
    _refused(_run_gate(root, tmp_path), "verdict 'BUSY'")


@pytest.mark.parametrize("how", ["no-agents-dir", "unparseable-ts", "corrupt-carrier"])
def test_auto_apply_is_refused_when_box_busy_cannot_rule_a_Body_out(tmp_path, how):
    # no-agents-dir: the state loop passes a missing tree vacuously; the probe reads it as UNKNOWN.
    root = _stage_root(tmp_path, agents=(how != "no-agents-dir"))
    if how == "unparseable-ts":
        _stage_body(root, "cb47721d", ts="not-a-timestamp")
    elif how == "corrupt-carrier":
        _stage_body(root, "cb47721d")
        (root / "agents" / STAGED_AGENT / "session" / "body-heartbeat-cb47721d.json").write_text("{not json", encoding="utf-8")
    _refused(_run_gate(root, tmp_path), "verdict 'UNKNOWN'")


def test_auto_apply_proceeds_on_a_checkout_with_no_Body_in_it(tmp_path):
    _proceeded(_run_gate(_stage_root(tmp_path), tmp_path))


def test_auto_apply_proceeds_when_box_busy_reads_NONE_SEEN_over_files_that_only_look_like_Bodies(tmp_path):
    """Control for the refusals above: a finished Body, a stale carrier and another box's carrier (a
    mirrored tree holds them) are not live here, so they refuse nothing."""
    root = _stage_root(tmp_path)
    _stage_body(root, "c-closed", "closed")
    _stage_body(root, "c-stale", ts=(dt.datetime.now() - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S"))
    _stage_body(root, "c-elsewhere", host="another-box")
    _proceeded(_run_gate(root, tmp_path))


def test_the_agent_state_refusal_still_fires_first_when_both_questions_would_refuse(tmp_path):
    root = _stage_root(tmp_path, state="RUNNING")
    _stage_body(root, "cb47721d")
    r = _run_gate(root, tmp_path)
    assert r.returncode == 1 and f"agent '{STAGED_AGENT}' is RUNNING" in r.stderr, r.stderr
    assert "box-busy" not in r.stderr


# An instrument that FAILED instead of answering must refuse, never read as NONE_SEEN. Measured
# 2026-11-19: box-busy.sh exits 1 with empty stdout when its `set -e` dies on a missing sibling, and 1
# is its own NONE_SEEN code, so the exit code alone is not a verdict; and a verdict word inside the
# probe's note text is not one either, so the verdict is read from the JSON key.
PROBE_ANSWERS = [
    ("none-seen", """echo '{"verdict": "NONE_SEEN"}'; exit 1""", None),
    ("busy", """echo '{"verdict": "BUSY"}'; exit 0""", "(exit 0, verdict 'BUSY')"),
    ("unknown", """echo '{"verdict": "UNKNOWN"}'; exit 2""", "(exit 2, verdict 'UNKNOWN')"),
    ("exit-1-and-no-verdict", "exit 1", "(exit 1, verdict 'none printed')"),
    ("exit-1-and-a-contradicting-verdict", """echo '{"verdict": "BUSY"}'; exit 1""", "(exit 1, verdict 'BUSY')"),
    ("exit-1-and-a-NONE_SEEN-word-in-a-note-only", """echo '{"verdict": "BUSY", "note": "NONE_SEEN is not idle"}'; exit 1""",
     "(exit 1, verdict 'BUSY')"),
    ("exit-0-and-no-verdict", "exit 0", "(exit 0, verdict 'none printed')"),
    ("a-NONE_SEEN-verdict-then-a-crash", """echo '{"verdict": "NONE_SEEN"}'; exit 3""", "(exit 3, verdict 'NONE_SEEN')"),
]


@pytest.mark.parametrize("name,body,refusal", PROBE_ANSWERS, ids=[a[0] for a in PROBE_ANSWERS])
def test_an_instrument_that_failed_instead_of_answering_refuses(tmp_path, name, body, refusal):
    root = _stage_root(tmp_path)
    (root / "core" / "scripts" / "box-busy.sh").write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    r = _run_gate(root, tmp_path)
    if refusal is None:  # the harness control: a stand-in that answers NONE_SEEN passes the gate
        _proceeded(r)
    else:
        _refused(r, refusal)


def test_a_probe_that_is_missing_refuses(tmp_path):
    root = _stage_root(tmp_path)
    (root / "core" / "scripts" / "box-busy.sh").unlink()
    _refused(_run_gate(root, tmp_path), "(exit 127, verdict 'none printed')")
