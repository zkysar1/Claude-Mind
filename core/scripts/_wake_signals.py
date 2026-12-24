"""Wake-signal touch helpers — break partner agents out of long sleeps when
external state changes (board posts, claim releases, email arrivals).

Used by board.py, the daemon's board_write.py (a coordination post) and
aspirations_write.py (a claim release), and world/scripts/email-read.sh
(via `py -3 -c "from _wake_signals import ..."`). The receiver side is
`core/scripts/interruptible-sleep.sh` which polls `<agent>/session/<name>`
files and exits 2 (light-precheck branch) when any of the three wake signals
are present, then deletes the file (one-shot consume).

Contract: best-effort, NEVER raises. Wake-signal write failure must not
break the originating action (a board post must not fail because we
couldn't touch a partner's session directory). All filesystem errors are
caught and silently dropped — the cost of a missed wake is one extra
sleep cycle, not a workflow break.

Signal contract (must match interruptible-sleep.sh + session.py VALID_SIGNALS):
  board-activity         coordination-channel post detected
  email-received         inbox poll found new mail
  goal-claim-released    a held claim was released (the daemon's release)

NOT WRITTEN HERE, and listed precisely so the omission does not read as a gap:
  perception-received    an environment CHANGE envelope reached /observe on a
                         vessel (g-373-10). Its writer is
                         observation-received-hook.sh, which the vessel runtime
                         (Zak-Code) runs as its ObservationReceived hook, through
                         session-signal-set.sh rather than this helper: the hook
                         is a shell process on the runtime's schedule, and it
                         must report a failed write as its exit code where this
                         helper swallows one. The receiver side is shared:
                         interruptible-sleep.sh polls it like any other, BLOCKER
                         class.

Renaming or adding a signal is a SEVEN-site change, not the four this list used
to name (and not the three guard-374 names). Both undercounts were measured
2026-09-13 (zeta) against three existing signals as positive controls.
The authoritative enumeration lives in ONE place — the `SIGNAL SYNC SITES` block
in `core/scripts/interruptible-sleep.sh`, beside the *_FILE declarations. It is
deliberately NOT copied here: this docstring having its own stale list is how a
reader gets a confident four and misses the two cache modules, whose omission is
silent (the sleep still looks right and simply never wakes).
"""

import os as _os
from pathlib import Path as _Path

_SCRIPT_DIR = _Path(__file__).resolve().parent
# core/scripts/ → core/ → project root.
# Mirror the resolution used in capability-gate.py / blocker-create-gate.py
# so a future move of these helpers keeps the project-root invariant.
_CORE_ROOT = _SCRIPT_DIR.parent
_PROJECT_ROOT = _CORE_ROOT.parent

# Names of root-level directories that are NOT agents. Used to filter the
# project-root scan when team-state is unavailable. Keep narrow — anything
# missing here just produces a stat-failure (handled silently).
_NON_AGENT_DIRS = frozenset({
    "core", ".claude", ".git", ".github", ".history", ".vscode",
    "node_modules", "__pycache__",
})

_AGENTS_PARENT_DIR = "agents"  # Phase 2.5.C: sync with _paths.py AGENTS_PARENT_DIR
_AGENTS_ROOT = _PROJECT_ROOT / _AGENTS_PARENT_DIR if _AGENTS_PARENT_DIR else _PROJECT_ROOT


def _peer_agent_names(self_agent, agents_root=_AGENTS_ROOT):
    """Return list of non-self agent names, discovered via project-root scan.

    Only includes directories that look like agents: a session/ subdir AND a
    self.md. Filesystem scan is more conservative than reading team-state.yaml
    because a fresh agent that hasn't written team-state yet still has both
    (init-agent.sh creates self.md). session/ alone is not enough: tests that
    bind an off-roster agent against the real repo leave one behind (the
    agents/testagent fixture of g-115-4887 gets session/working-memory.yaml on
    every suite run), and every board post then woke it (g-115-9955).
    """
    peers = []
    try:
        for d in agents_root.iterdir():
            if not d.is_dir():
                continue
            if d.name.startswith(".") or d.name in _NON_AGENT_DIRS:
                continue
            if d.name == self_agent:
                continue
            if (d / "session").is_dir() and (d / "self.md").is_file():
                peers.append(d.name)
    except OSError:
        return []
    return peers


