#!/usr/bin/env python3
"""Shared root resolution for the two L1 path-resolution hooks ().

`path-resolution-hook.py` (PreToolUse[Write|Edit|MultiEdit]) and
`bash-path-resolution-hook.py` (PreToolUse[Bash]) both need the same four
primitives — path normalization, containment, new-top-level detection, and
`local-paths.conf` parsing — plus the same notion of "which roots is this
agent allowed to write to". Before this module each hook carried its own copy;
the bash-side docstrings said "Same algorithm as path-resolution-hook.py"
verbatim, which is a drift warning written down rather than fixed. Verified
2026-07-26 (g-115-3338): all four copies were semantically identical, so the
consolidation is behavior-preserving.

Both importers are fail-open at the wrapper level (`python3 ... 2>/dev/null;
exit 0`), so an ImportError here degrades to "approve", never to a wedged
tool call.
"""

import os
import re

# --- Write-exempt sinks (measured carve-out, ) --------------------
#
# An absolute WRITE target outside every configured root is the refusal set
# for the Bash surface. These prefixes are excluded from it, because a write
# there is not a governed-filesystem write at all:
#
#   /dev   — device / pseudo-file sinks (`> /dev/null`, `/dev/stderr`,
#            `/dev/fd/N`). Nothing is created; nothing persists.
#   /proc  — procfs control writes. Same reasoning.
#
# /tmp and /var/tmp WERE on this list until 2026-11-09. One temp home (user
# directive that day): an agent's own file in system temp is invisible to every
# other agent and to the framework's cleanup, and a Git Bash /tmp path does not
# resolve the same way twice (guard-750). Its reason for being exempt, keeping
# runner logs off the fleet-synced tree (), is met by the one home,
# agents/<agent>/temp/scratch/<SID>/, which never syncs. So an agent's literal
# write there is now refused with that redirect (SYSTEM_TEMP_PREFIXES below);
# temp files a tool makes for itself (pytest, mktemp inside a script,
# run-full-suite's own log dir) never pass through a hook and are unaffected.
# The scratchpad carve-out below () predates this and still runs
# first, so a scratchpad write keeps its own, more specific refusal.
#
# MEASURED, not assumed. Over 11,559 real Bash tool calls drawn from two
# independent sessions, the per-call false-positive rate of the refusal is:
#
#   allowlist                     FP rate
#   ---------------------------   --------
#   (none)                        26.343%
#   /tmp + /var/tmp only           25.859%   <- still unusable
#   + /dev                          0.000%
#   + /dev + /proc                  0.000%
#
# The ordering matters and is counter-intuitive: the goal's pre-mortem
# predicted the session scratchpad and temp tree would be the largest
# false-positive source. They are not — carving them out alone moves the rate
# by half a percentage point. `/dev` carries essentially the entire mass,
# because nearly every wrapper invocation in the loop ends in some form of
# `> /dev/null`. An allowlist built from the pre-mortem alone would have been
# measured at ~26% and the whole approach abandoned as unworkable.
WRITE_EXEMPT_PREFIXES = ("/dev", "/proc")
#: The system temp tree; see is_system_temp. Refused, not exempt, since 2026-11-09.
SYSTEM_TEMP_PREFIXES = ("/tmp", "/var/tmp")

# --- Harness-scratchpad carve-out () -------------------------------
# ONE predicate, shared by BOTH L1 hooks. path-resolution-hook.py (Write/Edit/
# MultiEdit) carried these prefixes inline and bash-path-resolution-hook.py had
# no scratchpad check at all, so the two tool surfaces answered "is this the
# scratchpad?" differently — the exact drift consolidating norm_path/is_under
# here was meant to end ().
#
# THE CARVE-OUT IS NEARLY FREE, and this file's own measurement says so. The
# WRITE_EXEMPT table above shows /tmp + /var/tmp account for 0.484pp of the
# false-positive rate while /dev carries essentially all of it, so denying a
# narrow subtree of /tmp costs a small fraction of that half-point. (The rest of
# the temp tree stayed exempt until 2026-11-09; the same half-point is why
# refusing it too was affordable.)
#
# Keep these prefixes narrow even now that system temp is refused too (see
# is_system_temp): the scratchpad's refusal names a different reason, and an
# unbound session gets only this one, because system temp is refused only where
# an agent's one home exists to redirect to.
HARNESS_SCRATCHPAD_PREFIXES = (
    "/tmp/claude/",
    "/tmp/claude-",
    "/var/tmp/claude/",
    "/var/tmp/claude-",
)
#: Windows form, matched as a substring because the drive prefix varies.
HARNESS_SCRATCHPAD_SUBSTR = "/appdata/local/temp/claude/"


