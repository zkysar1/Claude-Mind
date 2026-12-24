"""GET /v1/pattern-signatures/read — replaces the old `pattern-signatures.py read`.

Query params (mutually exclusive — exactly one):
    all=1
    active=1
    id=<sig-id>
    summary=1
    count=1
    category=<cat>[&status=<status>]

Written to match the stdout of the old `pattern-signatures.py read --<flag>`, which
is gone: this endpoint is the only reader now.
`category` never had a CLI form.

category=<cat> returns every signature whose top-level `category` or
`conditions.category` equals <cat> (a record may carry it in either place;
reflect-bookkeeping's context-gap reads `conditions.category`). `status`
narrows to one status; the wrapper sends `status=active` for `--active`.
It never sends `active=1` with a category, so a daemon that predates this
param answers 400 missing_flag instead of every active signature.
A category nothing matches returns [] — only after the store was read: a
store file that is missing (init-world seeds it) answers 503, never [].

summary=1 names each signature's categories (both places) and a status that is
not active, so a signature in a related category can be told from the list.
"""
from __future__ import annotations

from ..jsonl_cache import cache
from ..endpoints._jsonl_common import (
    find_by_id, flag, json_response_pretty, missing_flag_error, plain_lines,
)


def _path(ctx):
    return ctx.paths.world / "pattern-signatures.jsonl"


def _categories(rec):
    """A signature's categories: the top-level one and conditions.category."""
    conds = rec.get("conditions")
    both = (rec.get("category"), conds.get("category") if isinstance(conds, dict) else None)
    return [str(c) for c in dict.fromkeys(both) if c]


def _by_category(q, jc, path):
    from ..server import Response

    category = q.get("category") or ""
    others = [k for k in ("all", "active", "id", "summary", "count") if k in q]
    if not category or others:
        return Response.error(
            400, "bad_category_query",
            "category needs a value and combines only with status=<status>"
            + (f" (got {', '.join(others)})" if others else ""))
    items = jc.get(path)
    if not items and not path.is_file():
        return Response.error(503, "store_unreadable",
                              f"{path.name} not found; refusing to answer []")
    status = q.get("status")
    return json_response_pretty([r for r in items if category in _categories(r)
                                 and (status is None or r.get("status") == status)])


def read(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    q = ctx.query
    jc = cache()
    path = _path(ctx)

    if "category" in q:
        return _by_category(q, jc, path)

    if flag(q, "all"):
        return json_response_pretty(jc.get(path))

    if flag(q, "active"):
        items = jc.get(path)
        return json_response_pretty([r for r in items if r.get("status") == "active"])

    rec_id = q.get("id")
    if rec_id:
        items = jc.get(path)
        result = find_by_id(items, rec_id)
        if result is None:
            return Response.error(404, "not_found", f"Record {rec_id} not found")
        return json_response_pretty(result[1])

    if flag(q, "summary"):
        items = jc.get(path)
        lines = []
        for rec in items:
            sig_id = rec.get("id", "?")
            name = rec.get("name", "(unnamed)")
            vs = rec.get("validation_status", "?")
            stats = rec.get("outcome_stats", {}) or {}
            accuracy = stats.get("accuracy", 0.0)
            confirmed = stats.get("confirmed", 0)
            total = stats.get("total", 0)
            line = f"{sig_id}: {name} [{vs}] accuracy={accuracy} ({confirmed}/{total})"
            line += f" category={','.join(_categories(rec)) or '?'}"
            if rec.get("status") != "active":
                line += f" status={rec.get('status')}"
            lines.append(line)
        return plain_lines(lines)

    # COUNT — record count only (). Counting `summary=1` LINES is
    # not a record count; the two error directions are documented ONCE, in
    # mind_api/src/world/reasoning_bank.py. Do not restate them here — two
    # copies of a measured claim is the drift surface (guard-5032).
    if flag(q, "count"):
        return json_response_pretty({"count": len(jc.get(path))})

    return missing_flag_error(["all", "active", "id", "summary", "count"])


def register(routes) -> None:
    routes[("GET", "/v1/pattern-signatures/read")] = read
