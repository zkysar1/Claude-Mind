#!/usr/bin/env python3
"""The consolidation-housekeeping digest's Step 8.9 releases through
body-claims-release.py, the release producer test_release_announce_pairing.py
binds to the claim check (producer C).

The loop it replaced keyed on the agent name, so on a box sharing that name with
a live worker Body it released the Body's claims too (g-306-194), and it posted
one untagged "Session ending" status that no claim check can pair with a claim.
"""

import importlib.util
import re
import shlex
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = CORE_SCRIPTS.parent.parent
DIGEST = REPO / "core" / "config" / "consolidation-housekeeping.md"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _step_89():
    text = DIGEST.read_text(encoding="utf-8")
    m = re.search(r"^## Step 8\.9:.*?(?=^## Step 9:)", text, re.S | re.M)
    assert m, "Step 8.9 not found in %s; update this test if it moved" % DIGEST
    return m.group(0)


def _call_args(step):
    lines = [ln for ln in step.splitlines() if "body-claims-release.py" in ln
             and ln.strip().startswith("Bash:")]
    assert len(lines) == 1, lines
    cmd = lines[0].split("Bash:", 1)[1].split("||")[0]
    toks = shlex.split(cmd)
    return toks[toks.index("core/scripts/body-claims-release.py") + 1:]


def test_step_releases_through_body_claims_release_with_this_sid():
    args = _call_args(_step_89())
    assert args[args.index("--sid") + 1] == "$MIND_SID"
    assert "--agent" in args
    assert "--dry-run" not in args and "--standing-only" not in args


def test_call_parses_against_the_script_argparse():
    spec = importlib.util.spec_from_file_location(
        "body_claims_release", CORE_SCRIPTS / "body-claims-release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}
    mod.release_all = lambda agent, sid, **kw: seen.update(agent=agent, sid=sid, **kw) or {
        "verdict": "nothing-held"}
    args = [a if not a.startswith("{") else "alpha" for a in _call_args(_step_89())]
    args = ["sid-1" if a == "$MIND_SID" else a for a in args]
    assert mod.main(args) == 0
    assert seen == {"agent": "alpha", "sid": "sid-1", "dry_run": False, "standing_only": False}


def test_old_agent_name_loop_and_unpairable_post_are_gone():
    code = "\n".join(re.findall(r"```(.*?)```", _step_89(), re.S))
    assert "aspirations-release.sh" not in code
    assert "--type status" not in code
    assert "--goal-field claimed_by " not in code
