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
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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


def make_memory(world: Path) -> None:
    """A world is a memory by this file, which every setup makes."""
    (world / "knowledge" / "tree").mkdir(parents=True)
    (world / "knowledge" / "tree" / "_tree.yaml").write_text("", encoding="utf-8")


def make_root(world_conf: str | None, with_stray_world: bool, prefix: str = "strayroot-") -> str:
    root = tempfile.mkdtemp(prefix=prefix)
    agent_dir = Path(root) / "agents" / AGENT
    agent_dir.mkdir(parents=True)
    external = Path(root) / "external-world"
    make_memory(external)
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

    def test_a_stray_is_kept(self):
        # Nobody names the folder any more, and still it can hold all that an agent has learned.
        root = make_root(world_conf=None, with_stray_world=True)
        text = run_hook(root)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("put the stray directory away and keep it", text)
        self.assertNotRegex(text, r"\b(remove|delete|rm)\b")
        # The advice is a command that this hook lets through. With a full path outside the project it
        # refuses the same, and then names a folder that housekeeping empties.
        advice = re.search(r"^ +(mv world .+)$", text, re.M).group(1)
        for command, decision in ((advice, "allow"), ("mv world /elsewhere", "deny")):
            self.assertEqual(run_hook(root, command)["hookSpecificOutput"]["permissionDecision"], decision, command)

    def test_the_advice_is_one_command_also_with_a_space_in_the_projects_path(self):
        root = make_root(world_conf=None, with_stray_world=True, prefix="my projects-")
        text = run_hook(root)["hookSpecificOutput"]["permissionDecisionReason"]
        advice = shlex.split(re.search(r"^ +(mv world .+)$", text, re.M).group(1))
        self.assertEqual(advice, ["mv", "world", f"../{Path(root).name}-world-set-aside"])

    def test_beside_a_project_that_is_a_disk_of_its_own_nothing_is_put_away(self):
        # In a container that is /workspace, and what lies beside it is gone with the container.
        spec = importlib.util.spec_from_file_location("the_hook", BASH_HOOK)
        hook = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            spec.loader.exec_module(hook)
        self.assertIn("mv world ", hook._put_away(str(SCRIPTS), "world"))
        disks = lambda path, *_, **__: types.SimpleNamespace(st_dev=len(str(path)))
        with mock.patch.object(hook.os, "stat", disks):
            said = hook._put_away(str(SCRIPTS), "world")
        self.assertIn("Ask the user for a place that lasts", said)
        self.assertNotIn("mv world", said)

    def test_a_world_that_moved_with_its_project_stays_where_it_is(self):
        # The conf still names the place before the project's folder was moved: world/ is all that the agents know.
        # Also when another memory has begun at the configured place since. And while there is none, any file in it stays.
        for conf, here in (("/gone/with the old name/world", False), ("/gone/with the old name/world", True), (None, True), ("PLACEHOLDER", False)):
            root = make_root(world_conf=conf, with_stray_world=True)
            if conf == "PLACEHOLDER":  # a mount point without its drive
                (Path(root) / "drive").mkdir()
                (Path(root) / "agents" / AGENT / "local-paths.conf").write_text(f"WORLD_PATH={root}/drive\nMETA_PATH={root}/external-meta\n", encoding="utf-8")
            if here:
                make_memory(Path(root) / "world")
            text = run_hook(root)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("Leave it where it is, and run `bash core/scripts/validate-paths.sh`", text)
            self.assertNotRegex(text, r"\bmv\b")

    def test_a_world_with_the_configured_root_in_it_is_not_a_stray(self):
        root = make_root(world_conf="PLACEHOLDER", with_stray_world=True)
        conf = Path(root) / "agents" / AGENT / "local-paths.conf"
        conf.write_text(f"WORLD_PATH={root}/world/conventions\nMETA_PATH={root}/external-meta\n", encoding="utf-8")
        self.assertIsNone(run_hook(root))

    def test_the_world_that_mind_data_names_is_not_a_stray(self):
        # Once .mind-data/ is there it decides, and what the agents' conf names is not looked at (_paths.sh).
        root = make_root(world_conf=None, with_stray_world=True)
        (Path(root) / ".mind-data").mkdir()
        self.assertIn(os.path.join(".mind-data", "world"), run_hook(root)["hookSpecificOutput"]["permissionDecisionReason"])
        (Path(root) / ".mind-data" / ".env.local").write_text(f'WORLD_PATH="{root}/world"\nMETA_PATH="{root}/external-meta"\n', encoding="utf-8")
        self.assertIsNone(run_hook(root))

    def test_another_agents_world_is_no_stray(self):
        # Told to every further agent whose own folders are elsewhere: "remove" the memory of the first.
        root = make_root(world_conf=None, with_stray_world=True)
        (Path(root) / "meta").mkdir(exist_ok=True)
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
