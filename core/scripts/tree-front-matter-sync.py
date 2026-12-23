#!/usr/bin/env python3
"""tree-front-matter-sync.py — Layer A of the tree-edit consistency stack.

PostToolUse hook helper, invoked by tree-sync-check.sh whenever a tree node
.md file is written or edited. Mutates ONLY the mechanical front-matter
fields where today's date or current SID is the unambiguous right answer:

  - last_updated → today's date (always overwrite)
  - last_update_trigger.session → current MIND_SID (always ensure)
  - last_update_trigger.source → the goal THIS session is executing, per
                                 _executing_goal.py (fill only if missing;
                                 left unset when no goal is this session's)
  - RETIRED keys (`parent:`)   → removed (g-115-11490; _tree_fm_retired.py)

Layer A NEVER touches semantic fields — those need LLM judgment and belong
to Layer B (/tree edit Step 4):

  - topic
  - _tree.yaml summary
  - last_update_trigger.type

Also bumps the matching node's last_updated in _tree.yaml so retrieval
surfaces see fresh metadata, via locked_modify_yaml (the canonical write
path tree.py uses).

Refusal cases (the script EXITS without mutation, prints advisory):
  - Front-matter YAML is malformed
  - last_update_trigger exists in non-dict form (legacy scalar/list)

Skipped index bump (the .md is still synced; one stderr line, exit 0; g-115-5613):
  - no _tree.yaml node has the virtual path as its `file:` (the match is exact)
  - _tree.yaml is missing or does not parse

A busy index lock is retried twice; a bump that still loses is noted under
core/logs/tree-index-sync-pending/ and applied by the next bump (g-378-19325).

Fail-open on any unexpected error: stderr line, exit 0. Never blocks the edit.
"""

import argparse
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

try:
    import yaml
    from _paths import CORE_ROOT, WORLD_DIR  # type: ignore
    from _fileops import locked_modify_yaml  # type: ignore
except Exception as e:
    print(f"tree-front-matter-sync: setup error: {e}", file=sys.stderr)
    sys.exit(0)

# Separate from the setup imports above: a deployment missing the helper loses
# only the retired-key strip, never the last_updated sync that is this hook's
# primary job.
try:
    from _tree_fm_retired import RetiredKeyStripError, strip_retired_fm_keys  # type: ignore
except Exception as e:
    strip_retired_fm_keys = None
    print(f"tree-front-matter-sync: retired-key strip unavailable: {e}", file=sys.stderr)


# Match the front-matter block but DO NOT consume any trailing newline after
# the closing '---'. We preserve the body verbatim so writes don't strip
# reader-friendly whitespace. Pattern handles both LF and CRLF (we normalize
# to LF before matching anyway, but keeping `\r?\n` is defense-in-depth).
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.DOTALL)

# Index-lock policy (). The lock waits and pauses add up to at most
# 3*4 + 1 + 2 = 15 s, inside the 30 s the PostToolUse hook is given in
# .claude/settings.json.
_LOCK_WAIT_S = 4
_RETRY_PAUSES_S = (1, 2)

# Sentinel — distinguish empty FM (safe to populate) from malformed FM
# (must abort to avoid silently dropping user content).
_PARSE_ERROR = object()


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


def _read_file_lf(path):
    """Return (lf_text, line_ending) where lf_text uses '\\n' regardless of
    on-disk convention, and line_ending is '\\r\\n' or '\\n' for restoration.

    CRITICAL — DO NOT switch to read_text. Path.read_text on Windows
    converts CRLF to LF on read AND write_text converts LF back to CRLF on
    write, silently changing line endings for any file whose original
    convention disagrees with the platform default. Empirically verified
    2026-05-10: 977 of 985 tree node files are LF; using read_text/write_text
    would mass-convert them to CRLF on first hook fire. Binary I/O + explicit
    line-ending detection is the only safe pattern.
    """
    raw = path.read_bytes()
    lineend = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8").replace("\r\n", "\n")
    return text, lineend


def _write_file_atomic(path, lf_text, lineend):
    """Atomic write: encode lf_text with the original line ending, write to
    tmp, os.replace into place. Binary mode — see _read_file_lf docstring."""
    out = lf_text.replace("\n", lineend).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp-fmsync")
    tmp.write_bytes(out)
    os.replace(str(tmp), str(path))


# ---------------------------------------------------------------------------
# Front-matter parsing (read-only — never used for output)
# ---------------------------------------------------------------------------


def _split_front_matter(content):
    """Return (fm_text, body) or (None, content) if no front matter."""
    m = _FRONT_MATTER_RE.match(content)
    if not m:
        return None, content
    return m.group(1), content[m.end():]


