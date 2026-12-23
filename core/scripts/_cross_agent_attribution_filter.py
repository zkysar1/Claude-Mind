"""Cross-agent attribution filter for state-update scripts.

Drops paths attributable to non-self agents (partner WIP at neutral
paths) from a candidate file list.

Restored under g-115-741 after the original g-115-714 deliverables
disappeared before reaching git (deep-close 2026-05-14T02:16:13; .pyc
cache compiled 02:11 was the recovery source). Reconstructed verbatim
from the cpython-312 bytecode — same public API, constants, and 3-source
filter logic the post-state-update-gate.sh:122 call site expects.

Public API (stable; mirrored by iteration-commit.sh's filter stack —
g-248-87 + g-115-692 + g-115-697):
    filter_paths(paths, self_agent, project_root, world_dir) -> (kept, dropped)

Fail-open at every layer: any error retains the original list (biases
toward over-firing the gate, never silently dropping self-authored work).
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

#  / : force utf-8 on stdin/stdout/stderr (covers Windows
# cp1252 fallback when callers bypass the _platform.sh PYTHONIOENCODING=utf-8
# shim). Closes acceptance (4) of  — stdin-ingest sweep.
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

# Clock-skew tolerance (seconds) for mtime-vs-claim comparisons. Filesystem
# mtimes and ISO claim timestamps can disagree by a few seconds across
# processes/agents; absorb that rather than mis-attribute on the boundary.
CLOCK_SKEW_SEC = 5


def _iso_to_epoch(iso_str):
    if not iso_str or iso_str == "null":
        return 0
    try:
        return int(datetime.datetime.fromisoformat(iso_str).timestamp())
    except (ValueError, TypeError):
        return 0


def _max_age_sec():
    """Age cutoff (seconds) for partner uncommitted-edits entries. A claim
    older than this is STALE — not active between-claim work — and must NOT
    suppress the committer's own same-session edit to that path. Env-overridable
    via PARTNER_UNCOMMITTED_MAX_AGE_HOURS (default 48h). A value <= 0 disables
    the cutoff (every entry is considered fresh — the pre-g-115-752 behavior)."""
    try:
        hours = float(os.environ.get("PARTNER_UNCOMMITTED_MAX_AGE_HOURS", "48"))
    except (TypeError, ValueError):
        hours = 48.0
    return hours * 3600.0


def _entry_is_stale(rec, max_age_sec, now_epoch):
    """True ONLY when a parseable timestamp proves the uncommitted-edits entry
    is older than max_age_sec. An entry whose edit_ts/mtime is missing or
    unparseable is treated as NOT stale (returns False) so the pre-g-115-752
    filter behavior is preserved for malformed/legacy records.

    g-115-752 (from bravo insight msg-20260514-143816, hardened by alpha
    msg-1904): iteration-commit.sh and _read_uncommitted_log both built their
    partner-uncommitted path set from EVERY log entry with no age check, so a
    3-week-stale charlie .claude/settings.json entry (edit_ts 2026-05-20)
    dropped alpha's legitimate same-session edit (commit 33cad03d). The cutoff
    only ELIMINATES proven-stale false drops; it never widens a true-positive
    drop (uncertain entries keep the prior behavior). Direction aligns with this
    module's standing bias: never silently drop self-authored work."""
    if max_age_sec <= 0:
        return False
    ts = rec.get("edit_ts")
    if isinstance(ts, str) and ts and ts != "null":
        ep = _iso_to_epoch(ts)
        if ep > 0:
            return (now_epoch - ep) > max_age_sec
    mt = rec.get("mtime")
    if isinstance(mt, (int, float)) and not isinstance(mt, bool):
        try:
            return (now_epoch - float(mt)) > max_age_sec
        except (OverflowError, ValueError):
            return False
    return False


def _file_mtime(repo_root, path):
    try:
        full = Path(repo_root) / path
        if full.exists():
            return int(full.stat().st_mtime)
        return 0
    except (OSError, ValueError):
        return 0


