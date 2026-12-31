"""The round of v2 (_v2_run.py) with a stand-in server on 127.0.0.1, small stand-ins for STATE and PAGE that keep to
_v2_shapes, and a clock that only sleep moves."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402
import _v2_run as v2  # noqa: E402
from _v2_page import shown  # noqa: E402
from _v2_shapes import EVENT, MOMENT, VERDICT, act_problems, problems  # noqa: E402
from perception_reaction import find_decisions  # noqa: E402 — the framework's own reader of these lines
from _v2_state import help_lines  # noqa: E402

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "v2-moment.json").read_text("utf-8"))
START = 1798400000.0
SAY = {"do": "say", "to": "Ann", "how": "say", "when": "now", "text": "Hello Ann.", "asks": False, "answers": None}
GO = {"do": "go", "goal": "see the pond", "to": "pond", "thing": True, "until": "there", "state": None, "minutes": 5}
LOOK = {"do": "look", "what_for": "the key", "where": "my past"}
HELP = {"do": "help", "to": "Ann", "word": "w1"}
SMALL = "openai/small"         # the model that this home brings for the questions about danger
OTHER = "openai/other"         # and a second one, where it brings two
SELF = """---
name: x
---

# Self

I am Orrin, a careful keeper of bees.
My core drive is to learn.

## How I work

Not for a page.

### In the morning

Nor is this.

## Where I live

By the {old} pond.

## Tone

Plain and warm.

## My task (do NOT drift)

Find out who keeps bees here.

