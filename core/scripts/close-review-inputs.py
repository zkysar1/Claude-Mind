#!/usr/bin/env python3
"""close-review-inputs.py — build the inputs of a close review from the goal itself ().

/fresh-eyes-close hands close-review-verdict.py two files: --source-file (the goal's title,
description and verification) and --artifact-file (its outcome_note plus the commits that
deliver it). Reviewers built both by hand for every review: gap-257 counted 11 hand-built
sets by 2026-10-02, and one came out WRONG when a commit search found nothing and the
fallback showed an unrelated merge instead. This script builds both from the live goal
record and the repo's history, prints where each commit stands against the target branch,
and writes nothing except the input files. It never writes a verdict.

It also writes the outcome_note alone, for check 1's q4 sample (q4-provenance-sample.sh).
The artifact file is the wrong input for q4, which grades each claim by its citations: a
commit message is prose that cites nothing, and a diff header names a/ and b/ paths that no
session can fetch. Run on g-375-44's own artifact file (2026-10-04), q4
reported missing-citation on commit-message prose and decorative-citation on the diff
headers, and on the note alone neither.

USAGE
  close-review-inputs.py --goal <goal-id> --out-dir <dir> [--repo <path>]
                         [--target-ref origin/main] [--no-fetch] [--include <path> ...]

  --repo defaults to the framework checkout this script lives in. For a product-repo goal,
  pass that repo's clone and its landing branch as --target-ref.
  --include adds a deliverable that no commit carries, such as a world tree node a
  measurement goal wrote, to the artifact verbatim, and to the q4 command as an artifact of
  its own. A world/ or meta/ path resolves on the reviewer's own box. Measured on g-375-69:
  its outcome_note plus its tree node gave exactly the reviewer's hand-built fidelity diff,
  and the note alone left two ids missing.
  The artifact names each included file by where it lives, never by the path typed:
  world/<rel> or meta/<rel> under those roots, the repo-relative path for a file in this
  checkout, and the file name alone for anything else, which takes in every file under the
  agent-state directory. A scratch file sits under a directory named for its session id,
  check 2 reads the artifact for named entities, and a verdict is filed in the world
  store: a label that carried the typed path put the id's hex groups into g-374-170's
  (g-115-15810; guard-7841, a clean confidentiality scan does not cover the bound id).

WHICH COMMITS ARE THE GOAL'S OWN
  The search is the delivery probe /fresh-eyes-close prescribes: every ref except
  refs/stash (a churn stash quotes the HEAD commit's subject), message matching the goal id
  with a digit guard, so g-375-10 never matches g-375-100. A commit whose SUBJECT names the
  goal is its own work and is carried into the artifact. A commit that names it only in the
  body is usually another goal's work citing this one; it is listed as CITES and left out,
  so the reviewer decides (guard-3541: read the citation context first).
  An own commit with no change outside the agent-state directory is not a deliverable. It
  is STATE-ONLY when it changes files there and nowhere else, an iteration commit carrying
  the closer's state, and rarely it changes no file at all. It keeps its COMMIT line and
  stays out of the artifact and its count. A merge is judged by the files it brought in over
  its first parent. A goal whose deliverable lives under that directory, a self.md edit say,
  reads the same way: pass the file with --include, or read the commit with git show.

WHAT IT LEAVES OUT (g-375-124)
  Agent state. A loop commit carries the closer's agent-state churn beside its deliverable,
  and the ids in that churn swamp check 2's fidelity diff both ways: they read as invented,
  and they supply cited ids the deliverable never carries, which then stop reading as
  missing. The churn was 89% of g-115-4215's artifact. So each commit is shown without its
  diff under the agent-state directory, _paths.AGENTS_PARENT_DIR (agent-dir-resolution.md),
  and a LEFT OUT line says what that removed. An empty AGENTS_PARENT_DIR is the legacy
  layout, agent dirs at the root among everything else: nothing separates them, and nothing
  is left out.
  Size. g-306-284's 499 own commits built a 305 MB artifact. One commit's output now stops at
  COMMIT_CAP bytes, with a line saying where, and once the artifact would pass ARTIFACT_CAP
  the commits after that are counted in a closing line, not shown. The outcome_note and the
  --include'd files come first and are kept whole. Every own commit keeps its COMMIT line.

MASKING (g-306-746), on by default
  A verdict quotes what it read and is filed in the world store, so the three inputs are
  written with identifiers replaced by <class-N> tokens (see Masker): one mapping for all
  three, so the source and the artifact stay comparable and a stored verdict's entity sets
  recompute from them. Commit shas are evidence and stay whole. --mask-literal adds a string;
  --no-mask writes the inputs as they are. The written files are scanned again, with a planted
  sample as the scan's control, and only counts are printed. The --include'd files themselves
  are not changed: q4 reads them where they are.

WHAT IT PRINTS (stdout, before any verdict exists)
  FETCH       whether the target branch and the worker refs were refreshed. A stale target
              reads landed work as stranded (guard-5797), so a failed fetch is said aloud.
  COMMIT      one per own commit: sha, delivery verdict (commit-reachability.py), and for a
              commit not on the target, whether git cherry finds a patch-equivalent commit
              there. A "no" is not "absent": a squash of several commits, or a carry that
              adjusted a hunk, matches no single commit (guard-4009), so look for the change
              on the target, which this does too: content-on-target is present, absent or
              partial:k/n over the commit's non-blank added and removed lines, and
              on-closer-head says whether this clone's HEAD has the commit, which the close's own push phase sends.
              A merge or a root commit reads "unknown" for both checks, since neither has a
              patch of its own to compare.
              A commit that is not a deliverable says why after its verdict.
  CITES       one per distinct subject among the commits that name the goal only in the
              body, with how many there are and the newest sha.
  BREADCRUMB  the record's commit_sha. iteration-close stamps the closer's HEAD at close
              (g-306-442), so on a store-only or investigation close it names the previous
              unit's commit, or a merge. Printed with its own verdict and whether its
              subject names this goal, never counted as the goal's commit.
  LEFT OUT    one per commit in the artifact whose agent-state diff was left out: how many
              files it changes there, and how many bytes git prints for that diff. For a
              merge the files are counted against its first parent, and the bytes are what
              git's combined diff, the one the artifact shows, would have printed.
  SOURCE / ARTIFACT / NOTE  the files written.
  MASKED      replacements made per class, what the second scan still found (residue), and
              whether the scan saw every planted sample.
  NEXT        two commands, in the order /fresh-eyes-close runs them: q4 on the note and
              each --include'd file (check 1), then the producer's read-only probe on the
              source and artifact (check 2).

EXIT
  0  the inputs written, with at least one commit that names the goal in its subject and
     changes a file outside the agent-state directory, or one --include'd file
  5  the inputs written, but no commit names the goal in its subject, or none that does
     changes a file outside the agent-state directory, and nothing was --include'd, so the
     artifact holds the outcome_note alone. A decision goal can be like that legitimately; the code says so instead of
     reaching for some other commit.
  3  no live goal record for that id
  4  --repo is not a readable git checkout
  2  usage, including an --include file that cannot be read
  6  the inputs written but they did not scan clean after masking, or the scan missed a
     planted sample
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
# Where agent state lives is the framework's constant, never a literal path
# (agent-dir-resolution.md). The functions read it at call time, so a test can patch it.
from _paths import AGENTS_PARENT_DIR  # noqa: E402

EXIT_OK, EXIT_USAGE, EXIT_NO_GOAL, EXIT_NO_REPO, EXIT_NO_COMMIT, EXIT_LEAK = 0, 2, 3, 4, 5, 6

#: Goal ids as the stores write them, including a lettered sub-goal (-a). Checked
#: before the id reaches a regex, so a malformed argument fails as usage, not as a search.
GOAL_ID_RE = re.compile(r"^g-\d+-\d+(?:-[a-z])?$")
#: A diff header line naming the before and after blobs, for example "index 19d155f..3b8a8e4 100644".
INDEX_LINE_RE = re.compile(r"^index [0-9a-f]{7,}\.\.[0-9a-f]{7,}(?: \d{6})?$")
#: The artifact's size caps (WHAT IT LEAVES OUT). Both stay under 1,000,000: the artifact
#: prints them, and seven digits in a row read as a git sha to the id regex check 2 diffs
#: with (goal_close_risk_tier.named_entities).
COMMIT_CAP, ARTIFACT_CAP = 250_000, 900_000
#: Bytes held back for the cut and closing lines, so the artifact stays inside ARTIFACT_CAP,
#: and the least room a commit is shown in, so a shown commit always carries its header.
CUT_RESERVE, MIN_ROOM = 1_000, 1_000


def _load(name: str, filename: str):
    """A sibling script loaded by path (the filenames are hyphenated), cached so each keeps
    ONE definition: the gate's goal lookup and the reachability verdicts are reused, never
    re-implemented here."""
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_goal(goal_id: str) -> dict:
    """The live goal record through close-review-gate.py's lookup, or {} when none."""
    return _load("close_review_gate", "close-review-gate.py").load_goal(goal_id, "world")


