#!/usr/bin/env python3
"""session-telemetry -- the /start and /stop session-telemetry writes as one command.

WHY: /start and /stop each carried a copy of a 400-600 byte fire-and-forget
one-liner (four env vars, a launcher resolver, single-quoted python importing
_session_telemetry, and `>/dev/null 2>&1 || true`). That shape failed silently
on a whole box once: every copy had a bare `py -3`, which a POSIX box without
the py launcher cannot run, and the discarded stderr plus the forgiven exit hid
it, so sessions there opened and closed no record
(test_no_silent_bare_py3_in_skills.py). The fix was to copy a resolver into each
line. A command keeps the launcher in one place (the .sh wrapper) and prints
what happened, so the model sees a failed write instead of nothing.

This is a CLI over the pure library _session_telemetry.py. It calls no daemon
and has no rt_call, so it works with the daemon dead (the reason the library
itself has no CLI) and is outside the no-python-cli-fallback gate. Values reach
the library as arguments, never through python source (guard-165).

Usage:
  session-telemetry.sh open  --agent <a> --mode <m> [--sid S]
      the WP1 open record (status=active, started_by=claude-code).
  session-telemetry.sh close --agent <a> [--mode <m>] [--sid S] [--only-if-bound-to <b>]
      the /stop close (status=completed, ended_reason=user-stop, mode_at_end=<m>
      when given). --only-if-bound-to skips the close when this session's binding
      names another agent: `/stop <other>` typed from a session bound elsewhere
      would otherwise end a live session's record under the wrong name
      (g-378-18892). An unreadable binding closes as before.
  session-telemetry.sh crash --agent <a>
      the WP5 crash close (status=crashed, ended_reason=recovery-gate), keyed on
      agents/<a>/session/running-session-id. Run it BEFORE manifest-clear deletes
      that file; an empty or missing file writes nothing.

--sid defaults to $MIND_SID. Prints one line:
  telemetry: opened|closed|crashed|skipped (<why>)|not written (<why>)
Exit 0 on every runtime path (telemetry must never block the session
lifecycle); exit 2 on bad usage only.
"""
import argparse
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import _session_telemetry as telemetry  # noqa: E402
from _paths import AGENTS_PARENT_DIR, PROJECT_ROOT, SESSION_DIRNAME  # noqa: E402

STARTED_BY = "claude-code"


def _root(project_root):
    return Path(project_root) if project_root else Path(PROJECT_ROOT)


def _bound_agent(sid, project_root):
    """The agent this session's binding names, or None when it is unreadable."""
    try:
        import _session_binding
        b = _session_binding.resolve_binding(sid, _root(project_root))
        return b.agent if b is not None else None
    except Exception:
        return None


def _running_sid(agent, project_root):
    root = _root(project_root)
    base = root / AGENTS_PARENT_DIR if AGENTS_PARENT_DIR else root
    try:
        return (base / agent / SESSION_DIRNAME / "running-session-id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _parser():
    p = argparse.ArgumentParser(prog="session-telemetry.sh")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open")
    o.add_argument("--agent", required=True)
    o.add_argument("--mode", required=True)
    o.add_argument("--sid")
    c = sub.add_parser("close")
    c.add_argument("--agent", required=True)
    c.add_argument("--mode")
    c.add_argument("--sid")
    c.add_argument("--only-if-bound-to", dest="only_if_bound_to")
    k = sub.add_parser("crash")
    k.add_argument("--agent", required=True)
    return p


def run(argv, world_dir=None, project_root=None, bound_agent=_bound_agent):
    """Do one write and return the line to print. Never raises."""
    args = _parser().parse_args(argv)
    try:
        if not args.agent.strip():
            return "telemetry: not written (empty --agent)"
        if args.cmd == "crash":
            sid = _running_sid(args.agent, project_root)
            if not sid:
                return "telemetry: skipped (no running-session-id: nothing to close)"
            ok = telemetry.write_crash(sid=sid, agent=args.agent,
                                       world_dir=world_dir, project_root=project_root)
            return f"telemetry: crashed {sid}" if ok else "telemetry: not written (crash close failed)"
        sid = (args.sid if args.sid is not None else os.environ.get("MIND_SID", "")).strip()
        if not sid:
            return "telemetry: not written (no session id: pass --sid or set MIND_SID)"
        if args.cmd == "open":
            ok = telemetry.write_open(sid=sid, agent=args.agent, mode=args.mode,
                                      started_by=STARTED_BY, world_dir=world_dir)
            return ("telemetry: opened" if ok else
                    "telemetry: not written (a record for this session already exists, or the write failed)")
        if args.only_if_bound_to:
            bound = bound_agent(sid, project_root)
            if bound and bound != args.only_if_bound_to:
                return f"telemetry: skipped (this session is bound to {bound}, not {args.only_if_bound_to})"
        ok = telemetry.write_close(sid=sid, agent=args.agent, status="completed",
                                   ended_reason="user-stop", mode_at_end=(args.mode or None),
                                   world_dir=world_dir, project_root=project_root)
        return "telemetry: closed" if ok else "telemetry: not written (close failed)"
    except Exception as exc:  # the library is total; this guards our own code
        return f"telemetry: not written ({type(exc).__name__})"


def main(argv=None):
    print(run(sys.argv[1:] if argv is None else argv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