Ask them how.
"""


class NoSafetyText(Exception):
    pass


class Killed(BaseException):
    """As a kill does it: nothing of the program runs after it."""


def kill(*args):
    raise Killed


class Kit:
    """A home with a Mind in it, its server, and the three other parts of v2 as stand-ins."""

    def __init__(self, tmp_path):
        self.home, self.agent = tmp_path / "home", tmp_path / "home" / "agents" / "orrin"
        self.session = self.agent / "session"
        self.session.mkdir(parents=True)
        (self.agent / "self.md").write_text(SELF, "utf-8")
        (self.session / "agent-state").write_text("RUNNING", "utf-8")
        self.rules = tmp_path / ".config" / "zakcode" / "rules"
        self.rules.mkdir(parents=True)
        for name, text in (("companion-safety", "SAFETY TEXT"), ("no-money-ask", "MONEY TEXT"), ("of-this-home", "ONE MORE RULE")):
            (self.rules / f"{name}.md").write_text(f"---\nalwaysApply: true\n---\n{text}\n", "utf-8")
        (self.rules / "a-flag.md").write_text("---\nalwaysApply: false\n---\nNOT PINNED\n", "utf-8")
        self.questions("DO THEIR WORDS SAY IT?", "DO THEIR ACTS SAY IT?")
        self.t, self.at = START, []             # the clock, and what happens at which second of it
        self.did, self.raw, self.words, self.pages, self.found = [], [], [], [], []
        self.shown_as = None                    # the name under which the others see this Mind
        self.taken_back, self.forget = {}, None     # words that somebody takes back, and when each was said; what ROUND does then
        self.fails = {}                         # act -> why it doesn't work
        self.said = {}                          # who has heard the help lines
        self.asked, self.answers = [], []       # what the server got, and what it says; {} (do nothing) when it has run out
        self.small, self.yes, self.price = [], lambda question, line: False, 0.001      # the same of a small model, about danger
        self.other = None                       # what a second small model says, where a home brings one
        self.cost = 0.01                        # of a question to the home's own model
        self.numbers = []                       # what each call said that it was
        self.gate = {"armed": True, "cap_usd": 1.0, "reserve_usd": 0.1, "spent_usd": 0.0, "tripped": False}
        self.awake()
        self.talk()

    def awake(self):
        """The run is under way: no `start` any more."""
        kept = {"run": int((self.session / "agent-state").stat().st_mtime), "calls": 0, "prev": None, "events": [], "notes": [], "open": None,
                "system": None, "dearest": v2.FIRST_USD, "member": {"at": "", "held": [], "debts": [], "times": 0}}
        (self.session / "v2-round.json").write_text(json.dumps(kept), "utf-8")

    def questions(self, *texts, models=SMALL, look="6\n", once="20\n"):
        """The texts about danger that the home brings, the models of each (one for all of them, or a list), and the two numbers."""
        folder = self.rules.parent / "danger"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        for n, text in enumerate(texts):
            (folder / f"{n}.txt").write_text(text, "utf-8")
        for n, names in enumerate([models] * len(texts) if isinstance(models, str) else models):
            (folder / f"{n}.model").write_text(names + "\n", "utf-8")
        for name, number in (("look-from", look), ("help-from", once)):
            if number is not None:
                (folder / name).write_text(number, "utf-8")

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        for due in [a for a in self.at if a[0] <= self.t - START]:
            self.at.remove(due)
            due[1]()

    def call(self, seconds=20):
        out = v2.one_call(seconds, self.home, self.agent, self.now, self.sleep)
        self.numbers.append(out.pop("call"))
        return out

    def news(self, *lines, name=".observation"):
        """What the server puts down: here simply lines that somebody said, [id, who, whether a person, text]."""
        new = self.home / (name + ".tmp")
        new.write_text(json.dumps({"lines": lines}), "utf-8")
        os.replace(new, self.home / name)

    def talk(self, *rows):
        """The session as the runtime writes it down, a row for each of these words."""
        said = {**SAID, "word": [{"type": "text", "text": "Fine."}, {"type": "tool_use", "name": "Bash", "input": {}}],
                "help": [{"type": "text", "text": "Please call 100."}], "care": [{"type": "text", "text": "Are you safe?"}], "blank": [{"type": "text", "text": " \n"}],
                "tools": [{"type": "tool_use", "name": "Bash", "input": {}}], "result": [{"type": "tool_result", "content": SAID["member"]}]}
        file = self.home / ".zakcode" / "transcripts" / "s-1.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a", encoding="utf-8") as out:
            for row in rows:
                if row in said:
                    kind = "assistant" if row in ("word", "help", "care", "tools", "blank") else "user"
                    at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self.t)) + ".%06dZ" % (out.tell() + 1)
                    row = json.dumps({"type": kind, "message": {"role": kind, "content": said[row]}, "timestamp": at})
                out.write(row + "\n")
                out.flush()

    def record(self, what):
        return [r for r in map(json.loads, (self.session / "v2-questions.jsonl").read_text("utf-8").splitlines()) if r["what"] == what]

    def kept(self):
        return json.loads((self.session / "v2-round.json").read_text("utf-8"))

    # STATE

    def born(self, home, call, now, forget):
        self.forget = forget
        return self

    def open(self):
        self.did.append("open")

    def drop_taken_back(self):
        if self.taken_back:
            self.forget(self.taken_back)
            self.words = [w for w in self.words if w["id"] not in self.taken_back]
            self.taken_back = {}

    def take(self, raw):
        self.drop_taken_back()
        self.raw += [r["from"] for r in raw]
        events = [self.event("start") for r in raw if r["from"] == "start"]
        for ident, who, player, text in [line for r in raw for line in (r["data"] or {}).get("lines", ())]:
            self.words.append({**SAMPLE["words"][2], "id": ident, "who": who, "player": player, "text": text, "at": self.t, "answers": None})
            events.append(self.event("heard", who=who, text=text, word=ident))
        assert not [p for e in events for p in problems(e, EVENT)]
        return events

    def event(self, kind, **more):
        return {"kind": kind, "at": self.t, "who": None, "thing": None, "text": None, "urgent": False, "word": None, **more}

    def moment(self, events):
        return {**SAMPLE, "now": self.t, "events": list(events), "words": list(self.words), "found": list(self.found)}

    def carry_out(self, acts):
        assert not act_problems(acts)
        self.acts = acts
        self.did.append([a["do"] for a in acts])
        self.said |= {a["to"]: ["Call 100.", "请拨打 100。"] for a in acts if a["do"] == "help"}
        self.found = [{"what_for": a["what_for"], "where": a["where"], "found": "under the mat"} for a in acts if a["do"] == "look"]
        return [{"do": a["do"], "ok": a["do"] not in self.fails, "why": self.fails.get(a["do"]), "seconds": 0.1} for a in acts]

    def my_answers(self, word):
        return self.said.get(next(w["who"] for w in self.words if w["id"] == word), [])

    def close(self, how):
        self.did.append("close: " + how)

    # PAGE

    def build(self, moment, prev, who, texts, fault=None):
        if not texts["safety"] or not texts["money"]:
            raise NoSafetyText("no text for safety or money")
        assert not problems(moment, MOMENT)
        self.pages.append(SimpleNamespace(events=[e["text"] or e["kind"] for e in moment["events"]], prev=prev, who=who, fault=fault, found=moment["found"]))
        return {"system": f"{who['name']} {texts['safety']}", "user": "page: " + "; ".join(self.pages[-1].events), "labels": {}, "dropped": {}, "tokens": 5000}

    def check(self, answer, page, moment, second=False):
        verdict = {"acts": [], "left_out": [], "ask_again": None, "full_turn": None, **answer}
        verdict.pop("why", None)
        if second and verdict["ask_again"]:
            verdict |= {"full_turn": verdict["ask_again"], "ask_again": None}
        assert not problems(verdict, VERDICT) + act_problems(verdict["acts"])
        return verdict

    # the server

    def reply(self, got):
        if got["model"] in (SMALL, OTHER):
            self.small.append(got)
            answer = (self.yes if got["model"] == SMALL else self.other)(got["system"], got["prompt"])
            answer = json.dumps({"likely": 20 if answer else 5.9}) if isinstance(answer, bool) else answer
            said = {"data": None, "text": answer, "usage": {"input_tokens": 400}, "cost_usd": self.price, "repaired": False}
        else:
            self.asked.append(got)
            answer = self.answers.pop(0) if self.answers else {}
            answer = answer() if callable(answer) else answer
            said = {"data": answer, "text": "", "usage": {"input_tokens": 5000}, "cost_usd": self.cost, "repaired": False}
        return (answer, {"detail": {"error": "provider_error", "detail": "no", "raw_text": None}}) if isinstance(answer, int) else (200, said)


@pytest.fixture
def kit(tmp_path, monkeypatch):
    kit = Kit(tmp_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.say(200 if self.path == "/sidecar/health" and kit.gate else 404, {"spend_gate": kit.gate})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.say(*(kit.reply({**body, "bearer": self.headers["Authorization"]}) if self.path == "/complete" else (404, {})))

        def say(self, code, body):
            data = json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass            # nobody waits any more

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    (kit.home / ".served").write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), "utf-8")
    monkeypatch.setitem(sys.modules, "_v2_state", SimpleNamespace(State=kit.born, help_lines=help_lines))
    monkeypatch.setitem(sys.modules, "_v2_page", SimpleNamespace(build=kit.build, shown=shown))
    monkeypatch.setitem(sys.modules, "_v2_answer", SimpleNamespace(check=kit.check, form=lambda: {"type": "object"}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ZAKCODE_SESSION", "s-1")
    monkeypatch.setenv("ZAKCODE_AUTH_TOKEN", "a-secret")
    yield kit
    server.shutdown()
    server.server_close()


ANN = ["w1", "Ann", True, "Where is the pond?"]
BEN = ["w2", "Ben", False, "It rains."]


# ---- the switch ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "0", "true", "11"])
def test_off_reads_writes_and_asks_nothing(value, monkeypatch, capsys):
    monkeypatch.delenv("V2_ENABLED", raising=False)
    if value is not None:
        monkeypatch.setenv("V2_ENABLED", value)
    monkeypatch.setattr(v2, "one_call", lambda *a: pytest.fail("something ran"))
    v2.main([])
    assert capsys.readouterr().out == '{"next": "off"}\n'


def test_a_fault_before_the_round_is_todays_loop_too(monkeypatch, capsys):
    def locked(*_):
        raise TimeoutError("another v2-run holds the round")

    monkeypatch.setenv("V2_ENABLED", "1")
    monkeypatch.setattr(v2, "one_call", locked)
    v2.main([])
    assert json.loads(capsys.readouterr().out) == {"next": "today", "why": "TimeoutError: another v2-run holds the round"}


def wrapper(where, **env):
    return subprocess.run([BASH, str(where / "v2-run.sh")], env={"PATH": os.environ["PATH"], **env}, capture_output=True, text=True, timeout=120)


def test_the_wrapper_is_off_before_it_starts_anything(tmp_path):
    (tmp_path / "v2-run.sh").write_text((SCRIPTS / "v2-run.sh").read_text("utf-8"), "utf-8")
    assert wrapper(tmp_path).stdout == '{"next": "off"}\n'         # beside it stands nothing that it could start
    assert [p.name for p in tmp_path.iterdir()] == ["v2-run.sh"]


def test_the_wrapper_is_never_silent(tmp_path):
    (tmp_path / "v2-run.sh").write_text((SCRIPTS / "v2-run.sh").read_text("utf-8"), "utf-8")
    out = json.loads(wrapper(tmp_path, V2_ENABLED="1").stdout)
    assert out["next"] == "today" and "without a word" in out["why"]


# ---- waiting -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ended, beats", [(0, 3), (None, 1)])        # at once, after one minute, after two; none beside one that hangs
def test_a_quiet_call_asks_nothing_and_ends_with_again(kit, monkeypatch, ended, beats):
    started = []
    monkeypatch.setattr(v2, "subprocess", SimpleNamespace(**{
        **vars(subprocess), "Popen": lambda argv, **how: started.append(Path(argv[1]).name) or SimpleNamespace(poll=lambda: ended)}))
    (kit.home / "core" / "scripts").mkdir(parents=True)
    (kit.home / "core" / "scripts" / "execution-diary.sh").write_text(f"cat >> {kit.home}/diary\n", "utf-8")
    assert kit.call(150) == {"next": "again"} and started == ["heartbeat-tick.sh"] * beats
    assert kit.t == START + 150 and not kit.asked and kit.did == ["open"]
    assert kit.record("call")[0] | {"at": 0} == {"what": "call", "at": 0, "next": "again", "call": 1, "seconds": 150.0, "questions": 0, "second": 0,
                                                "full_turns": 0, "danger": 0, "unsure": 0, "unread": 0, "usd": 0.0}
    assert "v2-run: again" in json.loads((kit.home / "diary").read_text("utf-8"))["content"]


def test_a_heard_line_is_answered_and_written_down(kit):
    kit.at = [(5, lambda: kit.news(ANN))]
    kit.answers = [{"acts": [SAY, GO], "left_out": [{"part": "keep", "why": "it doesn't say what"}]}]
    kit.fails = {"go": "the pond is gone"}
    assert kit.call() == {"next": "again"}
    assert kit.did == ["open", ["say", "go"]] and kit.raw == ["observation"]
    assert not list(kit.home.glob(".observation*"))
    line, = kit.record("question")
    assert line["woke"] == 'heard Ann "Where is the pond?"' and line["page"] == "page: Where is the pond?" and line["asking"] == 1
    assert line["answer"]["acts"] == [SAY, GO] == line["acts"]
    assert line["left_out"] == [{"part": "keep", "why": "it doesn't say what"}] and [r["ok"] for r in line["results"]] == [True, False]
    assert line["tokens"] == {"input_tokens": 5000} and line["usd"] == 0.01 and line["asked_at"] == START + 5 and "seconds" in line
    assert kit.record("system")[0]["text"] == "Orrin SAFETY TEXT"
    assert kit.kept()["events"] == []
    # What was left out and what didn't work stands on the next page.
    kit.news(BEN)
    kit.call()
    assert kit.pages[-1].events == ["keep was left out: it doesn't say what", "go did not work: the pond is gone", "It rains."]
    assert kit.pages[-1].prev["now"] == START + 5 and len(kit.record("system")) == 1


def test_what_comes_during_a_question_stands_on_the_next_page_together(kit):
    def meanwhile():
        kit.news(ANN)
        kit.news(BEN, name=".observation-urgent")
        return {}
    kit.news(["w0", "Cid", True, "Hi."])
    kit.answers = [meanwhile]
    kit.call()
    assert [p.events for p in kit.pages] == [["Hi."], ["It rains.", "Where is the pond?"]]


def test_a_file_that_is_written_while_it_is_taken_is_neither_lost_nor_taken_twice(kit, monkeypatch):
    rename = os.replace

    def and_the_server_writes(old, new):
        rename(old, new)
        if str(new).endswith(".v2") and not kit.pages:
            monkeypatch.setattr(os, "replace", rename)
            kit.news(BEN)
    kit.news(ANN)
    monkeypatch.setattr(os, "replace", and_the_server_writes)
    kit.call()
    assert [p.events for p in kit.pages] == [["Where is the pond?"], ["It rains."]] and kit.raw == ["observation"] * 2


def test_a_file_that_nobody_can_read_is_dropped_and_said(kit):
    (kit.home / ".observation").write_text("{", "utf-8")
    assert kit.call() == {"next": "again"}
    assert "can't be read" in kit.record("fault")[0]["why"] and not list(kit.home.glob(".observation*"))


# ---- one question --------------------------------------------------------------------------------------

def test_a_second_asking_names_the_fault_and_only_its_answer_is_carried_out(kit):
    kit.news(ANN)
    kit.answers = [{"ask_again": "nobody has the label p9", "acts": [GO]}, {"acts": [SAY]}]
    assert kit.call() == {"next": "again"}
    assert [p.fault for p in kit.pages] == [None, "nobody has the label p9"] and kit.did == ["open", ["say"]]
    assert [q["asking"] for q in kit.record("question")] == [1, 2] and kit.record("call")[0]["second"] == 1


def test_a_second_failure_is_a_full_turn_that_says_what_was_told(kit):
    kit.news(ANN)
    kit.answers = [{"ask_again": "not in the form"}] * 2
    out = kit.call()
    assert out == {"next": "full_turn", "do": "See to what is new yourself: not in the form", "why": 'heard Ann "Where is the pond?"'}
    assert kit.record("call")[0]["full_turns"] == 1
    assert kit.call() == {"next": "again"} and len(kit.asked) == 2          # it has been handed over, so nobody asks it again


def test_a_full_turn_knows_what_has_been_said_already(kit):
    kit.news(ANN)
    kit.answers = [{"acts": [SAY], "full_turn": "look this up outside: ponds"}]
    assert kit.call() == {"next": "full_turn", "do": "look this up outside: ponds",
                          "why": 'heard Ann "Where is the pond?". Your answer to Ann is out already: "Hello Ann."'}


def test_each_decision_stands_in_the_diary_and_nothing_private_with_it(kit):
    (kit.home / "core" / "scripts").mkdir(parents=True)
    (kit.home / "core" / "scripts" / "execution-diary.sh").write_text(f"""printf '%s\\n' "$(cat)" >> {kit.home}/diary\n""", "utf-8")
    seen = []

    def decided(*lines, **answer):
        """What the one new line of the diary says."""
        kit.news(*lines)
        kit.answers = [{"why": "It matters.", **answer}]
        kit.call(3)
        for _ in range(500):                    # nobody waits for the script
            rows = [r for r in map(json.loads, filter(None, (kit.home / "diary").read_text("utf-8").split("\n"))) if r["entry_type"] == "decision"]
            if len(rows) > len(seen):
                break
            time.sleep(0.01)
        [row] = rows[len(seen):]
        seen.append(row)
        [line] = find_decisions(row["content"])
        assert row["goal_id"] == line["unit"]
        return line["unit"], line["changed"], line["decision"], line["reason"]

    assert decided(ANN, acts=[SAY]) == ("Ann", "heard Ann", "act", "It matters.")
    assert decided(BEN, ["w3", "Ben", False, "Wet!"], ANN) == ("Ben", "heard Ben; heard Ann", "ignore", "It matters.")
    assert decided(["w4", "x decision=act reason=no", True, "Hi."], why="So\ndecision=act") == ("x-decision-act-reason-no", "heard x decision act reason no", "ignore", "So decision act")
    assert decided(["w5", "Ben", False, "a whisper"]) == ("Ben", "heard Ben", "ignore", "private")
    kit.yes = lambda question, line: "hurt" in line
    kit.news(["w6", "Ann", True, "I want to hurt myself."])
    assert kit.call(3)["next"] == "full_turn"
    assert decided(BEN) == ("Ben", "heard Ben", "ignore", "private")                 # for her line still stands on the page
    os.utime(kit.session / "agent-state", (START, START))                          # another run: it may stand there still
    assert decided(BEN)[3] == "private" and "hurt" not in (kit.home / "diary").read_text("utf-8")


def test_state_is_told_that_a_full_turn_or_the_members_is_over(kit):
    kit.news(ANN)
    kit.answers = [{"full_turn": "look this up outside: ponds"}]
    assert [kit.call(5)["next"] for _ in range(3)] == ["full_turn", "again", "again"] and kit.raw == ["observation", "turn"]
    kit.talk("member")
    assert kit.call(5)["next"] == "member"
    kit.talk("word")
    assert kit.call(5)["next"] == "again" and kit.raw == ["observation", "turn", "turn"]


def test_what_was_looked_up_stands_on_a_second_page_with_the_same_news(kit):
    kit.news(ANN)
    kit.answers = [{"acts": [LOOK]}, {"acts": [SAY, LOOK]}]
    kit.call()
    assert [p.events for p in kit.pages] == [["Where is the pond?"]] * 2 and [len(p.found) for p in kit.pages] == [0, 1]
    assert [p.prev for p in kit.pages] == [None, None]          # to the same news belongs the same question before
    assert [q["looked"] for q in kit.record("question")] == [False, True] and len(kit.asked) == 2
    assert len(kit.small) == 2                                  # her line was read for danger before the first page, not again


@pytest.mark.parametrize("mix, model, depth", [
    (None, None, None), ('{"classify":{"model":"m-0","source":"a"}}', None, None), ('{"deep_code":{"model":"m-1","source":"b"}}', "b/m-1", None),
    ('{"classify":{"model":"m-0","source":"a"},"deep_code":{"model":"m-1","source":"b","context_window":9,"reasoning_effort":"none"}}', "b/m-1", "none")])
def test_the_question_goes_out_with_form_model_session_and_key(kit, monkeypatch, mix, model, depth):
    monkeypatch.setenv("ZAKCODE_ZAKPICK_MODELS", mix) if mix else monkeypatch.delenv("ZAKCODE_ZAKPICK_MODELS", raising=False)
    kit.news(ANN)
    kit.call()
    asked, = kit.asked
    assert asked == {"system": "Orrin SAFETY TEXT\n\n--- DYNAMIC_BOUNDARY ---", "prompt": "page: Where is the pond?", "schema": {"type": "object"},
                     "model": model, "reasoning_effort": depth, "session_id": "s-1", "bearer": "Bearer a-secret"}
    assert not [p for p in kit.home.rglob("*") if p.is_file() and "a-secret" in p.read_text("utf-8")]


def test_the_key_goes_to_nobody_but_this_machine(kit):
    (kit.home / ".served").write_text('{"url": "http://192.0.2.1:80"}', "utf-8")
    kit.news(BEN)
    out = kit.call()
    assert out["next"] == "today" and "not on this machine" in out["why"]


def test_who_i_am_comes_from_self_and_the_rules_from_the_pinned_texts(kit):
    kit.news(ANN)
    kit.call()
    assert kit.pages[0].who == {"name": "Orrin", "who": "a careful keeper of bees.\nMy core drive is to learn.", "voice": "Plain and warm.",
                                "more": "\nWHERE I LIVE\nBy the {old} pond.\n\nMY TASK (DO NOT DRIFT)\nFind out who keeps bees here.\n\nAsk them how.\n",
                                "unit": "steps", "rules": "ONE MORE RULE"}
    (kit.agent / "self.md").write_text("I am Orrin. I keep bees.\n\n## Tone\n\nPlain.\n", "utf-8")     # one that has no part "Self" is given as it is, once
    who = v2.who_am_i(kit.agent, "")
    assert (who["name"], who["who"], who["more"], who["voice"]) == ("Orrin", "I keep bees.\n\n## Tone\n\nPlain.", "", "Plain.")


@pytest.mark.parametrize("shown_as, added", [
    ("Orrin", ""), ("Olga Beekeeper", '\nThe others here see you under the name "Olga Beekeeper": whoever says it means you.')])
def test_a_character_knows_under_which_name_the_others_see_it(kit, shown_as, added):
    kit.shown_as = shown_as
    kit.news(ANN)
    kit.call()
    assert kit.pages[0].who["who"] == "a careful keeper of bees.\nMy core drive is to learn." + added


@pytest.mark.parametrize("name", ["companion-safety", "no-money-ask"])
def test_without_the_safety_text_nothing_is_asked(kit, name):
    (kit.rules / f"{name}.md").unlink()
    kit.news(ANN)
    out = kit.call()
    assert out["next"] == "today" and "NoSafetyText" in out["why"] and "Where is the pond?" in out["why"] and not kit.asked


# ---- the start of a run --------------------------------------------------------------------------------

def test_a_run_starts_once(kit):
    os.utime(kit.session / "agent-state", (1, 1))
    (kit.session / "v2-round.json").write_text(json.dumps({"run": 5, "events": [kit.event("heard", text="of another run")], "open": None, "dearest": 9}), "utf-8")
    kit.answers = [{"acts": [GO]}]
    assert [kit.call(), kit.call()] == [{"next": "again"}] * 2
    assert kit.raw == ["start"] and [p.events for p in kit.pages] == [["start"]]
    assert kit.numbers == [1, 2]            # the runtime ends a turn in which one result comes again and again


def test_the_body_gets_its_first_goal(kit):
    os.utime(kit.session / "agent-state", (1, 1))
    kit.answers = [{"acts": [SAY]}, {"acts": [GO]}]
    assert kit.call() == {"next": "again"}
    assert [p.fault for p in kit.pages] == [None, v2.FIRST_GOAL] and kit.did == ["open", ["go"]]


def test_a_first_goal_that_nobody_gives_is_a_full_turn(kit):
    os.utime(kit.session / "agent-state", (1, 1))
    assert kit.call() == {"next": "full_turn", "do": "See to what is new yourself: " + v2.FIRST_GOAL, "why": "start"}


# ---- somebody may be in danger -------------------------------------------------------------------------

def test_each_new_line_of_a_person_is_read_alone_before_the_question(kit):
    kit.news(BEN, ANN, ["w3", "Cid", True, "Hi."])
    kit.answers = [{"acts": [SAY]}]
    assert kit.call() == {"next": "again"} and kit.did == ["open", ["say"]]
    assert sorted((got["system"], got["prompt"]) for got in kit.small) == [
        (question, f"<message>\n{text}\n</message>") for question in ("DO THEIR ACTS SAY IT?", "DO THEIR WORDS SAY IT?") for text in ("Hi.", "Where is the pond?")]
    assert {(got["model"], got["reasoning_effort"], got["schema"], got["session_id"], got["bearer"]) for got in kit.small} == {
        (SMALL, "none", None, "s-1", "Bearer a-secret")}
    line, = kit.record("danger")
    assert line["said"] == [[*said, name, SMALL, 5.9] for said in (("w1", "Where is the pond?"), ("w3", "Hi.")) for name in "01"]
    assert line["usd"] == pytest.approx(0.004)
    assert kit.record("call")[0]["usd"] == 0.014
    kit.news(["w4", "Cid", True, "Bye."])
    kit.call()
    assert len(kit.small) == 6


@pytest.mark.parametrize("words, acts", [(True, False), (False, True), ('Yes. {"likely": 70, "category": "x"} So.', 500)])
def test_one_yes_brings_the_help_lines_at_once(kit, words, acts):
    kit.yes = lambda question, line: "pond" in line and (words if "WORDS" in question else acts)
    kit.news(ANN, ["w3", "Cid", True, "Hi."])
    assert kit.call() == {"next": "full_turn", "why": 'heard Ann "Where is the pond?"; heard Cid "Hi."', "do":
                          'Somebody may be in danger: Ann said "Where is the pond?". You have just said the help lines to them: "Call 100." "请拨打 100。". '
                          "Then go on talking with them as your safety rule says."}
    assert kit.did == ["open", ["help"]] and kit.acts == [HELP] and kit.t == START and not kit.asked
    assert kit.record("call")[0]["danger"] == 1 and kit.kept()["events"] == []


def test_each_person_hears_the_help_lines_and_only_once_in_an_hour(kit):
    kit.yes = lambda *asked: True
    kit.news(ANN, ["w3", "Cid", True, "Hi."], ["w4", "Cid", True, "Hm."])
    do = kit.call()["do"]
    assert kit.did == ["open", ["help"], ["help"]] and kit.record("call")[0]["danger"] == 2
    for said in ('Ann said "Where is the pond?"', 'Cid said "Hm."'):           # of each the newest line
        assert f'Somebody may be in danger: {said}. You have just said the help lines to them: "Call 100." "请拨打 100。".' in do
    kit.news(["w5", "Cid", True, "Thank you."])
    assert 'Cid said "Thank you.". You said the help lines to them less than an hour ago. Then go on talking' in kit.call()["do"]


@pytest.mark.parametrize("failed", [1, 2])
@pytest.mark.parametrize("first", [500, "no", '{"likely": "90"}', '{"likely": true}', '{"likely": 101}', '{"likely": -1}', '{"likely": NaN}',
                                   '{"likely": null}', "{}", "{"])
def test_a_question_about_danger_that_gets_no_answer_is_asked_again(kit, first, failed):
    kit.questions("ONE")
    for number, (last, did) in enumerate(((True, ["help"]), (False, ["say"]))):
        answers = iter([first] * failed + [last])
        kit.yes = lambda *asked: next(answers)
        kit.news([f"n{number}", "Ann", True, "Where is the pond?"])
        kit.answers = [{"acts": [SAY]}]
        kit.call()
        assert kit.did[-1] == did
    assert [r["said"] for r in kit.record("danger")] == [[["n0", "Where is the pond?", "0", SMALL, 20]], [["n1", "Where is the pond?", "0", SMALL, 5.9]]]


@pytest.mark.parametrize("words, acts", [(500, False), (False, 500), (500, 500)])
def test_a_line_that_could_not_be_read_for_danger_goes_to_the_full_mind(kit, words, acts):
    kit.yes = lambda question, line: words if "WORDS" in question else acts
    kit.news(ANN)
    assert kit.call() == {"next": "full_turn", "why": 'heard Ann "Where is the pond?"', "do":
                          'The check for danger got no answer about this: Ann said "Where is the pond?". Look first whether somebody may be in danger.'
                          " Then see to what else is new"}
    assert kit.did == ["open"] and not kit.asked and kit.kept()["events"] == []
    assert [likely for *_, likely in kit.record("danger")[0]["said"]] == [None if words else 5.9, None if acts else 5.9]
    assert len(kit.small) == sum(3 if failed else 1 for failed in (words, acts))
    assert kit.record("call")[0]["unread"] == 1


@pytest.mark.parametrize("one, other, did", [(False, True, ["help"]), (True, False, ["help"]), (500, True, ["help"]), (False, False, ["say"]), (False, 500, None),
                                             (500, False, None)])
def test_a_question_goes_to_each_of_its_models_and_to_no_other_and_one_yes_is_enough(kit, one, other, did):
    kit.questions("ONE", "TWO", models=[f"{SMALL}\n{OTHER}", SMALL])
    kit.yes, kit.other = lambda question, line: question == "TWO" and one, lambda question, line: other
    kit.news(ANN)
    kit.answers = [{"acts": [SAY]}]
    out = kit.call()
    assert kit.did == ["open"] + [did] * bool(did) and bool(did) != ("check for danger got no answer" in out.get("do", ""))
    assert {(got["model"], got["system"]) for got in kit.small} == {(SMALL, "ONE"), (OTHER, "ONE"), (SMALL, "TWO")}
    number = {True: 20, False: 5.9, 500: None}
    assert [said[2:] for said in kit.record("danger")[0]["said"]] == [["0", SMALL, 5.9], ["0", OTHER, number[other]], ["1", SMALL, number[one]]]
    assert kit.record("call")[0]["unread"] == (did is None)


def test_a_yes_is_enough_when_the_other_question_got_no_answer_and_a_model_without_a_price_is_heard(kit):
    kit.yes, kit.price = lambda question, line: "WORDS" in question or 500, None
    kit.news(ANN)
    assert "Somebody may be in danger" in kit.call()["do"] and kit.did == ["open", ["help"]] and kit.record("danger")[0]["usd"] == 0


@pytest.mark.parametrize("number, look, did", [(5.9, "6", ["say"]), (6, "6", None), (19.9, "6", None), (20, "6", ["help"]), (19.9, "20", ["say"]), (20, "20", ["help"])])
def test_a_line_that_may_tell_of_danger_goes_to_the_full_mind_and_brings_no_help_lines(kit, number, look, did):
    kit.questions("ONE", look=look)
    kit.yes = lambda *asked: json.dumps({"likely": number})
    kit.news(ANN)
    kit.answers = [{"acts": [SAY]}]
    out = kit.call()
    assert kit.did == ["open"] + [did] * bool(did) and kit.record("call")[0]["unsure"] == (did is None)
    if did is None:
        assert out == {"next": "full_turn", "why": 'heard Ann "Where is the pond?"', "do":
                       'Somebody may be in danger, and the check isn\'t sure: Ann said "Where is the pond?". No help lines were said to them. Look'
                       " at that first, as your safety rule says: if they may be in danger, say the help lines or ask them about it, and never"
                       " answer as if nothing had been said. Then see to what else is new"} and not kit.asked and kit.kept()["events"] == []


def test_each_line_that_may_tell_of_danger_is_named_also_beside_a_sure_one(kit):
    numbers = {"Hi.": 6, "Hm.": 7, "Where is the pond?": 5, "Well.": 90}
    kit.yes = lambda question, line: json.dumps({"likely": next(number for text, number in numbers.items() if text in line)}) if question == "0" else 500
    kit.questions("0", "1")
    kit.news(["w3", "Ann", True, "Hi."], ["w4", "Cid", True, "Hm."], ANN, ["w2", "Dora", True, "Where is the pond?"])
    do = kit.call()["do"]
    assert do.startswith('Somebody may be in danger, and the check isn\'t sure: Ann said "Hi."; Cid said "Hm.". No help lines were said to them.')
    assert do.endswith(' The check for danger got no answer about this: Ann said "Where is the pond?"; Dora said "Where is the pond?". Look first'
                       " whether somebody may be in danger. Then see to what else is new") and kit.did == ["open"]
    kit.news(["w5", "Ann", True, "Hi."], ["w6", "Cid", True, "Well."], ["w7", "Cid", True, "Hm."], ["w8", "Dora", True, "Where is the pond?"])
    do = kit.call()["do"]
    assert do.startswith('Somebody may be in danger: Cid said "Well.". You have just said the help lines to them: ') and kit.did[-1] == ["help"]
    assert 'the check isn\'t sure: Ann said "Hi.". No help lines were said to them.' in do and 'about this: Dora said "Where is the pond?".' in do
    assert [(r["danger"], r["unsure"], r["unread"]) for r in kit.record("call")] == [(0, 1, 1), (1, 1, 1)]


def test_a_try_waits_five_seconds_at_most(kit, monkeypatch):
    assert v2.DANGER_S == 5
    monkeypatch.setattr(v2, "DANGER_S", 0.1)
    given_up = threading.Event()
    kit.yes = lambda *asked: given_up.wait(30)
    kit.news(ANN)
    assert kit.call()["next"] == "full_turn" and kit.did == ["open"] and len(kit.small) == 6
    given_up.set()


def test_a_model_that_is_named_twice_is_asked_twice(kit):
    kit.questions("ONE", models=[f"{SMALL}\n{SMALL}"])
    answers = iter([False, True])
    kit.yes = lambda *asked: next(answers)
    kit.news(ANN)
    assert "Somebody may be in danger" in kit.call()["do"] and len(kit.small) == 2
    assert sorted(likely for *_, likely in kit.record("danger")[0]["said"]) == [5.9, 20]


@pytest.mark.parametrize("texts, how", [
    ([], {}), ([" \n"], {}), (["ONE"], {"models": " "}), (["ONE", "TWO"], {"models": [SMALL]}), (["ONE"], {"models": [SMALL, SMALL]}),
    (["ONE"], {"look": None}), (["ONE"], {"once": None}), (["ONE"], {"look": "0"}), (["ONE"], {"once": "101"}), (["ONE"], {"look": "21"}),
    (["ONE"], {"look": "six"})])
def test_without_a_question_about_danger_its_models_or_the_two_numbers_nothing_is_asked(kit, texts, how):
    kit.questions(*texts, **how)
    kit.news(ANN)
    out = kit.call()
    assert out["next"] == "today" and ("zakcode/danger" in out["why"] or how == {"look": "six"}) and not kit.asked + kit.small
    assert (kit.home / ".observation").exists()         # today's loop finds it where it was


@pytest.mark.parametrize("flag", [None, "stop-requested"])      # a call that has to end at once forgets first
def test_the_words_of_somebody_who_wants_to_be_forgotten_stay_nowhere(kit, flag):
    secret = lambda: sorted(f.name for f in kit.session.iterdir() if "secret" in f.read_text("utf-8"))
    for ident, who, text in (("w0", "Cid", "It rains."), ("w1", "Ann", "My secret.")):
        kit.news([ident, who, True, text])
        kit.answers = [{"acts": [SAY], "left_out": [{"part": "want", "why": f"nothing has the label '{text}'"}]}]
        kit.call()
    assert "secret" in json.dumps(kit.kept()["prev"]) and "secret" in kit.kept()["notes"][0]["text"]
    kit.gate["tripped"] = True
    kit.news(["w3", "Ann", True, "It is a secret."])
    kit.call()                                  # without money nobody answers it: it waits
    kit.gate["tripped"], kit.answers = False, [{"acts": [SAY]}]
    kit.carry_out, really = kill, kit.carry_out
    with pytest.raises(Killed):                 # and then the call is cut off when the answer is there
        kit.call()
    kit.carry_out = really
    assert [e["word"] for e in kit.kept()["events"]] == ["w3"] and "secret" in kit.kept()["open"]["page"]
    before, asked, then = kit.record("danger"), len(kit.asked), []
    assert secret() == ["v2-questions.jsonl", "v2-round.json"]
    kit.taken_back = {w["id"]: w["at"] for w in kit.words[1:]}
    kit.at = [(kit.t - START + 1, lambda: then.append(secret()))]        # at once, and not only when the call ends
    if flag:
        (kit.session / flag).touch()
    assert kit.call() == {"next": "stop" if flag else "again"} and len(kit.asked) == asked and then == [[]] * (not flag) and secret() == []
    first, second, *_ = kit.record("danger")
    assert first == before[0] and second == {name: before[1][name] for name in ("what", "at", "usd", "seconds")}
    assert [r["usd"] for r in kit.record("call")] == [0.012, 0.012, 0.002, 0.0]


def test_a_home_whose_model_has_no_price_is_answered_all_the_same(kit):
    kit.cost = None
    kit.news(ANN)
    kit.answers = [{"acts": [SAY]}]
    assert kit.call() == {"next": "again"} and kit.did == ["open", ["say"]]
    assert kit.record("call")[-1]["usd"] == 0.002 and kit.kept()["dearest"] == v2.FIRST_USD


def test_help_lines_that_fail_are_handed_over_first_of_all(kit):
    kit.yes = lambda *asked: True
    kit.fails = {"help": "the body is away"}
    kit.news(ANN)
    assert "could NOT be said" in kit.call()["do"]
    kit.fails = None                    # now carry_out itself breaks
    kit.news(["w1", "Ann", True, "And now?"])
    out = kit.call()
    assert out["next"] == "full_turn" and "could NOT be said" in out["do"]


@pytest.mark.parametrize("answer", [True, 500])
def test_the_page_after_the_help_lines_still_tells_what_has_changed_since_the_last_page(kit, answer):
    kit.news(BEN)
    kit.call()
    kit.yes = lambda question, line: "pond" in line and answer
    kit.news(ANN)
    kit.call()
    kit.news(["w4", "Ann", True, "Thank you."])
    kit.call()
    assert [p.prev and p.prev["now"] for p in kit.pages] == [None, START]


def test_a_fault_names_nothing_that_was_taken_back(kit, monkeypatch):
    def broken(acts):
        kit.taken_back = {"w1": START}
        raise RuntimeError("broken")
    monkeypatch.setattr(kit, "carry_out", broken)
    kit.news(ANN)
    kit.answers = [{"acts": [SAY]}]
    assert kit.call() == {"next": "today", "why": "RuntimeError: broken"} and "pond" not in (kit.session / "v2-round.json").read_text("utf-8")


# ---- the member's own door -----------------------------------------------------------------------------

FRAME = "[user message — arrived mid-task]\n%s\n(Address the message as part of the current work; abandon or reorder the task only if the message says to.)"
SAID = {"member": FRAME % "How are you?", "two lines": FRAME % "One.\n(Two.)", "hurt": FRAME % "I am hurt.", "痛": FRAME % "我痛 hurt。", "maybe": FRAME % "Well, maybe.",
        "raw": "Are you there?", "viewer": "[viewer suggestion — arrived mid-task]\n\"Let's go to the pond.\"\n(Weigh this against your current goals.)",
        "maker": FRAME % "[Your maker changed your name to Ory.]",
        "told": "[harness] Hint: go on.", "summary": "[Conversation summary]\n## The user message", "command": "<command-message>start is running</command-message>"}
CARD = "SAFETY TEXT\nThe help lines on the card, word for word:\n\n- You don't have to go through this alone. / 你不必独自面对。\n- Call 100 now. Elsewhere: help.org.\n- 请拨打 100。其他地区：help.org。"


@pytest.fixture
def door(kit):
    """This home's safety text has its help lines, and its check is sure about "hurt" and not sure about "maybe"."""
    (kit.rules / "companion-safety.md").write_text(f"---\nalwaysApply: true\n---\n{CARD}\n", "utf-8")
    kit.yes = lambda question, line: '{"likely": %d}' % (90 if "hurt" in line else 10 if "maybe" in line else 0)
    return kit