def _reach():
    return _load("commit_reachability", "commit-reachability.py")


def _git(repo: str, *args: str, timeout: int = 120) -> tuple[int, str]:
    """(rc, stdout) of one git call. Decoded as UTF-8 with replacement, because commit
    messages and diffs carry arbitrary bytes and a locale decode error would read as a
    failed probe. rc -1 means git could not run at all."""
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return p.returncode, p.stdout


def _git_capped(repo: str, cap: int, *args: str, timeout: int = 120) -> tuple[int, str, int]:
    """(rc, the first `cap` bytes of stdout decoded as _git decodes them, the count of bytes
    after those) of one git call. Read in pieces, so a diff is never held whole however
    large it is. rc -1 means git could not run, or ran past the timeout and was killed."""
    try:
        p = subprocess.Popen(["git", "-C", repo, *args], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    except OSError:
        return -1, "", 0
    killed = threading.Event()

    def kill():
        killed.set()
        p.kill()

    timer = threading.Timer(timeout, kill)
    timer.start()
    kept, past = bytearray(), 0
    try:
        while True:
            chunk = p.stdout.read(65536)
            if not chunk:
                break
            keep = chunk[:max(0, cap - len(kept))]
            kept += keep
            past += len(chunk) - len(keep)
        rc = p.wait()
    finally:
        timer.cancel()
        p.stdout.close()
    # The timer can fire in the instant after git exits and before it is cancelled. That
    # kill hit nothing, so only a kill that ended git, with a nonzero rc, is a timeout.
    rc = -1 if killed.is_set() and rc != 0 else rc
    return rc, kept.decode("utf-8", errors="replace"), past


def names_goal(text: str, goal_id: str) -> bool:
    """True when `text` names exactly this goal id: not a longer id that starts with it
    (g-375-1 in g-375-10) and not a lettered sub-goal (g-377-50 in g-377-50-a)."""
    return re.search(rf"(?<![\w-]){re.escape(goal_id)}(?![\w-])", text) is not None


def find_commits(repo: str, goal_id: str) -> tuple[list[dict], list[dict]] | None:
    """(own, cites): the commits whose subject names the goal, oldest first, and those
    that name it only in the body. None when the log cannot be read.

    Records end in NUL (-z) because git refuses a NUL in a commit message and allows every
    other control byte, so a 0x1e or 0x1f delimiter inside a message could split a record
    and drop or demote a commit. Inside a record, %s is the whole first paragraph on one
    line, so the first two newlines end the sha and the subject."""
    rc, out = _git(repo, "log", "--exclude=refs/stash", "--all", "-z", "-E",
                   f"--grep={goal_id}([^0-9]|$)", "--format=%H%n%s%n%b")
    if rc != 0:
        return None
    own, cites = [], []
    for rec in out.split("\0"):
        sha, _, rest = rec.lstrip("\n").partition("\n")
        subject, _, body = rest.partition("\n")
        if not sha.strip():
            continue
        row = {"sha": sha.strip(), "subject": subject}
        if names_goal(subject, goal_id):
            own.append(row)
        elif names_goal(body, goal_id):
            cites.append(row)
    own.reverse()  # git log lists newest first; the artifact reads in commit order
    cites.reverse()
    return own, cites


def agent_state_split(repo: str, sha: str) -> tuple[list[str], list[str]] | None:
    """(under, outside): the files one commit changes under the agent-state directory and
    outside it. A merge is read against its first parent, so it lists the files it brought
    in, and a root commit lists all of its own. None for the legacy empty AGENTS_PARENT_DIR,
    where no prefix separates agent state from the rest, and when git cannot say; either
    way the commit is then shown whole, as before agent state was left out."""
    if not AGENTS_PARENT_DIR:
        return None
    rc, out = _git(repo, "show", "--format=", "--name-only", "-z",
                   "--diff-merges=first-parent", sha)
    if rc != 0:
        return None
    prefix = f"{AGENTS_PARENT_DIR}/"
    files = [f for f in out.split("\0") if f]
    return ([f for f in files if f.startswith(prefix)],
            [f for f in files if not f.startswith(prefix)])


def patch_equivalent_on_target(repo: str, sha: str, target: str) -> str:
    """'yes' when git cherry finds a commit on the target with this commit's patch (a
    worker-ref carry lands the same change under a new sha, guard-3541), 'no' when it finds
    none, 'unknown' when it cannot say. Only cherry's line for THIS sha counts: on a merge,
    `sha^..sha` also reaches the commits the second parent brought in, and cherry lists
    those while skipping the merge itself; on a root commit `sha^` does not exist."""
    rc, out = _git(repo, "cherry", target, sha, f"{sha}^")
    if rc != 0:
        return "unknown"
    for ln in out.splitlines():
        sign, _, listed = ln.strip().partition(" ")
        if listed.startswith(sha):
            return "yes" if sign == "-" else "no" if sign == "+" else "unknown"
    return "unknown"


def content_on_target(repo: str, sha: str, target: str) -> str:
    """Whether what this commit changed is on the target by content, the check
    /fresh-eyes-close ran by hand after a cherry "no": a carry may merge or adjust hunks, so
    no single commit on the target carries the same patch (guard-3541, guard-4009).
    Compares, file by file, how many copies of each non-blank line, stripped, the commit's
    parent, the commit and the target hold. A line the file already held is no evidence that
    the commit arrived (`return None`, `fi`), so an added line counts as found only for the
    copies the target holds beyond the parent's, and a removed line only for the copies gone
    from the target. 'present' when every changed line is found; 'partial k/n' when only some
    are; 'absent' when none are; 'unknown' for a merge, a root commit, a commit that changes
    no line this way (blank lines, indentation, a move within a file), or when git cannot
    say. Files under the agent-state directory and binary files are skipped."""
    rc, parents = _git(repo, "rev-list", "--parents", "-n", "1", sha)
    if rc != 0 or len(parents.split()) != 2:
        return "unknown"
    rc, out = _git(repo, "diff-tree", "-r", "-z", "--no-commit-id", "--no-renames", "--numstat", sha)
    if rc != 0 or _git(repo, "rev-parse", "--verify", "--quiet", f"{target}^{{commit}}")[0] != 0:
        return "unknown"
    prefix = f"{AGENTS_PARENT_DIR}/" if AGENTS_PARENT_DIR else None
    total = found = 0
    for rec in filter(None, out.split("\0")):
        plus, _minus, path = rec.split("\t", 2)
        if plus == "-" or (prefix and path.startswith(prefix)):
            continue
        copies = []
        for rev in (f"{sha}^", sha, target):
            rc, text = _git(repo, "show", f"{rev}:{path}")
            copies.append(Counter(t.strip() for t in text.splitlines() if t.strip())
                          if rc == 0 else None)
        before, after, have = (c or Counter() for c in copies)
        # The target lacks a file the commit kept: nothing arrived, its removals included.
        missing = copies[2] is None and copies[1] is not None
        for line in before.keys() | after.keys():
            want = after[line] - before[line]
            got = have[line] - before[line]
            total += abs(want)
            if want and not missing:
                found += max(0, min(want, got) if want > 0 else min(-want, -got))
    if not total:
        return "unknown"
    return "present" if found == total else "absent" if found == 0 else f"partial {found}/{total}"


def on_closer_head(repo: str, sha: str) -> str:
    """'yes' when the commit is in this clone's HEAD, which the close's own push phase sends
    (a close-time review runs before that phase, guard-3541); 'no' or 'unknown'."""
    rc, _ = _git(repo, "merge-base", "--is-ancestor", sha, "HEAD")
    return "yes" if rc == 0 else "no" if rc == 1 else "unknown"


def delivery(repo: str, sha: str, target: str) -> dict:
    """The reachability verdict for one sha. When not LANDED: the patch-equivalence check,
    and when that finds no equivalent, the content check and whether the closer's HEAD has it."""
    reach = _reach()
    t = reach.triage(repo=repo, sha=sha, target_ref=target, do_fetch=False)
    row = {"verdict": t.get("verdict"), "landing_path": t.get("landing_path") or ""}
    if row["verdict"] != reach.LANDED:
        row["patch_equivalent_on_target"] = patch_equivalent_on_target(repo, sha, target)
        if row["patch_equivalent_on_target"] != "yes":
            row["content_on_target"] = content_on_target(repo, sha, target)
            row["on_closer_head"] = on_closer_head(repo, sha)
    return row


def refresh(repo: str) -> list[str]:
    """Fetch the target branches and mirror the worker refs, the two fetches the delivery
    probe needs. Returns the failures, said aloud by the caller, never fatal: the objects
    may already be here, and the verdicts say INCONCLUSIVE where they are not."""
    failed = []
    rc, _ = _git(repo, "fetch", "--quiet", "--prune", "origin",
                 "+refs/heads/*:refs/remotes/origin/*", timeout=180)
    if rc != 0:
        failed.append("target branches")
    ok, _detail = _reach().fetch_worker_refs(repo, "origin", "workers")
    if not ok:
        failed.append("worker refs")
    return failed


def source_text(goal: dict) -> str:
    """The goal's own text only. Its id stays out: close-review-verdict.py exempts the goal's
    id on the artifact side (self_reference) but not on the source side, so an id this file
    added would read as missing from an artifact that never names it."""
    v = goal.get("verification") or {}
    lines = [f"TITLE: {goal.get('title') or ''}", "",
             "DESCRIPTION:", str(goal.get("description") or ""), "", "VERIFICATION OUTCOMES:"]
    lines += [f"- {o}" for o in (v.get("outcomes") or [])]
    lines += ["", "VERIFICATION CHECKS:"]
    lines += [f"- {c}" for c in (v.get("checks") or [])]
    return "\n".join(lines) + "\n"


class Masker:
    """One replacement mapping for every file of a review (): an identifier learned
    in any input is replaced in all of them, so the source and the artifact stay comparable
    and the entity sets a verdict stores recompute from these files. Masked: --mask-literal
    strings; the goal record's *_sid values and their 8-hex prefixes; uuids and 10+ digit
    runs (the shapes goal_close_risk_tier already blanks) and bare 32-hex ids; emails; the
    value after "hostname";
    and the 8-hex id after "Body", "sid" or "session". Commit shas are evidence and stay.
    Every class prints as <class-N>, which the entity regex does not read."""

    _MENTION_RE = re.compile(r"\b(?:Body|sid|SID|session)[\s=:#\"'-]{1,5}([0-9a-f]{8})(?![0-9a-f])")
    # A host named in a signature line (_body_stamp.py writes them), or any "hostname x"
    # whose x holds a digit: a bare hyphenated word after "hostname" is ordinary prose.
    _SIGNED_HOST_RE = re.compile(r"Auto-signed:[^\n]*?\bhostname ([A-Za-z0-9][\w.-]*[A-Za-z0-9])")
    _HOST_RE = re.compile(r"\bhostname\b[\"'`]?[\s:=]{1,3}[\"'`(]?"
                          r"((?=[\w.-]*\d)[A-Za-z][\w.-]*[A-Za-z0-9])")
    # A dashless uuid: the 32-hex form of a session or account id. A git sha is 40.
    _HEX32_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32}(?![0-9A-Za-z])")
    # The local part starts alphanumeric, so a diff's "+@pytest.mark" is not read as an email.
    _EMAIL_RE = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
    CLASSES = ("literal", "sid", "body", "box", "uuid", "email", "num")

    def __init__(self, sids=(), literals=(), keep_shas=()):
        self.keep = [s.lower() for s in keep_shas]
        self.sids = [s for s in sids if s]
        self.literals = [t for t in literals if t]
        self.map: dict[tuple[str, str], str] = {}
        self.counts: Counter = Counter()

    def _token(self, cls: str, value: str) -> str:
        key = (cls, value.lower())
        if key not in self.map:
            self.map[key] = f"<{cls}-{1 + sum(1 for c, _ in self.map if c == cls)}>"
        return self.map[key]

    def _is_sha(self, value: str) -> bool:
        return any(s.startswith(value.lower()) for s in self.keep)

    def _shapes(self):
        """(class, regex, group) for the shape-matched classes, in the order applied. A uuid
        and a digit run share one regex in goal_close_risk_tier and are told apart here."""
        opaque = _load("goal_close_risk_tier", "goal_close_risk_tier.py")._OPAQUE_ID_RE
        return (("uuid", opaque, 0), ("uuid", self._HEX32_RE, 0), ("email", self._EMAIL_RE, 0),
                ("body", self._MENTION_RE, 1), ("box", self._SIGNED_HOST_RE, 1),
                ("box", self._HOST_RE, 1))

    def _found(self, text: str):
        """(class, value) for every shape match in text, skipping a commit sha and a date read
        as a session id."""
        for cls, rx, group in self._shapes():
            for m in rx.finditer(text):
                value = m.group(group)
                if cls == "uuid" and value.isdigit():
                    cls_now = "num"
                else:
                    cls_now = cls
                if cls_now in ("body", "uuid") and self._is_sha(value):
                    continue
                if cls_now == "body" and re.fullmatch(r"20\d{6}", value):
                    continue  # "session 20261225" is a date, and it recurs in message ids
                yield cls_now, value

    def learn(self, *texts: str) -> None:
        """Assign tokens over all the texts first, so a value one text only names bare is
        still masked there when another text says what it is."""
        for value in self.literals:
            self._token("literal", value)
        for sid in self.sids:
            self._token("sid", sid)
        for text in texts:
            for cls, value in self._found(text):
                if not any(value.lower() == s.lower()[:len(value)] for s in self.sids):
                    self._token(cls, value)

    def _patterns(self):
        """(class, token, regex) for every learned value, longest first, so a whole uuid goes
        before the 8-hex prefix inside it."""
        out = []
        for (cls, value), token in self.map.items():
            if cls == "literal":
                rx = re.escape(value)
            elif cls in ("uuid", "num"):
                rx = rf"(?<![0-9A-Za-z]){re.escape(value)}(?![0-9A-Za-z])"
            elif cls == "email":
                rx = re.escape(value)
            elif cls == "box":
                rx = rf"(?<![\w.-]){re.escape(value)}(?![\w-])"
            else:  # sid and body ids
                rx = rf"(?<![0-9a-fA-F]){re.escape(value)}(?![0-9a-fA-F])"
            out.append((cls, token, re.compile(rx, re.IGNORECASE), len(value)))
            if (cls == "sid" and len(value) > 8 and re.fullmatch(r"[0-9a-f]{8}", value[:8])
                    and not self._is_sha(value[:8])):
                short = rf"(?<![0-9a-fA-F]){re.escape(value[:8])}(?![0-9a-fA-F])"
                out.append((cls, token, re.compile(short, re.IGNORECASE), 8))
        return [p[:3] for p in sorted(out, key=lambda p: -p[3])]

    def mask(self, text: str) -> str:
        for cls, token, rx in self._patterns():
            text, n = rx.subn(token, text)
            self.counts[cls] += n
        return text

    def residue(self, text: str) -> Counter:
        """Per class, what a second pass over a masked text still finds: learned values plus
        the shape classes. Zero everywhere is the only clean result."""
        left: Counter = Counter()
        for cls, _token, rx in self._patterns():
            left[cls] += len(rx.findall(text))
        for cls, _value in self._found(text):
            left[cls] += 1
        return +left

    def control(self) -> list[str]:
        """Classes the scan fails to see in a planted sample. A blind scanner would report
        every file clean, so residue counts mean nothing unless this list is empty."""
        sample = ("uuid 0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9 mail probe@example.invalid "
                  "Body 0a1b2c3d hostname probe-box-1 run 123456789012")
        seen = {cls for cls, _ in self._found(sample)}
        return [c for c in ("uuid", "email", "body", "box", "num") if c not in seen]


