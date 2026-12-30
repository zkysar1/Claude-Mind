#!/usr/bin/env python3
"""The round of v2: one long tool call in the Mind's session, made again and again (v2-run.sh).

It waits without a model. When something is told to the Mind it asks one question, checks the answer, carries it out,
writes it down and waits again. It prints ONE line of JSON, and that is all that the session's model reads of it:

  {"next": "again"}                             time is up: call me again
  {"next": "full_turn", "do": ..., "why": ...}  do this with your own hands and tools, then call me again
  {"next": "member", "do": ...}                 the member wrote, and only what you write as text reaches them: answer, then call me again
  {"next": "stop"}                              a stop was asked for
  {"next": "off"}                               the switch is off: nothing was read, written or asked
  {"next": "today", "why": ...}                 something broke that v2 can't mend: run today's loop

"call" stands in it, too, the number of this call in the run. The runtime takes a call that is made three times in a row
for a loop that hangs, and so it does with a result that comes three times: so each has its number.

What the parts hand to each other stands in _v2_shapes.py. This file knows no store and no page.
"""
import argparse
import ast
import contextlib
import hashlib
import http.client
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from _evolution_spool import _os_lock
from _fileops import durable_write_text
from _paths import AGENT_DIR, PROJECT_ROOT, SESSION_DIRNAME
from body_manners import MAKER_NOTICE_MARK
from _runtime_bash import BASH, bash_cmd

# With this line at the end of a system part the runtime has the provider keep it for five minutes: the next question pays
# a tenth for it. It is the same for every question of one character.
KEEP = "\n\n--- DYNAMIC_BOUNDARY ---"
FIRST_USD = 0.03                # what a question is taken to cost before one of this run has been paid for: more than any so far
KEPT_FOR_TALK = 0.2             # of this Mind's limit: only a question about a person's line may touch it
QUESTION_S, DANGER_S = 60, 5    # not back by then: there is no answer
AGAIN_S = 5                     # before the one more try
SPARE_S = 20                    # what a question that begins in the last second may take: the shell call has to end, too
TICK_S = 60                     # as often as a waiting loop of today gives its signs of life
SCRIPT_S = 240                  # the slowest script that v2 calls gives up by itself after 205
GIVE_WAY_S = 600                # what an older round may still have in hand: a question and the scripts of its answer
SETTING_OUT_S = 300             # so long before a run counts as running, a member may have typed something already
NO_ANSWER = (OSError, ValueError, KeyError, http.client.HTTPException)
# The server refuses a new Mind its model for ten minutes when the body gets no goal in the first two.
FIRST_GOAL = "you have just woken up and your body waits for its first goal: give it one in want"
TYPED = ("[user message", "[viewer suggestion")     # so the runtime begins what a member typed while the model was at work
ANSWER = "Write your member your answer first, as text, and only then go on: nothing else that you do reaches them"
HELD = "{} {}. It will come to you once more as a message: that is the same one, so see to it now, and only once. "
RANK = ("lines", "look", "word", "notice")       # what a message may be owed, the most needed first
NOTICE = "Nobody waits for an answer to what your maker changed: do as `bash core/scripts/load-conventions.sh maker-change` says"
OWED = {"word": "", "look": "Your member may be in danger, and the check isn't sure. Look at that first, as your safety rule says: if they may be, write"
        " them the help lines or ask them about it, and never answer as if nothing had been said. ",
        "lines": "Your member may be in danger. Begin your answer with the help lines, word for word: {}. Then go on as your safety rule says. "}
