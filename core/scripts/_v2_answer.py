#!/usr/bin/env python3
"""What code makes of a v2 Mind's answer: acts with names and ids in place of labels, or the fault in one line.

Each part of the form is checked by itself, so a line that is too long doesn't take the lesson beside it down. What doesn't
fit is left out, and the next page says so. The model is asked once more only when somebody waits for a reply and the line
was left out, when nothing of the answer is left, or when it isn't in the form at all.
"""
import json
import re

from _v2_page import ASKS, DATA, LINE, mine, one_line, open_asks, waiting

KEPT, MOST_KEPT = 300, 3               # characters of a thing that is kept, and how many of them
HALF_HOUR, HOUR, DAY = 30, 60, 1440    # minutes: what a walk gets, and a promise, when the answer gives no time that can be
NO = {"", "null", "none", "no", "false", "nobody", "nothing", "-"}      # what a model may write for null
KINDS = {"string": str, "boolean": bool, "integer": int, "array": list, "object": dict, "null": type(None)}


def form():
    """One constant for all: a form that changes empties the provider's cache."""
    return json.loads((DATA / "answer-form.json").read_text(encoding="utf-8"))


def misfit(value, node, path=""):
    """The first thing by which a value isn't in the form, or None."""
    if "anyOf" in node:                # in this form: an object, or null
        return None if value is None else misfit(value, node["anyOf"][0], path)
    kinds = [node["type"]] if isinstance(node["type"], str) else node["type"]
    if type(value) not in [KINDS[k] for k in kinds]:
        return f"{path or 'the answer'} has to be of the kind {' or '.join(kinds)}"
    if "enum" in node and value.lower() not in node["enum"]:
        return f"{path} has to be one of: {', '.join(node['enum'])}"
    if isinstance(value, list):
        return next(filter(None, (misfit(v, node["items"], path) for v in value)), None)
    if isinstance(value, dict):
        parts, dot = node["properties"], path and path + "."
        wrong = [f"{dot}{k} is missing" for k in parts if k not in value] + [f"it has no part {dot}{one_line(k)[:20]}" for k in value if k not in parts]
        return wrong[0] if wrong else next(filter(None, (misfit(value[k], n, dot + k) for k, n in parts.items())), None)


