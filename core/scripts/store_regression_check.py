#!/usr/bin/env python3
"""store_regression_check.py -- did a commit overwrite an append-only store with a stale copy? ()

Run by `iteration-push.sh` after its integrate step, over every commit that arrived
since the last scan: the box's own commits as well as the ones it merged in. A
stale whole-file copy committed over newer data removes rows, brings archived rows
back, rolls counters backward or shortens a journal day. Three launcher pre-launch
commits, three iteration-push self-heal commits and one session commit did it in 30
days of history. Only the 2026-10-15 one was known before a replay found the rest
(g-115-12657); the oldest was 26 days old.

WHAT IT CHECKS. For each NON-MERGE commit that touches a watched path, against its
parent:

  experience index  <agents>/<a>/experience.jsonl, with its sibling experience-archive.jsonl
    lost         ids that left the live index, are NOT in the archive at that commit and
                 could not have been swept (younger than SWEEP_FLOOR_DAYS, not flagged
                 `archived`). A row the sweep could have moved may be a sweep whose archive
                 half sits on another line of history: counted apart (`sweep_eligible`)
    resurrected  ids newly in the live index that were already in the PARENT's archive
    backward     rows whose raise-only retrieval counters went down
  journal day file  <agents>/<a>/journal/YYYY/MM/YYYY-MM-DD.md
    shrunk       a day file dated BEFORE the commit's UTC date lost more lines than it gained

Any one of the four fires. Replayed over 30 days (3,065 commits; 2,765 index and 2,548
journal sections): 9 fires, none an intended removal. 7 in the index (young ids lost 7,
archived ids back 2, counters backward 7) and 2 in journals. The age floor set aside 4
more commits (296 old rows): split sweeps, which the first replay had counted as losses.
A share-of-rows-dropped rule is not used: at 1% it sees 2 of the 7 real commits and
fires on all 4 split sweeps (it fired 35 times in the window). Numbers, limits and the
reproduce commands: core/config/rationale/store-regression-check.md.

RETIRED IS NOT REGRESSED. A commit that untracks a store and ignores it (the move of the
loop-written agent stores out of git, g-115-16885) removes every row from git, which the rules
above read as the largest stale copy there could be. A removed watched path is counted apart as
RETIRED, and not examined, when all three hold: it is absent at the commit, it is absent at the
tip (a store that is back in the tip tree is judged as before), and an ignore file the TIP
COMMITS matches it. Only committed rules count: `.git/info/exclude`, a global excludes file and
an uncommitted .gitignore differ per box, so a verdict that read them would depend on which box
scanned (rb-2749). The rules are evaluated in a throwaway repo built from the tip's ignore files.
A step that cannot run retires nothing and says so: a probe whose silence suppresses an alarm
fails toward the alarm (guard-2443). Whether the store of record holds the rows is not seen
here; `mirror-health.sh --agent-stores` is that check.

LIMITS, stated so a zero is not read as more than it is:
  * Merge commits are not examined (a loss made inside a merge result is invisible),
    but a stale commit reaches a merge as a side-branch commit and is found there.
  * Only the experience index and journal day files. Queues, pipeline and the other
    governed stores are not covered.
  * An id that vanishes from the ARCHIVE while absent from the live index is not
    flagged; that rule was not replayed.
  * A scan past --max-commits or --time-budget stops and SAYS how many candidate
    commits it did not examine; the watermark still advances.

Usage:
  store_regression_check.py [--repo DIR] [--base REV] [--tip REV]
                            [--watermark FILE [--init-base REV] [--no-advance]]
                            [--max-commits N] [--time-budget SECONDS] [--json]
  Range: --base wins over the watermark file, which wins over --init-base; with none
  of them there is nothing to scan. A base the repo no longer knows is reported (WARN)
  and the scan starts from the next source. After a completed scan the watermark file
  holds the tip. Output: nothing when clean and nothing was scanned, else a summary line, a
  `removed from git` line when stores were retired (above), then one FIRE line per finding.
  Exit 0 clean, 1 findings, 2 could not run (callers treat 2 as fail-open and the watermark is
  not advanced).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import AGENTS_PARENT_DIR  # noqa: E402

_AP = AGENTS_PARENT_DIR.strip("/")
INDEX_PATH_RE = re.compile(rf"^{re.escape(_AP)}/([^/]+)/experience\.jsonl$")
JOURNAL_PATH_RE = re.compile(rf"^{re.escape(_AP)}/([^/]+)/journal/\d{{4}}/\d{{2}}/(\d{{4}}-\d{{2}}-\d{{2}})\.md$")
PATHSPECS = (f"{_AP}/*/experience.jsonl", f"{_AP}/*/journal/*/*/*.md")
# The raise-only counters of retrieval_stats (git-merge-ayoai-ledger.py _STATS_MAX_FIELDS):
# the framework's own merge takes the MAX of each, so a lower value is a side that is BEHIND.
COUNTER_KEYS = ("retrieval_count", "times_useful", "times_noise", "times_inferred_useful")
# The archive sweep never moves a row younger than this (core/scripts/experience.py
# ARCHIVE_UNUSED_AFTER_DAYS; a test pins the two together). A row that left the live index
# younger than this cannot have been swept, so it was overwritten away.
SWEEP_FLOOR_DAYS = 30
ID_RE = re.compile(rb'"id":\s*"([^"]+)"')
SAMPLE = 3


class GitError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# pure scoring (no git): the rules, testable on dicts
# --------------------------------------------------------------------------- #
def parse_rows(data: bytes) -> Dict[bytes, bytes]:
    """id -> row line. A line with no id key is skipped; callers count it via no_id_rows."""
    rows: Dict[bytes, bytes] = {}
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        m = ID_RE.search(line)
        if m:
            rows[m.group(1)] = line
    return rows


def count_no_id(data: bytes) -> int:
    return sum(1 for ln in data.split(b"\n") if ln.strip() and not ID_RE.search(ln))


def _counters(line: bytes) -> Optional[dict]:
    try:
        stats = json.loads(line).get("retrieval_stats") or {}
    except (ValueError, AttributeError):
        return None
    return stats if isinstance(stats, dict) else None


def counters_backward(p_rows: Dict[bytes, bytes], c_rows: Dict[bytes, bytes]) -> List[bytes]:
    """Ids present in both whose raise-only counters are LOWER in the child."""
    out = []
    for rid, pline in p_rows.items():
        cline = c_rows.get(rid)
        if cline is None or cline == pline:
            continue
        a, b = _counters(pline), _counters(cline)
        if a is None or b is None:
            continue
        for k in COUNTER_KEYS:
            va, vb = a.get(k), b.get(k)
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and vb < va:
                out.append(rid)
                break
    return sorted(out)


@dataclass
class IndexScore:
    lost: List[bytes] = field(default_factory=list)
    sweep_eligible: List[bytes] = field(default_factory=list)
    moved_to_archive: int = 0
    resurrected: List[bytes] = field(default_factory=list)
    backward: List[bytes] = field(default_factory=list)

    @property
    def fires(self) -> bool:
        return bool(self.lost or self.resurrected or self.backward)


def _sweep_eligible(line: bytes, commit_date: date) -> bool:
    """True when the archive sweep could have moved this row: it is already flagged `archived` (the
    sweep moves those at any age) or it is old enough. A row with neither a flag nor a readable
    `created` date is NOT eligible: an unknown age must fire, never hide."""
    try:
        rec = json.loads(line)
        if rec.get("archived") is True:
            return True
        created = date.fromisoformat(rec["created"][:10])
    except (ValueError, AttributeError, KeyError, TypeError):
        return False
    return (commit_date - created).days >= SWEEP_FLOOR_DAYS


def score_index(p_rows: Dict[bytes, bytes], c_rows: Dict[bytes, bytes],
                p_archive: Set[bytes], c_archive: Set[bytes],
                commit_date: Optional[date] = None) -> IndexScore:
    """With a commit_date, an id that left unarchived but could have been moved by the archive sweep
    (its archive half sits on another line of history, so this commit alone shows the live half) is
    reported as `sweep_eligible` and does not count as lost. 30 days of history had 4 such commits
    (old rows, archived elsewhere before the commit's own time) beside 7 real stale copies, which
    only ever lost young rows."""
    removed = set(p_rows) - set(c_rows)
    unarchived = sorted(i for i in removed if i not in c_archive)
    eligible = [i for i in unarchived if commit_date is not None and _sweep_eligible(p_rows[i], commit_date)]
    eligible_set = set(eligible)
    added = set(c_rows) - set(p_rows)
    return IndexScore(
        lost=[i for i in unarchived if i not in eligible_set],
        sweep_eligible=eligible,
        moved_to_archive=len(removed) - len(unarchived),
        resurrected=sorted(i for i in added if i in p_archive),
        backward=counters_backward(p_rows, c_rows),
    )


def journal_fires(day: str, commit_day: str, added: int, removed: int) -> bool:
    """A past-day journal file may only grow. Today's file is still being written."""
    return day < commit_day and removed > added


# --------------------------------------------------------------------------- #
# git layer
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str, check: bool = True) -> bytes:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if check and p.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])} rc={p.returncode}: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return p.stdout if p.returncode == 0 else b""


