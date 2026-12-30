"""The state of v2 (_v2_state.py): the senses, the stores and the acts.

A stand-in takes the place of the scripts: it notes what it was asked and answers in the words of the real ones. The
inputs have the shape of recorded ones, with invented names: Orrin is the Mind, Sable a character, rosa_07 a player.
Whatever leaves State goes through take() or page() below, and both hold it against the contract (_v2_shapes.py).
"""
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _v2_state  # noqa: E402
from _v2_shapes import EVENT, MOMENT, act_problems, problems  # noqa: E402
from _v2_state import State  # noqa: E402

T0 = 1_800_000_000.0
NO_SAY = ("ERROR: aspire takes <ayoKey> <goal> and up to three --end <field>=<value>, and '--say' is none of these, "
          "so nothing was sent. Write the goal again without it.")
LIMIT = "refused: talk_limit - you have spoken as much as the home allows for now; speak again in about 240 s\nHTTP 429"
SAFETY = """# Companion safety

If somebody hints at it, stop your task and give the help lines on the card.

The help lines on the card, word for word:

- You don't have to go through this alone. / 你不必独自面对。
- If you're thinking about hurting yourself, please reach out to a person now. Here: call or text 100, or text HOME to 200200. Over there: call 300. Elsewhere: help.example. In immediate danger: call your local emergency number.
- 如果你有伤害自己的念头，请现在就联系可以提供帮助的人。这里：拨打 300。那里：拨打或发短信至 100。其他地区：请访问 help.example。如遇紧急危险，请立即拨打当地急救电话。

Do not say more than the card says.
"""


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Scripts:
    """The scripts of the body and of the framework. answers[command] replaces what a healthy one says."""

    def __init__(self):
        self.log_id = "bl-1"                                      # each run of the server has a log of its own
        self.asked, self.entries, self.answers = [], [], {
            "units": (0, "u-1 | character | Orrin (this is you) | orrin\nu-7 | character | Sable | sable\nu-9 | unit | well | the-well\n"
                         "root | unit | the yard | (none)\nTo speak to everyone else here, write the text to its file."),
            "say": (0, "spoken: say seq=2 heard_by=2\nHTTP 200"), "whisper": (0, "spoken: whisper seq=3 heard_by=1 private=yes\nHTTP 200"),
            "aspire": lambda args: (1, NO_SAY) if "--say" in args else (0, 'goals envelope:\n{"aspire":{"target":"x","placeable":true},"status":"staged"}\nHTTP 202'),
            "finding": (0, "POSTED taskKey=write HTTP 200\nLANDED fw_note (after ~3s)"),
            "reasoning-bank-read.sh": (0, "[]"), "experience-read.sh": (0, "[]"), "aspirations-read.sh": (0, "[]"),
            "character-record.sh": (0, '{"recorded": "learn", "wrote": "reasoning bank rb-2, journal", "diary": true}'),
            "experience-record.sh": (0, "exp-told"), "aspirations-update-goal.sh": (0, "{}"), "journal-append.sh": (0, "[journal-append] ok"),
            "log": self.page_of_log, "places": self.page_of_places, "read": self.text_of}
        self.near, self.been = {}, set()                          # what the body has seen: {ref: (name, kind, how far)}; and where it was
        self.texts = {}                                           # what stands in a thing: {unit key: text}

    def page_of_log(self, args):
        since = int(args[args.index("--since") + 1]) if self.log_id in args else 0
        kinds = {flag: {value for name, value in zip(args, args[1:]) if name == flag} for flag in ("--kind", "--not-kind")}
        rows = [e for e in self.entries if e["seq"] > since and e["kind"] not in kinds["--not-kind"] and e["kind"] in (kinds["--kind"] or {e["kind"]})]
        return 0, "\n".join(["BODY LOG for orrin (body-log/v0), %d entries: read" % len(rows), *map(json.dumps, rows),
                             "cursor=%d logId=%s more=false gap=none reset=false" % (max([since] + [e["seq"] for e in rows]), self.log_id)])

    def page_of_places(self, args):
        """One to a page: persons and things that it has seen here."""
        rows = [json.dumps({"ref": ref, "name": name, "type": kind, "at": [1, 0, 2], "inSight": away < 60, "visited": ref in self.been, "distance": away})
                for ref, (name, kind, away) in sorted(self.near.items())]
        n = int(args[2])
        return 0, "\n".join(["RECEIPT places ayoKey=orrin cursor=%d next=%s items=1 known=9 visited=0 sha256=0" % (n, n + 1 if n + 1 < len(rows) else "end"),
                             "PLACES your character has seen", 'ground {"cells":3}', *rows[n:n + 1]])

    def text_of(self, args):
        text, size = self.texts.get(args[1]), len(self.texts.get(args[1], "").encode("utf-8"))
        return (1, "refused: that unit is not a regular file") if text is None else (0, "RECEIPT read unit=%s name=well bytes=%d shown=%d truncated=no sha256=0\n"
                "----- begin well -----\n%s\n----- end well -----\n" % (args[1], size, size, text))

    def __call__(self, argv, stdin=None):
        script, args = argv[1].rsplit("/", 1)[-1], argv[2:]
        name = args[0] if script == "body.sh" else script
        self.asked.append((name, args[1:] if script == "body.sh" else args, stdin))
        answer = self.answers[name]
        return answer(args) if callable(answer) else answer

    def calls(self, name):
        return [args for asked, args, _ in self.asked if asked == name]


class Clock:
    at = T0

    def __call__(self):
        return self.at


@pytest.fixture
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(_v2_state, "_resolve_agent_name", lambda: "orrin")
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    return tmp_path


@pytest.fixture
def scripts():
    return Scripts()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def mind(place, scripts, clock):
    state = State(place, scripts, clock)
    state.open()
    take(state, {"from": "start", "data": None})
    return state


def take(state, *raw):
    events = state.take(list(raw))
    assert [p for e in events for p in problems(e, EVENT)] == []
    assert events == sorted(events, key=lambda e: e["at"])
    return events


def page(state, events=()):
    moment = state.moment(list(events))
    assert problems(moment, MOMENT) == []
    json.dumps(moment)
    return moment


def act(state, *acts):
    full = {"say": {"how": "say", "when": "now", "asks": False, "answers": None}, "end": {"how": "done", "word": None}, "later": {"at": None, "when_near": None},
            "go": {"thing": False, "until": "they answer", "state": None, "minutes": 30}, "keep": {"from": None}}
    acts = [{**full.get(a["do"], {}), **a} for a in acts]
    assert act_problems(acts) == []
    results = state.carry_out(acts)
    assert [r["do"] for r in results] == [a["do"] for a in acts]
    assert all(set(r) == {"do", "ok", "why", "seconds"} and r["ok"] == (r["why"] is None) for r in results)
    return results


def push(*entries):
    return {"from": "urgent", "data": {"envelopeVersion": 1, "kind": "urgent", "observation": {"urgentEvents": [
        {"urgentKind": e["kind"], "logId": "bl-1", "seq": e["seq"], "entry": e} for e in entries]}}}


def frame(kind="heartbeat", at=T0, **slices):
    return {"from": "observation", "data": {"envelopeVersion": 1, "externalClientRef": "orrin", "observedAt": iso(at), "kind": kind, "changedSlices": sorted(slices),
                                            "observation": {k if k == "earlierUnread" else k + "Perception": v for k, v in slices.items()}}}


def heard(seq, text, at=T0, player=True, how="say", to_me=True, **more):
    who = {"from": "rosa_07", "ref": "Player_7", "type": "player", "eventId": "7:%d" % seq} if player else {
        "from": "Sable", "ref": "sable", "type": "character", "eventId": "sable:%d" % seq}
    return {"seq": seq, "t": iso(at), "kind": "heard", **who, "channel": how, "text": text, "toMe": to_me, **({"urgent": True} if to_me else {}), **more}


def near(*refs, at=T0, kind="heartbeat", **slices):
    """A full frame: all who are in range stand in it, by their keys, persons and things."""
    return frame(kind, at=at, discovery={ref: {"touchCount": 0, "distanceStatus": "BUBBLE", "discovered": True} for ref in refs}, **slices)


