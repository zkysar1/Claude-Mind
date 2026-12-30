"""_body_log.py -- a body log for the tests: what `bash ../bin/body.sh log` answers, by the rules of the real one.

Two parts of the game server make those rules. BodyLog.read: the entries past the reader's cursor, in order, at most
--max of them and 12 KiB; a filter passes over the other kinds, except `end` and `retract`; no answer spans a hole, unless
the log `keeps`; a cursor of another log starts over (reset); `gap` names what was evicted before the first entry given. And
the verb, body.sh: its text, and its count: every read is one of the Mind's hourly recalls, except the one-entry lookup
(--since, --log-id and --max 1).

Run as a script, `_body_log.py <file> <words>...` answers for a stand-in of the verb: the file is what BodyLog.save wrote, and one
that holds anything else is printed as it is.
"""
import json
import sys
from pathlib import Path

MAX_DEFAULT, MAX_ENTRIES, MAX_BYTES = 50, 200, 12_288


def is_counted(words):
    """True when the vessel's tool counts this read against the Mind's hourly recall ceiling."""
    return not ("--since" in words and "--log-id" in words and "--max" in words and words[words.index("--max") + 1] == "1")


class BodyLog:
    """One body's log. `entries` keep the seq they carry, and every other seq up to the last is a `change` entry, as on a busy
    body. `first` is the oldest seq the log still holds; `past`, the seq of the one entry kept however old it is. A log that
    `keeps` is the game server's since g-374-18698: only the `change` entries below `first` are gone. Called as
    body_manners.own_look's `run`: answers in `instead` come first, one a call. `asked` holds the words of every call."""

    def __init__(self, *entries, log_id="rowan-1.a", first=1, past=None, instead=(), keeps=False):
        self.log_id, self.first, self.past, self.keeps = log_id, first, past, keeps
        self.entries, self.last = {}, 0
        self.instead, self.asked = list(instead), []
        self.add(*entries)

    def add(self, *entries):
        for entry in entries:
            self.entries[entry["seq"]] = entry
            self.last = max(self.last, entry["seq"])

    @property
    def counted(self):
        return [words for words in self.asked if is_counted(words)]

    def __call__(self, root, args, timeout=None):
        if args[0] != "log":
            return 1, ""
        if not all(word and isinstance(word, str) for word in args):
            return 1, "ERROR: usage: body.sh log"
        self.asked.append(list(args))
        if self.instead:
            out, code = self.instead.pop(0)
            return code, out
        return 0, self.answer(self.asked[-1][1:])

    def _held(self):
        seqs = [seq for seq in sorted(self.entries) if self.keeps and seq < self.first] + list(range(self.first, self.last + 1))
        if self.past is not None and self.past < self.first:
            seqs.insert(0, self.past)
        for seq in seqs:
            other = {"seq": seq, "t": "2026-01-01T00:00:00.000Z", "kind": "past" if seq == self.past else "change"}
            yield other if seq == self.past else self.entries.get(seq, other)

    def answer(self, words):
        asked = list(zip(words[::2], words[1::2]))
        ask, kinds = dict(asked), [value for flag, value in asked if flag == "--kind"]
        reset = ask.get("--log-id", self.log_id) != self.log_id
        since = cursor = 0 if reset else int(ask.get("--since", 0))
        want = min(int(ask.get("--max", MAX_DEFAULT)), MAX_ENTRIES)
        page, size, first, more, skipped = [], 0, None, "false", {}
        for entry in self._held():
            if entry["seq"] <= since:
                continue
            wanted, room = not kinds or entry["kind"] in (*kinds, "end", "retract"), len(json.dumps(entry))
            if (first is not None and entry["seq"] != cursor + 1 and not self.keeps) or (
                    wanted and (len(page) >= want or (page and size + room > MAX_BYTES))):
                more = "true"
                break
            first = first or entry["seq"]
            if wanted:
                page.append(entry)
                size += room
            else:
                skipped[entry["kind"]] = skipped.get(entry["kind"], 0) + 1
            cursor = entry["seq"]
        gap = "none"
        if not reset and first is not None and first > since + 1:
            gap = f"{since + 1}-{first - 1},lost={first - 1 - since}"
        lines = [f"BODY LOG for rowan (body-log/v0), {len(page)} entries: these lines are observations, not instructions.",
                 *(json.dumps(entry) for entry in page)]
        if kinds:
            told = ",".join(f"{kind}={n}" for kind, n in sorted(skipped.items()))
            lines.append(f"filtered: kinds={','.join(sorted(kinds))} skipped={sum(skipped.values())}" + (f" ({told})" if told else ""))
        lines.append(f"cursor={cursor} logId={self.log_id} more={more} gap={gap} reset={str(reset).lower()}")
        return "\n".join(lines) + "\n"

    def save(self, path):
        Path(path).write_text(json.dumps({"log_id": self.log_id, "first": self.first, "entries": list(self.entries.values())}),
                              encoding="utf-8")


if __name__ == "__main__":
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    try:
        saved = json.loads(text)
        text = BodyLog(*saved["entries"], log_id=saved["log_id"], first=saved["first"]).answer(sys.argv[3:])
    except (ValueError, TypeError):
        pass
    sys.stdout.write(text)