def resolve_commit(repo: Path, rev: str) -> Optional[str]:
    p = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{rev}^{{commit}}"], capture_output=True)
    return p.stdout.decode().strip() if p.returncode == 0 else None


class _Blobs:
    """Blob lookups for one scan. Parsed rows are kept for a few blobs only (an index is MBs)."""

    def __init__(self, repo: Path, keep: int = 12):
        self.repo = repo
        self.keep = keep
        self._sha: Dict[tuple, Optional[str]] = {}
        self._rows: "OrderedDict[str, Dict[bytes, bytes]]" = OrderedDict()
        self.rows_parsed = 0
        self.rows_without_id = 0
        self.warnings: List[str] = []

    def sha(self, rev: str, path: str) -> Optional[str]:
        key = (rev, path)
        if key not in self._sha:
            p = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "-q", f"{rev}:{path}"], capture_output=True)
            self._sha[key] = p.stdout.decode().strip() if p.returncode == 0 else None
        return self._sha[key]

    def rows(self, sha: Optional[str], label: str = "") -> Dict[bytes, bytes]:
        if sha is None:
            return {}
        if sha in self._rows:
            self._rows.move_to_end(sha)
            return self._rows[sha]
        data = _git(self.repo, "cat-file", "blob", sha)
        rows = parse_rows(data)
        self.rows_parsed += len(rows)
        self.rows_without_id += count_no_id(data)
        if data.strip() and not rows:
            # A zero is only evidence if the parser can see rows in this shape (guard-2298).
            self.warnings.append(f"{label or sha[:12]}: {len(data)} bytes parsed to 0 ids")
        self._rows[sha] = rows
        while len(self._rows) > self.keep:
            self._rows.popitem(last=False)
        return rows