def is_harness_scratchpad(target):
    """True if `target` (a norm_path'd, lowercased path) is in the scratchpad.

    Accepts either raw or normalized input — it normalizes defensively, because
    the two call sites reach it from different places (one has already
    absolutized a tool file_path, the other holds a token lifted out of command
    text). Fail-safe direction on bad input is False: a hook that cannot parse a
    path must approve, never deny (both hooks' fail-open contract).

    The tempfile-derived prefix keeps this truthful on a box with a nonstandard
    TMPDIR, where BOTH literal shapes AND the settings-layer deny globs miss.
    """
    if not target:
        return False
    try:
        sp = norm_path(target).lower()
    except Exception:  # pragma: no cover - norm_path is total, belt and braces
        return False
    if not sp:
        return False
    if HARNESS_SCRATCHPAD_SUBSTR in sp:
        return True
    if any(sp.startswith(p) for p in HARNESS_SCRATCHPAD_PREFIXES):
        return True
    try:
        import tempfile
        # os.path.join, not pathlib: this module imports ONLY `os`. The first
        # draft used Path(...) here and the NameError was swallowed by this very
        # except, leaving the branch silently dead while all 11 literal-prefix
        # cases still passed — a fail-open catch hiding a defect inside the
        # fallback it was protecting. Verified live after the fix (TMPDIR set to
        # a real directory), not just re-read.
        td = norm_path(os.path.join(tempfile.gettempdir(), "claude")).lower()
    except Exception:
        td = ""
    # `td + "/"` matches the unsuffixed dir; `td + "-"` the numeric-suffixed
    # form the harness actually creates (/tmp/claude-0/...). Requiring the
    # separator is what stops this matching a sibling like /tmp/claudex.
    return bool(td) and (sp.startswith(td + "/") or sp.startswith(td + "-"))


def scratchpad_deny_reason(surface, path, home=None):
    """The refusal text for a scratchpad write, shared by both L1 hooks.

    The routing advice must be IDENTICAL whichever door the agent came through
    (Write/Edit vs a Bash redirect) — an agent that learns the sanctioned homes
    from one refusal should not meet different wording at the other. `surface`
    names the door only, so the diagnosis stays specific while the remedy stays
    the same. `home` is this session's one scratch home when the caller could
    resolve it (scratch_home_for).
    """
    return (
        f"Path-resolution hook (L1) blocked {surface} to:\n"
        f"  {path}\n"
        f"This is the Claude Code harness scratchpad — a per-session dir "
        f"invisible to every other agent and to the framework's citation, "
        f"drain, receipt, and encoding machinery. This project does not "
        f"use it (see .claude/rules/no-scratchpad.md), the same way it "
        f"does not use platform auto-memory.\n"
        f"Route instead:\n"
        f"  - session scratch -> {home or 'agents/<agent>/temp/scratch/<SID>/'}\n"
        f"  - working files / evidence with a lifecycle -> agents/<agent>/temp/\n"
        f"  - knowledge worth keeping -> the tree / reasoning bank, not a temp file"
    )


# --- One temp home (user directive 2026-11-09) --------------------------------
# Session scratch has ONE home, agents/<agent>/temp/scratch/<SID>/: machine-local
# (owncloud_sync never syncs it) and swept by housekeeping-tick lane S, which
# archives an entry a durable store cites before deleting it. Both L1 hooks
# refuse the homes it replaced, and an agent's own write into system temp, with
# the path to use instead, so the agent retries once and never has to think
# about where scratch goes. SSOT: core/config/conventions/temp-store.md.

# <agent>/sessions/<SID>/scratch and <agent>/session/scratch, relative or
# absolute. Group 2 is the agent dir, group 3 the SID of the plural form.
_RETIRED_SCRATCH_RE = re.compile(
    r"(^|/)(agents/[^/]+)/(?:sessions/([^/]+)/scratch|session/scratch)(/|$)",
    re.IGNORECASE)


def scratch_home(agent, sid):
    """The one session-scratch home, relative to PROJECT_ROOT."""
    return f"agents/{agent or '<agent>'}/temp/scratch/{sid or '<SID>'}/"


