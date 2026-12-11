#!/usr/bin/env python3
"""claim_artifact_sweep.py — find EVERY artifact asserting a falsified claim.

Mechanises guard-1710: when a measurement falsifies a claim, sweep for every
artifact that still asserts it and fix them in the SAME change. Recording the
correction in ONE artifact while another keeps emitting the old claim leaves a
half-corrected state that is worse than no correction, because the stale copy
is what the next reader finds.

The procedure is deterministic given the claim's distinctive tokens, which is
why this is a `utility` mechanisation and not a judgment call:

  1. grep the tokens across the FULL surface set (below)
  2. classify each hit  ASSERTS / ALREADY_CORRECTED / UNRELATED
  3. recommend a correction SHAPE per hit (edit-in-place vs qualify-in-place)

Step 2 is the load-bearing one. A raw grep emits false edit targets — the same
words used in an unrelated sentence, or a line that ALREADY carries the
retraction. Editing either is a fresh defect.

SURFACE SET (widened by gap-040's third encounter, g-335-392):
  knowledge tree · world conventions · core conventions · framework config ·
  framework rules · skills · THE REASONING BANK · guardrails · goal
  descriptions · framework scripts (docstrings + stdout/stderr strings) ·
  optionally a product repo's source docblocks and docs/

The reasoning bank is the easiest to miss and the worst to leave stale: an rb
`when_to_use` fires at the exact decision the stale claim would misinform. In
g-335-392 rb-5545 surfaced ONLY because an unrelated protocol step happened to
mandate a duplicate check — luck, not coverage. Mechanising that is the point.

POSITIVE CONTROL: every surface reports how many records/files it actually
scanned. A surface that scanned 0 is reported as UNREADABLE, never as "clean"
(rb-245 / guard-1102 — a zero measured through a failed path is vacuous, and
this tool exists to prevent exactly that class of error).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _paths import PROJECT_ROOT, WORLD_DIR  # type: ignore
except Exception:  # pragma: no cover - fallback for hermetic tests
    PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
    WORLD_DIR = Path(os.environ.get("MIND_WORLD", PROJECT_ROOT / ".mind-data" / "world"))

# A hit is ALREADY_CORRECTED when one of these sits near the matched tokens.
# Deliberately generous: a false ALREADY_CORRECTED costs a second look, while a
# false ASSERTS costs an edit that re-breaks a corrected artifact.
RETRACTION_MARKERS = re.compile(
    r"\b(falsifi\w*|refut\w*|retract\w*|correct(?:ed|ion)|supersed\w*|"
    r"no longer (?:true|valid|correct|holds)|turned out|was wrong|"
    r"NOT the reason|not the case|disprov\w*|obsolete|stale|deprecated|"
    r"do not (?:re-?implement|reuse|trust)|never (?:was|held))\b",
    re.IGNORECASE,
)

# Stores whose records must be MARKED, never removed (guard-1072: union-by-id
# merge handlers have no tombstone, so a pop silently resurrects on next merge).
MARK_NEVER_REMOVE = {"reasoning_bank", "guardrails", "goals", "goals_agent_queue"}

# The goal fields the sweep reads, on the world surface and on every agent queue ().
# MEASURED, not assumed (rb-245), 2026-11-23, python3 over world/aspirations.jsonl plus every
# agents/*/aspirations.jsonl (6 files, 43,803,443 bytes, 5,376 goals): progress_note=2758
# (16,887,775 chars), outcome_note=686, verify_summary=1, verification_summary=0. progress_note is
# where an executor records interim conclusions, so leaving it out left most of the narrative
# surface unread.
_GOAL_FIELDS = ["title", "description", "motivation", "progress_note",
                "outcome_note", "verify_summary", "verification_summary"]
# An APPEND-ORDERED field is classified block by block, and the LAST block that speaks to the claim
# decides (guard-5556: a later section stands over an earlier one). One retraction marker anywhere
# in a 15,000-char note must not mask a block that still asserts the claim, and a later block that
# corrects an earlier one has landed the retraction. Blocks end at an `[appended:<marker>]` line;
# a block without its own marker merges into the next (guard-6707), so the split is approximate.
_APPEND_ORDERED_FIELDS = {"progress_note"}
_APPEND_MARKER_LINE = re.compile(r"^\[appended:[^\]]*\][ \t]*$", re.M)


# Vendored/build trees carry no authored claims and will exhaust the per-surface
# cap before a single first-party file is reached (measured: a product repo hit
# the 4000 cap almost entirely on node_modules).
EXCLUDE_DIRS = {"node_modules", ".git", "dist", "build", ".next", ".venv",
                "venv", "vendor", "__pycache__", ".mypy_cache", ".pytest_cache",
                "coverage", ".turbo", "out", "target"}


def _iter_text_files(root: Path, patterns, limit=None):
    """Files under root matching any glob, vendor dirs excluded. Deterministic.

    Returns (files, truncated). `truncated` is load-bearing: a capped scan that
    reports only its count reads exactly like a complete one, which is the
    failure this whole tool exists to prevent (guard-1760).
    """
    seen = []
    if not root.exists():
        return [], False
    for pat in patterns:
        try:
            seen.extend(sorted(root.glob(pat)))
        except Exception:
            continue
    uniq, out, truncated = set(), [], False
    for p in seen:
        if p in uniq or not p.is_file():
            continue
        if EXCLUDE_DIRS & set(p.parts):
            continue
        uniq.add(p)
        out.append(p)
        if limit and len(out) >= limit:
            truncated = True
            break
    return out, truncated


def _read(p: Path):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None


def _jsonl_records(path: Path):
    """Read a JSONL store. Returns (records, error). Never raises."""
    if not path.exists():
        return [], f"missing: {path}"
    out = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception as exc:
        return [], f"unreadable: {exc}"
    return out, None


def _windows(text, tokens, radius):
    """Yield (line_no, excerpt, matched_tokens) for regions where tokens cluster."""
    lines = text.splitlines()
    low = [ln.lower() for ln in lines]
    hits = []
    for i, ln in enumerate(low):
        matched = [t for t in tokens if t.lower() in ln]
        if not matched:
            continue
        lo, hi = max(0, i - radius), min(len(lines), i + radius + 1)
        window = "\n".join(lines[lo:hi])
        wl = window.lower()
        near = [t for t in tokens if t.lower() in wl]
        hits.append((i + 1, window, sorted(set(near)), lines[i].strip(), (lo + 1, hi)))
    return hits


def _merge_adjacent(hits, gap=6):
    """Collapse hits whose line numbers are within `gap` — one artifact region."""
    if not hits:
        return []
    hits = sorted(hits, key=lambda h: h[0])
    out = [hits[0]]
    for h in hits[1:]:
        if h[0] - out[-1][0] <= gap:
            prev = out[-1]
            out[-1] = (prev[0], prev[1], sorted(set(prev[2]) | set(h[2])), prev[3],
                       (prev[4][0], max(prev[4][1], h[4][1])))
        else:
            out.append(h)
    return out


def classify(excerpt, matched_tokens, all_tokens, min_tokens):
    """ASSERTS | ALREADY_CORRECTED | UNRELATED, plus the reason.

    The three-way split is the whole value over a raw grep:
      UNRELATED         -> same words, not this claim. Do NOT edit.
      ALREADY_CORRECTED -> the retraction already landed here. Do NOT re-edit.
      ASSERTS           -> still states the falsified claim. THIS is the work.
    """
    n = len(matched_tokens)
    required = min(min_tokens, len(all_tokens))
    if n < required:
        return "UNRELATED", (
            f"only {n}/{len(all_tokens)} distinct token(s) co-occur "
            f"(needs {required}) — same words, different subject"
        )
    m = RETRACTION_MARKERS.search(excerpt)
    if m:
        return "ALREADY_CORRECTED", (
            f"retraction marker {m.group(0)!r} within the window — "
            "already carries the correction; re-editing would be a fresh defect"
        )
    return "ASSERTS", f"{n}/{len(all_tokens)} tokens co-occur with no retraction marker nearby"


def correction_shape(surface):
    """guard-1072: union-by-id stores must be MARKED, never removed."""
    # Per-agent queues are named goals_agent_<name> — prefix-match, or every
    # peer queue silently loses the never-remove warning it most needs.
    if surface in MARK_NEVER_REMOVE or surface.startswith("goals_agent"):
        return (
            "qualify-in-place (amend the record) or mark retired — "
            "NEVER pop/remove: union-by-id merge has no tombstone (guard-1072)"
        )
    if surface == "tree_index":
        # An index summary is a field of the tree index: never a hand edit (guard-740).
        return ("set it with tree-update.sh --set <key> summary <value>, then regenerate "
                "the summary cache with load-tree-summary.sh (guard-740)")
    return "edit-in-place"


# One source for the product-repo text surface (). A glob list is a hidden premise:
# it once omitted .tsx/.jsx/.mjs/.cjs/.sh, so a claim falsified there was never read while the
# coverage table still counted the surface as scanned. The coverage table now prints these.
PRODUCT_REPO_GLOBS = ["**/*.md", "**/*.java", "**/*.py", "**/*.ts", "**/*.tsx", "**/*.js",
                      "**/*.jsx", "**/*.mjs", "**/*.cjs", "**/*.lua", "**/*.sh"]


def sweep(tokens, min_tokens=2, radius=2, product_repo=None, per_surface_limit=4000):
    surfaces = {}

    def add_text_surface(name, root, patterns, label_root=None):
        files, truncated = _iter_text_files(root, patterns, limit=per_surface_limit)
        rec = {"scanned": len(files), "unit": "files", "hits": [], "error": None,
               "truncated": truncated, "patterns": list(patterns)}
        if not root.exists():
            # Only a MISSING root is vacuous. A root that exists and holds
            # nothing is an informative zero — see `unreadable` below.
            rec["error"] = f"root missing: {root}"
        for p in files:
            txt = _read(p)
            if txt is None:
                continue
            lines = txt.splitlines()
            for ln, window, matched, line, span in _merge_adjacent(_windows(txt, tokens, radius)):
                # The retraction marker is searched over the SAME span the tokens were counted over
                # (): a marker inside a later merged hit's window used to be invisible.
                verdict, why = classify("\n".join(lines[span[0] - 1:span[1]]), matched, tokens, min_tokens)
                rec["hits"].append({
                    "surface": name,
                    "path": str(p.relative_to(label_root or PROJECT_ROOT))
                    if str(p).startswith(str(label_root or PROJECT_ROOT)) else str(p),
                    "line": ln,
                    "verdict": verdict,
                    "why": why,
                    "matched_tokens": matched,
                    "excerpt": line[:240],
                    "span_lines": f"{span[0]}-{span[1]}",
                    "correction_shape": correction_shape(name),
                })
        surfaces[name] = rec

    def add_jsonl_surface(name, path, fields, nested_key=None):
        """Scan a JSONL store. `nested_key` flattens sub-records (goals inside
        aspirations) — without it the goal-description surface scans only the 28
        aspiration wrappers and silently misses all ~4700 goals inside them."""
        records, err = _jsonl_records(path)
        if nested_key:
            flat = []
            for r in records:
                for sub in (r.get(nested_key) or []):
                    if isinstance(sub, dict):
                        flat.append(sub)
            records = flat
        rec = {"scanned": len(records), "unit": "records", "hits": [], "error": err}
        for r in records:
            blob = "\n".join(str(r.get(f, "")) for f in fields
                             if r.get(f) and f not in _APPEND_ORDERED_FIELDS)
            units = [blob] if blob else []
            for f in fields:
                if f in _APPEND_ORDERED_FIELDS and r.get(f):
                    units.extend(b.strip() for b in _APPEND_MARKER_LINE.split(str(r[f])) if b.strip())
            if not units:
                continue
            judged = []
            for unit in units:
                low = unit.lower()
                matched = sorted({t for t in tokens if t.lower() in low})
                if matched:
                    judged.append((classify(unit, matched, tokens, min_tokens), matched))
            if not judged:
                continue
            # The latest unit that speaks to the claim decides; UNRELATED speaks to nothing.
            speaking = [j for j in judged if j[0][0] != "UNRELATED"]
            (verdict, why), matched = (speaking or judged)[-1]
            rec["hits"].append({
                "surface": name,
                "path": f"{path.name}#{r.get('id') or r.get('goal_id') or '?'}",
                "record_id": r.get("id") or r.get("goal_id"),
                "line": None,
                "verdict": verdict,
                "why": why,
                "matched_tokens": matched,
                "excerpt": (r.get("title") or r.get("rule") or blob)[:240],
                "correction_shape": correction_shape(name),
            })
        surfaces[name] = rec

    add_text_surface("knowledge_tree", WORLD_DIR / "knowledge" / "tree", ["**/*.md"], WORLD_DIR)
    # 2026-11-30: the index summaries in _tree.yaml are the copy retrieval serves first
    # (guard-3886, rb-7465), and the **/*.md glob above never reads them; a superseded claim
    # in one summary stood through two sweeps and was found by a hand grep only. Parsed, not
    # line-scanned: the index wraps each summary across lines, which splits multi-word tokens.
    # One unit per node, keyed by node key. The index exists wherever a tree does, so a
    # missing or unparseable index is a failed path (UNREADABLE), never an informative zero.
    _index = WORLD_DIR / "knowledge" / "tree" / "_tree.yaml"
    _idx = {"scanned": 0, "unit": "summaries", "hits": [], "error": None}
    try:
        import yaml  # only this surface needs it
        _loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        _nodes = (yaml.load(_index.read_text(encoding="utf-8"), Loader=_loader) or {}).get("nodes") or {}
    except FileNotFoundError:
        _idx["error"], _nodes = f"index missing: {_index}", {}
    except Exception as exc:
        _idx["error"], _nodes = f"index unreadable: {exc}", {}
    if not _idx["error"] and not (isinstance(_nodes, dict) and _nodes):
        # Every real index carries a nodes mapping: an empty, null, absent or non-mapping
        # one measured nothing, so it is a failed read too, never a clean zero.
        _idx["error"] = f"index has no nodes mapping: {_index}"
    for _key, _node in (_nodes.items() if isinstance(_nodes, dict) else ()):
        _summary = str(_node.get("summary") or "") if isinstance(_node, dict) else ""
        if not _summary:
            continue
        _idx["scanned"] += 1
        _low = _summary.lower()
        _matched = sorted({t for t in tokens if t.lower() in _low})
        if not _matched:
            continue
        _verdict, _why = classify(_summary, _matched, tokens, min_tokens)
        _idx["hits"].append({
            "surface": "tree_index", "path": f"{_index.name}#{_key}", "record_id": _key,
            "line": None, "verdict": _verdict, "why": _why, "matched_tokens": _matched,
            "excerpt": _summary[:240], "correction_shape": correction_shape("tree_index"),
        })
    surfaces["tree_index"] = _idx
    add_text_surface("world_conventions", WORLD_DIR / "conventions", ["*.md"], WORLD_DIR)
    add_text_surface("core_conventions", PROJECT_ROOT / "core" / "config" / "conventions", ["*.md"])
    add_text_surface("framework_config", PROJECT_ROOT / "core" / "config", ["*.md", "*.yaml"])
    add_text_surface("framework_rules", PROJECT_ROOT / ".claude" / "rules", ["*.md"])
    add_text_surface("skills", PROJECT_ROOT / ".claude" / "skills", ["*/SKILL.md"])
    add_text_surface("framework_scripts", PROJECT_ROOT / "core" / "scripts", ["*.py", "*.sh"])
    # : the daemon source (endpoints, world handlers, their tests) is a
    # surface none of the above reads; a stale claim in a daemon comment was
    # found by hand scan only. Missing root reads UNREADABLE like every text surface.
    add_text_surface("mind_api", PROJECT_ROOT / "mind_api", ["src/**/*.py", "tests/**/*.py"])
    # : the domain scripts (world/scripts) were read only when a caller passed
    # --product-repo; a closure that swept the default surfaces left live copies standing in them.
    add_text_surface("world_scripts", WORLD_DIR / "scripts", ["**/*.py", "**/*.sh"], WORLD_DIR)

    add_jsonl_surface("reasoning_bank", WORLD_DIR / "reasoning-bank.jsonl",
                      ["title", "content", "when_to_use", "failure_lesson"])
    add_jsonl_surface("guardrails", WORLD_DIR / "guardrails.jsonl",
                      ["rule", "trigger_condition", "action_hint"])
    # Goal descriptions live NESTED inside aspiration records — flatten, or this
    # surface scans 28 wrappers instead of ~4700 goals (measured 2026-08-01).
    add_jsonl_surface("goals", WORLD_DIR / "aspirations.jsonl",
                      _GOAL_FIELDS, nested_key="goals")  # population measured at _GOAL_FIELDS
    # EVERY agent's private queue, not just the bound one. A claim asserted in a
    # peer's goal description is exactly as stale-making as one in mine, and
    # scoping to MIND_AGENT hid 4 of 5 live queues (measured 2026-08-01).
    # Routed through agents_root() so it tracks an AGENTS_PARENT_DIR rename —
    # a depth-1 glob here would silently match nothing (CLAUDE.md audit table).
    try:
        from _paths import agents_root  # type: ignore
        _agent_queues = sorted(agents_root().glob("*/aspirations.jsonl"))
    except Exception:
        _agent_queues = []
    for _q in _agent_queues:
        add_jsonl_surface(f"goals_agent_{_q.parent.name}", _q,
                          _GOAL_FIELDS, nested_key="goals")

    if product_repo:
        pr = Path(product_repo)
        add_text_surface("product_repo", pr, PRODUCT_REPO_GLOBS, pr)

    all_hits = [h for s in surfaces.values() for h in s["hits"]]
    asserts = [h for h in all_hits if h["verdict"] == "ASSERTS"]
    # A zero is vacuous ONLY when the path failed. A surface whose root exists
    # and legitimately holds nothing scanned zero and told you something true —
    # conflating the two makes every sparse deployment look broken and trains
    # readers to ignore the warning that matters (rb-245 protects the FIRST case).
    unreadable = [n for n, s in surfaces.items() if s["scanned"] == 0 and s["error"]]
    empty = [n for n, s in surfaces.items() if s["scanned"] == 0 and not s["error"]]

    truncated = [n for n, s in surfaces.items() if s.get("truncated")]

    return {
        "tokens": tokens,
        "min_tokens_to_assert": min_tokens,
        "surfaces_scanned": len(surfaces),
        "coverage": {n: {"scanned": s["scanned"], "unit": s["unit"], "error": s["error"],
                         "truncated": s.get("truncated", False),
                         "patterns": s.get("patterns")}
                     for n, s in surfaces.items()},
        "truncated_surfaces": truncated,
        "unreadable_surfaces": unreadable,
        "empty_surfaces": empty,
        "counts": {
            "total_hits": len(all_hits),
            "ASSERTS": len(asserts),
            "ALREADY_CORRECTED": sum(1 for h in all_hits if h["verdict"] == "ALREADY_CORRECTED"),
            "UNRELATED": sum(1 for h in all_hits if h["verdict"] == "UNRELATED"),
        },
        "verdict": (
            "UNREADABLE_SURFACES" if unreadable else
            "TRUNCATED_SURFACES" if truncated else
            "CORRECTIONS_REQUIRED" if asserts else
            "CLEAN"
        ),
        "asserts": sorted(asserts, key=lambda h: (h["surface"], h["path"], h["line"] or 0)),
        "all_hits": all_hits,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tokens", required=True,
                    help="Comma-separated distinctive tokens of the falsified claim.")
    ap.add_argument("--claim", default="", help="One-line statement of the falsified claim (echoed).")
    ap.add_argument("--min-tokens", type=int, default=2,
                    help="Distinct tokens that must co-occur for ASSERTS (default 2).")
    ap.add_argument("--radius", type=int, default=2, help="Context lines each side (default 2).")
    ap.add_argument("--product-repo", default=None, help="Optional product repo root to also scan.")
    ap.add_argument("--output", choices=["json", "text"], default="text")
    ap.add_argument("--show", type=int, default=25, help="Max ASSERTS rows in text output.")
    ap.add_argument("--limit", type=int, default=4000,
                    help="Max files scanned per text surface (default 4000). A surface "
                         "that hits this is reported TRUNCATED — coverage is incomplete.")
    args = ap.parse_args()

    tokens = [t.strip() for t in args.tokens.split(",") if t.strip()]
    if not tokens:
        print(json.dumps({"error": "no tokens supplied"}))
        return 2

    res = sweep(tokens, min_tokens=args.min_tokens, radius=args.radius,
                product_repo=args.product_repo, per_surface_limit=args.limit)
    res["claim"] = args.claim

    if args.output == "json":
        print(json.dumps(res, indent=1))
    else:
        print(f"claim-artifact-sweep  tokens={tokens}  min_tokens={args.min_tokens}")
        if args.claim:
            print(f"  falsified claim: {args.claim}")
        print(f"  VERDICT: {res['verdict']}")
        c = res["counts"]
        print(f"  hits: {c['total_hits']}  ASSERTS={c['ASSERTS']} "
              f"ALREADY_CORRECTED={c['ALREADY_CORRECTED']} UNRELATED={c['UNRELATED']}")
        print("  coverage (positive control — a 0 here is UNREADABLE, not clean):")
        for n, cov in res["coverage"].items():
            if cov["scanned"] == 0:
                flag = "  <-- UNREADABLE (vacuous zero)" if cov["error"] \
                    else "  <-- empty (root present, nothing to scan)"
            elif cov.get("truncated"):
                flag = "  <-- TRUNCATED at cap: coverage INCOMPLETE, raise --limit"
            else:
                flag = ""
            err = f" err={cov['error']}" if cov["error"] else ""
            pats = f" globs={' '.join(cov['patterns'])}" if cov.get("patterns") else ""
            print(f"    {n:<20} {cov['scanned']:>6} {cov['unit']}{err}{flag}{pats}")
        if res["asserts"]:
            print(f"  --- ASSERTS (correct ALL of these in ONE change, guard-1710) ---")
            for h in res["asserts"][:args.show]:
                loc = f":{h['line']}" if h["line"] else ""
                print(f"    [{h['surface']}] {h['path']}{loc}")
                print(f"       {h['excerpt']}")
                if h.get("span_lines"):
                    print(f"       tokens counted and marker searched over lines {h['span_lines']}")
                print(f"       why: {h['why']}")
                print(f"       fix: {h['correction_shape']}")
            if len(res["asserts"]) > args.show:
                print(f"    ... and {len(res['asserts']) - args.show} more (use --output json)")
    return {"UNREADABLE_SURFACES": 3, "TRUNCATED_SURFACES": 4}.get(res["verdict"], 0)


if __name__ == "__main__":
    sys.exit(main())