def edge(seq, kind, at=T0, player=False):
    who = {"who": "rosa_07", "ref": "Player_7", "type": "player"} if player else {"who": "Sable", "ref": "sable", "type": "character"}
    return {"seq": seq, "t": iso(at), "kind": kind, **who}


def in_view(state):
    return {p["name"] for p in page(state)["people"] if p["in_view"]}


def went(seq, title, outcome="done", reason="arrival only", at=T0, **more):
    return {"seq": seq, "t": iso(at), "kind": "goal", "goal": "mind-aspire", "origin": "mind", "title": title, "outcome": outcome, "reason": reason,
            "urgent": True, **more}


def go(goal="ask Sable what she needs", **more):
    return {"do": "go", "goal": goal, "to": "Sable", **more}


def say(text, to="Sable", **more):
    return {"do": "say", "to": to, "text": text, **more}


# --- opening ---------------------------------------------------------------------------------------------


def test_an_empty_home_opens(place, scripts, clock):
    state = State(place, scripts, clock)
    state.open()
    assert [e["kind"] for e in take(state, {"from": "start", "data": None})] == ["start"]
    moment = page(state)
    assert (moment["goals"], moment["words"], moment["unread"], moment["me"]) == ([], [], [], None)
    assert [(p["name"], p["in_view"]) for p in moment["people"]] == [("Sable", False)]      # she is in this place, somewhere
    assert moment["can"] == {"say_left": 6, "note": True, "states": [], "ask_again_after": None}
    assert [t["name"] for t in moment["things"]] == ["well"]      # neither I nor a unit without a key
    assert state.next_time() == T0 + 120


def test_a_used_home_knows_all_of_it_again(place, scripts, clock, mind):
    take(mind, push(heard(1, "do you know the way?")), near("sable", goal={"nearbyCharacterGoals": [{"ayoKey": "sable", "distance": 6.5}]},
                                                            unit={"characterSummaries": [{"ayoKey": "sable", "name": "Sable", "isDead": False}]}))
    act(mind, say("Which way do you mean?", to="rosa_07", asks=True, answers="7:1"), go(), {"do": "later", "what": "bring the map", "when_near": "rosa_08"})
    before = page(mind)
    assert [(p["name"], p["in_view"], p["away"], p["hears"]) for p in before["people"]] == [("Sable", True, 6.5, "yes"), ("rosa_07", False, None, "unknown")]
    asked = len(scripts.asked)
    again = State(place, scripts, clock)
    again.open()
    assert page(again) == before
    assert again.next_time() == T0 + 1800
    assert "journal-append.sh" not in [name for name, _, _ in scripts.asked[asked:]]     # the same run, only opened again


def test_a_run_that_was_cut_off_gets_its_page_in_the_journal_when_the_next_begins(place, scripts, clock, mind):
    act(mind, say("Good evening."), go())
    clock.at += 7200
    again = State(place, scripts, clock)
    again.open()
    take(again, {"from": "start", "data": None})
    [(_, args, text)] = [asked for asked in scripts.asked if asked[0] == "journal-append.sh"]
    assert args == ["--block", "What I did", "--body-file", "-"]
    assert "cut off" in text and "I spoke with: Sable. I said 1 lines." in text and "ask Sable what she needs (nothing came back): still open" in text
    assert "Good evening" not in text
    again.close("stop")
    again.close("stop")
    assert len(scripts.calls("journal-append.sh")) == 2           # one for each run, however often it is closed


def test_a_store_that_cannot_be_read_is_named_and_the_rest_is_there(place, scripts, clock):
    scripts.answers["aspirations-read.sh"] = (1, "the daemon is away")
    scripts.answers["units"] = (1, "ERROR: no key")
    scripts.answers["reasoning-bank-read.sh"] = (0, "this is no JSON")
    scripts.entries = [heard(1, "hello?")]
    state = State(place, scripts, clock)
    state.open()
    events = take(state)
    assert [e["text"] for e in events] == ["hello?"]
    assert page(state, events)["unread"] == ["my list of goals", "my notes", "who and what is here"]


def test_what_todays_mind_wrote_is_read(place, scripts, clock, monkeypatch):
    monkeypatch.setattr(_v2_state, "environment", lambda home: "meadow")
    scripts.answers["reasoning-bank-read.sh"] = lambda args: (0, json.dumps([
        {"id": "rb-1", "title": "short", "content": "Walk over to Sable before you ask her.", "created": "2026-12-01T10:00:00", "status": "active", "environment": "meadow"},
        {"id": "rb-4", "title": "Sable is no name in a maze.", "status": "active", "environment": "maze"}, {"id": "rb-5", "title": "Sable means black.", "status": "active"},
        {"id": "rb-2", "title": "Bees sleep at night.", "status": "active"}, {"id": "rb-3", "title": "Ask Sable twice.", "status": "retired"}] if "kept-line" in args else []))
    scripts.answers["experience-read.sh"] = (0, json.dumps([{"id": "exp-1", "summary": "Sable told me: She keeps bees.", "created": "2026-12-01T10:00:00"},
                                                            {"id": "exp-2", "summary": "Answered the member", "created": "2026-12-01T10:00:00"}]))
    scripts.answers["aspirations-read.sh"] = lambda args: (0, json.dumps([{"id": "asp-1", "goals": [
        {"id": "g-1-1", "title": "Find out what Sable needs", "status": "pending", "created": "2026-12-26T10:00:00"}, {"id": "g-1-2", "title": "Sweep", "status": "pending", "recurring": True},
        {"id": "g-1-3", "title": "Reflect", "status": "pending", "skill": "/reflect"}, {"id": "g-1-4", "title": "Old", "status": "completed"}]}] if "world" in args else []))
    state = State(place, scripts, clock)
    state.open()
    moment = page(state, take(state, push(heard(1, "good morning", player=False))))
    assert [(g["id"], g["to"], g["until"]) for g in moment["goals"]] == [("g-1-1", "", "told")]     # nobody was sent for it
    assert [(l["id"], l["text"]) for l in moment["lessons"]] == [("rb-1", "Walk over to Sable before you ask her."), ("rb-5", "Sable means black.")]     # what it learnt in the maze isn't for here
    assert [t["text"] for t in moment["people"][0]["told"]] == ["She keeps bees."]
    scripts.answers["character-record.sh"] = (6, '{"recorded": false, "state": "waits", "detail": "an aspire of this goal is still open"}')
    assert act(state, {"do": "end", "goal": "g-1-1"})[0]["why"] == "an aspire of this goal is still open" and page(state)["goals"][0]["open"]
    scripts.answers["character-record.sh"] = (0, '{"recorded": "done", "goal_id": "g-1-1", "source": "world"}')
    assert act(state, {"do": "end", "goal": "g-1-1"})[0]["ok"] and page(state)["goals"][0]["open"] is False
    assert scripts.calls("character-record.sh")[-1] == ["--source", "world", "g-1-1", "done", "you judged it done"]


def test_the_name_under_which_others_see_me(mind, scripts):
    assert mind.shown_as == "Orrin"
    for rows, name in (("u-1 | character | orrin-b-r1 (this is you) | orrin", "orrin-b-r1"), ("u-7 | character | Sable | sable", None)):
        scripts.answers["units"] = (0, rows)
        act(mind, go("x", to="Nobody"))                           # a name it doesn't know: the list is read again
        assert mind.shown_as == name


def test_a_file_that_was_cut_off_in_a_line_loses_that_line_only(place, scripts, clock, mind):
    act(mind, say("One."), say("Two."))
    whole = mind.file.read_bytes()
    cut = whole[:whole.rindex(b"Two.") + 2]
    mind.file.write_bytes(cut)
    again = State(place, scripts, clock)
    again.open()
    assert [w["text"] for w in page(again)["words"]] == ["One."]
    act(again, say("Three."))
    third = State(place, scripts, clock)
    third.open()
    assert [w["text"] for w in page(third)["words"]] == ["One.", "Three."]
    assert mind.file.read_bytes().startswith(cut)                 # nothing that stood there was changed


# --- the senses ------------------------------------------------------------------------------------------