def scratch_home_for(sid, project_root=None, env=None):
    """scratch_home for this session, for a refusal message: the agent from
    $MIND_AGENT, else from the session's binding. Placeholders where unknown.
    `env` stands in for os.environ for a caller that is not the hook process.
    Called only on a deny path, so the binding read costs nothing on approval.
    Never raises."""
    env = os.environ if env is None else env
    agent = env.get("MIND_AGENT", "")
    if not agent and sid:
        try:
            from pathlib import Path
            from _resolve_agent_from_sid import resolve
            root = project_root or env.get("PROJECT_ROOT", "")
            agent = resolve(sid, Path(root)) if root else ""
        except Exception:
            agent = ""
    return scratch_home(agent, sid)


def retired_scratch_redirect(target, sid=None):
    """For a write into a retired session-scratch home, the same file rebased into
    the one home; None for any other path. sessions/<X>/scratch/<rest> keeps its
    own <X>; session/scratch/<rest> takes this session's `sid`."""
    t = norm_path(target or "")
    m = _RETIRED_SCRATCH_RE.search(t)
    if not m:
        return None
    own = m.group(3) or sid or "<SID>"
    rest = t[m.end() - len(m.group(4)):]
    return f"{t[:m.start(2)]}{m.group(2)}/temp/scratch/{own}{rest or '/'}"


def is_system_temp(target):
    """True if `target` is in the system temp tree: /tmp, /var/tmp, or this OS's
    temp dir (on Windows, what Git Bash's /tmp maps to). Fail-safe False."""
    t = norm_path(target or "").lower()
    if not t:
        return False
    roots = list(SYSTEM_TEMP_PREFIXES)
    try:
        import tempfile
        roots.append(norm_path(tempfile.gettempdir()).lower())
    except Exception:
        pass
    return any(r and (t == r or t.startswith(r + "/")) for r in roots)


def one_home_deny_reason(surface, path, home, kind):
    """The refusal text for a write the one-temp-home rule moves, shared by both
    L1 hooks. `kind` is "retired" (an old session-scratch home) or "system-temp".
    `home` is the exact path to write to instead."""
    why = {
        "retired": "This is a retired session-scratch home.",
        "system-temp": ("An agent's own file in system temp is invisible to every "
                        "other agent and to the framework's cleanup, and a Bash /tmp "
                        "path does not resolve the same way twice (guard-750)."),
    }.get(kind, "")
    return (
        f"Path-resolution hook (L1) blocked {surface} to:\n"
        f"  {path}\n"
        f"{why} Session scratch has ONE home (user directive 2026-11-09):\n"
        f"  {home}\n"
        f"Write there instead (in Bash, `mkdir -p` its directory first). It is "
        f"machine-local and never synced, so a "
        f"long-running job can log there (guard-5206); housekeeping-tick sweeps "
        f"what sits untouched for 7 days, archiving anything a durable store cites "
        f"first. Temp files a tool makes for itself (pytest, mktemp inside a "
        f"script) are unaffected. See core/config/conventions/temp-store.md."
    )


def norm_path(p):
    """Normalize a path for comparison: forward slashes, lowercased Windows
    drive letter, collapsed duplicate separators, no trailing slash.

    Canonical copy — previously duplicated verbatim in both hooks.
    """
    if not p:
        return ""
    try:
        p = p.replace("\\", "/")
        if len(p) >= 3 and p[0] == "/" and p[2] == "/" and p[1].isalpha():
            p = p[1].lower() + ":" + p[2:]
        if p.startswith("//") and len(p) >= 5 and p[3] == ":":
            p = p[2:].lower()[0] + p[3:]
        if len(p) >= 2 and p[1] == ":":
            p = p[0].lower() + p[1:]
        while "//" in p:
            p = p.replace("//", "/")
        if len(p) > 1 and p.endswith("/"):
            p = p[:-1]
        return p
    except Exception:
        return ""


def is_under(child, root):
    """True if `child` is at or below `root` (both already norm_path'd)."""
    if not child or not root:
        return False
    if child == root:
        return True
    return child.startswith(root + "/")


def is_new_toplevel(target, root):
    """True if `target`'s first path segment under `root` does not yet exist.

    This is the cruft-prevention primitive: `WORLD/handoffs/foo.txt` yields
    `handoffs`, `WORLD/scratch.md` yields `scratch.md`.
    """
    if not is_under(target, root) or target == root:
        return False
    rel = target[len(root) + 1:]
    if not rel:
        return False
    first_segment = rel.split("/", 1)[0]
    if not first_segment:
        return False
    return not os.path.exists(root + "/" + first_segment)


