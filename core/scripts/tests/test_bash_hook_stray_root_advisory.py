#!/usr/bin/env python3
"""Stray repo-root world|meta advisory (2026-08-28 charter incident).

A file created by a script body (py -3 patch.py building paths internally)
bypasses BOTH L1 write-time hooks by construction, so detection — not
prevention — is the closure: the Bash hook fires before every write-shaped
command and one isdir surfaces the stray within a call or two of creation.

Drives the hook end-to-end via subprocess + stdin payload with PROJECT_ROOT
and MIND_AGENT set (the production invocation shape — pattern (b) from the
hook-authoring-pitfalls node; and the payload is BUILT WITH json.dumps, never
hand-quoted through a shell: the incident's own diagnosis was delayed an hour
by probes whose backslashes a shell layer collapsed into invalid JSON that
the hook silently fail-open-approved).

Pins:
  * stray world/ present + conf pointing elsewhere  -> advisory (allow +
    4-channel message naming the stray and the configured root)
  * stray ABSENT                                    -> silent approve
  * conf pointing WORLD_PATH AT the repo-root dir   -> silent approve (a
    legitimate local layout is not a stray)
  * the advisory is allow, never deny               -> permissionDecision
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
BASH_HOOK = SCRIPTS / "bash-path-resolution-hook.py"

AGENT = "strayprobe"
# Write-shaped command so the hook's fast filter does not approve early. Its
# absolute target is an exempt sink: /dev, since the hooks refuse an agent's own
# /tmp writes (one temp home, 2026-11-09).
CMD = "echo x > /dev/null && cp a b"


def run_hook(project_root: str, command: str = CMD) -> dict | None:
    payload = json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command}}
    )
    env = dict(os.environ)
    env["PROJECT_ROOT"] = project_root
    env["MIND_AGENT"] = AGENT
    proc = subprocess.run(
        [sys.executable, str(BASH_HOOK)],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def can_make_symlink() -> tuple[bool, str]:
    """: a symlink needs a privilege on some Windows boxes
    (g-376-373 met WinError 1314), so the symlink tests skip, naming why,
    where one cannot be made."""
    probe = tempfile.mkdtemp(prefix="strayroot-symlink-probe-")
    try:
        target = Path(probe) / "target"
        target.mkdir()
        link = Path(probe) / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
            return True, ""
        except OSError as exc:
            return False, f"{type(exc).__name__}: {exc}"
    finally:
        import shutil

        shutil.rmtree(probe, ignore_errors=True)


def make_root(world_conf: str | None, with_stray_world: bool) -> str:
    root = tempfile.mkdtemp(prefix="strayroot-")
    agent_dir = Path(root) / "agents" / AGENT
    agent_dir.mkdir(parents=True)
    external = Path(root) / "external-world"
    external.mkdir()
    conf_world = world_conf if world_conf is not None else str(external)
    (agent_dir / "local-paths.conf").write_text(
        f"WORLD_PATH={conf_world}\nMETA_PATH={root}/external-meta\n",
        encoding="utf-8",
    )
    if with_stray_world:
        (Path(root) / "world" / "conventions").mkdir(parents=True)
    return root


class StrayRootAdvisory(unittest.TestCase):
    def test_stray_world_fires_the_advisory(self):
        root = make_root(world_conf=None, with_stray_world=True)
        res = run_hook(root)
        self.assertIsNotNone(res, "expected an advisory payload, got silence")
        hso = res.get("hookSpecificOutput", {})
        self.assertEqual(hso.get("permissionDecision"), "allow")
        reason = str(hso.get("permissionDecisionReason", ""))
        self.assertIn("stray-root-advisory", reason)
        self.assertIn("world", reason)
        # The 4-channel delivered shape () — all fields present.
        self.assertTrue(hso.get("additionalContext"))
        self.assertTrue(res.get("systemMessage"))

    def test_no_stray_stays_silent(self):
        root = make_root(world_conf=None, with_stray_world=False)
        self.assertIsNone(run_hook(root))

    def test_legitimate_repo_root_world_layout_is_not_a_stray(self):
        root = make_root(world_conf="PLACEHOLDER", with_stray_world=True)
        # Point WORLD_PATH at the repo-root world dir itself.
        conf = Path(root) / "agents" / AGENT / "local-paths.conf"
        conf.write_text(
            f"WORLD_PATH={root}/world\nMETA_PATH={root}/external-meta\n",
            encoding="utf-8",
        )
        self.assertIsNone(run_hook(root))

    def test_another_agents_world_is_no_stray(self):
        # Told to every further agent whose own folders are elsewhere: "remove" the memory of the first.
        root = make_root(world_conf=None, with_stray_world=True)
        other = Path(root) / "agents" / "ann"
        other.mkdir()
        for named in (f"{root}/world", "world"):
            (other / "local-paths.conf").write_text(f"WORLD_PATH={named}\nMETA_PATH={root}/meta\n", encoding="utf-8")
            self.assertIsNone(run_hook(root), named)
        (other / "local-paths.conf").write_text(f"WORLD_PATH={root}/gone\nMETA_PATH={root}/meta\n", encoding="utf-8")
        self.assertIsNotNone(run_hook(root), "a stray that no agent names is still one")

    def test_advisory_never_denies(self):
        root = make_root(world_conf=None, with_stray_world=True)
        res = run_hook(root)
        self.assertIsNotNone(res)
        self.assertNotEqual(
            res.get("hookSpecificOutput", {}).get("permissionDecision"), "deny"
        )

    def test_world_symlink_resolving_to_configured_root_is_silent(self):
        # : the vessel recipe links world -> knowledge with
        # WORLD_PATH = <root>/knowledge. The lexical compare read that link as
        # a stray; the realpath guard must keep it silent.
        ok, why = can_make_symlink()
        if not ok:
            self.skipTest(f"cannot create a symlink on this box: {why}")
        root = make_root(world_conf=None, with_stray_world=False)
        knowledge = Path(root) / "knowledge"
        knowledge.mkdir()
        os.symlink(knowledge, Path(root) / "world", target_is_directory=True)
        conf = Path(root) / "agents" / AGENT / "local-paths.conf"
        conf.write_text(
            f"WORLD_PATH={knowledge}\nMETA_PATH={root}/external-meta\n",
            encoding="utf-8",
        )
        self.assertIsNone(
            run_hook(root),
            "world/ symlink resolving to WORLD_PATH must not fire the advisory",
        )

    def test_meta_symlink_resolving_to_configured_root_is_silent(self):
        # Same guard for META_PATH (the remedy covers both labels).
        ok, why = can_make_symlink()
        if not ok:
            self.skipTest(f"cannot create a symlink on this box: {why}")
        root = make_root(world_conf=None, with_stray_world=False)
        meta_target = Path(root) / "meta-store"
        meta_target.mkdir()
        os.symlink(meta_target, Path(root) / "meta", target_is_directory=True)
        conf = Path(root) / "agents" / AGENT / "local-paths.conf"
        conf.write_text(
            f"WORLD_PATH={root}/external-world\nMETA_PATH={meta_target}\n",
            encoding="utf-8",
        )
        self.assertIsNone(
            run_hook(root),
            "meta/ symlink resolving to META_PATH must not fire the advisory",
        )

    def test_real_stray_still_fires_with_the_symlink_guard_present(self):
        # The other direction (): a REAL stray directory whose
        # realpath differs from the configured root must still fire — the
        # guard must not swallow genuine strays.
        ok, why = can_make_symlink()
        if not ok:
            self.skipTest(f"cannot create a symlink on this box: {why}")
        root = make_root(world_conf=None, with_stray_world=True)
        res = run_hook(root)
        self.assertIsNotNone(res, "a real stray must still fire the advisory")
        self.assertIn(
            "stray-root-advisory",
            str(res.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")),
        )

    def test_a_stray_does_not_switch_off_the_denies(self):
        # Until 2026-09-23 the advisory exited the hook before any deny ran, so
        # while a stray existed (a client-mind box, from 2026-09-04) no Bash write
        # was ever refused. The out-of-root write here must still be denied.
        root = make_root(world_conf=None, with_stray_world=True)
        res = run_hook(root, "echo y > /nonexistent-root-stray/f.txt")
        self.assertIsNotNone(res)
        self.assertEqual(
            res.get("hookSpecificOutput", {}).get("permissionDecision"), "deny"
        )


if __name__ == "__main__":
    unittest.main()