def _parse_fm(fm_text):
    """Return parsed dict, {} if FM is empty, or _PARSE_ERROR on YAML error."""
    if not fm_text or not fm_text.strip():
        return {}
    try:
        data = yaml.load(fm_text, Loader=yaml.CSafeLoader)
    except yaml.YAMLError:
        return _PARSE_ERROR
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Surgical text mutators (preserve unrelated lines byte-for-byte)
# ---------------------------------------------------------------------------


def _set_root_scalar(fm_text, field, value):
    """Replace `field: <anything>` at column 0; insert at end if missing.
    Returns the new fm_text. Caller passes value pre-formatted (e.g. quoted)."""
    pat = re.compile(rf"^{re.escape(field)}:[ \t]*[^\n]*$", re.MULTILINE)
    new_line = f"{field}: {value}"
    new_text, n = pat.subn(new_line, fm_text, count=1)
    if n > 0:
        return new_text
    sep = "" if not fm_text or fm_text.endswith("\n") else "\n"
    return fm_text + sep + new_line


def _block_end_offset(fm_text, after_parent_offset):
    """Given offset just after a `parent:` line's newline, return the offset
    where the parent's block ends — first subsequent line at column 0, or end."""
    after = fm_text[after_parent_offset:]
    m = re.search(r"^[^ \t\n]", after, re.MULTILINE)
    return after_parent_offset + (m.start() if m else len(after))


def _set_nested_scalar(fm_text, parent, child, value, default_indent="  "):
    """Replace `<indent>child: <anything>` inside the block under `parent:`.
    Inserts the child line at end of block if missing. Inserts the entire
    block (parent + child) at end of fm_text if parent is missing.

    Returns new fm_text. Returns None if `parent:` exists in INLINE form
    (e.g. `parent: foo` or `parent: {a: 1}`) — caller should refuse.
    """
    parent_line = re.search(rf"^{re.escape(parent)}:[ \t]*$", fm_text, re.MULTILINE)
    if not parent_line:
        # Maybe inline form?
        if re.search(rf"^{re.escape(parent)}:[ \t]+\S", fm_text, re.MULTILINE):
            return None
        # Parent missing — append a fresh block at end
        sep = "" if not fm_text or fm_text.endswith("\n") else "\n"
        return f"{fm_text}{sep}{parent}:\n{default_indent}{child}: {value}"

    # Parent exists as block. Move past its terminating newline (if any).
    after_parent = parent_line.end()
    if after_parent < len(fm_text) and fm_text[after_parent] == "\n":
        after_parent += 1

    block_end = _block_end_offset(fm_text, after_parent)
    block = fm_text[after_parent:block_end]

    # Detect indent from first existing child line
    indent = default_indent
    for line in block.split("\n"):
        if line and line[:1] in (" ", "\t"):
            stripped = line.lstrip(" \t")
            indent = line[:len(line) - len(stripped)]
            break

    # Try to replace existing child within the block
    pat = re.compile(rf"^{re.escape(indent)}{re.escape(child)}:[ \t]*[^\n]*$", re.MULTILINE)
    new_child_line = f"{indent}{child}: {value}"
    new_block, n = pat.subn(new_child_line, block, count=1)
    if n > 0:
        return fm_text[:after_parent] + new_block + fm_text[block_end:]

    # Child not found — append at end of block, before any trailing newlines
    block_stripped = block.rstrip("\n")
    trailing = block[len(block_stripped):]  # preserve trailing newlines
    new_block = f"{block_stripped}\n{new_child_line}{trailing}" if block_stripped else f"{new_child_line}\n"
    return fm_text[:after_parent] + new_block + fm_text[block_end:]


# ---------------------------------------------------------------------------
# External lookups
# ---------------------------------------------------------------------------


def _read_in_flight_goal(agent, sid):
    """The goal session `sid` is executing, for trigger.source; '' when that
    cannot be told.

    The agent-keyed in_flight row names the REDUCER's goal, so it answers only
    when `sid` IS the reducer; a worker Body's own goal lives in its
    in_flight_bodies.<sid> row, and an assistant or observer session has none.
    Reading the agent-keyed row for every session put the loop's goal on tree
    edits that other sessions of the same agent made (the defect g-378-18813
    fixed for reasoning-bank stamps). _executing_goal.py holds the rule; this
    is the same call tree.py _read_in_flight_goal_id makes (g-306-544)."""
    if not agent:
        return ""
    try:
        from _executing_goal import read_reducer_sid, resolve_executing_goal_id
        from _paths import AGENT_DIR, SESSION_DIRNAME
        state_dir = (AGENT_DIR / SESSION_DIRNAME) if AGENT_DIR else None
        gid = resolve_executing_goal_id(
            Path(WORLD_DIR), agent, sid, read_reducer_sid(state_dir),
            core_path=Path(WORLD_DIR) / "team-state.yaml")
    except Exception:
        return ""
    return str(gid) if gid else ""


