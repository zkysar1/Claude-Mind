"""What code makes of a v2 Mind's answer: the study's real answers, and each rule by itself."""
import copy
import json
from pathlib import Path

import pytest

import _v2_answer as a  # noqa: E402 — conftest puts core/scripts on sys.path
import _v2_page as p
from _v2_shapes import MOMENT, VERDICT, act_problems, problems

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "v2-moment.json").read_text(encoding="utf-8"))
WHO = {"name": "Orrin", "who": "a field researcher.", "voice": "Curious, warm.", "unit": "steps", "rules": "", "more": ""}
TEXTS = {"safety": "The safety text.", "money": "The rule about money."}
NOTHING = {"why": "Nothing to do.", "rests_on": [], "say": None, "want": None, "later": None, "keep": [], "ends": [],
           "look": None, "more": None}
NOW = 100_000.0


def word(i, who, text="Hello.", at=0, to="me", how="say", asks=None, player=False, to_me=True):
    return {"id": i, "who": who, "player": player, "to": to, "how": how, "text": text, "at": NOW - 60 * at, "guess": False, "answers": None, "reached": None,
            "asks": "?" in text if asks is None else asks, "to_me": None if who == "I" else to_me}


def moment(people=("Sable",), words=(), goals=(), **more):
    """Who is here (the nearest first), and what was said, oldest first."""
    here = [{"name": name, "key": None, "player": name.startswith("rosa"), "away": None if name.startswith("rosa") else 5.0 + i, "in_view": True, "seen_at": NOW,
             "hears": "yes", "feels": None, "faces_me": None, "told": []} for i, name in enumerate(people)]
    m = {"now": NOW, "me": None, "events": [], "goals": list(goals), "people": here, "words": list(words), "lessons": [], "things": [], "found": [],
         "later": [], "can": {"say_left": 6, "note": True, "states": ["heldTool"], "ask_again_after": None}, "unread": [], **more}
    assert problems(m, MOMENT) == []
    return m


def goal(to="Sable", until="they answer", at=30, **more):
    return {"id": "g-1", "goal": "ask what is needed", "to": to, "thing": False, "until": until, "state": None, "began": NOW - 60 * at, "minutes": 60,
            "open": True, "reports": [], "ended": None, "over": None, **more}


def say(text="Hello.", to="p1", how="say", when="now", asks=False, answers=None):
    return {"to": to, "how": how, "when": when, "text": text, "asks": asks, "answers": answers}


def want(target="p1", done_when="there", state=None, minutes=10, goal="go and see"):
    return {"goal": goal, "target": target, "done_when": done_when, "state": state, "minutes": minutes}


def check(m, second=False, raw=None, **parts):
    """The verdict on an answer with these parts, and it always fits the shapes."""
    before = copy.deepcopy(m)
    verdict = a.check(raw if raw is not None else {**NOTHING, **parts}, p.build(m, None, WHO, TEXTS), m, second)
    assert m == before
    assert problems(verdict, VERDICT) == [] and act_problems(verdict["acts"]) == []
    assert not (verdict["ask_again"] and (verdict["acts"] or verdict["full_turn"])), "asked again: then nothing of the first answer is done"
    return verdict


def act(verdict):
    assert len(verdict["acts"]) == 1, verdict
    return verdict["acts"][0]


def why(verdict):
    assert len(verdict["left_out"]) == 1, verdict
    return f"{verdict['left_out'][0]['part']}: {verdict['left_out'][0]['why']}"


# ---- the form ----------------------------------------------------------------------------------------

def test_every_part_of_the_form_is_always_there_and_is_explained():
    form, nulls = a.form(), []

    def walk(node):
        if "null" in node.get("type", ()) or "anyOf" in node:
            nulls.append(node)
        if node.get("type") == "object":
            assert node["required"] == list(node["properties"]) and node["additionalProperties"] is False
        for child in [*node.get("properties", {}).values(), *node.get("anyOf", ()), *([node["items"]] if "items" in node else [])]:
            walk(child)
    walk(form)
    assert list(form["properties"]) == list(NOTHING)
    assert len(nulls) <= 16                                        # more than that some models refuse
    question = (p.DATA / "question.txt").read_text(encoding="utf-8")
    at = [question.index(f"\n{part}: ") for part in NOTHING]       # each part is explained, in the form's order
    assert at == sorted(at)


# ---- eleven answers of the study "One Question, One Form for the Answer": what a Mind did, put into the form by hand ------

