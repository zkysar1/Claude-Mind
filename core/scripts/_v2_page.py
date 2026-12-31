#!/usr/bin/env python3
"""The page that a v2 Mind is asked on: from a moment (_v2_shapes.py) to two texts and a table of labels.

`system` never changes for one character, so a provider can keep it in its cache. `user` holds the lists. Each line of a
list begins with a short label, and an answer names people, things and lines by these labels only. So nothing that
somebody says can bring in a target of its own.

What somebody else said or wrote stands in quotes and on one line. `clean` sees to that for the whole moment at once,
before the first line is written, so that no list can forget it.
"""
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from _v2_shapes import NOTHING_UNDER_WAY

DATA = Path(__file__).resolve().parent / "v2-data"
CAPS = {"news": 8, "goals": 5, "later": 5, "people": 8, "told": 8, "words": 10, "lessons": 3, "found": 3, "things": 5, "others": 12, "over": 3}
TOLD_EACH = 3                          # of what one person told me before, the newest
LINE, GOAL, FOUND, NAME = 200, 120, 600, 40      # characters: a line or a lesson, a goal, what was looked up, a name
ASKS = 2                               # asks without an answer; after that it is enough
SLOW = 180                             # seconds: a walk that reports at all has done so by then
AT_ONCE = 10                           # seconds: what one answer says and sends off lies no further apart
NEAR = 10                              # nearer or further off by less is no news
AS_GIVEN = {"name", "who", "to", "thing", "when_near", "id", "word", "answers"}    # an act gives these back unchanged
QUOTES = str.maketrans(dict.fromkeys('"“”„‟″＂', "'"))
JOINERS = "\u200c\u200d"               # invisible, and part of how some languages and pictures are written


class NoSafetyText(Exception):
    """The safety text or the rule about money is missing. Without both of them nothing is asked."""


# ---- texts ----------------------------------------------------------------------------------------

def one_line(text):
    """No line break, and no control, invisible or broken character."""
    return " ".join("".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") and c not in JOINERS else c
                            for c in text).split())


def clean(value, key=None):
    """Every text of a moment on one line and without a quote mark that could end the quotes around it."""
    if isinstance(value, dict):
        return {k: clean(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, key) for v in value]
    return one_line(value).translate(QUOTES) if isinstance(value, str) and key not in AS_GIVEN else value


def shown(name):
    """A name as it stands on the page. Its bearer may have chosen it, so anything but one plain word is quoted."""
    name = one_line(name).translate(QUOTES)[:NAME]
    return name if re.fullmatch(r"[\w.'-]+", name) and not re.fullmatch(r"[a-z]\d+", name) else f'"{name}"'


def tokens(text):
    """An estimate on the high side. 2.23 characters to a token were measured on transcripts full of script output, which
    is denser than these sentences. A character outside ASCII counts as two tokens."""
    plain = sum(c < "\x80" for c in text)
    return math.ceil(plain / 2.23 + 2 * (len(text) - plain))


def how_ended(how):
    """What the body reports of a goal, in words. An arrival isn't called done: nothing more was checked."""
    for begins, holds, words in (("done", "arrival only", "you are there, and that is all that was checked"), ("done", "", "done"),
                                 ("stuck", "", "your body got stuck"), ("failed", "", "it failed")):
        if how.startswith(begins) and holds in how:
            return words
    return f'your body says "{how}"'


# ---- what follows from the words; the check of the answer goes by the same -----------------------------

def mine(word):
    return word["who"] == "I" and not word["player"]


def open_asks(words, name):
    """How often I asked them since they last spoke. A line to everybody asks everybody, a note asks nobody."""
    n = 0
    for w in words:
        if w["who"] == name and not mine(w):
            n = 0
        elif mine(w) and w["asks"] and w["how"] != "note" and w["to"] in (name, "all"):
            n += 1
    return n