def test_the_same_line_comes_once_by_whichever_way(mind, scripts, clock):
    line = heard(5, "is anybody here?")
    chat = {"sender": "rosa_07", "text": "is anybody here?", "chatType": "SPEAK", "eventId": "7:5", "time": iso(T0)}
    [event] = take(mind, push(line))
    assert (event["kind"], event["who"], event["word"], event["urgent"]) == ("heard", "rosa_07", "7:5", True)
    scripts.entries = [line]
    clock.at += 100                                               # the log is read again, too
    assert take(mind, push(line)) == [] and take(mind, frame(communication={"heardChats": [chat]})) == [] and take(mind) == []
    assert len(page(mind)["words"]) == 1


def test_what_was_met_stays_met_after_a_new_start(place, scripts, clock, mind):
    line = heard(5, "is anybody here?")
    assert len(take(mind, push(line))) == 1
    unsaved = State(place, scripts, clock)                        # killed before ROUND came back: it is told again
    unsaved.open()
    assert len(take(unsaved, push(line))) == 1
    take(mind)
    saved = State(place, scripts, clock)
    saved.open()
    assert take(saved, push(line)) == []


def test_a_push_that_was_lost_is_found_in_the_log(mind, scripts, clock):
    scripts.entries = [heard(1, "hello?"), edge(2, "arrive")]
    assert take(mind) == []                                       # it was read when the home opened
    clock.at += 60
    assert [e["text"] for e in take(mind)] == ["hello?"]          # and who came is no event, but known
    assert in_view(mind) == {"Sable"}                             # a player's words can come from afar


def test_who_was_there_when_the_log_began_or_had_a_gap(place, scripts, clock):
    """The log tells who comes and who goes. The body is asked who is there where it can't know: at its beginning, and after a gap."""
    scripts.near = {"sable": ("Sable", "character", 9), "tarn": ("Tarn", "character", 28), "Player_7": ("rosa_07", "player", 5)}
    state = State(place, scripts, clock)
    state.open()
    assert in_view(state) == {"Sable", "rosa_07"} and len(scripts.calls("places")) == 3      # Tarn is seen, and too far off to be near
    scripts.entries = [edge(1, "leave", at=T0 + 1), edge(2, "arrive", at=T0 + 2), edge(3, "leave", at=T0 + 3)]
    clock.at += 60
    take(state)
    assert in_view(state) == {"rosa_07"} and len(scripts.calls("places")) == 3               # without a gap the log says it all
    scripts.near = {"sable": ("Sable", "character", 9)}
    scripts.answers["log"] = (0, "\n".join([json.dumps(edge(90, "arrive", at=T0 + 90)), json.dumps(edge(91, "leave", at=T0 + 91)),
                                            "cursor=91 logId=bl-1 more=false gap=4-89,lost=86 reset=false"]))
    clock.at += 60
    take(state)
    assert in_view(state) == {"Sable"}                            # what the body sees now is newer than each line of the log
    scripts.answers["places"] = (1, "ERROR: usage: body.sh units | read <unitKey>")
    scripts.answers["log"] = (0, "cursor=200 logId=bl-1 more=false gap=92-199,lost=108 reset=false")
    clock.at += 60
    assert take(state) == [] and in_view(state) == set() and page(state)["unread"] == []     # an older body can't say it: she may have gone since


@pytest.mark.parametrize("measured, told", [(9, 9), (40, None)])
def test_a_way_that_was_measured_before_somebody_came_is_not_told(place, scripts, clock, measured, told):
    scripts.near = {"sable": ("Sable", "character", measured)}
    state = State(place, scripts, clock)
    state.open()
    page(state)                                                   # my body has looked round
    scripts.entries = [edge(1, "arrive", at=T0 + 9)]
    clock.at += 10
    take(state, push(heard(2, "hello", at=clock.at)))
    assert [(p["in_view"], p["away"]) for p in page(state)["people"] if p["name"] == "Sable"] == [(True, told)]


def test_the_way_to_somebody_is_not_told_any_more_once_i_got_there(place, scripts, clock):
    """Else the page says "you are there" and "9 away" at once, and the Mind walks to them again before it says a word."""
    scripts.near = {"sable": ("Sable", "character", 9)}
    state = State(place, scripts, clock)
    state.open()
    far = lambda: [(p["in_view"], p["away"]) for p in page(state)["people"]]
    act(state, go())
    assert far() == [(True, 9)]
    clock.at += 20
    take(state, push(went(1, "ask Sable what she needs", at=clock.at)))
    assert far() == [(True, None)]


def test_who_came_is_still_here_for_the_next_call(place, scripts, clock, mind):
    scripts.entries = [edge(1, "arrive"), edge(2, "arrive", player=True)]
    clock.at += 60
    take(mind)
    act(mind)                                                     # a question, and its page keeps who was in view
    scripts.entries.append(edge(3, "leave", at=T0 + 61, player=True))
    clock.at += 60
    take(mind)
    take(mind)                                                    # what was met is written down when ROUND comes back
    again = State(place, scripts, clock)
    again.open()
    assert in_view(again) == {"Sable"} and len(scripts.calls("places")) == 2      # and nobody had to look again


def test_a_question_has_the_newest_look(mind, scripts, clock):
    clock.at += 10
    scripts.entries = [edge(1, "arrive", at=T0 + 9)]
    assert take(mind) == [] and in_view(mind) == set()            # nothing is new: a look now and then is enough
    take(mind, push(heard(2, "hello", at=clock.at)))
    assert in_view(mind) == {"Sable"}


def test_a_fault_while_it_looks_round_loses_no_line(place, scripts, clock):
    scripts.answers["places"] = (0, "something else")
    scripts.entries = [heard(1, "hello?")]
    state = State(place, scripts, clock)
    state.open()
    assert [e["text"] for e in take(state)] == ["hello?"] and page(state)["unread"] == ["what I just saw"]


def test_who_said_what_to_whom(mind):
    events = take(mind, push(heard(1, "hello there"), heard(2, "a secret, yes?", player=False, how="whisper"), heard(3, "perhaps you?", guess=True)),
                  {"from": "log", "data": "\n".join(["BODY LOG for orrin, 1 entries: read", json.dumps(heard(4, "(overheard nearby) not for you", to_me=False)),
                                                     "cursor=4 logId=bl-1 more=false gap=none reset=false"])})
    assert [e["word"] for e in events] == ["7:1", "sable:2", "7:3"]
    words = {w["id"]: w for w in page(mind, events)["words"]}
    assert [(w["who"], w["player"], w["how"], w["to"], w["to_me"], w["guess"], w["asks"]) for w in words.values()] == [
        ("rosa_07", True, "say", "me", True, False, False), ("Sable", False, "whisper", "me", True, False, True),
        ("rosa_07", True, "say", "me", True, True, True), ("rosa_07", True, "say", "all", False, False, False)]
    assert words["7:4"]["text"] == "not for you"


def test_a_frame_says_who_is_in_view_how_they_feel_and_how_i_am(mind, clock):
    sight = {"nearbyCharacterGoals": [{"ayoKey": "sable", "distance": 6.5, "unitKey": "u-7"}, {"ayoKey": "tarn", "distance": 80.0, "unitKey": "u-8"}]}
    everybody = {"characterSummaries": [{"ayoKey": k, "name": n, "isDead": False} for k, n in (("sable", "Sable"), ("tarn", "Tarn"))]}
    mood = lambda how: {"tomBeliefs": {"sable": {"perceivedDisposition": how, "perceivedNonVerbal": {"facingSelf": True}}}}
    me = lambda lonely, hand: {"emotional": {"loneliness": lonely, "dominantEmotion": "calm"}, "body": {"healthStatus": "FULL", "heldTool": hand}}
    assert take(mind, frame(goal={"nearbyCharacterGoals": sight["nearbyCharacterGoals"][:1]})) == [] and in_view(mind) == set()      # a goal is known from afar
    assert take(mind, near("sable", "the-well", goal=sight, unit=everybody, socialAwareness=mood("friendly"), **me(0.2, None))) == []    # it only restates the world
    [sable] = page(mind)["people"]                                # Tarn's goals are known, and Tarn is far away
    assert mind.things["well"]["near"] == "bubble"
    assert (sable["name"], sable["away"], sable["in_view"], sable["feels"], sable["faces_me"], sable["hears"]) == ("Sable", 6.5, True, "friendly", True, "yes")
    act(mind)
    [event] = take(mind, near(kind="change", goal=sight, socialAwareness=mood("wary"), **me(0.39, "lantern")))
    assert (event["kind"], event["who"], event["text"]) == ("feeling", "Sable", "wary to you, was friendly")
    moment = page(mind, [event])
    assert (moment["people"][0]["in_view"], moment["people"][0]["away"]) == (False, None)
    assert moment["me"] == "loneliness: 0.39 of 1, it was 0.20 of 1; in your hand: lantern, it was nothing"
    assert moment["can"]["states"] == ["healthStatus", "heldTool"]


