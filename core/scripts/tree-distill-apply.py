#!/usr/bin/env python3
"""tree-distill-apply.py: `/tree distill` steps 2-7 (archive, rewrite, metadata, log, propagate).

The model decides whether a node may be distilled at all (the coherence gate and the
shape fork in step 1), writes the 2-3 sentence summary of what is removed, and names any
extra section that must survive. Everything after that was bookkeeping it did by hand:
an archive copy with hand-built front matter, an Edit that keeps `## Decision Rules` and
`## Verified Values` "verbatim" by eye, `tree-update.sh --set growth_state distilled`, an
honour-system "Append to tree_growth_log" (which no script ever wrote: _growth_log.py
knew only DECOMPOSE, PRUNE and REPARENT), and `tree-propagate.sh`.

Usage:
  echo "<summary>" | tree-distill-apply.sh --key K --node-path <node .md>
      [--keep-section "## Heading" ...] [--title "<Topic Title>"] [--dry-run]

Steps, in order; any failure stops before the node is touched:
 1. Archive: write <WORLD_DIR>/knowledge/archive/<key>-<date>.md (front matter
    distilled_from, distilled_date, original_line_count, original_file, then the full
    original), and verify it by sha256 of the original bytes.
 2. Rewrite the node: front matter unchanged, `# <title>` (the node's own first `# `
    heading unless --title), the summary, then every kept section byte for byte, in
    their original order: Decision Rules, Verified Values and each --keep-section.
    After the write, every kept section is re-read and compared; a mismatch restores
    the original bytes and exits 1.
 3. Front matter session/last_updated stamp: a direct write fires no T21 hook, so it
    uses decision-rules-append.py's stamp_session and canonical stamper call
    (g-115-5831), not a second copy of them.
 4. One `tree-update.sh --batch`: set <key> growth_state distilled, then propagate.
    The batch shape is what _growth_log.py now recognizes as a DISTILL, so the
    tree_growth_log row is written by the writer, on both the CLI and daemon paths.

Prints {"key", "archived_to", "original_lines", "distilled_lines", "kept_sections",
"metadata", "errors"}. Exit 0 on success, 1 on any failure, 2 on bad arguments.
"""

import argparse
import datetime
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

SCRIPT_DIR = Path(__file__).resolve().parent
ALWAYS_KEEP = ("## Decision Rules", "## Verified Values")

_spec = importlib.util.spec_from_file_location(
    "decision_rules_append", SCRIPT_DIR / "decision-rules-append.py")
_dra = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_dra)


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def split_front_matter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            nl = text.find("\n", end + 4)
            cut = len(text) if nl == -1 else nl + 1
            return text[:cut], text[cut:]
    return "", text


def sections(body):
    """[(heading, block_text)] for every `## ` section, block including its heading line."""
    out, cur, buf = [], None, []
    for line in body.splitlines(keepends=True):
        if line.startswith("## "):
            if cur is not None:
                out.append((cur, "".join(buf)))
            cur, buf = line.rstrip("\r\n").strip(), [line]
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out.append((cur, "".join(buf)))
    return out


def title_of(body):
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def rebuild(text, summary, keep=(), title=None):
    fm, body = split_front_matter(text)
    wanted = set(ALWAYS_KEEP) | set(keep)
    kept = [(h, b) for h, b in sections(body) if h in wanted]
    t = title or title_of(body) or "Untitled"
    parts = [fm, "# %s\n\n%s\n" % (t, summary.strip())]
    for _, block in kept:
        parts.append("\n" + block.rstrip("\n") + "\n")
    return "".join(parts), kept


def archive_text(key, today, text, node_file):
    return ("---\ndistilled_from: %s\ndistilled_date: %s\noriginal_line_count: %d\n"
            "original_file: %s\n---\n%s" % (key, today, len(text.splitlines()), node_file, text))


def distill(key, node_path, summary, keep=(), title=None, run=_run, archive_dir=None,
            today=None, sid=None, dry_run=False):
    res = {"key": key, "archived_to": None, "original_lines": None, "distilled_lines": None,
           "kept_sections": [], "metadata": False, "errors": []}
    today = today or datetime.date.today().isoformat()
    raw = node_path.read_bytes()
    text = raw.decode("utf-8")
    new_text, kept = rebuild(text, summary, keep, title)
    res.update(original_lines=len(text.splitlines()), distilled_lines=len(new_text.splitlines()),
               kept_sections=[h for h, _ in kept])
    missing = [h for h in keep if h not in res["kept_sections"]]
    if missing:
        res["errors"].append("--keep-section not found in the node: %s" % ", ".join(missing))
        return res, 1
    if dry_run:
        return res, 0
    # 1. Archive, verified.
    if archive_dir is None:
        import _paths
        archive_dir = Path(_paths.WORLD_DIR) / "knowledge" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / ("%s-%s.md" % (re.sub(r"[^A-Za-z0-9_.-]+", "-", key), today))
    if dest.exists():
        res["errors"].append("archive already exists: %s (distilled today already?)" % dest)
        return res, 1
    dest.write_bytes(archive_text(key, today, text, str(node_path)).encode("utf-8"))
    _, archived_body = split_front_matter(dest.read_bytes().decode("utf-8"))
    if hashlib.sha256(archived_body.encode("utf-8")).hexdigest() != hashlib.sha256(raw).hexdigest():
        res["errors"].append("archive verification failed: %s does not hold the original bytes" % dest)
        return res, 1
    res["archived_to"] = str(dest)
    # 2-3. Rewrite, stamp, verify kept sections byte for byte.
    stamped = _dra.stamp_session(new_text, sid or "")
    node_path.write_bytes(stamped.encode("utf-8"))
    _dra._stamp_front_matter(node_path)
    after = dict(sections(split_front_matter(node_path.read_bytes().decode("utf-8"))[1]))
    drift = [h for h, b in kept if after.get(h, "").rstrip("\n") != b.rstrip("\n")]
    if drift:
        node_path.write_bytes(raw)
        res["errors"].append("kept sections changed in the write (%s); original restored" % ", ".join(drift))
        return res, 1
    # 4. Metadata + DISTILL log row + propagate, in one batch.
    ops = {"operations": [{"op": "set", "key": key, "field": "growth_state", "value": "distilled"},
                          {"op": "propagate", "key": key}]}
    rc, out, err = run("tree-update.sh", "--batch", stdin=json.dumps(ops))
    if rc == 0:
        res["metadata"] = True
    else:
        res["errors"].append("tree-update.sh --batch rc=%s: %s (node is distilled and archived; "
                             "re-run the batch)" % (rc, (err or out or "").strip()[:160]))
        return res, 1
    return res, 0


def main(argv=None, run=_run, stdin=None):
    import os
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--key", required=True)
    ap.add_argument("--node-path", required=True)
    ap.add_argument("--keep-section", action="append", default=[],
                    help='an extra "## Heading" to keep verbatim (repeatable)')
    ap.add_argument("--title", default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    summary = (stdin if stdin is not None else sys.stdin.read()).strip()
    if not summary:
        print(json.dumps({"key": a.key, "errors": ["the summary of what is removed is required on stdin"]}))
        return 2
    from tree import resolve_node_path
    node_path = resolve_node_path(a.node_path)
    if not node_path.exists():
        print(json.dumps({"key": a.key, "errors": ["node path does not exist: %s" % node_path]}))
        return 2
    res, rc = distill(a.key, node_path, summary, a.keep_section, a.title, run,
                      sid=os.environ.get("MIND_SID", "").strip(), dry_run=a.dry_run)
    print(json.dumps(res))
    return rc


if __name__ == "__main__":
    sys.exit(main())