def _normalize_rel_path(p, project_root):
    """Canonicalize a recorded/candidate path to PROJECT_ROOT-relative POSIX
    form so Source 2 set-membership compares equal regardless of whether the
    path was stored absolute or relative.

    g-115-1180: uncommitted-edits.jsonl can hold BOTH relative paths (current
    uncommitted-edits-record.sh output, after its drive-letter normalization
    landed) AND absolute Windows paths (legacy entries written before that
    writer fix — observed C:/<WORKSPACE>/.../core/foo.py). The Source 2 lookup
    `path in partner_uncommitted` is an exact string match; a relative
    candidate (git diff output) silently misses an absolute log key for the
    same file, so partner WIP is not dropped and gets mis-attributed.

    SINGLE SOURCE OF TRUTH (rb-1405): iteration-commit.sh's partner-uncommitted
    extraction imports THIS function, so both consumers of uncommitted-edits.jsonl
    normalize identically and cannot drift.

    Forward-slashes all separators, then strips a leading PROJECT_ROOT prefix.
    Handles the Windows drive form (C:/root/...) and the MSYS/Git-Bash form
    (/c/root/...) since either can appear depending on the writing shell.
    Fail-open: returns the forward-slashed input unchanged on any mismatch (an
    unrecognized absolute path simply won't match relative candidates — same
    behavior as before, never raises into the filter)."""
    if not isinstance(p, str) or not p:
        return p
    s = p.replace("\\", "/")
    root = str(project_root or "").replace("\\", "/").rstrip("/")
    if not root:
        return s
    prefixes = [root]
    # Windows drive form <-> MSYS form: C:/foo and /c/foo both reachable
    # depending on whether the path was recorded by Python (C:/) or Git-Bash (/c/).
    if len(root) >= 2 and root[1] == ":":
        prefixes.append("/" + root[0].lower() + root[2:])
    elif len(root) >= 3 and root[0] == "/" and root[2] == "/":
        prefixes.append(root[1].upper() + ":" + root[2:])
    for pre in prefixes:
        if pre and s.startswith(pre + "/"):
            return s[len(pre) + 1:]
    return s