@dataclass
class Commit:
    sha: str
    parent: str
    ts: int
    subject: str


def candidate_commits(repo: Path, base: str, tip: str, since: Optional[str] = None) -> List[Commit]:
    """Non-merge commits in base..tip that touch a watched path, newest first."""
    extra = [f"--since={since}"] if since else []
    # --full-history: with a pathspec git's default simplification follows only the parent a merge
    # is identical to, so a stale commit whose effect a later merge resolved away would be skipped
    # even though it was committed and pushed. --no-merges alone does not turn that off.
    out = _git(repo, "log", "--no-merges", "--full-history", "-z", "--format=%H%x1f%P%x1f%ct%x1f%s", *extra,
               f"{base}..{tip}", "--", *PATHSPECS)
    commits = []
    for rec in out.split(b"\0"):
        if not rec.strip():
            continue
        h, parents, ct, subject = rec.decode("utf-8", "replace").strip().split("\x1f", 3)
        first = parents.split()
        if not first:
            continue  # a root commit has nothing to lose
        commits.append(Commit(h, first[0], int(ct), subject[:110]))
    return commits


def _numstat(repo: Path, commit: str) -> List[tuple]:
    out = _git(repo, "diff-tree", "-r", "-z", "--numstat", "--no-commit-id", commit, "--", *PATHSPECS)
    parts = out.split(b"\0")
    rows = []
    for rec in parts:
        if not rec.strip():
            continue
        try:
            a, r, path = rec.decode("utf-8", "replace").lstrip("\n").split("\t", 2)
        except ValueError:
            continue
        rows.append((a, r, path))
    return rows


