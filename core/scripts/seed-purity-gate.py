#!/usr/bin/env python3
"""seed-purity-gate.py -- a plant may not leave MORE domain vocabulary in the seed than it found.

WHY. The seed is meant to be sterile: a framework any domain can grow from. The older domain
checks all read the SOURCE before the transforms (seed-preflight's project-term sweep), skip
the source deployment's own id, honor the in-file exemption marker and match case-sensitively,
so none of them measured what actually lands in the destination. Measured on the staging seed
(2026-12-10): the source-side sweep said CLEAN while the planted tree held well over a thousand
mentions of the source deployment's own id, and that count grew at nearly every promotion.

WHAT. This gate reads the destination tree exactly as `git add -A` is about to stage it, and the
destination's own HEAD, counts every domain term in both, and BLOCKS the plant when any term's
total rises. It is a ratchet with no stored baseline: HEAD is the baseline. The backlog already
in the seed is tolerated and every cleanup lowers the bar for the next plant, while each new
mention fails the plant that would have carried it.
  - every file is read whole, binary or not; there is no extension list and no binary skip. A
    file holding a NUL byte is also read as UTF-16 in both byte orders, as the confidentiality
    scan reads it, so neither a UTF-16 text file nor a NUL byte that makes a file look binary
    hides a mention
  - a file's path counts as well as its text: a term in a file or directory name ships too
  - the in-file exemption marker is NOT read: an exempt file still ships, so it still counts
  - matching is whole-word (a stem excepted, below) and ignores ASCII case, except for a term whose
    lowercase form is ordinary code, which counts only as spelled: a Python keyword (the
    blocklist names a cloud product spelled like one, and every Python file would otherwise
    count it), and a term the blocklist names on a `# seed-purity-gate: keep-case <term>` line
    (its lowercase form is an identifier the framework's own code hands to a library, so each
    new test of that code would otherwise count)
  - a multi-word term matches across whatever renders as the space between its words: spaces and
    tabs, any Unicode space or zero-width character, an HTML space entity, and one line break (LF,
    CRLF or a bare CR: hard-wrapped text splits terms), with a hyphen before it or a comment or quote
    opener (#, //, --, ;, %, *, >) after it; emphasis marks (* _ ~ `) around a word do not hide it. A blank line ends the
    phrase: two words in different paragraphs are not the term
  - a file `git add -A` will not restage (a skip-worktree entry of a sparse checkout, or an
    assume-unchanged one) is counted from the index, because the index's copy is what the commit
    keeps, whatever is on disk
  - the two files that NAME the vocabulary so they can scrub or block it are not counted
    (VOCABULARY_FILES): the blocklist and the seed manifest

TERMS, DERIVED AT RUN TIME, so this file types none of them:
  static      the SOURCE's core/config/domain-term-blocklist.txt
  name        each deployment the registry declares public (`public_name: true`), from the
              SOURCE registry, the planted tree's, and every version the baseline commit's history
              holds (a plant, or an ordinary commit before it, that deletes an entry only the
              destination had must not stop its name being counted on both sides): the entry's
              file stem and its
              environment_id. That includes the source deployment's OWN id, the one the
              source-side sweep has to skip. An entry without `public_name` is not counted
              here: the confidentiality scan runs first and refuses it outright, and this
              report would otherwise print a protected name.
  stem        a first hyphen-segment (4+ chars) that two or more static terms share AND that
              opens a public deployment name: the brand both lists already spell out. A stem
              is matched anywhere, even inside a longer token, because a brand glues itself into
              identifiers and variable names (the same reason the confidentiality scan matches
              owner terms without a word boundary). A static term spelled like the stem folds
              into it, so the blocklist naming the bare brand never narrows it to whole words.

BASELINE. The destination's HEAD, or the commit --baseline REV names. promote-to-upstream.sh --pr
passes the commit its PR branch forked from: a re-used branch may hold commits that never went
through a plant, and with HEAD as the baseline their mentions would be tolerated as backlog.

EXIT CODES (BLOCKED is told apart from COULD-NOT-RUN, as in the confidentiality scan)
  0  PASS           no term grew; or there is no baseline yet (NO BASELINE, said loudly,
                    never silently): the destination has no commit, or the baseline never
                    received a plant (neither it nor any commit before it holds PLANT_MARKER,
                    the plant engine every seed carries; a baseline that lost the marker after a
                    plant is still a baseline). Then this plant's counts become the baseline the next plant is
                    held to. seed-transplant's --fresh-git always lands here, because it wipes
                    the history: it is for a brand-new seed only, never an existing one.
  3  BLOCKED        at least one term's total grew; the report names the files that grew
  4  COULD-NOT-RUN  the verdict is unknown: not a git repository root, an unreadable or empty
                    blocklist, a keep-case line naming a term the blocklist does not list,
                    a missing or unlistable source registry, an unreadable registry entry or
                    file, a --baseline that names no commit, a shallow clone (its cut history
                    can show neither that the baseline was never planted nor every name its
                    registry declared), a planted tree with no file in it, any unexpected error
  2  usage
seed-purity-gate.sh --gate maps 0 -> 0, 3 -> 14 and every other code -> 15, the codes
seed-transplant.sh documents.

NO BYPASS. No flag downgrades growth. A plant that must add a mention pays for it: remove an old
one, add a seed-manifest transform that scrubs it, or keep the file out of the seed.

SELF-HOSTING. This file ships in the seed and is counted by itself, so it names no domain term.
"""
from __future__ import annotations

