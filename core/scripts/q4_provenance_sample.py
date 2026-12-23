#!/usr/bin/env python3
"""Q4 — close-time entity-fact provenance sampling + direction fidelity ().

USER DIRECTIVE 2026-08-31 ("double-check everything against sources before
use"). This is the CLOSE-time layer of the DoD spine; its siblings are the
g-357-40 gate, the g-357-41 reviewer, the g-357-42 fixture and the g-357-45
WRITE-time gate. Two capabilities, one module, because both answer "does this
claim actually rest on its cited source?" and both are consumed by the same two
callers (aspirations-verify Q4, close-review Step 3/4):

  1. SAMPLE  — pick entity-bearing claims out of a produced artifact by a rule
     the executor does not control, and resolve each cluster's citations
     against the session provenance manifest.
  2. DIRECTION — the mechanical half of "citations must MATCH, not merely
     exist": a claim asserting A -> B where its source asserts B -> A.

WHY THE SAMPLING IS SCRIPTED (the goal's own words: "script-gated sample
selection so the executor cannot cherry-pick"). An executor asked to "check a
few claims" checks the few it already knows are cited. Sampling here is a
sha256 over (goal_id, artifact path, the cluster's ordinal), sorted ascending —
so it is DETERMINISTIC (same artifact, same sample, every run and every
reviewer), REPRODUCIBLE by anyone holding the artifact, and NOT re-rollable:
rewording a claim does not move the sample; only adding, removing or splitting
a claim does.

WHY THE ORDINAL AND NOT THE CLUSTER'S TEXT (g-375-47). The remedy for a
missing-citation finding is a source token INSIDE the cluster, and that edits
the cluster's text. Keyed on text, every fixed cluster drew a new random rank
and usually left the sample, so the next run examined clusters no earlier run
had shown: the executor fixed exactly what it was told and got new findings.
Measured with this module's own functions, fixing only the reported clusters
took 3-6 runs to reach a clean sample on 8-30 clusters, against 2 when the
sample holds still. An in-place fix leaves the ordinal alone, so the confirming
run re-reads the clusters that were fixed.

THE MANIFEST'S SCOPE IS NARROWER THAN THE UNIVERSE OF CITABLE PATHS, so the
decorative test has a STRUCTURAL blind spot and it fails in the ALARM direction.
`context-reads.is_in_scope` tracks only some path classes; measured 2026-09-03 on
this repo with absolute paths (a relative path answers False for everything, which
is a probe bug, not a scope fact -- positive-control with a path you KNOW was
recorded before trusting any answer here):

    .claude/skills/**       True        core/config/**          True
    core/scripts/**         advisory-only
    .claude/rules/**        False       agents/**               False

A Read of an OUT-OF-SCOPE file is never recorded, so a citation to such a path is
reported `decorative-citation` however genuinely it was fetched. Found by running
this check against its own goal's closure note, which cited
`agents/<agent>/sessions/<sid>/body-context-reads.txt` -- a file that had just been
opened with the Read tool -- and was flagged anyway. Do NOT read a decorative
finding on an `agents/**` or `.claude/rules/**` citation as evidence of anything;
widening the manifest, or teaching this module which path classes are
unverifiable, is a design change and is deliberately NOT done here.

A SECOND ALARM-DIRECTION LIMIT, same lineage: the analyzer cannot tell a path named
as the SUBJECT of a sentence from one cited as its SOURCE. A sentence ABOUT a file
-- even one asserting the file does not exist -- carries a path-shaped token inside
an entity-bearing cluster and so reads as a citation.

WHAT THE SAMPLER DOES NOT COVER, stated because a check whose limits are
unstated gets read as total (guard-1760, guard-3489). It removes CLAIM-level
cherry-picking. It does not remove ARTIFACT-level cherry-picking: the caller
supplies the artifact paths, so a caller that names a clean file gets a clean
sample. The coverage counts in the result (`artifacts_read`, `artifacts_missing`,
`clusters_total`) exist so that substitution is visible to the reader rather
than silent.

A CODE ARTIFACT IS SAMPLED ON ITS COMMENTS AND DOCSTRINGS ONLY (g-115-11480,
q4_code_scope): code lines never reach the detector, so a clean verdict on a code
file says nothing about its string literals. `code_scoped` in the result carries
kept_lines and total_lines per artifact so the narrowing is visible, and an empty
scoped sample reports `skipped` with the scoping named, never `pass`.

WHY DIRECTION IS A SEPARATE CHECK FROM `source_fidelity`, and not a widening of
it. `close-review-verdict.source_fidelity` diffs `goal_close_risk_tier
.named_entities`, which is deliberately NARROW — id-shaped tokens (g-NNN,
guard-NNN, shas), with a standing comment that widening it would push ordinary
prose into tier 2 and "make the gate the thing people route around". MEASURED on
the goal's own fixture: for the claim "Miami sent the first-round pick to Denver"
against the source "Denver sent ... to Miami", `named_entities` returns the EMPTY
SET for BOTH sides, `passed` is True, and `build_verdict(approve=True)` returns
APPROVE. So the existing check is not merely tied on this input — it is blind to
it, by design. This module therefore carries its OWN prose-entity notion, uses it
ONLY for the direction comparison, and never feeds the tier classifier. Tiering
stays the cost control it was built to be.

UNDER-FLAG BY CONTRACT, inherited from ground_truth_citation: a check that cried
wolf would be switched off, and a check that is off catches nothing. Every
heuristic here prefers a miss to a false alarm, and the known misses are pinned
by tests rather than described in prose.
"""
from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path
from typing import Callable, Optional

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from ground_truth_citation import PARTIAL, analyze, iter_clusters  # noqa: E402
from ground_truth_citation import _FILE_EXT as _FILE_EXT_SRC  # noqa: E402
# : the FILE-CITATION discriminator for expressible_predicate's
# unresolvable-token branch. Reused, NOT re-listed, from the tokenizer that
# produced the token: a token extracted by _NODE_KEY carries a dot only when
# its file form (ALT1) matched, i.e. only with an extension from THIS list, so
# "ends with a _FILE_EXT extension" exactly separates file citations from the
# extension-less node-key / log-group / rate shape. One source of truth: a
# future widening of the tokenizer's extension list widens the demotion
# boundary with it, instead of silently splitting the two.
_FILE_CITATION_EXT = re.compile(r"\.(?:" + _FILE_EXT_SRC + r")$")
from q4_code_scope import scope_code  # noqa: E402