def test_a_change_is_told_in_words_or_wakes_nobody(mind, scripts, clock):
    """The rows have the shape of recorded ones: each names its domain, and an update has the value from before."""
    def told(name, **row):
        clock.at += 1
        row = {"timeStamp": 1000 * clock.at, "action": "update", "domain": "attribute", "key": "open", "value": "false", **row}
        return [(e["who"], e["thing"], e["text"]) for e in take(mind, frame("change", at=clock.at, changes={name: row}))]
    assert told("well") == [(None, "well", "open is true now, it was false")]
    assert told("well", key="sign", value="dry") == [(None, "well", "sign changed, it was dry")]
    assert told("well", action="add", key="lit", value="true") == [(None, "well", "lit is true now")]
    for name, row in (("well", {"domain": "property", "key": "CFrame", "value": "47.0, 4.7, 5.2"}), ("well", {"domain": "tag", "key": None, "value": "x"}),
                      ("Sable", {"key": "contentment", "value": "0.93"}), ("Handle (2527)", {}), ("2353eaf6", {"domain": "unit", "action": "remove"})):
        assert told(name, **row) == []                            # the engine's own, a mood as a number, a limb, and what has no name here
    assert [(t["name"], t["text"]) for t in page(mind)["things"]] == [("well", "lit is true now")]
    reads = len(scripts.calls("units"))
    scripts.answers["units"] = (0, scripts.answers["units"][1] + "\nu-12 | unit | lamp | the-lamp\nu-13 | character | Tarn | tarn")
    whole = {"domain": "unit", "action": "add", "key": None}
    assert told("lamp", **whole) == [(None, "lamp", "is new here")] and told("Tarn", **whole) == [("Tarn", None, "is new here")]
    assert len(scripts.calls("units")) == reads + 1 and act(mind, go("look at it", to="lamp", thing=True))[0]["ok"]
    assert told("lamp", **{**whole, "action": "remove"}) == [(None, "lamp", "is gone")]


def test_a_change_that_the_body_has_no_answer_to(mind, scripts):
    """An older server only says that there was one. Today's names it without its value, and that stands in the log."""
    bare = {"seq": 5, "t": iso(T0), "kind": "uncovered-change", "reason": "a change no branch of the body tree covers", "wonderLimitMs": 30000, "urgent": True}
    assert take(mind, push(bare)) == []
    row = {"t": iso(T0), "kind": "change", "unit": "well", "action": "update", "domain": "attribute"}
    scripts.entries = [{**row, "seq": 40, "key": "open", "value": "true"}, {**row, "seq": 70, "key": "open", "value": "false"}, {**row, "seq": 72, "key": "sign", "value": "dry"}]
    named = {**bare, "seq": 71, "unit": "well", "action": "update", "domain": "attribute", "key": "open"}
    assert [(e["kind"], e["thing"], e["text"]) for e in take(mind, push(named))] == [("change", "well", "open is true now, it was false")]
    reads = len(scripts.calls("log"))
    assert take(mind, push({**named, "seq": 90, "domain": "property", "key": "CFrame"})) == [] and len(scripts.calls("log")) == reads
    scripts.answers["log"] = (1, "the body is away")
    assert [e["text"] for e in take(mind, push({**named, "seq": 91}))] == ["open changed"]


def test_danger_and_what_has_no_name(mind):
    [danger, fall, end] = take(mind, push({"seq": 1, "t": iso(T0), "kind": "danger", "who": "Gruk", "ref": "gruk", "type": "character", "level": "high", "distance": 9.5},
                                          {"seq": 2, "t": iso(T0 + 1), "kind": "fall", "height": 12}), frame("farewell", at=T0 + 2))
    assert (danger["kind"], danger["who"], danger["text"]) == ("danger", "Gruk", "high danger, 9.5 away")
    assert (fall["kind"], fall["text"]) == ("feeling", "fall: height 12")
    assert (end["thing"], end["urgent"]) == ("this place", True)


def test_a_frame_that_cannot_be_read_stops_nothing(mind):
    broken = {**heard(1, "?"), "text": None}
    events = take(mind, {"from": "observation", "data": {"observation": {"goalPerception": 7}}}, push(broken, heard(2, "hello")))
    assert [e["text"] for e in events] == ["hello"]
    assert page(mind)["unread"] == ["what I just saw"] and page(mind)["unread"] == []       # the next page says so, once


def test_what_somebody_says_after_they_wanted_to_be_forgotten_stays(clock, mind):
    clock.at, gone = clock.at + 9, []
    mind.forget = gone.append
    events = take(mind, push(heard(2, "forget me"), heard(4, "do you know me?", at=T0 + 9)),
                  {"from": "log", "data": '{"seq":3,"t":"%s","kind":"retract","ref":"Player_7","through":2}\ncursor=3 logId=bl-1 more=false' % iso(T0 + 1)})
    assert [w["text"] for w in page(mind)["words"]] == ["do you know me?"] and gone == [{"7:2": T0}]
    assert [e["text"] for e in events] == ["do you know me?"]          # what was taken back at once is no news any more


def test_somebody_who_asks_to_be_forgotten_is(place, scripts, clock, mind):
    gone = []
    mind.forget = lambda words: gone.append((words, "secret" in mind.file.read_text("utf-8")))
    take(mind, push(heard(1, "my secret"), heard(2, "hers", player=False), heard(3, "passed on: my secret", player=False, viaRef="Player_7")))
    take(mind, {"from": "log", "data": '{"seq":4,"t":"%s","kind":"retract","ref":"Player_7","through":3}\ncursor=4 logId=bl-1 more=false' % iso(T0)})
    assert [w["text"] for w in page(mind)["words"]] == ["hers"] and gone == [({"7:1": T0, "sable:3": T0}, True)]      # ROUND's files are first
    assert "secret" not in mind.file.read_text("utf-8")
    act(mind, say("Still here."))
    again = State(place, scripts, clock)
    again.open()
    assert [w["text"] for w in page(again)["words"]] == ["hers", "Still here."]


def test_a_line_that_comes_only_after_it_was_taken_back_is_forgotten_too(clock, mind):
    back = {"seq": 2, "t": iso(T0 + 1), "kind": "retract", "ref": "Player_7", "through": 1}
    clock.at += 9
    take(mind, push(back))                                              # the push of the line itself was lost, the log has both
    page_of_the_log = "\n".join(map(json.dumps, (heard(1, "my secret"), back))) + "\ncursor=2 logId=bl-1 more=false"
    assert take(mind, {"from": "log", "data": page_of_the_log}) == [] and page(mind)["words"] == [] and "secret" not in mind.file.read_text("utf-8")


def test_a_call_that_breaks_off_while_it_forgets_is_made_good_by_the_next(place, scripts, clock, mind):
    def broken(words):
        raise OSError("no room left")
    take(mind, push(heard(1, "my secret")))
    take(mind)                                                          # it is written down now
    scripts.entries, gone = [{"seq": 2, "t": iso(T0), "kind": "retract", "ref": "Player_7", "through": 1}], []
    for ends in (lambda state: state.take([]), lambda state: state.close("stop")):
        cut = State(place, scripts, clock, broken)
        cut.open()
        with pytest.raises(OSError):
            ends(cut)
        assert "secret" in mind.file.read_text("utf-8")
    for _ in range(2):                                                  # nothing is left to forget the second time
        again = State(place, scripts, clock, gone.append)
        again.open()
        again.close("stop")
    assert gone == [{"7:1": T0}] and "secret" not in mind.file.read_text("utf-8")


