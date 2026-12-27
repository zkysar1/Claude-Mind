"""Skip a test that needs the frontier origin's own world, in a world that is not that origin ().

Some tests assert on records only the frontier origin's world holds: its completed goal ids, its
capability catalog, its fleet's agent dirs. Run in a downstream deployment they fail for a reason
that is not a defect in the code under test (the v2.12.95 adopt rolled back on 95 such reds).

The signal is the world's own declaration: config/compatibility.yaml `self_role`, the same field
promote-to-upstream.sh reads. `frontier` runs the test. A downstream or seed role skips it with the
reason in the report. An unreadable role RUNS it: a wrong skip deletes coverage everywhere, a wrong
run costs a red on one box, the same direction run-full-suite takes for fleet_layout.

NO world at all is a third case, not an unreadable one. A fresh clone, a promotion worktree and a CI
runner configure no world tier, so _paths resolves WORLD_DIR to None and _bare_checkout_tier points it
at an empty throwaway directory. The records these tests assert on cannot be there, so the test is
skipped and says so. A configured world whose role cannot be read still runs it.
"""
import functools
from pathlib import Path

import pytest


NO_WORLD = "no world is configured"


def read_role(world_dir):
    """self_role from <world_dir>/config/compatibility.yaml, or None when it cannot be read."""
    try:
        import yaml
        text = (Path(world_dir) / "config" / "compatibility.yaml").read_text(encoding="utf-8")
        role = (yaml.safe_load(text) or {}).get("self_role")
    except Exception:
        return None
    return role if isinstance(role, str) else None


@functools.lru_cache(maxsize=1)
def world_self_role():
    import _bare_checkout_tier
    import _paths
    if no_world_configured(_paths.WORLD_DIR, _bare_checkout_tier._ROOT):
        return NO_WORLD
    return read_role(_paths.WORLD_DIR)


def no_world_configured(world_dir, throwaway_root):
    """True when the resolver found no world: WORLD_DIR is None, or the throwaway tier stands in for it."""
    return world_dir is None or (throwaway_root is not None and Path(world_dir) == Path(throwaway_root) / "world")


def skip_reason(role):
    """None when the test should run, else the reason it is skipped."""
    if role in (None, "frontier"):
        return None
    if role == NO_WORLD:
        return "needs the frontier origin's own world data; no world is configured in this checkout"
    return "needs the frontier origin's own world data; this world's self_role is %r (g-358-244)" % role


def requires_configured_world(why):
    """A pytest mark for a test that reads THIS box's own world, whatever its role: skip only where none is configured."""
    return pytest.mark.skipif(world_self_role() == NO_WORLD, reason="%s: %s in this checkout" % (why, NO_WORLD))


def missing_path_reason(role, world_dir, rel):
    """None when a test reading `rel` of this world should run, else the reason it is skipped."""
    if role == NO_WORLD:
        return "%s in this checkout" % NO_WORLD
    if role in (None, "frontier") or (Path(world_dir) / rel).exists():
        return None
    return "this world has no %s and its self_role is %r, not the frontier's" % (rel, role)


def requires_world_path(rel, why):
    """A pytest mark for a test that reads one file or directory of this box's world (). Skip
    where no world is configured, and where a world other than the frontier's lacks the path. The
    frontier's own world runs it, and reds when the path is gone."""
    import _paths
    reason = missing_path_reason(world_self_role(), _paths.WORLD_DIR, rel)
    return pytest.mark.skipif(reason is not None, reason="%s: %s" % (why, reason) if reason else why)


def requires_frontier_world(why):
    """A pytest mark (module `pytestmark` or test decorator): skip unless this world is the frontier's."""
    reason = skip_reason(world_self_role())
    return pytest.mark.skipif(reason is not None, reason="%s: %s" % (why, reason) if reason else why)