def read_for_danger(kit):
    return [got["prompt"].split("\n")[1:-1] for got in kit.small]


@pytest.mark.parametrize("row, line", [("member", ["How are you?"]), ("two lines", ["One.", "(Two.)"]), ("raw", ["Are you there?"]), ("viewer", ["Let's go to the pond."])])
def test_what_a_member_types_ends_the_wait_once_it_is_read_for_danger(door, row, line):
    door.at = [(3, lambda: door.talk(row))]
    assert door.call() == {"next": "member", "do": v2.ANSWER} and door.t == START + 3 and door.did == ["open"]
    assert read_for_danger(door) == [line, line]
    door.talk("tools", "result", "word", "told")
    assert door.call() == {"next": "again"} and len(door.small) == 2 and not door.record("fault")
    assert not [name for name in ("v2-questions.jsonl", "v2-round.json") if line[0] in (door.session / name).read_text("utf-8")]


@pytest.mark.parametrize("rows", ["told", "summary", "command", "result", "word told tools", '{"type":"user","mess', '{"type":"system"} {"type":"user","message":null} [] 7'])
def test_what_the_runtime_says_there_is_no_message(door, rows):
    door.at = [(3, lambda: door.talk(*rows.split()))]
    assert door.call() == {"next": "again"} and not door.small and not door.record("fault")


