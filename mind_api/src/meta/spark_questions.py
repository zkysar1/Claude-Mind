"""GET /v1/spark-questions/read — replaces the old `spark-questions.py read`.

Query params (mutually exclusive — exactly one):
    active=1
    candidates=1
    all=1
    id=<sq-id>
    summary=1

Two modifiers compose with active / candidates / all (item 379):
    category=<a,b,...>   keep records whose category is in the list; alone it
                         filters every record (as all=1 would)
    brief=1              print only id, category and text, the fields the
                         spark step reads
A modifier never answers a blind read with []: a category that no record in
the store carries is 400 unknown_category, and a missing or empty store is
503 store_unreadable (the bare flags above keep returning [] there).

Lives under META_DIR (not WORLD_DIR — spark-questions is meta-store, not
domain knowledge).

Written to match the stdout of the old `spark-questions.py read --<flag>`, which
is gone: this endpoint is the only reader now.
"""
from __future__ import annotations

from ..jsonl_cache import cache
from ..endpoints._jsonl_common import (
    find_by_id, flag, json_response_pretty, missing_flag_error, plain_lines,
)


def _path(ctx):
    return ctx.paths.meta / "spark-questions.jsonl"


_BRIEF_FIELDS = ("id", "category", "text")


def _read_filtered(q, jc, path):
    """active / candidates / all narrowed by category=, projected by brief=1."""
    from ..server import Response

    if q.get("id") or flag(q, "summary"):
        return Response.error(
            400, "bad_combination",
            "brief and category apply to active, candidates or all, "
            "not to id or summary")
    raw = q.get("category")
    names = None
    if raw is not None:
        names = [c.strip() for c in raw.split(",") if c.strip()]
        if not names:
            return Response.error(400, "bad_category",
                                  "category needs at least one name")
    if not (flag(q, "active") or flag(q, "candidates") or flag(q, "all")
            or names):
        return missing_flag_error(["active", "candidates", "all", "category"])

    items = jc.get(path)  # materializes the file first under own-cloud
    if not path.is_file() or not items:
        return Response.error(
            503, "store_unreadable",
            f"{path.name} is missing or holds no readable record; "
            "a filtered read will not answer []")

    if flag(q, "active"):
        rows = [r for r in items
                if r.get("type") == "question" and r.get("status") == "active"]
    elif flag(q, "candidates"):
        rows = [r for r in items if r.get("type") == "candidate"]
    else:
        rows = list(items)

    if names:
        known = {r.get("category") for r in items
                 if isinstance(r.get("category"), str)}
        unknown = [c for c in names if c not in known]
        if unknown:
            listed = ", ".join(sorted(known))
            return Response.error(
                400, "unknown_category",
                f"no record carries category {', '.join(unknown)}; "
                f"known: {listed}")
        wanted = set(names)
        rows = [r for r in rows if isinstance(r.get("category"), str)
                and r["category"] in wanted]

    if flag(q, "brief"):
        rows = [{k: r.get(k) for k in _BRIEF_FIELDS} for r in rows]
    return json_response_pretty(rows)


def read(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    q = ctx.query
    jc = cache()
    path = _path(ctx)

    if q.get("category") is not None or flag(q, "brief"):
        return _read_filtered(q, jc, path)

    if flag(q, "active"):
        items = jc.get(path)
        return json_response_pretty([
            r for r in items
            if r.get("type") == "question" and r.get("status") == "active"
        ])

    if flag(q, "candidates"):
        items = jc.get(path)
        return json_response_pretty([r for r in items if r.get("type") == "candidate"])

    if flag(q, "all"):
        return json_response_pretty(jc.get(path))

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
            text = rec.get("text", "")
            truncated = text[:60] + "..." if len(text) > 60 else text
            rec_id = rec.get("id", "?")
            if rec.get("type") == "question":
                yr = rec.get("yield_rate", 0.0) or 0.0
                ta = rec.get("times_asked", 0) or 0
                # : a non-active question must read as non-active.
                # Without a marker, retired questions print exactly like live
                # ones — measured seven misreads in five days across four
                # agents (goal progress_note; rb-12011).
                status = rec.get("status") or "active"
                if status == "active":
                    lines.append(f"{rec_id}: {truncated} [yield={yr:.2f}, asked={ta}]")
                else:
                    lines.append(f"{rec_id}: {truncated} [{status.upper()}] [yield={yr:.2f}, asked={ta}]")
            else:
                lines.append(f"{rec_id}: {truncated} [CANDIDATE]")
        return plain_lines(lines)

    return missing_flag_error(["active", "candidates", "all", "id", "summary"])


def register(routes) -> None:
    routes[("GET", "/v1/spark-questions/read")] = read