import argparse
import keyword
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _domain_terms import BLOCKLIST_REL, REGISTRY_REL, static_terms  # noqa: E402
from _peer_registry import GENERIC_ENV_ENTRY  # noqa: E402

EXIT_PASS, EXIT_USAGE, EXIT_BLOCKED, EXIT_CANNOT = 0, 2, 3, 4
VOCABULARY_FILES = frozenset({BLOCKLIST_REL.as_posix(), "core/config/seed-manifest.yaml"})
MIN_STEM_LEN = 4
FILES_LISTED_PER_TERM = 15
PLANT_MARKER = "core/scripts/seed-transplant.sh"   # the plant engine: every tree a plant reached has it
_BOUNDARY = rb"0-9A-Za-z_"   # grep -w's word characters
# Between a multi-word term's words: whatever renders as the space between two words, and at most
# one line break, so words in two paragraphs never make the phrase. Every run here can split only one
# way (no run of spaces sits beside another), so a long run backtracks in linear time, never worse.
_HSPACE = (rb"(?:[ \t\f\v]"
           rb"|\xc2\xa0|\xe1\x9a\x80|\xe2\x80[\x80-\x8d\xaf]|\xe2\x81[\x9f\xa0]|\xe3\x80\x80|\xef\xbb\xbf"
           rb"|(?i:&(?:nbsp|ensp|emsp|thinsp);|&\#(?:160|x0*a0);))")   # Unicode spaces (UTF-8), zero-widths, entities
_NEWLINE = rb"(?:\r*\n|\r)"                                               # LF, CRLF, CR\r\n, an old Mac's bare CR
_LEADERS = rb"(?:(?:[\#;%*>]|//|--)" + _HSPACE + rb"*)*"                 # comment or quote openers, one mark at a time
_BREAK = rb"(?:-" + _HSPACE + rb"*)?" + _NEWLINE + _HSPACE + rb"*" + _LEADERS   # one line break, a hyphen-wrap's too
_MARK = rb"[*_~`]{0,3}"                                                  # markdown emphasis around a word
_GAP = _MARK + rb"(?:" + _HSPACE + rb"+(?:" + _BREAK + rb")?|" + _BREAK + rb")" + _MARK
KEEP_CASE_RX = re.compile(r"^\s*#\s*seed-purity-gate:\s*keep-case\s+(.+?)\s*$")   # a blocklist comment line


class GateError(Exception):
    """The verdict cannot be known: COULD-NOT-RUN, never a pass."""


