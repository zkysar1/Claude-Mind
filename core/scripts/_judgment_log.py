"""Writer rules for the judgment training logs (item 514).

A judgment log keeps one row per verdict the model gave, with the inputs it was judged on, as the labelled set a
later small model would be trained and scored on. Nothing reads one yet. The first user is
utilization-feedback.py (retrieval-utility-features.jsonl); groom_kit.py's grooming log keeps its own copy of
these rules and could move here later.

The rules, all fail-open (no function raises, and a log never changes what its caller reports):
  store    the agent-dir file to append to, or nothing to log: never under pytest unless GATE_LOG_ALLOW_PYTEST is
           set (guard-1041). It takes the RESOLVED agent dir, so the MIND_AGENT_DIR test seam holds (guard-2985).
  withhold nulls a named text field that holds a key-shaped token or a 41-character hex run and names it in
           `withheld`; the patterns are groom_kit's (HEX_RUN, KEY_SHAPES), imported so they have one home.
  append   refuses a file with a malformed line (its rows cannot be checked for doubles), skips a row whose key
           is already there, and writes the rest in one _fileops.locked_append_jsonl_many call.
"""
import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def store(agent_root, filename):
    """(path, why): the file under the resolved agent dir, or (None, None) under pytest, or (None, why)."""
    if "PYTEST_CURRENT_TEST" in os.environ and "GATE_LOG_ALLOW_PYTEST" not in os.environ:
        return None, None  # guard-1041: an incidental test never writes a live agent dir
    if not agent_root:
        return None, "no agent dir is bound"
    return Path(agent_root) / filename, None


def clip(text, limit):
    """text cut to `limit` characters, or None when there is no text."""
    return None if text is None else str(text)[:limit]


def withhold(fields, keys):
    """A copy of `fields` with each of `keys` whose text holds a key-shaped token or a 41-character hex run set to
    None and named in `withheld`."""
    from groom_kit import HEX_RUN, KEY_SHAPES
    out = dict(fields)
    hidden = []
    for k in keys:
        v = out.get(k)
        if v is None:
            continue
        text = v if isinstance(v, str) else json.dumps(v)
        if HEX_RUN.search(text) or any(p.search(text) for p in KEY_SHAPES):
            hidden.append(k)
            out[k] = None
    if hidden:
        out["withheld"] = sorted(hidden)
    return out


def append(path, rows, key):
    """Append each row whose key(row) the file does not hold yet. Never raises: why nothing was logged, or None."""
    try:
        from groom_kit import read_jsonl
        logged, malformed, _ = read_jsonl(path)
        if malformed:
            return "%s holds %d malformed line(s): its rows cannot be checked for doubles" % (path, malformed)
        done = {key(r) for r in logged}
        new = [r for r in rows if key(r) not in done]
        if new:
            from _fileops import locked_append_jsonl_many  # one lock, one write
            locked_append_jsonl_many(path, new)
        return None
    except Exception as exc:  # noqa: BLE001 - fail-open: the log never changes what its caller reports
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])
