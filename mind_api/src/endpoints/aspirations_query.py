"""GET /v1/aspirations/query — pre-migration `aspirations.py query` parity.

Query parameters (at least one required — same rule as the CLI):
    goal_status=<status>[,<status>...]   comma-separated, validated against
                                          VALID_GOAL_STATUSES
    goal_field_name=<field>              paired with goal_field_value
    goal_field_value=<value>             AND semantics with name (both or neither)
    title_contains=<substring>           case-insensitive
    description_contains=<substring>     case-insensitive, matches the goal's
                                          `description` body (g-115-5200). The
                                          duplication GATE that refuses a filing
                                          already reads descriptions; without this
                                          the pre-filing PROBE could only read
                                          titles, so the check was narrower than
                                          the refusal and every differently-worded
                                          sibling looked novel — measured at 5
                                          duplicate filings by 4 agents in 7 days.
    full=true|1|yes                      return the full canonical goal record
                                          (raw goal dict + {asp_id, source}) instead
                                          of the 6-field projection (g-115-1304;
                                          category added g-115-1614)

The identifier key is available as BOTH `id` and `goal_id` in full mode
(g-115-3473), so a caller keyed on either name is correct. The default
projection still emits `goal_id` only. Before g-115-3473 the two projections
had mutually exclusive id keys, which silently returned None for every record
when a goal_id-keyed reader passed --full.

THE DEFAULT PROJECTION IS EXACTLY SIX KEYS, and they are named here because a
caller who filters the OUTPUT on a key that is not among them gets a silent
empty (g-115-5752 failure (a): date-filtering on `created_at` matched nothing,
including the caller's own goals filed that day):
    goal_id, asp_id, source, title, status, category
Anything else — created_at, priority, claimed_by, description, verification —
requires `full=true`. ONE CONDITIONAL SEVENTH KEY exists in BOTH projections:
`read_from` is stamped on a row whose `source` is "agent" when this box does not
hold the runner claim for that agent dir, i.e. when the row came from a mirror
that is structurally behind the store of record (g-115-9276, guard-6166). It is
ABSENT on every other row — its absence is not a claim that the read was
verified, only that it was not known to be unverifiable. Note the asymmetry that makes this easy to trip over:
`goal_field_name=created_at` filters SERVER-side against the raw record and
works fine; it is filtering the RETURNED ROWS that silently fails.

FILTERING is a separate axis from PROJECTION, and conflating them was the other
half of the g-115-5752 defect: `goal_field_name` matches the RAW goal record,
where the identifier is `id`, while every projection above emits `goal_id`. So a
caller who read `goal_id` out of a response and filtered on it got `[]` for a
goal that exists. `goal_id` is now ALIASED to `id` before matching, and a field
name that NO goal record carries is refused 400 `unknown_goal_field` instead of
being answered with an empty array. The valid-key set in that refusal is READ
FROM THE RECORDS, never hardcoded — a static list is a second copy of the goal
schema that drifts silently the first time a field is added (the same drift
surface the VALID_GOAL_STATUSES invariant at the bottom of this docstring warns
about). The refusal keys on the field's EXISTENCE, not on the result size — see
the comment at the check for why the result-size shape misses the over-broad
half. EXCEPT a name the goal schema knows (`_goal_fields.is_known`, the writer
gate's own SSOT): a field nobody has written yet, such as `claimed_by` on a fleet
with no outstanding claim, is answered `[]` (g-115-11008).

Response: application/json — `json.dumps(results, indent=2, ensure_ascii=True)`,
byte-for-byte matching `cmd_query`'s stdout. Always reads BOTH world and agent
queues: `--source` is ACCEPTED BUT DOES NOT FILTER, so `--source agent` returns
world goals too. That is by design, not a bug — every row carries its own
`source` key, so a caller filters client-side on that. Measured on a fleet box (g-115-4842): the two
invocations are byte-identical, 3982 rows, {'world': 3933, 'agent': 49}.
(The previous citation here pointed at `aspirations.py:879`, which is now
unrelated `streak-breaks.jsonl` code — the line number drifted, so a reader
following it could not verify the claim. Behaviour re-verified by measurement
rather than re-cited to another line that will drift again.)

If NEITHER store path exists the endpoint returns 404 `no_aspiration_store`
naming the paths probed — it does NOT return an empty array (g-115-4842).

AN ID LOOKUP THAT FINDS NO RECORD CONSULTS THE TOMBSTONES (g-115-7310).
Eviction removes aged terminal goals from the live `goals` list by design and
keeps their ids ONLY in the owning aspiration's `archived_census.evicted_ids`,
so a recordless id can still be one the framework knows went terminal. An
identity lookup (`goal_field_name=id` or `goal_id`, and nothing else) that
matches nothing in the LIVE stores then:

  1. scans the `aspirations-archive.jsonl` stores — a whole-aspiration archival
     re-homes the records (unlike per-goal eviction, which re-homes nothing);
     a record found there comes back as an ordinary row stamped
     `disposition: "archived"` (the `read_from` precedent: a conditional key
     stamped on the row, additive, riding the payload stream);
  2. consults `archived_census.evicted_ids` across every aspiration record it
     loaded (live + archive, world + agent) via
     `_goal_census.census_evicted_ids` — the same SSOT tombstone helper
     `goal-resolve.py` and `retrieve.py::_goal_id_is_terminal` import. A census
     hit returns ONE tombstone row: `{disposition: "evicted", goal_id, asp_id,
     terminal_status, source, census}` with HTTP 200. `terminal_status` is the
     ONLY status fact the census carries — it says a goal went terminal,
     never WHEN;
  3. else returns `[]` as before. That empty is the HONEST `unknown`: the
     census has blind lanes (legacy counts-only `by_status` censuses are
     structurally unenumerable; 1,294 measured interior gaps are
     unattributed), so `[]` must not be read as "never existed" —
     `goal-resolve.py` is the full-store resolver.

Everything else — status/title/description sweeps, `--full` projection of a
found record, the 404 no-store refusal, the 400 unknown-field refusal — is
byte-identical to before. Only the id-lookup empty path changes, and only in
the direction from ambiguous-empty to explicit-disposition.

AN ID LOOKUP LISTS A LIVE COPY BEFORE A SUPERSEDED ONE (g-115-13308).
A goal re-homed under its SAME id (the rehome-goal write, groom move-on-touch)
is in the store twice: the live copy in its new aspiration and a `superseded`
stub (outcome_note "REHOMED ...") in the old one, which comes first in file
order — so every reader that took rows[0] read the dead record. An identity
lookup that matches several rows now returns every non-superseded row before
every superseded one. It is a stable partition: all rows are still returned,
none is marked or altered, and within each group the rows keep file order.
Status/title/description sweeps keep file order exactly. This is the read-side
twin of the write endpoints, which already treat `status != superseded` as the
live copy. A daemon older than this change still lists the stub first, so a
reader that must be right against one selects by status (rb-13077).

A STRANDED ARCHIVE ROW DOES NOT OUTRANK THE CENSUS (g-115-16664).
A retire-time disposition writes `stranded_on_retire: true` and a non-completed
status (usually "skipped") while the goal was still open — bookkeeping, never a
decision (g-115-2860). When the eviction census records the id as COMPLETED,
the archived row is only OLDER: the identity lookup falls through to the census
tombstone and answers {disposition: evicted, terminal_status: completed} instead
of the stale archived row. Measured 2026-12-19: g-374-380 answered status
skipped / disposition archived while asp-374's census held it evicted-completed.
Only a census "completed" changes the answer; every other archived row and every
other census status returns exactly as before. This is the third read path to
apply `_goal_census.resolve_stranded_archive_status` (goal-resolve.py,
predicate.py::_resolve_goal_referent were the first two, g-115-15782).

What this endpoint does NOT do (Phase B scope-cut, same as aspirations/read):
  - Call `_log_goal_read` for each returned goal. The CLI logged reads to power
    the stale-read gate, which was retired g-115-2107 — so this logging is not
    coming back. Historical context: mind_api/docs/development-history/DECISIONS.md.

INVARIANT: VALID_GOAL_STATUSES mirrors the set of the same name in aspirations.py. Mirroring keeps the
endpoint independent of aspirations.py's import side effects (utf-8 reconfigure,
_gate_log import chain) — same rationale as _COMPACT_GOAL_KEEP in
endpoints/aspirations.py. When VALID_GOAL_STATUSES changes upstream, mirror here.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..jsonl_cache import cache
from ..peer_queue_read import (
    UNVERIFIED,
    agent_queue_unverified,
    unverified_detail,
)

# The tombstone census lives in core/scripts (the CLI-side SSOT;
# goal-resolve.py and retrieve.py::_goal_id_is_terminal import the same module).
# core/scripts is on sys.path from daemon boot (agent_paths.py), but the
# in-process test daemon bypasses it — make it importable here the way
# endpoints/retrieve.py does, and import the leaf module once at startup
# (zero import cost: _goal_census imports nothing).
_SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "core" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from _goal_census import census_evicted_ids as _census_evicted_ids  # noqa: E402
from _goal_census import resolve_stranded_archive_status as _resolve_stranded_archive_status  # noqa: E402
from _goal_fields import is_known as _goal_field_is_known  # noqa: E402
from _goal_fields import with_text_fields as _with_text_fields  # noqa: E402


# ⚠ DO NOT INLINE. Must match core/scripts/aspirations.py::VALID_GOAL_STATUSES
# (the SSOT) and endpoints/aspirations_write.py::_VALID_GOAL_STATUSES exactly
# (guard-130). This copy is a REFUSAL GATE on the READ path: a value the SSOT
# accepts but this set omits makes `--goal-status <value>` return
# invalid_goal_status, which is how grooming's read path would have been blind
# to its own queue. Parity pinned by
# tests/test_valid_goal_statuses_mirror_parity.py.
VALID_GOAL_STATUSES = {
    "pending", "in-progress", "completed", "blocked",
    "skipped", "expired", "decomposed", "superseded",
    # `candidate` — intake state, NOT terminal ( / goal-intake-management §2).
    "candidate",
}

def _parse_goal_status(raw: str):
    """Mirror of aspirations.py:_parse_goal_status_list. Returns (set, error_str).
    error_str is non-empty on invalid input — caller maps to a 400."""
    wanted = {s.strip() for s in raw.split(",") if s.strip()}
    invalid = wanted - VALID_GOAL_STATUSES
    if invalid:
        return None, (
            f"invalid status(es): {','.join(sorted(invalid))}. "
            f"Valid: {','.join(sorted(VALID_GOAL_STATUSES))}"
        )
    return wanted, ""


# Keys a caller reasonably tries because they SEE them in this endpoint's own
# output, but which do not exist on the raw goal record `_goal_matches` reads.
# `goal_id` is aliased because it is the identifier key the default projection
# emits (and full mode emits alongside `id`), so keying on it is the natural
# mistake — measured twice, by two agents, a day apart ().
# `asp_id` and `source` are deliberately NOT aliased: they are aspiration/store
# metadata the endpoint attaches during projection, they have no per-goal
# meaning, and inventing a match for them would be new behaviour rather than
# the repair of a lie. They are named in the refusal message instead.
_GOAL_FIELD_ALIASES = {"goal_id": "id"}
_PROJECTION_ONLY_KEYS = ("asp_id", "source")


# A caller's boolean spelling, normalized against a field that is GENUINELY bool.
# `true` is the JSON and YAML spelling and is what the store holds on disk, so
# before  the natural call was the one input that could never match:
# `str(True) != "true"` returned [] with rc=0, indistinguishable from a real
# absence. Reproduced five times across four boxes over 28 days, every catch
# coming from rb-245 schema-probe habit rather than from the tool.
_BOOL_TRUE_TOKENS = frozenset(("true", "1", "yes"))
_BOOL_FALSE_TOKENS = frozenset(("false", "0", "no"))


def _bool_input_matches(actual: bool, value: str):
    """True/False for a recognised boolean spelling; None when `value` is not a
    boolean spelling at all, so the caller falls back to the repr comparison and
    a nonsense value matches NOTHING rather than everything."""
    tok = value.strip().lower()
    if tok in _BOOL_TRUE_TOKENS:
        return actual is True
    if tok in _BOOL_FALSE_TOKENS:
        return actual is False
    return None


def _goal_matches(goal: Dict[str, Any], status_filter, field_filter, title_substr,
                  desc_substr=None) -> bool:
    """AND semantics across filters. Sole implementation — the
    `aspirations.py:_goal_matches` this once mirrored was deleted in the
    2026-05-14 daemon-only cutover and no second site exists (g-115-3965).
    Do NOT re-create a CLI mirror to satisfy the old pointer."""
    if status_filter is not None:
        if goal.get("status") not in status_filter:
            return False
    if field_filter is not None:
        field, value = field_filter
        actual = goal.get(field)
        if isinstance(actual, list):
            if value not in actual:
                return False
        elif isinstance(actual, bool):
            # bool is checked BEFORE any other scalar handling because bool is a
            # subclass of int. Scoped to genuinely-bool fields ONLY: a STRING
            # field whose stored value is the text "true" still matches only
            # "true", so this widens nothing on the string path (guard-958).
            verdict = _bool_input_matches(actual, value)
            if verdict is None:
                if str(actual) != value:
                    return False
            elif not verdict:
                return False
        else:
            if str(actual) != value:
                return False
    if title_substr is None and desc_substr is None:
        return True
    # One stored goal whose title or description is not text answered 500 to
    # every search (). It is read as empty, as the duplicate gate does.
    goal = _with_text_fields(goal, "aspirations-query")
    if title_substr is not None:
        title = goal.get("title") or ""
        if title_substr.lower() not in title.lower():
            return False
    if desc_substr is not None:
        # `or ""` rather than a get() default: MOST goals carry no description at
        # all, and a large minority carry an explicit null, so `get("description",
        # "")` returns None for them and .lower() raises AttributeError — a 500 on
        # the single most common shape this filter meets. The two-argument default
        # only fires when the KEY is absent, never when its VALUE is None.
        description = goal.get("description") or ""
        if desc_substr.lower() not in description.lower():
            return False
    return True


def _answers_identity(sources, status_filter, field_filter, title_substr,
                      desc_substr) -> bool:
    """True when find_child()'s lists can answer an id lookup: every store was
    walked, and one goal in them passes every filter."""
    if any(rows is None for _, rows in sources):
        return False
    return any(
        _goal_matches(goal, status_filter, field_filter, title_substr, desc_substr)
        for _, rows in sources
        for asp in rows
        for goal in asp.get("goals", []))


def _archive_scan(ctx, jc, goal_value, full_mode):
    """(record, raw_goal, aspiration, source_name) for `goal_value` in the
    aspirations-archive.jsonl stores, or (None, None, None, None).

    `raw_goal` is the UNPROJECTED archive record — the caller needs it for the
    stranded-row check (g-115-16664), because the default projection drops
    `stranded_on_retire`. Read-only, same contract as `record`.

    ONLY the identity-lookup path calls this, and only after the live scan
    came back empty (g-115-7310). Whole-aspiration archival re-homes the
    goal records into the archive store; per-goal eviction does not — so a
    record found here is the zeta-cc02 2026-09-29 case (a closed aspiration
    whose live query returned []), answered authoritatively instead of as
    an ambiguous empty.

    Each source is refreshed from the backend BEFORE the stat, the same way
    `goal-resolve.py` does (its docstring: a stale archive copy would turn an
    archived goal into "unknown", a false negative) — `jc.get` already pulls
    via `get_backend().ensure_local` (a no-op on LocalBackend). The `read`
    handler reads the archive straight through `jc.get` too.

    The returned `record` and `aspiration` are SHARED jsonl_cache copies —
    read-only by contract; the caller must not mutate them.
    """
    for base, source_name in ((ctx.paths.world, "world"),
                              (ctx.paths.agent, "agent")):
        if base is None:
            continue
        for asp in jc.get(base / "aspirations-archive.jsonl"):
            if not isinstance(asp, dict):
                continue
            for goal in asp.get("goals") or []:
                if goal.get("id") == goal_value:
                    if full_mode:
                        record = {**goal, "goal_id": goal.get("id", "")}
                    else:
                        record = {
                            "goal_id": goal.get("id", ""),
                            "title": goal.get("title", ""),
                            "status": goal.get("status", ""),
                            "category": goal.get("category", ""),
                        }
                    return record, goal, asp, source_name
    return None, None, None, None


def _evicted_tombstone(items, goal_value):
    """(aspiration_id, terminal_status) if `goal_value` is in ANY aspiration's
    `archived_census.evicted_ids` among `items`, else (None, None).

    First match wins — a goal id is minted once, so a second census entry for
    the same id would be a store-integrity defect, not a new answer. The
    census is an id set per status: it says THAT a goal went terminal, never
    WHEN (guard-4093's blind lanes apply to the negative case).
    """
    for asp in items:
        if not isinstance(asp, dict):
            continue
        for status, ids in _census_evicted_ids(asp).items():
            if goal_value in ids:
                return asp.get("id"), status
    return None, None


def query(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    q = ctx.query
    raw_status = q.get("goal_status")
    raw_field_name = q.get("goal_field_name")
    raw_field_value = q.get("goal_field_value")
    raw_title = q.get("title_contains")
    raw_desc = q.get("description_contains")
    raw_full = q.get("full")
    # full=true|1|yes → return raw goal records + {asp_id, source} metadata instead
    # of the 5-field projection. Goal-by-id full-record read in one call ().
    full_mode = raw_full is not None and str(raw_full).strip().lower() in ("true", "1", "yes")

    # --goal-field is a 2-tuple at the CLI; rebuild from paired query params.
    # Reject "name but no value" / "value but no name" with the same shape of
    # error argparse would produce — keeps wrapper authors honest.
    if (raw_field_name is None) != (raw_field_value is None):
        return Response.error(
            400, "invalid_goal_field",
            "goal_field_name and goal_field_value must be provided together",
        )

    if not (raw_status or raw_field_name or raw_title or raw_desc):
        return Response.error(
            400, "missing_filter",
            "Specify at least one filter (goal_status, goal_field, title_contains, "
            "description_contains)",
        )

    status_filter = None
    if raw_status is not None:
        status_filter, err = _parse_goal_status(raw_status)
        if err:
            return Response.error(400, "invalid_goal_status", err)

    field_filter: Tuple[str, str] | None = None
    field_key = None
    if raw_field_name is not None:
        # PROJECTION-ONLY KEYS ARE REFUSED UNCONDITIONALLY (). Whether
        # `asp_id`/`source` is a goal field is a STATIC fact about this endpoint's
        # schema, so deciding it needs no store read — and gating the refusal on
        # "no record carries this key" is exactly what made it unreachable in
        # production. Stray literal `asp_id`/`source` fields DO exist on real goal
        # records (both appear in this endpoint's own 135-name valid-field list),
        # so `field_key_seen` went True, the refusal below was skipped, and the
        # query answered HTTP 200 with the handful of stray rows.
        #
        # Measured 2026-08-27 (zeta): `--goal-field asp_id asp-368` returned
        # 1 row — a COMPLETED goal — while 4 pending candidates carried that value;
        # 2026-08-15 the same call for asp-115 returned 4 against a truth of 1477
        # (0.27%), with `--goal-field status pending` correct at 1772 as the
        # positive control. Third independent sighting: alpha, 2026-07-29.
        #
        # A PLAUSIBLE NON-ZERO is the danger. A zero trips every count-hazard
        # reflex the framework has; "1 goal" reads as a small aspiration and trips
        # none, so a caller checking whether work is already owned concludes it is
        # not — the premise that produces duplicate implementation.
        if raw_field_name in _PROJECTION_ONLY_KEYS:
            return Response.error(
                400, "unknown_goal_field",
                f"{raw_field_name!r} appears in this endpoint's OUTPUT but is "
                f"attached during projection — it is not a field of the goal "
                f"record and cannot be filtered on. Some goal records carry a "
                f"stray literal {raw_field_name!r}, so filtering on it would "
                f"return an arbitrary subset rather than an error. To enumerate "
                f"one aspiration's goals use `aspirations-read.sh --id <asp-id>`.",
            )
        # Alias BEFORE matching: matching reads the raw record, where the
        # identifier is `id`; `goal_id` only exists after projection.
        field_key = _GOAL_FIELD_ALIASES.get(raw_field_name, raw_field_name)
        field_filter = (field_key, raw_field_value)

    # IDENTITY LOOKUP: a goal_field filter on the goal's identifier (the alias
    # is already applied above, so `goal_id` arrives as `id`). This is the one
    # filter shape where an EMPTY answer carries a false-absence reading, so
    # it — and only it — also loads the archive stores (). The
    # archive read is DEFERRED behind the emptiness gate at the bottom: on a
    # hit the live scan matched and the archive is never loaded, so the
    # hot-path (status/title sweeps) and hit-path byte-for-byte unchanged.
    identity_lookup = field_key == "id"

    jc = cache()

    def load(path):
        # An id lookup wants one record, so a changed store is not re-parsed
        # whole to find it (): find_child() walks it one goal at a time.
        if identity_lookup:
            return jc.find_child(path, "goals", raw_field_value)
        return jc.get(path)

    sources: List[Tuple[str, List[Dict[str, Any]]]] = []
    probed: List[str] = []
    world_path = ctx.paths.world / "aspirations.jsonl"
    probed.append(str(world_path))
    if world_path.exists():
        sources.append(("world", load(world_path)))
    # The agent leg may be a PEER's queue read from a box that is structurally
    # behind it ( item 2). Resolved once per request, from a TTL-cached
    # consult of the SAME ownership SSOT the write-side no_claim gate uses — see
    # peer_queue_read for why divergence itself is not measured here.
    unverified_agent = None
    if ctx.paths.agent is not None:
        agent_path = ctx.paths.agent / "aspirations.jsonl"
        probed.append(str(agent_path))
        if agent_path.exists():
            sources.append(("agent", load(agent_path)))
            unverified_agent = agent_queue_unverified(agent_path)

    # ZERO READABLE STORES IS NOT AN EMPTY RESULT — it is an unanswerable query
    # (). Without this, both `.exists()` checks failing left `sources`
    # empty, the loop below ran zero times, and the endpoint returned `[]` with
    # HTTP 200 and no stderr — byte-identical to a genuinely-clean queue. That is
    # the reported signature exactly: on one box EVERY query returned [] rc=0
    # while `aspirations-read.sh` (a different resolver) reported 5149 world
    # goals in the same minute. A zero whose two explanations imply OPPOSITE
    # actions is not a measurement (rb-245), and here the two are "nothing
    # matched your filter" and "I could not find the store at all".
    #
    # Deliberately an ERROR, not an empty list with a warning: this endpoint's
    # whole output is the JSON array, so a caller parsing it has nowhere to see
    # a warning, and every existing consumer already treats [] as authoritative.
    # A fresh world with no aspirations.jsonl yet also has no goals to query, so
    # naming the paths probed is strictly more useful there too.
    if not sources:
        return Response.error(
            404, "no_aspiration_store",
            "no aspiration store found — probed: " + ", ".join(probed),
        )

    # find_child() returns only the lines carrying the id: enough for a hit,
    # wrong for a miss. Unless one goal there passes every filter, read the full
    # lists, so the unknown-field, archive, tombstone and 409 answers below are
    # computed exactly as before.
    if identity_lookup and not _answers_identity(
            sources, status_filter, field_filter, raw_title, raw_desc):
        sources = [(name, jc.get(world_path if name == "world" else agent_path))
                   for name, _ in sources]

    results: List[Dict[str, Any]] = []
    # Did the requested field name exist as a key on ANY goal record? One `in`
    # test per goal, and only when a field filter is active — the expensive
    # key-set enumeration below runs solely on the refusal path.
    field_key_seen = False
    for source_name, aspirations in sources:
        for asp in aspirations:
            asp_id = asp.get("id", "")
            for goal in asp.get("goals", []):
                if field_key is not None and not field_key_seen and field_key in goal:
                    field_key_seen = True
                if _goal_matches(goal, status_filter, field_filter, raw_title,
                                 raw_desc):
                    # STAMPED ON THE ROW, NOT SHOUTED ON STDERR. This endpoint's
                    # entire response body is the JSON array, and a caller pipes
                    # it — `2>/dev/null |` discards a warning, `2>&1 |` corrupts
                    # the parse, and a pipeline's exit status is the LAST
                    # command's, so a distinct rc vanishes too (guard-5596,
                    # guard-1150). A key on the row rides the payload stream, is
                    # additive (a consumer that ignores it is no worse off than
                    # before), and cannot change the array shape any existing
                    # reader depends on.
                    row_unverified = (source_name == "agent"
                                      and unverified_agent is not None)
                    if full_mode:
                        # Full-record read (): raw goal dict + {asp_id,
                        # source} metadata. Returns the canonical record
                        # (description, verification, priority, intended_agent) so a
                        # goal-by-id lookup needs one call, not an aspiration-scoped
                        # read + .goals[] traverse. asp_id/source are appended last so
                        # they override any same-named goal keys (metadata authoritative).
                        #
                        # goal_id is emitted ALONGSIDE the raw record's own "id" so
                        # either key works and no caller can be wrong ().
                        # The two projections previously had MUTUALLY EXCLUSIVE id
                        # keys: default carried goal_id and no id, full carried id and
                        # no goal_id. That is a silent-None trap precisely because
                        # --full is the mode the Multi-Agent Safety Rule mandates (it
                        # is the only mode carrying claimed_by), so the flag that makes
                        # the guard possible was the flag that nullified a goal_id-keyed
                        # implementation of it. Emitted last, like asp_id/source, so a
                        # stray goal key cannot shadow it.
                        row = {**goal, "goal_id": goal.get("id", ""),
                               "asp_id": asp_id, "source": source_name}
                    else:
                        row = {
                            "goal_id": goal.get("id", ""),
                            "asp_id": asp_id,
                            "source": source_name,
                            "title": goal.get("title", ""),
                            "status": goal.get("status", ""),
                            "category": goal.get("category", ""),
                        }
                    if row_unverified:
                        row["read_from"] = UNVERIFIED
                    results.append(row)

    # LIVE COPY FIRST ON AN IDENTITY LOOKUP (). A goal re-homed under
    # its same id is in the store twice, and the superseded stub sits in the OLD
    # aspiration, which the loop above reaches first — so rows[0] was the stub
    # for every re-homed goal (32 of 32 measured 2026-10-27) and each reader that
    # took the first row read a dead record. A stable sort on "is superseded"
    # moves the live copies ahead and leaves every row, and the file order
    # inside each group, as it was. Gated on identity_lookup so a sweep keeps
    # file order exactly (guard-1562); a lone row has nothing to reorder.
    if identity_lookup and len(results) > 1:
        results.sort(key=lambda row: row.get("status") == "superseded")

    # A FIELD NAME NO RECORD CARRIES IS A VACUOUS FILTER, NOT A CLEAN RESULT
    # (). Before this, `--goal-field goal_id ` returned `[]`
    # with HTTP 200 for a goal that exists, because matching reads the raw
    # record (key `id`) while every projection this endpoint emits shows
    # `goal_id`. Two agents hit that exact call a day apart and both read the
    # empty array as "no such goal".
    #
    # DELIBERATELY NOT GATED ON `not results`, which is the tempting shape and
    # the wrong one. `_goal_matches` compares `str(goal.get(field)) != value`,
    # so `goal.get()` returning None for an ABSENT key stringifies to "None" —
    # and `--goal-field zzz_nonexistent None` therefore matches EVERY goal that
    # lacks the key, i.e. all of them. That failure returns a full-store result
    # with HTTP 200, and an over-broad answer never looks like a failure (the
    # 35x and 157x measurements in aspirations-query.sh's own `-*)` comment).
    # Keying the refusal on the KEY's existence rather than on the result size
    # catches the empty case and the everything case with one test.
    #
    # An error, not a warning, for the same reason the 404 above is: this
    # endpoint's entire response body is the JSON array, so there is nowhere a
    # warning could go that a caller would read.
    if field_key is not None and not field_key_seen:
        known: set[str] = set()
        for _src, aspirations in sources:
            for asp in aspirations:
                for goal in asp.get("goals", []):
                    known.update(goal.keys())
        # A STORE WITH ZERO GOAL RECORDS CANNOT VALIDATE A FIELD NAME, so it must
        # not refuse one. `known` is empty iff no goal exists anywhere, and in
        # that state EVERY field name is unseen — so without this the endpoint
        # 400s on every filtered query against a fresh world, turning "no goals
        # yet" into a caller error. The empty result is the honest answer there.
        # Tested against `known` rather than a counter tracked in the main loop:
        # same predicate, and it keeps the whole cost on the refusal path.
        if not known:
            return Response.text(
                json.dumps(results, indent=2, ensure_ascii=True),
                content_type="application/json",
            )
        # A FIELD THE SCHEMA KNOWS IS NOT A TYPO (). `known` is a census
        # of what records CARRY, and a field nobody has written yet is absent from
        # it by construction: a fleet with zero outstanding claims carries no
        # `claimed_by`, so /stop consolidation's claim-release query and a
        # production resident's own access log (7 of 278 requests on one graded
        # run: claimed_by 4, completed_by 1, dispatch_lane 2) took a 400 for a
        # field the writer accepts. `_goal_fields.is_known` is the SSOT the writer
        # gate uses, so this is not a second copy of the schema. No record carries
        # the field, so a real value matches nothing and the array is empty, as in
        # the goalless-store branch above (the literal `None` still matches every
        # goal, as the comment above describes); a name the schema does not know
        # (a typo, a known stray) is still refused below.
        if _goal_field_is_known(field_key):
            return Response.text(
                json.dumps(results, indent=2, ensure_ascii=True),
                content_type="application/json",
            )
        # The live store carries ~148 distinct goal keys, so the bare sorted
        # list is complete but hard to act on. Lead with close matches (this is
        # a typo/wrong-name error by construction), then give the FULL list —
        # never a truncated one, since the omitted key is exactly the one the
        # caller was reaching for (guard-1941).
        import difflib
        suggestions = difflib.get_close_matches(raw_field_name, sorted(known), n=3, cutoff=0.6)
        detail = (
            f"unknown goal field: {raw_field_name!r} — no goal record in any "
            f"queue carries that key, so this filter cannot match anything."
        )
        if suggestions:
            detail += f" Did you mean: {', '.join(repr(s) for s in suggestions)}?"
        detail += (
            f" All {len(known)} valid field names: {', '.join(sorted(known))}"
        )
        # NOTE: a `_PROJECTION_ONLY_KEYS` footnote used to be appended here. It is
        # gone rather than kept "for safety" (guard-1696): projection-only keys now
        # return 400 at the top of query() before any store read, so this branch
        # became unreachable, and an unreachable branch reads as coverage while
        # signalling nothing. Its wording moved into that early refusal.
        return Response.error(400, "unknown_goal_field", detail)

    # A RECORDLESS ID IS "NEVER EXISTED" ONLY AFTER THE TOMBSTONES HAVE SPOKEN
    # (). Eviction keeps evicted ids ONLY in the owning aspiration's
    # `archived_census.evicted_ids`, so the empty above is the exact phantom
    # signature — and it was the reported defect: three duplicate
    # investigations and a false silent-record-loss escalation, all from
    # reading this empty as absence. Run BEFORE the 409 below on purpose: a
    # found record or tombstone is a verified answer, and the unverified-agent
    # caveat (which can hold while the WORLD leg is authoritative — measured
    # : a worker Body got the 409 pointing at the AGENT queue file
    # for a world-queue id) must not swallow it.
    #
    # Guarded on `identity_lookup and not results`, so everything else —
    # sweeps, hit-path rows, every existing refusal — is byte-identical to
    # before (guard-1562: the only NEWLY-answering call is the id-lookup
    # empty; the archive store is read ONLY on that path).
    if identity_lookup and not results:
        # Step 1: the record may simply have moved with a WHOLE-aspiration
        # archival (unlike per-goal eviction, which re-homes nothing).
        record, raw_goal, asp, src = _archive_scan(ctx, jc, raw_field_value,
                                                  full_mode)
        if record is not None:
            # A STRANDED ARCHIVE ROW DOES NOT OUTRANK THE CENSUS ().
            # A retire-time disposition writes `stranded_on_retire: true` and a
            # non-completed status (usually "skipped") while the goal was still
            # open — bookkeeping, never a decision (). The live store
            # may have kept running the goal and later completed it; when the
            # census records that completion, the archived row is only OLDER and
            # answering with it tells the reader the goal was skipped. The
            # SSOT rule lives in _goal_census.resolve_stranded_archive_status
            # and is applied by goal-resolve.py:133 and predicate.py's
            # _resolve_goal_referent () — this endpoint was the third
            # read path that did not. Measured 2026-12-19:  answered
            # status skipped / disposition archived while asp-374's census held
            # it evicted-completed. Only a census "completed" changes the answer;
            # every other archived row and every other census status returns
            # exactly as before.
            census_items: List[Dict[str, Any]] = []
            for _name, _asps in sources:
                census_items.extend(_asps)
                _base = ctx.paths.world if _name == "world" else ctx.paths.agent
                census_items.extend(jc.get(_base / "aspirations-archive.jsonl"))
            if _resolve_stranded_archive_status(raw_goal, census_items,
                                               raw_field_value) is not None:
                # The census holds the later outcome — fall through to Step 2,
                # which answers {disposition: evicted, terminal_status: completed}.
                pass
            else:
                row = {**record, "asp_id": asp.get("id", ""), "source": src,
                       "disposition": "archived"}
                if src == "agent" and unverified_agent is not None:
                    row["read_from"] = UNVERIFIED
                return Response.text(
                    json.dumps([row], indent=2, ensure_ascii=True),
                    content_type="application/json",
                )
        # Step 2: no record in any store — the census is the tombstone store.
        # Consult per leg so the row names the leg it came from; world first.
        by_source = {name: aspirations for name, aspirations in sources}
        for src in ("world", "agent"):
            base = ctx.paths.world if src == "world" else ctx.paths.agent
            if base is None:
                continue
            items = list(by_source.get(src, []))
            items.extend(jc.get(base / "aspirations-archive.jsonl"))
            asp_id, status = _evicted_tombstone(items, raw_field_value)
            if status is not None:
                row = {
                    "disposition": "evicted",
                    "goal_id": raw_field_value,
                    "asp_id": asp_id or "",
                    "terminal_status": status,
                    # goal-resolve.py's source vocabulary: <store>:<field>.
                    "source": f"{src}:archived_census",
                    "census": "archived_census.evicted_ids",
                }
                if src == "agent" and unverified_agent is not None:
                    row["read_from"] = UNVERIFIED
                return Response.text(
                    json.dumps([row], indent=2, ensure_ascii=True),
                    content_type="application/json",
                )
        # Step 3: no record and no tombstone. The `[]` below is the HONEST
        # `unknown` — the census has blind lanes (legacy counts-only
        # `by_status` censuses are structurally unenumerable, and 1,294
        # measured interior gaps are unattributed), so do NOT read it as
        # "never existed". `goal-resolve.py` resolves across every store.

    # A ZERO FROM AN UNVERIFIABLE QUEUE IS NOT A MEASUREMENT ( item 2).
    # The row stamp above covers every row that comes BACK; it cannot cover the
    # answer that is dangerous precisely because it has no rows. "No such goal"
    # and "the newest rows never reached this box" imply OPPOSITE actions, and
    # this endpoint already refuses rather than answers in both of the other
    # places that distinction arises (`no_aspiration_store` 404,
    # `unknown_goal_field` 400) for the same stated reason: the whole response
    # body is the array, so there is nowhere a warning could go that a caller
    # would read. This is the third.
    #
    # NARROWED TO AN IDENTITY LOOKUP ON PURPOSE (guard-1562 — enumerate what
    # would NEWLY fire). On a worker Body this box owns ZERO agent dirs, so the
    # unverified condition holds for essentially every `source=agent` read here;
    # refusing every empty result would refuse the ordinary dedup and status
    # sweeps whose empty answer is both common and legitimate, which is worse
    # than the defect. An identity lookup is different in kind: it names a
    # record the caller believes exists, its zero is already exceptional, and
    # its zero is the measured incident — bravo's premise-supersession check
    # read "CANNOT CHECK: no goal record returned for  (query
    # succeeded, 0 rows)" against a goal that existed and had been CLOSED.
    #
    # A caller that genuinely wants the empty answer can still get it: filter by
    # any other field, or read the queue authoritatively per the message.
    #
    # The evicted-id route is named here on purpose ( Gap A). The
    # tombstone gate above has ALREADY run by the time this refusal fires, so
    # "no tombstone" is a measurement, not a pointer back at it — but the
    # pre-fix shape of this message pointed a worker Body at the AGENT queue
    # file for a WORLD-queue id (: ~8 tool calls to find the right
    # route), so the full-store resolver is named where the reader actually
    # lands.
    if unverified_agent is not None and not results and field_key == "id":
        return Response.error(
            409, "agent_queue_unverified_empty",
            f"no goal matched {raw_field_value!r} — but this is NOT a verified "
            f"absence. No live record and no eviction-census tombstone were "
            f"found, so this is the honest `unknown`, not `never existed` — "
            f"resolve the id across every store with `goal-resolve.py "
            f"{raw_field_value!r}` (source core/scripts/_paths.sh first). "
            f"{unverified_detail(unverified_agent, 'the queried')}",
        )

    # cmd_query uses ensure_ascii=True — match byte-for-byte.
    return Response.text(
        json.dumps(results, indent=2, ensure_ascii=True),
        content_type="application/json",
    )


def register(routes) -> None:
    routes[("GET", "/v1/aspirations/query")] = query
