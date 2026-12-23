#!/usr/bin/env python3
"""A short ranking summary on stderr, ahead of a list a Body's harness may cut ().

THE DEFECT, MEASURED. A Body's harness shows the first 2,000 characters of a Bash result past its
inline limit and saves the rest to a file (g-353-13571 quotes 30,000 and 2,000). A resident's selector
listing ran 32,833, 33,382 and 33,015 characters (13 candidates of about 2,500 each), and the preview
held 553 characters of warning lines, then candidate 1, and nothing of ranks 2 to 13 (g-374-822 units 11
and 16): the resident claimed candidate 1, and two counters read the preview as the whole list.

THE FIX. The stage whose stdout the Body reads writes the order of its list to STDERR first:

    [<stage>] N candidates; ranked list follows on stdout
    <rank> <goal_id> <score> <source>        (one line per candidate)

stdout is not touched, so every parser of it reads the same bytes. <rank> is the place in the order the
list is printed and never a re-sort: index 0 is the scorer's chosen pick and can score below index 1
(guard-5135). The summary stays within MAX_ROWS candidates and MAX_CHARS characters, so it fits behind the
warning lines in a 2,000-character preview; a longer list ends on one line that says how many candidates
only the list below holds.

Two stages call it, each for the list it writes to stdout: goal-selector.py for a full ranking, and
pace_forecast.py's walk for the ranking it passes on, in the order it passes it (the stage the Body reads
is the walk in the reducer's pipe, and the selector when it runs alone). It is advisory: nothing here
raises, and a failure costs one stderr line, never the ranking.
"""
from __future__ import annotations

import sys

MAX_ROWS = 30
MAX_CHARS = 1_000
_FIELD_CHARS = 40  # one oddly long id or source cannot take the budget of the rows after it


def _field(value) -> str:
    """One token: '-' for a missing value, any whitespace (a newline too) folded to one space, long text cut."""
    text = " ".join(str(value).split()) if value is not None else ""
    if not text:
        return "-"
    return text if len(text) <= _FIELD_CHARS else text[:_FIELD_CHARS - 3] + "..."


def _score(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "-"
    return f"{value:.2f}"


def _row_line(rank: int, row) -> str:
    row = row if isinstance(row, dict) else {}
    return f"{rank} {_field(row.get('goal_id'))} {_score(row.get('score'))} {_field(row.get('source'))}"


def _trailer(omitted: int) -> str:
    return f"... {omitted} more candidates, listed on stdout only"


def format_ranking_summary(stage: str, rows: list) -> str:
    """The summary text for `rows`, in the order given: a header line, then one line per candidate."""
    head = f"[{stage}] {len(rows)} candidates; ranked list follows on stdout"
    lines = [head]
    used = len(head) + 1
    reserve = len(_trailer(len(rows))) + 1  # room for the trailer, whatever count it ends up naming
    for rank, row in enumerate(rows[:MAX_ROWS], 1):
        line = _row_line(rank, row)
        if used + len(line) + 1 + (0 if rank == len(rows) else reserve) > MAX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    shown = len(lines) - 1
    if shown < len(rows):
        lines.append(_trailer(len(rows) - shown))
    return "\n".join(lines) + "\n"


def emit_ranking_summary(stage: str, rows, stream=None) -> bool:
    """Write the summary of a ranked LIST to stderr (or `stream`) and flush it; True when it was written.

    Anything that is not a list (the selector's all-blocked object) gets none. It never raises: a failure
    is said in one line on the same stream and costs the ranking nothing. A process started with no
    stderr gets nothing at all, because print(file=None) would write to STDOUT.
    """
    out = sys.stderr if stream is None else stream
    if out is None or not isinstance(rows, list):
        return False
    try:
        out.write(format_ranking_summary(stage, rows))
        out.flush()
        return True
    except Exception as exc:  # noqa: BLE001 -- an advisory line must never cost the ranking
        try:
            out.write(f"[{stage}] WARNING: no ranking summary ({type(exc).__name__}: {exc})\n")
            out.flush()
        except Exception:  # noqa: BLE001 -- the stream itself is gone: nothing is left to say it on
            pass
        return False


def recurring_counts(text: str) -> tuple[int, int]:
    """'R/M' as (R, M): R of the M goals in a whole ranking are recurring. `walk --top` states it on
    stderr; the scripts that judge the whole ranking take it when they are handed only its first rows."""
    r, _, m = text.partition("/")
    r, m = int(r), int(m)
    if not 0 <= r <= m:
        raise ValueError(text)
    return r, m
