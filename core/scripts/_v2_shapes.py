#!/usr/bin/env python3
"""The shapes that the parts of v2 hand to each other. One place, so that no part guesses.

v2 is one program that stands in the Mind's usual session as one long tool call (v2-run.sh). It waits without a model,
asks one small question when something is told to the Mind, checks the answer and carries it out.

  _v2_run.py    the round: wait, ask, limits, record, stop, the door to a full turn   (knows no store and no page)
  _v2_state.py  the senses, the stores and the acts                                   (knows no model and no page)
  _v2_page.py   the page, from a moment                                               (knows no store and no model)
  _v2_answer.py the form of the answer and its checks                                 (knows no store and no model)

  raw --State.take--> events --State.moment--> moment --page.build--> page --(model)--> answer
      --answer.check--> verdict --State.carry_out--> results

All times are seconds since 1970 (float). A name is what the character calls somebody; an id is what a store calls a
record. A label (p1, h2) exists on one page only and never leaves _v2_page.py and _v2_answer.py.
"""

# What somebody or something told the Mind. `State.take` returns these, oldest first; an empty list means nobody asks.
EVENT = {
    "kind": ("heard", "goal", "came", "went", "danger", "change", "seen", "feeling", "clock", "start"),
    "at": float,
    "who": (str, None),       # whom it is about, by name
    "thing": (str, None),     # or which thing
    "text": (str, None),      # the words, for a page: what was said, what changed ("open, was shut"), what was found
    "urgent": bool,           # the body called it urgent
    "word": (str, None),      # for "heard": the id of the line in `words`
}
WORD = {
    "id": str,
    "who": str,               # a name, or "I"
    "player": bool,           # a person wrote it (never true for "I")
    "to": str,                # a name, "all" or "me"
    "how": ("say", "whisper", "shout", "note"),
    "text": str,
    "at": float,
    "asks": bool,             # I: as the answer said it. Others: the line holds a question mark
    "to_me": (bool, None),    # None: nobody knows
    "guess": bool,            # to_me is a guess of the engine
    "answers": (str, None),   # the id of the line it answers
    "reached": (int, None),   # I: how many characters heard it. None: nobody knows
}
GOAL = {
    "id": str,
    "goal": str,
    "to": str,                # a person's or a thing's name
    "thing": bool,
    "until": ("there", "said", "they answer", "state", "told"),
    "state": (str, None),     # name=value, for "state"
    "began": float,
    "minutes": int,           # how long it was given
    "open": bool,
    "reports": list,          # [{"how": "done, arrival only" | "stuck ..." | "failed ...", "at": float}], oldest first
    "ended": (str, None),     # what ended it, in words, when it isn't open
    "over": (float, None),    # and when
}
PERSON = {
    "name": str,
    "key": (str, None),       # the body's key for them, which stays when I hear their name. No page shows it
    "player": bool,
    "away": (float, None),    # None: not in view, or a player, for whom no distance is known
    "in_view": bool,
    "seen_at": (float, None), # when I last looked
    "hears": ("yes", "too far", "enough for now", "unknown"),
    "feels": (str, None),     # towards me
    "faces_me": (bool, None),
    "told": list,             # what they told me before, from the stores: [{"text": str, "at": float | None, "from": store}]
}
THING = {"name": str, "text": str, "at": (float, None)}      # text: what is known of it, "30 away; open"
LESSON = {"id": str, "text": str}
MOMENT = {
    "now": float,
    "me": (str, None),        # how I feel and how my body is, where that changed, in words
    "events": [EVENT],        # what is new since the last question, oldest first
    "goals": [GOAL],
    "people": [PERSON],
    "words": [WORD],          # of the last hour, and the last between me and each one here, however old; oldest first
    "lessons": [LESSON],      # up to three that fit
    "things": [THING],
    "found": list,            # what was looked up: [{"what_for": str, "where": str, "found": str}]
    "later": list,            # what I said I would do: [{"what": str, "at": float | None, "when_near": str | None}]
    "can": dict,              # {"say_left": int, "note": bool, "states": [str], "ask_again_after": float | None}
    "unread": list,           # the stores that couldn't be read, by name: they are named on the page
}
NOTHING_UNDER_WAY = "nothing is under way"    # so begins the text of the "clock" event when nothing happened and it is time to ask
# What the model's answer comes to, with names and ids in place of labels. `check` returns a VERDICT.
ACT = {
    "say": {"to": str, "how": ("say", "whisper", "note"), "when": ("now", "there"), "text": str, "asks": bool,
            "answers": (str, None)},
    "go": {"goal": str, "to": str, "thing": bool, "until": GOAL["until"], "state": (str, None), "minutes": int},
    "later": {"what": str, "at": (float, None), "when_near": (str, None)},
    "keep": {"what_kind": ("told", "lesson"), "about": str, "what": str, "from": (str, None)},   # from: a word's id
    "end": {"goal": str, "how": ("done", "given up"), "word": (str, None)},                      # goal: its id
    "look": {"what_for": str, "where": ("my past", "my notes", "outside")},
    "help": {"to": str, "word": str},     # say the help lines of the safety text, word for word, to whom wrote the line
}
VERDICT = {
    "acts": list,             # each {"do": a key of ACT, ...}, in the order in which they are carried out
    "left_out": list,         # [{"part": str, "why": str}]: the next page says so
    "ask_again": (str, None), # the fault in one line, for the second asking
    "full_turn": (str, None), # why this needs a full turn
}


def problems(value, shape, path=""):
    """What is wrong with `value`, as a list of lines. Empty when it fits. A key that no shape names is a fault, too."""
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            return [f"{path or 'value'}: not an object"]
        out = [f"{path}{k}: missing" for k in shape if k not in value] + [f"{path}{k}: unknown" for k in value if k not in shape]
        return out + [p for k in shape if k in value for p in problems(value[k], shape[k], f"{path}{k}.")]
    name = path.rstrip(".") or "value"
    if isinstance(shape, list):
        if not isinstance(value, list):
            return [f"{name}: not a list"]
        return [p for i, v in enumerate(value) for p in problems(v, shape[0], f"{name}[{i}].")]
    kinds = shape if isinstance(shape, tuple) else (shape,)
    for kind in kinds:
        if kind is None and value is None or isinstance(kind, str) and value == kind:
            return []
        if kind is float and isinstance(value, (int, float)) and not isinstance(value, bool):
            return []
        if isinstance(kind, type) and kind is not float and type(value) is kind:
            return []
    return [f"{name}: {value!r} is none of {', '.join(getattr(k, '__name__', repr(k)) for k in kinds)}"]


def act_problems(acts):
    out = []
    for i, act in enumerate(acts):
        do = act.get("do") if isinstance(act, dict) else None
        if do not in ACT:
            out.append(f"acts[{i}]: no such act {do!r}")
        else:
            out += problems({k: v for k, v in act.items() if k != "do"}, ACT[do], f"acts[{i}].")
    return out