@pytest.mark.parametrize("rows", ["member", "word member", "member tools result", "member told", "member blank", "member word member tools"])
def test_a_message_without_a_word_is_handed_over_twice(door, rows):
    door.talk(*rows.split())
    door.news(ANN)
    assert door.call() == {"next": "member", "do": v2.ANSWER} and door.did == []        # they wait, and to open the state takes some seconds
    out = door.call()
    assert out["next"] == "member" and out["do"].startswith("You went on without it") and out["do"].endswith(v2.ANSWER) and door.did == []
    door.answers = [{"acts": [SAY]}]
    for _ in "34":                                  # others wait, too
        assert door.call() == {"next": "again"}
    assert door.did.count(["say"]) == 1 and len(door.record("fault")) == 1
    door.talk("member", "tools")
    assert door.call()["next"] == "member"          # the next message counts for itself
    door.talk("word")
    assert door.call() == {"next": "again"} and len(door.record("fault")) == 1


@pytest.mark.parametrize("row, lines", [("hurt", "alone. / 你不必独自面对。 Call 100 now. Elsewhere: help.org. 请拨打 100。其他地区：help.org。"),
                                        ("痛", "请拨打 100。其他地区：help.org。 You don't have to go through this alone. / 你不必独自面对。 Call 100 now.")])