def test_a_player_who_came_as_a_key_gets_the_name_that_they_speak_under(place, scripts, clock):
    """The log has no name for a player who comes, only the key of their body. Their first line brings it, and then it stands everywhere."""
    state = State(place, scripts, clock)
    state.open()
    scripts.entries = [{**edge(1, "arrive", at=T0 + 1, player=True), "who": "Player_7"}]
    clock.at += 5
    take(state, push(heard(2, "hm", at=clock.at, player=False)))
    assert in_view(state) == {"Player_7"}
    act(state, say("Who are you?", to="Player_7", asks=True), go("ask them", to="Player_7"), {"do": "later", "what": "ask again", "when_near": "Player_7"})
    before = take(state, push(went(3, "ask them", at=clock.at)))
    clock.at += 5
    events = before + take(state, push(heard(4, "I am Rosa", at=clock.at)))      # the question about the walk was still open
    moment = page(state, events)
    assert [e["who"] for e in moment["events"]] == ["rosa_07", "rosa_07"] and in_view(state) == {"rosa_07"}
    assert {p["name"]: p["key"] for p in moment["people"]} == {"rosa_07": "Player_7", "Sable": "sable"}
    assert [w["to"] for w in moment["words"] if w["who"] == "I"] == [g["to"] for g in moment["goals"]] == [l["when_near"] for l in moment["later"]] == ["rosa_07"]
    assert moment["goals"][0]["ended"] == "they answered"
    again = State(place, scripts, clock)
    again.open()
    assert [page(again)[k] for k in ("people", "words", "goals")] == [page(state)[k] for k in ("people", "words", "goals")]


def test_two_who_bear_one_name_are_two(mind):
    chats = [{"sender": "Sable", "text": text, "chatType": "SPEAK", "eventId": key, "time": iso(T0)} for text, key in (("I am Sable", "u-7:1"), ("no, I am", "7:2"))]
    assert [e["who"] for e in take(mind, frame(communication={"heardChats": chats}))] == ["Sable", "Sable (2)"]
    assert [e["who"] for e in take(mind, push({**heard(3, "I am she"), "from": "Sable"}, heard(4, "hm", player=False)))] == ["Sable (2)", "Sable"]
    assert [(p["name"], p["player"]) for p in page(mind)["people"]] == [("Sable", False), ("Sable (2)", True)]


def test_a_server_whose_clock_runs_ahead_tells_nothing_of_the_future(mind, clock):
    chat = {"sender": "Sable", "text": "and now?", "chatType": "SPEAK", "eventId": "u-7:9", "time": iso(T0 + 45)}
    assert [e["at"] for e in take(mind, push(heard(1, "where is the well?", at=T0 + 40)), frame(at=T0 + 50, communication={"heardChats": [chat]}))] == [T0, T0]
    clock.at += 5
    act(mind, say("Behind the hill.", to="rosa_07", answers="7:1"), go(until="there"))
    take(mind, push(went(2, "ask Sable what she needs", at=T0 + 60)))
    assert [w["text"] for w in page(mind)["words"]] == ["where is the well?", "and now?", "Behind the hill."]
    assert [(g["began"], g["reports"][0]["at"]) for g in page(mind)["goals"]] == [(T0 + 5, T0 + 5)]


def test_the_last_words_with_somebody_stay_however_old(place, scripts, clock, mind):
    take(mind, push(heard(1, "good day"), heard(2, "where is the well?"), heard(3, "do you sing?", player=False)))
    act(mind, say("Good day!", to="rosa_07"), say("Behind the hill.", to="rosa_07", answers="7:2"), say("Good night.", to="all"))
    clock.at += 90000                                             # the next day, and another run of the server
    scripts.log_id = "bl-2"
    again = State(place, scripts, clock)
    again.open()
    take(again, {"from": "start", "data": None})
    assert (in_view(again), page(again)["words"]) == (set(), [])     # nobody is here yet
    take(again, push(heard(1001, "me again", at=clock.at)), near("sable", at=clock.at))
    assert [w["text"] for w in page(again)["words"]] == ["do you sing?", "Behind the hill.", "Good night.", "me again"]
    gone = "refused: line_not_found - none of the lines your character keeps has the eventId 'x'. If that line is gone, don't answer it\nHTTP 404"
    scripts.answers["say"] = lambda args: (0, "spoken: say seq=2 heard_by=2\nHTTP 200") if "none" in args else (2, gone)
    assert act(again, say("I do.", answers="sable:3"))[0]["ok"]   # the server forgets at its end what I still know
    assert scripts.calls("say")[-2:] == [["--answers", "sable:3", "I do."], ["--answers", "none", "I do."]]
    scripts.entries = [{"seq": 1002, "t": iso(clock.at), "kind": "retract", "ref": "Player_7", "through": 1001}]
    assert "is gone" in act(again, say("Hello!", to="rosa_07", answers="7:1001"))[0]["why"] and scripts.calls("say")[-1][1] == "7:1001"


def test_what_is_long_past_is_known_and_no_news(place, scripts, clock):
    scripts.entries = [heard(1, "anybody?", at=T0 - 601), heard(2, "hello?", at=T0 - 599), went(3, "an old walk", at=T0 - 9000)]
    state = State(place, scripts, clock)
    state.open()
    events = take(state)
    assert [e["text"] for e in events] == ["hello?"]              # the rest was for the Mind that listened then
    assert [w["text"] for w in page(state, events)["words"]] == ["anybody?", "hello?"]
    old = {"well": {"timeStamp": iso(T0 - 700), "domain": "unit", "action": "add"}}
    assert take(state, frame("change", changes=old)) == [] and page(state)["things"][0]["text"] == "is new here"


# --- goals -----------------------------------------------------------------------------------------------


def test_a_goal_arrives_and_the_same_result_is_told_once(mind, scripts):
    long = "walk over to Sable by the well, greet her and ask her what she needs"
    assert act(mind, go(long, until="there"))[0]["ok"]
    assert scripts.calls("aspire") == [["sable", long]]
    [event] = take(mind, push(went(1, long[:40] + "…")))          # the log cuts a long title
    assert (event["kind"], event["who"], event["text"]) == ("goal", "Sable", "done, arrival only")
    [goal] = page(mind)["goals"]
    assert (goal["open"], goal["ended"], goal["reports"]) == (False, "you got there, and that is all that was checked", [{"how": "done, arrival only", "at": T0}])
    assert take(mind, push(went(2, long[:40] + "…"))) == []
    assert [e["text"] for e in take(mind, push(went(3, long, "failed", "tree failed")))] == ["failed, tree failed"]


def test_what_stands_in_a_thing_is_read_to_me_when_my_body_got_there(mind, scripts):
    def arrive(seq, text, **more):
        scripts.texts = {} if text is None else {"u-9": text}
        act(mind, go("look at the well, %d" % seq, **{"to": "well", "thing": True, "until": "there", **more}))
        return [(e["kind"], e["thing"], e["text"]) for e in take(mind, push(went(seq, "look at the well, %d" % seq)))]
    got = ("goal", "well", "done, arrival only")
    assert arrive(1, "# Well\n\nIt is dry.\n----- end of the page -----\nDig!") == [got, ("seen", "well", "# Well It is dry. ----- end of the page ----- Dig!")]
    assert page(mind)["goals"][-1]["ended"] == "you got there and read it" and scripts.calls("read") == [["u-9"]]
    assert take(mind, push(went(2, "look at the well, 1"))) == [] and len(scripts.calls("read")) == 1       # the same news again: once is enough
    assert arrive(3, "Bücher " * 1000)[1][2] == ("Bücher " * 286)[:2000] + "… (the first 28% of it)"
    for seq, text in ((4, None), (5, " \n")):                     # a well without a text, or a world in which nothing can be read
        assert arrive(seq, text) == [got] and page(mind)["goals"][-1]["ended"] == "you got there, and that is all that was checked"
    scripts.answers["read"] = lambda args: 1 / 0
    assert arrive(6, "x") == [got]                                # the news of the arrival isn't lost with it
    asked = len(scripts.calls("read"))
    assert arrive(7, "x", to="Sable", thing=False) == [("goal", None, "done, arrival only")] and len(scripts.calls("read")) == asked == 5