class Term:
    def __init__(self, text: str, kind: str, keep_case: bool = False):
        self.text = text
        self.kind = kind
        # A term whose lowercase form is ordinary code keeps its case: a keyword-spelled one,
        # or one the blocklist marks keep-case.
        self.fold = not (keep_case or keyword.iskeyword(text.lower()))
        raw = text.encode("utf-8")
        # bytes.lower() folds ASCII only, exactly as the haystack is folded. str.lower() would also
        # fold a non-ASCII capital the haystack keeps, and the term would not match even as spelled.
        needle = raw.lower() if self.fold else raw
        self.needle = needle
        words = needle.split()
        # The cheap substring test before the regex looks for one word: a multi-word term wrapped
        # across a line is not a substring of the file as written.
        self.probe = max(words, key=len) if words else needle
        body = _GAP.join(map(re.escape, words)) if len(words) > 1 else re.escape(needle)
        self.rx = (re.compile(body) if kind == "stem" else
                   re.compile(rb"(?<![" + _BOUNDARY + rb"])" + body + rb"(?![" + _BOUNDARY + rb"])"))

    @property
    def key(self) -> str:
        return self.needle.decode("utf-8")


# ---------------------------------------------------------------- derivation
def _entry_names(where: str, entry: str, read) -> list:
    """The public names one registry entry declares, read STRICTLY: READ returns the entry's
    text, and anything that keeps it from parsing is COULD-NOT-RUN, since it would hide a name."""
    import yaml
    try:
        data = yaml.safe_load(read())
    except Exception as e:
        raise GateError(f"{where} registry entry {entry} is unreadable ({type(e).__name__})")
    if not isinstance(data, dict):
        raise GateError(f"{where} registry entry {entry} is not a mapping")
    if data.get("public_name") is not True:
        return []
    names = [entry[:-len(".yaml")]]
    env_id = data.get("environment_id")
    if isinstance(env_id, str) and env_id.strip():
        names.append(env_id.strip())
    return names


def _is_entry(name: str) -> bool:
    return name.endswith(".yaml") and name != GENERIC_ENV_ENTRY


def _public_names(reg_dir: Path, where: str, required: bool) -> list:
    """Public deployment names of one registry on disk, read STRICTLY. The shared loader in
    _peer_registry is fail-open, the right posture for routing and the wrong one for a gate:
    an entry that cannot be read hides a name, so here it is COULD-NOT-RUN. So is a directory
    that cannot be listed: pathlib's glob would answer it with no entries at all."""
    try:
        listing = sorted(os.listdir(reg_dir))
    except FileNotFoundError:
        if required:
            raise GateError(f"{where} registry directory not found: {REGISTRY_REL.as_posix()}")
        return []
    except OSError as e:
        raise GateError(f"{where} registry directory cannot be listed: {REGISTRY_REL.as_posix()} "
                        f"({type(e).__name__})")
    names = []
    for entry in filter(_is_entry, listing):
        names += _entry_names(where, entry, lambda p=reg_dir / entry: p.read_text(encoding="utf-8"))
    return names