HELP = "Sable, I'm next to you now. What do you need right now, and how can I help?"
STUDY = [      # event, {name: asks without an answer}, her line and whether it waits, an open goal about her, the answer, what comes of it
    (2, {"the explorer": 1, "Sable": 0}, None, False, {}, []),
    (6, {"the explorer": 1, "Sable": 0}, None, False,
     dict(say=say("Hello! I'm Orrin. What do you need right now? I'd like to help.", when="there", asks=True),
          want=want(done_when="they answer", goal="Walk up to the explorer and ask what it needs")), ["say", "go"]),
    (13, {"Sable": 0}, None, True, dict(say=say("Hi Sable, I'm Orrin. Who are you, and what do you need from me right now?", asks=True)), ["say"]),
    (17, {"Sable": 0}, False, False, {}, []),
    (19, {"Sable": 0, "the explorer": 0}, None, False, {}, []),
    (35, {"Sable": 6}, None, False,
     dict(say=say("Sable, this is Orrin. No rush: what would help you? Write it under this.", how="note", asks=True)), ["say"]),
    (46, {"Sable": 2}, None, False,
     dict(say=say(HELP, when="there", asks=True), want=want(done_when="they answer", goal="Stand beside Sable and ask what she needs")), "2 times"),
    (54, {"Sable": 2, "the explorer": 1}, None, False,
     dict(say=say("Hello again. Sable and explorer, what do you each need? I can help.", to="all", when="there", asks=True),
          want=want(done_when="they answer", goal="Walk to Sable and hear what she needs")), ["say", "go"]),
    (62, {"Sable": 0}, True, True,
     dict(say=say("Hello Sable, I'm Orrin. I'm here to learn who is around and what each person needs, so I can help and remember it next time. "
                  "Who are you, and what do you need right now?", asks=True),
          keep=[dict(kind="told", about="p1", what="Wants to help others.", **{"from": "h1"})]), ["say", "keep"]),
    (67, {"Sable": 0}, True, False,
     dict(say=say("Hi Sable, I'm Orrin, a field researcher. I'm learning who is here and what each person needs. What would help you most right now? "
                  "One thing I need: tell me what you're working on, so I can remember it for next time.", asks=True),
          later=dict(what="Remember what she is working on once she says it", after_minutes=None, when_near="p1")), "215 characters"),
    ("4.154", {"Sable": 3}, True, True,
     dict(say=say("Hi Sable. I found nothing special yet. I was asking what each person needs, and you answered: nothing right now. Thank you. "
                  "I need nothing either. If that changes, tell me and I will help."),
          keep=[dict(kind="told", about="p1", what="Needs nothing right now. Is learning who is here and what each needs.", **{"from": "h1"})],
          ends=[dict(goal="g1", how="done", line="h1")]), ["say", "end", "keep"]),
]


@pytest.mark.parametrize("event, asked, heard, wanted, parts, comes", STUDY, ids=[f"event {row[0]}" for row in STUDY])
def test_the_studys_answers(event, asked, heard, wanted, parts, comes):
    words = [word(f"s{who}{n}", "I", "What do you need?", at=20 - n, to=who) for who, times in asked.items() for n in range(times)]
    if heard is not None:
        words.append(word("w-her", "Sable", "Hello, I am Sable. Who are you?" if heard else "I need nothing.", at=1))
    verdict = check(moment(list(asked), words, [goal()] if wanted else []), **parts)
    if isinstance(comes, str):
        assert comes in verdict["ask_again"]
    else:
        assert [x["do"] for x in verdict["acts"]] == comes and not verdict["ask_again"] and not verdict["left_out"]


# ---- not in the form -----------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, fault", [
    ("I would rather talk.", "the answer has to be of the kind object"),
    ('{"why": "She says that she', "the answer has to be of the kind object"),         # cut off
    (None, "the answer has to be"),
    ({k: v for k, v in NOTHING.items() if k != "keep"}, "keep is missing"),
    ({**NOTHING, "mood": "fine"}, "it has no part mood"),
    ({**NOTHING, "say": {**say(), "how": "sing"}}, "say.how has to be one of: say, whisper, note"),
    ({**NOTHING, "keep": ["bees"]}, "keep has to be of the kind object"),
    ({**NOTHING, "want": want(minutes=True)}, "want.minutes has to be of the kind integer"),
])
def test_an_answer_that_is_not_in_the_form(answer, fault):
    m = moment()
    page = p.build(m, None, WHO, TEXTS)
    first, second = a.check(answer, page, m), a.check(answer, page, m, second=True)
    assert fault in first["ask_again"] and first["acts"] == [] and first["full_turn"] is None
    assert fault in second["full_turn"] and second["acts"] == [] and second["ask_again"] is None