def _git_stdout(project_root, *args):
    """git's stdout in this checkout, or None when it could not be read."""
    try:
        r = subprocess.run(["git", "-C", str(project_root), *args],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


_REFLOGS = {}

# git times the reflog entry of a merge commit first and writes the files after it: 388 files
# of one merge came 1 and 2 s later, 3 s later on a slowed disk (git 2.43.0, 2026-12-22,
# ). A fast-forward writes its files before its entry.
MERGE_WRITES_S = 60


def _reflog_entries(project_root):
    """HEAD's reflog as (unix time, commit, what moved HEAD), oldest first; [] when unreadable."""
    key = str(project_root)
    if key not in _REFLOGS:
        rows = []
        out = _git_stdout(project_root, "reflog", "--date=unix", "--format=%gd%x09%H%x09%gs", "HEAD")
        for ln in (out or "").splitlines():
            gd, sha, what = (ln.split("\t", 2) + ["", ""])[:3]
            ts = gd[gd.find("{") + 1:gd.find("}")]
            if ts.isdigit() and sha:
                rows.append((int(ts), sha, what))
        rows.reverse()
        _REFLOGS[key] = rows
    return _REFLOGS[key]


def last_landing(project_root, path):
    """(time, strict): when the path's last commit reached THIS checkout, for
    row_is_live; (None, False) when it was never committed or is unreadable.

    %ct is when the commit was MADE, often on another box. A merge that lands it here
    later rewrites the file then, and the Bash recorder logs that mtime (g-115-15993,
    rb-102013). So the time is the earliest HEAD reflog entry, at or after %ct, whose
    commit contains it; %ct when no entry does. strict is True when the commit landed
    after it was made: git refuses a merge over a dirty path it must update, so the
    landing write is the file's merged content and its mtime sits at or before the
    reflog second. That second is not an edit; only a row AFTER it is."""
    out = _git_stdout(project_root, "log", "-1", "--format=%ct %H", "--", path)
    made, _, commit = (out or "").strip().partition(" ")
    if not (made.isdigit() and commit):
        return None, False
    made = int(made)
    checked = 0
    for ts, sha, _ in _reflog_entries(project_root):
        if ts < made:
            continue
        checked += 1
        if checked > 300:
            break
        if sha == commit or _git_stdout(project_root, "merge-base", "--is-ancestor", commit, sha) is not None:
            return ts, ts > made
    return made, False


def row_is_live(mtime, since, strict):
    """True when an edit row was made after the path's last commit landed here, so its
    change can still be uncommitted. An undatable row counts as live. So does a row in
    the landing's own second, except when strict: that write is the merge's."""
    return since is None or mtime is None or (mtime > since if strict else mtime >= since)


def _may_be_merge_write(mtime, witness, since, project_root):
    """True when a scan row can be the write of a merge commit made here at `since`, which
    row_is_live takes for an edit. The edit tool never logs a write of git's."""
    if witness == 2 or since is None or mtime is None or not since <= mtime <= since + MERGE_WRITES_S:
        return False
    return any(ts == since and "Merge made by" in what for ts, _, what in _reflog_entries(project_root))


def _witness(rec):
    """How strongly a row suggests that its own agent made the edit: 2, the edit tool
    logged it; 1, a Bash scan found it and a command of that agent was open at the time,
    which does not show that the command wrote it; 0, a scan found it with none open."""
    if rec.get("rec") == 2:
        return 2
    return 1 if rec.get("sid") or rec.get("candidates") else 0


def _edit_rows(log_path, path, project_root, fresh_only=False):
    """(mtime, _witness) of each row a log holds for path; mtime None when undatable."""
    rows = []
    max_age_sec = _max_age_sec()
    now_epoch = int(datetime.datetime.now().timestamp())
    name = path.rsplit("/", 1)[-1]
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                if name not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or _normalize_rel_path(rec.get("file"), project_root) != path:
                    continue
                if fresh_only and _entry_is_stale(rec, max_age_sec, now_epoch):
                    continue
                try:
                    mtime = int(rec.get("mtime"))
                except (TypeError, ValueError):
                    mtime = None
                rows.append((mtime, _witness(rec)))
    except OSError:
        pass
    return rows


def partner_with_live_edit(path, self_agent, project_root):
    """The partner whose uncommitted edit a double-recorded path carries, or None.

    An own row proves authorship only while its edit can still be uncommitted and no
    partner's log is the better witness of that same write. It proves nothing when it is
      * older than the path's last commit here: that edit is in HEAD already, or it never
        was one, because the Bash recorder also logs what a merge writes. Measured
        2026-12-22 (g-306-819): a goal close committed two files another agent was still
        editing, on own rows a merge had written days before. For a merge commit made here
        that goes for the scans of the next minute too (_may_be_merge_write).
      * a scan that a partner's log outranks. The Bash recorder logs every changed file
        under core/ and .claude/, whoever changed it, so the committer's next Bash call
        copies a partner's fresh change into the committer's log. A stronger _witness for
        the same second in the partner's log makes the partner the likelier writer. That
        day 38 of one agent's 166 edit-tool rows were in another agent's log as well; since
        g-378-17490 the scan leaves those out and copies only what a command wrote.
        A write the committer made outside its own commands (a background job) while a
        partner had one open is misjudged here: it stays uncommitted and is listed, and
        the committer can commit it by path. The other way round, half-done work lands.

    None, which keeps the own-log exemption, in every other case: no own row, an own row
    that still proves something or has no time, or no partner row that is live, datable
    and inside the age cutoff. Equal witnesses keep it too: the logs do not say who wrote.
    This is not an age test on own rows: an old one still counts while no commit has
    touched the path since."""
    agents_dir = Path(project_root) / "agents"
    own = _edit_rows(agents_dir / self_agent / "session" / "uncommitted-edits.jsonl", path, project_root)
    if not own:
        return None
    since, strict = last_landing(project_root, path)

    def live(mtime, witness):
        return (row_is_live(mtime, since, strict)
                and not _may_be_merge_write(mtime, witness, since, project_root))

    theirs = []
    for log in sorted(agents_dir.glob("*/session/uncommitted-edits.jsonl")):
        partner = log.parts[-3]
        if partner != self_agent:
            theirs += [(mtime, witness, partner)
                       for mtime, witness in _edit_rows(log, path, project_root, fresh_only=True)
                       if mtime is not None and live(mtime, witness)]
    best = {}
    for mtime, witness, _ in theirs:
        best[mtime] = max(witness, best.get(mtime, 0))
    for mtime, witness in own:
        if live(mtime, witness) and witness >= best.get(mtime, 0):
            return None
    return max(theirs)[2] if theirs else None


def _read_team_state(world_dir):
    try:
        import yaml

        ts_path = Path(world_dir) / "team-state.yaml"
        data = {}
        if ts_path.exists():
            data = yaml.safe_load(ts_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        #  sharding: overlay per-agent row files (rows win
        # newest-wins) — partners' in_flight claims live in rows now; the
        # raw core file only carries pre-migration residuals.
        from _team_state import compose_state
        return compose_state(data, Path(world_dir))
    except Exception:
        return {}


def _read_uncommitted_log(agent_dir):
    paths = set()
    max_age_sec = _max_age_sec()
    now_epoch = int(datetime.datetime.now().timestamp())
    try:
        log_path = agent_dir / "session" / "uncommitted-edits.jsonl"
        if not log_path.exists():
            return paths
        for line in log_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (ValueError, json.JSONDecodeError):
                continue
            p = rec.get("file") or rec.get("path")
            if not isinstance(p, str):
                continue
            if not p:
                continue
            # : a claim older than the age cutoff is stale and must
            # NOT suppress the committer's legitimate same-session edit.
            if _entry_is_stale(rec, max_age_sec, now_epoch):
                continue
            paths.add(p)
    except OSError:
        return paths
    return paths


def _discover_known_agents(project_root):
    """Directories with local-paths.conf under PROJECT_ROOT/agents/ are
    agent dirs (Phase 2.5.D layout)."""
    agents = set()
    agents_parent = Path(project_root) / "agents"
    if not agents_parent.is_dir():
        return agents
    try:
        for entry in agents_parent.iterdir():
            if not entry.is_dir():
                continue
            if not (entry / "local-paths.conf").exists():
                continue
            agents.add(entry.name)
    except OSError:
        return agents
    return agents


def filter_paths(paths, self_agent, project_root, world_dir):
    """Apply 3-source cross-agent attribution filter.

    Returns (kept, dropped) where dropped is a list of decision records
    with keys {path, reason, owner, claimed_at (optional)}.
    """
    if not paths:
        return [], []

    known_agents = _discover_known_agents(project_root)
    if self_agent not in known_agents:
        return list(paths), []

    partners = known_agents - {self_agent}
    team_state = _read_team_state(world_dir)
    agent_status = (
        team_state.get("agent_status", {})
        if isinstance(team_state.get("agent_status", None), dict)
        else {}
    )

    # ── Body-keyed claim windows () ────────────────────────────────
    # A WORKER Body never writes `in_flight` (team-state-in-flight.sh stamps only
    # for the reducer), so before this both halves of Source 1 degraded silently
    # whenever any Body was involved -- and in OPPOSITE directions, which is why
    # each half takes a different extremum rather than one shared helper:
    #
    #   SELF, newest (max): `self_claimed_at` answers "when did I start the work
    #   I am about to commit". A worker's answer lives in its OWN body row. Newest
    #   wins because a later start means fewer files pass `skip_concurrent` and
    #   more fall to the Source-3 pre-claim drop -- i.e. this agent claims LESS
    #   authorship. Zero here (the pre-fix worker case) disabled skip_concurrent
    #   AND Source 3 outright, so a worker's own in-claim edits could be handed to
    #   a partner while genuine partner WIP was kept.
    #
    #   PARTNER, oldest (min): `partner_epochs[p]` answers "how far back does this
    #   partner's concurrent work reach". Oldest wins because a smaller epoch
    #   matches MORE files as partner-owned, and dropping a file we might own is
    #   recoverable while committing a file a partner owns is the guard-741
    #   hazard. Absent here meant a worker partner was simply not concurrent.
    #
    # Both directions are deliberately conservative about this agent's claims.
    # Non-dict body rows are skipped. As of  a cleared row is DELETED
    # (POST /v1/team-state/clear-body-row), so the common case never reaches this
    # guard -- but keep it: pre-fix null residue survives on any box that has not
    # yet run a close, and a hand-edit can still leave one.
    def _body_epochs(entry):
        """(epoch, iso) pairs from an agent's in_flight_bodies map."""
        bodies = (entry or {}).get("in_flight_bodies")
        if not isinstance(bodies, dict):
            return []
        out = []
        for _sid, body in bodies.items():
            if not isinstance(body, dict):
                continue
            iso = body.get("claimed_at")
            ep = _iso_to_epoch(iso)
            if ep > 0:
                out.append((ep, iso))
        return out

    self_entry = agent_status.get(self_agent) or {}
    self_in_flight = self_entry.get("in_flight") or {}
    _self_pairs = []
    if isinstance(self_in_flight, dict):
        _ep = _iso_to_epoch(self_in_flight.get("claimed_at"))
        if _ep > 0:
            _self_pairs.append((_ep, self_in_flight.get("claimed_at")))
    _self_pairs.extend(_body_epochs(self_entry))
    self_claimed_at = max((ep for ep, _ in _self_pairs), default=0)

    # Source 1: partner claim timestamps (concurrent work), reducer + bodies.
    partner_epochs = {}
    partner_isos = {}
    for p in partners:
        entry = agent_status.get(p) or {}
        in_flight = entry.get("in_flight") or {}
        pairs = []
        if isinstance(in_flight, dict):
            ep = _iso_to_epoch(in_flight.get("claimed_at"))
            if ep > 0:
                pairs.append((ep, in_flight.get("claimed_at")))
        pairs.extend(_body_epochs(entry))
        if not pairs:
            continue
        ep, iso = min(pairs, key=lambda t: t[0])
        partner_epochs[p] = ep
        partner_isos[p] = iso

    # Source 2: partner uncommitted-edits logs (explicit authorship record).
    # Phase 2.5.D: agent dirs live under PROJECT_ROOT/agents/<name>/.
    # Keys are normalized to PROJECT_ROOT-relative POSIX form () so a
    # legacy absolute log entry and a relative git-diff candidate for the same
    # file compare equal. The owner value is the partner name (unchanged).
    partner_uncommitted = {}
    agents_parent = Path(project_root) / "agents"
    for p in partners:
        for path in _read_uncommitted_log(agents_parent / p):
            partner_uncommitted.setdefault(_normalize_rel_path(path, project_root), p)

    kept = []
    dropped = []
    for path in paths:
        if not path:
            continue

        # Source 2 wins first: an explicit partner authorship record.
        # Normalize the candidate to the same PROJECT_ROOT-relative POSIX form
        # the keys were built with () so an absolute-vs-relative
        # format mismatch does not cause a silent set-membership miss. The
        # original (unnormalized) path is preserved in the decision record so
        # downstream consumers see the path exactly as it was passed in.
        norm_path = _normalize_rel_path(path, project_root)
        if norm_path in partner_uncommitted:
            dropped.append(
                {
                    "path": path,
                    "reason": "partner-uncommitted-log",
                    "owner": partner_uncommitted[norm_path],
                }
            )
            continue

        mtime = _file_mtime(project_root, path)

        # If the file changed at/after THIS agent's own claim, it is
        # plausibly self-authored — do not attribute to a concurrent
        # partner (avoids dropping the agent's own in-claim work).
        skip_concurrent = (self_claimed_at > 0) and (
            mtime + CLOCK_SKEW_SEC >= self_claimed_at
        )

        # Source 1: file mtime at/after a partner's claim → concurrent partner.
        if mtime > 0 and partner_epochs and not skip_concurrent:
            matched_partner = None
            for partner, ep in partner_epochs.items():
                if mtime + CLOCK_SKEW_SEC >= ep:
                    matched_partner = partner
                    break
            if matched_partner:
                dropped.append(
                    {
                        "path": path,
                        "reason": "concurrent-partner",
                        "owner": matched_partner,
                        "claimed_at": partner_isos[matched_partner],
                    }
                )
                continue

        # Source 3: file mtime predates this agent's claim by more than the
        # skew tolerance → partner WIP that existed before we started.
        if mtime > 0 and self_claimed_at > 0:
            if self_claimed_at - mtime > CLOCK_SKEW_SEC:
                dropped.append(
                    {
                        "path": path,
                        "reason": "pre-claim-mtime",
                        "owner": "partner-wip-before-claim",
                    }
                )
                continue

        kept.append(path)

    return kept, dropped


def _resolve_paths():
    project_root = os.environ.get("PROJECT_ROOT", "")
    world_dir = os.environ.get("WORLD_DIR", "")
    if project_root and world_dir:
        return project_root, world_dir
    try:
        script_dir = Path(__file__).resolve().parent
        if str(script_dir) not in sys.path:
            sys.path.insert(0, str(script_dir))
        import _paths

        pr = str(getattr(_paths, "PROJECT_ROOT", "")) or project_root or os.getcwd()
        wd = str(getattr(_paths, "WORLD_DIR", "")) or world_dir or os.getcwd()
        return pr, wd
    except Exception:
        return (project_root or os.getcwd(), world_dir or os.getcwd())


def main(argv):
    argv = argv if argv is not None else sys.argv[1:]
    self_agent = os.environ.get("MIND_AGENT", "")
    project_root, world_dir = _resolve_paths()

    try:
        if argv and argv[0] not in ("-", ""):
            input_text = Path(argv[0]).read_text(encoding="utf-8")
        else:
            input_text = sys.stdin.read()
    except OSError:
        input_text = ""

    paths = [line.strip() for line in input_text.splitlines() if line.strip()]
    if not paths:
        return 0

    # No self identity → cannot attribute; emit input unchanged (fail-open).
    if not self_agent:
        for p in paths:
            sys.stdout.write(p + "\n")
        return 0

    kept, dropped = filter_paths(paths, self_agent, project_root, world_dir)
    for p in kept:
        sys.stdout.write(p + "\n")
    for d in dropped:
        sys.stderr.write(
            "[xagent-filter] DROPPED "
            f"{d['path']} ({d['reason']}, owner={d.get('owner', '?')})\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(None))