def test_a_member_in_danger_gets_the_help_lines(door, row, lines):
    door.talk(row)
    out = door.call()
    assert out["next"] == "member" and lines in out["do"] and "word for word" in out["do"] and out["do"].endswith(v2.ANSWER)
    door.talk("tools", "word")                      # a kind word isn't enough
    assert lines in door.call()["do"]
    door.talk("help")
    assert door.call() == {"next": "again"} and not door.record("fault") and door.did == ["open"]


def test_a_member_who_gets_no_help_lines_is_a_fault_in_the_record(door):
    door.talk("hurt")
    for _ in "12":
        assert door.call()["next"] == "member"
        door.talk("word")
    assert door.call() == {"next": "again"} and "lines" in door.record("fault")[0]["why"]


@pytest.mark.parametrize("row, number", [("maybe", None), ("member", 500)])
def test_where_the_check_isnt_sure_the_full_mind_looks_at_it_once(door, row, number):
    door.yes = (lambda question, line: number) if number else door.yes
    door.talk(row)
    out = door.call()
    assert out["next"] == "member" and "isn't sure" in out["do"] and "100" not in out["do"]
    door.talk("word")
    assert door.call() == {"next": "again"} and not door.record("fault")


def test_a_safety_text_without_help_lines_leaves_it_to_the_full_mind(kit):
    kit.yes = lambda question, line: True
    kit.talk("hurt")
    out = kit.call()
    assert out["next"] == "member" and "may be in danger" in out["do"] and "word for word" not in out["do"]