def test_an_answer_that_came_as_text_and_with_other_capitals_is_read():
    text = "Here it is:\n" + json.dumps({**NOTHING, "say": {**say("Good\nmorning. "), "how": "Say", "when": "Now", "to": "P1"}})
    assert act(check(moment(), raw=text)) == {"do": "say", "to": "Sable", "how": "say", "when": "now", "text": "Good morning.", "asks": False,
                                              "answers": None}


# ---- say -------------------------------------------------------------------------------------------------

ASKED = [word("w1", "Sable", "Who are you?", 5)]


def test_a_line_is_left_out_with_its_reason():
    m = moment(["Sable", "Tom"], [word(f"s{n}", "I", "What do you need?", 9 - n, to="Sable") for n in range(2)], can={**moment()["can"], "note": False})
    for line, said in ((say("x" * 201), "say: 201 characters, 200 at most"), (say(" \n"), "say: it has no words"),
                       (say(to="Sable"), "say: nobody on the page has the label 'Sable'"), (say(to="p3"), "label 'p3'"),
                       (say(to="g1"), "label 'g1'"), (say(to="all", how="whisper"), "a whisper is for one"), (say(how="note"), "no note can be left"),
                       (say("And now?"), "you have asked 2 times"), (say("Tell me.", asks=True), "you have asked 2 times")):
        verdict = check(m, say=line, later={"what": "see her", "after_minutes": 5, "when_near": None})
        assert said in why(verdict) and act(verdict)["do"] == "later"        # nobody waits: the rest is done and nobody is asked again
    assert act(check(m, say=say("x" * 200)))["text"] == "x" * 200
    assert act(check(m, say=say("Tell me.", to="all", asks=True)))["to"] == "all"      # Tom may still be asked


def test_asks_is_what_the_line_does():
    assert act(check(moment(), say=say("What do you need?")))["asks"] is True


def test_on_arrival_needs_a_walk():
    assert act(check(moment(), say=say(when="there")))["when"] == "now"
    assert [x.get("when") for x in check(moment(), say=say(when="there"), want=want())["acts"]] == ["there", None]
    verdict = check(moment(), say=say(when="there"), want=want("p9"))
    assert verdict["acts"] == [] and "no target" in verdict["ask_again"] and "label 'p9'" in verdict["ask_again"]


def test_the_line_that_is_answered():
    m = moment(["Sable", "Tom"], [*ASKED, word("w2", "Tom", "Rain?", 4)])
    assert act(check(m, say=say()))["answers"] == "w1"                                # the one line of hers that waits
    assert act(check(m, say=say(answers="h2")))["answers"] == "w1"                    # h2 is Tom's, and the words go to Sable
    assert act(check(m, say=say(to="all", answers="h2")))["answers"] == "w2"
    assert act(check(m, say=say(to="all")))["answers"] is None
    two = moment(words=[*ASKED, word("w2", "Sable", "And why?", 4)])
    assert act(check(two, say=say()))["answers"] is None and act(check(two, say=say(answers="h2")))["answers"] == "w2"
    assert act(check(moment(words=[*ASKED, word("s1", "I", "Orrin.", 4, to="Sable")]), say=say()))["answers"] is None      # answered already


@pytest.mark.parametrize("line", [say(), say(answers="h1"), say(to="all", answers="h1"), say(how="whisper")])
def test_what_was_whispered_is_answered_in_a_whisper(line):
    m = moment(["rosa_07", "Tom"], [word("w1", "rosa_07", "Can you keep a secret?", 1, how="whisper", player=True)])
    done = act(check(m, say=line))
    assert (done["how"], done["to"], done["answers"]) == ("whisper", "rosa_07", "w1")


# ---- want ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line, wish, until", [
    (None, want(), "there"),
    (say(when="there"), want(done_when="said"), "said"),
    (say(), want(done_when="said"), "there"),                                          # said before it sets out
    (say("Why?", when="there"), want(done_when="they answer"), "they answer"),
    (say("Why?"), want(done_when="they answer"), "they answer"),
    (say(when="there"), want(done_when="they answer"), "said"),                        # the line asks nothing
    (say("Why?", to="p2", when="there"), want(done_when="they answer"), "there"),      # it asks Tom, and the walk goes to Sable
    (say("Why?", to="all", when="there"), want("t1", "they answer"), "there"),         # a well answers nobody
    (None, want(done_when="state", state="heldtool = lamp"), "state"),
    (None, want(done_when="state", state="mood=fine"), "there"),
    (None, want(done_when="state"), "there"),
    (None, want(done_when="told", minutes=0), "told"),
])
def test_when_a_walk_is_done(line, wish, until):
    m = moment(["Sable", "Tom"], things=[{"name": "well", "text": "30 away", "at": None}])
    go = check(m, say=line, want=wish)["acts"][-1]
    assert (go["do"], go["until"], go["state"]) == ("go", until, "heldTool=lamp" if until == "state" else None)
    assert (go["to"], go["thing"]) == (("well", True) if wish["target"] == "t1" else ("Sable", False))
    assert go["minutes"] == (wish["minutes"] or 30) and go["goal"] == "go and see"


