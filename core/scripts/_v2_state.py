#!/usr/bin/env python3
"""v2's state: what the Mind senses, what it remembers and how it acts. Plain code; no model is asked here.

What today's Mind reads back later stays in the framework's own stores and is written by the framework's own scripts,
so a character can change between the two and loses nothing: its lessons, what somebody told it, its goals, its journal.
Only what no store holds goes into one file of v2's own (FILE below, in the agent's session folder): the words said and
heard, the goals the body was sent on, what the Mind said it would do, whom it knows, how it was at the last question.
One JSON line per change, and nothing is changed in place, so a run that was cut off in the middle of a line loses that
line at most. The state in memory is these lines applied one after the other (_apply): at the start from the file, later
as they are written.

What the parts hand to each other: _v2_shapes.py. The body's commands and their answers: the body's own script.
"""
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from _fileops import durable_write_text
from _paths import AGENTS_PARENT_DIR, SESSION_DIRNAME, _resolve_agent_name
from _runtime_bash import bash_cmd
from _v2_shapes import GOAL, LESSON, NOTHING_UNDER_WAY, WORD
from body_manners import BODY_VERB, environment  # the one place where the framework says how a Mind calls its body, and in which world that is

FILE = "v2-state.jsonl"
HOUR = 3600.0
# The body's own limits on talk: lines of one speaker in ten minutes, how many of them one hearer takes, and the length of
# a line, in characters and in the bytes that a bubble shows.
TALK_S, TALK_LINES, HEARD_ENOUGH, LINE_CHARS, LINE_BYTES = 600.0, 6, 3, 200, 246
# A push can be lost, and who came and left is never pushed: both stand in the log. It is read so often, and before a question
# when the last look is older than the second number: in a busy place somebody comes or goes every second or two.
LOG_EVERY_S, LOG_FRESH_S = 60.0, 2.0
AWAY_S = 60.0           # a distance is from the moment of its frame, and people walk: older than this it isn't told
IN_RANGE = 27           # the server's own measure of near: so far a spoken line carries, and whoever comes nearer has arrived
NEWS_S = 600.0          # what the log or a frame shows later than this is known, and no news any more
READ_CHARS = 2000       # so much of a text that my body got to stands on the page
# With nothing under way the Mind is asked so long after the last thing that happened, and then so long after each time that it did nothing.
IDLE_S = (120, 300, 600, 1200, 1800)
IDLE = ("clock", "idle")
# How I am: the slices that say it, and what to call their values. The three STATES are what a body can prove of itself.
MYSELF = {"emotionalPerception": {"dominantEmotion": "strongest feeling", "loneliness": "loneliness", "anxiety": "anxiety",
                                  "excitement": "excitement", "contentment": "contentment", "confusion": "confusion"},
          "bodyPerception": {"healthStatus": "health", "staminaStatus": "stamina", "heldTool": "in your hand", "isSitting": "sitting"}}
STATES = ("healthStatus", "heldTool", "isSitting")
PERSONS = ("character", "player")       # what the list of units calls somebody; every other kind is a thing
FELT = 0.15             # a feeling that moved by less is no news
OVERHEARD = "(overheard nearby)"
# Somebody waits for what is said and nobody for the bookkeeping, so the acts of one answer run in this order. "there" is a
# line for the arrival: it needs the walk of the same answer.
ORDER = ("help", "say", "end", "go", "there", "later", "look", "keep")
STOP = frozenset("about and are but for from had has have her him his how not she that the their them then there they "
                 "this was were what when where which who will with you your".split())


def _event(kind, at, text=None, who=None, thing=None, urgent=False, word=None):
    return {"kind": kind, "at": at, "who": who, "thing": thing, "text": text, "urgent": urgent, "word": word}


def _only(record, shape):
    return {k: record[k] for k in shape}


def _flat(text):
    return " ".join(str(text).split())


def _undashed(text):
    """My words as an argument for the body's script: one that begins with a dash would be taken for a flag, and nothing be sent."""
    return " " * text.startswith("-") + text


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "somebody"


def _tokens(text):
    return {t for t in re.findall(r"\w{3,}", str(text).lower()) if t not in STOP}


def _mine(word):
    return word["who"] == "I" and not word["player"]