def _find_tree_key(virtual_path):
    """Scan _tree.yaml for the node whose `file:` equals virtual_path.

    Returns (key, unreadable). key is '' when no node matched. unreadable is '' when
    the index was read, else why it could not be: a miss on an index that was read and
    a miss on one that was not call for opposite remedies, so the caller must be able
    to tell them apart (g-115-5613).
    """
    tree_yaml = Path(WORLD_DIR) / "knowledge" / "tree" / "_tree.yaml"
    if not tree_yaml.is_file():
        return "", "the index file is missing"
    try:
        data = yaml.load(tree_yaml.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader) or {}
    except (OSError, yaml.YAMLError) as e:
        return "", f"the index file could not be read ({type(e).__name__})"
    nodes = data.get("nodes") or {}
    for key, node in nodes.items():
        if isinstance(node, dict) and node.get("file") == virtual_path:
            return key, ""
    return "", ""


def _pending_dir():
    """Where a bump that lost every attempt is noted, one file per node key."""
    override = os.environ.get("TREE_SYNC_PENDING_DIR", "")
    return Path(override) if override else Path(CORE_ROOT) / "logs" / "tree-index-sync-pending"


def _record_pending(key, today):
    """Note that `key` still needs its index bump. Returns the file, or None."""
    try:
        path = _pending_dir() / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(today, encoding="utf-8")
        return path
    except OSError:
        return None


def _read_pending():
    """{key: (date, file)} for the noted bumps. Unreadable entries are skipped."""
    found = {}
    try:
        for path in _pending_dir().iterdir():
            day = path.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                found[path.name] = (day, path)
    except OSError:
        pass
    return found


def _bump_tree_yaml_last_updated(key, today, virtual_path=""):
    """Atomically set nodes[key].last_updated AND top-level last_updated.

    A busy index lock is retried; when every attempt loses, the key is noted as
    pending and the next bump that gets the lock applies it (g-378-19325).
    Returns True on success, False on any failure (fail-open hook)."""
    if not key:
        return False
    tree_yaml = Path(WORLD_DIR) / "knowledge" / "tree" / "_tree.yaml"
    if not tree_yaml.is_file():
        return False

    applied = []

    def _do(data):
        applied.clear()
        if not isinstance(data, dict):
            return data
        nodes = data.get("nodes") or {}
        wanted = {k: day for k, (day, _) in pending.items()}
        wanted[key] = today
        for k, day in wanted.items():
            node = nodes.get(k)
            if not isinstance(node, dict):
                continue
            # A noted date is older than a newer bump: never move a row back.
            if k == key or str(node.get("last_updated") or "") < day:
                node["last_updated"] = day
            applied.append(k)
        if key in applied:
            data["nodes"] = nodes
            data["last_updated"] = today
        return data

    # Broad except is intentional: hook MUST fail open per guard-141.
    # Lock timeout, YAML parse error, file-permission failure — all silently
    # surface to stderr and continue. Never block the user's edit.
    attempts = len(_RETRY_PAUSES_S) + 1
    for attempt in range(1, attempts + 1):
        pending = _read_pending()
        try:
            # : a second same-day edit of the node leaves the data as read,
            # and under own-cloud every rewrite is a new object version of the index.
            locked_modify_yaml(str(tree_yaml), _do, skip_if_unchanged=True,
                               lock_timeout=_LOCK_WAIT_S)
        except TimeoutError as e:
            if attempt < attempts:
                # Shaped like the routine confirmation so the wrapper drops it.
                print(f"FRONT-MATTER-SYNC: {virtual_path or key} — last_updated→index lock "
                      f"busy, retrying ({attempt + 1}/{attempts})", file=sys.stderr)
                time.sleep(_RETRY_PAUSES_S[attempt - 1])
                continue
            noted = _record_pending(key, today)
            note = (f"noted as pending in {noted}, the next index bump applies it"
                    if noted else "and the pending note could not be written")
            print(f"tree-front-matter-sync: _tree.yaml update failed after {attempts} "
                  f"attempts: {e}; node {key} {note}", file=sys.stderr)
            return False
        except Exception as e:
            print(f"tree-front-matter-sync: _tree.yaml update failed: {e}", file=sys.stderr)
            return False
        for k in applied:
            if k in pending:
                try:
                    pending[k][1].unlink()
                except OSError:
                    pass
        return True
    return False