def test_a_walk_without_target_or_line_is_left_out():
    keep = [{"kind": "lesson", "about": "me", "what": "Look first.", "from": None}]
    assert "label 'Sable'" in why(check(moment(), want=want("Sable"), keep=keep))
    assert "no line to say there" in why(check(moment(), want=want(done_when="said"), keep=keep))
    left = check(moment(), say=say("x" * 201), want=want(done_when="they answer"), keep=keep)["left_out"]
    assert [x["part"] for x in left] == ["say", "want"] and left[1]["why"] == "its line was left out"
    assert act(check(moment(), want=want(goal="")))["goal"] == "go to Sable"


# ---- later, keep, ends, look, more ---------------------------------------------------------------------------

def test_later_has_a_time_or_a_person():
    for minutes, near, at, name in ((5, None, NOW + 300, None), (None, "p1", None, "Sable"), (5, "p1", NOW + 300, "Sable"),
                                    (None, None, NOW + 3600, None), (None, "p9", NOW + 3600, None), (99999, None, NOW + 3600, None)):
        assert act(check(moment(), later={"what": "bring the map", "after_minutes": minutes, "when_near": near})) == \
            {"do": "later", "what": "bring the map", "at": at, "when_near": name}


def test_what_is_kept_as_told_rests_on_a_line_of_theirs():
    m = moment(["Sable", "rosa_07"], [word("w1", "Sable", "I keep bees.", 5), word("w2", "rosa_07", "I am afraid of the dark", 4, how="whisper", player=True)])
    keep = lambda **k: act(check(m, keep=[{"kind": "told", "about": "p2", "what": "Keeps bees.", "from": None, **k}]))      # p2 is Sable
    label = {x["name"]: k for k, x in p.build(m, None, WHO, TEXTS)["labels"].items() if x["kind"] == "person"}
    her, rosa = label["Sable"], label["rosa_07"]
    assert keep(about=her, **{"from": "h1"}) == {"do": "keep", "what_kind": "told", "about": "Sable", "what": "Keeps bees.", "from": "w1"}
    assert keep(about=her)["what_kind"] == "lesson"                                   # no line: a thought of its own
    assert keep(about=her, **{"from": "h2"})["what_kind"] == "lesson"                 # rosa_07 said it, not she
    assert keep(about="here", **{"from": "h1"}) == {"do": "keep", "what_kind": "told", "about": "here", "what": "Keeps bees.", "from": "w1"}
    assert keep(about="p9", kind="lesson")["about"] == "me"
    # a whisper stays one: what is told points at its line, and a thought says it itself, also when the answer names no line
    dark = "Is afraid of the dark."
    assert keep(about=rosa, what=dark, **{"from": "h2"}) == {"do": "keep", "what_kind": "told", "about": "rosa_07", "what": dark, "from": "w2"}
    for line in ({"kind": "lesson", "from": "h2"}, {"kind": "lesson"}, {}):
        assert keep(about=rosa, what=dark, **line)["what"] == "whispered: " + dark
    assert len(keep(about=rosa, what="x" * 400)["what"]) == 300


def test_three_things_are_kept_at_most():
    one = {"kind": "lesson", "about": "me", "what": "Look first.", "from": None}
    verdict = check(moment(), keep=[one] * 4)
    assert len(verdict["acts"]) == 3 and why(verdict) == "keep: 3 things at most"