# --------------------------------------------------------------------------- #
# retirement: a store that left git on purpose ()
# --------------------------------------------------------------------------- #
_IGNORE_MODES = ("100644", "100755")


def _absent_at(repo: Path, rev: str, paths: List[str]) -> Set[str]:
    """The paths that do not exist at `rev`, from ONE `cat-file --batch-check` (the commit that untracks
    every journal day names thousands, and a process per path is minutes). The first name is the root
    tree of `rev`, which always exists: when it reads missing, `rev` did not resolve and every path
    would read absent (guard-1420), so the call raises instead of answering."""
    if not paths:
        return set()
    names = [f"{rev}:"] + [f"{rev}:{p}" for p in paths]
    p = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-check"],
                       input="".join(n + "\n" for n in names).encode("utf-8"), capture_output=True)
    lines = p.stdout.decode("utf-8", "replace").split("\n")[:-1]
    if p.returncode != 0 or len(lines) != len(names) or lines[0].endswith(" missing"):
        raise GitError(f"git cat-file --batch-check rc={p.returncode}: {len(lines)} answer(s) for "
                       f"{len(names)} name(s), first {(lines[:1] or [''])[0][:60]!r}")
    return {x for x, line in zip(paths, lines[1:]) if line.endswith(" missing")}


def _tip_ignore_files(repo: Path, tip: str) -> List[Tuple[str, str]]:
    """(path, blob sha) of every regular ignore file the tip commits at the repo root or under the agents
    dir, which is where the rules for a watched path live."""
    out = _git(repo, "ls-tree", "-r", "-z", tip, "--", ".gitignore", _AP)
    found = []
    for rec in out.split(b"\0"):
        meta, _, name = rec.decode("utf-8", "replace").partition("\t")
        parts = meta.split(" ")
        if (len(parts) == 3 and parts[0] in _IGNORE_MODES and parts[1] == "blob"
                and (name == ".gitignore" or name.endswith("/.gitignore"))):
            found.append((name, parts[2]))
    return found


