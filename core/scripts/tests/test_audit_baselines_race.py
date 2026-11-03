"""test_audit_baselines_race.py — concurrency smoke test for .

Verifies that concurrent writers targeting DIFFERENT keys of
meta/audit-baselines.yaml (session-manifest-orphan-ratchet.py and
learning-routing-ratchet.py both write distinct keys) do not
sibling-stomp each other after the locked_modify_yaml refactor.

Before g-115-287, both ratchet scripts performed unlocked
read-modify-write: each loaded the file independently, mutated its own
key, and wrote the mutated copy back. Two concurrent runs would both
read the same baseline, each modify their own key, and the second
writer would clobber the first writer's foreign-key changes.

The test seeds an empty audit-baselines.yaml, spawns N=8 concurrent
subprocesses (4 each of orphan-ratchet and routing-ratchet), and
asserts that BOTH keys survive in the final file.

Hermetic by construction (g-115-13092): every write lands in a temp dir and
nothing here backs up, overwrites or restores a live path. It used to copy the
live baselines file to a race-test-backup sibling, overwrite the live file
with {}, race eight ratchets against it, and restore the copy in a finally
block. A finally block does not run when the process is killed (a
timeout, SIGKILL), so each killed run left the live file in the test's end
state (the empty seed plus the two ratchet keys) with its backup stranded
beside it: 28 orphans accumulated in the live meta dir between 2026-07-30 and
2026-10-06, and for some of the baselines they were the only surviving copy.
The racers now see only a temp world and a temp meta (racer_env pins
MIND_WORLD and MIND_META together, the pair the suite's conftest
sandboxes), and main() refuses to write if they would resolve anywhere else.
There is no backup step because there is nothing live to back up.

Same authoring pattern as test_infra_health_race.py (g-115-5741).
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

N_RACERS_PER_SCRIPT = 4
ORPHAN_PY = CORE_SCRIPTS / "session-manifest-orphan-ratchet.py"
ROUTING_PY = CORE_SCRIPTS / "learning-routing-ratchet.py"


def racer_env(world: Path, meta: Path) -> dict:
    """Environment for a subprocess that must see ONLY `world` and `meta` ().

    STORAGE_BACKEND is pinned here, never inherited: an inherited own-cloud
    value would make the subprocess a shared-store writer. MIND_META is the
    pin that matters most for this test, because the ratchets write
    META_DIR/audit-baselines.yaml and its .history beside it; MIND_WORLD is
    pinned with it so nothing the racers import can resolve the live world.
    The pytest conftest sets MIND_ALLOW_TMP_OWNCLOUD_PUT session-wide, which
    disarms the backend's tmp-path tripwire (the second fence if the pin ever
    fails to take), so it is dropped.
    """
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(meta)
    env["STORAGE_BACKEND"] = "local"
    env.setdefault("MIND_AGENT", "alpha")  # any valid agent: it only picks the session dir the orphan scan reads; keep the ambient one, "alpha" exists only in the dev fleet
    env.pop("MIND_ALLOW_TMP_OWNCLOUD_PUT", None)
    return env


def run_ratchet(world: Path, meta: Path, spec: tuple[str, str]) -> subprocess.CompletedProcess:
    """spec is (kind, label). kind ∈ {"orphan", "routing"}.

    Runs under racer_env(world, meta), so the subprocess resolves the test's
    audit-baselines.yaml and no other.
    """
    kind, label = spec
    script = ORPHAN_PY if kind == "orphan" else ROUTING_PY
    return subprocess.run(
        [sys.executable, str(script), "--json"],
        capture_output=True,
        text=True,
        env=racer_env(world, meta),
        timeout=120,
    )


def main() -> int:
    # The seed lives in a throwaway world and meta: nothing below reads, backs up,
    # overwrites or restores a live path ().
    with tempfile.TemporaryDirectory(prefix="audit-baselines-race-") as tmp:
        world = Path(tmp) / "world"
        world.mkdir()
        meta = Path(tmp) / "meta"
        meta.mkdir()
        baselines_path = meta / "audit-baselines.yaml"

        # Resolve the racers' world and meta the way they will, BEFORE any write.
        # If an environment ever lets something outrank MIND_WORLD or MIND_META,
        # the racers would write the live baselines while this test read the temp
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

        # Seed an empty baseline file so both racers see the same starting state.
        with open(baselines_path, "w", encoding="utf-8") as f:
            yaml.safe_dump({}, f)

        specs = []
        for i in range(N_RACERS_PER_SCRIPT):
            specs.append(("orphan", f"orphan-{i}"))
            specs.append(("routing", f"routing-{i}"))

        start = time.time()
        with ThreadPoolExecutor(max_workers=len(specs)) as ex:
            results = list(ex.map(lambda s: run_ratchet(world, meta, s), specs))
        elapsed = time.time() - start
        print(f"N={len(specs)} racers completed in {elapsed:.2f}s")

        # Print stderr from each — if any subprocess errored, surface it.
        for spec, r in zip(specs, results):
            err = (r.stderr or "").strip()
            if r.returncode != 0 or err:
                print(f"  {spec[1]}: rc={r.returncode} stderr={err!r}")

        failed = [(s, r) for s, r in zip(specs, results) if r.returncode != 0]
        if failed:
            print(f"TEST FAIL: {len(failed)} subprocess(es) errored:", file=sys.stderr)
            return 1

        with open(baselines_path, "r", encoding="utf-8") as f:
            final = yaml.safe_load(f) or {}

        missing = []
        if "session_manifest_orphans" not in final:
            missing.append("session_manifest_orphans")
        if "learning_routing_drift" not in final:
            missing.append("learning_routing_drift")

        if missing:
            print(f"TEST FAIL: {len(missing)}/2 sibling key(s) missing:", file=sys.stderr)
            for k in missing:
                print(f"  {k}", file=sys.stderr)
            print(f"  final keys: {list(final.keys())}", file=sys.stderr)
            return 1

        # Both keys present — race fix works. Each entry should also have a
        # populated history list (every racer adds an entry under its key).
        orphan_hist = (final.get("session_manifest_orphans") or {}).get("history") or []
        routing_hist = (final.get("learning_routing_drift") or {}).get("history") or []

        # Each script ran 4 times; the LAST writer's history wins for ITS key.
        # Without the lock, sibling-stomp meant the WHOLE file was overwritten,
        # erasing the OTHER key's history entirely. With the lock, each key's
        # history accumulates independently (4 entries per key).
        if len(orphan_hist) < 1 or len(routing_hist) < 1:
            print(
                f"TEST FAIL: history lists too short — orphan={len(orphan_hist)} "
                f"routing={len(routing_hist)} (expected ≥1 each)",
                file=sys.stderr,
            )
            return 1

        print(
            f"TEST PASS: both keys survived {N_RACERS_PER_SCRIPT * 2} concurrent "
            f"writers (orphan history={len(orphan_hist)}, "
            f"routing history={len(routing_hist)})"
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