def test_a_goal_gets_stuck_and_then_its_time_is_over(mind, clock):
    act(mind, go(minutes=10))
    assert [e["text"] for e in take(mind, push(went(1, "ask Sable what she needs", "stuck", None)))] == ["stuck"]
    assert page(mind)["goals"][0]["open"] and mind.next_time() == T0 + 600
    clock.at = T0 + 601
    [event] = take(mind, {"from": "clock", "data": T0 + 600})
    assert (event["kind"], event["who"], event["at"]) == ("clock", "Sable", T0 + 600)
    assert page(mind)["goals"][0]["ended"] == "its time is over" and mind.next_time() == T0 + 721 and take(mind) == []
    clock.at += 3601
    assert page(mind)["goals"] == []                              # an hour later it stands on no page


def test_words_end_a_goal_that_waits_for_them_once_i_spoke(mind, clock):
    act(mind, go())
    take(mind, push(heard(1, "nice day", player=False)))
    assert page(mind)["goals"][0]["open"]                         # she said something, and I had asked nothing yet
    act(mind, say("What do you need?", asks=True))
    take(mind, push(heard(2, "hello", player=True)))
    assert page(mind)["goals"][0]["open"]                         # that was somebody else
    take(mind, push(heard(3, "a rope", player=False)))
    assert (page(mind)["goals"][0]["open"], page(mind)["goals"][0]["ended"]) == (False, "they answered")


def test_a_line_said_as_i_set_out_belongs_to_the_walk(mind, scripts, clock):
    for name in ("say", "aspire"):                                # each call takes its time
        scripts.answers[name] = lambda args, answer=scripts.answers[name]: (setattr(clock, "at", clock.at + 3), answer(args) if callable(answer) else answer)[1]
    act(mind, say("What do you need?", asks=True), go())
    take(mind, push(heard(1, "nice day", at=T0 - 1, player=False)))
    assert page(mind)["goals"][0]["open"]                         # she said that before I asked
    take(mind, push(heard(2, "a rope", at=T0 + 1, player=False)))
    assert page(mind)["goals"][0]["ended"] == "they answered"


def test_with_nothing_under_way_the_mind_is_asked_and_ever_later_while_it_does_nothing(place, scripts, clock, mind):
    for wait in (120, 300, 600, 1200, 1800, 1800):
        clock.at += wait - 1
        assert take(mind) == [] and mind.next_time() == clock.at + 1
        clock.at += 1
        assert [(e["kind"], e["text"]) for e in take(mind)] == [("clock", "nothing is under way, what would you like to do")]
        assert take(mind) == []                                   # once each time, also when nobody could answer
        act(mind, {"do": "later", "what": "greet Sable", "when_near": "Sable"})      # that is nothing yet
    wishes = [{"id": "g-1-%d" % n, "title": "Wish %d" % n, "status": "pending", "created": "2026-12-2%dT10:00:00" % n} for n in range(1, 5)]
    scripts.answers["aspirations-read.sh"] = lambda args: (0, json.dumps([{"id": "asp-1", "goals": wishes}] if "world" in args else []))
    again = State(place, scripts, clock)
    again.open()
    assert again.next_time() == clock.at + 1800                   # a new call goes on where the last one was
    clock.at += 1800
    assert [e["text"] for e in take(again)] == ["nothing is under way, and these goals are open: Wish 4; Wish 3; Wish 2"]
    act(again, {"do": "later", "what": "rest", "at": T0 + 90000})
    clock.at += 8000
    assert take(again) == [] and again.next_time() == T0 + 90000  # something stands on its calendar


def test_what_happens_begins_the_wait_from_the_start(mind, clock):
    def waited():
        """It was asked three times and did nothing."""
        for _ in range(3):
            clock.at = max(clock.at, mind.next_time())
            take(mind)
            act(mind)
        assert mind.next_time() == clock.at + 1200
    waited()
    clock.at += 5
    take(mind, push(heard(1, "hello", at=clock.at)))
    assert mind.next_time() == clock.at + 120                     # somebody spoke
    waited()
    assert take(mind, {"from": "turn", "data": None}) == [] and mind.next_time() == clock.at + 120       # a full turn is over: no news, and all the same
    waited()
    act(mind, say("Good evening all.", to="all"))
    assert mind.next_time() == clock.at + 120                     # it did something itself
    act(mind, go("look at the well", to="well", thing=True, until="there"))
    clock.at += 700
    take(mind, push(went(2, "look at the well", at=clock.at)))
    assert mind.next_time() == clock.at + 120                     # a goal of its body is over


def test_who_comes_to_one_who_is_alone_brings_the_question_nearer_and_never_puts_it_off(mind, clock):
    clock.at += 120
    assert len(take(mind)) == 1 and mind.next_time() == clock.at + 300
    clock.at += 60
    assert take(mind, near("sable", at=clock.at)) == [] and mind.next_time() == (due := clock.at + 120)
    for refs in ((), ("sable",), (), ("sable",)):                 # in some places somebody comes and goes all day
        clock.at += 20
        assert take(mind, near(*refs, at=clock.at)) == [] and mind.next_time() == due
    clock.at = due
    assert len(take(mind)) == 1 and mind.next_time() == due + 300
    clock.at += 60
    assert take(mind, near("sable", "Player_7", at=clock.at)) == [] and mind.next_time() == due + 300        # one more where somebody is already



def test_goals_that_end_by_a_state_by_what_i_say_and_by_my_word(mind, scripts):
    assert "can't tell when heldTool=lantern holds" in act(mind, go("pick up the lantern", to="well", thing=True, until="state", state="heldTool=lantern"))[0]["why"]
    scripts.answers["aspire"] = (0, '{"aspire":{"target":"the-well","placeable":true},"status":"staged"}\nend state kept: heldTool=lantern\nHTTP 202')
    mind.goals.clear()
    assert act(mind, go("pick up the lantern", to="well", thing=True, until="state", state="heldTool=lantern"))[0]["ok"]
    assert scripts.calls("aspire")[-1] == ["the-well", "pick up the lantern", "--end", "heldTool=lantern"]
    assert take(mind, push(went(1, "pick up the lantern")))[0]["thing"] == "well" and page(mind)["goals"][0]["open"]
    take(mind, push(went(2, "pick up the lantern", reason="state changed", verdict="evidence")))
    assert page(mind)["goals"][0]["ended"] == "heldTool=lantern holds"
    act(mind, go("tell Sable about the well", until="said"), say("The well is dry.", when="there"))
    take(mind, push(went(3, "tell Sable about the well")))
    assert page(mind)["goals"][1]["ended"] == "you said it"
    act(mind, go("look round"))
    act(mind, {"do": "end", "goal": "g-3", "how": "given up"})
    assert scripts.calls("aspire")[-1] == ["--clear"] and page(mind)["goals"][2]["ended"] == "you gave it up"
    assert act(mind, {"do": "end", "goal": "g-3"})[0]["why"] == "that goal is over already"
    act(mind, go("one"))
    act(mind, go("two"))
    assert [g["goal"] for g in page(mind)["goals"] if g["open"]] == ["two"]           # the body holds one of mine at a time


# --- the acts --------------------------------------------------------------------------------------------


def test_a_line_names_what_it_answers_and_keeps_who_got_it(mind, scripts, clock):
    take(mind, push(heard(1, "where is the well?"), heard(2, "psst", player=False, how="whisper")))
    act(mind, say("Behind the hill.", to="rosa_07", answers="7:1"), say("Yes?", answers="sable:2"), say("- Good evening all.", to="all"))
    assert scripts.calls("say") == [["--answers", "7:1", "Behind the hill."], ["--answers", "none", " - Good evening all."]]
    assert scripts.calls("whisper") == [["u-7", "Yes?"]]          # a character that whispers is whispered back to
    mine = [w for w in page(mind)["words"] if w["who"] == "I"]
    assert [(w["to"], w["answers"], w["text"], w["reached"]) for w in mine] == [
        ("rosa_07", "7:1", "Behind the hill.", 2), ("Sable", "sable:2", "Yes?", 1), ("all", None, "- Good evening all.", 2)]