def _rows(text):
    """The JSON objects of a text that has one in a line. A torn line, a header and a note are no such line."""
    for line in str(text).split("\n"):   # never splitlines(): a line may hold other line ends inside its words
        if line.startswith("{"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _document(data):
    """What a script gave, as JSON; some print a remark before it."""
    if not isinstance(data, str):
        return data
    start = min((i for i in (data.find(s) for s in ("{", "[\n", "[{", "[]")) if i >= 0), default=0)
    return json.JSONDecoder().raw_decode(data[start:])[0]


def _when(stamp):
    if isinstance(stamp, (int, float)):
        return stamp / 1000                    # the engine's milliseconds
    try:
        at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()


def _why(out):
    """The reason in a refusal, in its own plain words."""
    for row in _rows(out):
        if row.get("detail"):
            return _flat(row["detail"])[:300]
    for line in str(out).split("\n"):
        if line.startswith("refused: "):
            return line[9:].split(" - ", 1)[-1][:300]
        if line.startswith("ERROR: "):
            return line[7:].split(". Write ", 1)[0][:300]
    return _flat(out)[-300:] or "it gave no answer"


def help_lines(text, spoken):
    """The help lines of the safety text, word for word, cut between sentences into lines that a bubble holds. The text has
    each language in an item of its own: the one that was spoken comes first."""
    items = re.findall(r"^- (.+)$", text.partition("word for word:")[2], re.M)
    wide = lambda t: sum(ord(c) > 0x2E7F for c in t) * 3 > len(t)
    items.sort(key=lambda t: wide(t) != wide(spoken))
    lines = []
    for item in items:
        line = ""
        for part in re.findall(r".+?(?:[.?!](?= |$)|[。！？]|$) *", item):
            if line and (len(line + part) > LINE_CHARS or len((line + part).encode("utf-8")) > LINE_BYTES):
                lines.append(line.strip())
                line = ""
            line += part
        lines.append(line.strip())
    return lines


class State:
    def __init__(self, home, call, now, forget=lambda gone: None):
        self.home, self.call, self.now, self.forget = Path(home), call, now, forget
        self.file = self.home / AGENTS_PARENT_DIR / _resolve_agent_name() / SESSION_DIRNAME / FILE
        self.run, self.answer_at, self.unread = None, 0.0, set()    # the run's start, the last answer
        self.shown_as, self.around, self.awake = None, set(), []    # the name under which others see me; who is in this place; who of them hears a line
        self.words, self.goals, self.people, self.things, self.laters, self.units = {}, {}, {}, {}, {}, {}
        self.seen = {}                  # the things that my body has seen here: {name: how far, was it there, when I asked}
        self.named = {}                 # {the key that stood for somebody until I heard their name: that name}
        self.how, self.was = {}, {}     # how I am, and how I was at the last question
        self.kept, self.told, self.found, self.missed = [], [], [], []
        self.taken_back = []        # who asked that their words be forgotten, and when: it is done when all that came is read
        self.taken, self.marks, self.log = {}, [], None      # {what was met: was it told, for IDLE: [from when I wait, how often I was asked since]}; the log's place
        self.log_at, self.looked, self.units_at = 0.0, 0.0, 0.0     # when I asked for the log, up to when I know who is in view, from when the units are
        self.takes_lines = True     # does the body's script take a line along? Known after the first refusal

    # --- v2's own file -------------------------------------------------------------------------

    def _put(self, kind, **record):
        record = {**record, "k": kind}
        self._apply(record)
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file, "a+b") as f:
                torn = f.tell() and (f.seek(-1, 2), f.read(1))[1] != b"\n"
                f.write((b"\n" if torn else b"") + json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
        except OSError:
            self.unread.add("my own record")   # the run goes on from memory, and the page says so

    def _apply(self, r):
        kind = r["k"]
        if kind in ("word", "goal", "later"):
            {"word": self.words, "goal": self.goals, "later": self.laters}[kind][r["id"]] = r
        elif kind in ("person", "thing"):
            known = self.people if kind == "person" else self.things
            known[r["name"]] = {**known.get(r["name"], {}), **r}
        elif kind == "named":                  # whoever had only a key has a name now, wherever they stand
            was, name = r["was"], r["name"]
            self.named[was] = name
            self.people[name] = {**self.people.get(name, {}), **self.people.pop(was), "name": name}
            for row in (*self.words.values(), *self.goals.values(), *self.laters.values()):
                row.update({k: name for k in ("who", "to", "when_near") if row.get(k) == was})
            self.around, self.awake = {self.named.get(n, n) for n in self.around}, [self.named.get(n, n) for n in self.awake]
        elif kind == "later-over":
            self.laters.pop(r["id"], None)
        elif kind == "seen":
            self.seen = r["things"]
        elif kind == "took":
            self.taken.update({(a, b): told for a, b, told in r["marks"]})
            self.log = r["log"]
        elif kind == "page":
            self.was, self.how, self.awake = r["me"], dict(r["me"]), r.get("awake", [])
        elif kind == "run":
            self.run = r["at"]
        elif kind == "closed":
            self.run = None
        if "here" in r:                        # who is in view, and nobody else is
            for p in self.people.values():
                p["in_view"] = False
            for name, seen in r["here"].items():
                self.people[name].update(seen)

    def _here(self):
        return {name: {k: p[k] for k in ("in_view", "away", "away_at", "seen_at", "faces_me") if k in p} for name, p in self.people.items() if p.get("in_view")}

    def drop_taken_back(self):
        """Somebody asked that their words be forgotten: the one time that lines are taken out of the file. What they say later stays.
        ROUND's files lose them first, and the log's place is written down last: a call that breaks off leaves all of it to the next one.
        I may learn of it whenever I read the log, so ROUND asks for this, too, before it goes on and before a call ends."""
        gone = {i: w["at"] for i, w in self.words.items() if self._taken_back(w)}
        if gone:
            self.forget(gone)
            fresh = self.file.with_suffix(".tmp")
            durable_write_text(fresh, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in _rows(self.file.read_text("utf-8")) if r.get("id") not in gone))
            fresh.replace(self.file)
            self.words = {i: w for i, w in self.words.items() if i not in gone}
        self.taken_back = []

    def _taken_back(self, word):
        return any(ref in word["refs"] and word["at"] <= at for ref, at in self.taken_back)

    # --- opening and closing -------------------------------------------------------------------

    def _script(self, name, *args, stdin=None):
        return self.call(bash_cmd("core/scripts/" + name, *args), stdin)

    def _body(self, *args, stdin=None):
        return self.call(bash_cmd(BODY_VERB, *args), stdin)

    def _read(self, name, step):
        """One store, read by step(). One that can't be read is named on every page until it can."""
        try:
            step()
            self.unread.discard(name)
        except Exception:
            self.unread.add(name)

    def _asked_for(self, answer):
        rc, out = answer
        if rc:
            raise ValueError(_why(out))
        return out

    def open(self):
        self._read("my own record", self._read_file)
        self._read("who and what is here", self._read_units)
        self._read("my notes", self._read_kept)
        self._read("what people told me", self._read_told)
        self._read("my list of goals", self._read_queue)
        self._read("my body's log", self._read_log)      # last, for the first question comes right after it

    def _read_file(self):
        if self.file.exists():
            for r in _rows(self.file.read_text("utf-8", errors="replace")):
                try:
                    self._apply(r)
                except (KeyError, TypeError, ValueError):
                    continue                   # a line of another version is no reason to know nothing

    def _read_units(self):
        self.units_at = self.now()
        out = self._asked_for(self._body("units"))
        rows = [[c.strip() for c in line.split(" | ")] for line in out.split("\n") if line.count(" | ") == 3]
        # Nothing can be done about a unit without a key, and the row that says "this is you" is me.
        self.units = {key: (kind, name, ref) for key, kind, name, ref in rows if ref != "(none)" and not name.endswith("(this is you)")}
        self.shown_as = next((name.removesuffix("(this is you)").strip() for _, _, name, _ in rows if name.endswith("(this is you)")), None) or None
        self.around = {self._person(name, ref, kind == "player") for kind, name, ref in self.units.values() if kind in PERSONS}

    def _read_log(self):
        """The log holds every entry that was pushed and those that never are: who came and left, and what was overheard."""
        self.log_at = began = self.now()
        for _ in range(3):
            since = ("--since", str(self.log[1]), "--log-id", self.log[0]) if self.log else ()
            out = self._asked_for(self._body("log", *since, "--max", "200", "--not-kind", "change", "--not-kind", "rung"))
            self.missed += self._log(out)
            if "more=true" not in out:
                self.looked = began            # so far it says who is in view
                break

    def _look_round(self):
        """Who is in range right now, and which things my body has seen. One that can't tell is an older one, and then only the next full frame says it."""
        page, things = "0", {}
        first = {name: ref for _, name, ref in reversed(self.units.values())}      # of two things with one name a walk goes to this one
        while page != "end":
            rc, out = self._body("places", "--cursor", page)
            if rc:
                return
            page = re.search(r"^RECEIPT places .*\bnext=(\S+)", out, re.M)[1]
            for r in _rows(out):
                away, now = r.get("distance"), self.now()      # no distance: the body doesn't know yet where it stands itself
                if r["type"] in PERSONS:
                    self._person(r["name"], r["ref"], r["type"] == "player", in_view=r["inSight"] and (away is None or away <= IN_RANGE), seen_at=now,
                                 away=away if r["type"] == "character" else None, away_at=now)
                elif first.get(r["name"], r["ref"]) == r["ref"]:
                    things[r["name"]] = {"away": away, "been": r["visited"], "looked": now}
        self._put("seen", things=things)

    def _read_kept(self):
        """What the Mind learnt: v2's lines and those of today's Mind stand in one store under these two tags. What it learnt in another
        world is left out here, and a look into my notes finds it."""
        kept, here = {}, environment(self.home)
        for tag in ("kept-line", "autonomous-research"):
            for r in _document(self._asked_for(self._script("reasoning-bank-read.sh", "--tag", tag))):
                if r.get("status", "active") == "active" and (not here or r.get("environment") in (None, here)):
                    kept[r["id"]] = {"id": r["id"], "text": r.get("content") or r["title"], "at": _when(r.get("created")) or 0.0}
        self.kept = list(kept.values())

    def _read_told(self):
        rows = _document(self._asked_for(self._script("experience-read.sh", "--type", "user_interaction")))
        self.told = [t for t in (self._told(r["summary"], _when(r.get("created"))) for r in rows) if t]

    def _told(self, summary, at):
        """(who said it, what stands on a page). A whisper is marked, for what was whispered isn't to be told on."""
        told = re.match(r"(.+?) (told|whispered to) me: (.+)", summary)
        return told and (told[1], {"text": ("in a whisper: " if told[2] != "told" else "") + told[3], "at": at, "from": "my experiences"})

    def _read_queue(self):
        """The Mind's list of goals: what it or its member wants, not the loop's own chores (they come back or name a skill)."""
        for source in ("world", "agent"):
            for a in _document(self._asked_for(self._script("aspirations-read.sh", "--source", source, "--active"))):
                for g in a.get("goals") or ():
                    if g.get("status") in ("pending", "in-progress") and not g.get("recurring") and not g.get("skill"):
                        began = _when(g.get("created_at") or g.get("created")) or self.now()
                        self.goals[g["id"]] = self._new_goal(g["id"], g["title"], "", False, "told", None, began, 0, source=source)

    def _new_goal(self, ident, goal, to, thing, until, state, began, minutes, line=None, source=None):
        return {"id": ident, "goal": _flat(goal), "to": to, "thing": thing, "until": until, "state": state, "began": began, "minutes": minutes,
                "open": True, "reports": [], "ended": None, "over": None, "told": [], "line": line, "source": source}

    def close(self, how):
        """What stands in the stores when a run ends: the journal gets what was wanted, how it went and what is still open.
        Words are not repeated there, because others read a journal and some words were whispered."""
        if self.run is None:
            return
        self._settle()
        words = [w for w in self.words.values() if w["at"] >= self.run]
        met = sorted({w["to"] if _mine(w) else w["who"] for w in words} - {"all"})
        lines = ["The run ended: %s." % how, "I spoke with: %s. I said %d lines." % (", ".join(met) or "nobody", sum(map(_mine, words)))]
        for g in self.goals.values():
            if g["began"] >= self.run and not g["source"]:
                went = "; ".join(r["how"] for r in g["reports"]) or "nothing came back"
                lines.append("Goal: %s (%s): %s" % (g["goal"], went, "still open" if g["open"] else g["ended"]))
        lines += ["I said I would: " + l["what"] for l in self.laters.values()]
        self._read("my journal", lambda: self._asked_for(
            self._script("journal-append.sh", "--block", "What I did", "--body-file", "-", stdin="\n".join(lines) + "\n")))
        self._put("closed", at=self.now(), how=how)

    # --- the senses ----------------------------------------------------------------------------

    def take(self, raw):
        self._settle()
        company = lambda: any(p.get("in_view") for p in self.people.values())
        events, alone = [], not company()
        readers = {"observation": self._frame, "urgent": self._urgent, "log": self._log, "start": self._start, "turn": lambda _: self._wait(self.now()) or []}
        for item in raw:
            if item["from"] in readers:        # a clock has none: what ran out is looked for every time
                events += self._sense(readers[item["from"]], item["data"])
        asked = events or (self.next_time() or self.now() + 1) <= self.now()     # then a page is made, and it has to say who is here
        if self.now() - self.log_at >= (LOG_FRESH_S if asked else LOG_EVERY_S):
            self._read("my body's log", self._read_log)
        events, self.missed = self._clock(events + self.missed, alone and company()), []
        self.drop_taken_back()
        return sorted((e for e in events if not e["word"] or e["word"] in self.words), key=lambda e: e["at"])

    def _sense(self, reader, *data):
        """What one thing that was met comes to. One that can't be read keeps none of the others back: the next page names it."""
        try:
            return reader(*data)
        except Exception:
            self.unread.add("what I just saw")
            return []

    def _settle(self):
        """What was met is written down only when ROUND comes back, for then it has the events: a program that is killed in
        between meets them once more, and nothing is lost."""
        self.drop_taken_back()
        if self.marks:
            self._put("took", marks=self.marks, log=self.log, here=self._here())
            self.marks = []

    def _once(self, a, b, through):
        """(is it new, is it to be told). The log may show a thing before its push comes: then it is known and not yet told."""
        was = self.taken.get((a, b))
        if was is None or (through and not was):
            self.taken[(a, b)] = through
            self.marks.append([a, b, through])
        return was is None, through and not was

    def _start(self, _):
        if self.run is not None:
            self.close("it was cut off")       # the run before this one never got to its end
        self._put("run", at=self.now())
        return [_event("start", self.now())]

    def _urgent(self, data):
        doc = _document(data)["observation"]
        if doc.get("urgentEventsDropped"):
            self.log_at = 0.0                  # some were shed on the way: the log still has them
        return [x for e in doc.get("urgentEvents") or () for entry in [e.get("entry") or {"seq": e["seq"]}] + (e.get("laterEntries") or [])
                for x in self._sense(self._entry, entry, e["logId"], True, e.get("urgentKind"))]

    def _log(self, data):
        """A page of the log, as the body's script prints it. An entry marked urgent was let through, and its push may be lost."""
        last = re.search(r"^cursor=(\d+) logId=(\S+)", data, re.M)
        if not last:
            raise ValueError("no page of the log")
        rows = list(_rows(data))
        # The log says who came and who left, but not who was there when it began, nor what fell out of it since I read it: whoever
        # was in view before its first entry here may be gone.
        unsure = not self.log or self.log[0] != last[2] or "gap=none" not in data
        if unsure:
            began = min((self._at(e.get("t")) for e in rows), default=self.now())
            for p in self.people.values():
                p["in_view"] = p.get("in_view", False) and p["seen_at"] >= began
        events = [x for e in rows for x in self._sense(self._entry, e, last[2], e.get("urgent") is True and self._news(e.get("t")))]
        self.log = [last[2], int(last[1])]
        if unsure:
            self._sense(self._look_round)
        return events

    def _at(self, stamp):
        """The server's time of something, and never later than now: its clock may run ahead, and my answer would seem older than the line."""
        return min(_when(stamp) or self.now(), self.now())

    def _news(self, stamp):
        return (_when(stamp) or self.now()) > self.now() - NEWS_S

    def _entry(self, e, log, through, urgent_kind=None):
        fresh, tell = self._once(log, e["seq"], through)
        if e.get("kind") == "retract":         # each time it is met: the line may come only now, with the log, when its push was lost
            self.taken_back.append((e.get("ref"), self._at(e.get("t"))))
        if not (fresh or tell):
            return []
        at, kind, player = self._at(e.get("t")), e.get("kind"), e.get("type") == "player"
        event = None
        if kind == "heard":
            return self._line(e.get("from"), [e.get("ref"), e.get("viaRef")], player, e.get("channel", "say"), e.get("text", ""), at,
                              e.get("toMe"), e.get("guess") is True, e.get("eventId"), "%s:%s" % (log, e["seq"]), through)
        if kind == "goal":
            return self._report(e, at, tell)
        if kind in ("arrive", "leave") and e.get("type") != "thing":
            who = self._person(e.get("who"), e.get("ref"), player, in_view=kind == "arrive", seen_at=at)
            event = _event("came" if kind == "arrive" else "went", at, None, who)
        elif kind == "danger":
            who = self._person(e.get("who"), e.get("ref"), player, seen_at=at)
            event = _event("danger", at, "%s danger, %s away" % (e.get("level"), e.get("distance")), who, urgent=True)
        elif kind in ("change", "uncovered-change"):       # the second is one that my body has no answer to, and it is named without the value
            event = self._change(e.get("unit"), e, at, log)
            tell = tell and event is not None              # what can't be said in words wakes nobody
        if event is None and tell:             # let through, and no name for it here: what my body tells of itself
            event = _event("feeling", at, "%s: %s" % (urgent_kind or kind, ", ".join(
                "%s %s" % pair for pair in e.items() if pair[0] not in ("seq", "t", "urgent", "kind"))), urgent=True)
        return [event] if tell and event else []

    def _line(self, name, refs, player, how, text, at, to_me, guess, event_id, else_id, through):
        ident = event_id or else_id
        fresh, tell = self._once("line", ident, through)
        if text.startswith(OVERHEARD):
            text, to_me = text[len(OVERHEARD):].strip(), False
        who = self._person(name, refs[0], player)      # not a word about the view: some lines carry farther than anybody sees
        if fresh:
            self._put("word", id=ident, who=who, player=player, to="me" if to_me else "all", how=how, text=text, at=at, to_me=to_me,
                      asks="?" in text or "？" in text, guess=guess, answers=None, refs=refs, real=bool(event_id))
            for g in list(self.goals.values()):   # words end only a goal that waits for them, and after I spoke
                if g["open"] and g["until"] == "they answer" and g["to"] == who and to_me and any(
                        _mine(w) and w["to"] in (who, "all") and g["began"] <= w["at"] <= at for w in self.words.values()):
                    self._end(g, "they answered")
        return [_event("heard", at, text, who, urgent=bool(to_me), word=ident)] if tell else []

    def _report(self, e, at, tell):
        """How a try of the body went. The same result of the same goal is told once."""
        how = ", ".join(filter(None, (e.get("outcome"), e.get("reason"))))
        title = _flat(e.get("title") or "").rstrip("…")      # the log cuts a long one
        goal = next((g for g in reversed(self.goals.values()) if e.get("origin") == "mind" and not g["source"]
                     and g["goal"].startswith(title) and g["began"] <= at + 60), None)
        if goal is None:
            return [_event("goal", at, "%s: %s" % (title or e.get("goal"), how), urgent=True)] if tell else []
        tell, done, events = tell and how not in goal["told"], e.get("outcome") == "done", []
        goal = {**goal, "told": goal["told"] + [how] * tell}
        if how not in [r["how"] for r in goal["reports"]]:
            goal["reports"] = goal["reports"] + [{"how": how, "at": at}]
        if tell:
            events.append(_event("goal", at, how, *((None, goal["to"]) if goal["thing"] else (goal["to"], None)), urgent=True))
        found = []
        if tell and done and goal["thing"]:    # at a person somebody waits, and here nobody does
            self._sense(self._look_round)
            found = self._sense(self._read_out, goal["to"], at)
        elif done and goal["to"] in self.people:
            self.people[goal["to"]]["away_at"] = 0.0      # how far they were was measured before the walk
        line = goal["line"] if done else None
        if goal["open"] and done and (goal["until"] == "there" or goal["until"] == "state" and e.get("verdict") == "evidence"):
            there = "you got there" + (" and read it" if found else ", and that is all that was checked")
            goal.update(open=False, over=at, ended=there if goal["until"] == "there" else goal["state"] + " holds")
        if line:
            goal["line"] = None
        if goal != self.goals[goal["id"]]:
            self._put("goal", **goal)
        if line:                               # it is there now: say what was kept for this moment
            why = self._said(line, at, None) if e.get("said") is True else self._speak(**line)
            if why:
                events.append(_event("change", at, "it wasn't said: " + why, thing="your line for the arrival"))
        return events + found

    def _read_out(self, name, at):
        """What stands in the thing that my body got to, as something found. Most things hold no text, and then there is nothing to tell."""
        key = next((key for key, (_, unit, _) in self.units.items() if unit == name), None)
        rc, out = self._body("read", key) if key else (1, "")
        read = None if rc else re.search(r"^RECEIPT read .*? bytes=(\d+).*?\n----- begin .*?\n(.*)\n----- end ", out, re.M | re.S)
        text = _flat(read[2]) if read else ""
        if len(text) > READ_CHARS:
            text = text[:READ_CHARS]
            text += "… (the first %d%% of it)" % max(1, 100 * len(text.encode("utf-8")) // int(read[1]))
        return [_event("seen", at, text, thing=name)] if text else []

    def _change(self, name, row, at, log=None):
        """The event of a change that can be said in words: somebody or something is new or gone, or a state that a thing was given is
        another one now. None for all the rest: the engine's own values, a mood as a number, a part that has no name here."""
        listed = lambda: next((kind for kind, unit, _ in self.units.values() if unit == name), None)
        whole, action, key = row.get("domain") == "unit", row.get("action"), row.get("key")
        if whole and action == "add" and self.units_at < at and not listed():
            self._read("who and what is here", self._read_units)      # the list is from before it came
        kind = listed()
        if not kind or not whole and (row.get("domain") != "attribute" or kind in PERSONS):
            return None
        value = row.get("value") if "value" in row or whole else self._value_before(row, log)
        if whole:
            text = "is new here" if action == "add" else "is gone"
        elif action == "add":
            text = "%s is %s now" % (key, value)
        else:                                  # the row has the value from before. Of two there is only one other
            now = {"true": "is false now", "false": "is true now"}.get(value) if action == "update" else "is gone"
            text = "%s %s" % (key, now or "changed") + (", it was %s" % value if value is not None else "")
        if kind in PERSONS:
            return _event("change", at, text, who=name)
        self._put("thing", name=name, note=text, at=at)
        return _event("change", at, text, thing=name)

    def _value_before(self, e, log):
        """The value of a change that is named without it, from the row of the same change in the log."""
        rc, out = self._body("log", "--since", str(max(0, e["seq"] - 60)), "--log-id", log, "--kind", "change", "--max", "60")
        same = [r for r in ([] if rc else _rows(out)) if (r.get("unit"), r.get("key")) == (e["unit"], e.get("key"))]
        return min(same, key=lambda r: abs(r["seq"] - e["seq"]), default={}).get("value")

    def _frame(self, data):
        """A frame that restates the world only brings the state up to date; of one that reports a change is told what can be said in words."""
        doc = _document(data)
        seen, at, change = doc.get("observation") or {}, self._at(doc.get("observedAt")), doc.get("kind") == "change"
        events = []
        for old in seen.get("earlierUnread") or ():
            events += self._slices({old["slice"]: old["value"]}, self._at(old.get("observedAt")), change)
        events += self._slices(seen, at, change)
        if doc.get("kind") == "farewell":
            events.append(_event("change", at, "it is closing", thing="this place", urgent=True))
        return events

    def _slices(self, seen, at, change):
        events, part = [], lambda name: seen.get(name) or {}
        if "characterSummaries" in part("unitPerception"):      # who is awake in this world, in view or not: of the characters a spoken line reaches these
            self.awake = [self._person(c.get("name"), c.get("ayoKey"), False) for c in part("unitPerception")["characterSummaries"]]
        for c in part("goalPerception").get("nearbyCharacterGoals") or ():      # whose goals it knows, near or far: no list of who is in view
            self._person(None, c.get("ayoKey"), False, away=c.get("distance"), away_at=at)
        for ref, b in (part("socialAwarenessPerception").get("tomBeliefs") or {}).items():
            who = self._person(None, ref, ref.startswith("Player_"))
            before, feels = self.people[who].get("feels"), b.get("perceivedDisposition")
            self._person(None, ref, None, feels=feels, faces_me=(b.get("perceivedNonVerbal") or {}).get("facingSelf"))
            if change and before and feels != before:
                events.append(_event("feeling", at, "%s to you, was %s" % (feels, before), who))
        for c in part("communicationPerception").get("heardChats") or ():
            sender, how = c.get("sender"), str(c.get("chatType") or "speak").lower()
            # A row names its speaker and no more, and a name can be borrowed. The line's own key says who it was.
            key = str(c.get("eventId")).rpartition(":")[0]
            ref = "Player_" + key if key.isdigit() else self.units.get(key, (None, None, None))[2]
            events += self._line(sender, [ref], key.isdigit(), {"speak": "say"}.get(how, how), c.get("text", ""), self._at(c.get("time")), True,
                                 c.get("guess") is True, c.get("eventId"), "%s:%s" % (sender, c.get("time")), True)
        for name, row in part("changesPerception").items():
            fresh, tell = self._once("change", "%s:%s" % (name, row.get("timeStamp")), change and self._news(row.get("timeStamp")))
            event = self._change(name, row, at) if fresh or tell else None
            events += [event] * bool(tell and event)
        if "discoveryPerception" in seen:      # all that is in range now, by the keys of persons and things: whoever isn't in it isn't in view
            self._in_range(part("discoveryPerception"), at)
        for name, values in MYSELF.items():
            self.how.update({k: v for k, v in part(name).items() if k in values})
        return events

    def _in_range(self, near, at):
        if near.keys() - {p["ref"] for p in self.people.values()} - {ref for _, _, ref in self.units.values()}:
            self._read("who and what is here", self._read_units)      # somebody or something new
        named = {ref: (kind, name) for kind, name, ref in self.units.values()}
        for p in self.people.values():
            self._person(p["name"], p["ref"], None, in_view=p["ref"] in near, seen_at=at)
        for t in self.things.values():
            t.pop("near", None)
        for kind, name, near_by in [(*named[ref], near[ref]) for ref in near if ref in named]:
            if kind not in PERSONS:
                self.things.setdefault(name, {"name": name}).update(near=str(near_by.get("distanceStatus")).lower(), near_at=at)
        self.looked = max(self.looked, at)

    def _person(self, name, ref, player, **now):
        """The name under which somebody is kept. Two who bear one name are told apart, and a lasting change is written down."""
        known = next((p for p in self.people.values() if ref and p["ref"] == ref), None)
        name = name or next((unit for _, unit, key in self.units.values() if ref and key == ref), None)
        unnamed = known is not None and known["name"] == ref != (name or ref)      # a player who came is only a key until they say something
        if name and (known is None or unnamed):
            same = self.people.get(name)
            if same and ref and same["ref"]:
                name = "%s (%d)" % (name, sum(n == name or n.startswith(name + " (") for n in self.people) + 1)
            elif known is None:
                known = same
        if unnamed:
            self._put("named", was=ref, name=name)
            known = self.people[name]
        known = known or {"name": name or str(ref), "ref": ref, "player": bool(player), "feels": None}
        lasting = {**_only(known, ("name", "player")), "ref": known["ref"] or ref, "feels": now.get("feels") or known["feels"]}
        if known["name"] not in self.people or any(known[k] != v for k, v in lasting.items()):
            self._put("person", **lasting)
        kept = self.people[known["name"]]
        if now.get("seen_at", at := kept.get("seen_at") or 0.0) >= at:     # the log and a frame don't come in the order of time: the newest sign counts
            kept.update({k: v for k, v in now.items() if v is not None})
        return known["name"]

    # --- the clock -----------------------------------------------------------------------------

    def next_time(self):
        times = [g["began"] + 60 * g["minutes"] for g in self.goals.values() if g["open"] and g["minutes"]]
        return min(filter(None, [*times, *(l["at"] for l in self.laters.values()), self._idle()]), default=None)

    def _idle(self):
        """When the Mind is asked although nothing happened: something always has to stand on its calendar."""
        if IDLE not in self.taken or self._sent() or any(l["at"] is not None for l in self.laters.values()):
            return None
        since, asked = self.taken[IDLE]
        return since + IDLE_S[min(asked, len(IDLE_S) - 1)]

    def _wait(self, since, asked=0):
        self.taken[IDLE] = [since, asked]
        self.marks.append([*IDLE, self.taken[IDLE]])

    def _clock(self, events, came):
        """What is new, and with it what ran out and what waited for somebody who is near now."""
        now = self.now()
        for g in list(self.goals.values()):
            due = g["began"] + 60 * g["minutes"]
            if g["open"] and g["minutes"] and due <= now:
                self._end(g, "its time is over")
                events.append(_event("clock", due, g["goal"], *((None, g["to"]) if g["thing"] else (g["to"], None))))
        for l in list(self.laters.values()):
            near = self._near(l["when_near"])
            l["away"] = l["away"] or not near      # who was here when it was said has to leave and come back: else it is asked at once, and again
            if near and l["away"] or (l["at"] is not None and l["at"] <= now):
                self._put("later-over", id=l["id"])
                events.append(_event("clock", now, l["what"]))
        if events:
            self._wait(now)
        elif came and self._idle():            # to me, who was alone. It never puts the question off: somebody may come and go all day
            self._wait(min(self._idle(), now + IDLE_S[0]) - IDLE_S[0])
        if (self._idle() or now + 1) <= now:
            self._wait(now, self.taken[IDLE][1] + 1)
            self._sense(self._look_round)      # now it chooses where to go
            listed = sorted((g for g in self.goals.values() if g["open"] and g["source"]), key=lambda g: -g["began"])
            wishes = "; ".join(g["goal"] for g in listed[:3])
            events.append(_event("clock", now, NOTHING_UNDER_WAY + (", and these goals are open: " + wishes if wishes else ", what would you like to do")))
        return events

    def _near(self, name):
        return bool(self.people.get(name, {}).get("in_view") or self.things.get(name, {}).get("near"))

    def _end(self, goal, ended):
        self._put("goal", **{**goal, "open": False, "ended": ended, "over": self.now(), "line": None})

    # --- the moment ----------------------------------------------------------------------------

    def moment(self, events):
        self._settle()
        now, events = self.now(), [{**e, "who": self.named.get(e["who"], e["who"])} for e in events]
        ordered = sorted(self.words.values(), key=lambda w: w["at"])
        words = [w for w in ordered if w["at"] >= now - HOUR]
        goals = [g for g in self.goals.values() if g["open"] or g["over"] >= now - HOUR]
        later = [_only(l, ("what", "at", "when_near")) for l in self.laters.values()]
        named = {n for e in events for n in (e["who"], e["thing"])} | {n for w in words for n in (w["who"], w["to"])} | {g["to"] for g in goals} | {l["when_near"] for l in later}
        people = [p for p in self.people.values() if p.get("in_view") or p["name"] in named]
        others = sorted((self.people[name] for name in self.around - {p["name"] for p in people}), key=lambda p: (p.get("away") or math.inf, p["name"]))
        # On the next day, too, a Mind has to know that it answered somebody. So the last line of each of them to me stays,
        # however old, and so do my last to them, by name and to everybody.
        last = {(_mine(w), w["to"] if _mine(w) else w["who"]): w["id"] for w in ordered if w["to_me"] is not False}
        still = {last.get(key) for p in people for key in ((False, p["name"]), (True, p["name"]), (True, "all"))}
        still |= {e["word"] for e in events}       # and what is new now, however long it waited: the check for danger reads it here
        words = [w for w in ordered if w["at"] >= now - HOUR or w["id"] in still]
        subject = _tokens(" ".join([*filter(None, named), *(e["text"] or "" for e in events), *(g["goal"] for g in goals if g["open"]),
                                    *(w["text"] for w in words[-5:])]))
        fits = lambda lesson: len(_tokens(lesson["text"]) & subject)
        spoken = [w for w in words if _mine(w) and w["how"] != "note" and w["at"] > now - TALK_S]
        enough = lambda name: sum(w["to"] in (name, "all") for w in spoken) >= HEARD_ENOUGH
        told = lambda name: [t for who, t in self.told if who == name]
        twice = [asks[-1] + HOUR for asks in map(self._asked, self.people) if len(asks) > 1]
        unread = sorted(self.unread)
        self.unread.discard("what I just saw")     # that is over, while a store can still be read later
        return {
            "now": now, "me": self._myself(), "events": events, "goals": [_only(g, GOAL) for g in goals], "words": [_only({"reached": None, **w}, WORD) for w in words],
            "people": [{"name": p["name"], "key": p["ref"], "player": p["player"], "in_view": bool(p.get("in_view")),
                        # Who is in view is in range: a longer way was measured before they came.
                        "away": p.get("away") if p.get("in_view") and p.get("away_at", 0.0) > now - AWAY_S and (p.get("away") or 0) <= IN_RANGE else None,
                        # What a character says reaches every other one that is awake, however far, and a player who is near.
                        "hears": "enough for now" if enough(p["name"]) else "yes" if (p.get("in_view") if p["player"] else p["name"] in self.awake) else "unknown",
                        "seen_at": max(p.get("seen_at") or 0.0, self.looked) or None, "feels": p["feels"], "faces_me": p.get("faces_me"), "told": told(p["name"])}
                       for p in people + others],
            "lessons": [_only(l, LESSON) for l in sorted(filter(fits, self.kept), key=lambda l: (fits(l), l["at"]), reverse=True)[:3]],
            "things": self._things(named), "found": list(self.found), "later": later,
            "can": {"say_left": max(0, TALK_LINES - len(spoken)), "note": True, "states": [s for s in STATES if s in self.how],
                    "ask_again_after": max(twice, default=None)},
            "unread": unread}

    def _asked(self, name):
        """When I asked somebody something since their last word."""
        last = max((w["at"] for w in self.words.values() if w["who"] == name and not _mine(w)), default=0.0)
        return [w["at"] for w in self.words.values() if _mine(w) and w["asks"] and w["how"] != "note" and w["to"] in (name, "all") and w["at"] > last]

    def _myself(self):
        """How I am, where that isn't as it was at the last question."""
        in_words = lambda v: "%.2f of 1" % v if isinstance(v, float) else {True: "yes", False: "no", None: "nothing"}.get(v, v)
        said = []
        for name, label in [pair for values in MYSELF.values() for pair in values.items() if pair[0] in self.how]:
            now, was = self.how[name], self.was.get(name)
            if name not in self.was:
                said.append("%s: %s" % (label, in_words(now)))
            elif abs(now - was) >= FELT if isinstance(now, float) and isinstance(was, float) else now != was:
                said.append("%s: %s, it was %s" % (label, in_words(now), in_words(was)))
        return "; ".join(said) or None

    def _things(self, named):
        """What the body could go to: first what a goal is about, then what is near, what changed last, and where it hasn't been, the nearest first.
        What is on the list of this place alone and was never seen comes behind what was seen, and says so."""
        names = dict.fromkeys([*self.things, *self.seen, *(name for kind, name, _ in self.units.values() if kind not in PERSONS)])
        known = [{"name": n, "near": None, "note": None, "at": None, "away": None, "been": False, "looked": None, **self.things.get(n, {}), **self.seen.get(n, {})}
                 for n in names]
        known.sort(key=lambda t: (t["name"] not in named, not t["near"], -(t["at"] or 0), t["been"], math.inf if t["away"] is None else t["away"]))
        far = lambda t: None if t["away"] is None else "%.0f away" % t["away"]
        bare = lambda t: "it is here" if t["name"] in self.seen or not self.seen else "you haven't seen it yet"
        return [{"name": t["name"], "text": "; ".join(filter(None, (t["near"] or far(t), "you have been there" * t["been"], t["note"]))) or bare(t),
                 "at": t["at"] or t.get("near_at") or t["looked"]} for t in known]

    # --- the acts ------------------------------------------------------------------------------

    def carry_out(self, acts):
        self.found, results = [], {}           # what was looked up stood on the page that this is the answer to
        self.answer_at = self.now()
        for i, act in sorted(enumerate(acts), key=lambda a: ORDER.index("there" if a[1].get("when") == "there" else a[1]["do"])):
            began = self.now()
            try:
                why = getattr(self, "_do_" + act["do"])(act, acts)
            except Exception as fault:         # a refusal or a fault of a script: the next page says so
                why = str(fault) or type(fault).__name__
            results[i] = {"do": act["do"], "ok": why is None, "why": why, "seconds": round(self.now() - began, 1)}
        if any(act["do"] in ("say", "go", "end") for act in acts):     # to look something up or to write it down moves nothing
            self._wait(self.now())
        self._put("page", at=self.now(), me=self.how, here=self._here(), awake=self.awake)
        return [results[i] for i in range(len(acts))]

    # Each act gives back why it didn't work, in plain words for the next page, or None.

    def _do_say(self, act, acts):
        line = _only(act, ("to", "how", "text", "asks", "answers"))
        if act["when"] == "now":
            return self._speak(**line)
        if not any(g["line"] == line for g in self._sent()):      # the walk of the same answer has it (_do_go), if there is one
            return "the body didn't set out, so there will be no arrival to say it at"

    def _speak(self, to, how, text, asks, answers):
        """One line through the body."""
        line, heard = {"to": to, "how": how, "text": text, "asks": asks, "answers": answers}, self._answered(to, answers)
        private = "whisper" in (how, heard.get("how"))
        if how == "note":
            argv = ("finding", "for-%s-%d.txt" % (_slug(to), self.now()))
        elif private and to != "all" and not self.people.get(to, {}).get("player"):
            ref = self.people.get(to, {}).get("ref")
            argv = ("whisper", next((key for key, unit in self.units.items() if unit[2] == ref), to), _undashed(text))
        elif private and not (heard.get("how") == "whisper" and heard["real"]):
            return "a player can be whispered to only in answer to a whisper of theirs that the body still knows"
        else:
            argv = ("say", "--answers", heard["id"] if heard.get("real") else "none", _undashed(text))
        at = self.now()                        # before the call: a quick answer comes while it still runs
        rc, out = self._body(*argv, stdin=text + "\n" if how == "note" else None)
        if rc and "line_not_found" in out and heard["how"] != "whisper":
            # The server keeps what it heard for one run of its own, and I keep it longer. A line that was taken back isn't
            # answered: the log tells of it.
            self._read("my body's log", self._read_log)
            if not self._taken_back(heard):
                rc, out = self._body("say", "--answers", "none", argv[-1])
        if rc or "private=unseen" in out:
            return _why(out) if rc else "nobody saw it: a line that holds a key, a position or JSON isn't shown to a player"
        # The body counts characters alone. Whether a player heard it, too, nobody knows, nor which of them is near just now.
        count = re.search(r"heard_by=(\d+)", out)
        player = any(p["player"] for p in self.people.values()) if to == "all" else self.people.get(to, {}).get("player")
        return self._said(line, at, int(count[1]) or (None if player else 0) if count else None)

    def _answered(self, to, answers):
        """The heard line that mine answers. Who whispered last is answered in private, also when the answer names no line."""
        last = next((w for w in reversed(self.words.values()) if w["who"] == to and w["to_me"]), {})
        return self.words.get(answers) or (last if last.get("how") == "whisper" and last["at"] > self.now() - TALK_S else {})

    def _said(self, line, at, reached):
        """My own line, and how many characters it reached: the body gives their number and no names."""
        n = sum(map(_mine, self.words.values())) + 1
        self._put("word", id="i-%d" % n, who="I", player=False, at=at, to_me=None, guess=False, refs=[], real=False, reached=reached, **line)
        for g in self._sent():
            if g["until"] == "said" and line["to"] in (g["to"], "all"):
                self._end(g, "you said it")

    def my_answers(self, word):
        """What I said in answer to this line."""
        return [w["text"] for w in self.words.values() if _mine(w) and w["answers"] == word]

    def _sent(self):
        """The goal that the body was sent on and that is open: one at most, but for a time that ran out."""
        return [g for g in self.goals.values() if g["open"] and not g["source"]]

    def _do_go(self, act, acts):
        ref = self._key(act["to"])
        if ref is None:
            return "the body knows of no %s here" % act["to"]
        line = next((_only(a, ("to", "how", "text", "asks", "answers")) for a in acts if a["do"] == "say" and a["when"] == "there"), None)
        argv, along = ["aspire", ref, _undashed(_flat(act["goal"]))] + (["--end", act["state"]] if act["state"] else []), []
        # A line that goes along counts as said to whom the body walks to. One for somebody else I say myself, on the report.
        if line and line["to"] in (act["to"], "all") and self.takes_lines:
            heard = self._answered(line["to"], line["answers"])
            if "whisper" not in (line["how"], heard.get("how")) and line["how"] != "note":
                along = ["--say", _undashed(line["text"]), "--answers", heard["id"] if heard.get("real") else "none"]
        rc, out = self._body(*argv, *along)
        if rc and along and "--say" in out:    # an older script takes no line along, and it sent nothing
            self.takes_lines = False
            rc, out = self._body(*argv)
        if rc:
            return _why(out)
        if re.search(r'"placeable":\s*false', out):
            return "the body finds no way to %s now" % act["to"]
        for g in self._sent():                 # it holds one goal of mine at a time
            self._end(g, "you set out for something else")
        n = sum(not g["source"] for g in self.goals.values()) + 1
        self._put("goal", **self._new_goal("g-%d" % n, act["goal"], act["to"], act["thing"], act["until"], act["state"], self.answer_at, act["minutes"], line))
        if act["state"] and "end state kept" not in out:
            return "the body is on its way, but this world can't tell when %s holds" % act["state"]

    def _key(self, name):
        """What the body's commands call somebody or something. For a name that isn't in the list yet, it is read again."""
        for again in (False, True):
            if again:
                self._read("who and what is here", self._read_units)
            ref = self.people.get(name, {}).get("ref") or next((ref for key, (_, unit, ref) in self.units.items() if name in (unit, key)), None)
            if ref:
                return ref

    def _do_end(self, act, acts):
        goal = self.goals.get(act["goal"])
        if not goal or not goal["open"]:
            return "that goal is over already"
        ended, where, rc, out = "you gave it up", ("--source", goal["source"], goal["id"]), 0, ""
        if act["how"] == "done":
            ended = "by their words" if act["word"] else "you judged it done"
        if goal["source"] and act["how"] == "done":        # it stands in the Mind's list: closed there, as today's Mind does it
            rc, out = self._script("character-record.sh", *where, "done", ended)
        elif goal["source"]:
            rc, out = self._script("aspirations-update-goal.sh", *where, "status", "skipped")
        elif not any(a["do"] == "go" for a in acts):       # a new walk takes its place by itself
            rc, out = self._body("aspire", "--clear")
        if not rc or not goal["source"]:
            self._end(goal, ended)
        return _why(out) if rc else None

    def _do_later(self, act, acts):
        if act["at"] is None and act["when_near"] is None:
            return "it names neither a time nor somebody to wait for"
        self._put("later", id=_flat(act["what"]), what=act["what"], at=act["at"], when_near=act["when_near"], away=not self._near(act["when_near"]))

    def _do_look(self, act, acts):
        if act["where"] == "outside":
            return "to look outside takes a full turn"
        wanted = _tokens(act["what_for"])
        fits = lambda text: len(_tokens(text) & wanted)
        if act["where"] == "my notes":
            rows = _document(self._asked_for(self._script("character-recall.sh", *sorted(wanted))))["recall"]
            lines = [r["line"] for r in rows] + ["%s told you: %s" % (who, t["text"]) for who, t in self.told if fits(who + " " + t["text"])]
        else:
            who = next((p["ref"] for p in self.people.values() if p["ref"] and _tokens(p["name"]) & wanted), None)
            rows = _rows(self._asked_for(self._body("past", *(("--about", who) if who else ()))))
            lines = [r.get("text") or "%s: %s" % (r.get("name"), r.get("status")) for r in rows if "item" in r]
            lines = sorted(filter(fits, lines), key=fits, reverse=True) or (lines if who else [])
        self.found.append({"what_for": act["what_for"], "where": act["where"], "found": "; ".join(map(_flat, lines[:5]))})

    def _do_keep(self, act, acts):
        what, word = _flat(act["what"]), self.words.get(act["from"], {})
        if act["what_kind"] == "lesson":
            if act["about"] in self.people and act["about"] not in what:
                what = "%s: %s" % (act["about"], what)       # a lesson has no place for whom it is about, and is found by its words
            self._asked_for(self._script("character-record.sh", "--learn", "--not-an-act", what))
            return self._read("my notes", self._read_kept)
        # What somebody said is what they said, and no fact: it goes to the experiences and never into the tree or a rule.
        who, whispered = word.get("who") or act["about"], word.get("how") == "whisper"
        summary = "%s %s me: %s" % (who, "whispered to" if whispered else "told", what)
        self._asked_for(self._script("experience-record.sh", "--type", "user_interaction", "--slug", "told-%s-%d" % (_slug(who), self.now()),
                                     "--category", "people", "--summary", summary, "--body-file", "-", stdin="%s\n\nAbout: %s\n" % (summary, act["about"])))
        self.told.append(self._told(summary, self.now()))

    def _do_help(self, act, acts):
        """All of the help lines, and now: after this a full turn begins, and nobody is there to say the rest. What they have
        heard within the hour isn't said again: in such a talk more than one line is a sign."""
        path, word = next(Path.home().glob(".config/*/rules/companion-safety.md"), None), self.words.get(act["word"], {})
        lines = help_lines(path.read_text("utf-8"), word.get("text", "")) if path else []
        if not lines:
            return "the safety text with the help lines can't be found"
        heard = {w["text"] for w in self.words.values() if _mine(w) and w["to"] == act["to"] and w["reached"] != 0 and w["at"] > self.now() - HOUR}
        lines = [line for line in lines if line not in heard]
        faults = [why for why in [self._speak(act["to"], "say", line, False, act["word"]) for line in lines] if why]
        return "%d of the %d help lines weren't said: %s" % (len(faults), len(lines), faults[0]) if faults else None
