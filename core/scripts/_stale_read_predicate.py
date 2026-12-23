"""Predicate for the product-repo stale-read advisory ().

Single source of truth shared by `stale-read-advisory-gate.py` and its tests.

WHAT IT DOES. A search or read that names a path inside an enumerated product
repo, or a subagent spawn whose prompt names one, is evaluated with
`product-repo-freshness.read_state`: READ-ONLY (no fetch, no pull), so it is
safe on the per-call hot path. The advisory speaks only when the tree is a read
hazard (off the integration/default branch, or behind origin) or UNVERIFIED (its
origin ref was never fetched or is old, so a 0-behind count is not evidence), and
it always names the age of the ref it compared against.

WHAT IT DROPS, stated because a narrowed predicate hides its gaps (guard-4031):
a path reached only through a variable, a `cd` in an earlier call, or a glob that
expands in the shell is not seen; a delegated agent that finds its own repo is not
seen; a command that is not read-shaped is not judged; a path that begins with two
slashes is not judged either: it is what follows the colon of a web address, or a network
share, and on Windows resolving one waits on the network for longer than this hook is given
(22 s for one host, g-378-18700). On Windows a path is also read when it begins with a drive
letter (`C:/ws/x`, or the same with backslashes) and as Git Bash writes it (`/c/ws/x`); one on a
drive that holds no enumerated repo is not judged, because a mapped network drive can wait the
same way. The loop-level reporter
(`product-repo-freshness.py --pull`, worker-loop Phase -0.25) and the explicit
`--check-read` remain the actuating checks; this is the reader at the point of use.
"""
import hashlib
import importlib.util
import ntpath
import os
import re
import shlex
import time
from pathlib import Path

MAX_REPOS = 3
COOLDOWN_S = 600
_READ_SHAPE = re.compile(
    r"(?:^|[\s;&|(`'\"])(?:grep|egrep|fgrep|rg|ag|find|ls|tree|cat|head|tail|less|"
    r"sed|awk|wc|diff|stat|file|xargs|"
    r"git(?:\s+-C\s+\S+)?\s+(?:grep|show|ls-files|ls-tree|log|diff|blame|cat-file|rev-parse))\b")
_TAIL = r"[^\s'\"`;|&<>()]+"
# A candidate never begins with two slashes: WHAT IT DROPS, above.
_ABS = re.compile(r"(?<![\w./])((?:/(?!/)|~/)" + _TAIL + ")")
# On Windows a path may also begin with a drive letter, and Git Bash writes that drive as /c/.
_WINDOWS = os.name == "nt"
_DRIVE = r"[A-Za-z]:[\\/](?![\\/])"
_DRIVE_HEAD = re.compile(_DRIVE)
_ABS_WIN = re.compile(r"((?<![\w./\\:])" + _DRIVE + _TAIL + r"|(?<![\w./])(?:/(?!/)|~/)" + _TAIL + ")")
_MSYS = re.compile(r"^/([A-Za-z])/")


def ensure_agent(payload, resolver=None, project_root=None):
    """Make MIND_AGENT visible to THIS process, resolving it from the session binding.

    A hook child inherits the harness environment, where the agent is NOT set:
    bash-agent-inject only prefixes it onto the command text. Without it the
    agent conf cannot be read, the product-repo list comes back empty, and the
    advisory is silent in exactly the live setting (measured with an empty
    environment through the dispatcher). Must run BEFORE _paths is first imported.
    """
    if os.environ.get("MIND_AGENT"):
        return os.environ["MIND_AGENT"]
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(sid, str) or not sid:
        return None
    try:
        if resolver is None:
            from _session_binding import resolve_binding_with_diagnostics as resolver
        root = Path(project_root) if project_root else Path(__file__).resolve().parent.parent.parent
        binding, _ = resolver(sid, root)
        agent = getattr(binding, "agent", "") if binding is not None else ""
    except Exception:
        return None
    if agent:
        os.environ["MIND_AGENT"] = agent
        return agent
    return None