DEFAULT_SAMPLE_N = 5

# ─── direction fidelity ──────────────────────────────────────────────────────
# A closed family of verbs whose subject->object direction is unambiguous when
# the object is introduced by "to". "sold" and "bought" are deliberately ABSENT:
# "A sold X to B" and "B bought X from A" describe the same transfer in opposite
# syntactic directions, so admitting them would manufacture contradictions out
# of correct paraphrase.
_DIRECTIONAL_VERB = re.compile(
    r"\b(sent|sends|send|traded|trades|trade|gave|gives|give|paid|pays|pay"
    r"|transferred|transfers|transfer|shipped|ships|ship|awarded|awards|award"
    r"|delivered|delivers|deliver|passed|passes|pass)\b", re.IGNORECASE)

# A prose entity for the DIRECTION check only: a capitalized token that is not a
# sentence-opening function word. Narrow on purpose — a pair only counts when it
# appears in BOTH texts, which is what keeps this from firing on ordinary prose.
_CAP_TOKEN = re.compile(r"\b[A-Z][A-Za-z]{2,}\b")
_STOPWORDS = frozenset("""
The This That These Those There Then Their They Them It Its And But For Nor Yet
So Because Although Though While When Where Which Who Whom Whose What Why How
After Before During Since Until Unless If Else Also However Moreover Therefore
Thus Hence Meanwhile Both Either Neither Each Every All Any Some None One Two
Three Four First Second Third Fourth Note Read Per See Use Using Given With
Without From Into Onto Over Under Above Below About Against Between Among
""".split())


def _entities(text: str) -> list:
    return [m.group(0) for m in _CAP_TOKEN.finditer(text)
            if m.group(0) not in _STOPWORDS]


def directed_pairs(text: str) -> set:
    """{(giver, receiver)} for every "<A> ... <verb> ... to <B>" in ``text``.

    Sentence-scoped so a pair can never be assembled across a full stop. The
    giver is the LAST qualifying entity before the verb (the nearest subject);
    the receiver is the FIRST qualifying entity after a following " to ".
    Case-normalised, because an identity check must not read a capitalisation
    difference as a different party.

    A SOFT WRAP IS NOT A SENTENCE BOUNDARY, and getting that wrong made this
    function silently blind rather than wrong-in-a-visible-way. The first
    version split on ``\\n`` as well as on sentence punctuation; real markdown
    wraps prose mid-sentence, so the fixture's own claim — "Miami sent the
    first-round pick\\nto Denver" — put the verb in one fragment and its "to
    <B>" in the next, and BOTH pair sets came back EMPTY. The end-to-end run
    through close-review-verdict.py returned APPROVE on the reversed claim while
    every unit-level smoke test on single-line strings passed. Paragraph breaks
    (blank lines) and sentence punctuation break; a lone newline is whitespace.
    """
    pairs = set()
    paragraphs = re.split(r"\n\s*\n", text or "")
    sentences = [s for para in paragraphs
                 for s in re.split(r"(?<=[.!?;])\s+", re.sub(r"\s+", " ", para))]
    for sentence in sentences:
        for vm in _DIRECTIONAL_VERB.finditer(sentence):
            before = _entities(sentence[:vm.start()])
            if not before:
                continue
            tail = sentence[vm.end():]
            tm = re.search(r"\bto\b", tail, re.IGNORECASE)
            if not tm:
                continue
            after = _entities(tail[tm.end():])
            if not after:
                continue
            giver, receiver = before[-1].lower(), after[0].lower()
            if giver != receiver:
                pairs.add((giver, receiver))
    return pairs


def direction_contradictions(claim_text: str, source_text: str) -> list:
    """Pairs the claim asserts as A->B while the source asserts B->A.

    Returns [{"claim": [a, b], "source": [b, a]}]. Empty when the source is
    silent about the pair — SILENCE IS NOT CONTRADICTION, and conflating them
    would flag every claim whose source phrases the relation differently.
    """
    claim_pairs = directed_pairs(claim_text)
    source_pairs = directed_pairs(source_text)
    out = []
    for a, b in sorted(claim_pairs):
        if (b, a) in source_pairs and (a, b) not in source_pairs:
            out.append({"claim": [a, b], "source": [b, a]})
    return out


def direction_fidelity(source_text: str, artifact_text: str) -> dict:
    """Direction check in the shape `close-review-verdict.source_fidelity` uses.

    `passed` is False only on a positive contradiction, never on absence of
    evidence — so this can veto an approval but can never grant one, matching
    the asymmetry the verdict producer already enforces (guard-2564).
    """
    contradictions = direction_contradictions(artifact_text, source_text)
    return {
        "claim_pairs": sorted(list(p) for p in directed_pairs(artifact_text)),
        "source_pairs": sorted(list(p) for p in directed_pairs(source_text)),
        "contradictions": contradictions,
        "passed": not contradictions,
    }


