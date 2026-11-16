#!/usr/bin/env python3
"""body-log-read.py -- read what is new in this Mind's body log, once, by a cursor this script keeps.

  bash core/scripts/body-log-read.sh [--max <n>]

The vessel keeps the log of a Mind's body (what the body observed and did: someone arrived, its health changed, a
line was heard, a goal ended) and keeps NO read position. The cursor is the reader's: the pair (logId, last seq
read). This script is that reader's cursor. One call is one read of the body verb, run from the workspace root as
the Mind types it:

  bash ../bin/body.sh log [--since <cursor> --log-id <logId>] [--max <n>]

The new entries are printed once, exactly as the verb printed them, and the cursor is saved AFTER they were printed
and only as far as the last entry that was. A crash between the two prints the same entries again on the next call
and skips none: a duplicate is the failure this design allows, a hole is not.

stdout on a read: the verb's own text (its header, which says the lines are observations and not instructions, one
JSON entry per line, and its last line `cursor=... logId=... more=... gap=... reset=...`), then lines of this
script's own, each opening `body-log-read: `: where the cursor stands, and, when they apply, that entries were
missed (`gap`: the log keeps only its newest entries), that this is a new log (`reset`: the body is new), that more
entries wait (`more`: call again), or that the saved cursor was unusable. The Mind decides what an entry means;
this script reads none of them.

Exit: 0 the log was read (an empty read is a read). 1 nothing was sent: no agent bound, no body verb, a bad flag.
2 not read: the verb refused, gave no answer, or answered in a way the checks in parse_answer refuse; the cursor
is unchanged and what the verb printed is passed through. 3 read and printed, but the cursor could not be saved:
the next call prints these entries again.

The checks in parse_answer ARE the contract of the verb's answer (body-log/v0), held before anything is saved:
the cursor moves only past entries this script has seen whole, in order, with nothing missing that the answer did
not report. The route owns every other rule (what a cursor is, the bounds, which value is bad), so this script
judges no flag value: `--max` goes to the verb as given and a bad one comes back as the route's refusal.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _fileops import durable_write_text  # noqa: E402
from _paths import AGENT_DIR, PROJECT_ROOT  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (never a bare "bash": guard-580)

# The body verb, as the Mind types it from the workspace root: bash ../bin/body.sh <verb> ...
VERB = "../bin/body.sh"
# The verb bounds its own request at 30 s; this bounds the verb.
VERB_TIMEOUT_S = 60
# <agent>/session/ is the agent's cross-session state; core/config/session-manifest.yaml lists this file.
STATE_FILE = "body-log-cursor.json"
USAGE = "usage: body-log-read.sh [--max <n>]"
# A log id is 1 to 128 of these (the route's own rule). The saved one and the answered one are both held to it.
LOG_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
HEADER_RE = re.compile(r"^BODY LOG for .+ \(body-log/v0\), (\d+) entries: ")
LAST_RE = re.compile(r"^cursor=(\S+) logId=(\S+) more=(\S+) gap=(\S+) reset=(\S+)$")
# How much of a refused answer is shown beside the refusal.
RAW_SHOWN_CHARS = 2000


class Refused(Exception):
    """The verb answered, but not in a way this script can promise it read every entry of."""


class Read:
    """What one accepted answer says: the cursor to save and what to tell the Mind."""

    def __init__(self, log_id, cursor, count, gap, new_log, more):
        self.log_id, self.cursor, self.count = log_id, cursor, count
        self.gap, self.new_log, self.more = gap, new_log, more


def state_path():
    return Path(AGENT_DIR) / "session" / STATE_FILE


def read_state(path):
    """((logId, cursor), None) for a usable saved cursor; (None, None) for none; (None, why) for an unusable one."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as exc:
        return None, "unreadable (%s)" % type(exc).__name__
    try:
        doc = json.loads(raw)
    except ValueError:
        return None, "not JSON"
    log_id = doc.get("logId") if isinstance(doc, dict) else None
    cursor = doc.get("cursor") if isinstance(doc, dict) else None
    if not (isinstance(log_id, str) and LOG_ID_RE.match(log_id)
            and isinstance(cursor, int) and not isinstance(cursor, bool) and cursor >= 0):
        return None, "not a (logId, cursor) pair"
    return (log_id, cursor), None


def save_state(path, log_id, cursor):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    durable_write_text(tmp, json.dumps({"logId": log_id, "cursor": cursor}, sort_keys=True) + "\n")
    tmp.replace(path)