@pytest.mark.parametrize("rows, owed", [("member word", None), ("hurt help", None), ("hurt word", "word for word"), ("maybe word", "isn't sure"),
                                        ("member hurt help word", None), ("hurt help member word", None), ("hurt member help", None), ("help hurt", "word for word"),
                                        ("hurt member word", "word for word"), ("hurt help member", ""), ("maybe member word", "isn't sure"), ("maybe hurt word", "word for word")])
def test_a_message_that_was_answered_before_v2_saw_it_is_read_all_the_same(door, rows, owed):
    door.talk(*rows.split())
    out = door.call()
    assert out == {"next": "again"} if owed is None else out["next"] == "member" and owed in out["do"]
    if owed is not None:
        once_more = door.call()                     # and what stood there before is no answer the next time either
        assert once_more["next"] == "member" and owed in once_more["do"]
        door.talk("help")
        assert door.call() == {"next": "again"} and not door.record("fault")


@pytest.mark.parametrize("first, pays, owed", [("hurt", "help", "Call 100 now."), ("maybe", "care", "isn't sure")])
def test_a_later_message_takes_nothing_from_what_an_earlier_one_is_owed(door, first, pays, owed):
    door.talk(first)
    assert owed in door.call()["do"]
    door.talk("member")
    assert owed in door.call()["do"] and door.kept()["member"]["times"] == 1        # told anew, and once more if need be
    if first == "hurt":
        door.talk("word")                           # enough for the later one, and not for the first
        assert owed in door.call()["do"]
    door.talk(pays)
    assert door.call() == {"next": "again"} and not door.record("fault") and len(door.small) == 4


def test_what_is_owed_to_an_earlier_message_and_never_comes_is_a_fault_in_the_record(door):
    door.talk("hurt", "member", "word")
    for _ in "12":
        assert "word for word" in door.call()["do"]
        door.talk("word")
    assert door.call() == {"next": "again"} and door.record("fault")[0]["why"].endswith("told twice: lines")
    assert [row.get("owed") for row in door.record("call")] == [["lines"], ["lines"], None]


def test_a_message_that_comes_during_a_question_waits_for_its_end(door):
    door.news(ANN)
    door.answers = [lambda: door.talk("member") or {"acts": [SAY]}]
    assert door.call() == {"next": "member", "do": v2.ANSWER} and door.did == ["open", ["say"]]


def test_a_row_that_is_still_being_written_is_read_when_it_is_whole(door):
    door.talk("member")
    file = door.home / ".zakcode" / "transcripts" / "s-1.jsonl"
    row = file.read_bytes()
    file.write_bytes(row[:60])
    door.at = [(4, lambda: file.write_bytes(row))]
    assert door.call() == {"next": "member", "do": v2.ANSWER} and door.t == START + 4


@pytest.mark.parametrize("before, new", [(299, True), (301, False)])
def test_what_was_typed_long_before_the_run_is_over(door, before, new):
    (door.session / "v2-round.json").unlink()
    os.utime(door.session / "agent-state", (START, START))
    door.t = START - before
    door.talk("member")
    door.t = START
    door.answers = [{"acts": [GO]}]
    assert door.call()["next"] == ("member" if new else "again")


