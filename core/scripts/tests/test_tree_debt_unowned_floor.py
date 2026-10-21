""" — the debt FLOOR fires on debt a standard /tree maintain pass
can REACH, not on debt it may only CITE.

The Phase 8.8 floor arm compared `total` (ACTIONABLE debt, g-115-5421) against
debt_floor (50). But the OWNERSHIP paragraph of /tree maintain licenses a pass
to CITE a candidate — skip it as worked — only in the strongest form:
owner_match == "title" AND owner_open. On this live tree 103 actionable rows
were 34 title-open (citable) + 69 the pass must ACT on, so the floor fired on
debt a standard pass cannot drain; four consecutive passes moved 0/1/0/0 rows
and the floor re-fired on the same number every cycle.

The fix adds the split to the code-derived number instead of making prose
hand-sum annotated candidate lists (the class of defect g-115-5421 fixed for
low_utility):
  * `tree.py read --debt` (and therefore `tree-read.sh --debt`) gains
    `owned_by_open` — the actionable distill rows a pass is licensed to CITE
    — and `unowned_actionable` — total minus that, the rows the pass must ACT
    on (decompose rows included: the owner join is scoped to read-cap distill
    rows, and the floor's fail direction is toward FIRING).
  * `total`, the backlog predicate (threshold * 3) and post_run_debt are
    UNCHANGED — the floor is the only site the split applies to.

Ownership semantics (the A2 ruling for this goal): "owned" means
owner_match == "title" AND owner_open is True — NOTHING weaker.
  * A description-match open owner is NOT citable: it may be a census goal
    that merely ENUMERATES the node (the measured trap behind the title
    outranks description ranking, g-115-4077). A pass would ACT on such a
    row, so excluding it would undercount the debt a pass can reach.
  * A terminal owner is NOT citable (nobody is on it — "has anyone looked"
    answers a different reader question than "can this pass cite it").
  * A row with NO annotation counts as UNOWNED: the owner join is fail-open
    (an unreadable store leaves owner_match/owner_open all-None), and the
    floor must fail toward FIRING, not toward a silent exemption — exactly
    the way the over-flag class hid in g-115-5421.

What this file pins:
  A. the owned_open_distill_count helper's predicate (strongest form only,
     dict shape accepted, input never mutated, fail-open rows unowned).
  B. the --debt SPLIT on a seeded world (CLI subprocess): title-open counts
     as citable; description-open, terminal, and no-owner rows count as
     unowned; a world with NO aspiration store fail-opens to unowned == total.
  C. the prose: digest Phase 8.8's floor arm consumes `unowned_actionable`,
     its cadence arm and the backlog-mode arm keep `total`, Phase 8.7 is
     untouched, and the debt_floor config comment names the field.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = SCRIPT_DIR.parents[2]
TREE_PY = CORE_SCRIPTS / "tree.py"

DIGEST = REPO_ROOT / "core" / "config" / "aspirations-loop-digest.md"
ASPIRATIONS_YAML = REPO_ROOT / "core" / "config" / "aspirations.yaml"

# ── tree.py import (spec loader, same pattern as the  file) ────
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
_spec = importlib.util.spec_from_file_location("tree_engine_g12249", TREE_PY)
tree_engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tree_engine)

# Proven read-cap body: 4,000 "plain payload text line" lines fire crit3
# (token cap) with zero retrieval stats, so crit1/crit2 never fire and the
# trigger is a read-cap arm (same shape the  annotation tests use).
NODE_BODY = "## Architecture overview\n" + ("plain payload text line\n" * 4000)
_READ_CAP = ("oversized_append_grown", "oversized_not_append_grown")


# ── A. the helper's predicate ────────────────────────────────────────────

class TestOwnedOpenDistillCount:

    @staticmethod
    def _row(trigger, match=None, open_=None):
        row = {"key": "k", "trigger": trigger}
        row["owner_match"] = match
        row["owner_open"] = open_
        return row

    def test_counts_only_title_match_on_an_open_goal(self):
        cands = [
            self._row("oversized_append_grown", "title", True),        # counts
            self._row("oversized_not_append_grown", "title", False),   # terminal: nobody is on it
            self._row("oversized_append_grown", "description", True),  # census class
            self._row("oversized_not_append_grown", None, None),       # unannotated
            self._row("large_mediocre"),                               # no owner fields at all
            self._row("low_utility", "title", True),                   # not actionable, period
        ]
        assert tree_engine.owned_open_distill_count(cands) == 1, (
            "citable means the strongest form ONLY: owner_match == 'title' "
            "AND owner_open is True. A description-match open owner may be a "
            "census goal that merely enumerates the node (the pass would ACT "
            "on it, so counting it as citable undercounts reachable debt); "
            "a terminal owner means nobody is on it; an unannotated row "
            "counts as UNOWNED because the join is fail-open and the floor's "
            "fail direction is toward firing (g-115-5421's over-flag class "
            "hid exactly that way)")

    def test_accepts_include_skipped_dict_shape(self):
        wrapped = {
            "candidates": [
                self._row("oversized_append_grown", "title", True),
                self._row("low_utility", "title", True),
            ],
            "skipped": [{"node_key": "s", "skip_reason": "no_feedback"}],
        }
        assert tree_engine.owned_open_distill_count(wrapped) == 1

    def test_never_mutates_the_input(self):
        cands = [self._row("oversized_append_grown", "title", True)]
        snapshot = [dict(c) for c in cands]
        tree_engine.owned_open_distill_count(cands)
        assert cands == snapshot

    def test_owner_open_must_be_truthy_title_alone_is_not_enough(self):
        # owner_match 'title' beside a missing/None owner_open is the
        # "strength unknown" case (owned_by present, join failed to rank):
        # it must NOT count as citable — a pass citing it without the open
        # signal would skip live debt.
        assert tree_engine.owned_open_distill_count(
            [self._row("oversized_append_grown", "title", None)]) == 0
        assert tree_engine.owned_open_distill_count(
            [self._row("oversized_append_grown", "title")]) == 0

    def test_complement_identity_against_actionable_count(self):
        cands = [
            self._row("oversized_append_grown", "title", True),
            self._row("oversized_not_append_grown", "description", True),
            self._row("oversized_not_append_grown", None, None),
            self._row("large_mediocre"),
            self._row("low_utility", "title", True),
        ]
        actionable = tree_engine.actionable_distill_count(cands)
        owned = tree_engine.owned_open_distill_count(cands)
        assert actionable == 4
        assert owned == 1
        # unowned_actionable = actionable + decompose - owned; with 0
        # decompose the helper pair is the whole arithmetic the CLI exposes.
        assert actionable - owned == 3


# ── B. the --debt split through the real join, on a seeded world ─────────

def _seed_world(base: Path, name: str, goals=None) -> Path:
    """A 4-node tree (one read-cap body each) with an OPTIONAL aspiration
    store. With no store the join fail-opens and every row is unowned."""
    world = base / name
    (world / "knowledge" / "tree").mkdir(parents=True)
    nodes = [
        # stem -> live-store owner below:
        "titled-open",       # title match, pending   -> CITE (counts owned)
        "desc-open",         # description only, pending -> ACT (unowned)
        "titled-terminal",   # title match, completed    -> ACT (unowned)
        "orphan-node",       # nobody                        -> ACT (unowned)
    ]
    for stem in nodes:
        (world / "knowledge" / "tree" / (stem + ".md")).write_text(
            NODE_BODY, encoding="utf-8")
    leaves = "".join(
        "  {0}:\n"
        "    file: world/knowledge/tree/{0}.md\n"
        "    summary: {0}\n"
        "    depth: 1\n"
        "    parent: root\n"
        "    children: []\n"
        "    child_count: 0\n"
        "    retrieval_count: 0\n"
        "    times_helpful: 0\n"
        "    times_noise: 0\n"
        "    utility_ratio: 0.0\n"
        "".format(stem)
        for stem in nodes)
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(
        "nodes:\n"
        "  root:\n"
        "    file: null\n"
        "    summary: Root node\n"
        "    depth: 0\n"
        "    children: []\n"
        "    child_count: 0\n"
        "    retrieval_count: 2\n"
        "    times_helpful: 2\n"
        "    times_noise: 0\n"
        "    utility_ratio: 0.9\n"
        + leaves +
        "last_updated: '2026-01-01'\n"
        "entity_index: {}\n",
        encoding="utf-8")
    if goals is not None:
        (world / "aspirations.jsonl").write_text(
            json.dumps({"id": "asp-floor-test", "goals": goals}) + "\n",
            encoding="utf-8")
    return world


def _run_cli(world: Path, args: list) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world / "meta")
    env["MIND_AGENT"] = "alpha"
    (world / "meta").mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, str(TREE_PY), *args],
        input=None, text=True, env=env, cwd=str(REPO_ROOT),
        capture_output=True, timeout=60,
    )


class TestDebtSplitOnSeededWorld:

    def test_title_open_is_citable_the_rest_are_unowned(self, tmp_path):
        world = _seed_world(tmp_path, "split", goals=[
            # THE CENSUS GOAL: enumerates desc-open in its description, names
            # nothing in the title — it must resolve desc-open as a
            # description match (open) and therefore NOT as citable.
            {"id": "g-floor-census", "title": "Sweep census of over-cap nodes",
             "description": "counted: desc-open among others", "status": "pending"},
            {"id": "g-floor-open",
             "title": "titled-open node exceeds the read cap",
             "description": "", "status": "pending"},
            {"id": "g-floor-done",
             "title": "titled-terminal node exceeds the read cap",
             "description": "", "status": "completed"},
        ])
        proc = _run_cli(world, ["read", "--debt"])
        assert proc.returncode == 0, (
            "tree.py read --debt failed:\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        out = json.loads(proc.stdout)
        assert out["total"] == 4 and out["distill_actionable"] == 4, (
            "fixture must produce 4 read-cap candidates (one per node); a "
            "different total means the body stopped firing crit3 — re-derive "
            f"the fixture before touching the split. got: {out}")
        assert out["raw"] == {"distill": 4, "distill_low_utility": 0}
        assert out["owned_by_open"] == 1, (
            "exactly the title-match PENDING goal is citable; the "
            "description-match census goal, the terminal owner and the "
            "orphan all count as unowned (the pass would ACT on them)")
        assert out["unowned_actionable"] == 3
        assert out["unowned_actionable"] == out["total"] - out["owned_by_open"]
        # The numbers the floor does NOT use must be untouched by the split:
        assert out["backlog_trigger"] == 120 and out["backlog_armed"] is False
        assert out["cleared"] is True and out["threshold"] == 40

    def test_world_without_a_store_fails_open_to_unowned(self, tmp_path):
        # No aspirations.jsonl -> the join fail-opens -> every row unowned ->
        # unowned == total. The floor still sees the full debt: fail toward
        # FIRING, never toward a silent exemption.
        world = _seed_world(tmp_path, "nostore")
        proc = _run_cli(world, ["read", "--debt"])
        assert proc.returncode == 0, (
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        out = json.loads(proc.stdout)
        assert out["total"] == 4
        assert out["owned_by_open"] == 0, (
            "an unreadable/absent store must leave every row unannotated "
            "(owned_by/owner_match/owner_open all None) — a partial "
            "annotation reading as 'owned' would exempt live debt")
        assert out["unowned_actionable"] == 4

    def test_live_annotation_reads_expected_strengths(self, tmp_path):
        """The seam the other tests straddle: the REAL join into the REAL
        rows, asserting the emitted strengths the split then counts from."""
        world = _seed_world(tmp_path, "annot", goals=[
            {"id": "g-floor-census", "title": "Sweep census of over-cap nodes",
             "description": "counted: desc-open among others", "status": "pending"},
            {"id": "g-floor-open",
             "title": "titled-open node exceeds the read cap",
             "description": "", "status": "pending"},
            {"id": "g-floor-done",
             "title": "titled-terminal node exceeds the read cap",
             "description": "", "status": "completed"},
        ])
        proc = _run_cli(world, ["read", "--distill-candidates"])
        assert proc.returncode == 0, (
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        rows = {c["key"]: c for c in json.loads(proc.stdout)}
        assert sorted(rows) == ["desc-open", "orphan-node",
                                "titled-open", "titled-terminal"]
        assert all(c["trigger"] in _READ_CAP for c in rows.values()), (
            "fixture bodies must stay on the read-cap arms (the annotation "
            "is scoped to them)")
        assert (rows["titled-open"]["owner_match"],
                rows["titled-open"]["owner_open"]) == ("title", True)
        assert (rows["desc-open"]["owner_match"],
                rows["desc-open"]["owner_open"]) == ("description", True), (
            "the census goal resolves as description-only: a mention is not "
            "a claim, and the split must treat it as unowned")
        assert (rows["titled-terminal"]["owner_match"],
                rows["titled-terminal"]["owner_open"]) == ("title", False)
        assert (rows["orphan-node"]["owner_match"],
                rows["orphan-node"]["owner_open"]) == (None, None)


# ── C. the prose: the floor arm consumes the split; the others keep total ─

class TestDigestProse:

    @staticmethod
    def _digest() -> str:
        return DIGEST.read_text(encoding="utf-8")

    def test_floor_arm_consumes_unowned_actionable(self):
        text = self._digest()
        assert "IF (last_maintain_at older than hours_cadence) OR (unowned_actionable >= debt_floor):" in text, (
            "the Phase 8.8 FLOOR arm must compare unowned_actionable against "
            "debt_floor — comparing `total` re-arms the defect: the floor "
            "counted rows a standard pass may only CITE and re-fired forever "
            "on debt it cannot drain (g-115-12249)")

    def test_cadence_arm_and_backlog_arm_keep_total(self):
        # The cadence arm (last_maintain_at older than hours_cadence) and the
        # backlog-mode arm (--backlog when debt >= debt_floor * 3) are
        # unchanged: the split applies to the FLOOR comparison only.
        text = self._digest()
        assert "last_maintain_at older than hours_cadence" in text
        assert "→ /tree maintain (--backlog when debt >= debt_floor * 3)" in text

    def test_phase_87_still_uses_total(self):
        # Phase 8.7 (interval_goals AND debt>threshold) is the OTHER debt
        # consumer and keeps `total` — widening the split to it would change
        # when the per-goal-count backstop fires.
        text = self._digest()
        assert "Phase 8.7   Every `tree_debt_check.interval_goals` AND debt>threshold: /tree maintain" in text

    def test_debt_floor_config_comment_names_the_field(self):
        text = ASPIRATIONS_YAML.read_text(encoding="utf-8")
        line = [l for l in text.splitlines() if l.strip().startswith("debt_floor:")]
        assert line, "maintenance_cadence.tree_maintain.debt_floor must exist"
        assert "unowned_actionable" in line[0] and "g-115-12249" in line[0], (
            "the debt_floor comment must name the field the floor now "
            "consumes (unowned_actionable) and this goal, so a reader of the "
            "config does not re-derive the total-vs-unowned split by hand: "
            f"{line[0].strip()[:120]}")