def load_freshness(scripts_dir=None):
    d = Path(scripts_dir) if scripts_dir else Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location(
        "product_repo_freshness", str(d / "product-repo-freshness.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def candidate_paths(tool_name, tool_input, cwd):
    """Absolute paths a read could touch, in the order they appear. Never raises."""
    out = []
    scan = _ABS_WIN if _WINDOWS else _ABS
    if tool_name in ("Agent", "Task", "task"):
        text = " ".join(str(tool_input.get(k) or "") for k in ("prompt", "description"))
        out = [m.group(1) for m in scan.finditer(text)]
    else:
        cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(cmd, str) or not _READ_SHAPE.search(cmd):
            return []
        try:
            toks = shlex.split(cmd, posix=True)
        except ValueError:
            toks = cmd.split()
        for t in toks:
            posix = t.startswith(("/", "~/")) and not t.startswith("//")
            if posix or (_WINDOWS and _DRIVE_HEAD.match(t)):
                out.append(t)
        out += [m.group(1) for m in scan.finditer(cmd)]
        if cwd:
            out.append(cwd)
    seen, uniq = set(), []
    for p in out:
        p = os.path.expanduser(p.rstrip(",:"))
        if _WINDOWS:
            p = _MSYS.sub(lambda m: m.group(1).upper() + ":/", p)
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def advisory_text(states):
    lines = []
    for s in states:
        age = ("never fetched" if s["ref_age_h"] is None
               else "ref refreshed %.1f h ago" % s["ref_age_h"])
        target = s.get("target") or "<default>"
        lines.append("  - %s [%s]: %s (%s)" % (
            s["repo"], s["verdict"].upper(), "; ".join(s["reasons"]), age))
    first = states[0]
    return (
        "[stale-read] A product-repo tree named by this call may not match origin, "
        "and a grep or read of it can return a FALSE 'this code does not exist' "
        "(guard-1759, guard-5217):\n%s\n"
        "  Read origin instead of the working tree: git -C %s ls-tree -r "
        "origin/%s --name-only | grep <name>  /  git -C %s show origin/%s:<path>.\n"
        "  Refresh and judge explicitly: py -3 core/scripts/product-repo-freshness.py "
        "--check-read <path>. This advisory reads local refs only and never fetches."
        % ("\n".join(lines), first["repo"], first.get("target") or "main",
           first["repo"], first.get("target") or "main"))


def _cooldown_hit(state_dir, state):
    key = hashlib.sha1(("%s|%s" % (state["repo"], state["verdict"])).encode()).hexdigest()[:16]
    f = Path(state_dir) / key
    try:
        if f.exists() and time.time() - f.stat().st_mtime < COOLDOWN_S:
            return True
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        f.write_text(state["repo"])
    except OSError:
        return False
    return False


def evaluate(tool_name, tool_input, cwd, enumerated=None, state_dir=None, prf=None):
    """The advisory text, or None. Fails open: every error is None."""
    paths = candidate_paths(tool_name, tool_input if isinstance(tool_input, dict) else {}, cwd)
    if not paths:
        return None
    prf = prf or load_freshness()
    enumerated = prf.enumerate_repos() if enumerated is None else enumerated
    states, seen = [], set()
    # A drive that holds no enumerated repo may be a mapped network drive: never resolve a path on one.
    drives = {ntpath.splitdrive(str(r))[0].lower() for r in enumerated} | {""} if _WINDOWS else None
    for p in paths:
        if drives is not None and ntpath.splitdrive(p)[0].lower() not in drives:
            continue
        repo = prf._repo_for_path(p, enumerated)
        if repo is None or str(repo) in seen:
            continue
        seen.add(str(repo))
        st = prf.read_state(p, enumerated=enumerated)
        if st["verdict"] in ("hazard", "unverified"):
            st["repo"] = str(repo)
            states.append(st)
        if len(seen) >= MAX_REPOS:
            break
    if state_dir is not None:
        states = [s for s in states if not _cooldown_hit(state_dir, s)]
    return advisory_text(states) if states else None