def _target_refusal(md_path):
    """Return a refusal reason when md_path is not a tree-node .md under the
    tree root, else None. Never raises: an unresolvable path is refused."""
    if md_path.suffix.lower() != ".md":
        return f"target does not end in .md ({md_path.suffix or 'no extension'})"
    try:
        root = (Path(WORLD_DIR) / "knowledge" / "tree").resolve()
        target = md_path.resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return "target is not under the knowledge tree root"
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", required=True, help="Absolute path to .md file just edited")
    p.add_argument("--virtual-path", required=True, help="world/knowledge/tree/... virtual path")
    args = p.parse_args()

    md_path = Path(args.file)
    if not md_path.is_file():
        sys.exit(0)

    # File-type guard (): this script prepends a YAML block, so a
    # target that is not a tree-node .md (a shell script, a .py) would get it
    # ABOVE its shebang and fail silently at a distance. Refuse like the
    # malformed-front-matter case below: advisory, exit 0, no write.
    refusal = _target_refusal(md_path)
    if refusal:
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — REFUSED: {refusal}. "
            f"Layer A only syncs tree-node .md files under the tree root.",
            file=sys.stderr,
        )
        sys.exit(0)

    try:
        text, lineend = _read_file_lf(md_path)
    except OSError as e:
        print(f"tree-front-matter-sync: read failed: {e}", file=sys.stderr)
        sys.exit(0)

    if not text.strip():
        sys.exit(0)

    today = date.today().isoformat()
    sid = os.environ.get("MIND_SID", "").strip()
    # Subprocess-per-hook model: MIND_AGENT at this point is the same value
    # _paths read at module import (single process, no env mutation between
    # import and here). No need to dual-read from AGENT_NAME.
    agent = os.environ.get("MIND_AGENT", "").strip()
    inflight_goal = _read_in_flight_goal(agent, sid)

    fm_text, body = _split_front_matter(text)
    fm_dict = _parse_fm(fm_text) if fm_text is not None else {}

    if fm_dict is _PARSE_ERROR:
        # Refuse — silently rewriting would drop user content.
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — REFUSED: front-matter YAML is malformed. "
            f"Fix the YAML at the top of the file, then re-edit to trigger Layer A.",
            file=sys.stderr,
        )
        sys.exit(0)

    existing_trigger = fm_dict.get("last_update_trigger")
    if existing_trigger is not None and not isinstance(existing_trigger, dict):
        # Refuse — non-dict trigger is legacy/unexpected; coercing would
        # destroy the existing scalar (4 such nodes exist as of 2026-05-10).
        # Layer B's /tree edit walk is the right place to migrate.
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — REFUSED: last_update_trigger is "
            f"{type(existing_trigger).__name__} (expected dict). Migrate to dict form via "
            f"/tree edit before Layer A can update it.",
            file=sys.stderr,
        )
        sys.exit(0)

    # : remove RETIRED front-matter keys (`parent:`) on every node
    # write. Nothing reads them (the parent lives in the _tree.yaml index), so a
    # kept copy only goes stale on the next node move. The helper is shared with
    # the store migration, the merge handler and tree validate, so all four agree
    # on what is retired. An unverifiable strip leaves the file as it was.
    retired_removed = []
    if fm_text is not None and strip_retired_fm_keys is not None:
        try:
            stripped_text, retired_removed = strip_retired_fm_keys(text)
        except RetiredKeyStripError as e:
            print(f"FRONT-MATTER-SYNC: {args.virtual_path} — retired front-matter "
                  f"key left in place: {e}", file=sys.stderr)
        else:
            if retired_removed:
                s_fm, s_body = _split_front_matter(stripped_text)
                if s_fm is None:
                    retired_removed = []
                else:
                    fm_text, body = s_fm, s_body

    # All checks passed — perform surgical mutations on the FM text.
    # We use the parsed dict ONLY for read decisions (refusal checks above,
    # and the source-already-set check below). All writes are surgical so
    # unrelated lines remain byte-identical.
    new_fm_text = fm_text or ""
    new_fm_text = _set_root_scalar(new_fm_text, "last_updated", f"'{today}'")

    # Layer A's PRIMARY job is keeping last_updated in sync (.md front matter
    # above via _set_root_scalar, and _tree.yaml below via
    # _bump_tree_yaml_last_updated). Auto-filling trigger.session /
    # trigger.source is SECONDARY and only works when the trigger is in BLOCK
    # form (`last_update_trigger:` on its own line with `  type: ...` children).
    # _set_nested_scalar returns None for an INLINE-form dict
    # (`last_update_trigger: {type: ...}`) — the form most skill instructions
    # actually emit. The original code exited(0) on that None, which ABORTED
    # the primary last_updated sync and silently left _tree.yaml stale for
    # every inline-trigger node. (The deleted "should not reach here" comment
    # proved the path was believed unreachable: an inline dict passes the
    # is-dict refusal check at line ~302 but still hits this nested-write None.)
    # Fix (2026-06-04, _tree.yaml drift incident, node
    # windows-maxpath-pathresolution lagged 5 months): a None result skips
    # ONLY the nested write and FALLS THROUGH to the last_updated bump. Block
    # form still gets session/source auto-filled; inline form keeps whatever
    # session/source it was authored with (skills emit those inline already)
    # and still stays date-synced. The string-form refusal at line ~302 is
    # deliberate (legacy → Layer-B /tree-edit migration) and is preserved.
    inline_trigger_seen = False
    if sid:
        result = _set_nested_scalar(new_fm_text, "last_update_trigger", "session", sid)
        if result is None:
            inline_trigger_seen = True  # inline form — skip nested, keep date sync
        else:
            new_fm_text = result

    existing_source = (existing_trigger or {}).get("source") if isinstance(existing_trigger, dict) else None
    if inflight_goal and not existing_source:
        result = _set_nested_scalar(new_fm_text, "last_update_trigger", "source", inflight_goal)
        if result is None:
            inline_trigger_seen = True
        else:
            new_fm_text = result

    # Reconstruct file content (still in LF land)
    if fm_text is None:
        original = text.lstrip("\n")
        new_text = (
            f"---\n{new_fm_text}\n---\n\n{original}"
            if original
            else f"---\n{new_fm_text}\n---\n"
        )
    else:
        new_text = f"---\n{new_fm_text}\n---{body}"

    if new_text != text:
        try:
            _write_file_atomic(md_path, new_text, lineend)
        except OSError as e:
            print(f"tree-front-matter-sync: write failed {md_path}: {e}", file=sys.stderr)
            sys.exit(0)

    # Bump _tree.yaml node last_updated (independent of .md write success)
    key, unreadable = _find_tree_key(args.virtual_path)
    if not key:
        # : the lookup is an exact string match, so any form but the registered
        # one (absolute, ./, backslash) found nothing, and the index kept its old
        # last_updated with no word said. Say which cause it was: an unread index and an
        # unmatched path have different remedies. Keep this a line of its own:
        # tree-sync-check.sh drops a line with the summary's "last_updated→" shape as
        # routine, and would drop this one with it.
        if unreadable:
            why = f"{unreadable}, so no node was looked up"
        else:
            why = ("no node has this exact path as its file: "
                   "(registered form: world/knowledge/tree/...)")
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — ⚠ _tree.yaml NOT bumped: {why}. "
            f"The .md front matter was synced; the index was not.",
            file=sys.stderr,
        )
    bumped_yaml = (_bump_tree_yaml_last_updated(key, today, args.virtual_path)
                   if key else False)

    # Advisory: surface what changed and whether trigger.type is unset
    trigger_type = (existing_trigger or {}).get("type") if isinstance(existing_trigger, dict) else None
    parts = [f"last_updated→{today}"]
    if sid and not inline_trigger_seen:
        parts.append(f"session→{sid[:12]}…")
    if existing_source:
        parts.append("source preserved")
    elif inflight_goal and not inline_trigger_seen:
        parts.append(f"source→{inflight_goal}")
    if inline_trigger_seen:
        parts.append("trigger inline — session/source not auto-filled (run /tree edit to fill, Layer B)")
    if retired_removed:
        parts.append(f"retired key removed: {', '.join(retired_removed)}")
    if key and bumped_yaml:
        parts.append(f"_tree.yaml[{key}]✓")
    summary = ", ".join(parts)

    if not trigger_type:
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — {summary}. "
            f"⚠ trigger.type unset — if this was a semantic edit, run /tree edit "
            f"to evaluate summary/topic/type (Layer B).",
            file=sys.stderr,
        )
    else:
        print(
            f"FRONT-MATTER-SYNC: {args.virtual_path} — {summary} (trigger.type={trigger_type})",
            file=sys.stderr,
        )

    sys.exit(0)


if __name__ == "__main__":
    main()