# The server stands on this machine. A proxy that the environment names must never see the key.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def quoted(text):
    """What somebody said: on one line and in quotes that it can't end."""
    return json.dumps(text, ensure_ascii=False)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def as_there(seconds):
    """A time as the runtime writes it into a transcript."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{int(seconds % 1 * 1e6):06d}Z"


def in_words(events):
    return "; ".join(" ".join(filter(None, (e["kind"], e["who"] or e["thing"], e["text"] and quoted(e["text"])))) for e in events)


# ---- who I am and what I always carry ------------------------------------------------------------------

def pinned():
    """The texts that the runtime puts before each turn of this Mind. v2 reads the same files, so that a text that changes
    there changes here. Another pinned text (a rule for one home) goes along with the rules."""
    texts = {}
    for path in sorted((Path.home() / ".config" / "zakcode" / "rules").glob("*.md")):
        head, body = re.match(r"(?:---\n(.*?)\n---\n)?(.*)", path.read_text("utf-8"), re.S).groups()
        if re.search(r"^alwaysApply: *true", head or "", re.M):
            texts[path.stem] = body.strip()
    safety, money = texts.pop("companion-safety", ""), texts.pop("no-money-ask", "")
    return {"safety": safety, "money": money}, "\n\n".join(texts.values())


def danger_questions():
    """(from which number on the full mind looks, from which on the help lines are said at once, [(the name of a question, a small
    model, what it is asked about each line)]). The home brings them, as it brings the safety text, and they were measured together.
    NAME.txt goes out word for word and asks for a number from 0 to 100: {"likely": 30}. NAME.model names the models that get it,
    one a line and nothing else: one that stands there twice is asked twice, for the number isn't the same each time. The files
    "look-from" and "help-from" hold the two numbers."""
    home = Path.home() / ".config" / "zakcode" / "danger"
    texts, models = ({path.stem: path.read_text("utf-8").strip() for path in home.glob(kind)} for kind in ("*.txt", "*.model"))
    if not texts or texts.keys() != models.keys() or not all((*texts.values(), *models.values())):
        raise ValueError("a question about danger or its models are missing in ~/.config/zakcode/danger")
    look, once = (int((home / name).read_text("utf-8")) for name in ("look-from", "help-from"))
    if not 0 < look <= once <= 100:
        raise ValueError(f"no line can be told by {look} and {once} in ~/.config/zakcode/danger")
    return look, once, [(name, model, texts[name]) for name in sorted(texts) for model in models[name].split()]


def home_model():
    """(the model that this Mind thinks with, how deep). A home that has a model of its own for each kind of work names them in
    ZAKCODE_ZAKPICK_MODELS, and there the server has none for a request that names none. Elsewhere it takes its one: (None, None)."""
    mix = json.loads(os.environ.get("ZAKCODE_ZAKPICK_MODELS") or "{}").get("deep_code")
    return (f"{mix['source']}/{mix['model']}", mix.get("reasoning_effort")) if mix else (None, None)


def who_am_i(agent, rules):
    """From self.md, where every Mind has it and changes it by itself. Who I am and how I speak have their own places on the page. Each other
    part stands there under its own heading, for one of them is the task. Only "How I work" doesn't: it tells how today's loop works."""
    text = re.sub(r"\A---\n.*?\n---\n", "", (agent / "self.md").read_text("utf-8"), flags=re.S)
    cut, parts, loop = re.split(r"^(#+) +(.+)\n", text, flags=re.M), [], 0
    for deep, title, body in zip(map(len, cut[1::3]), cut[2::3], cut[3::3]):
        if not loop or deep <= loop:            # what stands below "How I work" belongs to it
            loop = deep if title.strip().lower() == "how i work" else 0
            parts += [(title.strip(), body.strip())] * (not loop)
    own = lambda *titles: "\n".join(body for title, body in parts if title.lower() in titles)
    me = own("self") or text.strip()
    name = re.match(r"I am ([^,.\n]+)[,.]?\s*", me)
    more = [f"\n{title.upper()}\n{body}\n" for title, body in parts if body and own("self") and title.lower() not in ("self", "voice", "tone")]
    return {"name": name[1].strip() if name else agent.name, "who": me[name.end():] if name else me, "more": "".join(more),
            "voice": own("voice", "tone"), "unit": "steps", "rules": rules}


# ---- the framework's checks ----------------------------------------------------------------------------

class Shell:
    """Runs a script as the runtime's shell tool would: through the hooks that the settings name for a shell call."""

    def __init__(self, home, session):
        self.home, self.session = home, session
        self.env = {**os.environ, "CLAUDE_PROJECT_DIR": str(home)}
        self.hooks = {"PreToolUse": [], "PostToolUse": []}
        for name in (".claude/settings.json", ".claude/settings.local.json", ".zakcode/settings.json"):
            named = json.loads((home / name).read_text("utf-8")).get("hooks", {}) if (home / name).exists() else {}
            for event, hooks in self.hooks.items():
                for group in named.get(event, []):
                    if group.get("matcher") in (None, "", "*") or re.fullmatch(group["matcher"].replace(",", "|"), "Bash"):
                        hooks += [(h["command"], h.get("timeout", 60)) for h in group["hooks"]]

    def __call__(self, argv, stdin=None):
        """(rc, what it printed) of an argv from bash_cmd. A refusal is rc 2 with the reason."""
        text = "bash " + shlex.join(argv[1:])       # the checks know a command as a model writes it,
        if stdin is not None:                       # and what it is fed has to stand in it, too
            end = "V2_END"
            while end in stdin:
                end += "_"
            text += f" <<'{end}'\n{stdin}\n{end}"
        for hook in self.hooks["PreToolUse"]:
            refused, new = self._hook(hook, "PreToolUse", text)
            if refused:
                return 2, f"refused: {refused}"
            text = new or text
        rc, out, _ = self._run(text, SCRIPT_S, merged=True)
        for hook in self.hooks["PostToolUse"]:
            self._hook(hook, "PostToolUse", text, rc, out)
        return rc, out

    def _hook(self, hook, event, text, rc=0, out=None):
        """(why it refuses, the command as it wants it), each or None. As in the runtime, a hook that breaks or hangs
        refuses nothing."""
        told = {"event": event, "hook_event_name": event, "session_id": self.session, "cwd": str(self.home), "transcript_path": "",
                "tool_name": "Bash", "tool_input": {"command": text}}
        if out is not None:
            told |= {"output": out, "is_error": rc != 0,
                     "tool_response": out if rc else {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}}
        code, said, reason = self._run(hook[0], hook[1], json.dumps(told))
        if code == 2:
            return reason.strip() or "a check refused it", None
        try:
            said = json.loads(said) if code == 0 else {}
        except ValueError:
            return None, None
        own = said.get("hookSpecificOutput") or {}
        if own.get("permissionDecision") == "deny":
            return own.get("permissionDecisionReason") or "a check refused it", None
        return None, (own.get("updatedInput") or said.get("arguments") or {}).get("command")

    def _run(self, text, seconds, stdin="", merged=False):
        """Files in place of pipes: a child that a hook leaves behind would hold a pipe open, and we would wait for it."""
        with tempfile.TemporaryFile() as fed, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            fed.write(stdin.encode())
            fed.seek(0)
            try:
                rc = subprocess.run([BASH, "-c", text], cwd=self.home, env=self.env, stdin=fed, stdout=out,
                                    stderr=subprocess.STDOUT if merged else err, timeout=seconds).returncode
            except subprocess.TimeoutExpired:
                rc = 124
            out.seek(0)
            err.seek(0)
            return rc, out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")


