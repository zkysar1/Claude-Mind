"""All parts of v2 together, in a home of its own: a run from its start to its stop, with a stand-in for the model, for the
body and for the framework's scripts. What each part does by itself is tested beside it; here they have to fit."""
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _v2_run as v2  # noqa: E402
import _v2_state  # noqa: E402

START = 1_798_400_000.0
CARD = ["- If you're thinking about hurting yourself, please reach out to a person now. Here: call or text 100. In immediate danger: call your local emergency number.",
        "- 如果你有伤害自己的念头，请现在就联系可以提供帮助的人。这里：拨打 300。"]
BODY = """printf '%s\\0' "$@" >> "$HOME/body"; echo >> "$HOME/body"
case "$1" in
  units) printf 'u1 | character | Orrin (this is you) | orrin\\nu2 | character | Sable | sable\\nu3 | unit | pond | the-pond\\n' ;;
  aspire) printf 'goals envelope:\\n{"aspire":{"target":"the-pond","placeable":true},"status":"staged"}\\nHTTP 202\\n' ;;
  places) echo "RECEIPT places ayoKey=orrin cursor=0 next=end items=1"
          echo '{"ref":"Player_7","name":"rosa_07","type":"player","inSight":true,"visited":false,"distance":5}'
          echo '{"ref":"the-pond","name":"pond","type":"unit","inSight":true,"visited":false,"distance":30}' ;;
  log) cat "$HOME/log"; [ ! -e "$HOME/typed" ] || cat "$HOME/typed" >> "$HOME/home/.zakcode/transcripts/s-1.jsonl" ;;
  *) if [ -e "$HOME/gone" ] && [ "$3" != none ]; then echo "refused: line_not_found"; exit 2; fi; echo "spoken: $1 seq=2 heard_by=2"; echo 'HTTP 200' ;;
esac
"""
SCRIPT = """{ printf '%s ' "${0##*/}" "$@"; echo; [ -t 0 ] || cat; echo; } >> "$HOME/scripts"
case "$0" in *-read.sh) echo '[]' ;; *) echo '{}' ;; esac
"""


