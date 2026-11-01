"""Core default `inbound-drain` slot + the engine's destination fence ().

WHY THESE EXIST. The feature shipped as a world-only slot, and `world/` is
excluded from the seed and is not in git — so the environment hosts the drain
exists to serve were the exact population that could never carry it (measured 0
of 45 live workspaces). Moving the engine into core fixes reachability; these
tests pin the two properties that move must not break:

  1. ORDER. A world that fills the hook still wins. If that inverts, the default
     silently replaces every domain override and nothing fails.
  2. THE FENCE. The slot guard is SOURCE-side (which spool is read) and cannot
     constrain where the engine FILES, because filing goes through the local
     runtime, which takes no destination argument. A box with the two env vars
     set passes the slot guard and would file another member's instructions into
     its own queue — silently, because a low-numbered aspiration id resolves
     almost everywhere. Every fence test therefore has a NEGATIVE control: a
     fence that always refuses would pass the refusal tests alone and would have
     disabled the feature.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE / filename)
    assert spec and spec.loader, f"cannot load {filename}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


engine = _load("inbound_drain_under_test", "inbound_drain.py")
runner = _load("inbound_drain_run_under_test", "inbound-drain-run.py")


class SlotResolutionOrder(unittest.TestCase):
    """The override must outrank the default, and absence must stay distinguishable."""

    def setUp(self):
        self._orig = runner._world_path

    def tearDown(self):
        runner._world_path = self._orig

    def _world_with_slot(self, tmp: Path) -> Path:
        d = tmp / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        (d / "inbound-drain.sh").write_text("#!/usr/bin/env bash\necho '{}'\n", encoding="utf-8")
        return tmp

    def test_world_slot_wins_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            w = self._world_with_slot(Path(td))
            runner._world_path = lambda: w
            slot, source = runner._resolve_slot(None)
            self.assertEqual(source, "world")
            self.assertEqual(slot, w / "scripts" / "inbound-drain.sh")

    def test_falls_back_to_core_default_when_world_slot_absent(self):
        with tempfile.TemporaryDirectory() as td:
            runner._world_path = lambda: Path(td)      # exists, but fills no slot
            slot, source = runner._resolve_slot(None)
            self.assertEqual(source, "core-default")
            self.assertEqual(slot, runner.DEFAULT_SLOT)
            self.assertTrue(slot.is_file(), "the core default must ship with core")

    def test_falls_back_when_world_path_unresolvable(self):
        """An unresolvable world is the seeded-host case — it must NOT disable the drain."""
        runner._world_path = lambda: None
        _, source = runner._resolve_slot(None)
        self.assertEqual(source, "core-default")

    def test_no_slot_only_when_the_core_default_is_also_gone(self):
        """NEGATIVE CONTROL for the two above: no-slot must still be reachable, or
        'falls back' is indistinguishable from 'never returns no-slot'."""
        runner._world_path = lambda: None
        orig = runner.DEFAULT_SLOT
        try:
            runner.DEFAULT_SLOT = orig.parent / "does-not-exist-inbound-drain-default.sh"
            slot, source = runner._resolve_slot(None)
            self.assertIsNone(slot)
            self.assertEqual(source, "none")
            res = runner.run()
            self.assertEqual(res["status"], "no-slot")
            self.assertIn("missing from this install", res["note"])
        finally:
            runner.DEFAULT_SLOT = orig

    def test_explicit_override_outranks_both(self):
        with tempfile.TemporaryDirectory() as td:
            w = self._world_with_slot(Path(td))
            runner._world_path = lambda: w
            explicit = Path(td) / "explicit.sh"
            slot, source = runner._resolve_slot(explicit)
            self.assertEqual(source, "override")
            self.assertEqual(slot, explicit)


class DestinationFence(unittest.TestCase):
    """The engine's own guard against a misconfigured box stealing instructions."""

    def setUp(self):
        self._orig = engine._own_world_root

    def tearDown(self):
        engine._own_world_root = self._orig

    def test_refuses_when_own_world_is_outside_the_spool_root(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            engine._own_world_root = lambda: Path(a).resolve()
            reason = engine._destination_fence(Path(b))
            self.assertIsNotNone(reason)
            self.assertIn("not under the spool root", reason)

    def test_allows_when_own_world_is_inside_the_spool_root(self):
        """NEGATIVE CONTROL. Without this the fence could be an unconditional
        refusal and every test above would still pass."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            own = root / "envkey" / "workspace" / "world"
            own.mkdir(parents=True)
            engine._own_world_root = lambda: own
            self.assertIsNone(engine._destination_fence(root))

    def test_fails_closed_when_own_world_is_unresolvable(self):
        with tempfile.TemporaryDirectory() as td:
            engine._own_world_root = lambda: None
            reason = engine._destination_fence(Path(td))
            self.assertIsNotNone(reason)
            self.assertIn("cannot resolve", reason)

    def test_directive_is_FAILED_not_REJECTED_when_the_fence_refuses(self):
        """Disposition matters: REJECTED is terminal and would CONSUME a member's
        instruction over what is only a local misconfiguration."""
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            engine._own_world_root = lambda: Path(a).resolve()
            disp, detail = engine._apply_directive(
                {"kind": "directive", "text": "please do the thing"},
                "world", "asp-001", spool_root=Path(b))
            self.assertEqual(disp, engine.FAILED)
            self.assertIn("destination fence", detail)

    def test_knowledge_edit_is_FAILED_and_never_applied_when_the_fence_refuses(self):
        """An edit lands in THIS box's world, as a directive lands in its queue, so a
        misconfigured box must not apply another environment's edits either."""
        loaded = []
        orig_loader = engine._load_knowledge_applier
        engine._load_knowledge_applier = lambda: loaded.append(1)
        try:
            with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
                engine._own_world_root = lambda: Path(a).resolve()
                disp, detail = engine._apply_knowledge(
                    {"kind": "knowledge", "handle": "0123456789abcdef", "op": "edit",
                     "text": "Widgets are green.", "base": "ab" * 32},
                    spool_root=Path(b))
        finally:
            engine._load_knowledge_applier = orig_loader
        self.assertEqual(disp, engine.FAILED)
        self.assertIn("destination fence", detail)
        self.assertEqual(loaded, [], "the applier must not even be loaded")


class VerbVocabularyIsDerived(unittest.TestCase):
    def test_known_verbs_come_from_the_registry_not_a_restatement(self):
        from planned_verbs import PLANNED_VERBS
        self.assertEqual(engine.KNOWN_VERBS, tuple(sorted(PLANNED_VERBS)))
        self.assertTrue(engine.KNOWN_VERBS, "registry read must be non-empty here")

    def test_known_knowledge_ops_come_from_the_registry_not_a_restatement(self):
        from knowledge_edits import KNOWLEDGE_OPS
        self.assertEqual(engine.KNOWN_KNOWLEDGE_OPS, tuple(KNOWLEDGE_OPS))
        self.assertTrue(engine.KNOWN_KNOWLEDGE_OPS, "registry read must be non-empty here")
        self.assertTrue(set(engine.RETENTION_OPS) <= set(engine.KNOWN_KNOWLEDGE_OPS),
                        "a retention op the registry does not know would never be handed its directory")


class CoreDefaultSlotDeclines(unittest.TestCase):
    """`not_a_vessel`, never a zero count — absence is not zero."""

    def _run(self, env):
        e = dict(os.environ)
        e.pop("INBOUND_ENVIRONMENT_KEY", None)
        e.pop("INBOUND_SPOOL_ROOT", None)
        e.update(env)
        return subprocess.run(
            [BASH, (CORE / "inbound-drain-default.sh").as_posix(), "--json"],
            capture_output=True, text=True, env=e, timeout=60)

    def test_declines_without_an_environment_key(self):
        p = self._run({})
        self.assertEqual(p.returncode, 0, p.stderr)
        payload = json.loads(p.stdout)
        self.assertTrue(payload["not_a_vessel"])
        self.assertIn("INBOUND_ENVIRONMENT_KEY", payload["reason"])

    def test_declines_with_a_key_but_no_spool_root(self):
        p = self._run({"INBOUND_ENVIRONMENT_KEY": "env-a"})
        payload = json.loads(p.stdout)
        self.assertTrue(payload["not_a_vessel"])
        self.assertIn("INBOUND_SPOOL_ROOT", payload["reason"])

    def test_declines_when_this_environment_has_no_spool_dir(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._run({"INBOUND_ENVIRONMENT_KEY": "env-a", "INBOUND_SPOOL_ROOT": td})
            payload = json.loads(p.stdout)
            self.assertTrue(payload["not_a_vessel"])
            self.assertIn("no spool dir", payload["reason"])

    # ── Which directory a key drains () ───────────────────────────
    # `<owner>+<instance>` names ONE instance's own spool. The left half is the owner, which has
    # no spool, so the old left-half derivation sent every instance to a directory that did not
    # exist. Each case below puts a record in the dirs a wrong derivation would read, so a drain
    # of the wrong one shows in the records it lists, not only in the dir name it reports.

    def _spool(self, td, *dirs):
        root = Path(td) / "spool"
        for d in dirs:
            (root / d / "inbound").mkdir(parents=True)
            (root / d / "inbound" / f"20261031T000000-{d}.json").write_text(
                json.dumps({"kind": "directive", "environmentKey": d, "text": f"record for {d}",
                            "queued_at": "2026-10-31T00:00:00Z", "source": "test"}),
                encoding="utf-8")
        return root

    def _drain(self, td, key, root):
        # INBOUND_DIRECTIVE_ASP_ID short-circuits the aspiration resolver, so no case can
        # mint into a real queue; the drain stays a dry run (no --apply), so no record moves.
        return self._run({"INBOUND_ENVIRONMENT_KEY": key, "INBOUND_SPOOL_ROOT": root.as_posix(),
                          "INBOUND_DIRECTIVE_ASP_ID": "asp-test",
                          "INBOUND_ENV_LOCAL": (Path(td) / ".env.local").as_posix()})

    def test_a_plus_key_drains_its_own_dir_and_no_other(self):
        """The owner's dir and a sibling instance's dir both hold a record; neither is read."""
        with tempfile.TemporaryDirectory() as td:
            root = self._spool(td, "acct-a", "acct-a+char7", "acct-a+char8")
            p = self._drain(td, "acct-a+char7", root)
            self.assertEqual(p.returncode, 0, p.stderr)
            envs = json.loads(p.stdout)["environments"]
            self.assertEqual([e["environment"] for e in envs], ["acct-a+char7"])
            self.assertEqual([r["file"] for r in envs[0]["records"]],
                             ["20261031T000000-acct-a+char7.json"])

    def test_a_plus_key_never_falls_back_to_its_left_half(self):
        """NEGATIVE CONTROL for the case above. The owner's dir exists and the instance has
        none: the old derivation reached the engine through the owner's dir. Now the drain
        declines, names the key it looked for, and the owner's record is not read."""
        with tempfile.TemporaryDirectory() as td:
            root = self._spool(td, "acct-a")
            payload = json.loads(self._drain(td, "acct-a+char7", root).stdout)
            self.assertTrue(payload.get("not_a_vessel"), payload)
            self.assertIn("no spool dir", payload["reason"])
            self.assertIn("acct-a+char7", payload["reason"])

    def test_a_key_without_a_plus_drains_that_dir_as_before(self):
        """The legacy per-environment shape is unchanged, and does not sweep the instance dirs
        that share its prefix."""
        with tempfile.TemporaryDirectory() as td:
            root = self._spool(td, "env-a", "env-b", "env-a+char7")
            p = self._drain(td, "env-a", root)
            self.assertEqual(p.returncode, 0, p.stderr)
            envs = json.loads(p.stdout)["environments"]
            self.assertEqual([e["environment"] for e in envs], ["env-a"])
            self.assertEqual([r["file"] for r in envs[0]["records"]],
                             ["20261031T000000-env-a.json"])

    def test_a_key_that_starts_with_a_plus_is_malformed(self):
        """An empty owner names nothing; it must not become the dir `+char7`."""
        with tempfile.TemporaryDirectory() as td:
            root = self._spool(td, "+char7")
            payload = json.loads(self._drain(td, "+char7", root).stdout)
            self.assertTrue(payload.get("not_a_vessel"), payload)
            self.assertIn("malformed", payload["reason"])


if __name__ == "__main__":
    unittest.main()