def goal_sids(goal: dict) -> list[str]:
    """Every *_sid value on the goal record that reads as a session id (8+ characters with a
    digit): the sessions that claimed, ran and closed it."""
    values = (str(v or "") for k, v in goal.items() if k.endswith("_sid"))
    return sorted({v for v in values if len(v) >= 8 and re.search(r"\d", v)})


def stored_identifiers(text: str, sids=()) -> Counter:
    """The classes a STORED verdict must not carry: the goal's own session ids (whole, or
    their 8-hex prefix), uuids, emails and 10+ digit runs. Host names and other 8-hex words
    are not here: a reviewer's own evidence carries short shas and machine names."""
    found: Counter = Counter(cls for cls, _value in Masker()._found(text)
                             if cls in ("uuid", "email", "num"))
    for sid in sids:
        needle = sid[:8] if re.fullmatch(r"[0-9a-fA-F]{8}", sid[:8]) else sid
        rx = rf"(?<![0-9a-fA-F]){re.escape(needle)}(?![0-9a-fA-F])"
        found["sid"] += len(re.findall(rx, text, re.IGNORECASE))
    return +found


def include_path(path: str) -> Path:
    """Where one --include file is, as an absolute path, so the printed q4 command reads it
    from any directory. A world/ or meta/ path resolves through _paths, the way an
    outcome_note names it; anything else is taken as given."""
    p = Path(path)
    if not p.is_absolute() and path.split("/", 1)[0] in ("world", "meta"):
        from _paths import resolve_file_path  # type: ignore
        p = resolve_file_path(path)
    return p.absolute()