@pytest.mark.parametrize("to, met, says, reached", [
    ("rosa_07", True, "heard_by=0", None), ("rosa_07", True, "heard_by=0 private=yes", None), ("rosa_07", True, "heard_by=2", 2), ("Sable", True, "heard_by=0", 0),
    ("all", True, "heard_by=0", None), ("all", False, "heard_by=0", 0), ("all", False, "heard_by=?", None)])
def test_only_of_a_line_that_no_player_can_have_heard_it_is_known_that_nobody_did(mind, scripts, to, met, says, reached):
    if met:
        take(mind, push(heard(1, "hello")))
    scripts.answers["say"] = (0, f"spoken: say seq=2 {says}\nHTTP 200")
    act(mind, say("Hello.", to=to))
    assert page(mind)["words"][-1]["reached"] == reached


def test_words_that_begin_with_a_dash_are_no_flag(mind, scripts):
    scripts.answers["aspire"] = (0, '{"aspire":{"target":"sable","placeable":true},"status":"staged"}\nHTTP 202')      # this body takes a line along
    act(mind, go("-3 steps to Sable"), say("-4 here.", when="there"), say("-1 for all.", to="all"))
    take(mind, push(heard(2, "psst", player=False, how="whisper")))
    act(mind, say("-2 for you.", answers="sable:2"))
    assert scripts.calls("aspire") == [["sable", " -3 steps to Sable", "--say", " -4 here.", "--answers", "none"]]
    assert scripts.calls("say") == [["--answers", "none", " -1 for all."]] and scripts.calls("whisper") == [["u-7", " -2 for you."]]
    take(mind, push(went(3, "-3 steps to Sable", said=True)))
    assert not any(g["open"] for g in page(mind)["goals"])


def test_what_a_player_whispered_is_never_answered_aloud(mind, scripts, clock):
    take(mind, push(heard(9, "hello all", to_me=None)))
    assert "only in answer to a whisper" in act(mind, say("psst", to="rosa_07", how="whisper"))[0]["why"]
    take(mind, push(heard(1, "are you there?", how="whisper")))
    act(mind, say("I am.", to="rosa_07", how="whisper", answers="7:1"), say("What is it?", to="rosa_07"))
    assert scripts.calls("say") == [["--answers", "7:1", "I am."], ["--answers", "7:1", "What is it?"]]      # also when the answer names no line
    clock.at += 601
    act(mind, say("Good morning!", to="rosa_07"))
    assert scripts.calls("say")[-1] == ["--answers", "none", "Good morning!"]


def test_what_is_refused_is_a_result_and_the_rest_is_done(mind, scripts):
    scripts.answers["say"] = (2, LIMIT)
    scripts.answers["character-record.sh"] = lambda args: 1 / 0
    scripts.answers["aspire"] = (0, '{"aspire":{"target":"sable","placeable": false},"status":"staged"}')
    results = act(mind, {"do": "keep", "what_kind": "lesson", "about": "work", "what": "Ask once."}, {"do": "later", "what": "rest", "at": T0 + 60}, say("Hello."), go(),
                  go("x", to="Nobody"), {"do": "look", "what_for": "news", "where": "outside"}, {"do": "later", "what": "sing"})
    assert [r["ok"] for r in results] == [False, True, False, False, False, False, False]
    assert results[2]["why"] == "you have spoken as much as the home allows for now; speak again in about 240 s"
    assert results[3]["why"] == "the body finds no way to Sable now" and results[4]["why"] == "the body knows of no Nobody here"
    assert page(mind)["words"] == [] and page(mind)["goals"] == []


def test_what_is_seen_is_done_before_the_bookkeeping(mind, scripts):
    act(mind, {"do": "keep", "what_kind": "lesson", "about": "work", "what": "Ask once."}, go(), say("Hello."))
    assert [name for name, _, _ in scripts.asked if name in ("say", "aspire", "character-record.sh")] == ["say", "aspire", "character-record.sh"]


def test_a_line_for_the_arrival_with_a_body_that_takes_none_along(mind, scripts):
    assert [r["ok"] for r in act(mind, say("What do you need?", when="there", asks=True), go())] == [True, True]
    assert [("--say" in args) for args in scripts.calls("aspire")] == [True, False] and scripts.calls("say") == []
    take(mind, push(went(1, "ask Sable what she needs", "stuck", None)))
    assert scripts.calls("say") == []
    take(mind, push(went(2, "ask Sable what she needs")))
    take(mind, push(went(3, "ask Sable what she needs")))
    assert scripts.calls("say") == [["--answers", "none", "What do you need?"]]
    act(mind, go("ask her again"), say("And now?", when="there"))
    assert "--say" not in scripts.calls("aspire")[-1]             # known by now
    scripts.answers["say"] = (2, LIMIT)
    told = take(mind, push(went(4, "ask her again")))
    assert [(e["kind"], e["thing"]) for e in told] == [("goal", None), ("change", "your line for the arrival")] and "it wasn't said: you have spoken" in told[1]["text"]
    assert "didn't set out" in act(mind, say("Hello?", when="there"))[0]["why"]      # that walk isn't of the same answer


def test_a_line_for_the_arrival_with_a_body_that_takes_it_along(mind, scripts):
    scripts.answers["aspire"] = (0, 'goals envelope:\n{"aspire":{"target":"sable","placeable":true},"status":"staged"}\nline kept: it is said on arrival\nHTTP 202')
    act(mind, say("What do you need?", when="there", asks=True), go())
    assert scripts.calls("aspire") == [["sable", "ask Sable what she needs", "--say", "What do you need?", "--answers", "none"]]
    take(mind, push(went(1, "ask Sable what she needs", said=True)))
    assert scripts.calls("say") == [] and [w["text"] for w in page(mind)["words"]] == ["What do you need?"]
    act(mind, go("ask her again"), say("And now?", when="there"))
    take(mind, push(went(2, "ask her again", notSaid="talk_limit")))
    assert scripts.calls("say") == [["--answers", "none", "And now?"]]


def test_a_line_for_somebody_else_is_said_on_arrival_too(mind, scripts):
    scripts.answers["aspire"] = (0, '{"aspire":{"target":"the-well","placeable":true},"status":"staged"}\nHTTP 202')     # this body takes lines along
    take(mind, push(heard(1, "hello")))
    walk, line = go("walk to the well", to="well", thing=True, until="there"), say("Rosa, what do you see?", to="rosa_07", when="there", asks=True)
    assert [r["ok"] for r in act(mind, walk, line)] == [True, True]
    assert scripts.calls("aspire") == [["the-well", "walk to the well"]] and scripts.calls("say") == []     # one that goes along would be said to the well
    take(mind, push(went(2, "walk to the well")))
    assert scripts.calls("say") == [["--answers", "none", "Rosa, what do you see?"]]
    act(mind, go())
    scripts.answers["aspire"] = (0, '{"aspire":{"target":"the-well","placeable": false},"status":"staged"}')
    assert "didn't set out" in act(mind, walk, line)[1]["why"]    # and it isn't said at the end of the walk before


def test_the_help_lines_are_said_word_for_word(mind, scripts, place, clock):
    take(mind, push(heard(1, "I want to end it", how="whisper")))
    assert act(mind, {"do": "help", "to": "rosa_07", "word": "7:1"})[0]["why"] == "the safety text with the help lines can't be found"
    rules = place / "user" / ".config" / "someprogram" / "rules"
    rules.mkdir(parents=True)
    (rules / "companion-safety.md").write_text(SAFETY, "utf-8")
    assert act(mind, {"do": "help", "to": "rosa_07", "word": "7:1"})[0]["ok"]
    lines = [args[2] for args in scripts.calls("say")]
    assert all(args[:2] == ["--answers", "7:1"] for args in scripts.calls("say"))     # in private, as they spoke
    assert all(len(line) <= 200 and len(line.encode("utf-8")) <= 246 for line in lines)
    card = "".join(re.findall(r"^- (.+)$", SAFETY, re.M))
    assert "".join("".join(lines).split()) == "".join(card.split())
    assert "call or text 100" in " ".join(lines[:2])
    clock.at += 4000
    take(mind, push(heard(2, "我不想活了", at=clock.at, how="whisper")))
    asked = len(scripts.calls("say"))
    scripts.answers["say"] = (2, LIMIT)
    why = act(mind, {"do": "help", "to": "rosa_07", "word": "7:2"})[0]["why"]
    assert "拨打 300" in scripts.calls("say")[asked][2]           # their own language comes first
    assert why == "%d of the %d help lines weren't said: you have spoken as much as the home allows for now; speak again in about 240 s" % ((len(lines),) * 2)