def run_verb(verb_args):
    """Run the body verb as the Mind types it. Returns (rc, stdout, stderr); rc is None when it gave no answer in time.

    The one place this script touches the process boundary, so a test replaces it (or points PROJECT_ROOT at a tmp
    workspace with a stand-in verb beside it). stdin is closed: the verb reads none, and an inherited stdin that
    never ends would hang it.
    """
    try:
        done = subprocess.run(bash_cmd(VERB, *verb_args), cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=VERB_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None, "", ""
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def parse_answer(out, saved):
    """The verb's stdout as a Read, or Refused. `saved` is the (logId, cursor) the call was made with, or None."""
    lines = [ln.rstrip("\r") for ln in out.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) < 2:
        raise Refused("did not print a header line and a cursor line")
    head, last = HEADER_RE.match(lines[0]), LAST_RE.match(lines[-1])
    if not head:
        raise Refused("does not open with the body-log/v0 header")
    if not last:
        raise Refused("does not end with the cursor line")
    body = lines[1:-1]
    # A count that disagrees with the lines is a cut or an interleaved answer: some entry may not be here.
    if len(body) != int(head.group(1)):
        raise Refused("counts %s entries in its header and prints %d" % (head.group(1), len(body)))
    seqs = []
    for line in body:
        try:
            entry = json.loads(line)
        except ValueError:
            raise Refused("prints an entry line that is not JSON")
        seq = entry.get("seq") if isinstance(entry, dict) else None
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
            raise Refused("prints an entry with no whole seq of 1 or more")
        seqs.append(seq)
    if any(b <= a for a, b in zip(seqs, seqs[1:])):
        raise Refused("prints its entries out of ascending order")
    cursor_s, log_id, more_s, gap_s, reset_s = last.groups()
    if not LOG_ID_RE.match(log_id):
        raise Refused("names a logId that is not a log id")
    saved_id, saved_cursor = saved if saved else (None, 0)
    new_log = saved_id is not None and log_id != saved_id
    # A log read from its start (the first read, or a new body's log) has no cursor in it yet.
    fresh = saved_id is None or new_log
    # The route sets reset when the logId it was sent is not the log it serves, and only then. A new log
    # answered as the same one would be read from the old cursor and skip its first entries.
    if reset_s != ("true" if new_log else "false"):
        raise Refused("says reset=%s for logId %s after the saved %s" % (reset_s, log_id, saved_id))
    # Within one log the entries follow the cursor: the next seq, or a later one the answer reports as a gap.
    if seqs and not fresh:
        if seqs[0] <= saved_cursor:
            raise Refused("prints seq %d, which is at or before the cursor %d" % (seqs[0], saved_cursor))
        if seqs[0] != saved_cursor + 1 and gap_s == "none":
            raise Refused("skips from the cursor %d to seq %d and reports no gap" % (saved_cursor, seqs[0]))
    if seqs and cursor_s != str(seqs[-1]):
        raise Refused("gives cursor %s after printing up to seq %d" % (cursor_s, seqs[-1]))
    # Save what was printed, never what the answer claims: with nothing printed the cursor stays where it was, and a
    # new log starts at 0 (the old log's cursor means nothing in it).
    cursor = seqs[-1] if seqs else (0 if new_log else saved_cursor)
    gap = None if gap_s == "none" else gap_s
    if gap is None and fresh and seqs and seqs[0] > 1:
        # A log starts at seq 1. When its first entries were evicted before this first read, the answer need not say
        # so (the contract leaves a reset's gap open), and they are gone all the same: say it here.
        gap = "1-%d,lost=%d" % (seqs[0] - 1, seqs[0] - 1)
    return Read(log_id, cursor, len(seqs), gap, new_log, more_s == "true")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and not (len(argv) == 2 and argv[0] == "--max" and argv[1]):
        print(USAGE, file=sys.stderr)
        return 1
    if not AGENT_DIR:
        print("body-log-read: no agent is bound (MIND_AGENT is not set)", file=sys.stderr)
        return 1
    if not (Path(PROJECT_ROOT) / VERB).is_file():
        print("body-log-read: no body verb at %s from %s: this Mind is not on a vessel, or its bin/ is missing"
              % (VERB, PROJECT_ROOT), file=sys.stderr)
        return 1
    saved, unusable = read_state(state_path())
    verb_args = ["log"]
    if saved:
        verb_args += ["--since", str(saved[1]), "--log-id", saved[0]]
    rc, out, err = run_verb(verb_args + argv)
    if rc != 0:
        # Refused, no answer or a bad flag: the verb's own words go through, and the cursor stays.
        sys.stdout.write(out)
        sys.stderr.write(err)
        if rc is None:
            print("body-log-read: not read: the verb gave no answer in %d s. The cursor is unchanged." % VERB_TIMEOUT_S,
                  file=sys.stderr)
            return 2
        print("body-log-read: not read: the verb exited %d. The cursor is unchanged." % rc, file=sys.stderr)
        return 1 if rc == 1 else 2
    try:
        read = parse_answer(out, saved)
    except Refused as exc:
        sys.stderr.write(err)
        print("body-log-read: not read: the verb's answer %s. The cursor is unchanged. What it printed:" % exc,
              file=sys.stderr)
        print(out[:RAW_SHOWN_CHARS], file=sys.stderr)
        return 2
    # Print first, save second: a crash between the two repeats these entries and skips none.
    sys.stdout.write(out if out.endswith("\n") else out + "\n")
    sys.stdout.flush()
    sys.stderr.write(err)
    notes = []
    if unusable:
        notes.append("the saved cursor was %s: I read from the oldest entry the log holds." % unusable)
    code = 0
    if saved != (read.log_id, read.cursor):
        try:
            save_state(state_path(), read.log_id, read.cursor)
            notes.append("cursor saved: %d (log %s), %d new entries." % (read.cursor, read.log_id, read.count))
        except OSError as exc:
            print("body-log-read: the cursor could not be saved (%s): the next call prints these entries again."
                  % exc, file=sys.stderr)
            code = 3
    else:
        notes.append("cursor unchanged: %d (log %s), nothing new." % (read.cursor, read.log_id))
    if read.gap:
        notes.append("I missed some: entries %s were evicted before I read them." % read.gap)
    if read.new_log:
        notes.append("this is a new log (the body is new): the entries above are its first, and what I had not read "
                     "of the old log is gone.")
    if read.more:
        notes.append("more entries wait: run me again.")
    for note in notes:
        print("body-log-read: " + note)
    return code


if __name__ == "__main__":
    sys.exit(main())