def read_paths_conf(conf_path):
    """Parse WORLD_PATH / META_PATH / AGENT_WRITE_PATH from local-paths.conf.

    Values may be quoted (bash-source safety); quotes and CR are stripped.
    Missing keys read back as None. Never raises.
    """
    result = {"WORLD_PATH": None, "META_PATH": None, "AGENT_WRITE_PATH": None}
    try:
        with open(conf_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip().replace("\r", "")
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key in result:
                    result[key] = value
    except Exception:
        pass
    return result


def compute_allowed_roots(project_root, paths):
    """Return [(label, norm_root), ...] — every root this agent may write to.

    Listed as PROJECT_ROOT, then WORLD_PATH, META_PATH, then each
    AGENT_WRITE_PATH entry. The roots can lie inside one another, so the first
    match is not the owner: the Edit-side hook asks the innermost root first.

    `paths` is a read_paths_conf() result. AGENT_WRITE_PATH may name several
    roots separated by ';' (g-321-05 multi-root), each becoming an independent
    allowed root; a single-path value is unchanged.
    """
    roots = []
    pr = norm_path(project_root)
    if pr:
        roots.append(("PROJECT_ROOT", pr))
    for key in ("WORLD_PATH", "META_PATH"):
        v = norm_path((paths or {}).get(key) or "")
        if v:
            roots.append((key, v))
    for part in ((paths or {}).get("AGENT_WRITE_PATH") or "").split(";"):
        v = norm_path(part.strip())
        if v:
            roots.append(("AGENT_WRITE_PATH", v))
    return roots


def is_write_exempt_sink(target):
    """True if `target` (norm_path'd) is a device/procfs/system-temp sink.

    See WRITE_EXEMPT_PREFIXES for the measurement that fixed this set.
    """
    if not target:
        return False
    for prefix in WRITE_EXEMPT_PREFIXES:
        if target == prefix or target.startswith(prefix + "/"):
            return True
    return False


# --- Cross-agent write advisory () ----------------------------------
# A bound session writing into ANOTHER agent's directory gets context naming its
# binding, never a deny. Measured 2026-09-23 on a fleet box: a worker Body bound to
# alpha lost its identity across a compaction and wrote its evidence under
# agents/charlie/sessions/<own SID>/scratch/, then cited that file as closure
# evidence. Both L1 hooks approved it, because every agent-dir check keys on the
# BOUND agent's dir. Advisory only: a deliberate cross-agent repair is still
# possible, and the model sees its binding at the moment it matters.


def cross_agent_owner(target, agent_dir):
    """The OTHER agent whose directory holds `target`, or None.

    `target` and `agent_dir` (the bound agent's dir) are norm_path'd. The agents
    root is `agent_dir`'s parent, so a caller MUST only ask when the layout has
    an agents parent dir (AGENTS_PARENT_DIR non-empty): under the legacy layout
    that parent is PROJECT_ROOT and every top-level entry would read as an agent.

    None for a target in the bound dir, outside the agents root, or a loose file
    directly in the agents root (that is not inside any agent's dir).
    """
    if not target or not agent_dir or "/" not in agent_dir:
        return None
    agents_root = agent_dir.rsplit("/", 1)[0]
    if not agents_root or is_under(target, agent_dir) or not is_under(target, agents_root):
        return None
    owner, sep, _ = target[len(agents_root) + 1:].partition("/")
    return owner if (sep and owner) else None


def cross_agent_advisory(surface, path, agent, other, sid, agent_dir):
    """The advisory text for a cross-agent write, shared by both L1 hooks, so the
    wording is the same whichever door the write came through."""
    bound = f"'{agent}' (SID {sid})" if sid else f"'{agent}'"
    return (
        f"[cross-agent-write] ADVISORY (g-375-04): this session is bound to agent "
        f"{bound}, and this {surface} writes into another agent's directory, "
        f"'{other}':\n"
        f"  {path}\n"
        f"If '{other}' came from a summary or from something you read, your identity "
        f"has drifted: re-read your binding and write under your own directory, "
        f"{agent_dir} (session scratch: its temp/scratch/<SID>/). Reach another "
        f"agent through the board or team-state, never through its files.\n"
        f"ADVISORY ONLY: the write is not blocked."
    )