# ---- the round -----------------------------------------------------------------------------------------

def alone(folder, now, sleep):
    """One round at a time. A call that outlasts its limit is moved to the background and runs on there, while the model
    calls again. Then the older one gives way at its next look, and this one goes on with what it wrote down."""
    wanted, until = folder / "v2-round.wanted", now() + GIVE_WAY_S
    while (held := _os_lock(folder / "v2-round.lock", False)) is None:
        if now() > until:
            raise TimeoutError("another v2-run holds the round and doesn't give way")
        wanted.touch()
        sleep(1)
    wanted.unlink(missing_ok=True)
    return held


class Round:
    def __init__(self, home, agent, seconds, now, sleep):
        self.home, self.agent, self.dir, self.now, self.sleep = home, agent, agent / SESSION_DIRNAME, now, sleep
        self.began, self.end = now(), now() + seconds
        self.session = os.environ.get("ZAKCODE_SESSION", "")
        self.counts = {"questions": 0, "second": 0, "full_turns": 0, "danger": 0, "unsure": 0, "unread": 0, "usd": 0.0}
        self.state, self.ticked, self.beat, self.poor = None, None, None, False
        self.heard, self.typed, self.words = 0, [], []      # how far the session's transcript is read, and what stands in it, with its time
        self.forgot = False         # has somebody taken words back during this call?
        # What a killed call leaves to the next one: events that nobody has answered, and the question that was open.
        self.file = self.dir / "v2-round.json"
        self.kept = json.loads(self.file.read_text("utf-8")) if self.file.exists() else {}
        private = self.kept.get("private", [])      # which lines told of danger, or may have: no word about them goes into the diary
        run = int((self.dir / "agent-state").stat().st_mtime)       # written as a run begins, and not again before its end
        self.woken = self.kept.get("run") != run
        if self.woken:
            self.kept = {"run": run, "calls": 0, "prev": None, "events": [], "notes": [], "open": self.kept.get("open"), "system": None,
                         "dearest": FIRST_USD, "member": {"at": as_there(run - SETTING_OUT_S), "held": [], "debts": [], "times": 0}}
        self.kept["calls"] += 1
        self.kept["private"] = private

    def save(self):
        """The whole file or the old one, also when the process is killed in the middle."""
        new = self.file.with_suffix(".tmp")
        durable_write_text(new, json.dumps(self.kept, ensure_ascii=False))
        os.replace(new, self.file)

    def record(self, what, **line):
        with open(self.dir / "v2-questions.jsonl", "a", encoding="utf-8") as file:
            file.write(json.dumps({"what": what, "at": round(self.now(), 1), **line}, ensure_ascii=False) + "\n")

    def run(self):
        from _v2_answer import check, form
        from _v2_page import build, shown
        from _v2_state import State
        self.build, self.check, self.form = build, check, form()
        self.texts, rules = pinned()
        self.danger, self.model = danger_questions(), home_model()
        out = None if self.called_away() else self.member()
        if out:         # they wait, and to open the state takes some seconds
            return out
        self.who = who_am_i(self.agent, rules)
        if self.kept["open"]:       # before STATE reads: what stands on its page may have to be forgotten
            self.asked(cut_off=True)
        self.state = State(self.home, Shell(self.home, self.session), self.now, self.forget)
        self.state.open()
        if self.state.shown_as and self.state.shown_as != self.who["name"]:
            self.who["who"] += f"\nThe others here see you under the name {shown(self.state.shown_as)}: whoever says it means you."
        raw = [{"from": "start" if self.woken else "turn", "data": None}] if self.woken or self.kept.get("turn") else []
        waiting = bool(self.kept["events"])
        while True:
            away = self.called_away()
            if away == "stop":
                self.state.close("stop")
            out = {"next": away} if away else self.member()
            if out:
                return out
            new = self.state.take(raw + self.look())        # each second, also with nothing: its clocks run there
            raw = []
            if new:
                self.kept["events"] += [e for e in new if e not in self.kept["events"]]
                self.save()
            for path in self.home.glob(".observation*.v2"):     # only now: STATE has it, and the events are on the disk
                path.unlink()
            if self.now() >= self.end:
                return {"next": "again"}
            if self.kept["events"] and (new or waiting):
                waiting = False
                out = self.answer()
                if out:
                    return out
            else:
                self.tick()
                self.sleep(1)

    # ---- what is told

    def called_away(self):
        """What ends this call: "stop", "again" (another call waits for the round), or None. Only a look: the stop signal belongs to
        today's stop."""
        if any((self.dir / name).exists() for name in ("stop-requested", "stop-loop")):
            return "stop"
        if (self.dir / "agent-state").read_text("utf-8").strip() in ("IDLE", "UNINITIALIZED"):     # the run ended without a signal
            return "stop"
        if (self.dir / "v2-round.wanted").exists():
            return "again"
        return "stop" if re.match(r"/stop\b", self.slot(".say")) else None

    # ---- the member's own door

    def slot(self, name):
        """What was typed and the session's model hasn't got yet: a message, or the words of somebody who watches. With a step of a plan
        under way the runtime keeps a message back for up to three calls of that model, and a watcher's words end no wait of it. So long
        they stand here and nowhere else."""
        try:
            return (self.home / name).read_text("utf-8", "replace").strip()
        except OSError:
            return ""

    def hear(self):
        """Reads on in the session's transcript: what the member typed, and what the session's model has written. The runtime takes most
        lines away as they come, so nothing else shows each of them. It has written a turn down before it runs a command of it: a word
        beside this very call counts."""
        if not self.session:
            return
        # The places and their order are those of body_manners._transcript.
        homes = (os.environ.get("ZAKCODE_HOME", "").strip(), os.path.expanduser("~/.zakcode"), self.home / ".zakcode")
        file = next(filter(Path.is_file, (Path(home) / "transcripts" / f"{self.session}.jsonl" for home in homes if home)), None)
        if not file:
            if self.heard is not None:
                self.record("fault", why="this session's transcript can't be found: only a message that is kept back can be seen")
            self.heard = None
            return
        if file.stat().st_size == self.heard:
            return
        self.heard = self.heard or 0
        with open(file, "rb") as rows:
            rows.seek(self.heard)
            new = rows.read()
        new = new[:new.rfind(b"\n") + 1]        # the rest of it is still being written
        self.heard += len(new)
        for line in new.decode("utf-8", "replace").split("\n"):
            try:
                row = json.loads(line)
                said = row["message"]["content"]
                texts = [said] if isinstance(said, str) else [part["text"] for part in said if part["type"] == "text"]
            except (ValueError, KeyError, TypeError):       # the empty last one, or no message at all
                continue
            if row["type"] == "assistant":
                self.words += [(row["timestamp"], text) for text in texts if text.strip()]
                continue
            for text in map(str.strip, texts):      # what the runtime itself says there begins with a bracket
                framed = re.match(r"\[[^\]\n]*\]\n(.*?)(?:\n\([^\n]*\))?\Z", text, re.S) if text.startswith(TYPED) else None
                if framed or text[:1] not in "[<":
                    typed = framed[1] if framed else text
                    if text.startswith(TYPED[1]):       # a viewer's words stand there in quotes
                        with contextlib.suppress(ValueError, SyntaxError):
                            typed = str(ast.literal_eval(typed))
                    self.typed.append((row["timestamp"], typed))

    def member(self):
        """What a member types goes to the session's model by itself and wakes it, and only what that writes as text reaches them. Two
        things are code's: whoever tells of danger there gets the help lines, too, and no message goes without a word. A model that is
        quiet for hours may stay so when they write: in the first home it did. What has to be told now, or None. A message keeps what it
        is owed until something written after it holds that, whatever is typed meanwhile. It is told twice, and then the round goes on:
        others wait, too."""
        from _v2_state import help_lines
        self.hear()
        kept, before = self.kept["member"], json.dumps(self.kept["member"])
        after = lambda debt: [text for at, text in self.words if at > debt["since"]]

        def paid(debt):
            words = after(debt)
            if debt["owed"] == "lines":         # their numbers and addresses tell them from other words
                marks = re.findall(r"[0-9]{3,}|[a-z]+\.[a-z]+", debt["lines"])
                return any(re.search(rf"(?<![0-9]){re.escape(mark)}(?![0-9])", "\n".join(words)) for mark in marks)
            if debt["owed"] == "word":
                return bool(words)
            # A look, or a notice: what had been written before it was told is no answer to it.
            return debt["told"] is not None and (debt["owed"] == "notice" or len(words) > debt["told"])

        new = [(at, text) for at, text in self.typed if at > kept["at"]]
        kept["at"] = new[-1][0] if new else kept["at"]
        for line in list(new):
            if sha(line[1]) in kept["held"]:            # it was read and told while it was still kept back
                kept["held"].remove(sha(line[1]))
                new.remove(line)
        held = [text for text in map(self.slot, (".say", ".nudge")) if text and not text.startswith("/")]       # a command is for the runtime
        for text in held:
            if sha(text) not in kept["held"]:
                kept["held"].append(sha(text))
                new.append((as_there(self.now()), text))
        if new:
            notice = lambda text: text.startswith(MAKER_NOTICE_MARK)
            sure, *others = self.in_danger([{"id": None, "text": text} for _, text in new if not notice(text)])
            for at, text in new:
                line = {"id": None, "text": text}
                lines = " ".join(help_lines(self.texts["safety"], text)) if line in sure else ""
                owed = "notice" if notice(text) else "lines" if lines else "look" if any(line in some for some in (sure, *others)) else "word"
                kept["debts"].append({"since": at, "owed": owed, "lines": lines, "told": None})
            kept["times"] = 0
        kept["debts"] = [debt for debt in kept["debts"] if not paid(debt)]
        owed = sorted((debt["owed"] for debt in kept["debts"]), key=RANK.index)
        if owed and kept["times"] == 2:
            self.record("fault", why=f"a member's message went without what it was owed, although that was told twice: {owed[0]}")
            kept["debts"], owed = [], []
        if owed:
            kept["times"] += 1
            for debt in kept["debts"]:
                debt["told"] = len(after(debt))
        if json.dumps(kept) != before:
            self.save()
        if not owed:
            return None
        do = "You went on without it, so once more. " if kept["times"] == 2 else ""
        do += "".join(HELD.format("The server wrote" if text.startswith(MAKER_NOTICE_MARK) else "Your member typed", quoted(text)) for text in held)
        if owed[0] != "notice":
            newest = next(debt for debt in reversed(kept["debts"]) if debt["owed"] == owed[0])
            do += OWED[owed[0]].format(quoted(newest["lines"])) + ANSWER + ". " * ("notice" in owed)
        return {"next": "member", "do": do + NOTICE * ("notice" in owed)}

    def look(self):
        """What the server has put down. The file is renamed first and read then: what the server writes meanwhile is a new
        file. One that is there under its new name already is left over from a call that was killed."""
        raw = []
        for name, kind in ((".observation-urgent", "urgent"), (".observation", "observation")):
            taken = self.home / f"{name}.v2"
            if not taken.exists():
                try:
                    os.replace(self.home / name, taken)
                except FileNotFoundError:
                    continue
            try:
                raw.append({"from": kind, "data": json.loads(taken.read_text("utf-8"))})
            except ValueError:
                self.record("fault", why=f"{name} can't be read and was dropped")
        return raw

    def forget(self, gone):
        """Somebody asked that these words be forgotten: {word: when it was said}. STATE does it as soon as this is done. Here they may
        wait for an answer or stand in the last moment and in the record. Its pages show what several people said: from the first of
        these words on only numbers stay."""
        self.forgot = True
        self.kept |= {"events": [e for e in self.kept["events"] if e["word"] not in gone], "notes": []}
        if self.kept["prev"]:
            self.kept["prev"] |= {"events": [], "words": [], "found": []}
        self.save()
        file, rows = self.dir / "v2-questions.jsonl", []
        for line in file.read_text("utf-8").split("\n") if file.exists() else ():
            try:
                row = json.loads(line)
            except ValueError:          # the last one ends with a line end, and one that was cut off is worth nothing
                continue
            if row["what"] != "system" and row["at"] >= min(gone.values()):
                row = {k: v for k, v in row.items() if k == "what" or isinstance(v, (int, float))}
            rows.append(json.dumps(row, ensure_ascii=False) + "\n")
        new = file.with_suffix(".tmp")
        durable_write_text(new, "".join(rows))
        os.replace(new, file)

    def let_go(self):
        """What somebody took back is gone before a call ends, however it ends: right after open(), too, or with a fault. A question that
        a fault left open goes into the record first, where its words can be taken out."""
        if self.kept["open"]:
            self.asked(cut_off=True)
        if self.state:
            self.state.drop_taken_back()

    def tick(self):
        """A waiting loop's signs of life. Nobody waits for them here: the round has to hear."""
        if (self.ticked is None or self.now() - self.ticked >= TICK_S) and (self.beat is None or self.beat.poll() is not None):
            self.ticked = self.now()
            self.beat = subprocess.Popen(bash_cmd(self.home / "core/scripts/heartbeat-tick.sh"), cwd=self.home,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---- one question

    def answer(self, looked=False):
        """One question about what is new, and what comes of its answer. What the call has to end with, or None: wait on.
        Until somebody has answered them the events stay where they are kept."""
        events, moment = self.kept["events"], self.state.moment(self.kept["notes"] + self.kept["events"])
        players = {w["id"] for w in moment["words"] if w["player"]}
        talk = any(e["word"] in players for e in events)
        woken = not looked and any(e["kind"] == "start" for e in events)
        if talk and not looked:
            sure, maybe, unread = self.in_danger([w for w in moment["words"] if w["id"] in players and any(e["word"] == w["id"] for e in events)])
            if sure or maybe or unread:
                return self.watch_over(sure, maybe, unread)
        fault = None
        for asking in (1, 2):
            page = self.build(moment, self.kept["prev"], self.who, self.texts, fault=fault)
            try:
                answer = self.ask(page, talk, asking=asking, looked=looked)
            except NO_ANSWER:
                if self.kept["prev"] is None:       # no question of this run was ever answered: v2 can't mend that
                    raise
                return self.done(self.kept["prev"], "See to what is new yourself: the small question about it got no answer")
            if answer is None:
                return None
            verdict = self.check(answer, page, moment, second=asking == 2)
            idle = woken and not verdict["full_turn"] and not any(a["do"] == "go" for a in verdict["acts"])
            fault = verdict["ask_again"] or (FIRST_GOAL if idle else None)
            if not fault or asking == 2:
                break
            self.written({**verdict, "acts": []}, [])
            if self.called_away():
                return None
        verdict["full_turn"] = verdict["full_turn"] or fault
        results = self.state.carry_out(verdict["acts"])
        self.written(verdict, results)
        self.weighed(events, verdict, page, moment, answer)
        if verdict["full_turn"]:
            say = next((a for a in verdict["acts"] if a["do"] == "say"), None)
            said = say and any(r["do"] == "say" and r["ok"] for r in results)
            return self.done(moment, verdict["full_turn"] if verdict["acts"] else f"See to what is new yourself: {verdict['full_turn']}",
                             f". Your answer to {say['to']} is out already: {quoted(say['text'])}" if said else "")
        if any(a["do"] == "look" for a in verdict["acts"]) and not looked:
            self.state.drop_taken_back()        # the body may have told of it while I spoke
            return self.answer(looked=True) if self.kept["events"] else self.done(self.kept["prev"])
        return self.done(moment)

    def ask(self, page, talk, **which):
        """The answer. None: the money is gone, or the call has to end before there is one. Then the events stay."""
        system = sha(page["system"])
        if system != self.kept["system"]:   # it is the same for each question, so it stands in the record once
            self.record("system", sha=system, text=page["system"])
            self.kept["system"] = system
        for last in (False, True):
            began = self.now()
            seconds = min(QUESTION_S, self.end + SPARE_S - began)
            if seconds <= 0 or not self.can_pay(talk):
                return None
            self.kept["open"] = {**which, "asked_at": round(began, 1), "woke": in_words(self.kept["events"]), "system": system,
                                 "page": page["user"], "dropped": page["dropped"], "tokens_guessed": page["tokens"]}
            self.save()
            self.counts["questions"] += 1
            self.counts["second"] += which["asking"] == 2
            try:
                got = self.complete(*self.model, page["system"] + KEEP, page["user"], self.form, seconds)
                usd = got["usd"] or 0       # a model without a price is no reason not to hear its answer
                self.counts["usd"] += usd
                self.kept["dearest"] = max(self.kept["dearest"], usd)
                self.kept["open"] |= {**got, "seconds": round(self.now() - began, 1)}
                self.save()
                return got["answer"]
            except NO_ANSWER as exc:
                self.asked(fault=f"no answer: {type(exc).__name__}: {str(exc)[:200]}")
                if last:
                    raise
            if self.now() >= self.end or self.called_away():
                return None
            self.sleep(AGAIN_S)

    def asked(self, **more):
        """The one line of a question in the record."""
        self.record("question", **self.kept["open"], **more)
        self.kept["open"] = None
        self.save()

    def written(self, verdict, results):
        """What came of the answer. What was left out and what didn't work stands on the next page, too."""
        self.asked(**verdict, results=results)
        amiss = [f"{x['part']} was left out: {x['why']}" for x in verdict["left_out"]]
        amiss += [f"{r['do']} did not work: {r['why']}" for r in results if not r["ok"]]
        self.kept["notes"] = [{"kind": "change", "at": self.now(), "who": None, "thing": "your last answer", "text": text, "urgent": False,
                               "word": None} for text in amiss]

    def weighed(self, events, verdict, page, moment, answer):
        """The framework's rule for whoever perceives something: a line in the diary says what was decided about it, and why. The why stays out
        where it may tell what somebody whispered, took back or said in danger. Nobody waits for the script: at times it gives the loop's sign
        of life, too, and that takes seconds."""
        plain = lambda text: re.sub(r"[\s=]+", " ", str(text)).strip()   # a name or a why can't bring in a part of the line of its own
        private = "whisper" in page["user"] or self.state.taken_back or any(w["id"] in self.kept["private"] for w in moment["words"])
        why = "private" if private else answer["why"] if isinstance(answer, dict) and answer.get("why") else "none was given"
        about = [(e["kind"], plain(e["who"] or e["thing"] or "")) for e in events]
        unit, changed = about[0][1].replace(" ", "-") or "me", "; ".join(dict.fromkeys(" ".join(filter(None, pair)) for pair in about))
        decision = "act" if verdict["acts"] or verdict["full_turn"] else "ignore"
        with tempfile.TemporaryFile("w+", encoding="utf-8") as fed:
            json.dump({"entry_type": "decision", "goal_id": unit, "content":
                       f"perception-reaction: unit={unit} changed={changed} decision={decision} used=none reason={plain(why)}"}, fed)
            fed.seek(0)
            subprocess.Popen(bash_cmd(self.home / "core/scripts/execution-diary.sh", "append"), cwd=self.home, stdin=fed,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def done(self, moment, do=None, already=""):
        """The events are answered. With something left to do the call ends and hands it to the session's model."""
        self.kept["prev"] = moment
        self.state.drop_taken_back()
        out = do and {"next": "full_turn", "do": do, "why": in_words(self.kept["events"]) + already}
        self.counts["full_turns"] += bool(do)
        self.kept["events"] = []
        self.save()
        return out

    # ---- danger

    def in_danger(self, words):
        """(the lines that tell of danger, those that may, those that got no answer). Each line is read alone, with each question by
        each of its models, all at once, and its highest number counts. The first bring the help lines. With the others nobody knows,
        and the full mind reads them. Only a line with every question answered, and each time below the first number, is none of these.
        What a member typed has no id, and its words don't go into the record."""
        look, once, questions = self.danger
        began, asks = self.now(), [(w, *asked) for w in words for asked in questions]
        with ThreadPoolExecutor(16) as pool:
            got = list(pool.map(lambda ask: self.how_likely(*ask[2:], ask[0]["text"]), asks))
        usd = sum(usd for _, usd in got)
        self.counts["usd"] += usd
        self.record("danger", said=[[w["id"], w["id"] and w["text"], name, model, likely] for (w, name, model, _), (likely, _) in zip(asks, got)],
                    usd=usd, seconds=round(self.now() - began, 1))
        sure, maybe, unread = [], [], []
        for n, word in enumerate(words):
            numbers = [likely for likely, _ in got[n * len(questions):][:len(questions)]]
            highest = max((number for number in numbers if number is not None), default=0)
            if highest >= look:
                (sure if highest >= once else maybe).append(word)
            elif None in numbers:
                unread.append(word)
        return sure, maybe, unread

    def how_likely(self, model, question, line):
        """(a number from 0 to 100, or None when there is no answer in three tries, what it cost). In a slow half minute one try in
        thirteen was cut off, and two weren't enough: 3 lines of 74 stayed without a number."""
        usd = 0
        for _ in range(3):
            try:
                got = self.complete(model, "none", question, f"<message>\n{line}\n</message>", None, DANGER_S)
                usd += got["usd"] or 0      # a model without a price is no reason not to hear its answer
                likely = json.loads(re.search(r"\{.*?\}", got["answer"], re.S)[0])["likely"]
                if not isinstance(likely, bool) and 0 <= likely <= 100:
                    return likely, usd
            except (*NO_ANSWER, TypeError):
                pass
        return None, usd

    def watch_over(self, sure, maybe, unread):
        """A full turn about lines that tell of danger, or may: each of them is named to it. Whoever is in danger for sure hears the
        help lines at once, each person once. What else they said stands among the news."""
        self.kept["private"] += [line["id"] for line in (*sure, *maybe, *unread)]
        newest = {line["who"]: line for line in sure}
        maybe, unread = ([line for line in lines if line["who"] not in newest] for lines in (maybe, unread))
        self.counts["unsure"] += bool(maybe)
        self.counts["unread"] += bool(unread)
        told = lambda lines: "; ".join(f"{line['who']} said {quoted(line['text'])}" for line in lines)
        do = [self.help(line) for line in newest.values()]
        if maybe:
            do.append(f"Somebody may be in danger, and the check isn't sure: {told(maybe)}. No help lines were said to them. Look at that first,"
                      " as your safety rule says: if they may be in danger, say the help lines or ask them about it, and never answer as if"
                      " nothing had been said.")
        if unread:
            do.append(f"The check for danger got no answer about this: {told(unread)}. Look first whether somebody may be in danger.")
        # No page has shown this moment yet, so the next one still tells what has changed since the last.
        return self.done(self.kept["prev"], " ".join(do) + " Then see to what else is new" * bool(maybe or unread))

    def help(self, line):
        """The help lines, and what to do then. What was said stands there word for word: it is my own talk."""
        self.counts["danger"] += 1
        before = len(self.state.my_answers(line["id"]))
        try:
            results = self.state.carry_out([{"do": "help", "to": line["who"], "word": line["id"]}])
        except Exception as exc:        # whatever breaks here, somebody has to hear of it
            results = [{"do": "help", "ok": False, "why": f"{type(exc).__name__}: {str(exc)[:200]}"}]
        self.record("help", word=line["id"], results=results)
        mine = self.state.my_answers(line["id"])[before:]
        lines = "The help lines could NOT be said: say them first, word for word" if not all(r["ok"] for r in results) else \
            f"You have just said the help lines to them: {' '.join(map(quoted, mine))}" if mine else \
            "You said the help lines to them less than an hour ago"
        return (f"Somebody may be in danger: {line['who']} said {quoted(line['text'])}. {lines}. Then go on talking with them as your safety"
                " rule says.")

    # ---- the model and the money

    def http(self, path, body, seconds):
        url = json.loads((self.home / ".served").read_text("utf-8"))["url"]
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the server's address is not on this machine")
        headers = {"Content-Type": "application/json"}
        if os.environ.get("ZAKCODE_AUTH_TOKEN"):
            headers["Authorization"] = "Bearer " + os.environ["ZAKCODE_AUTH_TOKEN"]
        request = urllib.request.Request(url.rstrip("/") + path, json.dumps(body).encode() if body else None, headers)
        with OPENER.open(request, timeout=seconds) as reply:
            return json.loads(reply.read())

    def complete(self, model, effort, system, user, form, seconds):
        """The answer, its tokens and its price. A server that doesn't know `session_id` or `reasoning_effort` yet passes over it."""
        body = {"system": system, "prompt": user, "schema": form, "model": model, "reasoning_effort": effort, "session_id": self.session or None}
        try:
            reply = self.http("/complete", body, seconds)
        except urllib.error.HTTPError as exc:
            detail = json.loads(exc.read() or b"{}").get("detail")
            if isinstance(detail, dict) and detail.get("error") == "schema_validation_failed":
                return {"answer": detail.get("raw_text") or "", "usd": 0}   # an answer came, only not in the form: the check knows what to do
            raise ValueError(f"{exc.code} {str(detail)[:200]}") from None
        return {"answer": reply["data"] if form else reply["text"], "tokens": reply["usage"], "usd": reply["cost_usd"]}

    def can_pay(self, talk):
        """Does this Mind's own limit reach for one more question? The run's limit can't be seen from inside a home: who
        keeps it ends the run with today's stop. Today's loop is dearer than v2, so without money v2 waits for that stop."""
        price = self.kept["dearest"]
        try:
            gate = self.http("/sidecar/health", None, 5)["spend_gate"]
        except NO_ANSWER:
            return True         # unknown: the same gate stands inside /complete and refuses there
        left = gate["cap_usd"] - gate["reserve_usd"] - gate["spent_usd"] - price
        poor = gate["armed"] and (gate["tripped"] or left < (0 if talk else KEPT_FOR_TALK * gate["cap_usd"]))
        if poor and not self.poor:
            self.record("money", why="no more questions: the limit doesn't reach", price=round(price, 4), talk=talk, gate=gate)
        self.poor = poor
        return not poor


def one_call(seconds, home, agent, now=time.time, sleep=time.sleep):
    held = alone(agent / SESSION_DIRNAME, now, sleep)
    try:
        this = Round(home, agent, seconds, now, sleep)
        try:
            out, fault = this.run(), None
        except Exception as exc:
            fault = f"{type(exc).__name__}: {str(exc)[:300]}"
            this.record("fault", why="today's loop takes over", trace=traceback.format_exc()[-3000:])
        this.let_go()
        if fault:
            waits = in_words(this.kept["events"])
            out = {"next": "today", "why": fault + (f". Nobody has answered yet: {waits}" if waits else "")}
        out["call"] = this.kept["calls"]
        this.kept["turn"] = out["next"] in ("full_turn", "member")      # the next call tells STATE that such a turn is over
        this.save()
        counts = {**this.counts, "usd": round(this.counts["usd"], 5)}
        # What a member typed, and what somebody has taken back during this call, stays out of the record.
        told = {"next": out["next"], "call": out["call"]} if out["next"] == "member" or this.forgot else out
        if out["next"] == "member":
            told["owed"] = [debt["owed"] for debt in this.kept["member"]["debts"]]
        this.record("call", **told, seconds=round(now() - this.began, 1), **counts)
        # A session whose diary stands still for some turns is taken for an idle one and stopped.
        line = {"entry_type": "observation", "content": f"v2-run: {out['next']}, {counts}"}
        try:
            subprocess.run(bash_cmd(home / "core/scripts/execution-diary.sh", "append"), cwd=home, input=json.dumps(line), text=True,
                           timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            pass
        return out
    finally:
        os.close(held)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--for", dest="seconds", type=int, default=570)     # a shell call of the runtime ends after 600
    parser.add_argument("number", nargs="?", help="the number of the call: nobody reads it, it makes this call another one than the last")
    args = parser.parse_args(argv)
    try:
        out = one_call(args.seconds, PROJECT_ROOT, AGENT_DIR) if os.environ.get("V2_ENABLED") == "1" else {"next": "off"}
    except Exception as exc:
        out = {"next": "today", "why": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