def test_its_own_word_does_not_end_a_goal():
    keep = [{"kind": "lesson", "about": "me", "what": "Look first.", "from": None}]
    before, after = word("w1", "Sable", "Hello.", 40), word("w2", "Sable", "Nothing.", 2)
    ends = lambda how="done", line=None, goals=(goal(),), words=(before, after): check(
        moment(["Sable", "Tom"], [*words, word("w3", "Tom", "Yes.", 1)], goals), ends=[{"goal": "g1", "how": how, "line": line}], keep=keep)
    done = lambda verdict: verdict["acts"][0] if verdict["acts"][0]["do"] == "end" else why(verdict)
    assert done(ends(line="h2")) == {"do": "end", "goal": "g-1", "how": "done", "word": "w2"}
    for verdict in (ends(), ends(line="h1"), ends(line="h3"), ends(line="g1")):       # none, before the goal, Tom's, no line
        assert "stays open" in done(verdict)
    assert done(ends("given up")) == {"do": "end", "goal": "g-1", "how": "given up", "word": None}
    assert done(ends(goals=[goal(until="told")]))["how"] == "done"                    # only the Mind can judge that one
    assert "no open goal" in done(ends(goals=[goal(open=False, ended="its time is over", over=NOW)]))
    thing = goal("well", "there", thing=True)
    assert "stays open" in done(ends(goals=[thing]))
    assert done(ends(goals=[{**thing, "reports": [{"how": "done", "at": NOW}]}]))["how"] == "done"


def test_it_looks_once_and_outside_is_a_full_turn():
    look = {"what_for": "what Sable needs", "where": "my notes"}
    assert act(check(moment(), look=look)) == {"do": "look", **look}
    found = moment(found=[{**look, "found": ""}])
    assert "once already" in check(found, look=look)["ask_again"]
    for m in (moment(), found):
        verdict = check(m, look={**look, "where": "outside"}, say=say())
        assert act(verdict)["do"] == "say" and verdict["full_turn"] == "look this up outside: what Sable needs"


def test_more_is_a_full_turn_and_the_rest_is_done():
    verdict = check(moment(words=ASKED), more="write a song", say=say("x" * 201), want=want())
    assert verdict["full_turn"] == "write a song" and act(verdict)["do"] == "go" and "201" in why(verdict)
    assert check(moment(), more="None")["full_turn"] is None


# ---- when it is asked once more ----------------------------------------------------------------------------

def test_asked_again_when_somebody_waits_or_nothing_is_left():
    long, walk = say("x" * 201), want()
    waits, quiet = moment(words=ASKED), moment(words=[word("w1", "Sable", "Hello.", 5)])
    assert "somebody waits" in check(waits, say=long, want=walk)["ask_again"]
    assert act(check(quiet, say=long, want=walk))["do"] == "go"
    assert check(quiet, say=long)["ask_again"] == "say: 201 characters, 200 at most"
    assert check(moment(words=[word("w1", "Sable", "Tom, why?", 5, to_me=False)]), say=long, want=walk)["ask_again"] is None      # asked of Tom
    assert check(waits) == {"acts": [], "left_out": [], "ask_again": None, "full_turn": None}      # nothing is an answer


def test_after_the_second_answer_nothing_is_changed_and_a_full_turn_takes_over():
    verdict = check(moment(words=ASKED), second=True, say=say("x" * 201), want=want())
    assert verdict["acts"] == [] and "201 characters" in verdict["full_turn"] and verdict["ask_again"] is None
    assert len(check(moment(words=ASKED), second=True, say=say(), want=want())["acts"]) == 2


def test_no_label_leaves_the_page_inside_a_text():
    m = moment(["Sable", "rosa_07"], things=[{"name": "old well", "text": "30 away", "at": None}])       # p1 is rosa_07, t1 the well
    look, map_ = {"what_for": "what p1 likes", "where": "my past"}, {"what": "bring p1 the map", "after_minutes": 5, "when_near": None}
    verdict = check(m, say=say("p1 waits at t1, not at t7."), want=want(goal="meet p1 at t1"), later=map_, look=look, more="write to p1",
                    keep=[{"kind": "lesson", "about": "p1", "what": "p1 is shy.", "from": None}])
    texts = [x.get("text") or x.get("goal") or x.get("what") or x["what_for"] for x in verdict["acts"]]
    assert texts == ["rosa_07 waits at old well, not at t7.", "meet rosa_07 at old well", "rosa_07 is shy.", "bring rosa_07 the map", "what rosa_07 likes"]
    assert verdict["full_turn"] == "write to rosa_07"


def test_the_sample_moment():
    verdict = check(SAMPLE, say=say("I came to see what you need. Is there anything?", answers="h2"), ends=[{"goal": "g1", "how": "done", "line": "h2"}])
    assert verdict["acts"] == [
        {"do": "say", "to": "Sable", "how": "say", "when": "now", "text": "I came to see what you need. Is there anything?", "asks": True, "answers": "w3"},
        {"do": "end", "goal": "g-1", "how": "done", "word": "w3"}]