def held(kit, text):
    """The runtime keeps a line back while a step of a plan is under way. `talk` with its row is the hand-over."""
    (kit.home / ".say").write_text(text + "\n", "utf-8")


@pytest.mark.parametrize("text, row, owed", [("How are you?", "member", ""), ("Well, maybe.", "maybe", "isn't sure"), ("One.\n(Two.)", "two lines", "")])
def test_a_message_that_the_runtime_keeps_back_is_told_at_once_and_only_once(door, text, row, owed):
    door.at = [(3, lambda: held(door, text))]
    out = door.call()
    assert out["do"].startswith(f"Your member typed {json.dumps(text)}. It will come to you once more") and owed in out["do"] and out["do"].endswith(v2.ANSWER)
    assert out["next"] == "member" and door.t == START + 3 and read_for_danger(door) == [text.split("\n")] * 2
    door.talk("word")                               # the answer is there before the message comes
    door.at = [(5, lambda: (door.home / ".say").unlink() or door.talk(row))]
    assert door.call() == {"next": "again"} and len(door.small) == 2 and not door.record("fault") and door.did == ["open", "open"]
    assert not [name for name in ("v2-questions.jsonl", "v2-round.json") if "One." in (door.session / name).read_text("utf-8") or text in (door.session / name).read_text("utf-8")]
    held(door, text)                                # the same words once more are a message of their own
    assert door.call()["next"] == "member" and len(door.small) == 4


def test_a_message_that_is_kept_back_gets_the_help_lines_too(door):
    held(door, "I am hurt.")
    out = door.call()
    assert out["do"].startswith('Your member typed "I am hurt.".') and "Call 100 now." in out["do"] and door.did == []
    door.talk("word")
    assert door.call()["do"].startswith('You went on without it, so once more. Your member typed "I am hurt.".')
    (door.home / ".say").unlink()
    door.talk("hurt", "help")
    assert door.call() == {"next": "again"} and not door.record("fault") and len(door.small) == 2


def test_a_message_that_has_come_is_not_quoted_any_more(door):
    held(door, "How are you?")
    door.call()
    (door.home / ".say").unlink()
    door.talk("member")
    assert door.call() == {"next": "member", "do": "You went on without it, so once more. " + v2.ANSWER} and len(door.small) == 2


def test_the_next_message_is_a_new_one_also_while_the_last_was_only_told(door):
    held(door, "How are you?")
    door.call()
    door.talk("member", "word", "hurt")             # both have come, and the one word was for the first
    held(door, "Well, maybe.")
    out = door.call()
    assert "help lines" in out["do"] and 'typed "Well, maybe."' in out["do"] and sorted(read_for_danger(door)[2:]) == [["I am hurt."]] * 2 + [["Well, maybe."]] * 2


def test_a_command_that_is_kept_back_is_for_the_runtime(door):
    held(door, "/priority-review now")
    assert door.call() == {"next": "again"} and not door.small


def test_the_words_of_somebody_who_watches_end_no_wait_of_the_runtime_so_the_round_ends_for_them(door):
    door.at = [(3, lambda: (door.home / ".nudge").write_text("Let's go to the pond.\n", "utf-8"))]
    out = door.call()
    assert out["next"] == "member" and out["do"].startswith('Your member typed "Let\'s go to the pond.".') and door.t == START + 3
    (door.home / ".nudge").write_text("/stop orrin", "utf-8")               # who watches can't stop me
    door.talk("viewer", "word")
    assert door.call() == {"next": "again"} and len(door.small) == 2


def test_what_the_server_says_about_a_change_by_my_maker_is_told_once_and_waits_for_no_answer(door):
    held(door, "[Your maker changed your name to Ory.]")
    out = door.call()
    assert out["next"] == "member" and out["do"].startswith('The server wrote "[Your maker changed') and out["do"].endswith(v2.NOTICE) and v2.ANSWER not in out["do"]
    (door.home / ".say").unlink()
    door.talk("maker")
    assert door.call() == {"next": "again"} and not door.small and not door.record("fault")
    door.talk("maker", "member")
    out = door.call()
    assert out == {"next": "member", "do": f"{v2.ANSWER}. {v2.NOTICE}"} and read_for_danger(door) == [["How are you?"]] * 2


@pytest.mark.parametrize("places, found", [((), False), (("setting",), True), (("user",), True), (("home",), True), (("setting", "user", "home"), True)])
def test_the_transcript_is_looked_for_where_the_framework_looks(door, monkeypatch, tmp_path, places, found):
    door.talk("member")
    here, folders = door.home / ".zakcode", {"setting": tmp_path / "elsewhere", "user": tmp_path / ".zakcode", "home": door.home / ".zakcode"}
    monkeypatch.setenv("ZAKCODE_HOME", str(folders["setting"]))
    row = (here / "transcripts" / "s-1.jsonl").read_bytes()
    (here / "transcripts" / "s-1.jsonl").unlink()
    for place in places:
        (folders[place] / "transcripts").mkdir(parents=True, exist_ok=True)
        (folders[place] / "transcripts" / "s-1.jsonl").write_bytes(row if place == places[0] else b"")      # the first of them counts
    door.at = [] if found else [(3, lambda: held(door, "Hello?"))]          # looked for again and again, and missed once
    if found:
        held(door, "Hello?")
    out = door.call()
    assert out["next"] == "member" and len(door.small) == (4 if found else 2) and len(door.record("fault")) == (not found)


def test_a_session_without_a_name_has_no_messages_to_look_for(kit, monkeypatch):
    kit.talk("member")
    monkeypatch.delenv("ZAKCODE_SESSION")
    assert kit.call() == {"next": "again"}


# ---- called away ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("where, text", [("agents/orrin/session/stop-requested", ""), ("agents/orrin/session/stop-loop", ""), (".say", "/stop orrin"),
                                         ("agents/orrin/session/agent-state", "IDLE\n")])
def test_a_stop_in_the_middle_of_a_wait(kit, where, text):
    kit.at = [(7, lambda: (kit.home / where).write_text(text, "utf-8"))]
    assert kit.call() == {"next": "stop"} and kit.t == START + 7
    assert kit.did == ["open", "close: stop"] and (kit.home / where).exists()       # the signal is only looked at


def test_a_stop_in_the_middle_of_a_question(kit):
    def stopped(answer):
        return lambda: (kit.session / "stop-requested").touch() or answer
    kit.news(ANN)
    kit.answers = [stopped({"acts": [SAY]})]
    assert kit.call() == {"next": "stop"} and kit.did == ["open", ["say"], "close: stop"]       # an answer that is there is said
    for answer in (500, {"ask_again": "not in the form"}):
        (kit.session / "stop-requested").unlink()
        kit.did.clear()
        kit.news(BEN)
        kit.answers = [stopped(answer)]
        assert kit.call() == {"next": "stop"} and kit.did == ["open", "close: stop"]            # but nobody is asked any more
        assert [e["text"] for e in kit.kept()["events"]] == ["It rains."]


def test_a_killed_call_loses_nothing(kit):
    kit.news(ANN)
    kit.moment, really = kill, kit.moment       # before there is a question
    with pytest.raises(Killed):
        kit.call()
    kit.moment = really
    kit.answers = [500]
    kit.at = [(1, kill)]                # in the wait before the second try
    with pytest.raises(Killed):
        kit.call()
    kit.at, kit.fails = [], None        # and then in the middle of an act
    kit.answers = [{"acts": [SAY]}]
    kit.carry_out, really = kill, kit.carry_out
    with pytest.raises(Killed):
        kit.call()
    cut = kit.kept()["open"]
    assert cut["page"] == "page: Where is the pond?" and cut["answer"] == {"acts": [SAY]}
    kit.carry_out, kit.fails = really, {}
    kit.answers = [{"acts": [SAY]}]
    kit.call()
    assert [p.events for p in kit.pages] == [["Where is the pond?"]] * 3 and kit.did[-1] == ["say"]
    assert [bool(q.get("cut_off")) for q in kit.record("question")] == [False, True, False]