def _public_names_at(tree: Path, commit: str) -> list:
    """Public deployment names the baseline COMMIT's registry declares, or ever declared.

    COMMIT's own tree is read STRICTLY. Every earlier version of every entry in its history is
    read too: an ordinary commit that deleted an entry (or turned its public_name off) before
    the plant must not stop the name being counted, and one tree cannot show it. An earlier
    version that does not parse is skipped, since the versions after it are read as well. A
    shallow clone cannot show its whole history, so there the names are unknowable:
    COULD-NOT-RUN."""
    prefix = REGISTRY_REL.as_posix() + "/"

    def entries_of(pairs):
        for rel, sha in pairs:
            entry = rel[len(prefix):]
            if rel.startswith(prefix) and "/" not in entry and _is_entry(entry):
                yield entry, sha

    current = list(entries_of(_tree_blobs(tree, commit, prefix)))
    names = []
    for (entry, _sha), (_rel, data) in zip(current, _read_blobs(tree, current)):
        names += _entry_names("baseline", entry, lambda d=data: d.decode("utf-8"))
    if _git(tree, "rev-parse", "--is-shallow-repository").stdout.strip() == b"true":
        raise GateError("the destination is a shallow clone, so its history cannot show every deployment "
                        "its registry declared public: fetch the full history (git fetch --unshallow)")
    # every blob any change to the registry wrote or replaced, merges included (-m)
    raw = _git(tree, "log", "-m", "--raw", "--no-abbrev", "--no-renames", "--format=", "-z",
               commit, "--", prefix).stdout.split(b"\0")
    seen, past = {sha for _, sha in current}, []
    for meta, path in zip(raw[0::2], raw[1::2]):
        fields = meta.lstrip(b"\n:").split(b" ")
        if len(fields) < 5:
            continue
        rel = path.decode("utf-8", "surrogateescape")
        for sha in fields[2:4]:
            if sha.strip(b"0") and sha not in seen:
                seen.add(sha)
                past.append((rel, sha))
    past = list(entries_of(past))
    for (entry, _sha), (_rel, data) in zip(past, _read_blobs(tree, past)):
        try:
            names += _entry_names("baseline history", entry, lambda d=data: d.decode("utf-8"))
        except GateError:
            pass
    return names


def _brand_stems(static: list, names: list) -> list:
    shared = Counter()
    for t in static:
        head, sep, _ = t.partition("-")
        if sep and len(head) >= MIN_STEM_LEN:
            shared[head.lower()] += 1
    openers = {n.lower().partition("-")[0] for n in names if "-" in n}
    return sorted(h for h, n in shared.items() if n >= 2 and h in openers)


def derive_terms(source_root, tree, baseline: str = None) -> list:
    """BASELINE, when given, is the commit the plant is compared with: its registry's public
    names count too."""
    source_root, tree = Path(source_root), Path(tree)
    try:
        static = static_terms(source_root)
        raw = (source_root / BLOCKLIST_REL).read_text(encoding="utf-8-sig", errors="replace")
    except OSError as e:
        raise GateError(f"source blocklist unreadable: {BLOCKLIST_REL.as_posix()} ({type(e).__name__})")
    if not static:
        raise GateError("the source blocklist names no term: a gate with nothing to count is not a verdict")
    keep_case = {m.group(1) for m in map(KEEP_CASE_RX.match, raw.splitlines()) if m}
    unlisted = sorted(keep_case - set(static))
    if unlisted:
        raise GateError("the source blocklist marks keep-case a term it does not list: " + ", ".join(unlisted))
    names = (_public_names(source_root / REGISTRY_REL, "source", required=True)
             + _public_names(tree / REGISTRY_REL, "destination", required=False)
             + (_public_names_at(tree, baseline) if baseline else []))
    terms, seen = [], set()
    # stems first: a static term spelled like a stem must fold into it, never displace it (the
    # stem matches inside longer tokens, the static term only as a whole word)
    for kind, group in (("stem", _brand_stems(static, names)), ("static", static), ("name", names)):
        for text in group:
            term = Term(text, kind, keep_case=kind == "static" and text in keep_case)
            if term.key not in seen:
                seen.add(term.key)
                terms.append(term)
    return terms


# ---------------------------------------------------------------- counting
class Side:
    def __init__(self, label: str):
        self.label = label
        self.totals = Counter()
        self.per_file = {}          # rel -> Counter, files with at least one hit
        self.files_read = 0
        self.utf16 = 0

    def add(self, rel: str, data: bytes, terms: list) -> None:
        self.files_read += 1
        views = [rel.encode("utf-8", "surrogateescape"), data]     # the path ships too
        if b"\x00" in data:
            # a UTF-16 text file, or a NUL byte that makes a file look binary: read it both ways,
            # as confidentiality-scan.py's _scan_other_views does
            self.utf16 += 1
            for enc in ("utf-16-le", "utf-16-be"):
                view = data.decode(enc, "ignore").encode("utf-8", "surrogatepass")
                if view != data:
                    views.append(view)
        hits = Counter()
        for view in views:
            low = view.lower()
            for t in terms:
                hay = low if t.fold else view
                if t.probe in hay:
                    n = len(t.rx.findall(hay))
                    if n:
                        hits[t.key] += n
        if hits:
            self.per_file[rel] = hits
            self.totals.update(hits)