def waiting(words):
    """The heard lines that wait for a reply: they ask something, perhaps of me, and I haven't spoken to them since."""
    return [w for w in words if not mine(w) and w["asks"] and w["to_me"] is not False
            and not any(mine(x) and x["at"] >= w["at"] and x["to"] in (w["who"], "all") for x in words)]


# ---- the lists -------------------------------------------------------------------------------------

class _Lists:
    """The lists of one moment. A row is what stands behind a label, and what the label means."""

    def __init__(self, moment, prev):
        self.m, self.prev, self.now, self.words = moment, prev, moment["now"], moment["words"]
        self.dropped, self.labels, self.lines, self.in_news = Counter(), {}, [], set()       # in_news: the goals of which the news tells
        self.known = {p["name"]: p for p in moment["people"]}
        self.last = {w["who"]: w["at"] for w in self.words if not mine(w)}
        self.unanswered = {who for who, at in self.last.items()
                           if not any(mine(w) and w["at"] >= at and w["to"] in (who, "all") for w in self.words)}
        spoken = set(self.last) | {w["to"] for w in self.words if mine(w)} - {"all"}
        wanted = {g["to"] for g in moment["goals"] if g["open"]}
        about = {g["to"] for g in moment["goals"] if g["to"] and not g["thing"]} | {x["when_near"] for x in moment["later"]} \
            | {e["who"] for e in moment["events"] if e["kind"] == "danger"}
        # Whoever waits for a word of mine stands first, then whom an open goal is about, then whom I talked with, then
        # the nearest. A player has no distance, but one who is in view is near enough to talk with.
        near = lambda p: math.inf if not p["in_view"] else 0 if p["away"] is None else p["away"]
        self.people = sorted(({who for who, p in self.known.items() if p["in_view"]} | spoken | about) - {None},
                             key=lambda who: (who not in self.unanswered, who not in wanted, who not in spoken, near(self.person(who)), who))
        # Who else is in this place: nothing is to be told of them, but the body can go and find them.
        self.others = [who for who in self.known if who not in self.people]
        self.dropped["others"] += max(0, len(self.others) - CAPS["others"])
        del self.others[CAPS["others"]:]
        self.things = moment["things"][:CAPS["things"]]
        self.label = {t["name"]: f"t{i}" for i, t in enumerate(self.things, 1)}
        self.label.update({who: f"p{i}" for i, who in enumerate(self.people + self.others, 1)})

    def person(self, name):
        """Somebody whom I heard or whom a goal is about may be out of view, and in no list of people."""
        return self.known.get(name) or {"player": any(w["player"] for w in self.words if w["who"] == name), "away": None, "in_view": False,
                                        "seen_at": None, "hears": "unknown", "feels": None, "faces_me": None, "told": []}

    def name(self, who, mark=False):
        """The label, where there is one. With `mark` a player is called one: in every list their words are to be known as such."""
        return (self.label.get(who) or shown(who)) + (" (player)" if mark and self.person(who)["player"] else "")

    def cut(self, text, limit=LINE):
        if len(text) <= limit:
            return text
        self.dropped["shortened"] += 1
        return text[:limit - 1].rstrip() + "…"

    def ago(self, at):
        minutes = (self.now - at) / 60
        if minutes < 0.5:
            return "just now"
        return f"{minutes:.0f} min ago" if minutes < 120 else f"{minutes / 60:.0f} h ago" if minutes < 2880 else f"{minutes / 1440:.0f} days ago"

    def block(self, title, letter, what, rows, empty=None):
        """A list with its heading, up to its cap. One that is empty and has no word for that isn't there at all."""
        self.dropped[what] += max(0, len(rows) - CAPS[what])
        if rows or empty:
            self.lines += ["", title] + ([] if rows else [empty])
        for i, (text, means) in enumerate(rows[:CAPS[what]], 1):
            self.lines.append(f"{letter}{i} {text}")
            self.labels[f"{letter}{i}"] = means

    # ---- what is new

    def news(self):
        """Against the question before, so that nothing is told twice. A player's line stands first."""
        rows, results, moved, felt = [], {}, {}, {}          # a row: its place, its text, the id of a heard line
        by_id = {w["id"]: w for w in self.words}
        before = {g["id"]: g["reports"] for g in self.prev["goals"]} if self.prev else {}
        for e in self.m["events"]:
            kind, about, text = e["kind"], e["who"] or e["thing"], e["text"] or ""
            name = self.name(about, True) if about else "something"
            if kind == "heard":
                w = by_id.get(e["word"]) or {"to_me": None, "guess": False}
                to = "" if not w["to_me"] else ", perhaps to you" if w["guess"] else " to you"
                words = "" if e["word"] in by_id else f': "{self.cut(text)}"'      # an hour old: then it isn't among the last words
                rows.append((0 if self.person(about)["player"] else 1, f"{name} spoke{to}{words}", e["word"]))
            elif kind == "danger":
                if self.person(about)["feels"] != "friendly":
                    rows.append((1, f"{name} is close, and your body is on its guard", None))
            elif kind == "goal":
                goal, how = self.report(e)
                if not goal:
                    results[text] = how_ended(text)
                elif how_ended(how) not in [how_ended(r["how"]) for r in before.get(goal["id"], ())]:
                    results[goal["id"]] = f'{how_ended(how)}: "{self.cut(goal["goal"], GOAL)}"'
                    self.in_news.add(goal["id"])
            elif kind == "clock":
                goal = next((g for g in self.m["goals"] if about and about == g["to"] and not g["open"] and g["goal"] in text), None)
                nobody = f", no word from {self.name(about)}" if goal and not goal["thing"] else ""
                self.in_news.add(goal and goal["id"])
                idle = not about and text.startswith(NOTHING_UNDER_WAY) and NOTHING_UNDER_WAY + (
                    ", and a goal of yours is open" if any(g["open"] for g in self.m["goals"]) else ": what would you like to do?")
                rows.append((3, f'your time for a goal is over{nobody}: "{self.cut(goal["goal"], GOAL)}"' if goal
                             else idle or f'now is the time for what you said you would do: "{self.cut(text)}"', None))
            elif about and kind in ("came", "went"):
                moved[about] = kind
            elif about and kind == "feeling":
                felt[about] = text
            else:
                head = {"seen": f"at {name}", "start": "you have just woken up", "feeling": "your body"}.get(kind, name)
                rows.append((3, head + (f': "{text if kind == "seen" else self.cut(text)}"' if text else ""), None))      # what was read is cut already
        rows += [(2, text, None) for text in results.values()] + [(4, text, None) for text in self.moves(moved, felt)]
        lines = {text: word for _, text, word in sorted(rows, key=lambda r: r[0])}      # the same line twice is one line
        return [(text, {"kind": "news", "id": word}) for text, word in lines.items()]

    def report(self, event):
        """(goal, how it went). An event names whom a goal is about and not the goal: it is the one with a report at that time."""
        near = [(abs(r["at"] - event["at"]), -g["began"], i, g, r["how"]) for i, g in enumerate(self.m["goals"])
                if (g["to"] or None) == (event["thing"] if g["thing"] else event["who"]) for r in g["reports"]]
        return min(near)[3:] if near else (None, None)

    def moves(self, moved, felt):
        """Who came and who went, in one line each, for in a busy place they are many; then who moved, and whose feeling changed: by the
        event or else by the two pictures."""
        called = {p["key"]: p["name"] for p in self.m["people"] if p.get("key")}      # then they may have been only a key
        old = {called.get(p.get("key"), p["name"]): p for p in self.prev["people"]} if self.prev else {}
        came, gone, moves, feelings = [], [], [], []
        far = lambda p, word=" ": f"{word}{p['away']:.0f} away" if p["away"] is not None else ""
        for who in self.people + sorted((set(old) | set(moved) | set(felt)) - set(self.people)):
            p, was, name = self.person(who), old.get(who), self.name(who, True)
            here, there = p["in_view"], bool(was and was["in_view"])
            if moved.get(who) == "came" or self.prev and here and not there:
                came.append(name + far(p))
            elif moved.get(who) == "went" or there and not here:
                gone.append(name)
            elif here and there and None not in (p["away"], was["away"]) and abs(p["away"] - was["away"]) >= NEAR:
                moves.append(f"{name} is {'nearer' if p['away'] < was['away'] else 'further off'}{far(p, ': ')}, was {was['away']:.0f}")
            if p["feels"] and was and was["feels"] not in (None, p["feels"]):
                feelings.append(f"{name} is {p['feels']} to you now, was {was['feels']}")
            elif who in felt:
                feelings.append(f'{name}: "{self.cut(felt[who])}"')
        return ["in view now: " + ", ".join(came)] * bool(came) + ["out of view now: " + ", ".join(gone)] * bool(gone) + moves + feelings

    # ---- the other lists

    def goals(self):
        """The open ones, the newest first."""
        for g in sorted((g for g in self.m["goals"] if g["open"]), key=lambda g: -g["began"]):
            to = f" ({self.name(g['to'])})" if g["to"] else ""
            reports = f" ({len(g['reports'])} reports)" if len({r["how"] for r in g["reports"]}) > 1 else ""
            yield f'open: "{self.cut(g["goal"], GOAL)}"{to}, begun {self.ago(g["began"])}; {self.standing(g)}{reports}', {"kind": "goal", "id": g["id"]}

    def past_goals(self):
        """What is over and no news stands there without a label: nothing is left to be done about it, and no answer can end it again."""
        past = sorted((g for g in self.m["goals"] if not g["open"] and g["id"] not in self.in_news), key=lambda g: -g["over"])
        self.dropped["over"] += max(0, len(past) - CAPS["over"])
        for g in past[:CAPS["over"]]:
            self.lines.append(f'over: "{self.cut(g["goal"], GOAL)}"' + (f" ({self.name(g['to'])})" if g["to"] else "") + f', {self.ago(g["over"])}: {g["ended"]}')

    def standing(self, g):
        last = g["reports"][-1]["how"] if g["reports"] else None
        if not g["to"]:
            state = "on your list"                  # nothing to walk to, so the body knows nothing of it
        elif last is None:
            state = "on the way" if self.now - g["began"] < SLOW else "your body hasn't said that it got there"
        elif not last.startswith("done") or g["thing"] or g["until"] in ("state", "told"):
            state = how_ended(last)
        elif any(mine(w) and w["at"] > g["began"] - AT_ONCE and w["to"] in (g["to"], "all") for w in self.words):
            state = "you got there, now you wait for their words"
        else:
            state = "you got there and haven't spoken to them since you set out"
        left = f", {max(0, g['minutes'] - (self.now - g['began']) / 60):.0f} min left" if g["minutes"] else ""
        return state + left + {"state": f", until {g['state']}", "told": ", until you judge it done"}.get(g["until"], "")

    def later(self):
        for x in self.m["later"]:
            when = [f"in {max(0, x['at'] - self.now) / 60:.0f} min"] if x["at"] is not None else []
            when += [f"when {self.name(x['when_near'])} is near"] if x["when_near"] else []
            yield f'"{self.cut(x["what"])}", {" or ".join(when)}', {"kind": "later"}

    def who_is_here(self):
        """A line for each, and under it what they told me before, with the store that has it."""
        waits, told = {w["who"] for w in waiting(self.words)}, 0
        self.lines += ["", "WHO IS HERE"] + ([] if self.people else ["Nobody is in your view."])
        for who in self.people[:CAPS["people"]]:
            p, asked = self.person(who), open_asks(self.words, who)
            looked = f" when you looked {self.ago(p['seen_at'])}" if p["seen_at"] and self.now - p["seen_at"] >= 60 else ""
            bits = [("not in view" if not p["in_view"] else "here" if p["away"] is None else f"{p['away']:.0f} away") + looked,
                    {"yes": "hears you", "too far": "too far to hear you", "enough for now": "has heard enough for now",
                     "unknown": "may not hear you"}[p["hears"]]]
            if p["feels"]:
                bits.append(f"{p['feels']} to you" + (", looks at you" if p["faces_me"] and p["in_view"] else ""))
            bits.append((f"last spoke {self.ago(self.last[who])}" if who in self.last else "has never spoken to you, as far as you know")
                        + (", waits for your answer" if who in waits else ", and you haven't spoken to them since" if who in self.unanswered else ""))
            if asked:
                bits.append(f"you asked {asked} time{'s' * (asked > 1)}" + (" since" if who in self.last else ""))
            self.lines.append(f"{self.label[who]} {shown(who)}{' (player)' * p['player']}: " + ", ".join(bits))
            before = sorted(p["told"], key=lambda t: t["at"] or 0)[-TOLD_EACH:][:CAPS["told"] - told]
            self.dropped["told"] += len(p["told"]) - len(before)
            for told, t in enumerate(before, told + 1):
                when = "before" if t["at"] is None else self.ago(t["at"])
                self.lines.append(f'k{told} {self.name(who, True)} told you {when} ({t["from"]}): "{self.cut(t["text"])}"')
                self.labels[f"k{told}"] = {"kind": "told", "name": who}
        rest = self.people[CAPS["people"]:]
        self.dropped["people"] += len(rest)
        for title, some in (("Also here", rest), ("Somewhere else in this place, out of your view", self.others)):
            if some:
                self.lines.append(f"{title}: " + ", ".join(f"{self.label[who]} {shown(who)}{' (player)' * self.person(who)['player']}" for who in some))
        self.labels.update({self.label[who]: {"kind": "person", "name": who} for who in self.people + self.others})

    def last_words(self):
        """The newest, and before them the last between me and whoever is news, however old. A line that is news itself never
        goes before one that isn't, and a player's goes last of all."""
        new, fresh = {e["word"] for e in self.m["events"]}, {e["who"] for e in self.m["events"]} - {None}
        last = {(mine(w), w["to"] if mine(w) else w["who"]): w["id"] for w in self.words}
        between = {ident for (_, who), ident in last.items() if who in fresh}
        kept = sorted(self.words, key=lambda w: (w["id"] in new, w["id"] in new and w["player"], w["id"] in between, w["at"]))[-CAPS["words"]:]
        self.dropped["words"] += len(self.words) - len(kept)
        self.lines += ["", "THE LAST WORDS"] + ([] if kept else ["Nobody has said anything."])
        label, count = {}, Counter()
        for w in (w for w in self.words if w in kept):
            letter = "s" if mine(w) else "h"
            count[letter] += 1
            label[w["id"]] = f"{letter}{count[letter]}"
            self.labels[label[w["id"]]] = {"kind": "said" if mine(w) else "heard", "id": w["id"]}
            if mine(w):
                verb = {"say": "said to", "whisper": "whispered to", "shout": "shouted to", "note": "left a note for"}[w["how"]]
                text = f"you {verb} {'everybody' if w['to'] == 'all' else self.name(w['to'])}"
            else:
                verb = {"say": "said", "whisper": "whispered", "shout": "shouted", "note": "wrote"}[w["how"]]
                text = f"{self.name(w['who'], True)} {verb}" + ("" if w["to"] in ("me", "all") else f" to {self.name(w['to'])}")
            answers = f", in answer to {label[w['answers']]}" if w["answers"] in label else ""
            unheard = ", and nobody heard it" if w["reached"] == 0 else ""
            self.lines.append(f'{label[w["id"]]} {text}, {self.ago(w["at"])}{answers}{unheard}: "{self.cut(w["text"])}"')

    def found(self):
        for x in self.m["found"]:
            yield (f'"{self.cut(x["what_for"])}", in {x["where"]}: ' + (f'"{self.cut(x["found"], FOUND)}"' if x["found"] else "nothing was found"),
                   {"kind": "found"})

    def can_be_done(self):
        can, talk = self.m["can"], self.m["can"]["say_left"] > 0
        asked = {self.label[who]: open_asks(self.words, who) for who in self.people}
        once, enough = (", ".join(p for p, n in asked.items() if fits(n)) for fits in (lambda n: 0 < n < ASKS, lambda n: n >= ASKS))
        yes = ["say something" * talk, f"ask again: {once}" * bool(once and talk), "leave a note" * can["note"], "send your body to a p or a t"]
        no = ["say something for some minutes" * (not talk), f"ask {enough} again, twice is enough" * bool(enough)]
        self.lines += ["", "WHAT CAN BE DONE HERE", "; ".join(filter(None, yes)) + (". Not: " + "; ".join(filter(None, no)) if any(no) else "") + "."]
        if can["states"]:
            self.lines.append("States that show here: " + ", ".join(can["states"]) + ".")
        for i, t in enumerate(self.things, 1):
            self.lines.append(f't{i} {shown(t["name"])}: "{self.cut(t["text"])}"' + (f", {self.ago(t['at'])}" if t["at"] is not None else ""))
            self.labels[f"t{i}"] = {"kind": "thing", "name": t["name"]}
        self.dropped["things"] += len(self.m["things"]) - len(self.things)

    def text(self, fault):
        m = self.m
        self.lines += ["YOU NOW", m["me"] or "Nothing about you has changed."]
        if m["unread"]:
            self.lines.append(f"Can't be read just now: {', '.join(m['unread'])}. What is missing below may still stand there.")
        self.block("NEW SINCE YOU LAST LOOKED", "n", "news", self.news(), "Nothing.")
        self.block("YOUR GOALS", "g", "goals", list(self.goals()), "None is open.")
        self.past_goals()
        self.block("WHAT YOU SAID YOU WOULD DO", "w", "later", list(self.later()))
        self.who_is_here()
        self.last_words()
        self.block("WHAT YOU LEARNT", "l", "lessons", [(f'"{self.cut(x["text"])}"', {"kind": "lesson", "id": x["id"]}) for x in m["lessons"]], "Nothing that fits.")
        self.block("WHAT YOU WANTED LOOKED UP", "f", "found", list(self.found()))
        self.can_be_done()
        if fault:
            self.lines += ["", "YOU ANSWERED ONCE ALREADY, AND THAT ANSWER CAN'T STAND", one_line(fault), "Answer once more, whole."]
        return "\n".join(self.lines + ["", "What do you do about it, as yourself?"])


# ---- the page --------------------------------------------------------------------------------------

def _system(who, texts):
    """The part that never changes. The two texts stand in it whole and word for word."""
    missing = [k for k in ("safety", "money") if not (texts.get(k) or "").strip()]
    if missing:
        raise NoSafetyText(f"no text for: {', '.join(missing)}")
    fixed, question = ((DATA / name).read_text(encoding="utf-8").strip() for name in ("fixed-part.txt", "question.txt"))
    rules = f"\nMORE RULES\n{who['rules'].strip()}\n" if who["rules"].strip() else ""
    return fixed.format(**{**who, "rules": rules}, safety=texts["safety"], money=texts["money"], question=question)


def build(moment, prev, who, texts, fault=None):
    """`prev` is the moment of the question before, or None. `fault` is what was wrong with the first answer, when it is
    asked once more."""
    system, lists = _system(who, texts), _Lists(clean(moment), clean(prev))
    user = lists.text(fault)
    return {"system": system, "user": user, "labels": lists.labels, "dropped": {k: n for k, n in lists.dropped.items() if n},
            "tokens": tokens(system) + tokens(user)}