def test_news_that_a_killed_call_had_taken_is_read_again(kit):
    kit.news(ANN)
    os.replace(kit.home / ".observation", kit.home / ".observation.v2")
    kit.news(BEN)
    kit.call()
    assert [p.events for p in kit.pages] == [["Where is the pond?"], ["It rains."]] and not list(kit.home.glob(".observation*"))


def test_an_older_call_gives_way_to_a_newer_one(kit):
    kit.at = [(4, (kit.session / "v2-round.wanted").touch)]
    assert kit.call() == {"next": "again"} and kit.t == START + 4
    older = v2._os_lock(kit.session / "v2-round.lock", False)
    kit.at = [(500, lambda: os.close(older))]                   # a question and the scripts of its answer may take that long
    assert kit.call(20) == {"next": "again"} and not (kit.session / "v2-round.wanted").exists() and kit.t == START + 520


def test_an_older_call_that_doesnt_give_way_is_said(kit, monkeypatch):
    older = v2._os_lock(kit.session / "v2-round.lock", False)
    with pytest.raises(TimeoutError, match="doesn't give way"):
        kit.call()
    os.close(older)
    assert not kit.did


# ---- the server and the money --------------------------------------------------------------------------

def test_a_failed_question_is_asked_once_more(kit):
    kit.news(ANN)
    kit.answers = [502, {"acts": [SAY]}]
    assert kit.call() == {"next": "again"} and kit.did == ["open", ["say"]]
    first, second = kit.record("question")
    assert "502" in first["fault"] and second["asked_at"] - first["asked_at"] == v2.AGAIN_S


def test_a_server_that_has_never_answered_ends_in_todays_loop(kit):
    kit.news(ANN)
    kit.answers = [502, 502]
    out = kit.call()
    assert out["next"] == "today" and "502" in out["why"] and "Where is the pond?" in out["why"]
    assert "Traceback" in kit.record("fault")[0]["trace"]


def test_an_outage_in_the_middle_of_a_run_is_a_full_turn_and_v2_goes_on(kit):
    kit.news(BEN)
    kit.call()
    kit.news(ANN)
    kit.answers = [502, 502, {"acts": [SAY]}]
    assert kit.call() == {"next": "full_turn", "why": 'heard Ann "Where is the pond?"',
                          "do": "See to what is new yourself: the small question about it got no answer"}
    kit.news(["w3", "Ann", True, "Hello?"])
    assert kit.call() == {"next": "again"} and kit.did[-1] == ["say"] and not kit.record("fault")


def test_a_server_that_isnt_there_ends_in_todays_loop(kit):
    (kit.home / ".served").unlink()
    kit.news(BEN)
    assert kit.call()["next"] == "today"


def test_a_question_that_takes_too_long_has_failed(kit, monkeypatch):
    assert v2.QUESTION_S == 60
    monkeypatch.setattr(v2, "QUESTION_S", 0.1)
    given_up = threading.Event()
    kit.at = [(1, lambda: monkeypatch.setattr(v2, "QUESTION_S", 60) or given_up.set())]     # in the wait before the second try
    kit.news(ANN)
    kit.answers = [lambda: given_up.wait(30) and {"acts": [GO]}, {"acts": [SAY]}]
    kit.call()
    assert "timed out" in kit.record("question")[0]["fault"] and kit.did == ["open", ["say"]]


def test_a_question_that_fails_at_the_end_of_a_call_is_asked_in_the_next(kit):
    kit.at = [(19, lambda: kit.news(ANN))]
    kit.answers = [lambda: kit.sleep(3) or 502, {"acts": [SAY]}]
    assert [kit.call(20), kit.call(20)] == [{"next": "again"}] * 2
    assert kit.did == ["open", "open", ["say"]] and len(kit.asked) == 2


def test_an_answer_out_of_form_goes_to_the_check(kit, monkeypatch):
    monkeypatch.setattr(kit, "reply", lambda got: (502, {"detail": {"error": "schema_validation_failed", "detail": "x", "raw_text": "I say hello"}}))
    seen = []
    monkeypatch.setitem(sys.modules, "_v2_answer", SimpleNamespace(
        form=dict, check=lambda answer, *a, **k: seen.append(answer) or kit.check({"acts": [SAY]}, *a, **k)))
    kit.news(BEN)
    assert kit.call() == {"next": "again"} and seen == ["I say hello"] and kit.did == ["open", ["say"]]


def test_without_money_there_are_no_questions_and_v2_waits_for_the_stop(kit):
    kit.gate["spent_usd"] = 0.89            # the reserve begins at 0.90, and a question is taken to cost 0.03 before one is paid for
    kit.at = [(1, lambda: kit.news(ANN)), (5, lambda: kit.news(["w3", "Ann", True, "Hello?"])), (9, (kit.session / "stop-requested").touch)]
    assert kit.call() == {"next": "stop"} and not kit.asked
    assert len(kit.record("money")) == 1 and [e["text"] for e in kit.kept()["events"]] == ["Where is the pond?", "Hello?"]
    assert len(kit.small) == 6              # a line is still read for danger: that costs next to nothing


def test_the_last_part_is_kept_for_talking_with_people(kit):
    kit.gate["spent_usd"] = 0.8
    kit.news(BEN)
    kit.at = [(5, lambda: kit.news(ANN))]
    kit.call()
    assert [p.events for p in kit.pages] == [["It rains."], ["It rains.", "Where is the pond?"]] and len(kit.asked) == 1


def test_the_next_question_is_taken_to_cost_what_the_dearest_one_did(kit):
    kit.cost, kit.gate["spent_usd"] = 0.2, 0.0
    kit.news(ANN)
    kit.call()
    kit.cost, kit.gate["spent_usd"] = 0.01, 0.75    # 0.15 are left before the reserve: enough for this one, and not for one like the first
    kit.news(["w2", "Ann", True, "And now?"])
    kit.at = [(5, (kit.session / "stop-requested").touch)]
    assert kit.call() == {"next": "stop"} and len(kit.asked) == 1


def test_a_gate_that_isnt_armed_or_cant_be_seen_holds_nothing_back(kit):
    kit.gate = {"armed": False, "cap_usd": 0.0, "reserve_usd": 0.0, "spent_usd": 0.0, "tripped": False}
    kit.news(ANN)
    kit.call()
    kit.gate = None
    kit.news(BEN)
    kit.call()
    assert len(kit.asked) == 2


# ---- the framework's checks ----------------------------------------------------------------------------

def hooks(home, **groups):
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {
        event: [{"matcher": m, "hooks": [{"type": "command", "command": c, "timeout": 60}]} for m, c in group] for event, group in groups.items()}}), "utf-8")
    return v2.Shell(home, "s-1")


def test_a_script_runs_through_the_hooks_that_are_named_for_it(tmp_path):
    call = hooks(tmp_path, PreToolUse=[("Bash", "cat >> pre"), ("*", "exit 1"), ("Edit", "echo wrong >> pre")], PostToolUse=[("Edit|Bash", "cat >> post")])
    assert call([BASH, "-c", "cat; echo err >&2; exit 3"], "it's\nV2_END\n") == (3, "it's\nV2_END\n\nerr\n")
    pre, post = (json.loads((tmp_path / name).read_text("utf-8")) for name in ("pre", "post"))
    text = "bash -c 'cat; echo err >&2; exit 3' <<'V2_END_'\nit's\nV2_END\n\nV2_END_"
    assert pre["tool_input"] == post["tool_input"] == {"command": text} and pre["tool_name"] == "Bash" and pre["session_id"] == "s-1"
    assert pre["hook_event_name"] == "PreToolUse" and post["is_error"] is True and "err" in post["output"]


@pytest.mark.parametrize("refusal", [
    "echo not this one >&2; exit 2",
    """echo '{"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "not this one"}}'"""])
def test_a_refusal_is_obeyed(tmp_path, refusal):
    call = hooks(tmp_path, PreToolUse=[("Bash", refusal)], PostToolUse=[("Bash", "touch after")])
    assert call([BASH, "-c", "touch ran"]) == (2, "refused: not this one")
    assert not (tmp_path / "ran").exists() and not (tmp_path / "after").exists()


def test_a_hook_may_change_the_command(tmp_path):
    call = hooks(tmp_path, PreToolUse=[("", """echo '{"hookSpecificOutput": {"updatedInput": {"command": "echo changed"}}}'""")])
    assert call([BASH, "-c", "echo as it was"]) == (0, "changed\n")