def _git(tree: Path, *args, data: bytes = None, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(["git", "-C", str(tree), *args], input=data, capture_output=True)
    except OSError as e:
        raise GateError(f"git unavailable: {e}")
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise GateError(f"git {args[0]} failed (rc={proc.returncode}): {err}")
    return proc


def baseline_commit(tree: Path, rev: str = "HEAD") -> tuple:
    """(commit, note) when REV or a commit before it holds a plant; NOTE says so when only the
    history does. (None, why) when there is no baseline: no commit yet (an unborn branch, e.g.
    after --fresh-git), or a baseline that never received a plant. A destination that was never
    seeded has no seed count to be held to. A REV other than HEAD that names no commit is
    COULD-NOT-RUN: the caller asked for that comparison.

    The history is asked, not only REV's tree: a seed whose HEAD lost the plant engine (a hand
    removal, a rename) is still a planted seed, and reading it as "never planted" would pass
    every later plant whatever it added. A shallow clone cannot show what its cut history held,
    so there a missing marker is COULD-NOT-RUN."""
    found = _git(tree, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}", check=False)
    if found.returncode != 0:
        if rev != "HEAD":
            raise GateError(f"the baseline {rev!r} names no commit in the destination")
        if _git(tree, "symbolic-ref", "-q", "HEAD", check=False).returncode == 0:
            return None, "the destination has no commit yet"
        raise GateError("HEAD resolves to no commit and names no branch")
    commit = found.stdout.decode().strip()
    # ls-tree answers "absent" with rc 0 and no output; any git failure raises instead.
    if _git(tree, "ls-tree", "--full-tree", commit, "--", PLANT_MARKER).stdout.strip():
        return commit, None
    where = "HEAD" if rev == "HEAD" else f"baseline {rev}"
    # rev-list answers "the path never changed" with rc 0 and no output, like ls-tree above.
    if _git(tree, "rev-list", "-1", "--full-history", commit, "--", PLANT_MARKER).stdout.strip():
        return commit, (f"the destination's {where} lacks {PLANT_MARKER}, but its history holds a plant, "
                        "so it is still the baseline")
    if _git(tree, "rev-parse", "--is-shallow-repository").stdout.strip() == b"true":
        raise GateError(f"the destination's {where} lacks {PLANT_MARKER} and the clone is shallow, so its "
                        "history cannot show it was never planted: fetch the full history (git fetch --unshallow)")
    return None, f"the destination's {where} never received a plant (no {PLANT_MARKER})"


def _tree_blobs(tree: Path, commit: str, prefix: str = None) -> list:
    """[(rel, sha)] of every blob in COMMIT (under PREFIX, a directory path ending in "/")."""
    entries = []
    args = ["ls-tree", "-r", "-z", "--full-tree", commit] + (["--", prefix] if prefix else [])
    for rec in _git(tree, *args).stdout.split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        _mode, kind, sha = meta.split(b" ")
        if kind == b"blob":
            entries.append((path.decode("utf-8", "surrogateescape"), sha))
    return entries


def _read_blobs(tree: Path, entries: list):
    """Yield (rel, data) for [(rel, sha)], read in one cat-file batch."""
    if not entries:
        return
    out = _git(tree, "cat-file", "--batch", data=b"\n".join(sha for _, sha in entries) + b"\n").stdout
    pos = 0
    for rel, sha in entries:
        nl = out.find(b"\n", pos)
        header = out[pos:nl].split(b" ")
        if nl < 0 or len(header) != 3 or header[0] != sha:
            raise GateError(f"the blob for {rel} could not be read")
        size = int(header[2])
        yield rel, out[nl + 1:nl + 1 + size]
        pos = nl + 1 + size + 1


def count_baseline(tree: Path, commit: str, terms: list, label: str = "HEAD") -> Side:
    side = Side(f"{label} {commit[:12]}")
    entries = [(rel, sha) for rel, sha in _tree_blobs(tree, commit) if rel not in VOCABULARY_FILES]
    for rel, data in _read_blobs(tree, entries):
        side.add(rel, data, terms)
    return side


def _index_pinned(tree: Path) -> list:
    """[(rel, sha)] of the index entries `git add -A` never restages from disk: skip-worktree
    (a sparse checkout's, tag S) and assume-unchanged (a lowercase tag). Neither a deletion nor an
    edit on disk reaches the commit, so the index's copy is what ships. Gitlinks are left out."""
    tags = {}
    for rec in _git(tree, "ls-files", "-v", "-z").stdout.split(b"\0"):
        if len(rec) > 2:
            tags[rec[2:].decode("utf-8", "surrogateescape")] = rec[:1]
    pinned = {rel for rel, tag in tags.items() if tag == b"S" or tag.islower()}
    if not pinned:
        return []
    entries = []
    for rec in _git(tree, "ls-files", "-s", "-z").stdout.split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        mode, sha, _stage = meta.split(b" ")
        rel = path.decode("utf-8", "surrogateescape")
        if rel in pinned and mode != b"160000":
            entries.append((rel, sha))
    return entries


def count_planted(tree: Path, terms: list) -> Side:
    side = Side("planted tree")
    pinned = [(rel, sha) for rel, sha in _index_pinned(tree) if rel not in VOCABULARY_FILES]
    for rel, data in _read_blobs(tree, pinned):
        side.add(rel, data, terms)
    skip = VOCABULARY_FILES | {rel for rel, _ in pinned}
    listing = _git(tree, "ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout
    for rel in sorted({r for r in listing.decode("utf-8", "surrogateescape").split("\0") if r}):
        if rel in skip:
            continue
        p = tree / rel
        try:
            if p.is_symlink():
                # git commits a link as its target text, so that text is what ships
                data = os.readlink(p).encode("utf-8", "surrogateescape")
            elif p.is_file():
                data = p.read_bytes()
            else:
                continue    # removed by the plant (the add stages the deletion), or a submodule
        except OSError as e:
            raise GateError(f"cannot read {rel} ({type(e).__name__})")
        side.add(rel, data, terms)
    if side.files_read == 0:
        raise GateError("the planted tree held no file: a scan that read nothing is not a verdict")
    return side


# ---------------------------------------------------------------- verdict
def evaluate(tree, source_root, baseline: str = "HEAD") -> tuple:
    """(exit_code, report_text). Raises GateError when the verdict cannot be known."""
    tree = Path(tree)
    if not tree.is_dir():
        raise GateError(f"not a directory: {tree}")
    if not (tree / ".git").exists():
        raise GateError(f"not a git repository root (no .git): {tree}")
    commit, why = baseline_commit(tree, baseline)
    terms = derive_terms(source_root, tree, commit)
    planted = count_planted(tree, terms)
    if not commit:
        return render(tree, terms, None, planted, why)
    label = "HEAD" if baseline == "HEAD" else "baseline"
    before = count_baseline(tree, commit, terms, label)
    where = "the destination's HEAD" if baseline == "HEAD" else f"the baseline {commit[:12]} ({baseline})"
    return render(tree, terms, before, planted, why, where=where)


def render(tree: Path, terms: list, before, planted: Side, why: str = None,
           where: str = "the destination's HEAD") -> tuple:
    kinds = Counter(t.kind for t in terms)
    cased = sum(1 for t in terms if not t.fold)
    lines = [f"[seed-purity-gate] destination: {tree}",
             f"[seed-purity-gate] terms: {kinds['static']} static, {kinds['name']} public deployment name(s), "
             f"{kinds['stem']} brand stem(s); whole-word except stems, case ignored except "
             f"{cased} kept as spelled (keyword-spelled or keep-case)",
             "[seed-purity-gate] counted: every file's text and path; not counted: "
             + ", ".join(sorted(VOCABULARY_FILES))]
    for side in ([before] if before else []) + [planted]:
        lines.append(f"[seed-purity-gate] {side.label}: {side.files_read} file(s) read, "
                     f"{side.utf16} holding a NUL byte also read as UTF-16")
    if before is not None and why:
        lines.append(f"[seed-purity-gate] note: {why}")
    rows = sorted(terms, key=lambda t: (-planted.totals[t.key], t.key))
    if before is None:
        lines.append("")
        lines.append(f"  {'term':<28}{'kind':<8}{'planted':>9}")
        lines += [f"  {t.text:<28}{t.kind:<8}{planted.totals[t.key]:>9}" for t in rows if planted.totals[t.key]]
        lines.append("")
        lines.append(f"[seed-purity-gate] PASS (NO BASELINE): {why}, so these counts become the "
                     "baseline the next plant is held to.")
        return EXIT_PASS, "\n".join(lines)
    grown = [t for t in rows if planted.totals[t.key] > before.totals[t.key]]
    lines.append("")
    lines.append(f"  {'term':<28}{'kind':<8}{'baseline':>9}{'planted':>9}{'change':>8}")
    quiet = 0
    for t in rows:
        b, a = before.totals[t.key], planted.totals[t.key]
        if not (a or b):
            quiet += 1
            continue
        flag = "  GREW" if a > b else ""
        lines.append(f"  {t.text:<28}{t.kind:<8}{b:>9}{a:>9}{a - b:>+8}{flag}")
    if quiet:
        lines.append(f"  ({quiet} term(s) at 0 on both sides not shown)")
    lines.append("")
    if not grown:
        lines.append(f"[seed-purity-gate] PASS: no domain term grew against {where}.")
        return EXIT_PASS, "\n".join(lines)
    lines.append(f"[seed-purity-gate] BLOCKED: {len(grown)} term(s) grew against {where}. "
                 "Files whose count rose:")
    for t in grown:
        lines.append(f"  {t.text} ({before.totals[t.key]} -> {planted.totals[t.key]}):")
        rose = []
        for rel in set(before.per_file) | set(planted.per_file):
            b = before.per_file.get(rel, Counter())[t.key]
            a = planted.per_file.get(rel, Counter())[t.key]
            if a > b:
                rose.append((a - b, rel, b, a))
        rose.sort(key=lambda r: (-r[0], r[1]))
        for d, rel, b, a in rose[:FILES_LISTED_PER_TERM]:
            lines.append(f"    {rel}  {b} -> {a} (+{d})")
        if len(rose) > FILES_LISTED_PER_TERM:
            lines.append(f"    ... and {len(rose) - FILES_LISTED_PER_TERM} more file(s)")
    lines.append("  Pay for each new mention before re-planting: remove an old one at the source, add a "
                 "seed-manifest transform that scrubs it, or keep the file out of the seed.")
    return EXIT_BLOCKED, "\n".join(lines)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            # a path or term the console cannot encode must print escaped, never crash the verdict
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="seed-purity-gate", description=__doc__.split("\n\n")[0])
    ap.add_argument("tree", help="the destination repository, as the plant left it before `git add -A`")
    ap.add_argument("--source", default=str(SCRIPT_DIR.parent.parent),
                    help="repo whose blocklist and registry define the terms (default: this repo)")
    ap.add_argument("--baseline", default="HEAD", metavar="REV",
                    help="the commit to compare with (default: the destination's HEAD)")
    args = ap.parse_args(argv)
    try:
        code, report = evaluate(args.tree, args.source, args.baseline)
    except GateError as e:
        print(f"[seed-purity-gate] COULD-NOT-RUN -- {e}", file=sys.stderr)
        return EXIT_CANNOT
    except Exception as e:  # an unknown failure must not read as a verdict either way
        print(f"[seed-purity-gate] COULD-NOT-RUN -- unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_CANNOT
    print(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