def direction_findings(fid: dict) -> list:
    """Human-readable findings, quoting both directions verbatim.

    Both directions rather than a count, for the reason `fidelity_findings`
    gives: the founding incident was concealed by a number.
    """
    out = []
    for c in fid.get("contradictions") or []:
        a, b = c["claim"]
        out.append(
            f"direction-fidelity: the artifact asserts {a} -> {b} while the cited "
            f"source asserts {b} -> {a}. The citation EXISTS and the entity set "
            f"MATCHES, so a citations-exist check passes; the claim is backwards.")
    return out


# ─── provenance sampling ─────────────────────────────────────────────────────

def sample_key(goal_id: str, artifact: str, cluster_text: str) -> str:
    """The deterministic sort key. Separator is NUL so no field can impersonate
    the boundary between two fields."""
    blob = "\x00".join((goal_id or "", artifact or "", cluster_text or ""))
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()


def sample_clusters(text: str, goal_id: str, artifact: str, n: int = DEFAULT_SAMPLE_N):
    """Up to ``n`` clusters from ``text``, chosen by ascending sample_key over
    each cluster's ordinal, never its text (the module docstring says why).

    Returns (sampled, total). ``total`` is reported separately and is NOT
    len(sampled): a caller that printed only the sampled count would hide how
    much of the artifact went unexamined (guard-3489 — a clean verdict must
    carry the coverage it is clean over).
    """
    clusters = list(iter_clusters(text or ""))
    keyed = [(sample_key(goal_id, artifact, f"#{i}"), c) for i, c in enumerate(clusters)]
    keyed.sort(key=lambda kc: kc[0])
    return [c for _k, c in keyed[:max(0, int(n))]], len(clusters)


def added_line_numbers(diff_text: str) -> set:
    """NEW-side line numbers that a unified diff ADDS. Pure; no git, no I/O.

    Split out from the CLI on purpose: the git invocation is environment, the
    hunk arithmetic is the part that can be wrong, and only the second half is
    worth pinning with fixtures.

    Counts ONLY '+' lines. A context or removed line is not something this goal
    authored, and the whole point of the scope is "lines this unit produced".
    """
    added, new_ln = set(), None
    for line in (diff_text or "").splitlines():
        if line.startswith("@@"):
            # @@ -a,b +c,d @@  -- c is the NEW-side start; d defaults to 1.
            try:
                plus = [t for t in line.split() if t.startswith("+")][0]
            except IndexError:
                new_ln = None
                continue
            body = plus[1:].split(",")[0]
            try:
                new_ln = int(body)
            except ValueError:
                new_ln = None
            continue
        if new_ln is None:
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.add(new_ln)
            new_ln += 1
        elif line.startswith("-"):
            pass                      # removed: consumes no NEW-side number
        elif line.startswith("\\"):
            pass                      # "\ No newline at end of file"
        else:
            new_ln += 1               # context line

    return added


def scope_text_to_lines(text: str, allowed: set) -> str:
    """``text`` with every line NOT in ``allowed`` (1-based) blanked to "".

    BLANKED, NOT DELETED, and that is the load-bearing choice: every finding
    carries start_line/end_line, and deleting lines would renumber them so the
    reported location pointed at the wrong place in the file a reviewer opens.
    Blanking also breaks cluster CONTIGUITY at each boundary, which is exactly
    the intent -- an authored claim must not absorb a neighbouring line some
    earlier commit wrote.
    """
    if not allowed:
        return ""
    out = [ln if (i + 1) in allowed else ""
           for i, ln in enumerate((text or "").splitlines())]
    return "\n".join(out)


def _names_tree_node(token: str, key: str) -> bool:
    """Does the cited token name the tree node 'key'? ()

    A '#prov: node' row is the key of one node that a tree-read call fetched
    (g-357-43), so it vouches for that node and no other. Containment is the wrong
    test for it: with 'key in token', a row for 'directive-lane-series-zeta' vouched
    for an archive file and its RECEIPT twin that no call had read, because their
    names contain the key (measured on g-115-14971, 2026-11-17; a same-shape control
    file read False).

    The test is identity of the trailing path components: the token, less a
    trailing '.md', must END in the key's own components. That covers the bare key,
    a slash-joined tree key and the node's own file path, and nothing else. A path
    through 'knowledge/' must go through 'knowledge/tree/', so an archive file named
    exactly '<key>.md' is not the node either.
    """
    want = [p for p in str(key).replace("\\", "/").split("/") if p]
    have = [p for p in str(token).replace("\\", "/").split("/") if p]
    if not want or not have:
        return False
    if have[-1].endswith(".md"):
        have[-1] = have[-1][:-3]
    if have[-len(want):] != want:
        return False
    return all(have[i + 1] == "tree"
               for i in range(len(have) - 1) if have[i] == "knowledge")


