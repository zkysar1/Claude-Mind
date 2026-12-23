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
  D. (g-115-13422) the floor also skips PROACTIVE read-cap rows still below
     the cap itself: the helper's predicate, the --debt groups on a seeded
     world (an exempt under-cap row and an unexempt under-cap row leave
     unowned_actionable; an unexempt over-cap row, an exempt over-cap row and
     a large_mediocre row stay in it), the cap boundary, the partition
     identity, and the rationale record.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = SCRIPT_DIR.parents[2]
TREE_PY = CORE_SCRIPTS / "tree.py"

DIGEST = REPO_ROOT / "core" / "config" / "aspirations-loop-digest.md"
ASPIRATIONS_YAML = REPO_ROOT / "core" / "config" / "aspirations.yaml"
RATIONALE = REPO_ROOT / "core" / "config" / "rationale" / "tree-debt-floor-unowned.md"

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

    # The Phase 8.8 arms moved from digest prose into tree-maintain-cadence.py
    # (research item 196); these pin the same rules on the script, which
    # the digest reaches through loop-tail.sh (item 402).
    @staticmethod
    def _cadence():
        spec = importlib.util.spec_from_file_location(
            "tree_maintain_cadence", CORE_SCRIPTS / "tree-maintain-cadence.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_floor_arm_consumes_unowned_actionable(self):
        assert "Bash: loop-tail.sh" in self._digest()
        assert '"tree-maintain-cadence.sh"' in (CORE_SCRIPTS / "loop-tail.py").read_text(encoding="utf-8")
        mod = self._cadence()
        from datetime import datetime
        now = datetime(2026, 12, 19, 12, 0, 0)
        fresh = {"last_maintain_at": "2026-12-19T11:00:00"}
        cfg = {"hours_cadence": 8.0, "debt_floor": 50, "tight_zone_skip": False}
        # total over the floor but unowned under it: the floor arm must NOT fire
        # (comparing `total` re-arms : rows a pass may only CITE).
        out = mod.decide(fresh, {"unowned_actionable": 10, "total": 90}, cfg, now)
        assert out["fire"] is False, out
        out = mod.decide(fresh, {"unowned_actionable": 50, "total": 60}, cfg, now)
        assert out["reasons"] == ["debt_floor"], out

    def test_cadence_arm_and_backlog_arm_keep_total(self):
        # The cadence arm (last_maintain_at older than hours_cadence) and the
        # backlog-mode arm (--backlog when total >= debt_floor * 3) are
        # unchanged: the split applies to the FLOOR comparison only.
        mod = self._cadence()
        from datetime import datetime
        now = datetime(2026, 12, 19, 12, 0, 0)
        cfg = {"hours_cadence": 8.0, "debt_floor": 50, "tight_zone_skip": False}
        stale = {"last_maintain_at": "2026-12-19T02:00:00"}
        out = mod.decide(stale, {"unowned_actionable": 0, "total": 150}, cfg, now)
        assert out["reasons"] == ["cadence"] and out["args"] == "--backlog", out
        out = mod.decide(stale, {"unowned_actionable": 0, "total": 149}, cfg, now)
        assert out["args"] == "", out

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


# ── D. : the floor skips PROACTIVE rows still BELOW the cap ───

def _tree_cfg() -> dict:
    return yaml.safe_load(
        (REPO_ROOT / "core" / "config" / "tree.yaml").read_text(encoding="utf-8"))


# The cap the exclusion keys on: the est_tokens of the Read cap itself, NOT the
# proactive line (distill_token_ratio x cap) that makes a row a candidate.
READ_CAP_EST = _tree_cfg()["pruning"]["distill_token_cap"]


def _body_of_est(est: int, refresh_headings: int = 0) -> str:
    """A node body whose engine est_tokens is EXACTLY `est`, so the cap
    boundary can be straddled without trusting a float edge. Dated headings
    make it append-grown (the oversized_append_grown arm); none leaves the
    oversized_not_append_grown arm. Both arms are proactive read-cap rows."""
    ratio = tree_engine.CHARS_PER_TOKEN
    chars = int(est * ratio)
    while int(chars / ratio) < est:
        chars += 1
    while int((chars - 1) / ratio) >= est:
        chars -= 1
    out = "## Architecture overview\n" + "".join(
        "## Refresh 2026-01-%02d\n" % (i + 1) for i in range(refresh_headings))
    while len(out) + 24 <= chars:
        out += "plain payload text line\n"
    if len(out) < chars:
        out += "x" * (chars - len(out) - 1) + "\n"
    assert tree_engine._analyze_node_body(out)[1] == est, (
        "fixture body must land on the requested est_tokens exactly")
    return out


def _leaf(stem, exempt=False, rc=0, th=0, tn=0, ur=0.0, last=None) -> str:
    return (
        "  {0}:\n"
        "    file: world/knowledge/tree/{0}.md\n"
        "    summary: {0}\n"
        "    depth: 1\n"
        "    parent: root\n"
        "    children: []\n"
        "    child_count: 0\n"
        "    retrieval_count: {1}\n"
        "    times_helpful: {2}\n"
        "    times_noise: {3}\n"
        "    utility_ratio: {4}\n"
        "{5}{6}"
    ).format(stem, rc, th, tn, ur,
             "    last_retrieved: '{}'\n".format(last) if last else "",
             "    maintain_exempt: [distill]\n" if exempt else "")


def _seed_cap_world(base: Path, name: str, nodes, goals=None) -> Path:
    """`nodes` is a list of (stem, body, _leaf kwargs). Bodies are written as
    bytes so the char count the engine reads is the one the fixture built."""
    world = base / name
    tree_dir = world / "knowledge" / "tree"
    tree_dir.mkdir(parents=True)
    leaves = ""
    for stem, body, kwargs in nodes:
        (tree_dir / (stem + ".md")).write_bytes(body.encode("utf-8"))
        leaves += _leaf(stem, **kwargs)
    (tree_dir / "_tree.yaml").write_text(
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
            json.dumps({"id": "asp-cap-test", "goals": goals}) + "\n",
            encoding="utf-8")
    return world


def _read(world: Path, flag: str):
    proc = _run_cli(world, ["read", flag])
    assert proc.returncode == 0, (
        f"tree.py read {flag} failed:\nSTDOUT:\n{proc.stdout}\n"
        f"STDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


class TestFloorExcludedDistillCounts:
    """The helper's predicate on synthetic rows (no files)."""

    @staticmethod
    def _row(group, est=100, match=None, open_=None):
        return {"key": "k", "trigger": "oversized_not_append_grown",
                "est_tokens": est, "floor_excluded": group,
                "owner_match": match, "owner_open": open_}

    def test_each_group_is_its_own_count_and_the_largest_est_is_reported(self):
        rows = [
            self._row("exempt_under_cap", 22000),
            self._row("exempt_under_cap", 21000),
            self._row("proactive_under_cap", 23000),
            self._row(None, 30000),            # counts toward the floor
        ]
        assert tree_engine.floor_excluded_distill_counts(rows) == {
            "exempt_under_cap": 2, "proactive_under_cap": 1,
            "max_est_tokens": 23000}

    def test_no_excluded_row_reports_no_max(self):
        out = tree_engine.floor_excluded_distill_counts([self._row(None)])
        assert out == {"exempt_under_cap": 0, "proactive_under_cap": 0,
                       "max_est_tokens": None}
        assert tree_engine.floor_excluded_distill_counts([]) == out

    def test_an_unlabelled_or_unknown_label_row_is_not_excluded(self):
        # Fail toward firing: a row from an older producer, a hand-built row,
        # or a label this helper does not know must keep counting.
        rows = [{"key": "a", "trigger": "oversized_append_grown"},
                self._row(None), self._row("some-future-label")]
        out = tree_engine.floor_excluded_distill_counts(rows)
        assert out == {"exempt_under_cap": 0, "proactive_under_cap": 0,
                       "max_est_tokens": None}

    def test_a_row_owned_by_an_open_title_goal_is_reported_once(self):
        # owned_by_open has precedence: the same row in a group too would
        # subtract it from unowned_actionable twice.
        rows = [self._row("proactive_under_cap", 24000, "title", True),
                self._row("proactive_under_cap", 21000)]
        out = tree_engine.floor_excluded_distill_counts(rows)
        assert out["proactive_under_cap"] == 1 and out["max_est_tokens"] == 21000
        assert tree_engine.owned_open_distill_count(rows) == 1

    def test_a_weaker_owner_is_not_citable_so_the_row_stays_in_its_group(self):
        rows = [self._row("exempt_under_cap", 21000, "description", True),
                self._row("exempt_under_cap", 22000, "title", False)]
        out = tree_engine.floor_excluded_distill_counts(rows)
        assert out["exempt_under_cap"] == 2
        assert tree_engine.owned_open_distill_count(rows) == 0

    def test_accepts_the_include_skipped_shape_and_never_mutates(self):
        rows = [self._row("exempt_under_cap", 21000)]
        snapshot = [dict(r) for r in rows]
        wrapped = {"candidates": rows, "skipped": []}
        assert tree_engine.floor_excluded_distill_counts(wrapped)[
            "exempt_under_cap"] == 1
        assert rows == snapshot


class TestDebtFloorSkipsUnderCapRows:
    """The real producer -> the real aggregate, on a seeded world."""

    @staticmethod
    def _pin_world(tmp_path):
        mediocre = "".join("line %d\n" % i for i in range(60))
        return _seed_cap_world(tmp_path, "pin", [
            # the three rows the goal names:
            ("exempt-under", _body_of_est(22000, refresh_headings=3),
             {"exempt": True}),                    # exempt, below the cap
            ("plain-under", _body_of_est(21000), {}),     # unexempt, below
            ("plain-over", _body_of_est(READ_CAP_EST + 5000), {}),  # over
            # the clause "while below the read cap": exempt AND over the cap
            ("exempt-over", _body_of_est(READ_CAP_EST + 5000),
             {"exempt": True}),
            # owned by an open goal AND below the cap: reported once
            ("owned-under", _body_of_est(24000), {}),
            # actionable but NOT a read-cap row: the label must not reach it
            ("mediocre", mediocre,
             {"rc": 20, "th": 7, "tn": 13, "ur": 0.35,
              "last": date.today().isoformat()}),
        ], goals=[{"id": "g-cap-owned",
                   "title": "owned-under node exceeds the read cap",
                   "description": "", "status": "pending"}])

    def test_the_three_named_rows_get_their_labels(self, tmp_path):
        rows = {c["key"]: c for c in _read(self._pin_world(tmp_path),
                                           "--distill-candidates")}
        assert sorted(rows) == ["exempt-over", "exempt-under", "mediocre",
                                "owned-under", "plain-over", "plain-under"], (
            "fixture must yield one candidate per node; a different set means "
            "a body stopped firing its arm, or the live tree.yaml thresholds "
            "moved — re-derive the fixture before touching the label")
        assert rows["mediocre"]["trigger"] == "large_mediocre"
        assert rows["exempt-under"]["floor_excluded"] == "exempt_under_cap", (
            "a recorded distill exemption while below the read cap leaves "
            "the floor")
        assert rows["plain-under"]["floor_excluded"] == "proactive_under_cap", (
            "an unexempt proactive row below the read cap leaves the floor")
        assert rows["plain-over"]["floor_excluded"] is None, (
            "an unexempt row at or above the read cap is unreadable and "
            "still counts")
        assert rows["exempt-over"]["floor_excluded"] is None, (
            "the exemption is honoured only while BELOW the cap: it speaks "
            "to the wrong action for a node too big to Read")
        assert rows["mediocre"]["floor_excluded"] is None, (
            "large_mediocre is no read-cap row; labelling it would hide every "
            "such row from the floor, since all of them sit below the cap")

    def test_debt_reports_each_group_and_total_keeps_the_population(self, tmp_path):
        out = _read(self._pin_world(tmp_path), "--debt")
        assert out["total"] == 6 and out["distill_actionable"] == 6
        assert out["raw"] == {"distill": 6, "distill_low_utility": 0}
        assert out["owned_by_open"] == 1
        assert out["excluded_exempt_under_cap"] == 1
        assert out["excluded_proactive_under_cap"] == 1
        assert out["excluded_max_est_tokens"] == 22000, (
            "the largest est among the EXCLUDED rows: the owned row (24000) "
            "is reported under owned_by_open and must not leak in here")
        assert out["unowned_actionable"] == 3, (
            "plain-over, exempt-over and the large_mediocre row still count")
        assert out["total"] == (
            out["owned_by_open"] + out["excluded_exempt_under_cap"]
            + out["excluded_proactive_under_cap"] + out["unowned_actionable"]), (
            "owned_by_open and the two groups PARTITION total with "
            "unowned_actionable: each row is reported once")

    def test_the_cap_boundary_below_is_excluded_and_at_is_counted(self, tmp_path):
        world = _seed_cap_world(tmp_path, "edge", [
            ("edge-below", _body_of_est(READ_CAP_EST - 1), {}),
            ("edge-at", _body_of_est(READ_CAP_EST), {}),
        ])
        out = _read(world, "--debt")
        assert out["total"] == 2
        assert out["excluded_proactive_under_cap"] == 1
        assert out["excluded_max_est_tokens"] == READ_CAP_EST - 1
        assert out["unowned_actionable"] == 1, (
            "est == the cap counts: est runs high by up to ~13.5%, so the cap "
            "itself and the unknown band above it fail toward firing")


class TestRationaleRecordsTheChange:

    def test_rationale_names_the_fields_the_cap_and_the_known_limit(self):
        text = RATIONALE.read_text(encoding="utf-8")
        for token in ("g-115-13422", "excluded_exempt_under_cap",
                      "excluded_proactive_under_cap", "excluded_max_est_tokens",
                      "distill_token_cap", "KNOWN LIMIT"):
            assert token in text, (
                f"the floor's rationale file must record the under-cap "
                f"exclusion; `{token}` is missing")
