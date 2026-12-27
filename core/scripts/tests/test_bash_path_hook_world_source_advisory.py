#!/usr/bin/env python3
""" — the world-source ADVISORY on a Bash rm/mv/git-mv.

Verified 2026-10-23: NOTHING told an agent that a Bash rm, mv or git mv of a
world tree file leaves the store copy behind — no hook or gate named
world-delete or world-move, and bash-path-resolution-hook parsed mv only for
cruft DESTINATIONS. This suite pins the advisory that now closes that gap.

It is an ADVISORY, never a deny (the goal says so: on a local world rm/mv is
fine), so the verdict shape is the same three-valued one the sibling suites
use — a deny is never collapsed into approve, and an advisory is never
collapsed into approve either.

The POSITIVE cases drive the hook end-to-end via subprocess + stdin (the
production invocation shape), and each asserts BOTH that an advisory fired AND
that its text names world-delete.sh and world-move.sh. The NEGATIVE cases are
the load-bearing half (guard-4166): a source NOT under WORLD_PATH must NOT
draw the advisory, and a write DESTINATION under WORLD_PATH that is NOT an
rm/mv source must NOT draw it either — the advisory keys on SOURCE, not on the
mere presence of a world path.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
sys.path.insert(0, str(SCRIPTS))
from _frontier_world import requires_world_path  # noqa: E402

BASH_HOOK = SCRIPTS / "bash-path-resolution-hook.py"
AGENT = os.environ.get("MIND_AGENT") or "zeta"

# The world root as configured on THIS box. Read from the agent's own
# local-paths.conf so the suite measures the real WORLD_PATH, not a guess.
def _world_root():
    conf = PROJECT_ROOT / "agents" / AGENT / "local-paths.conf"
    if not conf.is_file():
        return None
    for line in conf.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("WORLD_PATH="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def bash_verdict(cmd):
    """deny (structured DENY payload) | advisory | approve.

    The advisory rides allow: `advisory_result` writes its JSON to STDOUT
    (hook_helpers.advisory_result), so a stdout payload alone does not mean a
    deny. The discriminator is `permissionDecision`: "allow" = advisory,
    anything else = deny. A bare stdout check would collapse the advisory into
    the deny bucket (the same mistake the sibling suites' three-valued shape
    exists to avoid).
    """
    env = dict(os.environ)
    env["PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["MIND_AGENT"] = AGENT
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    p = subprocess.run(
        [sys.executable, str(BASH_HOOK)],
        input=json.dumps(payload), capture_output=True, text=True, env=env,
    )
    if p.stdout.strip():
        try:
            decision = json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]
        except Exception:
            decision = "deny"
        if decision == "allow":
            return "advisory", p.stdout
        return "deny", p.stdout
    return "approve", ""


@unittest.skipUnless(_world_root(),
                     f"agents/{AGENT}/local-paths.conf has no WORLD_PATH — "
                     f"the hook fails open with no world root, so every "
                     f"verdict would be approve for a reason unrelated to "
                     f"this change")
class TestWorldSourceAdvisory(unittest.TestCase):
    """The rm/mv/git-mv source under the world tree draws the advisory."""

    def _assert_advisory(self, cmd):
        verdict, text = bash_verdict(cmd)
        self.assertEqual(verdict, "advisory", f"expected advisory, got {verdict}: {cmd}")
        self.assertIn("world-delete.sh", text)
        self.assertIn("world-move.sh", text)

    def test_rm_of_a_world_file_is_advised(self):
        self._assert_advisory(f"rm {_world_root()}/knowledge/tree/x.md")

    def test_mv_of_a_world_file_is_advised(self):
        # Destination is an EXISTING in-root subdir so neither the scratchpad-
        # deny (/tmp, guard-750) nor the new-top-level deny (a bare agent-dir
        # path) pre-empts the advisory; the advisory is the only signal.
        self._assert_advisory(f"mv {_world_root()}/knowledge/tree/x.md {PROJECT_ROOT}/agents/{AGENT}/temp/y.md")

    def test_git_mv_of_a_world_file_is_advised(self):
        self._assert_advisory(f"git mv {_world_root()}/knowledge/tree/x.md {PROJECT_ROOT}/agents/{AGENT}/temp/y.md")

    def test_rm_with_flags_still_advised(self):
        self._assert_advisory(f"rm -f {_world_root()}/knowledge/tree/x.md")

    @requires_world_path("knowledge/tree", "with no tree the hook refuses a new top-level world entry")
    def test_mv_into_the_world_tree_is_advised_on_the_source(self):
        # SOURCE under the world, DESTINATION under the world too — both are
        # existing subtrees, so no deny lane fires and the advisory keys on the
        # source. This is the cleanest form of the source-keyed contract.
        self._assert_advisory(f"mv {_world_root()}/knowledge/tree/x.md {_world_root()}/knowledge/tree/y.md")


@unittest.skipUnless(_world_root(), "no world root without the conf")
class TestNegativeFloor(unittest.TestCase):
    """The half that keeps the advisory honest (guard-4166)."""

    def test_rm_outside_the_world_is_not_advised(self):
        verdict, _ = bash_verdict("rm /tmp/not-a-world-file.md")
        self.assertNotEqual(verdict, "advisory")

    def test_rm_of_a_non_world_agent_file_is_not_advised(self):
        verdict, _ = bash_verdict(f"rm {PROJECT_ROOT}/agents/{AGENT}/self.md")
        self.assertNotEqual(verdict, "advisory")

    def test_a_write_destination_under_world_is_not_an_advisory_source(self):
        # `cp` INTO the world tree is a write, not an rm/mv source; the
        # advisory must not fire on it.
        verdict, _ = bash_verdict(f"cp /tmp/a.md {_world_root()}/knowledge/tree/b.md")
        self.assertNotEqual(verdict, "advisory")

    def test_a_plain_cat_of_a_world_file_is_not_advised(self):
        verdict, _ = bash_verdict(f"cat {_world_root()}/knowledge/tree/x.md")
        self.assertNotEqual(verdict, "advisory")


if __name__ == "__main__":
    unittest.main()