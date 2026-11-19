"""bash-agent-inject refuses a Bash call whose own leading export clauses name another session ().

Worker Bodies paste the prefix the hook injects (export PATH=...; ... export MIND_SID=<sid>;) at the head of their own
commands. An exact copy is served unchanged; a copy with a mistyped session id used to get the right prefix prepended
and then re-export the wrong id after it, which won: measured 2026-11-18, 19 such calls on one Body in 3 h, one of them
a claim that landed under a session that does not exist. The end-to-end rows (refused through the wrapper, no file
changed, the fast path handing over) live in test_bash_agent_inject_fast_path.py's corpus; this file pins the parser:
which clauses it reads, which values count, and what it leaves alone.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
_spec = importlib.util.spec_from_file_location("bash_agent_inject_pasted_sid", CORE_SCRIPTS / "bash-agent-inject.py")
hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook)

SID = "e1c6ddf7a0b1c2d3e4f5a6b7c8d9e0f1"            # the 32-hex shape of a worker Body's session id
TYPO = SID[:-1] + "2"                               # the measured shape: wrong in the last character only
UUID = "8913fdff-ddee-4554-b289-c3714f63c0de"       # the shape of an interactive session's id
WM = "/opt/ayoai-mind/agents/alpha/sessions/{}/working-memory.yaml"


def prefix(sid_in_sid=SID, sid_in_wm=SID):
    return (f'export PATH="/opt/ayoai-mind/core/scripts/.python-shim:$PATH"; export MIND_AGENT=alpha; '
            f'export BODY_WM_PATH="{WM.format(sid_in_wm)}"; export BODY_ROLE=worker; export MIND_SID={sid_in_sid};')


REFUSED = [
    ("the measured case: the whole prefix pasted, both ids mistyped", prefix(TYPO, TYPO) + " bash x.sh", SID, "BODY_WM_PATH", 32),
    ("only MIND_SID mistyped", prefix(TYPO, SID) + " bash x.sh", SID, "MIND_SID", 32),
    ("only the BODY_WM_PATH session mistyped", prefix(SID, TYPO) + " bash x.sh", SID, "BODY_WM_PATH", 32),
    ("a lone export of another session", f"export MIND_SID={TYPO}; bash x.sh", SID, "MIND_SID", 32),
    ("joined by && rather than ;", f"export MIND_SID={TYPO} && bash x.sh", SID, "MIND_SID", 32),
    ("a double-quoted value", f'export MIND_SID="{TYPO}"; bash x.sh', SID, "MIND_SID", 32),
    ("a single-quoted value", f"export MIND_SID='{TYPO}'; bash x.sh", SID, "MIND_SID", 32),
    ("an upper-cased copy is not the id", f"export MIND_SID={SID.upper()}; bash x.sh", SID, "MIND_SID", 1),
    ("a truncated copy is not the id", f"export MIND_SID={SID[:24]}; bash x.sh", SID, "MIND_SID", 25),
    ("an interactive session's uuid, mistyped", f"export MIND_SID={UUID[:-1]}f; ls", UUID, "MIND_SID", 36),
    ("leading whitespace and a newline between clauses", f"  export MIND_AGENT=alpha;\n export MIND_SID={TYPO}; ls", SID, "MIND_SID", 32),
]


@pytest.mark.parametrize("label,command,sid,name,at", REFUSED, ids=[r[0] for r in REFUSED])
def test_a_head_export_naming_another_session_is_refused(label, command, sid, name, at):
    reason = hook._pasted_sid_mismatch(command, sid)
    assert f"export {name}=" in reason and f"at character {at})" in reason and "g-353-13570" in reason, reason


LEFT_ALONE = [
    ("the exact prefix", prefix() + " bash x.sh", SID),
    ("the exact prefix of an interactive session", f"export MIND_AGENT=alpha; export MIND_SID={UUID}; ls", UUID),
    ("no export at all", "bash core/scripts/aspirations-claim.sh g-1-1 alpha", SID),
    ("a value read from a variable", 'export MIND_SID="$MIND_SID"; ls', SID),
    ("a value read from a braced variable", "export MIND_SID=${OTHER}; ls", SID),
    ("a BODY_WM_PATH built from a variable", 'export BODY_WM_PATH="$R/sessions/$S/working-memory.yaml"; ls', SID),
    ("an empty value", "export MIND_SID=; ls", SID),
    ("a value that is not session-shaped", "export MIND_SID=test-sid-1; ls", SID),
    ("another session named later in the command, not at its head", f"ls; export MIND_SID={TYPO}; ls", SID),
    ("another session named after cd, not at its head", f"cd /opt/ayoai-mind && export MIND_SID={TYPO}; ls", SID),
    ("another session inside a quoted argument", f"echo \"export MIND_SID={TYPO};\"", SID),
    ("a grep for the export", "grep -c 'export MIND_SID=' core/scripts/bash-agent-inject.py", SID),
    ("a per-statement assignment, not an export", f"MIND_SID={TYPO} bash x.sh", SID),
    ("an export with no separator after it", f"export MIND_SID={TYPO}", SID),
    ("other names at the head", "export MIND_GOAL_ID=g-353-13570; export BODY_ROLE=worker; ls", SID),
]


@pytest.mark.parametrize("label,command,sid", LEFT_ALONE, ids=[r[0] for r in LEFT_ALONE])
def test_what_is_not_a_pasted_wrong_session_is_left_alone(label, command, sid):
    assert hook._pasted_sid_mismatch(command, sid) == ""