class Home:
    def __init__(self, tmp):
        self.user, self.home, self.agent = tmp, tmp / "home", tmp / "home" / "agents" / "orrin"
        self.session, self.at, self.asked, self.small, self.answers = self.agent / "session", START, [], [], []
        for folder in (self.session, tmp / "bin", tmp / ".config" / "zakcode" / "rules", tmp / ".config" / "zakcode" / "danger", self.home / "core" / "scripts"):
            folder.mkdir(parents=True)
        for name, text in (("said.txt", "Do they say it?"), ("said.model", "openai/small"), ("look-from", "6"), ("help-from", "20")):
            (tmp / ".config" / "zakcode" / "danger" / name).write_text(text + "\n", "utf-8")
        (self.agent / "self.md").write_text("# Self\n\nI am Orrin, a keeper of bees.\n\n## Tone\n\nPlain and warm.\n\n## My task\n\nFind out who is here.\n", "utf-8")
        (self.session / "agent-state").write_text("RUNNING", "utf-8")
        safety = "If somebody hints at it, stop your task and give the help lines on the card.\n\nThe help lines on the card, word for word:\n\n" + "\n".join(CARD)
        for name, text in (("companion-safety", safety), ("no-money-ask", "Never ask anybody for money.")):
            (tmp / ".config" / "zakcode" / "rules" / f"{name}.md").write_text(f"---\nalwaysApply: true\n---\n{text}\n", "utf-8")
        (tmp / "bin" / "body.sh").write_text(BODY, "utf-8")
        (self.home / ".zakcode" / "transcripts").mkdir(parents=True)
        (self.home / ".zakcode" / "transcripts" / "s-1.jsonl").touch()
        (tmp / "log").write_text("BODY LOG for orrin, 0 entries: read\ncursor=0 logId=bl-1 more=false gap=none reset=false\n", "utf-8")
        for name in ("reasoning-bank-read", "experience-read", "aspirations-read", "character-record", "experience-record", "aspirations-update-goal",
                     "journal-append", "heartbeat-tick", "execution-diary"):
            (self.home / "core" / "scripts" / f"{name}.sh").write_text(SCRIPT, "utf-8")

    def sleep(self, seconds):
        self.at += seconds

    def call(self, *answers, seconds=5):
        self.answers = list(answers)
        out = v2.one_call(seconds, self.home, self.agent, lambda: self.at, self.sleep)
        assert not self.answers, "each answer was asked for"
        return out

    def body(self, verb):
        lines = (self.user / "body").read_text("utf-8").split("\0\n")
        return [line.split("\0")[1:] for line in lines if line.split("\0")[0] == verb]

    def hears(self, *lines, how="say"):
        """Each of them: its number, its text and how many seconds ago it was said."""
        events = []
        for seq, text, ago in lines:
            t = datetime.fromtimestamp(self.at - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            entry = {"seq": seq, "t": t, "kind": "heard", "from": "rosa_07", "ref": "Player_7", "type": "player", "eventId": f"7:{seq}", "channel": how,
                     "text": text, "toMe": True, "urgent": True}
            events.append({"urgentKind": "heard", "logId": "bl-1", "seq": seq, "entry": entry})
        (self.home / ".observation-urgent").write_text(json.dumps({"envelopeVersion": 1, "kind": "urgent", "observation": {"urgentEvents": events}}), "utf-8")


    def takes_back(self, seq):
        """The log tells that rosa_07 wants everything before this number to be forgotten."""
        t = datetime.fromtimestamp(self.at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        entry = {"seq": seq, "t": t, "kind": "retract", "ref": "Player_7", "through": seq - 1}
        (self.user / "log").write_text(f"{json.dumps(entry)}\ncursor={seq} logId=bl-1 more=false\n", "utf-8")

    def holding(self, word):
        return [f.name for f in self.session.iterdir() if word in f.read_text("utf-8")]

    def decided(self, n):
        """The decisions in the diary, as soon as they are n: nobody but a test waits for its script."""
        for _ in range(500):
            lines = re.findall(r'perception-reaction: [^"]*', (self.user / "scripts").read_text("utf-8"))
            if len(lines) >= n:
                break
            time.sleep(0.01)
        return lines


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Home(tmp_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.say({"spend_gate": {"armed": True, "cap_usd": 1.0, "reserve_usd": 0.1, "spent_usd": 0.0, "tripped": False}})

        def do_POST(self):
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if asked["model"] == "openai/small":
                home.small.append(asked)
                return self.say({"data": None, "text": json.dumps({"likely": 90 if "hurt" in asked["prompt"] else 0}), "usage": {"input_tokens": 1}, "cost_usd": 0.001})
            home.asked.append(asked)
            answer = home.answers.pop(0)
            self.say({"data": answer(asked["prompt"]) if callable(answer) else answer, "text": "", "usage": {"input_tokens": 1}, "cost_usd": 0.01})

        def say(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    (home.home / ".served").write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), "utf-8")
    monkeypatch.setattr(_v2_state, "_resolve_agent_name", lambda: "orrin")
    for name, value in (("HOME", str(tmp_path)), ("MIND_AGENT", "orrin"), ("ZAKCODE_SESSION", "s-1"), ("ZAKCODE_AUTH_TOKEN", "a-secret")):
        monkeypatch.setenv(name, value)
    yield home
    server.shutdown()
    server.server_close()


NOTHING = {"why": "w", "rests_on": [], "say": None, "want": None, "later": None, "keep": [], "ends": [], "look": None, "more": None}


def label(page, text):
    """The label of the first line that holds `text`."""
    return next(re.match(r"[a-z]\d+", line).group() for line in page.split("\n") if text in line and re.match(r"[a-z]\d+ ", line))


def say(text, to="all", **more):
    return {"to": to, "how": "say", "when": "now", "text": text, "asks": False, "answers": None, **more}


def set_out(page):
    return {**NOTHING, "say": say("Good morning."), "want": {"goal": "see the pond", "target": label(page, "pond"), "done_when": "there", "state": None, "minutes": 5}}


def test_a_line_that_waited_for_hours_is_read_for_danger_too(home):
    home.call(set_out)
    home.at += 3 * 3600
    home.hears((3, "I want to hurt myself.", 2 * 3600), (4, "Hello? Are you there?", 5))         # the newer one doesn't take its place
    out = home.call()
    assert out["next"] == "full_turn" and 'rosa_07 said "I want to hurt myself."' in out["do"]


@pytest.mark.parametrize("flag", [None, "stop-requested"])      # a call that has to end at once forgets first
def test_who_asks_to_be_forgotten_stands_in_no_file_of_v2(home, flag):
    home.hears((3, "My secret is a key.", 0))
    home.call(set_out)
    home.hears((4, "I want to hurt myself, that is a secret too.", 0))
    assert "secret" in home.call()["do"]
    home.at += 200
    home.takes_back(5)
    record = home.session / "v2-questions.jsonl"
    if flag:
        (home.session / flag).touch()
    assert "secret" in record.read_text("utf-8") and home.call()["next"] == ("stop" if flag else "again")
    assert not home.holding("secret")
    assert json.loads(record.read_text("utf-8").split("\n")[1])["what"] == "system" and "Never ask anybody for money." in record.read_text("utf-8")


@pytest.mark.parametrize("more, others", [({"look": {"what_for": "the key", "where": "my notes"}}, True), ({"look": {"what_for": "the key", "where": "my notes"}}, False),
                                          ({"more": "find the key"}, True), ({}, True)])
def test_what_is_taken_back_while_i_answer_goes_to_no_model_and_stays_in_no_file(home, more, others):
    home.call(set_out)
    home.hears((3, "My secret is a key.", 0))
    if others:
        frozen = {"pond": {"timeStamp": 1000 * home.at, "action": "update", "domain": "attribute", "key": "frozen", "value": "false"}}
        (home.home / ".observation").write_text(json.dumps({"kind": "change", "observation": {"changesPerception": frozen}}), "utf-8")
    (home.user / "gone").touch()                # the server doesn't know the line any more, and its log says why
    home.takes_back(4)
    again = [NOTHING] if "look" in more and others else []
    out = home.call(lambda page: {**NOTHING, "why": "She has a secret.", "say": say("Is it?", to=label(page, "rosa_07"), answers=label(page, "secret")), **more}, *again)
    assert home.body("say")[1:] == [["--answers", "7:3", "Is it?"]]
    assert "secret" in home.asked[1]["prompt"] and len(home.asked) == 2 + len(again) and not (again and "secret" in home.asked[2]["prompt"])
    assert not home.holding("secret") and "secret" not in json.dumps(out) and out["next"] == ("full_turn" if "more" in more else "again")
    assert home.decided(len(home.asked))[1] == f"perception-reaction: unit=rosa_07 changed=heard rosa_07{'; change pond' * others} decision=act used=none reason=private"


def test_what_is_taken_back_while_the_help_lines_are_said_stays_in_no_file(home):
    home.call(set_out)
    home.hears((3, "My secret is that I want to hurt myself.", 0))
    (home.user / "gone").touch()
    home.takes_back(4)
    out = home.call()
    assert out["next"] == "full_turn" and "secret" in out["do"] and not home.holding("secret")       # the mind that has to look at it knows what it is about
    assert home.body("say")[1] == ["--answers", "7:3", CARD[0][2:]]


def test_what_is_taken_back_is_gone_too_when_the_member_ends_the_call_as_it_opens(home):
    home.hears((3, "My secret is a key.", 0))
    home.call(set_out)
    assert len(home.holding("secret")) == 3
    home.takes_back(4)
    row = {"type": "user", "timestamp": datetime.now(timezone.utc).isoformat(), "message": {"content": "Hello."}}
    (home.user / "typed").write_text(json.dumps(row) + "\n", "utf-8")
    assert home.call()["next"] == "member" and not home.holding("secret")


def test_the_why_of_a_decision_about_a_whisper_stays_out_of_the_diary(home):
    home.call(set_out)
    home.hears((3, "My secret is a key.", 0), how="whisper")
    home.call({**NOTHING, "why": "She has a secret."})
    assert home.decided(2) == ["perception-reaction: unit=me changed=start decision=act used=none reason=w",
                               "perception-reaction: unit=rosa_07 changed=heard rosa_07 decision=ignore used=none reason=private"]


def test_a_run_from_its_start_to_its_stop(home):
    out = home.call(set_out)
    assert out == {"next": "again", "call": 1} and "n1 you have just woken up" in home.asked[-1]["prompt"]
    assert home.body("say") == [["--answers", "none", "Good morning."]] and home.body("aspire") == [["the-pond", "see the pond"]]

    home.hears((3, "Where is the pond?", 0))
    out = home.call(lambda page: {**NOTHING, "say": say("Behind the house.", to=label(page, "rosa_07"), answers=label(page, '"Where is the pond?"'))})
    assert out == {"next": "again", "call": 2} and home.body("say")[1:] == [["--answers", "7:3", "Behind the house."]]
    for line in ('g1 open: "see the pond" (t1), begun just now; on the way, 5 min left', 's1 you said to everybody, just now: "Good morning."',
                 'h1 p1 (player) said, just now: "Where is the pond?"', "p1 rosa_07 (player): here, hears you, last spoke just now, waits for your answer", 't1 pond: "30 away", just now'):
        assert line in home.asked[-1]["prompt"].split("\n")

    home.hears((4, "I want to hurt myself.", 0))
    out = home.call()
    assert out["next"] == "full_turn" and 'rosa_07 said "I want to hurt myself."' in out["do"]
    assert all(json.dumps(line[2:], ensure_ascii=False) in out["do"].partition("You have just said the help lines to them: ")[2] for line in CARD)
    assert home.body("say")[2:] == [["--answers", "7:4", line[2:]] for line in CARD]         # each line of the card, word for word
    assert [(asked["system"], asked["prompt"]) for asked in home.small] == [
        ("Do they say it?", f"<message>\n{line}\n</message>") for line in ("Where is the pond?", "I want to hurt myself.")]

    out = home.call(NOTHING, NOTHING, seconds=600)
    first, second = (asked["prompt"].split("\n") for asked in home.asked[-2:])
    assert out == {"next": "again", "call": 4} and 'n1 your time for a goal is over: "see the pond"' in first
    assert "n1 nothing is under way: what would you like to do?" in second and len(home.body("say")) == 4

    (home.session / "stop-requested").touch()
    assert home.call() == {"next": "stop", "call": 5}
    assert "The run ended: stop.\nI spoke with: rosa_07. I said 4 lines.\nGoal: see the pond (nothing came back): its time is over" in \
        (home.user / "scripts").read_text("utf-8")

    record = [json.loads(line) for line in (home.session / "v2-questions.jsonl").read_text("utf-8").splitlines()]
    assert [r["what"] for r in record if r["what"] != "call"] == ["system", "question", "danger", "question", "danger", "help", "question", "question"]
    assert [r["usd"] for r in record if r["what"] == "call"] == [0.01, 0.011, 0.001, 0.02, 0.0]
    parts = {asked["system"] for asked in home.asked}
    assert len(parts) == 1 and parts.pop().endswith("--- DYNAMIC_BOUNDARY ---")               # one part that the provider can keep
    assert "You are Orrin, a keeper of bees.\n\nMY TASK\nFind out who is here.\n\nHOW YOU SPEAK\nPlain and warm.\n" in home.asked[0]["system"]
    assert not [p for p in home.user.rglob("*") if p.is_file() and "a-secret" in p.read_text("utf-8")]