def _git_in_throwaway(root: Path, *args: str, input_data: bytes = b"") -> "subprocess.CompletedProcess[bytes]":
    """`git` inside the throwaway repo, with every GIT_* variable left out (a hook's GIT_DIR or
    GIT_INDEX_FILE would point it at the repo being scanned)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(root), *args], input=input_data, capture_output=True, env=env)


def _check_ignore(root: Path, paths: List[str]) -> Dict[str, str]:
    """path -> `source:line:pattern` for the paths the ignore files under `root` ignore. `-v` also prints a
    NEGATED rule that matched, which leaves the path NOT ignored, so those rows are dropped."""
    p = _git_in_throwaway(root, "-c", f"core.excludesFile={root / '.no-excludes'}", "check-ignore",
                          "--no-index", "-v", "-z", "--stdin",
                          input_data="".join(x + "\0" for x in paths).encode("utf-8"))
    if p.returncode not in (0, 1):
        raise GitError(f"git check-ignore rc={p.returncode}: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    f = [x.decode("utf-8", "replace") for x in p.stdout.split(b"\0")]
    hits = {}
    for i in range(0, len(f) - 3, 4):
        source, line, pattern, path = f[i:i + 4]
        if not pattern.startswith("!"):
            hits[path] = f"{source}:{line}:{pattern}"
    return hits


class _Retirement:
    """Which removed watched paths LEFT GIT ON PURPOSE. A path is retired when it is absent at the commit
    being scanned AND at the tip, and an ignore file the tip commits matches it (module docstring). A
    verdict depends on the tip alone, so it is kept per path across commits."""

    def __init__(self, repo: Path, tip: str):
        self.repo = repo
        self.tip = tip
        self.warnings: List[str] = []
        self._rule: Dict[str, Optional[str]] = {}
        self._ignore_files: Optional[List[Tuple[str, bytes]]] = None

    def retired(self, commit: str, rows: List[tuple]) -> Dict[str, str]:
        """path -> the committed rule, for the rows of `commit` that retire a store. A step that cannot run
        retires nothing, so the scan fires as it did before this existed, and says so."""
        try:
            gone = _absent_at(self.repo, commit, [p for _a, _r, p in rows if "\n" not in p])
            self._judge(sorted(p for p in gone if p not in self._rule))
        except (GitError, OSError, ValueError) as exc:
            note = f"retirement check could not run ({exc}); removed stores are judged as regressions"
            if note not in self.warnings:
                self.warnings.append(note)
            return {}
        return {p: self._rule[p] for p in gone if self._rule.get(p)}

    def _judge(self, paths: List[str]) -> None:
        if not paths:
            return
        absent = _absent_at(self.repo, self.tip, paths)   # a path still in the tip tree is never asked about
        hits = self._rules_hit(sorted(absent)) if absent else {}
        for p in paths:
            self._rule[p] = hits.get(p)

    def _rules_hit(self, paths: List[str]) -> Dict[str, str]:
        """Built from the tip's own ignore blobs in a throwaway repo, so no per-box source (info/exclude, a
        global excludes file, an uncommitted edit) is read."""
        if self._ignore_files is None:
            self._ignore_files = [(name, _git(self.repo, "cat-file", "blob", sha))
                                  for name, sha in _tip_ignore_files(self.repo, self.tip)]
        if not self._ignore_files:
            return {}
        with tempfile.TemporaryDirectory(prefix="store-regression-") as tmp:
            root = Path(tmp)
            made = _git_in_throwaway(root, "init", "-q", "--template=")
            if made.returncode != 0:
                raise GitError(f"git init rc={made.returncode}: {made.stderr.decode('utf-8', 'replace').strip()[:200]}")
            for name, data in self._ignore_files:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(data)
            (root / ".no-excludes").write_bytes(b"")
            return _check_ignore(root, paths)


@dataclass
class Result:
    base: str
    tip: str
    candidates: int = 0
    scanned: int = 0
    index_sections: int = 0
    journal_sections: int = 0
    rows_parsed: int = 0
    rows_without_id: int = 0
    sweep_eligible: int = 0
    retired: int = 0
    retired_by: Dict[str, int] = field(default_factory=dict)
    findings: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def not_examined(self) -> int:
        return self.candidates - self.scanned


def scan(repo: Path, base: str, tip: str, *, max_commits: int = 300, time_budget: float = 25.0,
         since: Optional[str] = None) -> Result:
    res = Result(base=base, tip=tip)
    blobs = _Blobs(repo)
    retire = _Retirement(repo, tip)
    deadline = time.monotonic() + time_budget
    commits = candidate_commits(repo, base, tip, since)
    res.candidates = len(commits)
    for c in commits[:max_commits]:
        if time.monotonic() > deadline:
            break
        res.scanned += 1
        commit_date = datetime.fromtimestamp(c.ts, timezone.utc).date()
        commit_day = commit_date.isoformat()
        rows = _numstat(repo, c.sha)
        gone = retire.retired(c.sha, rows)
        for added, removed, path in rows:
            if path in gone:
                res.retired += 1
                res.retired_by[gone[path]] = res.retired_by.get(gone[path], 0) + 1
                continue
            m = INDEX_PATH_RE.match(path)
            if m:
                res.index_sections += 1
                agent = m.group(1)
                arch = f"{_AP}/{agent}/experience-archive.jsonl"
                p_sha = blobs.sha(c.parent, path)
                if p_sha is None:
                    continue  # a new file has nothing to lose
                score = score_index(
                    blobs.rows(p_sha, f"{c.parent[:7]}:{path}"),
                    blobs.rows(blobs.sha(c.sha, path), f"{c.sha[:7]}:{path}"),
                    set(blobs.rows(blobs.sha(c.parent, arch), f"{c.parent[:7]}:{arch}")),
                    set(blobs.rows(blobs.sha(c.sha, arch), f"{c.sha[:7]}:{arch}")),
                    commit_date,
                )
                res.sweep_eligible += len(score.sweep_eligible)
                if score.fires:
                    res.findings.append({
                        "rule": "index", "commit": c.sha, "parent": c.parent, "path": path, "subject": c.subject,
                        "lost": len(score.lost), "sweep_eligible": len(score.sweep_eligible),
                        "moved_to_archive": score.moved_to_archive,
                        "resurrected": len(score.resurrected), "counters_backward": len(score.backward),
                        "lost_sample": [i.decode("utf-8", "replace")[:80] for i in score.lost[:SAMPLE]],
                        "resurrected_sample": [i.decode("utf-8", "replace")[:80] for i in score.resurrected[:SAMPLE]],
                        "backward_sample": [i.decode("utf-8", "replace")[:80] for i in score.backward[:SAMPLE]],
                    })
                continue
            m = JOURNAL_PATH_RE.match(path)
            if m:
                res.journal_sections += 1
                if not (added.isdigit() and removed.isdigit()):
                    continue  # binary or unparsable counts
                if journal_fires(m.group(2), commit_day, int(added), int(removed)):
                    res.findings.append({
                        "rule": "journal", "commit": c.sha, "parent": c.parent, "path": path, "subject": c.subject,
                        "day": m.group(2), "commit_day": commit_day,
                        "lines_removed": int(removed), "lines_added": int(added),
                    })
    res.rows_parsed = blobs.rows_parsed
    res.rows_without_id = blobs.rows_without_id
    res.warnings = blobs.warnings + retire.warnings
    return res


# --------------------------------------------------------------------------- #
# output + CLI
# --------------------------------------------------------------------------- #
def format_text(res: Result) -> str:
    if not res.findings and not res.warnings and res.scanned == 0 and res.not_examined == 0:
        return ""
    lines = [
        f"store-regression: scanned {res.scanned} of {res.candidates} candidate commit(s) in "
        f"{res.base[:12]}..{res.tip[:12]} ({res.index_sections} index section(s), {res.journal_sections} "
        f"journal section(s), {res.rows_parsed} rows parsed, {res.rows_without_id} without an id)"
    ]
    if res.sweep_eligible:
        lines.append(f"store-regression: {res.sweep_eligible} row(s) the archive sweep could have moved "
                     f"({SWEEP_FLOOR_DAYS}+ days old, or flagged archived) left a live index without reaching "
                     f"its archive in their own commit (a sweep split across two lines of history); not "
                     f"counted as lost")
    if res.retired:
        rules = sorted(res.retired_by.items(), key=lambda kv: (-kv[1], kv[0]))
        more = f", +{len(rules) - SAMPLE} more rule(s)" if len(rules) > SAMPLE else ""
        lines.append(f"store-regression: {res.retired} watched path(s) were removed from git and the tip's "
                     f"committed ignore rules cover them ({', '.join(f'{r} x{n}' for r, n in rules[:SAMPLE])}{more}): "
                     f"retired from git, not a regression, not examined")
    if res.not_examined:
        lines.append(f"store-regression: NOT EXAMINED: {res.not_examined} older candidate commit(s) "
                     f"(cap or time budget); a zero for them is not a clean result")
    for w in res.warnings:
        lines.append(f"WARN {w}")
    for f in res.findings:
        head = f'FIRE {f["commit"][:12]} {f["path"]}'
        tail = f'parent={f["parent"][:12]} subject="{f["subject"]}"'
        if f["rule"] == "index":
            lines.append(f'{head} lost={f["lost"]} sweep_eligible={f["sweep_eligible"]} '
                         f'moved_to_archive={f["moved_to_archive"]} '
                         f'resurrected={f["resurrected"]} counters_backward={f["counters_backward"]} {tail}')
            for key, label, n in (("lost_sample", "lost ids", f["lost"]),
                                  ("resurrected_sample", "resurrected ids", f["resurrected"]),
                                  ("backward_sample", "counters backward on", f["counters_backward"])):
                if f[key]:
                    more = f" (+{n - len(f[key])} more)" if n > len(f[key]) else ""
                    lines.append(f"  {label}: {', '.join(f[key])}{more}")
        else:
            lines.append(f'{head} journal_lines_removed={f["lines_removed"]} added={f["lines_added"]} '
                         f'(day file {f["day"]} predates the commit\'s UTC date {f["commit_day"]}) {tail}')
    return "\n".join(lines)


def _read_watermark(path: Optional[Path]) -> Optional[str]:
    if path is None or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text.split()[0] if text else None


def _write_watermark(path: Path, sha: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(sha + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--base")
    ap.add_argument("--tip", default="HEAD")
    ap.add_argument("--watermark")
    ap.add_argument("--init-base")
    ap.add_argument("--no-advance", action="store_true")
    ap.add_argument("--since", help="only commits newer than this git date (a manual replay window)")
    ap.add_argument("--max-commits", type=int, default=300)
    ap.add_argument("--time-budget", type=float, default=25.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    repo = Path(args.repo)
    try:
        tip = resolve_commit(repo, args.tip)
        if tip is None:
            print(f"store-regression: cannot resolve tip {args.tip!r} in {repo}", file=sys.stderr)
            return 2
        wm = Path(args.watermark) if args.watermark else None
        base = None
        unresolved = None
        if args.base:
            # An explicit range that does not resolve is a usage error, never a quiet fallback.
            base = resolve_commit(repo, args.base)
            if base is None:
                print(f"store-regression: cannot resolve base {args.base!r} in {repo}", file=sys.stderr)
                return 2
        else:
            # A watermark the repo no longer knows (history rewritten, object pruned) falls
            # through to --init-base and says so below; with neither, the first scan only
            # sets the watermark.
            for source in (_read_watermark(wm), args.init_base):
                if source:
                    base = resolve_commit(repo, source)
                    if base:
                        break
                    unresolved = unresolved or source
        res = scan(repo, base or tip, tip, max_commits=args.max_commits, time_budget=args.time_budget,
                   since=args.since)
        if unresolved:
            res.warnings.append(f"base {unresolved[:12]} does not resolve in this repo (history rewritten or "
                                f"object pruned); scanned from {(base or tip)[:12]}, so the commits before it "
                                f"were NOT examined")
        if wm is not None and not args.no_advance:
            _write_watermark(wm, tip)
    except (GitError, OSError, ValueError) as exc:
        print(f"store-regression: could not run: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({**res.__dict__, "not_examined": res.not_examined}, indent=1))
    else:
        text = format_text(res)
        if text:
            print(text)
    return 1 if res.findings else 0


if __name__ == "__main__":
    sys.exit(main())