def retrieved_predicate(session_id: Optional[str]) -> Optional[Callable]:
    """(kind, value) -> retrieved this session? None when unanswerable.

    THE session_id IS LOAD-BEARING AND MUST BE PASSED (measured 2026-09-03,
    alpha worker Body on a fleet box). `context-reads.tracker_path` routes to the
    session's own tracker `sessions/<sid>/body-context-reads.txt` whenever that
    session has a per-session dir (every bound session since g-115-11179), and
    to the agent-wide `session/context-reads.txt` otherwise. For such a session
    the agent-wide file may not exist at all.
    Same-turn positive control on that box: the value "framework-verification",
    written by that session's own retrieve.sh, answered rc=1 without
    --session-id and rc=0 with it. A Q4 that omitted it would report every
    citation on every worker Body as unretrieved — a check that is wrong in the
    ALARM direction, which is how a check gets switched off.

    Returns None — not a permissive lambda — when the manifest is unreadable or
    empty, so `analyze` SKIPS the decorative test instead of manufacturing a pass
    (guard-1760).
    """
    try:
        spec = importlib.util.spec_from_file_location(
            "_ctx_reads_for_q4", SCRIPTS / "context-reads.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                      # type: ignore
        # CANCEL THE SELF-DESTRUCT WATCHDOG (guard-2138). context-reads.py arms
        # `threading.Timer(10, lambda: os._exit(0))` at module scope — correct
        # for the millisecond-lived hook subprocess it was written for, fatal
        # anywhere long-running. os._exit bypasses the interpreter entirely, so
        # there is no exception to catch, no atexit, no pytest epilogue, and the
        # OS sees status 0. This function is called once per analyzed citation,
        # so it armed a FRESH timer per call: measured 4 live 10s timers after
        # one 29-test file, and suite chunk 09 died at 88% with rc=0 and no
        # summary line for exactly this reason ().
        #
        # CANCEL DEFENSIVELY, DO NOT ASSERT, and the difference matters here.
        # guard-2138 says to assert `_timer` exists so a rename fails loudly —
        # correct for the TEST helper, wrong at this call site for two reasons
        # measured while writing this fix: (1) tests legitimately point this
        # loader at a STUB context-reads.py that defines no timer, and (2) the
        # assert lands inside the `except Exception: return None` below, which
        # swallows it — so it cannot fail loudly, it just makes the function
        # return None and the caller SKIP its check. Both directions are the
        # guard-1760 alarm direction. The rename guarantee is kept where it can
        # actually fire: _context_reads_helper.load_context_reads() asserts it
        # against the REAL module, on every test run.
        _t = getattr(mod, "_timer", None)
        if _t is not None:
            _t.cancel()
        entries = mod.read_provenance(session_id=session_id) or []
        # BOTH halves of the tracker, or file citations can never pass.
        # read_provenance() yields ONLY the `#prov:` retrieval-QUERY lines;
        # the paths the session actually opened live in read_tracker(). The
        # first cut consulted provenance alone, so every FILE citation came
        # back `decorative-citation` however genuinely it had been Read --
        # wrong in the ALARM direction. Caught by running this check against
        # its own goal's closure note, which cited a SKILL.md that had been
        # opened with the Read tool minutes earlier (). The
        # positive control that hid it: the first probe used a retrieval
        # QUERY string, which lives in the half that was being read.
        # read_tracker() is the FULLY-read set -- ranged peeks are excluded
        # by its own contract, and that is the right bar here: peeking at
        # one region of a file is not evidence you read the claim's source.
        paths = mod.read_tracker(session_id=session_id) or set()
        # The PARTIAL set, for MESSAGE FIDELITY ONLY. It never makes a citation
        # pass: read_tracker() excludes ranged reads by contract ("peeking at
        # one region of a file is not evidence you read the claim's source")
        # and that exclusion is deliberately unchanged here. All this buys is
        # the ability to say WHICH failure it is -- never opened, or opened in
        # part -- because the single message asserted the former for both and
        # sent readers hunting for a read that had already happened.
        # Private accessor because it is the only one exposing partials; a
        # rename degrades to the previous wording rather than raising, which
        # keeps a cosmetic dependency from breaking the whole check.
        _split = getattr(mod, "_read_tracker_split", None)
        partial_paths = set()
        if _split is not None:
            try:
                _full_unused, partial_paths = _split(session_id=session_id)
            except Exception:
                partial_paths = set()
    except Exception:
        return None
    # A '#prov: node' row is the key of a tree node that a tree-read call fetched.
    # It is matched by identity (_names_tree_node), never as a substring of a cited
    # name, so it stays out of the substring list below ().
    node_keys, values = set(), []
    for e in entries:
        row = isinstance(e, (tuple, list)) and len(e) >= 3
        if row and e[0] == "node":
            node_keys.add(str(e[2]))
        else:
            values.append(str(e[2] if row else e))
    values += [str(p) for p in paths]
    values = [v for v in values if v]
    node_keys.discard("")
    # UNCHANGED GATE: an empty FULL set still returns None (skip), so a session
    # whose manifest holds only partials behaves exactly as before rather than
    # flagging every citation. Partials refine a message; they never open one.
    if not values and not node_keys:
        return None
    partial_values = [str(x) for x in (partial_paths or set()) if x]

    def _retrieved(kind, value):
        v = str(value).rstrip("/.,);")
        if any(v in got or got in v for got in values):
            return True
        if any(_names_tree_node(v, key) for key in node_keys):
            return True
        if any(v in got or got in v for got in partial_values):
            return PARTIAL
        return False
    return _retrieved


# Findings that make the verdict FAIL. `unadjudicable-citation` is deliberately
# ABSENT: it reports a citation the provenance manifest structurally cannot record,
# which is a check that never ran, not a check that failed ().
BLOCKING_FINDING_KINDS = (
    "missing-citation", "decorative-citation", "direction-contradiction")


def expressible_predicate(session_id: Optional[str] = None) -> Optional[Callable]:
    """(kind, value) -> COULD the manifest ever have recorded this citation?

    Distinct from `retrieved_predicate`, which answers "was it recorded". This
    answers "was the question even askable", and the split exists because the two
    were conflated into one FAIL: a citation outside the recorder's scope reported
    `decorative-citation`, asserting the session never fetched a source when in
    truth nothing was ever asked. Measured 2026-09-05: 76.9% of git-tracked files
    (9,727 / 12,657) are outside `is_in_scope_advisory`, `.claude/rules/*.md`
    included -- a LOWER bound, since product repos and most of world/ are not in
    the repo at all.

    THE RESOLUTION POLICY (g-115-9266, rewritten from the old default-True
    fail-safe). A `node-key` token is adjudicable where it RESOLVES: to an
    on-disk file (any governed root; a real out-of-scope file demotes to
    `unadjudicable-citation` via the scope predicate, exactly as before) or to a
    LIVE tree node (`world/knowledge/tree/<tok>` -- in advisory scope by
    construction, recordable via a `#prov: node` row, so it stays adjudicable).
    A token that resolves to NEITHER then splits by shape. EXTENSION-BEARING
    (a file citation, _NODE_KEY ALT1) keeps the old fail-safe and stays
    adjudicable: it is a claim about a file the recorder could have held and
    did not retrieve, so "not retrieved this session" remains a checkable
    statement (guard-1760 -- a file-shaped citation resolving to nothing is
    not a demotion; the prefix must not be a switch-off for a real alarm).
    EXTENSION-LESS (the node-key / log-group / rate shape, ALT2) names no file
    the recorder could have held and no node it could have recorded, so the
    manifest structurally cannot answer it: it is demoted to
    `unadjudicable-citation`, not flagged as decorative. The old text here read
    "EVERY UNCERTAIN CASE RETURNS True ... a bare tree-node key resolves to no
    file and therefore stays adjudicable" -- true only WHILE the default was
    True, and that default is exactly what turned every unresolvable
    node-key-shaped token (phantom log groups, box labels, git-ref fragments,
    truncated paths; the specimens in g-115-9266's progress note) into a
    BLOCKING `decorative-citation`. The trade the old default seemed to protect
    -- demoting a FABRICATED node key would suppress a real alarm -- was
    measured away, not argued away: a fabricated key resolves to nothing, the
    same class as a log-group name, and the only thing that separates a real
    node from a fake one IS the live tree, which the `_candidates` tree arm
    now resolves against. Corpus measurement (g-115-9266, 2026-10-17, the live
    world store: 7,328 goal notes, 11,088 node-key occurrences / 4,600 distinct
    tokens, retrieved=False worst case): the extension-aware split demotes 1,365
    distinct tokens (2,436 occurrences), every one extension-less; 0
    extension-bearing (file-citation) tokens are demoted and 1,419 distinct
    (2,749 occurrences) retain the fail-safe; all 85 distinct real-node
    citations (115 occurrences) stay expressible via the tree arm -- no
    genuine "cited a real node, never fetched it" alarm is lost.
    Non-`node-key` kinds are all recordable (`PROVENANCE_KINDS` carries url /
    search / node / board, fed by the WebFetch/WebSearch-bound hook) and are
    never demoted. Identification errors still fail SAFE in the ON direction:
    an OSError during resolution or a scope-predicate exception returns True
    (keeps the check on), never False.
    """
    try:
        spec = importlib.util.spec_from_file_location(
            "_ctx_reads_expr_q4", SCRIPTS / "context-reads.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                      # type: ignore
        # Same guard-2138 defensive cancel as retrieved_predicate: context-reads.py
        # arms a module-scope threading.Timer(10, os._exit(0)) that would kill any
        # long-running host with status 0 and no traceback.
        _t = getattr(mod, "_timer", None)
        if _t is not None:
            try:
                _t.cancel()
            except Exception:
                pass
        in_scope = getattr(mod, "is_in_scope_advisory", None)
        if in_scope is None:
            return None
    except Exception:
        return None

    root = SCRIPTS.parent.parent
    # The SAME WORLD_DIR the scope predicate itself was built from -- context-reads.py
    # derives its world-side TRACKED_PREFIXES from this exact value, so resolution and
    # scope can never disagree about where `world/` is (one source of truth, not two).
    # None on an UNINITIALIZED first run; `_candidates` skips the world forms then.
    world = getattr(mod, "WORLD_DIR", None)

    # : the directory of the artifact being sampled, set by run() per
    # artifact through `set_artifact_dir`. A deposit README names its sibling files
    # by a folder-relative path (tools/x.sh, reads/y.txt), which resolves under
    # neither governed root. One cell, not a parameter: the predicate is built once
    # and called per finding with (kind, value) only.
    _adir = [None]

    def _candidates(tok):
        """Every on-disk path this token could name, across BOTH governed roots.

        THE WORLD ROOT IS NOT OPTIONAL, and omitting it is why an entire measured
        citation class kept blocking. `world/` is an EXTERNAL path (it is NOT under
        the repo), so `root / "world/telemetry/x.jsonl"` does not exist however real
        the file is -- resolution found nothing, the token fell through to the
        default-True fail-safe, and the citation reported `decorative-citation`.
        Measured g-306-401: a `world/telemetry/**` file read IN FULL (15,804 B) and
        cited for a claim it directly supports was still reported decorative.
        """
        yield root / tok
        yield root / ("." + tok)
        # THE SLASH THE TOKENIZER DROPPED. `_NODE_KEY` starts at a \b, so a
        # citation written as `/opt/<repo>/core/githooks/commit-msg` (absolute
        # paths are what the Read tool emits) arrives as
        # `opt/<repo>/core/githooks/commit-msg`. None of the candidates above
        # exists, so the token fell through to the default-True fail-safe: a
        # correctly cited, genuinely READ out-of-scope file reported
        # `decorative-citation` instead of being demoted to
        # `unadjudicable-citation`, and its repo-relative twin was demoted
        # correctly — the verdict then depended on the author's path STYLE.
        # Re-try the path with the leading slash restored; the guard below
        # admits it only where it starts with THIS repo root (or the world
        # root), so an arbitrary absolute path still resolves to nothing and
        # stays adjudicable — the invariant that a citation is demoted only
        # where it POSITIVELY resolves to a real out-of-scope file is kept.
        if tok.startswith(str(root).lstrip("/") + "/"):
            yield Path("/" + tok)
        if world is not None and tok.startswith("world/"):
            yield world / tok[len("world/"):]
        if world is not None:
            # The world root is ABSOLUTE (e.g. /opt/<...>/.mind-data/world), so a
            # world citation written absolute arrives with ITS leading slash
            # dropped too. Same guard, same reason; without this the world half
            # of the fix would be dead code on every initialized run.
            wt = str(world).lstrip("/")
            if tok.startswith(wt + "/"):
                yield Path("/" + tok)
        # THE LIVE TREE ARM (). A BARE node key names a tree NODE,
        # not a file under either governed root, so without this arm every real
        # node citation resolved to nothing -- and the old default-True fail-safe
        # was the only thing keeping such a citation adjudicable. That arrangement
        # is what this goal ships together: with the default flipped to demote,
        # this arm is what PRESERVES the real alarm. A node that exists resolves
        # to its in-scope tree file (`world/knowledge/tree` is a TRACKED_PREFIX,
        # so in-scope by construction) and stays True -- a cited-but-never-fetched
        # node still fails decorative-citation. A key that names no node resolves
        # to nothing and is demoted to unadjudicable-citation, which is also what
        # the old default-True could not do for the unresolvable phantoms (log
        # groups, box labels, git-ref fragments). The old comment's guard-1866
        # concern -- the arm "buys no verdict" because the default already gave
        # True -- was true only WHILE the default was True; it is obsolete now
        # that the arm buys exactly the real-node class the flip would otherwise
        # lose (measured: 85 distinct real-node tokens / 115 occurrences across
        # the live world store, all of them kept adjudicable; ).
        if world is not None:
            yield world / "knowledge" / "tree" / tok
        # THE ARTIFACT-DIRECTORY ARM (). A token written relative to the
        # artifact's own folder names a sibling deposit file. It demotes only where
        # that sibling EXISTS (the same positive-resolution rule as every arm above);
        # a folder-relative token naming no file still falls to the fail-safe and
        # stays adjudicable, so a missing sibling still reports decorative-citation.
        if _adir[0] is not None:
            yield _adir[0] / tok

    def _expressible(kind, value):
        if kind != "node-key":
            return True
        tok = str(value).strip().rstrip("/.,);")
        if not tok or tok.startswith("/"):
            return True
        # The dotted candidate is not an edge case. `_NODE_KEY` starts at a \b, so a
        # citation to `.claude/rules/read-before-edit` is tokenized WITHOUT its
        # leading dot -- and `.claude/rules/**` is both outside advisory scope and
        # among the most-cited evidence classes in framework goals, so skipping the
        # dotted retry would leave the single largest demotable class undemoted while
        # the code looked correct.
        hits = []
        for cand in _candidates(tok):
            try:
                if cand.exists():
                    hits.append(cand)
                elif cand.parent.is_dir():
                    # _NODE_KEY does not capture a non-.md extension, so a citation
                    # to `core/scripts/context-reads.py` arrives as
                    # `core/scripts/context-reads`. Resolve the stem first.
                    hits.extend(sorted(cand.parent.glob(cand.name + ".*")))
            except OSError:
                return True
        if not hits:
            # : the old blanket `return True` default-True fail-safe,
            # narrowed to the class it was actually defending. Reaching here
            # means the token resolved to no on-disk file under any governed
            # root AND to no live tree node (the tree arm above). Two shapes
            # reach this branch, and only one of them is this goal's defect:
            #
            # (1) EXTENSION-BEARING (a FILE citation, _NODE_KEY ALT1): the
            #     author deliberately cited a file and it resolves to nothing
            #     -- a fabricated or mistyped file path. The fail-safe STAYS
            #     ON for these: test_CONTROL_a_world_path_that_resolves_to_
            #     NOTHING_still_blocks pins exactly this (guard-1760 -- a
            #     file-shaped citation resolving to nothing is not a
            #     demotion, the prefix must not be a switch-off for a real
            #     alarm), and a file citation is a claim about a file the
            #     session could have read, so "NOT retrieved this session"
            #     remains a true statement to be checked.
            # (2) EXTENSION-LESS (the node-key / log-group / rate shape, ALT2):
            #     DEMOTED now (was True). It names no file the recorder could
            #     have held and no node it could have recorded -- the
            #     structurally-unadjudicable case -- so `decorative-citation`
            #     asserted "the session never fetched a source" for a citation
            #     the recorder could never have seen. That is the blocking
            #     false positive this goal exists to remove (the measured
            #     specimen class: phantom log groups like
            #     aws/lambda/agent-inbox, box labels alpha/box-04, git-ref
            #     fragments, goal-id-mangled stems, prose word-pairs). The
            #     alarm the old default seemed to protect -- a fabricated
            #     NODE key -- is the same extension-less unresolvable class,
            #     not a separate one: the only discriminator between a real
            #     and a fabricated node key is the live tree, which the tree
            #     arm resolves against. Live-store census (,
            #     re-measured in-turn at verify, 2026-10-18, 7,328 goal notes
            #     / 11,088 node-key occurrences / 4,600 distinct,
            #     retrieved=False worst case): this branch demotes 1,365
            #     distinct tokens (2,436 occurrences), 0 of them
            #     extension-bearing and 0 resolving to a real tree node;
            #     all 85 distinct real-node citations (115 occurrences) stay
            #     adjudicable via the tree arm, so no genuine alarm is lost.
            return bool(_FILE_CITATION_EXT.search(tok))
        try:
            return any(in_scope(str(h).replace("\\", "/")) for h in hits)
        except Exception:
            return True
    _expressible.set_artifact_dir = lambda d: _adir.__setitem__(0, d)
    return _expressible


def _code_scope_note(result: dict) -> str:
    """The sentence naming code scoping in a skip reason, or "" when none applied.

    Same duty as the authored-scope wording: a scoped-empty sample and a clean one
    are the two answers most easily confused, so the narrowing has to name itself.
    """
    if not result["code_scoped"]:
        return ""
    return (" Code artifact(s) were sampled on their comments and docstrings only "
            "(%s), so their code lines were not examined (g-115-11480)."
            % ", ".join("%s: %d of %d line(s) kept"
                        % (d["artifact"], d["kept_lines"], d["total_lines"])
                        for d in result["code_scoped"]))


def with_credit(base: Optional[Callable], credited) -> Optional[Callable]:
    """Wrap a retrieved-predicate so each token in `credited` reads as retrieved.

    The caller names the tokens, and only a caller that has itself read the
    source behind each one may (the PR verdict gate credits a kept test-run log
    it just hashed). Exact-token match only: a credited token never excuses a
    different citation. With nothing credited the predicate is returned
    untouched, so every existing call keeps its behaviour byte for byte. A
    None base (manifest unreadable or empty) stays None unless something is
    credited: then the decorative test runs, and everything not credited is
    judged against an empty manifest.
    """
    toks = [str(c).strip() for c in (credited or ()) if str(c).strip()]
    if not toks:
        return base

    def _retrieved(kind, value):
        if str(value).rstrip("/.,);") in toks:
            return True
        return base(kind, value) if base is not None else False
    return _retrieved


def run(goal_id: str, artifacts, n: int = DEFAULT_SAMPLE_N,
        session_id: Optional[str] = None, source_text: Optional[str] = None,
        authored_ranges: Optional[dict] = None, credited=None) -> dict:
    """Sample each artifact and resolve the sampled clusters' citations.

    Verdicts:
      pass    — every sampled cluster carried a source token the session fetched
                (and no direction contradiction, when a source was supplied).
      fail    — at least one sampled cluster is uncited or decoratively cited,
                or a sampled claim reverses its source.
      skipped — nothing checkable. `skip_reason` always says WHICH, because
                "skipped" and "pass" are the two answers most easily confused
                and only one of them is evidence.
    """
    retrieved = with_credit(retrieved_predicate(session_id), credited)
    expressible = expressible_predicate(session_id)
    result = {
        "goal_id": goal_id,
        "session_id": session_id,
        "sample_n": int(n),
        "artifacts_read": [],
        "artifacts_missing": [],
        "clusters_total": 0,
        "sampled_count": 0,
        "provenance_manifest": "readable" if retrieved else "unreadable-or-empty",
        "findings": [],
        "unadjudicable_count": 0,
        "authored_scoped": [],
        "code_scoped": [],
        "direction": None,
        "verdict": "skipped",
        "skip_reason": None,
    }
    texts = []
    for a in artifacts or []:
        p = Path(a)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            result["artifacts_missing"].append(str(a))
            continue
        result["artifacts_read"].append(str(a))
        _set_dir = getattr(expressible, "set_artifact_dir", None)
        if _set_dir is not None:
            _set_dir(p.resolve().parent)
        # CODE SCOPE (). A code artifact is graded on its comments and
        # docstrings, never on its code lines; any other suffix passes through
        # byte for byte. Line numbers survive, so the authored scope below composes.
        code = scope_code(a, text)
        if code is not None:
            text = code.text
            result["code_scoped"].append(
                {"artifact": str(a), "language": code.language,
                 "kept_lines": code.kept_lines, "total_lines": code.total_lines})
        # AUTHORED SCOPE (class 5, ). `--artifact` means "a produced
        # artifact", but for a code-change goal the produced thing is a HUNK, not
        # the whole long-lived file -- so on any established file the sampler
        # graded every prior author's lines as this goal's. Measured on :
        # a one-hunk change at @@ -462,6 +462,28 @@ drew a FAIL on line 153, written
        # two weeks earlier by a different goal. This is the SAME trust model the
        # module already has -- the caller picks the artifacts, and "a caller that
        # names a clean file gets a clean sample" -- narrowed from file to line.
        # OPT-IN ONLY: absent `authored_ranges`, every byte below is unchanged.
        allowed = (authored_ranges or {}).get(str(a))
        if allowed is not None:
            text = scope_text_to_lines(text, allowed)
            result["authored_scoped"].append(
                {"artifact": str(a), "authored_lines": len(allowed)})
        texts.append(text)
        lines = text.splitlines()
        sampled, total = sample_clusters(text, goal_id, str(a), n)
        result["clusters_total"] += total
        result["sampled_count"] += len(sampled)
        for cl in sampled:
            # THE WHOLE CLUSTER, not just its fact lines. `ground_truth_citation`
            # collects source tokens over the ENTIRE contiguous run — that is what
            # lets a citation sit on the line after the claim it supports, which is
            # how prose is actually written. Reconstructing the blob from
            # `fact_lines` alone discards exactly those citations, and every such
            # cluster then reads as `missing-citation`. Measured on this module's
            # own smoke fixture: a claim whose URL wrapped onto the next line was
            # reported uncited. A check that is wrong in the ALARM direction is how
            # a check gets switched off, so this slice is load-bearing, not tidiness.
            blob = "\n".join(lines[cl.start_line - 1:cl.end_line])
            for f in analyze(blob, retrieved=retrieved,
                             expressible=expressible):
                result["findings"].append({
                    "artifact": str(a), "kind": f.kind,
                    "start_line": cl.start_line, "end_line": cl.end_line,
                    "detail": f.detail, "sample": f.sample,
                })
            if source_text:
                for c in direction_contradictions(blob, source_text):
                    result["findings"].append({
                        "artifact": str(a), "kind": "direction-contradiction",
                        "start_line": cl.start_line, "end_line": cl.end_line,
                        "detail": direction_findings({"contradictions": [c]})[0],
                        "sample": cl.fact_lines[0].text.strip()[:120],
                    })
    if source_text:
        # Reuse the text already read, never a second read_text: a file that
        # vanishes between the two passes would raise OSError out of a function
        # whose whole contract is to return a verdict.
        result["direction"] = direction_fidelity(source_text, "\n".join(texts))

    blocking = [f for f in result["findings"]
                if f.get("kind") in BLOCKING_FINDING_KINDS]
    unadjudicable = [f for f in result["findings"]
                     if f.get("kind") == "unadjudicable-citation"]
    result["unadjudicable_count"] = len(unadjudicable)
    if blocking:
        result["verdict"] = "fail"
    elif result["sampled_count"] == 0:
        result["verdict"] = "skipped"
        if not result["artifacts_read"]:
            result["skip_reason"] = "no artifact could be read"
        elif result["authored_scoped"]:
            # Say SCOPING did this. A scoped-empty sample and a genuinely
            # clean one are the two answers most easily confused, and the
            # caller chose the narrowing -- so the reason has to name it or
            # the narrowing becomes an invisible way to empty the check.
            result["skip_reason"] = (
                "no entity-bearing fact clusters in the AUTHORED lines of the "
                "artifact(s) (%s). The sample was scoped to lines this goal "
                "produced, so this is NOT a statement about the rest of the "
                "file and NOT a pass (guard-1760)."
                % ", ".join("%s: %d line(s)" % (d["artifact"], d["authored_lines"])
                            for d in result["authored_scoped"])) + _code_scope_note(result)
        elif result["code_scoped"]:
            result["skip_reason"] = (
                "no entity-bearing fact clusters in the artifact(s)."
                + _code_scope_note(result) + " This is NOT a pass (guard-1760).")
        else:
            result["skip_reason"] = "no entity-bearing fact clusters in the artifact(s)"
    elif retrieved is None:
        result["verdict"] = "skipped"
        result["skip_reason"] = (
            "provenance manifest unreadable or empty — the decorative-citation "
            "test could not run, so this is NOT a pass (guard-1760). Note that "
            "reads performed with `cat` in a Bash call are invisible to the "
            "manifest by construction (guard-4407). A compaction empties it "
            "too (g-115-10759): run the verification retrieve.sh, re-run, "
            "then re-fetch each source the findings name (Read a file whole, "
            "with no offset or limit).")
    elif unadjudicable:
        # NEITHER pass NOR fail, and the asymmetry is the whole point of the
        # third verdict. Not FAIL: nothing was adjudicated, so "the source went
        # unread" was never measured. Not PASS either: guard-1760 forbids
        # reporting what a checker declined to look at as a pass, and that is the
        # ORIGINAL direction of the guard, unchanged here. `skipped` is the
        # module's existing name for "nothing checkable", and it exits 0, so an
        # unrecordable citation stops blocking closes without ever being called
        # verified ().
        result["verdict"] = "skipped"
        # WHICH citations, and what clears them, belong IN this line: a caller that
        # relays only the reason (a deposit wrapper, a post gate) never shows the
        # findings, so "read the findings for which tokens" sent the reader to
        # output they were not given (). The remedy is the measured one
        # (test_CONTROL_the_remedy_the_skip_reason_gives_is_the_one_that_clears_it):
        # the slash-joined path is what cannot be recorded, an id beside it does not
        # excuse it, and a bare file name is no source token, so it needs an id to
        # stand on. The id must be the one that HOLDS the claim, not any id: the lint
        # takes an id unfetched, so a bare "cite an id" would teach turning a skipped
        # citation into a decorative pass (guard-6180).
        named = []
        for f in sorted(unadjudicable, key=lambda f: (f["artifact"], f["start_line"]))[:6]:
            tok = re.search(r"provenance manifest: (.+?)\. The manifest structurally",
                            f.get("detail") or "")
            named.append("%s L%s-%s%s" % (
                Path(f["artifact"]).name, f["start_line"], f["end_line"],
                " (%s)" % tok.group(1) if tok else ""))
        if len(unadjudicable) > 6:
            named.append("%d more" % (len(unadjudicable) - 6))
        result["skip_reason"] = (
            "%d of the sampled citation(s) are NOT ADJUDICABLE from the "
            "provenance manifest -- the manifest structurally cannot record that "
            "citation class, so the decorative test could not run on them. This is "
            "NOT a pass (guard-1760) and NOT evidence any source went unread. "
            "They are: %s. Reading what they cite will not clear this, and a goal "
            "id beside a path does not excuse it: replace each slash-joined path "
            "with the goal id or board message id of the record that holds the "
            "claim, and name a file by its bare name, with no slash."
            % (len(unadjudicable), "; ".join(named)))
    else:
        result["verdict"] = "pass"
    return result