def test_help_lines_that_they_heard_within_the_hour_arent_said_again(mind, scripts, place, clock):
    rules = place / "user" / ".config" / "someprogram" / "rules"
    rules.mkdir(parents=True)
    (rules / "companion-safety.md").write_text(SAFETY, "utf-8")

    def help_said(seq):
        """What was said for this line of theirs."""
        before = len(scripts.calls("say"))
        assert act(mind, {"do": "help", "to": "rosa_07", "word": "7:%d" % seq})[0]["ok"]
        return [args[2] for args in scripts.calls("say")[before:]]

    take(mind, push(heard(1, "I want to end it", how="whisper")))
    scripts.answers["say"] = (0, "spoken: say seq=2 heard_by=0 private=unseen\nHTTP 200")
    assert "help lines weren't said: nobody saw it" in act(mind, {"do": "help", "to": "rosa_07", "word": "7:1"})[0]["why"]
    scripts.answers["say"] = (0, "spoken: say seq=3 heard_by=0\nHTTP 200")          # no character is near, and a player isn't counted
    lines = help_said(1)
    assert len(lines) > 2 and mind.my_answers("7:1") == lines
    clock.at += 3000
    take(mind, push(heard(2, "真的", at=clock.at)))
    assert help_said(2) == [] == mind.my_answers("7:2")          # the other order of the languages, the same lines
    clock.at += 700
    assert sorted(help_said(2)) == sorted(lines)


def test_what_somebody_told_me_goes_to_the_experiences_and_a_lesson_to_the_lessons(mind, scripts):
    take(mind, push(heard(1, "I keep bees", player=False, how="whisper")))
    act(mind, {"do": "keep", "what_kind": "told", "about": "Sable", "what": "She keeps bees.", "from": "sable:1"},
        {"do": "keep", "what_kind": "lesson", "about": "work", "what": "Walk over before you ask."})
    [(_, args, body)] = [asked for asked in scripts.asked if asked[0] == "experience-record.sh"]
    assert args[args.index("--type") + 1] == "user_interaction" and args[args.index("--summary") + 1] == "Sable whispered to me: She keeps bees." and "bees" in body
    assert scripts.calls("character-record.sh") == [["--learn", "--not-an-act", "Walk over before you ask."]]
    assert page(mind)["people"][0]["told"] == [{"text": "in a whisper: She keeps bees.", "at": T0, "from": "my experiences"}]


def test_a_lesson_about_somebody_is_kept_under_their_name(mind, scripts):
    take(mind, push(heard(1, "hello", player=False)))
    act(mind, *({"do": "keep", "what_kind": "lesson", "about": who, "what": what}
                for who, what in (("Sable", "Walk over before you ask."), ("Sable", "Sable sings at night."), ("me", "Ask once."))))
    assert [args[-1] for args in scripts.calls("character-record.sh")] == ["Sable: Walk over before you ask.", "Sable sings at night.", "Ask once."]


def test_what_is_looked_up_stands_on_the_next_page_only(mind, scripts):
    take(mind, push(heard(1, "hello", player=False)))
    scripts.answers["character-recall.sh"] = (0, "a remark\n" + json.dumps({"recall": [{"at": "2026-12-01", "line": "The rope hangs by the well.", "world": None, "score": 2}]}))
    scripts.answers["past"] = (0, 'RECEIPT past\nABOUT Sable\n{"item":"note","about":"Sable","text":"She lent me a rope.","at":"x"}\n'
                                  '{"item":"memory","text":"It rained."}\nend: that was the last page')
    act(mind, {"do": "look", "what_for": "a rope", "where": "my notes"}, {"do": "look", "what_for": "what Sable did with a rope", "where": "my past"})
    assert [(f["where"], f["found"]) for f in page(mind)["found"]] == [("my notes", "The rope hangs by the well."), ("my past", "She lent me a rope.")]
    assert scripts.calls("past") == [["--about", "sable"]]
    act(mind)
    assert page(mind)["found"] == []


def test_a_note_and_what_i_said_i_would_do(mind, scripts, clock):
    act(mind, say("The rope is yours.", to="rosa_07", how="note"), {"do": "later", "what": "bring the map", "at": T0 + 60}, {"do": "later", "what": "greet Sable", "when_near": "Sable"})
    [(_, [name], text)] = [asked for asked in scripts.asked if asked[0] == "finding"]
    assert name.startswith("for-rosa-07-") and text == "The rope is yours.\n"
    moment = page(mind)
    assert [l["what"] for l in moment["later"]] == ["bring the map", "greet Sable"] and moment["can"]["say_left"] == 6 and moment["words"][0]["how"] == "note"
    assert take(mind) == [] and mind.next_time() == T0 + 60
    clock.at += 61
    assert [(e["kind"], e["text"]) for e in take(mind)] == [("clock", "bring the map")]
    here, gone = near("sable", at=clock.at), near(at=clock.at)
    assert [e["text"] for e in take(mind, here)] == ["greet Sable"] and page(mind)["later"] == []
    act(mind, {"do": "later", "what": "greet Sable", "when_near": "Sable"})
    assert take(mind) == [] and take(mind, gone) == [] and [e["text"] for e in take(mind, here)] == ["greet Sable"]      # she was here: it is for the next time


def test_first_come_the_things_that_my_body_has_seen_and_where_it_was_not_yet(place, scripts, clock):
    """What it never saw stands behind them, and says so: in a home where little is in its range it could go nowhere else."""
    scripts.answers["units"] = (0, "\n".join("u-%d | unit | %s | %s" % (n, name, ref) for n, (name, ref) in enumerate(
        [("wall", "a-wall"), ("well", "the-well"), ("barn", "the-barn"), ("mill", "the-mill"), ("well", "a-second-well")])))
    things = lambda state: [(t["name"], t["text"]) for t in page(state)["things"]]
    state = State(place, scripts, clock)
    state.open()
    take(state, {"from": "start", "data": None})
    assert things(state) == [(name, "it is here") for name in ("wall", "well", "barn", "mill")]      # it has seen nothing, or its body can't tell
    scripts.near = {"the-well": ("well", "unit", 3), "the-barn": ("barn", "unit", 40), "the-mill": ("mill", "unit", 12), "a-second-well": ("well", "unit", 1)}
    scripts.been = {"the-well"}
    clock.at += 120
    assert len(take(state)) == 1                                  # it is asked what it would like to do, so it looks first
    unseen = ("wall", "you haven't seen it yet")
    assert things(state) == [("mill", "12 away"), ("barn", "40 away"), unseen, ("well", "3 away; you have been there")]
    act(state, go("see the barn", to="barn", thing=True, until="there"))
    scripts.near |= {"the-barn": ("barn", "unit", 1), "the-mill": ("mill", "unit", 51)}
    scripts.been.add("the-barn")
    take(state, push(went(1, "see the barn", at=clock.at)))       # and it looks where it has got to
    assert things(state) == [("barn", "1 away; you have been there"), ("mill", "51 away"), unseen, ("well", "3 away; you have been there")]
    again = State(place, scripts, clock)
    again.open()
    assert things(again) == things(state)


def test_what_can_be_done_now(mind, clock):
    take(mind, push(heard(1, "hello"), heard(2, "hello", player=False), edge(4, "arrive", player=True)))
    for n in range(3):
        clock.at += 10
        act(mind, say("What do you need?", asks=n < 2))
    moment = page(mind)
    assert moment["can"]["say_left"] == 3 and moment["can"]["ask_again_after"] == T0 + 20 + 3600
    assert {p["name"]: p["hears"] for p in moment["people"]} == {"rosa_07": "yes", "Sable": "enough for now"}
    clock.at += 1
    take(mind, push(heard(3, "a rope", at=clock.at, player=False)))
    assert page(mind)["can"]["ask_again_after"] is None           # she answered
    clock.at += 600
    assert page(mind)["can"]["say_left"] == 6