def touch_peer_signals(signal_name, agents_root=None, self_agent=None):
    """Touch <peer>/session/<signal_name> for every non-self peer agent.

    'self' = MIND_AGENT env var. When MIND_AGENT is unset, every discovered
    agent is treated as a peer — conservative default so a system process
    (e.g., scheduled poller) without an agent binding still fans the signal
    to all agents.

    A daemon endpoint passes `agents_root` and `self_agent` from its request's
    ctx.paths (agents_root, agent_name). This module's location and the
    daemon's environment name neither the tree the request is about nor the
    agent that made it (path-resolution.md, "Daemon endpoints"). Measured
    2026-10-07: a test daemon serving a tmp project root, in a process bound to
    one agent, touched every OTHER agent's signal in the real repo.

    Returns the count of files successfully touched (informational; callers
    typically ignore the return value).
    """
    if self_agent is None:
        self_agent = (_os.environ.get("MIND_AGENT") or "").strip()
    if agents_root is None:
        # The module root is fixed at import, so no env a test sets can redirect
        # it: under pytest it is the real repo (guard-1041). Measured 2026-10-07:
        # test_board_write_durability posts to coordination through board.py and
        # touched every real agent's board-activity. A caller-given root is the
        # caller's own tree and is honoured. A test that points _AGENTS_ROOT at
        # tmp sets WAKE_SIGNALS_ALLOW_PYTEST=1.
        if (_os.environ.get("PYTEST_CURRENT_TEST")
                and not _os.environ.get("WAKE_SIGNALS_ALLOW_PYTEST")):
            return 0
        agents_root = _AGENTS_ROOT
    peers = _peer_agent_names(self_agent, _Path(agents_root))
    n = 0
    for peer in peers:
        try:
            # MUST use the agents root, not _PROJECT_ROOT — peer dirs live under
            # _AGENTS_PARENT_DIR. Writing to _PROJECT_ROOT/<peer>/ silently
            # creates root cruft AND the receiver (interruptible-sleep.sh,
            # which reads from $AGENT_DIR via _paths.sh) never sees the signal.
            target = _Path(agents_root) / peer / "session" / signal_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
            n += 1
        except OSError:
            # Best-effort. A peer's session dir may be locked, mounted on a
            # network drive that's unavailable, or non-existent. Wake-signal
            # failure must NEVER break the originating action.
            continue
    return n


def touch_self_signal(signal_name):
    """Touch <self>/session/<signal_name>. Used for same-agent signals like
    email-received where the polling loop and the sleeping loop are the same
    agent (cross-thread / cross-process within the same binding).

    Best-effort. Returns True on success, False on any filesystem error.
    """
    self_agent = (_os.environ.get("MIND_AGENT") or "").strip()
    if not self_agent:
        return False
    try:
        # MUST use _AGENTS_ROOT — see touch_peer_signals() for rationale.
        target = _AGENTS_ROOT / self_agent / "session" / signal_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        return True
    except OSError:
        return False


def _cli(argv):
    """CLI entry — `py -3 _wake_signals.py <peer|self> <signal-name>`.

    Exposed so bash callers (e.g., world/scripts/email-read.sh) can write
    signals without re-implementing the discovery logic.
    """
    if len(argv) < 2:
        print("Usage: _wake_signals.py {peer|self} <signal-name>", file=__import__("sys").stderr)
        return 2
    mode, name = argv[0], argv[1]
    if mode == "peer":
        n = touch_peer_signals(name)
        print(n)
        return 0
    if mode == "self":
        ok = touch_self_signal(name)
        print("1" if ok else "0")
        return 0 if ok else 1
    print(f"unknown mode: {mode}", file=__import__("sys").stderr)
    return 2


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(_cli(_sys.argv[1:]))
