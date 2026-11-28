"""Pins for the tree-node markdown section-union merge handler ().

Moves world/knowledge/tree/**/*.md from write-class (b) to (a). The decision and
the rejected alternatives live in
core/config/conventions/governed-store-write-classes.md (g-115-6954).

Every test here is mutation-validated in the goal's record: breaking the handler
must redden these, or they are decoration.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import coordination_merge as cm  # noqa: E402

H = cm.merge_tree_node_md


# ----------------------------------------------------------------- dispatch --
def test_tree_node_md_dispatches_to_the_section_union_handler():
    assert cm.merge_handler_for("world/knowledge/tree/system/foo.md") is H


def test_dispatch_survives_an_external_world_path():
    # world/ is an EXTERNAL user-supplied path, so the branch must not depend on
    # a literal leading "world/" segment (external-paths.md).
    assert cm.merge_handler_for(
        "/opt/x/World-Data/knowledge/tree/a/b/deep-node.md") is H


def test_does_not_hijack_the_tree_index_yaml():
    # _tree.yaml sits in the same directory and has its OWN handler. A branch
    # matching the directory rather than the .md suffix would steal it.
    h = cm.merge_handler_for("world/knowledge/tree/system/_tree.yaml")
    assert h is not None and h is not H


def test_does_not_claim_unrelated_markdown():
    # The journal .md has its own git merge driver; this handler must not take it.
    assert cm.merge_handler_for(
        "agents/echo/journal/2026/08/2026-08-22.md") is not H


def test_unregistered_path_still_returns_none():
    # The NEGATIVE control the positive dispatch tests need to mean anything.
    # `is not H` above passes whether the result is None or some other handler,
    # so on its own it cannot catch a branch widened into a catch-all. This
    # pins that an unregistered path resolves to NO handler at all.
    for path in ("README.md", "core/scripts/foo.py", "world/some-random-file.md"):
        assert cm.merge_handler_for(path) is None, path


# ------------------------------------------------------------------ merging --
def test_disjoint_sections_from_both_boxes_both_survive():
    a = b"# N\n\n## Alpha\nfrom box A\n"
    b = b"# N\n\n## Beta\nfrom box B\n"
    out = H(a, b)
    assert out is not None
    assert b"Alpha" in out and b"Beta" in out
    assert b"from box A" in out and b"from box B" in out


def test_merge_is_commutative_BYTE_FOR_BYTE():
    # The own-cloud mirror requires BYTE equality, not merely the same content:
    # two boxes see opposite (ours, theirs) by construction, and if they write
    # different bytes for the same logical merge the mirror reads it as
    # divergence and churns forever on a file the merge just "succeeded" on.
    #
    # THE ASSERTION STRENGTH IS THE POINT. This pin previously compared
    # sorted(out.split()) -- a multiset of whitespace-delimited TOKENS, which is
    # blind to ordering and so passed against a handler that was NOT commutative.
    # Measured : merge(a,b) emitted Alpha-then-Beta and merge(b,a)
    # emitted Beta-then-Alpha; the token-multiset form saw no difference. A
    # weaker assertion than the criterion it claims to enforce is indistinguish-
    # able from no assertion.
    a = b"# N\n\n## Alpha\nfrom box A\n"
    b = b"# N\n\n## Beta\nfrom box B\n"
    assert H(a, b) == H(b, a)


def test_same_date_two_section_case_is_commutative_and_loses_nothing():
    # The exact case that killed candidate (a) (whole-file front-matter LWW):
    # equal last_updated on both sides, one distinct section each. LWW picks a
    # whole file and the loser's section is lost; section-union must keep both,
    # and must do so byte-identically in either argument order.
    a = b"---\nlast_updated: 2026-08-22\n---\n\n## Alpha\nA body\n"
    b = b"---\nlast_updated: 2026-08-22\n---\n\n## Beta\nB body\n"
    out = H(a, b)
    assert out is not None
    assert b"A body" in out and b"B body" in out
    assert out == H(b, a)


def test_identical_sides_round_trip():
    a = b"# N\n\n## Alpha\nsame\n"
    out = H(a, a)
    assert out is not None and b"Alpha" in out


# ----------------------------------------------------------------- refusals --
def test_same_heading_divergence_REFUSES():
    # Returning None keeps the backend's safe-freeze. Auto-picking a side here is
    # exactly the silent corruption rb-3683 records.
    a = b"# N\n\n## Alpha\nA says x\n"
    b = b"# N\n\n## Alpha\nB says y\n"
    assert H(a, b) is None


def test_undecodable_side_REFUSES_and_is_never_read_as_empty():
    # A side that will not decode must never be treated as empty, nor lossily
    # decoded - either turns a one-sided edit into a whole-file overwrite.
    #
    # THE PAYLOAD IS LOAD-BEARING. An earlier version of this test used
    # b"\xff\xfe\x00bad", which carries NO '##' heading, so it lands entirely in
    # the preamble and the merge returns None for a reason that has nothing to do
    # with decoding. That pin passed with the decode guard REMOVED - measured,
    # mutation M2 of : 9/9 green against a handler that had been broken.
    # The bytes below decode cleanly under errors="ignore" into a well-formed,
    # DISJOINT section, so a lossy handler would merge them and return bytes.
    # Only a strict-decode refusal returns None here.
    good = b"# N\n\n## Beta\nfrom box B\n"
    lossy_would_merge = b"# N\n\n## Gamma\ncaf\xff\xfe more\n"
    assert H(lossy_would_merge, good) is None
    assert H(good, lossy_would_merge) is None


def test_an_ADDITIVE_section_does_NOT_survive_a_conflict_ELSEWHERE():
    """The refusal is WHOLE-FILE, not per-section: one diverged shared heading
    discards the other side's purely-additive section along with it.

    Measured against the handler directly in g-115-9816, after the sibling
    docstring's "same heading diverged on both sides" wording was read as a
    per-section collision test -- under which a side that only ADDS a heading
    nobody else touched should still merge. It does not. `merge_sections` is
    called with an EMPTY base, so the handler has no per-section authority to
    keep one hunk and drop another; any conflict refuses the whole file, and a
    one-sided edit is indistinguishable from a two-sided one at this layer.
    Both prior readings of this handler (content-indifferent; refuses only when
    both sides moved the SAME heading) were falsified by this case (guard-6585).

    The positive control is in-test on purpose: with Alpha left alone the
    IDENTICAL addition merges, so the refusal is attributable to the conflict
    elsewhere in the file and not to the addition itself.
    """
    ours_additive = b"# N\n\n## Alpha\nv1\n\n## Brand New\nonly on our side\n"
    theirs_edited = b"# N\n\n## Alpha\nv2 -- edited here\n"
    assert H(ours_additive, theirs_edited) is None
    assert H(theirs_edited, ours_additive) is None, \
        "refusal must not depend on argument order (the canonical side-sort)"

    # POSITIVE CONTROL -- same addition, Alpha byte-identical on both sides.
    theirs_clean = b"# N\n\n## Alpha\nv1\n"
    out = H(ours_additive, theirs_clean)
    assert out is not None and b"only on our side" in out


# ------------------------------------------------------------ known residual --
def test_KNOWN_RESIDUAL_a_deliberate_section_eviction_resurrects():
    """A deleted section comes BACK. This is the accepted cost of section-union.

    Not a bug report and not an aspiration -- a pin on measured behavior, so the
    residual is DEMONSTRATED rather than assumed (g-115-7071 outcome 4) and so a
    future change to it fails loudly here instead of surprising a reader.

    Mechanism: the base is absent, so the handler cannot tell "B deleted this
    section" from "A added this section" -- the two are byte-identical at this
    layer. Union therefore resurrects the evicted section. Every base-free merge
    has this property; it is not specific to the section algorithm.

    Why it is accepted: the alternative failure is worse in both directions.
    Treating an absent section as a deletion would let a box that merely has an
    OLDER copy silently delete a peer's live section, which is the whole-file
    data loss this handler exists to prevent, and the status quo it replaced
    (class (b) fence-only) froze the node permanently on ANY concurrent edit.
    Resurrection is visible and hand-correctable; silent deletion is neither.

    Detection is tracked by the follow-up goal filed from this goal.

    g-115-10044: this is the BASE-LESS residual, and it is still live wherever no
    base can be proven (a node with no snapshot yet, a baseline the snapshot does
    not hash to, and the daemon _put paths, which pass none). With a
    last-reconciled base the same pair is honored: see
    test_with_a_base_a_deliberate_eviction_is_HONORED_not_resurrected below.
    """
    full = b"# N\n\n## Alpha\nkeep\n\n## Doomed\nDELETE ME\n"
    evicted = b"# N\n\n## Alpha\nkeep\n"
    out = H(evicted, full)
    assert out is not None
    assert b"DELETE ME" in out, "residual changed -- re-read this test's docstring"


# ------------------------------------------- front-matter reconcile () --
# Before this landed, merge_sections' preamble branch had three outcomes:
# identical / one-side-empty / CONFLICT. A tree node ALWAYS carries non-empty
# front matter on both sides, so the middle branch was unreachable for this
# store and any front-matter difference froze the node unconditionally.
# Measured <preamble>-conflict share of DIVERGED nodes: 16/16 cc-05, 3/3 cc-07.

def _node(last_updated, source, body="## Alpha\nshared body\n", topic="T"):
    return (
        "---\n"
        f'topic: "{topic}"\n'
        f"last_updated: '{last_updated}'\n"
        "last_update_trigger:\n"
        "  type: goal_execution\n"
        f'  source: "{source}"\n'
        "---\n\n"
        f"{body}"
    ).encode("utf-8")


def test_front_matter_only_divergence_now_CONVERGES():
    # THE DEFECT. Same body, different provenance stamp -- the shape every
    # cross-box tree write produces, because every writer bumps these two keys.
    a = _node("2026-08-26", "box A wrote this")
    b = _node("2026-08-24", "box B wrote this")
    out = H(a, b)
    assert out is not None, "front-matter-only divergence must no longer freeze"
    assert b"shared body" in out


def test_front_matter_reconcile_is_commutative_BYTE_FOR_BYTE():
    # Commutativity is this handler's load-bearing property: two boxes see
    # opposite (ours, theirs), and a non-commutative merge means perpetual
    # mirror divergence on a file the merge just reported success on.
    a = _node("2026-08-26", "box A wrote this")
    b = _node("2026-08-24", "box B wrote this")
    ab, ba = H(a, b), H(b, a)
    # MUST assert non-None FIRST. Mutation-tested 2026-08-26: with the reconcile
    # disabled both sides are None and a bare `ab == ba` passes trivially --
    # the same "weaker assertion than the criterion it claims to enforce" defect
    # this file's other commutativity pin was corrected for in .
    assert ab is not None and ba is not None
    assert ab == ba


def test_LWW_keeps_the_later_last_updated():
    a = _node("2026-08-26", "newer")
    b = _node("2026-08-24", "older")
    out = H(a, b).decode()
    assert "2026-08-26" in out
    assert '"newer"' in out or "newer" in out


def test_equal_last_updated_tiebreak_is_deterministic_and_commutative():
    # NOT an edge case: measured 3 of 16 cc-05 nodes (19%) had equal dates on
    # both sides. A timestamp-only rule cannot decide these, so the tiebreak
    # must be content-derived -- the caller's canonical side-sort.
    a = _node("2026-08-26", "box A")
    b = _node("2026-08-26", "box B")
    out = H(a, b)
    assert out is not None
    assert out == H(b, a)


def test_losers_trigger_is_DEMOTED_not_dropped():
    # guard-4401: the front matter IS the provenance chain on these nodes and
    # several entries carry RETRACTIONS of earlier figures, so dropping the
    # loser silently deletes a correction.
    import yaml
    a = _node("2026-08-26", "winner source")
    b = _node("2026-08-24", "loser source")
    out = H(a, b).decode()
    fm = yaml.safe_load(out[3:out.index("\n---", 3)])
    trig = fm["last_update_trigger"]
    assert trig["source"] == "winner source"
    assert "loser source" in trig.values(), "loser's provenance was dropped"


def test_demotion_never_produces_a_duplicate_key():
    # guard-2388: YAML forbids duplicate keys, safe_load raises nothing and
    # silently keeps only the LAST -- so "the key is present" is NOT evidence
    # your value survived. Assert on the PARSED mapping, and that the raw block
    # carries exactly one `source:` line.
    a = _node("2026-08-26", "winner")
    b = _node("2026-08-24", "loser")
    out = H(a, b).decode()
    block = out[3:out.index("\n---", 3)]
    assert block.count("\n  source:") == 1, block
    prior = [k for k in __import__("yaml").safe_load(block)["last_update_trigger"]
             if str(k).startswith("prior_source_")]
    assert prior == ["prior_source_1"], prior


def test_demotion_increments_past_existing_prior_sources():
    import yaml
    a = ("---\ntopic: \"T\"\nlast_updated: '2026-08-26'\n"
         "last_update_trigger:\n  type: goal_execution\n  source: \"newest\"\n"
         "  prior_source_1: \"old one\"\n---\n\n## Alpha\nshared body\n").encode()
    b = _node("2026-08-24", "loser")
    out = H(a, b)
    assert out is not None
    trig = yaml.safe_load(out.decode()[3:out.decode().index("\n---", 3)])["last_update_trigger"]
    assert trig["prior_source_1"] == "old one", "an existing prior_source was clobbered"
    assert trig["prior_source_2"] == "loser"


def test_a_difference_OUTSIDE_the_provenance_keys_still_REFUSES():
    # THE FAIL-SAFE. A body-derived field has its own progression semantics
    # (guard-1170: last_updated is deliberately NOT a field-poke freshness
    # signal), so it must never be silently decided by an LWW on a key its
    # writers do not bump. Refusing reproduces the pre-existing freeze exactly.
    a = _node("2026-08-26", "s", topic="Topic A")
    b = _node("2026-08-24", "s", topic="Topic B")
    assert H(a, b) is None


def test_body_section_conflict_still_REFUSES_even_when_front_matter_reconciles():
    # The residual freeze (d) deliberately retains: same-heading divergence is
    # the one case where freezing is the right answer. Reconciling the preamble
    # must not weaken it.
    a = _node("2026-08-26", "A", body="## Alpha\nA says x\n")
    b = _node("2026-08-24", "B", body="## Alpha\nB says y\n")
    assert H(a, b) is None


def test_MEASURED_LIMIT_leading_prose_divergence_still_REFUSES():
    # merge_sections defines <preamble> as everything before the first `## `
    # heading -- front matter AND any leading prose. Measured 2026-08-26 on
    # cc-07: of 3 diverged nodes, 2 were front-matter-only and 1 was PROSE-only
    # (product-world-model.md, whose `**Last refresh**` pointer lives above the
    # first heading). This fix addresses the front-matter half ONLY; a
    # prose-divergent node still freezes, by design, because auto-picking prose
    # is the silent corruption rb-3683 records.
    a = _node("2026-08-26", "s", body="pointer: A\n\n## Alpha\nshared body\n")
    b = _node("2026-08-26", "s", body="pointer: B\n\n## Alpha\nshared body\n")
    assert H(a, b) is None


# ------------------------------------------- value-idempotent demotion () --
def test_a_source_already_recorded_as_prior_is_not_demoted_again():
    """THE RATCHET. The caller tests the loser only against the winner's CURRENT
    `source`, so a provenance string demoted by an EARLIER merge passed that test
    and was appended AGAIN under a fresh key. Growth was then driven by SYNC
    FREQUENCY, not by how many distinct passes happened. Measured on
    program-alignment-health.md: two exact-duplicate pairs, ~6.6 KB, on a node
    already over the Read cap.
    """
    import yaml
    a = ("---\ntopic: \"T\"\nlast_updated: '2026-08-26'\n"
         "last_update_trigger:\n  type: goal_execution\n  source: \"newest\"\n"
         "  prior_source_1: \"loser\"\n---\n\n## Alpha\nshared body\n").encode()
    b = _node("2026-08-24", "loser")
    out = H(a, b)
    assert out is not None
    block = out.decode()[3:out.decode().index("\n---", 3)]
    trig = yaml.safe_load(block)["last_update_trigger"]
    priors = [k for k in trig if str(k).startswith("prior_source")]
    assert priors == ["prior_source_1"], f"re-demoted an already-recorded source: {priors}"
    values = [v for k, v in trig.items() if str(k) in ("source",) or str(k).startswith("prior_source")]
    assert len(values) == len(set(values)), f"duplicate provenance values: {values}"


def test_re_demoting_a_known_source_produces_ZERO_CHURN():
    """Dedup is not merely tidier — it is what stops the write amplification.

    The caller reuses the winner's front matter VERBATIM when `merged == win`, so
    returning the trigger unchanged means the file is not rewritten at all. If this
    ever regresses to appending-then-comparing, the bytes move on every sync and the
    node grows even when nothing was learned.
    """
    a = ("---\ntopic: \"T\"\nlast_updated: '2026-08-26'\n"
         "last_update_trigger:\n  type: goal_execution\n  source: \"newest\"\n"
         "  prior_source_1: \"loser\"\n---\n\n## Alpha\nshared body\n").encode()
    b = _node("2026-08-24", "loser")
    out = H(a, b).decode()
    assert out[3:out.index("\n---", 3)] == a.decode()[3:a.decode().index("\n---", 3)], \
        "front matter was rewritten for a provenance we already had"


def test_the_bare_prior_source_key_without_a_digit_is_also_matched():
    """`prior_source` (no digit) exists in live nodes. The N-scan only reads keys
    ending in digits, so a bare key would never suppress a re-demotion and would
    ratchet forever — which is exactly one of the two duplicate pairs measured.
    """
    import yaml
    a = ("---\ntopic: \"T\"\nlast_updated: '2026-08-26'\n"
         "last_update_trigger:\n  type: goal_execution\n  source: \"newest\"\n"
         "  prior_source: \"loser\"\n---\n\n## Alpha\nshared body\n").encode()
    b = _node("2026-08-24", "loser")
    out = H(a, b)
    assert out is not None
    trig = yaml.safe_load(out.decode()[3:out.decode().index("\n---", 3)])["last_update_trigger"]
    assert "prior_source_1" not in trig, "bare prior_source did not suppress re-demotion"


def test_a_genuinely_NEW_source_is_still_demoted():
    """Anti-vacuity twin: dedup must not become 'never demote anything'. Without
    this, deleting the append entirely would pass every test above.
    """
    import yaml
    a = ("---\ntopic: \"T\"\nlast_updated: '2026-08-26'\n"
         "last_update_trigger:\n  type: goal_execution\n  source: \"newest\"\n"
         "  prior_source_1: \"something else\"\n---\n\n## Alpha\nshared body\n").encode()
    b = _node("2026-08-24", "loser")
    trig = __import__("yaml").safe_load(
        H(a, b).decode()[3:H(a, b).decode().index("\n---", 3)])["last_update_trigger"]
    assert trig["prior_source_2"] == "loser", "a genuinely new provenance was dropped"
    assert trig["prior_source_1"] == "something else"


# ------------------------------------- with a last-reconciled BASE () --
# The base is the bytes THIS box last reconciled with the store. merge_sections
# already merges three-way when handed one and was handed "" until now, so every
# pair below is one the BASE-LESS handler refuses or resurrects, and each test
# carries that base-less run as its own negative control: a pass cannot be read
# as "the pair was never hard". Break the handler's use of `base` and the
# positive halves fail, which is what the mutation proof in the goal measures.
BASE = b"# N\n\n## Alpha\nv1\n\n## Beta\nb1\n"
ALPHA_EDITED = b"# N\n\n## Alpha\nv2 edited here\n\n## Beta\nb1\n"
BETA_EDITED = b"# N\n\n## Alpha\nv1\n\n## Beta\nb2 edited there\n"
GAMMA_ADDED = BASE + b"\n## Gamma\nadded by the peer\n"


def test_the_tree_node_handler_declares_it_takes_a_base_and_no_registered_handler_does():
    # The backend passes `base=` only to a handler that says it takes one, so every
    # other handler keeps the two-argument call it always had.
    assert H.takes_base is True
    assert cm.merge_handler_for("world/knowledge/tree/system/foo.md").takes_base is True
    assert [h for h in set(cm._HANDLERS.values()) if getattr(h, "takes_base", False)] == []


def test_with_a_base_a_ONE_SIDED_edit_merges_in_both_argument_orders():
    # guard-6585's refusal, flipped: ours edited Alpha, theirs only ADDED Gamma.
    assert H(ALPHA_EDITED, GAMMA_ADDED) is None, "negative control: base-less refuses"
    out = H(ALPHA_EDITED, GAMMA_ADDED, base=BASE)
    assert out is not None
    assert b"v2 edited here" in out and b"added by the peer" in out and b"b1" in out
    assert b"\nv1\n" not in out and b"<<<<<<<" not in out
    assert H(GAMMA_ADDED, ALPHA_EDITED, base=BASE) == out


def test_with_a_base_disjoint_edits_by_the_two_boxes_merge_and_commute_BYTE_FOR_BYTE():
    # The two-box case as a pure function: each box edited a DIFFERENT section of
    # one base. Commutativity is asserted on the bytes (guard-907), after a
    # non-None check, so two refusals cannot pass as "equal".
    assert H(ALPHA_EDITED, BETA_EDITED) is None, "negative control: base-less refuses"
    out = H(ALPHA_EDITED, BETA_EDITED, base=BASE)
    back = H(BETA_EDITED, ALPHA_EDITED, base=BASE)
    assert out is not None and back is not None
    assert b"v2 edited here" in out and b"b2 edited there" in out
    assert out == back


def test_with_a_base_a_section_BOTH_sides_changed_differently_still_REFUSES():
    theirs = b"# N\n\n## Alpha\nv3 edited by the other box\n\n## Beta\nb1\n"
    assert H(ALPHA_EDITED, theirs, base=BASE) is None
    assert H(theirs, ALPHA_EDITED, base=BASE) is None, \
        "refusal must not depend on argument order"
    # POSITIVE CONTROL: the same ours merges once the other box edited ANOTHER section.
    assert H(ALPHA_EDITED, BETA_EDITED, base=BASE) is not None


def test_with_a_base_a_deliberate_eviction_is_HONORED_not_resurrected():
    # The KNOWN_RESIDUAL pair with the base it lacked (, guard-3645): the
    # stale box still holds the section UNCHANGED from the base, so its copy is not
    # an edit and the other box's deletion stands.
    full = b"# N\n\n## Alpha\nkeep\n\n## Doomed\nDELETE ME\n"
    stale_but_edited = b"# N\n\n## Alpha\nkeep v2\n\n## Doomed\nDELETE ME\n"
    evicted = b"# N\n\n## Alpha\nkeep\n"
    assert b"DELETE ME" in H(full, evicted), \
        "negative control: base-less, the evicted section comes back"
    assert H(stale_but_edited, evicted) is None, \
        "negative control: base-less, the stale box's other edit makes it a conflict"
    out = H(stale_but_edited, evicted, base=full)
    assert out is not None
    assert b"DELETE ME" not in out and b"keep v2" in out
    assert H(evicted, stale_but_edited, base=full) == out


def test_with_a_base_a_section_MODIFIED_on_one_side_and_DELETED_on_the_other_is_KEPT():
    # Modify/delete is not resolved toward the deletion: a real edit survives it.
    full = b"# N\n\n## Alpha\nkeep\n\n## Doomed\nOLD TEXT\n"
    deleted = b"# N\n\n## Alpha\nkeep\n"
    modified = b"# N\n\n## Alpha\nkeep\n\n## Doomed\nNEW TEXT after a real edit\n"
    out = H(modified, deleted, base=full)
    assert out is not None and b"NEW TEXT after a real edit" in out
    assert H(deleted, modified, base=full) == out


def test_with_a_base_the_front_matter_bumps_of_both_boxes_still_reconcile():
    # The shape every cross-box tree write produces: EVERY writer bumps
    # last_updated and last_update_trigger, so the pair differs in front matter AND
    # in two different body sections.
    base = _node("2026-08-20", "base writer", body="## Alpha\nv1\n\n## Beta\nb1\n")
    a = _node("2026-08-26", "box A", body="## Alpha\nv2 by A\n\n## Beta\nb1\n")
    b = _node("2026-08-24", "box B", body="## Alpha\nv1\n\n## Beta\nb2 by B\n")
    assert H(a, b) is None, "negative control: base-less, Alpha and Beta each differ"
    out = H(a, b, base=base)
    back = H(b, a, base=base)
    assert out is not None and back is not None
    assert b"v2 by A" in out and b"b2 by B" in out and b"2026-08-26" in out
    assert out == back


def test_an_undecodable_base_is_NO_base_not_a_guess():
    assert H(ALPHA_EDITED, GAMMA_ADDED, base=b"\xff\xfe\x00bad") is None, \
        "an undecodable base must fall back to the base-less refusal"
    assert H(ALPHA_EDITED, GAMMA_ADDED, base=BASE) is not None, "positive control"


def test_an_empty_or_absent_base_is_byte_identical_to_the_union_it_was():
    for a, b in ((b"# N\n\n## Alpha\nfrom box A\n", b"# N\n\n## Beta\nfrom box B\n"),
                 (_node("2026-08-26", "A"), _node("2026-08-24", "B")),
                 (ALPHA_EDITED, BETA_EDITED)):
        assert H(a, b, base=None) == H(a, b) == H(a, b, base=b"")


def test_the_base_decides_what_counts_as_a_deletion_so_the_caller_owns_its_proof():
    """Not a defect: a pin on what "trusts its base" means. A base holding a
    section that NEITHER side ever had reads the other side's real section as
    something this side deleted, and the merge drops it. The handler cannot see
    that, which is why OwnCloudBackend._merge_base_for proves the bytes against
    the manifest md5 and the unchanged mirror before it passes one."""
    ours = b"# N\n\n## Alpha\nv2\n"
    theirs = b"# N\n\n## Alpha\nv1\n\n## Peer\nthe peer's real section\n"
    right_base = b"# N\n\n## Alpha\nv1\n"
    wrong_base = theirs
    assert b"the peer's real section" in H(ours, theirs, base=right_base)
    wrong = H(ours, theirs, base=wrong_base)
    assert wrong is not None and b"the peer's real section" not in wrong


def _chain(date, source, priors, intro="", body="## Alpha\nshared body\n"):
    kept = "".join(f'  prior_source_{i}: "{p}"\n' for i, p in enumerate(priors, 1))
    return (f'---\nlast_updated: "{date}"\nlast_update_trigger:\n'
            f'  source: "{source}"\n{kept}---\n{intro}\n{body}').encode()


def test_with_a_base_an_ARCHIVED_provenance_chain_stays_archived_on_the_same_date():
    """: the base proves the chain-carrying side never moved, so the
    equal-date tie-break must not hand its entries back."""
    base = _chain("2026-08-24", "newest pass", ["old two", "old one"])
    pruned = _chain("2026-08-24", "newest pass", [])
    stale_grew = base + b"\n## Beta\nfrom the peer\n"
    for stale in (base, stale_grew):
        for a, b in ((pruned, stale), (stale, pruned)):
            out = H(a, b, base=base)
            assert out is not None and b"prior_source" not in out, out
            assert (b"from the peer" in out) == (stale is stale_grew)
    # The control: with no base nothing can tell archived from never-had.
    assert b"old one" in H(pruned, base)


def test_with_a_base_a_one_sided_change_to_a_BODY_DERIVED_key_converges():
    """The date reconcile refuses any key outside the two provenance keys, so
    only the base can tell which side moved this one."""
    base = _chain("2026-08-24", "newest pass", [])
    moved = base.replace(b"---\nlast_updated", b"---\nconfidence: 0.9\nlast_updated", 1)
    for a, b in ((moved, base), (base, moved)):
        assert b"confidence: 0.9" in (H(a, b, base=base) or b"")
    assert H(moved, base) is None, "control: base-less still refuses"


def test_with_a_base_BOTH_sides_writing_front_matter_still_demotes_the_loser():
    base = _chain("2026-08-24", "base pass", [])
    a = _chain("2026-08-26", "pass A", ["base pass"])
    b = _chain("2026-08-25", "pass B", ["base pass"])
    out = H(a, b, base=base)
    assert out == H(b, a, base=base)
    assert b"pass A" in out and b"pass B" in out and b"base pass" in out


def test_with_a_base_a_RETIRED_key_on_the_base_does_not_hide_the_unchanged_side():
    base = _chain("2026-08-24", "newest pass", ["old one"]).replace(
        b"---\nlast_updated", b"---\nparent: gone\nlast_updated", 1)
    # An EARLIER date on the changed side: the date reconcile alone would
    # take the unchanged one, so only the base comparison keeps the prune.
    pruned = _chain("2026-08-23", "newest pass", [])
    for a, b in ((pruned, base), (base, pruned)):
        out = H(a, b, base=base)
        assert out is not None and b"prior_source" not in out, out
