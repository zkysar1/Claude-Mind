"""test_infra_health_race.py — concurrency smoke test for .

Verifies that concurrent writers targeting DIFFERENT components of
world/infra-health.yaml all survive. Before locked_modify_yaml (g-248-19),
cmd_check / cmd_check_all / cmd_record did unlocked load_health → mutate →
save_health: two agents probing different components could both read the
same baseline and the second writer's component update would silently
clobber the first's. This test catches regressions of that pattern.

Uses `cmd_record` (no external probe, so no 30s subprocess timeouts) to
keep the test fast and deterministic. Locking path is identical to
`cmd_check` / `cmd_check_all` — they all route through the same
locked_modify_yaml in _fileops.py.

The test seeds a throwaway world under a temp dir with N test components
declared, runs N concurrent cmd_record subprocesses each recording success
against a different component, and asserts every test component shows
last_success set.

Hermetic by construction (g-115-5741): every write lands in a temp dir and
nothing here backs up, overwrites or restores a live path. It used to back up
the live world/infra-health.yaml, overwrite it with the seed, race, and
restore it, and that is not isolation. STORAGE_BACKEND picks the transport and
the lock domain, not the target: a run pinned to local still rewrites the live
file with plain file operations, outside the lock live own-cloud writers use,
and an unpinned run makes every racer an own-cloud writer whose write key
ignores MIND_WORLD. Seeded test-race-* rows were found in the shared store.
The racers now see only a temp world and a temp meta (racer_env pins
MIND_WORLD and MIND_META together, the pair the suite's conftest
sandboxes), and main() refuses to write if they would resolve anywhere else.
The meta pin is not decoration: every history save appends a telemetry line to
META_DIR/history-save-telemetry.jsonl, which MIND_WORLD does not move, and a
write-footprint audit of the world-only pin found 8 such lines per run landing
in the live meta.

Pass: all N components' updates survive.
Fail: any component missing a last_success (clobbered).

Same authoring pattern as test_team_state_race.py (g-240-52), which is hermetic
too as of g-115-13092, as is test_audit_baselines_race.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(2)

N_RACERS = 8
INFRA_PY = CORE_SCRIPTS / "infra-health.py"


def racer_env(world: Path, meta: Path) -> dict:
    """Environment for a subprocess that must see ONLY `world` and `meta` ().

    STORAGE_BACKEND is pinned here, never inherited: an inherited own-cloud
    value would make the subprocess a shared-store writer. MIND_META is pinned
    beside MIND_WORLD because the history layer appends a telemetry line per
    save to META_DIR, which MIND_WORLD does not move. The pytest conftest
    sets MIND_ALLOW_TMP_OWNCLOUD_PUT session-wide, which disarms the backend's
    tmp-path tripwire (the second fence if the pin ever fails to take), so it
    is dropped.
    """
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(meta)
    env["STORAGE_BACKEND"] = "local"
    env.pop("MIND_ALLOW_TMP_OWNCLOUD_PUT", None)
    return env


def run_record(world: Path, meta: Path, component: str) -> subprocess.CompletedProcess:
    """Invoke `infra-health.py record <component> success <summary>` for one racer.

    Runs under racer_env(world, meta), so the subprocess resolves the test's
    infra-health.yaml and meta and no others.
    """
    cmd = [
        sys.executable,
        str(INFRA_PY),
        "record",
        component,
        "success",
        f"race-test-{component}",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, env=racer_env(world, meta), timeout=30)


def main() -> int:
    # Seed minimal infra-health.yaml with N test components declared so
    # record_result doesn't need to auto-create each under concurrent pressure.
    # (auto-creation is also locked now, but we want to isolate the write-race
    # from the create-race.)
    components_to_seed = {
        f"test-race-{i}": {
            "last_success": None,
            "last_failure": None,
            "last_failure_reason": None,
            "consecutive_failures": 0,
            "session_last_checked": None,
        }
        for i in range(N_RACERS)
    }
    seeded = {"components": components_to_seed}

    # The seed lives in a throwaway world: nothing below reads, backs up,
    # overwrites or restores a live path ().
    with tempfile.TemporaryDirectory(prefix="infra-health-race-") as tmp:
        world = Path(tmp) / "world"
        world.mkdir()
        meta = Path(tmp) / "meta"
        meta.mkdir()
        health_path = world / "infra-health.yaml"

        # Resolve the racers' world and meta the way they will, BEFORE any write.
        # If an environment ever lets something outrank MIND_WORLD or MIND_META,
        # the racers would write the live store while this test read the temp
        # file (guard-7706).
        probe = subprocess.run(
            [sys.executable, "-c",
             "from _paths import WORLD_DIR, META_DIR; print(WORLD_DIR); print(META_DIR)"],
            capture_output=True, text=True, env=racer_env(world, meta), cwd=CORE_SCRIPTS,
            timeout=30)
        racers_world, racers_meta = ([""] * 2 + probe.stdout.strip().splitlines())[-2:]
        if (probe.returncode != 0 or Path(racers_world).resolve() != world.resolve()
                or Path(racers_meta).resolve() != meta.resolve()):
            print(f"TEST FAIL: racers would resolve their world to {racers_world!r} and "
                  f"their meta to {racers_meta!r}, not {str(world)!r} and {str(meta)!r}; "
                  f"nothing was written "
                  f"(probe rc={probe.returncode} stderr={probe.stderr.strip()[-120:]!r})",
                  file=sys.stderr)
            return 1

        with open(health_path, "w", encoding="utf-8") as f:
            yaml.dump(seeded, f, default_flow_style=False, allow_unicode=True,
                      sort_keys=False)

        # Spawn N racers concurrently. ThreadPoolExecutor + subprocess.run
        # gives real parallelism (each subprocess is a separate OS process,
        # each racing for the infra-health.yaml lock).
        components = [f"test-race-{i}" for i in range(N_RACERS)]
        start = time.time()
        with ThreadPoolExecutor(max_workers=N_RACERS) as ex:
            results = list(ex.map(lambda c: run_record(world, meta, c), components))
        elapsed = time.time() - start
        print(f"N={N_RACERS} racers completed in {elapsed:.2f}s")

        for c, r in zip(components, results):
            out = (r.stdout or "").strip()
            err = (r.stderr or "").strip()
            print(f"  {c}: rc={r.returncode} stdout={out!r} stderr={err[:80]!r}")

        failed = [(c, r) for c, r in zip(components, results) if r.returncode != 0]
        if failed:
            print(f"TEST FAIL: {len(failed)} subprocess(es) errored:", file=sys.stderr)
            for c, r in failed:
                print(f"  {c}: rc={r.returncode} stderr={r.stderr!r}", file=sys.stderr)
            return 1

        # Read final state and verify all components got their last_success bump.
        # Pre-locked_modify_yaml, the unlocked read-then-write would lose some of
        # these under concurrent pressure.
        with open(health_path, "r", encoding="utf-8") as f:
            final = yaml.safe_load(f) or {}
        final_components = final.get("components") or {}

        missing = []
        for c in components:
            entry = final_components.get(c) or {}
            last_success = entry.get("last_success")
            if not last_success:
                missing.append(c)
                continue

        if missing:
            print(f"TEST FAIL: {len(missing)}/{N_RACERS} component(s) missing last_success:", file=sys.stderr)
            for m in missing:
                print(f"  {m}: entry={final_components.get(m)}", file=sys.stderr)
            return 1

        print(f"TEST PASS: all {N_RACERS} racers' component updates survived")
        return 0


if __name__ == "__main__":
    sys.exit(main())