def include_label(p: Path) -> str:
    """How the artifact names one --include file: by where it lives, never by the path it was
    typed as. world/<rel> and meta/<rel> under those roots, the repo-relative path for a file
    in this checkout, and the file name alone for anything else, which takes in every file
    under the agent-state directory. A scratch file sits under a directory named for its
    session id, and close-review-verdict.py reads the artifact for named entities, so a label
    that carried the path put the id's hex groups into a verdict filed in the world store
    (g-115-15810, guard-7841). The path is judged resolved, so a world/ argument that climbs
    out of its root is judged where it lands."""
    import _paths  # type: ignore  # read at call time, so a test can patch the roots
    real = p.resolve()

    def inside(root) -> str:
        try:
            return real.relative_to(Path(root).resolve()).as_posix() if root else ""
        except ValueError:
            return ""

    for prefix, root in (("world", _paths.WORLD_DIR), ("meta", _paths.META_DIR)):
        rel = inside(root)
        if rel:
            return f"{prefix}/{rel}"
    rel = "" if _paths.is_under_agent_dir(real) else inside(_paths.PROJECT_ROOT)
    return rel or real.name


def artifact_text(repo: str, goal_id: str, goal: dict, own: list[dict],
                  includes: list[tuple[str, str]] = (), no_deliverable: int = 0
                  ) -> tuple[str, list[str]]:
    """The artifact, and the LEFT OUT lines for main to print. `own` holds the commits to
    show, oldest first; `no_deliverable` counts the own commits left out for changing
    nothing outside the agent-state directory."""
    parts = [f"OUTCOME NOTE of {goal_id}:", str(goal.get("outcome_note") or "(none)"), ""]
    for label, text in includes:
        parts += [f"INCLUDED FILE {label}:", text, ""]
    parts += [f"COMMITS WHOSE SUBJECT NAMES {goal_id}: {len(own)}"
              + (f" (and {no_deliverable} with no change outside {AGENTS_PARENT_DIR}/, left out)"
                 if no_deliverable else "")]
    used = sum(len(p.encode("utf-8")) + 1 for p in parts)  # each part ends in a newline
    left_out, unshown = [], 0
    for c in own:
        room = min(COMMIT_CAP, ARTIFACT_CAP - used - CUT_RESERVE)
        if unshown or room < MIN_ROOM:
            unshown += 1
            continue
        sha = c["sha"]
        spec = ("--", f":(top,exclude){AGENTS_PARENT_DIR}/") if c.get("state_files") else ()
        rc, out, past = _git_capped(repo, room, "show", "--no-color",
                                    "--format=commit %H%n%n%B", "--patch", sha, *spec)
        if rc == 0 and not out and not past:
            # Under a pathspec git prints nothing at all for a merge it reads as unchanged
            # against one parent, such as a no-ff merge of a branch cut from the target's
            # tip. The header and message then stand alone.
            rc, out, past = _git_capped(repo, room, "show", "--no-color",
                                        "--format=commit %H%n%n%B", "--no-patch", sha)
        # A diff's "index <blob>..<blob>" lines carry blob hashes, which the fidelity check
        # reads as invented commit ids; they tell a reviewer nothing, so they are dropped.
        text = "\n".join(ln for ln in out.splitlines() if not INDEX_LINE_RE.match(ln))
        if rc != 0:
            text = f"commit {sha}\n(git show failed rc={rc})"
        elif past or len(text.encode("utf-8")) > room:
            # Cut again on the text: a byte git printed that is not UTF-8 decodes to a
            # three-byte replacement character, which can grow the text past the room.
            text = (text.encode("utf-8")[:room].decode("utf-8", errors="ignore")
                    + f"\n[close-review-inputs: diff cut at {room} bytes; git show prints "
                    f"this commit whole]")
        parts += ["", text]
        used += len(text.encode("utf-8")) + 2
        if spec:
            rc, _out, size = _git_capped(repo, 0, "show", "--no-color", "--format=",
                                         "--patch", sha, "--", f":(top){AGENTS_PARENT_DIR}/")
            if rc != 0:
                left_out.append(f"LEFT OUT {sha[:12]} {c['state_files']} file(s) under "
                                f"{AGENTS_PARENT_DIR}/, size unread (git show rc={rc})")
            elif size:
                left_out.append(f"LEFT OUT {sha[:12]} {c['state_files']} file(s), {size} "
                                f"bytes under {AGENTS_PARENT_DIR}/")
    if unshown:
        parts += ["", f"[close-review-inputs: the artifact reached its {ARTIFACT_CAP}-byte "
                      f"cap; {unshown} more commit(s) naming {goal_id} are not shown. The "
                      f"COMMIT lines list them.]"]
    return "\n".join(parts) + "\n", left_out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Build a close review's --source-file and --artifact-file, and the "
                    "outcome_note its q4 sample reads, from the goal record and its commits, "
                    "and print each commit's delivery verdict. Read-only: writes the input "
                    "files and no verdict.")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--out-dir", required=True, help="where the input files are written")
    ap.add_argument("--repo", default=str(SCRIPT_DIR.parent.parent),
                    help="the clone holding the goal's commits (default: this checkout)")
    ap.add_argument("--target-ref", default="origin/main")
    ap.add_argument("--no-fetch", action="store_true",
                    help="skip refreshing the target and worker refs (offline or just fetched)")
    ap.add_argument("--include", action="append", default=[], metavar="PATH",
                    help="a deliverable no commit carries (a world tree node, say), added to "
                         "the artifact verbatim and to the q4 command; world/ and meta/ paths "
                         "resolve on this box. The artifact names the file by where it lives "
                         "(world/<rel>, a repo-relative path, else its file name), never by "
                         "the path typed")
    ap.add_argument("--no-mask", action="store_true",
                    help="write the inputs unmasked (default: identifiers are masked, see Masker)")
    ap.add_argument("--mask-literal", action="append", default=[], metavar="TEXT",
                    help="one more string to mask in every input, such as a resource id or a "
                         "machine name the shape rules do not know")
    args = ap.parse_args(argv)

    gid = args.goal.strip()
    if not GOAL_ID_RE.match(gid):
        print(f"close-review-inputs: not a goal id: {gid!r}", file=sys.stderr)
        return EXIT_USAGE
    rc, _ = _git(args.repo, "rev-parse", "--git-dir")
    if rc != 0:
        print(f"close-review-inputs: not a readable git checkout: {args.repo}", file=sys.stderr)
        return EXIT_NO_REPO
    goal = load_goal(gid)
    if not goal:
        print(f"close-review-inputs: no live goal record for {gid}", file=sys.stderr)
        return EXIT_NO_GOAL
    includes, include_paths = [], []
    for path in args.include:
        try:
            p = include_path(path)
            body = p.read_text(encoding="utf-8", errors="replace")
            includes.append((include_label(p), body))
        except (OSError, RuntimeError) as exc:
            print(f"close-review-inputs: cannot read --include {path}: {exc}", file=sys.stderr)
            return EXIT_USAGE
        include_paths.append(p)

    if args.no_fetch:
        print("FETCH skipped (--no-fetch): verdicts read the refs as they are in this clone")
    else:
        failed = refresh(args.repo)
        print("FETCH ok" if not failed else
              f"FETCH FAILED for {' and '.join(failed)}: a verdict below may read stale refs")

    found = find_commits(args.repo, gid)
    if found is None:
        print(f"close-review-inputs: git log failed in {args.repo}", file=sys.stderr)
        return EXIT_NO_REPO
    own, cites = found
    deliverable = []
    for c in own:
        d = delivery(args.repo, c["sha"], args.target_ref)
        extra = (f" patch-equivalent-on-target={d['patch_equivalent_on_target']}"
                 if "patch_equivalent_on_target" in d else "")
        if "content_on_target" in d:
            extra += (f" content-on-target={d['content_on_target'].replace(' ', ':')}"
                      f" on-closer-head={d['on_closer_head']}")
        split = agent_state_split(args.repo, c["sha"])
        c["state_files"] = len(split[0]) if split else 0
        if split is not None and not split[1]:  # no path outside the agent-state directory
            extra += (f" state-only ({len(split[0])} file(s), all under {AGENTS_PARENT_DIR}/):"
                      if split[0] else " changes no file:") + " left out of the artifact"
        else:
            deliverable.append(c)
        print(f"COMMIT {c['sha'][:12]} {d['verdict']}{extra} | {c['subject'][:100]}")
        if "content_on_target" in d and d["landing_path"]:
            print(f"  landing path: {d['landing_path']}")
    # One line per distinct subject: a recurring goal that cites this one in every cycle's
    # commit body would otherwise print a line per cycle (44 for  on 2026-10-04).
    by_subject: dict[str, list[str]] = {}
    for c in cites:
        by_subject.setdefault(c["subject"], []).append(c["sha"])
    for subject, shas in by_subject.items():
        print(f"CITES  {len(shas)} commit(s), newest {shas[-1][:12]}, name {gid} only in the "
              f"body, left out of the artifact | {subject[:100]}")

    crumb = str(goal.get("commit_sha") or "").strip()
    if crumb:
        rc, subject = _git(args.repo, "log", "-1", "--format=%s", crumb)
        if rc != 0:
            print(f"BREADCRUMB commit_sha={crumb[:12]} is not a commit in this clone")
        else:
            d = delivery(args.repo, crumb, args.target_ref)
            print(f"BREADCRUMB commit_sha={crumb[:12]} {d['verdict']} "
                  f"subject-names-goal={names_goal(subject, gid)} (the closer's HEAD at "
                  f"close, not necessarily this goal's commit) | {subject.strip()[:100]}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src, art = out_dir / f"{gid}-source.txt", out_dir / f"{gid}-artifact.txt"
    note = out_dir / f"{gid}-note.txt"
    text, left_out = artifact_text(args.repo, gid, goal, deliverable, includes,
                                   len(own) - len(deliverable))
    # The note with no header line: q4 reads a run of non-blank lines as one claim, so a
    # header naming the goal would lend the note's first paragraph a token it never carried.
    bodies = {src: source_text(goal), art: text,
              note: str(goal.get("outcome_note") or "").rstrip("\n") + "\n"}
    masker = None
    if not args.no_mask:
        masker = Masker(sids=goal_sids(goal), literals=args.mask_literal,
                        keep_shas=[c["sha"] for c in own + cites] + [crumb])
        masker.learn(*bodies.values())
        bodies = {path: masker.mask(body) for path, body in bodies.items()}
    for path, body in bodies.items():
        path.write_text(body, encoding="utf-8")
    for line in left_out:
        print(line)
    print(f"SOURCE {src}")
    print(f"ARTIFACT {art}")
    print(f"NOTE {note}")
    leaked = False
    if masker is None:
        print("MASKED off (--no-mask): the inputs carry whatever identifiers the goal holds")
    else:
        left = Counter()
        for path in bodies:
            left += masker.residue(path.read_text(encoding="utf-8"))
        blind = masker.control()
        leaked = bool(left) or bool(blind)
        counts = " ".join(f"{c}={masker.counts[c]}" for c in Masker.CLASSES)
        print(f"MASKED {counts} | residue {sum(left.values())}"
              + (f" ({', '.join(f'{c}={n}' for c, n in sorted(left.items()))})" if left else "")
              + f" | scan control {'BLIND for ' + ','.join(blind) if blind else 'ok'}")
        if leaked:
            print("close-review-inputs: the masked inputs did not scan clean; do not hand them "
                  "to the verdict producer", file=sys.stderr)
    # The queue's definition of whose work this is, so the NEXT line names the same closer
    # the review request row does.
    closer = (_load("close_review_queue", "close-review-queue.py").executor_of(goal)
              or "<the closer>")
    q4_artifacts = " ".join(f"--artifact {p}" for p in (note, *include_paths))
    print(f"NEXT bash core/scripts/q4-provenance-sample.sh --goal {gid} {q4_artifacts} "
          f"--source-file {src} --json")
    print(f"NEXT py -3 core/scripts/close-review-verdict.py --goal {gid} --reviewer <you> "
          f"--closer {closer} --source-file {src} --artifact-file {art}")
    if not deliverable and not includes:
        state = (f", except {len(own)} commit(s) with no change outside {AGENTS_PARENT_DIR}/, "
                 f"which deliver nothing," if own else "")
        print(f"NO COMMIT names {gid} in its subject{state} and nothing was --include'd: the "
              f"artifact holds the outcome_note only. Do not substitute another commit. Pass "
              f"the deliverable with --include if it lives outside the repo (a tree node, "
              f"say), or add the goal's own commits by hand if they exist under another "
              f"subject.")
        return EXIT_LEAK if leaked else EXIT_NO_COMMIT
    return EXIT_LEAK if leaked else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