def tidy(value):
    """Every text on one line: it becomes a line that is spoken, or one line in a store."""
    if isinstance(value, dict):
        return {k: tidy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [tidy(v) for v in value]
    return one_line(value) if isinstance(value, str) else value


# ---- the parts of an answer ------------------------------------------------------------------------

class _Parts:
    """The parts of one answer against its page. Each gives its act, or nothing and a reason in `left_out`."""

    def __init__(self, answer, labels, moment):
        self.answer, self.labels, self.m, self.left_out = answer, labels, moment, []
        self.words = {w["id"]: w for w in moment["words"]}

    def leave_out(self, part, why):
        self.left_out.append({"part": part, "why": why})

    def means(self, label, *kinds):
        """What a label stands for, if it is on the page and of one of these kinds."""
        means = self.labels.get((label or "").lower(), {})
        return means if means.get("kind") in kinds else {}

    def named(self, text):
        """A label means nothing outside of this page, so in a text it becomes the name that it stands for."""
        return re.sub(r"\b[pt]\d+\b", lambda label: one_line(self.means(label[0], "person", "thing").get("name", label[0])), text)

    def heard(self, label):
        """The line of somebody else, by its own label or by that of the news of it."""
        return self.words.get(self.means(label, "heard", "news").get("id"))

    def say(self):
        say, want, words = self.answer["say"], self.answer["want"], self.m["words"]
        if not say:
            return None
        to = "all" if say["to"].lower() == "all" else self.means(say["to"], "person").get("name")
        text, how, asks = self.named(say["text"]), say["how"].lower(), say["asks"] or bool(re.search("[?？؟]", say["text"]))
        line = self.heard(say["answers"])
        if to != "all" and not (line and line["who"] == to):
            open_lines = [w for w in waiting(words) if w["who"] == to]
            line = open_lines[0] if len(open_lines) == 1 else None
        if line and line["how"] == "whisper" and how == "say":
            to, how = line["who"], "whisper"                 # what was whispered is not answered for all to hear
        reached = [p["name"] for p in self.m["people"] if p["in_view"]] if to == "all" else [to]
        asked = min((open_asks(words, who) for who in reached), default=0)      # to all, while one of them may be asked
        why = ("it has no words" if not text
               else f"{len(text)} characters, {LINE} at most" if len(text) > LINE
               else f"nobody on the page has the label {say['to'][:20]!r}" if not to
               else "a whisper is for one" if how == "whisper" and to == "all"
               else "no note can be left here" if how == "note" and not self.m["can"]["note"]
               else "it was to be said on arrival, and the walk has no target" if say["when"].lower() == "there" and want and not self.target()
               else f"you have asked {asked} times without an answer" if asks and how != "note" and asked >= ASKS
               else None)
        if why:
            return self.leave_out("say", why)
        return {"do": "say", "to": to, "how": how, "when": say["when"].lower() if want else "now", "text": text, "asks": asks,
                "answers": line and line["id"]}

    def target(self):
        return self.means(self.answer["want"]["target"], "person", "thing")

    def go(self, say):
        """`say` is the act that the line came to, or None: a walk that is done by words needs them."""
        want = self.answer["want"]
        if not want:
            return None
        to, until, state = self.target(), want["done_when"].lower(), None
        if not to:
            return self.leave_out("want", f"nothing on the page has the label {want['target'][:20]!r}")
        if until in ("said", "they answer") and not say:
            return self.leave_out("want", "its line was left out" if self.answer["say"] else "there is no line to say there")
        to_them = say and to["kind"] == "person" and say["to"] in (to["name"], "all")
        if until == "they answer" and not (to_them and say["asks"]):
            until = "said"                                   # nobody was asked who could answer there
        if until == "said" and not (to_them and say["when"] == "there"):
            until = "there"                                  # by then it has been said, or it is for somebody else
        if until == "state":
            name, _, value = (x.strip() for x in (want["state"] or "").partition("="))
            name = next((s for s in self.m["can"]["states"] if s.lower() == name.lower()), None)
            until, state = ("state", f"{name}={value}") if name and value else ("there", None)
        return {"do": "go", "goal": self.named(want["goal"])[:LINE] or f"go to {to['name']}", "to": to["name"], "thing": to["kind"] == "thing",
                "until": until, "state": state, "minutes": want["minutes"] if 1 <= want["minutes"] <= DAY else HALF_HOUR}

    def later(self):
        later = self.answer["later"]
        if not later:
            return None
        if not later["what"]:
            return self.leave_out("later", "it doesn't say what")
        minutes, near = later["after_minutes"], self.means(later["when_near"], "person").get("name")
        if not (minutes and 1 <= minutes <= DAY):
            minutes = None if near else HOUR
        return {"do": "later", "what": self.named(later["what"])[:LINE], "at": minutes and self.m["now"] + 60 * minutes, "when_near": near}

    def keep(self):
        for n, kept in enumerate(self.answer["keep"], 1):
            if n > MOST_KEPT or not kept["what"]:
                self.leave_out("keep", f"{MOST_KEPT} things at most" if n > MOST_KEPT else "it doesn't say what")
                continue
            about, line = self.means(kept["about"], "person", "thing"), self.heard(kept["from"])
            who = about.get("name") if about.get("kind") == "person" else None
            # Told is what stands in a line of theirs. Anything else is a thought of its own, whatever the answer calls it.
            told = kept["kind"].lower() == "told" and line and who in (None, line["who"])
            # A whisper stays one. What is told points at its line, and that says how it was said. Of a thought the text alone
            # is kept, so there the text says it, also when the answer doesn't name its source.
            sources = [line] if line else [w for w in self.m["words"] if w["who"] == who and not mine(w)]
            secret = "whispered: " if not told and any(w["how"] == "whisper" for w in sources) else ""
            yield {"do": "keep", "what_kind": "told" if told else "lesson",
                   "about": about.get("name") or ("here" if kept["about"].lower() == "here" else "me"),
                   "what": (secret + self.named(kept["what"]))[:KEPT], "from": line and line["id"]}

    def ends(self):
        goals = {g["id"]: g for g in self.m["goals"] if g["open"]}
        for end in self.answer["ends"]:
            goal, line, how = goals.get(self.means(end["goal"], "goal").get("id")), self.heard(end["line"]), end["how"].lower()
            if not goal:
                self.leave_out("ends", f"no open goal has the label {end['goal'][:20]!r}")
                continue
            words = line and line["who"] == goal["to"] and line["at"] > goal["began"]
            body = goal["thing"] and any(r["how"].startswith("done") for r in goal["reports"])
            if how == "done" and not (words or body or goal["until"] == "told"):      # "told": only the Mind can judge it
                self.leave_out("ends", f"{end['goal'][:20]} stays open: no line of theirs since it began shows that it is done")
                continue
            yield {"do": "end", "goal": goal["id"], "how": how, "word": line["id"] if words else None}

    def look(self):
        look = self.answer["look"]
        if not look:
            return None
        if not look["what_for"] or self.m["found"] and look["where"].lower() != "outside":
            return self.leave_out("look", "you have looked once already" if look["what_for"] else "it doesn't say what for")
        return {"do": "look", "what_for": self.named(look["what_for"])[:LINE], "where": look["where"].lower()}


def check(answer, page, moment, second=False):
    """The VERDICT on one answer (_v2_shapes.py). With `second` nobody is asked again: a full turn takes over."""
    verdict = {"acts": [], "left_out": [], "ask_again": None, "full_turn": None}

    def refused(why, left_out=()):
        return {**verdict, "left_out": list(left_out), "full_turn" if second else "ask_again": why}

    if isinstance(answer, str):
        try:
            answer = json.loads(answer[answer.find("{"):answer.rfind("}") + 1])
        except ValueError:
            pass
    answer = tidy(answer)
    fault = misfit(answer, form())
    if fault:
        return refused(f"it isn't in the form: {fault}")
    parts = _Parts(answer, page["labels"], moment)
    say = parts.say()
    go = parts.go(say)
    acts = [a for a in (say, *parts.ends(), go, *parts.keep(), parts.later(), parts.look()) if a]
    more = parts.named(answer["more"]) if (answer["more"] or "").lower() not in NO else None
    outside = next((a for a in acts if a["do"] == "look" and a["where"] == "outside"), None)
    if outside:                        # needs tools, as long work does
        acts.remove(outside)
        more = "; ".join(filter(None, (more, f"look this up outside: {outside['what_for']}")))
    faults = "; ".join(f"{x['part']}: {x['why']}" for x in parts.left_out)
    unheard = waiting(moment["words"]) and any(x["part"] == "say" for x in parts.left_out)
    if not more and (unheard or parts.left_out and not acts):
        return refused(faults + "; and somebody waits for your words" * bool(unheard), parts.left_out)
    return {**verdict, "acts": acts, "left_out": parts.left_out, "full_turn": more}
