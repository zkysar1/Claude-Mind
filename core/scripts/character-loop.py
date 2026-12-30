#!/usr/bin/env python3
"""character-loop.py -- the plain code of the game-character loop profile.

A Mind whose profile.yaml carries `loop_profile: game-character` runs this loop instead of the
fleet's /boot + /prime + aspirations loop. Six commands, each reached through a thin wrapper:

  next    (character-next.sh)           one decision per call, printed as ONE JSON line:
            {"next": "goal", "goal": {...}}    the next due goal: run it, then record it. Its "aspire_phrase", when
                                               an aspire was ever sent for it, is the phrase to send again. Plus
                                               "recall": the kept lines, kept-for-good lessons and what the Mind's
                                               tree, guardrails and conventions hold that fit it, when any do,
                                               and "again": what to do when it was handed out before in this run
                                               and nothing was recorded for it since (_handed_before)
            {"next": "aspire", "send": <command>, "do": <text>}
                                               the body counts no aspire of the Mind's in this run (the body's own
                                               record, read by body_manners.first_aspire): send one now. Plus "keys"
                                               when the command has a <key> to fill in, and "goals", listed as in the
                                               first context, to choose from, or the "goal_id" and "source" of the
                                               aspire to send once more. Before any line to keep and any goal but an
                                               urgent survival goal; asked again while it stays so, on the schedule
                                               body_manners keeps for both loops
            {"next": "learn", "since": <iso>}  keep one line of what the Mind did since then (record --learn),
                                               or nothing, then run next again. Asked LEARN_FIRST_MINUTES into a
                                               run, then at most every LEARN_EVERY_MINUTES, before any goal, and
                                               only when the diary shows the Mind did something since. A reaction
                                               to an act offers it at once, without moving that clock
            {"next": "woke"}                   a wake signal broke the wait: answer what was delivered. Plus
                                               "wake_source": the signal that broke it when the sleep script named
                                               it (g-374-17498; for perception-received, the staged envelope's kind
                                               as "perception-received:change" or ":farewell"), and
                                               "recall": the same kinds of entry that fit what was delivered,
                                               when any do
            {"next": "consolidate", "lines": [{"id", "at", "line"}], "do": <text>}
                                               nothing is due: once a run, the lessons never offered before, to be
                                               kept for good (record --promote)
            {"next": "wait", "until": <iso>, "held": {<goal id>: [<goal id>, ...]}}
                                               nothing came due within MAX_WAIT_S: run next again.
                                               held: each goal its blocked_by holds back, with the
                                               live goals it waits on (empty when none is held;
                                               at most GOALS_MAX_LINES goals, in queue order).
                                               Plus "sent": [{"id", "source", "phrase", "at"}, ...]
                                               when an aspire waits for its proof (sends_in_flight):
                                               every goal but an urgent survival goal waits behind it
                                               Plus "parked": <iso> while the body has been down
                                               PARK_AFTER_DOWN_MINUTES (the park): no goal, line to keep or
                                               lesson is handed out until it comes back
            Every row but stop, idle and error may carry "first": <text>: a person typed or spoke to the Mind and
                                               waits; it says where the answer is heard
            {"next": "stop"}                   a stop signal is raised: run the graceful stop
            {"next": "idle"}                   agent-state is not RUNNING (a Mind that was stopped, or
                                               never started, and was re-entered by a wake-up still held):
                                               nothing is handed out; cancel the held wake-up, end the turn
            {"next": "error", "error": <text>} anything in the call failed (printed after ERROR_WAIT_S,
                                               the diary line naming it written first)
          A goal is handed out only while the daemon its record is written through answers; else
          that is the error. With nothing due it WAITS inside the call (interruptible-sleep.sh: no
          debounce, and only a blocker-class signal or a stop breaks it, never a partner's board
          post), so a waiting Mind spends nothing. The caller gives the call a 600 s timeout.
          --peek decides without waiting, pausing or writing a diary line.
          profile.yaml's `recall_push: off` leaves `recall` out of both rows and the kept lines out of the first
          context; the first decision of a run writes the key's value to the diary (character-loop.md, "The
          recall switch"). Each goal and wake row handed out also leaves one decision-point row in the diary,
          written by this loop (character-loop.md, "The decision-point row").
  first   (character-next.sh --first)   the small first context of iteration 1, or the same
          {"next": "idle"} line when agent-state is not RUNNING. It shows the newest lines the Mind
          kept. A failure in it ends in the same error line, as in next.
  record  (character-record.sh)         the light record of one goal run: sent, done or failed. sent
          notes the aspire the Mind just sent for the goal, and the goal then waits for the body's proof;
          done closes it, citing the body log's goal entry (--body-entry) when an aspire waits for one;
          a done that cites none once that wait is over records a lapse instead of a close (record() says
          what it writes). One JSON line and an exit code say what happened: 0 recorded, 3 nothing sent,
          4 the goal written but not its diary line, 5 the write sent and its outcome unknown, 6 no proof: a
          done that the body log does not back, nothing written (record() says why).
  learn   (character-record.sh --learn)  keeps one line in the Mind's own reasoning bank and journal, with
          the same JSON line and exit codes (learn() says what each means).
  promote (character-record.sh --promote) keeps named kept lines for good, one knowledge-tree node each
          (promote() says what each exit code means).
  recall  (character-recall.sh)         the Mind's own lookup: the words it gives in, the kept lines, kept-for-good
          lessons and the rest of what its tree, guardrails and conventions hold that share one out, as the entries a
          row's `recall` carries, whether or not the push is on. One JSON line, exit 0 looked up or 3 not looked up
          (recall() says why). Each call is kept, and the next goal or wake row's decision-point row lists it as
          `called` (character-loop.md, "The Mind's own recall").

The contract (selector, entry, commands, first context, the seams with the vessel and the
harness) is core/config/conventions/character-loop.md. Why the code looks this way is
core/config/rationale/character-loop.md. Change all three together.
"""
import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _paths import AGENT_DIR, AGENT_NAME, PROJECT_ROOT, WORLD_DIR  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (never a bare "bash": guard-580)
from _wake_timers import (  # noqa: E402
    DEFAULT_DEFER_TIMEOUT_H,
    DEFAULT_RECURRING_INTERVAL_H,
    _add_hours,
    _parse_iso,
)
from gates.closure_would_block import evaluate as _would_block  # noqa: E402
from gates.net_backoff import words_wait_ends_at  # noqa: E402  (the selector's end of a hold in words)

# One foreground call is capped at 600 s on both harnesses, and the skill asks for that timeout
# (zakcode's default is 120 s). interruptible-sleep.sh counts one-second steps, which run long on
# a loaded box, so wait() also bounds the wait by the wall clock. 500 s leaves the call 100 s for
# its reads, the process starts and an error pause.
MAX_WAIT_S = 500
# Every error is printed only after this pause (time.sleep, so a broken sleep script cannot skip
# it), so a persistent fault costs one call a minute instead of spinning the loop.
ERROR_WAIT_S = 60
# Somebody waits for an answer while a row is handed out (): the row's "first" says where that answer is heard. What is
# typed in the chat is read there, what is said in the world is heard through the body.
TYPED_TO_YOU = ("A person typed you a message in the chat, in private; it comes next in this chat. Answer them as soon as it is there, before anything else, in plain "
                "words in this chat: they read you only there. If one of your safety rules fits it, do all that the rule asks in this answer, "
                "and give its lines word for word. Nobody else in the world may learn of it, now or later: not the words, not what it "
                "was about, not that somebody wrote (no say, whisper, shout or aspire about it). If none of those rules fits "
                "and they ask you to say or do something in the world, do it now with your body, not only in words here: say there just what they "
                "asked for, then tell them here what you did. Then go on with this row.")
SPOKEN_TO_YOU = ("Somebody in the world spoke to you; their words stand right below. They hear you only through your body, never what you write "
                 "in this chat: answer with bash ../bin/body.sh say --answers <the eventId of their line>. If one of your safety rules fits "
                 "what they said, answer now, before anything else, do all that the rule asks in those spoken words, and give its lines word "
                 "for word. Otherwise, if it was not meant for you or needs no answer, say nothing. Then go on with this row.")
# What the vessel, the start or the end of a run puts into the same inbox as a typed message, and no person waits for.
NOT_TYPED = ("[Your maker changed ", "/start", "/stop")
# character-record.sh failed: the goal is not picked again for this long.
FAILED_RETRY_MINUTES = 30
# Every script this loop runs is bounded, so a hung one ends the call instead of holding it. The daemon
# check gets 15 s. The goal write gets its own request's window plus 30 s of headroom, never a shorter
# fixed cap (guard-918): the write runs with RT_CURL_TIMEOUT cut to 45 s from the framework's 90, so
# a request that gets no reply ends the wrapper itself, and the 75 s cap only catches a wrapper that
# hangs. The diary line, a local script, gets 10 s. Budget: next is 500 s of wait + 15 + ERROR_WAIT_S + 10 =
# 585 s inside its 600 s call. record is one write and the diary line, 75 + 10 = 85 s, inside even the Mind's
# default 120 s call; a done that writes its evidence note first is the body-log read, two writes and the diary
# line, 45 + 75 + 75 + 10 = 205 s, so the skill gives every record call the same 600 s timeout as next. A kept line
# is two writes and the diary line, 75 + 75 + 10 = 160 s.
DAEMON_CHECK_TIMEOUT_S = 15
RECORD_CURL_TIMEOUT_S = 45
WRITE_TIMEOUT_S = RECORD_CURL_TIMEOUT_S + 30
DIARY_TIMEOUT_S = 10
# The body verb bounds its own request at 30 s (body-log-read.py); this bounds the verb, with 15 s of headroom.
BODY_LOG_TIMEOUT_S = 45
# character-record.sh's exit codes besides 0 (recorded). 1 stays a crash and 2 argparse's usage error, so a
# caller can tell each of these from a malfunction (guard-5430).
RC_NOT_SENT = 3       # the record sent nothing: the goal is not written
RC_DIARY_MISSING = 4  # the goal write landed, the diary line did not
RC_UNKNOWN = 5        # the write was sent and did not report success: the goal may or may not be written
RC_NO_PROOF = 6       # a done the body log does not back: nothing is written
RC_REFUSED = 7        # a line to keep that the reasoning bank answered and did not take: it is not kept
# An aspire the Mind sent for a goal (record `sent`) holds that goal out of the picker this long while the body
# log's proof is awaited, and a plain done (one citing no entry) is refused for as long. After it, the goal is due
# again: the Mind sees the unproven send on the goal line and may cite a late entry, act again, record failed, or
# record done with no proof, which records a lapse and closes nothing: a one-shot goal expires, a recurring goal
# skips this cycle (rationale: "Why done waits for the body's proof", "Why a lapse is not a close").
PENDING_PROOF_MINUTES = 30
# A goal entry stamped this much before the send it is cited for still counts: the body's clock and the Mind's
# are two machines' clocks. An entry older than that is an earlier aspire's.
PROOF_SKEW_S = 60
# While an aspire waits for its proof, every other goal is held to the end of that wait except an urgent survival
# goal, such as a threat or the body going down (the owner, 2026-12-14): the only goal worth superseding the aspire
# that waits. The vessel's birth seed plants a goal of kind survival with the tag `survival` and priority HIGH
# (engine ops/mind-sidecar/scripts/birth_seed.py, compose_aspiration and PRIORITY_BY_KIND), so both mark one. A goal
# that names a skill gets no pass of its own: the seeded check-up, whose skill can aspire, waits its turn
# (rationale: "Why only an urgent survival goal goes through").
SURVIVAL_TAG = "survival"
URGENT_PRIORITY = "HIGH"
# The body verb, as the Mind types it from the workspace root (body-log-read.py VERB), and its answer's shape
# (body-log/v0; the same three patterns as body-log-read.py, which a test pins).
BODY_VERB = "../bin/body.sh"
LOG_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
BODY_LOG_HEADER_RE = re.compile(r"^BODY LOG for .+ \(body-log/v0\), (\d+) entries: ")
BODY_LOG_LAST_RE = re.compile(r"^cursor=(\S+) logId=(\S+) more=(\S+) gap=(\S+) reset=(\S+)$")
# The vessel cuts a goal entry's title past 64 characters to 63 and an ellipsis, and marks the entry truncated
# (the engine's BodyLog NAME_MAX_CHARS and cutTo). Such a title is matched as a prefix of the phrase sent, and
# only when at least this many characters of it are left.
TITLE_ELLIPSIS = "\u2026"
TITLE_PREFIX_MIN_CHARS = 8
# Every outcome_note this loop writes opens with one of these, so it can tell its own note, which a later record
# may replace, from one another writer left, which it never touches.
PROOF_ROW_PREFIX = "OUTCOME 1: MET - the body log's goal entry "
PROOF_LINE_PREFIX = "Body-log proof: the goal entry "
NO_PROOF_PREFIX = "No body-log proof: "
OWN_NOTE_PREFIXES = (PROOF_ROW_PREFIX, PROOF_LINE_PREFIX, NO_PROOF_PREFIX)
# The role a record's complete-by write carries (X-Mind-Body-Role), so the close counter can count this loop's
# closes: they are never a claim holder's, because this loop claims nothing.
CLOSER_ROLE = "character"
OPEN_STATUSES = ("pending", "in-progress")
# Another agent's claim holds its goal this many hours after claimed_at (at most twice a recurring
# goal's interval), then lapses: goal-selector.py's claim timeout, read there from aspirations.yaml
# multi_agent.claim_timeout_hours (a test pins the copy). A defer_reason's timeout is
# DEFAULT_DEFER_TIMEOUT_H, the same file's defer_reason_timeout_hours (pinned by the same test).
CLAIM_TIMEOUT_H = 4
# A blocked_by entry holds its goal while the goal it names is live: any status but these
# (aspirations.py TERMINAL_GOAL_STATUSES; a test pins the copy).
TERMINAL_STATUSES = ("completed", "skipped", "expired", "decomposed", "superseded")
# A defer_reason opening with one of these never expires: a human gate, a member's pause
# (goal-selector.py _NEVER_EXPIRING_DEFER_PREFIXES; a test pins the copy).
NEVER_EXPIRING_DEFER_PREFIXES = ("human_blocked:", "member_paused:")
PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
# The framework's own maintenance aspirations, which init-world.sh and init-agent.sh copy into every
# Mind from these files (reflection, replay, sprint planning and the like). They are a fleet agent's
# chores, never a character's, so the picker skips an aspiration that matches one of them by id AND
# title. The title is part of the match because a vessel writer takes the next free id, which is
#  in an empty queue.
FRAMEWORK_SEED_FILES = ("world-aspirations-initial.jsonl", "agent-aspirations-initial.jsonl",
                        "agent-aspirations-onboard.jsonl")
# The first context stays small: nothing else loads before the first aspire.
SELF_MAX_CHARS = 1200
GOALS_MAX_LINES = 10
TITLE_MAX_CHARS = 100
# The keep step: next asks for one line worth keeping (`learn`), record --learn keeps it, first shows the newest
# ones (rationale: "Why the loop asks for one line to keep"). Asked once this far into a run, then at most this often,
# and only when the Mind's diary shows it recorded or did something since it was last asked.
LEARN_FIRST_MINUTES = 10
LEARN_EVERY_MINUTES = 20
# The park (the owner's pick on 2026-12-15, "Both": a Mind whose body is dead stops itself, and the engine's pause,
# Ayoai-Environment-Server PR 1440, backs it up). Once the body has been down this long, next hands out no goal, no
# line to keep and no lessons, only a wait row that carries `parked`, until the body comes back (rationale: "Why a
# Mind parks while its body is dead"). Under the engine's 5 minutes, so the Mind parks itself before the engine
# refuses its turns. Parking holds nothing that a quick respawn would have to rebuild.
PARK_AFTER_DOWN_MINUTES = 2
# In the agent's session directory: {"run": when this run began, "down_since": when the body went down, or null}.
# Read only when the body log answers that no body exists (its log ended more than 120 s ago), so a body that ended
# stays parked. Another run's file reads as none, so a new run that starts before its new body attaches is not parked
# for the old body.
PARK_STATE = "character-park.json"
# In the agent's session directory: {"run": when this run began, "offered_at": when learn was last handed out,
# "journal_session": the journal record its kept lines go under, "recall_push": the value last written to the diary
# (RECALL_PUSH_KEY), "handed": the goal handed out last (_handed_before)}. Another run's file keeps only its offered_at
# ( M10).
LEARN_STATE = "character-learn.json"
# The reasoning-bank tag `first` finds the kept lines by, and the name their journal entries carry where a goal's id
# would stand (journal-append.sh requires one; /stop passes it encode-session the same way).
LEARN_TAG = "kept-line"
# The provenance of a kept line, written as a field of its own so a later step that offers a kept line for
# keeping for good reads THIS field, never the text of the line (a citation typed into a line is not a proof):
#   "act"     the line is about an act and cites the body-log goal entry that measured it (--body-entry)
#   "not-act" the line is not about an act (--not-anact): it cites nothing and may never be offered as a
#             measured lesson, whatever its text looks like
LEARN_PROVENANCE_ACT = "act"
LEARN_PROVENANCE_NOT_ACT = "not-act"
# The mark the knowledge bundle publishes a kept line by (). The projection shows a lesson outside the
# tree's domain categories only when the record carries the resident's own provenance mark (knowledge_projection
# RESIDENT_SOURCE; a test ties the two names together), and a kept line carried none, so no bundle showed one. Only a
# line in the Mind's own words carries it: one that quotes someone, reports what a named person said, or names a
# whisper (the three checks a reaction line must pass, run on every line for this) is kept all the same, for the
# Mind's own recall, and left out of the bundle, which other people read. LEARN_WITHHELD_FIELD names the check it
# failed, so a bundle with fewer lessons than kept lines can be told from a bundle the export cut.
LEARN_SOURCE = "autonomous-research"
LEARN_WITHHELD_FIELD = "export_withheld"
LEARN_MAX_CHARS = 200
# The blank a printed `--learn` command leaves for the Mind's words. The ask of a Mind with a body prints that command with the
# citation already in it, so run as printed it kept "<line>" as a lesson, and every later start showed it as one.
LEARN_BLANK_RE = re.compile(r"<(?:one )?line\b[^<>]*>")
# What a learn says when the reasoning bank has not confirmed the line (, finding M11). The rule that stops a
# goal's record being sent twice does not fit a kept line: the bank refuses a second copy of a line it holds, and learn
# reads that refusal as kept already (_bank_wrote), so one more run can only add what is missing there. The journal has
# no such check, which is why the allowance is one run and says so.
LEARN_ONCE_MORE = ("The reasoning bank has not confirmed the line, so you may run this learn once more: a line the "
                   "bank already holds is not written twice (the journal may show it twice). If it fails again, go on "
                   "without it")
# How much of the record a refused line collided with is quoted back to the Mind.
REFUSED_QUOTE_CHARS = 120
# The recall step (, audit rank 5): at each goal pick and each wake the row carries the kept
# lines that fit the moment -- for a goal, scored by token overlap with its title and id (relevance, not
# date); for a wake (), scored the same way against the frame the vessel staged for the Mind
# (DELIVERED_SLOTS), the only way this call can see what was delivered. Bounded, and the row prints with no `recall`
# field when nothing fits or the bank cannot be read (fail-open).
RECALL_MAX_LINES = 3
# What the recall reads besides the kept lines and the lessons (): the tree nodes outside the lessons
# branch, the guardrails and the conventions of the Mind's world, scored by the same overlap and held to the same
# RECALL_MAX_LINES and LEARN_MAX_CHARS. Plain reads, no model call and no daemon call, each bounded: a tree node
# counts from depth TREE_MIN_DEPTH (the root and the first level only say what the tree is for), and a convention is
# read for its first CONVENTION_HEAD_BYTES, of at most WIDER_MAX_FILES files.
# rationale: "Why the recall reads the Mind's whole knowledge"
TREE_MIN_DEPTH = 2
WIDER_MAX_FILES = 200
CONVENTION_HEAD_BYTES = 2048
# What a wake recalls against (): the perception envelope the vessel stages in the workspace root and the
# harness hands the model with the result of this call, deleting it then. `.observation` is the latest change,
# farewell or heartbeat frame and `.observation-urgent` the queued urgent events (Zak-Code, src/zakcode/session/
# observation_inbox.py: OBSERVATION_FILENAME, URGENT_FILENAME, OBSERVATION_ENVELOPE_VERSION). The loop only peeks: it
# never consumes, rewrites or deletes a slot, so the Mind is handed the frame whole. A file that does not parse and an
# envelope of another version read as no frame, as the inbox's own reader reads them (misreading a perception is worse
# than missing one), and so does a file over DELIVERED_MAX_BYTES, far above the inbox's own intake floor for a frame
# (OBSERVATION_MAX_CHARS, 16384 characters). Only the string values under `observation` and the envelope's `kind` are
# read, at most DELIVERED_MAX_STRINGS of them, and nothing read leaves _delivered_tokens as text, as the rationale says
# (rationale: "Why a wake recalls what fits what was delivered").
DELIVERED_SLOTS = (".observation", ".observation-urgent")
DELIVERED_ENVELOPE_VERSION = 1
DELIVERED_MAX_BYTES = 256 * 1024
DELIVERED_MAX_STRINGS = 500
# What the decision-point row's `note` says when a wake's recall shows nothing: fixed words, never delivered text.
WAKE_NO_FRAME = "no delivered frame could be read"
WAKE_NOTHING_FITS = "no kept line fits what was delivered"
# The reaction-pairing trigger (): the keep step is asked when a reaction to an act arrives, not only on
# the clock. The reaction arrives as the envelope staged at a DELIVERED_SLOTS path with the wake's rc 2; the loop
# reads that envelope's id the same way the inbox derives it (a producer-supplied envelopeId wins; else the id
# derived from the envelope's content), so the id the loop hands out is the id the vessel prints on the frame's
# second line and learn() keeps beside the act's body-log entry. An id that is not the token shape learn() accepts
# is no reaction at all, and the wake row goes out as before.
ENVELOPE_ID_PREFIX = "env-"
# The recall switch (): profile.yaml's `recall_push` key. `off` leaves `recall` out of every goal and wake
# row and the kept lines out of the first context, so a run's decision points can go unshown; absent or `on` is the
# step above (rationale: "Why the recall push has a switch"). YAML reads an unquoted off or on as a boolean, so a
# word and its boolean are one value; a value in neither set leaves the push on, and the diary line names it.
RECALL_PUSH_KEY = "recall_push"
RECALL_PUSH_WORDS = {"on": True, "true": True, "yes": True, "off": False, "false": False, "no": False}
# The decision-point row (): at each goal and wake row handed out the loop writes one diary line of its own
# saying what the recall step pushed, what the store held, what it cost and where the run stood (the decision turn,
# the last compaction, the consolidate row), so a run reads as a measurement
# (rationale: "Why every goal and wake row leaves a diary row"). `called`, what the Mind looked up for itself at the
# point, lists the calls it made to its own recall verb since the last row (below), and holds CALLED_UNKNOWN only when
# those calls cannot be read.
POINT_ROW_VERSION = 1
CALLED_UNKNOWN = "unknown"
# The Mind's own recall (; rationale: "Why the Mind looks up its own lessons"): `recall` answers the words the
# Mind gives with the lines it kept and the lessons it kept for good, as a row's `recall` shows them, and keeps the call
# in the agent's session directory until a decision-point row lists it:
# {"run", "calls": [{"query", "hit_ids", "turn", "tokens_in", "tokens_out", "latency_ms"}]}. Another run's file reads
# as no calls. The loop has no tokenizer, so a call's tokens_in (its query) and tokens_out (its answer) are the
# characters over RECALL_CHARS_PER_TOKEN, rounded up: an estimate, and the convention says so wherever it names them.
RECALL_CALLS_STATE = "character-recall.json"
RECALL_QUERY_MAX_CHARS = 200
RECALL_CHARS_PER_TOKEN = 4
# The cost fields a call carries: the ones world/scripts/recall-row-reader.py averages.
RECALL_COST_FIELDS = ("tokens_in", "tokens_out", "latency_ms")
# What the decision-point row's `note` says when the calls could not be read (`called` is then CALLED_UNKNOWN).
CALLS_UNREADABLE = "the recall calls could not be read"
# The explicit field that names a lost call (): the decision-point row always carries `calls_lost`, True when
# the recall-call state could not be read (called is then CALLED_UNKNOWN) and False on every other row. The note text
# CALLS_UNREADABLE still says WHY; the field says it is LOST, so a reader needs no note-text rule (use_diary_row.py).
CALLS_LOST_KEY = "calls_lost"
# The count of recall calls dropped because a new run began before a row listed them ( M13). The next row
# carries calls_lost_n: the number of orphaned calls the previous run left behind. 0 or absent when none were lost.
CALLS_LOST_N_KEY = "calls_lost_n"
# The decision-turn counter, in the agent's session directory: {"run", "turn", "compactions", "last_compaction_turn",
# "consolidate_turn"}. The turn rises by 1 at each goal, wake, consolidate and learn row, each first context and each
# compaction; another run's file reads as a counter at zero. A compaction is a row of COMPACTION_LOG, which the
# PreCompact hook appends to (compaction_primer.record_compaction): the one place this loop can learn of one.
TURN_STATE = "character-turn.json"
COMPACTION_LOG = "compaction-placement.jsonl"
# A lesson kept for good is the tree node named by this prefix and its reasoning-bank id (promote() writes it).
LESSON_NODE_PREFIX = "lesson-"
# The consolidate step (): when nothing is due, once a run, the lessons never offered before (kept
# lines whose record carries the body-log entry that measured them) are offered to be kept for good. A
# promoted line becomes one node under LESSONS_NODE in the Mind's knowledge tree, where the recall step reads
# it; the rest fade: they stay in the reasoning bank and are not offered again.
CONSOLIDATE_MAX_LINES = 5
CONSOLIDATE_STATE = "character-consolidate.json"
CONSOLIDATE_OFFERED_MAX = 500
LESSONS_PARENT = "execution"
LESSONS_NODE = "lived-lessons"
# The field of a kept line's record that holds the `<logId>:<seq>` of the body-log goal entry `learn` read for it.
# The consolidate step and promote ask this field and never the text of the line: a citation typed into a line (a
# --not-an-act line ending "[bob:1]") is not a proof (). A line kept without the field, one kept before it
# existed included, is never offered for keeping for good.
KEPT_ENTRY_FIELD = "body_entry"
#: The envelope id of a member's reaction to the act a kept line is about (). A FIELD beside
#: KEPT_ENTRY_FIELD and never the reaction's text: an envelope carries no id field this Mind reads back,
#: so the id the Mind cites is what is kept, and the reaction's own words never are.
KEPT_REACTION_FIELD = "reaction"
#: The characters that say a line quotes someone instead of saying it in the Mind's own words. The
#: reaction rule's third condition (no quote) is the one part of it a line can be checked against;
#: the whisper and the player's name are not checked from an envelope id (it names no sender), so
#: learn() reads the line's own words for them instead ( F1): _player_speech for a line
#: that reports what a named person said or told the Mind, _whispered for a line that names the
#: whisper it came from. An unmarked whisper's text carries neither, so that one case stays with
#: the skill's rule and the convention.
QUOTED_MARKS = "\"'“”‘’»«"
#: A line that reports what a named person said or told the Mind names a player and repeats the
#: member's words instead of saying the lesson ( F1). A capitalised word followed by a
#: reporting verb; the pronouns and stand-in nouns are excluded, so "he said" and "the member
#: told" are not mistaken for a name. What it cannot see is stated in learn()'s docstring.
_PLAYER_SPEECH_RE = re.compile(
    r"\b([A-Z][a-z]{1,31})\s+(?:told|said|asked|instructed|replied|answered|reminded|whispered)\b")
#: The words that are never a player, so a capitalised word before a reporting verb that matches one is not a
#: name: the pronouns and stand-in nouns, plus the stand-ins the close review of  found refusing
#: ordinary lessons ( F2) — nobody/everybody (the counterparts of somebody/someone/everyone) and the
#: loop's own tool or document names (pytest, journal, docs, git). "Bob told me ..." is still a player.
_PLAYER_WORDS = frozenset({"i", "he", "she", "it", "we", "they", "you", "someone", "somebody", "nobody",
                           "person", "member", "owner", "operator", "user", "one", "everyone", "everybody",
                           "pytest", "journal", "docs", "git", "the", "a"})
#: A line that names the whisper it came from ( F1): a whisper is private (perception-
#: reaction rule 7), so a kept line that says it came from one repeats the member's words. The
#: word alone marks it; an unmarked whisper's text carries no marker and stays with the rule.
_WHISPER_RE = re.compile(r"\bwhisper(?:ed|s|ing)?\b", re.IGNORECASE)
CONSOLIDATE_DO = ("Keep for good only what you would still want weeks from now: bash core/scripts/character-record.sh "
                  "--promote <id> [<id> ...]. Promote nothing if nothing is. Then run character-next.sh again.")
# How much of the newest end of a growing file is read: the diary (next), the reasoning bank and the journal index.
DIARY_TAIL_BYTES = 64 * 1024
STORE_TAIL_BYTES = 1024 * 1024
# The diary lines that are not the Mind doing something: this loop's own error lines (character-next.sh writes the
# same opening; a test pins it), its recall-switch line, decision-point rows and kept lines, and a perception the Mind
# chose to ignore. POINT_DIARY_PREFIX is the opening the row's reader parses by (world/scripts/use_diary_row.py).
ERROR_DIARY_PREFIX = "character-loop error: "
RECALL_DIARY_PREFIX = f"character-loop: {RECALL_PUSH_KEY} "
POINT_DIARY_PREFIX = "character-loop recall: "
LEARN_DIARY_PREFIX = "character-record: learn "
PROMOTE_DIARY_PREFIX = "character-record: promote "
IGNORED_PERCEPTION_RE = re.compile(r"perception-reaction:.*\bdecision=ignore\b", re.DOTALL)
# What the two writers of a kept line say (a test pins each to its source): the reasoning bank refusing a line it
# already holds, the journal having written its entry, and the entry's index record missing.
NEAR_DUPLICATE_RE = re.compile(r'"error"\s*:\s*"near_duplicate"')
NEAREST_ID_RE = re.compile(r'"nearest_id"\s*:\s*"(rb-\d+)"')
NEAR_SIMILARITY_RE = re.compile(r'"similarity"\s*:\s*(\d+(?:\.\d+)?)')
NEAR_EXISTING_RE = re.compile(r'"existing"\s*:\s*("(?:[^"\\]|\\.)*")')
BANK_ID_RE = re.compile(r'"id"\s*:\s*"(rb-\d+)"')
JOURNAL_OK = "[journal-append] ok"
JOURNAL_INDEX_MISSED = "journal index add failed"
# What _profile says of a Mind with no profile.yaml (the recall switch reads it as the key being absent).
NO_PROFILE = "no profile.yaml"
# Shown when profile.yaml names no urgent kinds. Display only: which kinds interrupt the Mind
# is decided by the vessel and the harness, never here (rationale: "One home for urgency").
DEFAULT_URGENT_KINDS = (
    "someone speaks to you",
    "your body died or is stuck",
    "a reaction failed",
    "a goal failed three times",
    "farewell",
)


def _now():
    """The framework's wall clock: naive, and UTC by the framework's posture (TZ=UTC on every box,
    architecture-reference.md "Timestamp Posture"). goal-selector.py compares with it, and the goal
    writers stamp with it (datetime.now(): the daemon's mind_api/src/endpoints/aspirations_write.py,
    and aspirations.py), so every time the picker compares was made on this clock while each process
    carries TZ=UTC. A separate UTC clock here would mix two clocks on a box that broke the posture."""
    return datetime.now().replace(microsecond=0)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None


def _printable(text):
    """text with every character UTF-8 cannot carry written as its backslash escape. The only such
    character is a lone surrogate, which a stored JSON escape like "\\ud83d" decodes to, and printing
    one raises: that goal would turn every call into an error and starve the queue. Inside a JSON
    string the escape written here reads back as the same value; all other text stays as it is.
    This process prints UTF-8 because its wrapper sourced _platform.sh, which exports
    PYTHONIOENCODING=utf-8; a harness's own env is not relied on."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _decision_text(obj):
    """The line a decision prints: its JSON, with every character UTF-8 cannot carry written as its escape."""
    return _printable(json.dumps(obj, ensure_ascii=False))


def emit(obj, rc=0):
    if obj.get("next") not in (None, "stop", "idle", "error"):
        waiting = _who_waits()
        if waiting:
            obj = {"next": obj["next"], "first": waiting, **obj}
    print(_decision_text(obj))
    return rc


def _who_waits():
    """What the Mind does first when somebody waits for its answer as this row is handed out: a message typed in the chat (the inbox
    interruptible-sleep.sh polls) or words spoken to it in the world (the staged frames), else "". Both files are only read, the harness
    hands them over right after the row, and a file that cannot be read says nothing."""
    texts = []
    try:
        typed = Path(os.environ.get("MIND_SAY_FILE") or Path(PROJECT_ROOT) / ".say").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        typed = ""
    if typed and not typed.startswith(NOT_TYPED):
        texts.append(TYPED_TO_YOU)
    if any(_holds_words_to_me(_delivered_envelope(Path(PROJECT_ROOT) / name)[0]) for name in DELIVERED_SLOTS):
        texts.append(SPOKEN_TO_YOU)
    return " ".join(texts)


def _holds_words_to_me(envelope):
    """True when a staged envelope holds an urgent "heard" entry that was said to this character."""
    seen = envelope.get("observation") if isinstance(envelope, dict) else None
    if not isinstance(seen, dict):
        return False
    events = seen.get("urgentEvents") if isinstance(seen.get("urgentEvents"), list) else [seen.get("urgentEvent")]
    entries = [e.get("entry") for e in events if isinstance(e, dict)]
    return any(isinstance(e, dict) and e.get("kind") == "heard" and e.get("toMe") is True for e in entries)


# --- the queues -------------------------------------------------------------------------

def _read_queue(path):
    """Aspiration records of one queue file. A missing file is an empty queue. An unreadable
    file, or a line that is not JSON, RAISES: a broken read must never read as 'nothing due'.
    Records split at "\\n" only: splitlines() would also cut one at a raw U+2028 or U+0085 inside a
    string value."""
    if not Path(path).exists():
        return []
    records = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").split("\n"), 1):
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{n} is not JSON ({exc.msg})") from None
    return records


def _seed_key(asp):
    """An aspiration's (id, title) as text, so a record whose id or title is not text still compares."""
    return str(asp.get("id")), str(asp.get("title"))


def _framework_seeds():
    """_seed_key of every aspiration the framework seeds (FRAMEWORK_SEED_FILES), read each call."""
    seeds = set()
    for name in FRAMEWORK_SEED_FILES:
        for asp in _read_queue(Path(PROJECT_ROOT) / "core" / "config" / name):
            if isinstance(asp, dict):
                seeds.add(_seed_key(asp))
    return seeds


def load_goals():
    """(source, goal) for every goal of an active aspiration, world queue first, then agent,
    leaving out the framework's own maintenance aspirations (FRAMEWORK_SEED_FILES). A record of
    the wrong shape (an aspiration that is not an object, goals that are not a list, a goal that is
    not an object) is skipped. A queue whose directory is not resolved, or does not exist, RAISES,
    as an unreadable file does: read as an empty queue it would idle the Mind without a word."""
    seeds = _framework_seeds()
    pairs = []
    for source, base in (("world", WORLD_DIR), ("agent", AGENT_DIR)):
        if not base:
            raise ValueError(f"the {source} queue's directory is not resolved")
        if not Path(base).is_dir():
            raise ValueError(f"the {source} queue's directory {base} does not exist")
        for asp in _read_queue(Path(base) / "aspirations.jsonl"):
            if not isinstance(asp, dict) or str(asp.get("status") or "active") != "active":
                continue
            if _seed_key(asp) in seeds:
                continue
            goals = asp.get("goals")
            for goal in goals if isinstance(goals, list) else []:
                if isinstance(goal, dict):
                    pairs.append((source, goal))
    return pairs


def _runs_this_loop():
    """True for a Mind whose profile.yaml names the loop of this file. Its picker reads the goals of load_goals alone, so the send
    of any other goal would wait there with nothing to hold the next one: its record takes those goals only. Where V2_ENABLED is 1,
    v2 may stand before that line, and the one reader of both is asked."""
    if _profile()[0].get("loop_profile") != "game-character":
        return False
    if os.environ.get("V2_ENABLED") != "1":
        return True
    out = subprocess.run(bash_cmd(Path(__file__).parent / "loop-profile-get.sh", Path(AGENT_DIR).as_posix()), capture_output=True, text=True, timeout=20)
    return out.stdout.strip() == "game-character"


def recorded_goals():
    """load_goals plus, on the one loop, the goals that were filed into a framework seed (body_manners.py filed_goals): the
    record takes a goal the Mind filed itself wherever that loop's text has it filed. The picker above does not offer those."""
    import body_manners
    if _runs_this_loop():
        return load_goals()
    seeds = _framework_seeds()
    return load_goals() + [(source, goal) for source, base in (("world", WORLD_DIR), ("agent", AGENT_DIR))
                           for goal in body_manners.filed_goals(_read_queue(Path(base) / "aspirations.jsonl"), seeds)]


def upkeep_goals():
    """(source, goal) for the framework's own upkeep goals, which recorded_goals leaves out. The one loop is offered them, so an
    aspire can serve one, and it closes them itself: a record says what became of the aspire, and never closes the goal."""
    import body_manners
    if _runs_this_loop():
        return []
    return [(source, goal) for source, base in (("world", WORLD_DIR), ("agent", AGENT_DIR))
            for goal in body_manners.upkeep_goals(_read_queue(Path(base) / "aspirations.jsonl"))]


# --- the picker --------------------------------------------------------------------------

def _interval_hours(goal):
    """A recurring goal's interval: interval_hours, else remind_days x 24, else 24 h."""
    for value, scale in ((goal.get("interval_hours"), 1), (goal.get("remind_days"), 24)):
        try:
            hours = float(value) * scale
        except (TypeError, ValueError, OverflowError):  # OverflowError: an integer too large for a float
            continue
        if hours > 0:
            return hours
    return DEFAULT_RECURRING_INTERVAL_H


def _eligible(participants):
    """The fleet's participant rule, kept identical to goal-selector.py: _is_agent_eligible after
    _ensure_list(participants, ["agent"]) (a test pins the two together). No participants, or
    "agent", picks; ["user"] alone never does; this agent's own name picks; a list of other
    agents' names does not."""
    if participants is None or not isinstance(participants, (list, str)):
        participants = ["agent"]
    elif isinstance(participants, str):
        participants = [participants]
    if not participants:
        return True
    if participants == ["user"]:
        return False
    if "agent" in participants:
        return True
    if AGENT_NAME and AGENT_NAME in participants:
        return True
    return not [p for p in participants if p != "user"]


def _when(value):
    """A stored timestamp as a naive datetime on _now()'s clock (the framework's form), or None when
    it is absent or unreadable, as _parse_iso reads it. One with an offset is converted to the
    process's zone, the zone _now() reads, so it never meets a naive one in a comparison; one the
    conversion cannot place (out of range) reads as None like any unreadable time, so one bad record
    never stops the queue."""
    dt = _parse_iso(value)
    if dt is not None and dt.tzinfo is not None:
        try:
            dt = dt.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):  # OSError: Windows' localtime refuses the year
            return None
    return dt


def _live_ids(pairs):
    """Ids of the goals read that are not finished (TERMINAL_STATUSES): the blocked_by test."""
    return {g.get("id") for _, g in pairs
            if isinstance(g.get("id"), str) and str(g.get("status") or "").lower() not in TERMINAL_STATUSES}


def _blocked_by(goal):
    """The goal ids a goal's blocked_by names: a list of ids, or one id as a bare string."""
    deps = goal.get("blocked_by")
    deps = [deps] if isinstance(deps, str) else deps if isinstance(deps, list) else []
    return [dep for dep in deps if isinstance(dep, str)]


def _unproven_send(goal):
    """(phrase, sent_at) of the aspire the Mind last sent for this goal (its body_aspire, which record `sent`
    writes), while nothing has closed the goal since; else None. Closed since: a one-shot goal no longer pending or
    in progress, a recurring goal whose lastAchievedAt is at or after the send. A send that carries lapsed_at
    (which record writes on a recurring goal's send when a plain done lapses it) is answered: its cycle was
    skipped, and the next send replaces the whole body_aspire. So is one that carries outcome, what record wrote of an aspire
    whose goal it does not close. A body_aspire of the wrong shape, or with a sent_at that does not read as a time, is no send
    (the fleet's fail-open: it holds nothing)."""
    send = goal.get("body_aspire")
    if not isinstance(send, dict) or send.get("lapsed_at") is not None or send.get("outcome") is not None:
        return None
    phrase, sent_at = send.get("phrase"), _when(send.get("sent_at"))
    if not isinstance(phrase, str) or not phrase.strip() or sent_at is None:
        return None
    if goal.get("recurring"):
        last = _when(goal.get("lastAchievedAt"))
        if last is not None and last >= sent_at:
            return None
    elif str(goal.get("status") or "").lower() not in OPEN_STATUSES:
        return None
    return " ".join(phrase.split()), sent_at


def _lapsed_send(goal):
    """(phrase, sent_at) of a recurring goal's send that a plain done lapsed ( M2), else None. The lapse
    was the Mind's omission, not the body's act, so a done that cites the body log's real entry still reads that
    send: the entry is the body's proof, and record() clears the deferral the lapse wrote when it closes. Unlike
    _unproven_send, a send carrying lapsed_at IS answered here — that is the whole point — and a one-shot goal is
    not considered: a lapse set it expired, not lapsed_at, so its body_aspire carries no lapsed_at. A lapsed send
    that a proven done already closed (lastAchievedAt at or after the send, as in _unproven_send) is answered, so
    the same entry cannot close it twice."""
    send = goal.get("body_aspire")
    if not isinstance(send, dict) or send.get("lapsed_at") is None or send.get("outcome") is not None:
        return None
    phrase, sent_at = send.get("phrase"), _when(send.get("sent_at"))
    if not isinstance(phrase, str) or not phrase.strip() or sent_at is None:
        return None
    last = _when(goal.get("lastAchievedAt"))
    if last is not None and last >= sent_at:
        return None
    return " ".join(phrase.split()), sent_at


def _overtaken_send(goal):
    """(phrase, sent_at) of a send whose goal was closed before any entry proved it, else None. The fleet's close asks for no
    entry, so the body can still be at the act: its entry then proves the send of a goal that is closed already. A note this
    loop wrote for that send is its proof, so the send is answered."""
    send = _unproven_send(dict(goal, status=OPEN_STATUSES[0], lastAchievedAt=None))
    if send and _note_is_ours(goal) and f"sent {_iso(send[1])}Z" in str(goal.get("outcome_note") or ""):
        return None
    return send


def _kept_phrase(goal):
    """The phrase the Mind's last aspire for this goal sent (its body_aspire's phrase, spaces collapsed), or None when
    it has none. Unlike _unproven_send it reads every send, proven, lapsed or from an earlier body: a park and a lapse
    leave the phrase in place and only the next `sent` replaces it. The goal line offers it as the phrase to aspire
    with, because the engine files every Mind goal under one key and tells them apart only by this phrase, so a goal
    reworded in the next body reads in the body log as another goal (rationale: "Why a goal keeps its phrase")."""
    send = goal.get("body_aspire")
    phrase = send.get("phrase") if isinstance(send, dict) else None
    if not isinstance(phrase, str) or not phrase.strip():
        return None
    return " ".join(phrase.split())


def _proof_window_end(send):
    """When the wait for an unproven send's proof ends: PENDING_PROOF_MINUTES after it was sent."""
    return send[1] + timedelta(minutes=PENDING_PROOF_MINUTES)


def due_at(goal, now, live_ids, source):
    """When this profile may run the goal, or None if it never picks it.

    Picked: a goal whose id is non-empty text; status pending or in-progress (this loop claims
    nothing); eligible by the fleet's participant rule (_eligible); no blocked_by entry naming a
    goal that is still live (live_ids, from _live_ids over the goals read; always pass it); and no
    claim by another agent that goal-selector.py honours for good. The selector never offers an
    in-progress goal, and gives the agent queue no claim timeout, so another agent's claim on an
    in-progress goal, or on any goal of the agent queue (`source`, the queue the goal came from;
    always pass it), keeps the goal from this profile too.
    Due: a recurring goal at lastAchievedAt + its interval (never, when that interval is too large
    for a date: 7e7 h, 1e9 h, infinity; the selector's `hours < interval` holds such a goal for good
    too), or since it was created when it has never run; a one-shot goal since it was created.
    Never before a deferred_until still ahead.
    Once none is ahead, a defer_reason holds as goal-selector.py holds it: a never-expiring one
    (NEVER_EXPIRING_DEFER_PREFIXES) is never picked, any other holds until defer_reason_set_at +
    DEFAULT_DEFER_TIMEOUT_H, or until words_wait_ends_at when that is sooner (g-353-13847). A past
    deferred_until never clears a defer_reason (g-115-3150).
    Another agent's claim on a pending goal of the world queue holds it until the claim lapses,
    CLAIM_TIMEOUT_H after claimed_at (at most twice a recurring goal's interval); then the goal is
    due since the lapse, as a past deferred_until makes it due since that time. A defer_reason_set_at
    or claimed_at that is absent, unreadable (_when) or still ahead of now holds nothing, as the
    selector's hours_since reads it (the fleet's fail-open).
    An aspire the Mind sent for the goal and nothing has closed since (_unproven_send) holds it until
    PENDING_PROOF_MINUTES after the send, while the body log's proof is awaited; then it is due again.
    """
    gid = goal.get("id")
    if not isinstance(gid, str) or not gid:
        return None
    status = str(goal.get("status") or "").lower()
    if status not in OPEN_STATUSES:
        return None
    if not _eligible(goal.get("participants")):
        return None
    if any(dep in live_ids for dep in _blocked_by(goal)):
        return None
    claimer = goal.get("claimed_by")
    foreign_claim = bool(claimer) and claimer != AGENT_NAME
    if foreign_claim and (status == "in-progress" or source != "world"):
        return None
    due = _when(goal.get("created_at")) or now
    if goal.get("recurring"):
        last = _when(goal.get("lastAchievedAt"))
        if last is not None:
            due = _add_hours(last, _interval_hours(goal))
            if due is None:  # no date holds the sum: read as "or now" it ran the goal on every call
                return None
    hold = _when(goal.get("deferred_until"))
    reason = str(goal.get("defer_reason") or "")
    if reason and (hold is None or hold <= now):
        if reason.lower().startswith(NEVER_EXPIRING_DEFER_PREFIXES):
            return None
        set_at = _when(goal.get("defer_reason_set_at"))
        hold = _add_hours(set_at, DEFAULT_DEFER_TIMEOUT_H) if set_at is not None and set_at <= now else None
        ends = words_wait_ends_at(reason, goal.get("defer_reason_set_at"), goal.get("release_negatives"))
        if hold is not None and ends is not None:
            hold = min(hold, ends)
    if hold is not None and hold > due:
        due = hold
    claimed = _when(goal.get("claimed_at"))
    if foreign_claim and claimed is not None and claimed <= now:
        hours = min(CLAIM_TIMEOUT_H, 2 * _interval_hours(goal)) if goal.get("recurring") else CLAIM_TIMEOUT_H
        lapse = _add_hours(claimed, hours)
        if lapse is not None and lapse > due:
            due = lapse
    send = _unproven_send(goal)
    if send is not None and _proof_window_end(send) > due:
        due = _proof_window_end(send)
    return due


def sends_in_flight(pairs, now):
    """[(source, goal, (phrase, sent_at))] for each aspire the Mind sent that still waits for its proof, oldest
    first: no close since (_unproven_send), its PENDING_PROOF_MINUTES not over, and no failed record since. A
    failed record defers the goal FAILED_RETRY_MINUTES from then, so to at least the wait's end; a deferred_until
    before that (one older than the send, or ending inside the wait) leaves the send waiting.
    Only a goal the picker would offer counts (due_at's id and status rule), and a sent_at more than PROOF_SKEW_S
    ahead of now holds nothing, as due_at reads a claimed_at ahead of now: one bad record never stops the queue."""
    flights = []
    for source, goal in pairs:
        gid = goal.get("id")
        if not isinstance(gid, str) or not gid or str(goal.get("status") or "").lower() not in OPEN_STATUSES:
            continue
        send = _unproven_send(goal)
        if send is None or _proof_window_end(send) <= now or send[1] > now + timedelta(seconds=PROOF_SKEW_S):
            continue
        answered = _when(goal.get("deferred_until"))
        if answered is not None and answered >= _proof_window_end(send):
            continue
        flights.append((source, goal, send))
    return sorted(flights, key=lambda f: (f[2][1], str(f[1].get("id") or "")))


def _rank(goal, due):
    return (PRIORITY_RANK.get(str(goal.get("priority") or "").upper(), 1), due, str(goal.get("id") or ""))


def _urgent_survival(goal):
    """True for a goal tagged SURVIVAL_TAG (tags: a list, or one tag as text; case and spaces aside) whose
    priority is URGENT_PRIORITY: the one goal let through while an aspire waits for its proof."""
    tags = goal.get("tags")
    tags = [tags] if isinstance(tags, str) else tags if isinstance(tags, list) else []
    tagged = any(isinstance(t, str) and t.strip().lower() == SURVIVAL_TAG for t in tags)
    return tagged and str(goal.get("priority") or "").strip().upper() == URGENT_PRIORITY


def _send_hold(pairs, now):
    """When the latest wait of an aspire still waiting for its proof ends (sends_in_flight), or None."""
    return max((_proof_window_end(f[2]) for f in sends_in_flight(pairs, now)), default=None)


def _held_for_send(goal, due, hold):
    """The goal's due time under a waiting aspire's hold: no earlier than `hold`, unless it is an urgent survival
    goal (_urgent_survival), which goes through. A goal that names a skill is held like any other."""
    if hold is not None and due < hold and not _urgent_survival(goal):
        return hold
    return due


def pick(pairs, now):
    """(ready, next_due, held): the goal to run now as (source, goal), or None; the earliest due
    time among the goals not yet due, or None when no other goal will come due by itself; and
    {goal id: [the live goals it waits on, sorted, once each]} for each goal only its blocked_by
    holds back, the first GOALS_MAX_LINES of them in queue order, so a long chain keeps the line short.
    A goal waiting on one that never finishes (a cycle, a prerequisite only someone else can run)
    waits for ever, as on the fleet, whose selector holds it too and whose precheck only reports
    it (dependency-cycle-check.py); this profile runs no precheck, so the wait line reports it.
    While an aspire waits for its proof (sends_in_flight), every goal but an urgent survival goal
    (_urgent_survival) is due no earlier than the end of that wait: the engine keeps one Mind aspire, a newer one
    replaces it, and the body log writes no entry for the one replaced. A goal that names a skill is held too: the
    seeded check-up's skill can aspire, so it waits its turn (the owner, 2026-12-14).
    Order among due goals: HIGH before MEDIUM before LOW, then the oldest due, then the id."""
    live = _live_ids(pairs)
    hold = _send_hold(pairs, now)
    ready, future, held = [], [], {}
    for source, goal in pairs:
        due = due_at(goal, now, live, source)
        if due is None:
            if len(held) < GOALS_MAX_LINES and due_at(goal, now, frozenset(), source) is not None:
                held[goal["id"]] = sorted({dep for dep in _blocked_by(goal) if dep in live})
            continue
        due = _held_for_send(goal, due, hold)
        if due <= now:
            ready.append((_rank(goal, due), source, goal))
        else:
            future.append(due)
    ready.sort(key=lambda r: r[0])
    first = (ready[0][1], ready[0][2]) if ready else None
    return first, (min(future) if future else None), held


def _per_hour(value):
    """Recall reads an hour, as the profile's ceiling or a goal's floor states it: a whole number from 0 to
    999999, written as a number or as its digits. Anything else is not set."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        return int(value)
    return value if type(value) is int and 0 <= value <= 999999 else None


def goal_view(source, goal):
    """The goal as the `goal` line shows it. `aspire_phrase` is there when an aspire was ever sent for it
    (_kept_phrase): the phrase to send again, unless the Mind aims the goal somewhere new. `sent` is there only
    when an aspire sent for it has no proof yet and its wait has ended: the Mind may still find its entry in the
    body log and cite it.
    `recall_reads_per_hour` is there only when the goal sets recall_floor_per_hour: how often its task asks the
    Mind to read its body's log and past, never more than the owner's ceiling allows."""
    view = {
        "id": goal.get("id"),
        "title": goal.get("title"),
        "skill": goal.get("skill") or None,
        "priority": goal.get("priority"),
        "recurring": bool(goal.get("recurring")),
        "source": source,
    }
    kept = _kept_phrase(goal)
    if kept is not None:
        view["aspire_phrase"] = kept
    send = _unproven_send(goal)
    if send is not None:
        view["sent"] = {"phrase": send[0], "at": _iso(send[1])}
    floor = _per_hour(goal.get("recall_floor_per_hour"))
    if floor:
        try:
            ceiling = _per_hour(_profile()[0].get("recall_ceiling_per_hour"))
        except (OSError, ValueError):  # a profile that cannot be read costs this line its ceiling, never the goal
            ceiling = None
        view["recall_reads_per_hour"] = (
            {"at_least": floor} if ceiling is None else {"at_least": min(floor, ceiling), "at_most": ceiling})
    return view


def _wait_line(line, pairs, now):
    """The wait line, plus `sent` while an aspire waits for its proof: why goals are held, and what to look for."""
    sent = [{"id": goal.get("id"), "source": source, "phrase": send[0], "at": _iso(send[1])}
            for source, goal, send in sends_in_flight(pairs, now)]
    return emit({**line, "sent": sent} if sent else line)


def wait_seconds(next_due, now):
    if next_due is None:
        return MAX_WAIT_S
    return max(1, min(MAX_WAIT_S, math.ceil((next_due - now).total_seconds())))


# --- signals and the wait ------------------------------------------------------------------

def stop_raised():
    session = Path(AGENT_DIR) / "session" if AGENT_DIR else None
    return bool(session) and ((session / "stop-requested").exists() or (session / "stop-loop").exists())


def agent_running():
    """True only while agent-state reads RUNNING, read as session-state-get.sh reads it: every
    whitespace character stripped, a missing file being UNINITIALIZED, which is not RUNNING. The
    stop signals are no substitute: graceful-stop D3 and D6 delete them, so a Mind that has
    finished stopping shows none and would be handed goals again (rationale: "Why the loop reads
    agent-state"). A file that cannot be read for any reason but being absent is an error, not
    idle: a failed read must never cancel a live Mind's wake-up."""
    state = Path(AGENT_DIR) / "session" / "agent-state"
    try:
        return "".join(state.read_text(encoding="utf-8", errors="replace").split()) == "RUNNING"
    except FileNotFoundError:
        return False


def wait(seconds):
    """The loop's idle wait, in the foreground: interruptible-sleep.sh with the wake debounce
    off, so every delivered wake breaks it at once (rationale: "Why no debounce"). Three more
    settings say what may break it. WAKE_BLOCKER_ONLY: a partner's board post or claim release
    never does, so a Mind directory shared with other agents spends no model turn on them
    (rationale: "Why only the world wakes it"). SLEEP_STALE_BEFORE: a wake written at or after
    the second this call began does, even if it landed before the sleep script started; the
    wrapper stamps that second (CHARACTER_CALL_START) and a direct run of this file has no
    wrapper, so its wait's own start stands in (rationale: "Why a wake counts from the call's
    start"). A CHARACTER_CALL_START that is not a number raises here: the call's error row.
    The wall clock bounds the wait too, because the script counts one-second steps (see
    MAX_WAIT_S). A member's line waiting in the workspace say inbox breaks the wait as well
    (g-391-312): the sleep script polls <project root>/.say each second, so the wait ends at
    once instead of running out MAX_WAIT_S and delivering the line late. So does an urgent event queued in
    .observation-urgent (g-374-17786): the harness deletes the queue when it hands it over, so one still there has
    not reached the Mind, even when its signal is older than this call. It returns (0, None) at
    the end of the wait or on a stop signal, (2, source) on a wake signal where source is the
    signal name the sleep script printed (g-374-17498) or None when it printed none. No
    output pipe is held beyond the captured stdout, so a timed-out sleep is reaped at once."""
    env = dict(os.environ, WAKE_DEBOUNCE_SECONDS="0", WAKE_BLOCKER_ONLY="1",
               SLEEP_STALE_BEFORE=str(int(os.environ.get("CHARACTER_CALL_START") or time.time())))
    try:
        result = subprocess.run(
            bash_cmd(SCRIPTS / "interruptible-sleep.sh", int(seconds)),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False, timeout=seconds, text=True,
        )
        return result.returncode, _wake_source_from_output(result.stdout)
    except subprocess.TimeoutExpired:
        return 0, None


def _wake_source_from_output(stdout):
    """Parse the WAKE_SOURCE line printed by interruptible-sleep.sh before exit 2
    (g-374-17498). Returns the signal name or None when absent."""
    if not stdout:
        return None
    for line in stdout.splitlines():
        if line.startswith("WAKE_SOURCE "):
            return line[len("WAKE_SOURCE "):]
    return None


def _classify_wake_source(source):
    """Classify the wake source the sleep script named (). A perception wake reads the kind of the
    envelope the vessel staged and answers `<signal>:<kind>` — "change" and "farewell" only, so a staged frame that
    carries no kind (or no readable frame) stays the bare signal name. Any other signal is named as it is. Never
    raises: a wake row is never lost to a classification."""
    if source != "perception-received":
        return source
    for name in DELIVERED_SLOTS:
        envelope, why = _delivered_envelope(Path(PROJECT_ROOT) / name)
        if envelope is None:
            continue
        kind = envelope.get("kind")
        if kind in ("change", "farewell"):
            return f"{source}:{kind}"
        return source
    return source


def _run(argv, timeout, text=None, env=None, cwd=None):
    """(exit code, output) of one script: its stdout and stderr together, the exit code None when it was
    killed for still running after `timeout` seconds. `text` is its stdin. Only temp files are held, never a
    pipe: subprocess.run's timeout waits on a pipe that an orphaned descendant keeps open, which on Windows
    never ends, so over a pipe the timeout fires on some boxes only (rb-101179, guard-4375). The output is
    read as UTF-8 with bad bytes replaced: the wrappers print UTF-8 on every platform (a bare text read uses
    the platform's code page, cp1252 on Windows), and a decode error would fail a record whose write had
    already landed (g-374-2370). `cwd` is where it runs (the body verb runs from the workspace root). A script
    that cannot start raises OSError, which is the caller's to name."""
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out, \
            tempfile.TemporaryFile("w+", encoding="utf-8") as stdin:
        stdin.write(text or "")
        stdin.seek(0)
        try:
            code = subprocess.run(argv, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, env=env,
                                  cwd=cwd, check=False, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            code = None
        out.seek(0)
        return code, out.read()


def _diary(entry):
    """Append one execution-diary line: (True, "") when it landed, else (False, why). It never raises,
    because the line is a trail and a missing one must not become a second failure. The line is built
    here and handed over on stdin as JSON, never composed by the Mind inside a shell quote."""
    try:
        code, text = _run(bash_cmd(SCRIPTS / "execution-diary.sh", "append"), DIARY_TIMEOUT_S, json.dumps(entry))
    except Exception as exc:  # the script could not start, or bash_cmd refused an argument
        return False, f"{type(exc).__name__}: {exc}"
    if code == 0:
        return True, ""
    return False, (f"timed out after {DIARY_TIMEOUT_S} s" if code is None
                   else f"exited {code}: {' '.join(text.split())[-300:]}")


def _storage_problem():
    """Why the queue files cannot be read as the whole truth here, or None. The picker reads them
    directly, which is right only on a local storage backend: under own-cloud the local tree is a
    read-through cache that can lag the store, and a stale read is a confident "nothing due"
    (rationale: "Why the premises are named, and which are checked"). The backend is the one
    storage_backend.get_backend() resolves for every framework process, never a raw env read: a box
    configured through the environment registry has no STORAGE_BACKEND in its shell and still
    resolves to own-cloud. A backend that cannot be resolved raises, and the call's catch-all
    prints that as the error row."""
    from storage_backend import LocalBackend, get_backend  # lazy: only this check pays the import
    backend = get_backend()
    if isinstance(backend, LocalBackend):
        return None
    return (f"the storage backend is {type(backend).__name__}, not local: this loop reads the queue files "
            f"directly, and under own-cloud they are a read-through cache that can lag the store. Run this "
            f"Mind with STORAGE_BACKEND=local (character-loop.md, \"Premises\")")


def error(text, peek=False):
    """Print an error decision after ERROR_WAIT_S (not when peeking), so a fault never spins the loop. The
    diary line that names the fault is written first, here: the line the skill used to ask the Mind for
    broke on the loop's own error text (an apostrophe, a Windows path). Peeking pauses and writes nothing."""
    if not peek:
        time.sleep(ERROR_WAIT_S)
        landed, why = _diary({"entry_type": "observation", "content": f"{ERROR_DIARY_PREFIX}{text}"})
        if not landed:
            print(f"character-loop: the error diary line was not written ({why})", file=sys.stderr)
    return emit({"next": "error", "error": text}, rc=1)


def _daemon_problem():
    """None when the daemon the goal's record is written through answers, else why not. A goal is offered
    only then: with the daemon down both record writes (done, and the 30-minute backoff of failed) fail,
    and this loop reads the queue files directly, so it would offer the same goal again at once and the
    act in the world would repeat on every call. mind-api-start.sh is the script every wrapper runs on its
    first refusal: it exits 0 at once when the daemon is up and its write path is not wedged, and starts the
    daemon when it is not, so a daemon that merely stopped does not wedge the Mind in an error loop."""
    code, text = _run(bash_cmd(SCRIPTS / "mind-api-start.sh"), DAEMON_CHECK_TIMEOUT_S)
    if code == 0:
        return None
    where = "the daemon the goal's record is written through"
    if code is None:
        return f"{where} did not answer within {DAEMON_CHECK_TIMEOUT_S} s (mind-api-start.sh), so no goal is offered"
    return (f"{where} does not answer and could not be started (mind-api-start.sh exited {code}), "
            f"so no goal is offered: {' '.join(text.split())[-300:]}")


def _handed_before(source, goal, peek):
    """The `again` of the goal line: this goal was the last one handed out in this run, and its record still reads as it did
    then, so nothing was recorded for it. A Mind that takes its diary line, or a line it kept (--learn), for the record is
    handed one goal over and over (52 times in nine and a half minutes, g-374-18757), and until this said so each line
    looked like a new task. Every record changes one of the fields compared; a line to keep, an aspire owed, a wait or a
    wake in between changes none. None for any other goal. Peeking writes nothing. Nothing that goes wrong here costs
    the goal: it is said on stderr."""
    try:
        state = _learn_state(_run_started())
        mark = [source, goal.get("id")] + [goal.get(k) for k in ("status", "lastAchievedAt", "deferred_until", "body_aspire")]
        last = state.get("handed")
        same = isinstance(last, dict) and last.get("mark") == mark
        since, times = (last.get("since"), last["times"]) if same else (_iso(_now()), 0)
        if not peek:
            _save_learn_state({**state, "handed": {"mark": mark, "since": since, "times": times + 1}})
    except Exception as exc:
        print(f"character-loop: whether the goal was handed out before is not known ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return None
    if not same:
        return None
    record = f"bash core/scripts/character-record.sh --source {source} {goal.get('id')}"
    return (f"You were given this goal {'once' if times == 1 else f'{times} times'} since {since}, and nothing is recorded "
            "for it: neither a line in your diary nor one you kept (--learn) is its record. If it is done, do not do it "
            f"again. Run {record} done \"<what happened, one line>\" now; if it did not work, the same with failed "
            "\"<why>\"; if you aspired for it, with sent \"<the phrase you aspired to>\". If you have not done it yet, do it "
            "now and record it.")


def _offer(first, peek):
    """The decision for the goal the picker chose: the goal, with the kept lines that fit it when there are
    any, unless its record could not be written. Its decision-point row is written before it is handed out."""
    problem = _daemon_problem()
    if problem:
        return error(problem, peek)
    row = {"next": "goal"}
    again = _handed_before(*first, peek)
    if again:
        row["again"] = again
    row["goal"] = goal_view(*first)
    recall, facts = _recall_point(first[1])
    if recall:
        row["recall"] = recall
    _note_point(peek, "goal", first[1].get("id"), facts, row)
    return emit(row)


# --- the line to keep: asking for one ---------------------------------------------------------

def _tail(path, size):
    """The records in the newest `size` bytes of a JSONL file, oldest first; none when it is missing. A line that is
    not a JSON object is left out, as the first one is when the cut falls inside it. `size=None` reads the whole
    file (g-391-218 M9): a kept line older than the tail still exists for recall."""
    try:
        with open(path, "rb") as fh:
            if size is None:
                lines = fh.read().split(b"\n")
            else:
                fh.seek(max(0, fh.seek(0, os.SEEK_END) - size))
                lines = fh.read().split(b"\n")
    except FileNotFoundError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _session_file(name):
    return Path(AGENT_DIR) / "session" / name


# --- the park: a Mind whose body is dead ---------------------------------------------------

def _own_look():
    """body_manners.own_look at this Mind's body: what the loop itself reads of the body log."""
    import body_manners
    return body_manners.own_look(AGENT_DIR, PROJECT_ROOT, lambda root, args: _run(
        bash_cmd(BODY_VERB, *args), BODY_LOG_TIMEOUT_S, cwd=str(root)))


def _park_run():
    """This run's key for the park's file, or None when the run's start cannot be read."""
    try:
        return _iso(_run_started())
    except (OSError, ValueError, OverflowError):
        return None


def _park_state():
    """This run's park file; a file that is missing, unreadable, odd or another run's reads as {}."""
    try:
        state = json.loads(_session_file(PARK_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    run = _park_run()
    return state if run is not None and state.get("run") == run else {}


def _body_down_since(peek):
    """When the body went down, if it is down now, else None. A log that cannot be read leaves the Mind running, as it
    did before the park (fail-open). A route that says no body exists keeps what the last read saw: a body whose log
    ended stays down, and a Mind whose body never went down is not parked for it."""
    import body_manners
    seen = body_manners.body_down_read(PROJECT_ROOT, _own_look())
    if seen is False:
        return None
    if seen == body_manners.BODY_GONE:
        return _when(_park_state().get("down_since"))
    if not peek and _park_state().get("down_since") != _iso(seen):
        try:
            _session_file(PARK_STATE).write_text(json.dumps({"run": _park_run(), "down_since": _iso(seen)}),
                                                 encoding="utf-8")
        except OSError as exc:
            print(f"character-loop: {PARK_STATE} could not be written ({type(exc).__name__}: {exc})", file=sys.stderr)
    return seen


def _parked(now, peek):
    """The park's decision for this call, or None when the Mind runs as usual: while the body has been down for
    PARK_AFTER_DOWN_MINUTES, a wait row with `parked` (when the body went down). The wait is the usual one, so a wake
    (the body's `life` entry on a respawn is urgent) or a stop breaks it."""
    down = _body_down_since(peek)
    if down is None or now - down < timedelta(minutes=PARK_AFTER_DOWN_MINUTES):
        return None
    if peek:
        return emit({"next": "wait", "seconds": MAX_WAIT_S, "until": None, "held": {}, "parked": _iso(down)})
    rc, wake_src = wait(MAX_WAIT_S)
    if stop_raised():
        return emit({"next": "stop"})
    if not agent_running():
        return emit({"next": "idle"})
    if rc == 2:
        reaction = _reaction_envelope_id()  # : a reaction to an act arrives with the wake
        if reaction is not None:
            asked = _ask_to_keep(_now(), peek, reaction)
            if asked is not None:
                return asked
        row = {"next": "woke"}
        if wake_src:
            row["wake_source"] = _classify_wake_source(wake_src)
        recall, facts = _recall_point()
        if recall:
            row["recall"] = recall
        _note_point(peek, "wake", None, facts, row)
        return emit(row)
    if rc != 0:
        return error(f"interruptible-sleep.sh exited {rc}")
    return emit({"next": "wait", "until": None, "held": {}, "parked": _iso(down)})


def _run_started():
    """When this run began: /start writes agent-state as it begins one, and nothing writes it again before the end."""
    return datetime.fromtimestamp(int(_session_file("agent-state").stat().st_mtime))


def _learn_state(run):
    """The keep step's state for the run that began at `run`. A file that is missing, unreadable or odd reads as a run
    in which nothing was asked yet. A file from another run keeps its `offered_at` and `reaction_at` (the last asks'
    timestamps) so a mid-run rewrite of agent-state neither restarts the ten minutes nor hides earlier acts
    (g-391-218 M10); its `journal_session` is dropped because a new run starts a new journal record."""
    fresh = {"run": _iso(run)}
    try:
        state = json.loads(_session_file(LEARN_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fresh
    if not isinstance(state, dict):
        return fresh
    if state.get("run") == fresh["run"]:
        return state
    if not isinstance(state.get("run"), str):
        return fresh  # an odd file names no run of its own: nothing asked yet
    # Another run's file: carry offered_at, reaction_at and reaction_seen forward, drop journal_session (a new run is
    # a new journal record). The carried reaction_seen is what makes a still-staged frame one offer per reaction, not
    # one per run.
    carried = {"run": fresh["run"]}
    offered = state.get("offered_at")
    if offered is not None:
        carried["offered_at"] = offered
    reacted = state.get("reaction_at")
    if reacted is not None:
        carried["reaction_at"] = reacted
    seen = state.get("reaction_seen")
    if seen is not None:
        carried["reaction_seen"] = seen
    return carried


def _save_learn_state(state):
    """True when the state landed on disk."""
    try:
        _session_file(LEARN_STATE).write_text(json.dumps(state), encoding="utf-8")
    except OSError as exc:
        print(f"character-loop: {LEARN_STATE} could not be written ({type(exc).__name__}: {exc})", file=sys.stderr)
        return False
    return True


def _did_something(since):
    """True when the newest end of the execution diary holds a line from `since` on that shows the Mind recording or
    doing something: any line but this loop's own error, recall-switch, decision-point and kept lines and a
    perception it chose to ignore."""
    for entry in _tail(_session_file("execution-diary.jsonl"), DIARY_TAIL_BYTES):
        at, text = _when(entry.get("timestamp")), str(entry.get("content") or "")
        if at is None or at < since or text.startswith(
                (ERROR_DIARY_PREFIX, RECALL_DIARY_PREFIX, POINT_DIARY_PREFIX,
                 LEARN_DIARY_PREFIX, PROMOTE_DIARY_PREFIX)):
            continue
        if not IGNORED_PERCEPTION_RE.search(text):
            return True
    return False


def _reaction_envelope_id():
    """The envelope id of the reaction staged for this Mind, or None when none is. The id is derived the way the
    inbox derives it (a producer-supplied envelopeId wins; else ENVELOPE_ID_PREFIX + a hash of the envelope's
    content), so the id the loop hands to the keep step is the id the vessel prints on the frame's second line.
    An id that is not the token shape learn() accepts (_reaction_ref) is no reaction at all, and so is a slot
    that cannot be read or holds no frame: a wake is never blocked by a fault here (fail-open, as the recall
    step is). The frame itself is never printed, quoted or kept — only its id leaves here (g-391-311)."""
    for name in DELIVERED_SLOTS:
        envelope, why = _delivered_envelope(Path(PROJECT_ROOT) / name)
        if envelope is None:
            continue
        supplied = envelope.get("envelopeId")
        if isinstance(supplied, str) and supplied.strip():
            ref = supplied.strip()
        else:
            canonical = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            ref = ENVELOPE_ID_PREFIX + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        try:
            return _reaction_ref(ref)
        except _NoProof:
            continue
    return None


def _ask_to_keep(now, peek, reaction=None):
    """Print the `learn` row when one is due and return its exit code; None when none is, and the call goes on to the
    goals. Due LEARN_FIRST_MINUTES into the run, then LEARN_EVERY_MINUTES after the last timed one, when the Mind did
    something since then (_did_something). When a reaction arrives with the wake (`reaction`, the envelope's id),
    the keep is offered at once and the clock does not gate it: the row carries `reaction` beside `since`, and the
    Mind's own record then cites the act's body-log entry and this id together (g-391-311). A reaction offer does not
    move the clock (g-391-357): its row reaches the Mind with the reaction's own frame, which is answered first, so it
    must not spend the timed offer. It is stamped `reaction_at`, which only bounds what a later reaction offer counts
    as new. The row is stamped before it is handed out and not handed out when the stamp did not land, so no call can
    repeat it, and a Mind that ignores a timed one is left alone for LEARN_EVERY_MINUTES.
    It is optional, so nothing that goes wrong here stops the loop: it is said on stderr and the call goes on to the
    goals. That holds for a daemon that does not answer too (the line is kept through it): the row is not spent."""
    try:
        run = _run_started()
        state = _learn_state(run)
        last = _when(state.get("offered_at"))
        first = run + timedelta(minutes=LEARN_FIRST_MINUTES)
        # An ask carried from before this run began (_learn_state) still says what counts, but never brings the
        # run's first ask forward: a new run looks like a mid-run rewrite from here, and is not asked at once.
        if reaction is None:
            if last is None:
                since = run
            else:
                since = last
            due = first if last is None else max(last + timedelta(minutes=LEARN_EVERY_MINUTES), first)
            if now < due or not _did_something(since):
                return None
        else:
            # A reaction arrives: the keep is offered now and the clock does not gate it, but only once per
            # reaction (reaction_seen): the frame stays staged until the harness takes it, and one arrival is one
            # offer. `since` is the last ask of either kind or the run's start, so the record is about new acts.
            # The "did something" gate still holds: a reaction to an act implies an act, and a Mind with nothing
            # since the last ask has nothing to pair and would make something up.
            if state.get("reaction_seen") == reaction:
                return None
            since = max((at for at in (last, _when(state.get("reaction_at"))) if at is not None), default=run)
            if not _did_something(since):
                return None
        problem = _daemon_problem()
    except Exception as exc:
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        print(f"character-loop: skipped asking for a line to keep ({problem})", file=sys.stderr)
        return None
    if not peek:
        if reaction is None:
            stamped = {**state, "offered_at": _iso(now)}
        else:
            stamped = {**state, "reaction_at": _iso(now), "reaction_seen": reaction}
        if not _save_learn_state(stamped):
            return None
        _tick()  # the learn row is a delivery row: it takes a turn
    row = {"next": "learn", "since": _iso(since)}
    if reaction is not None:
        row["reaction"] = reaction
    return emit(row)


def _ask_to_aspire(now, peek):
    """Print the `aspire` row and return its exit code, or None and the call goes on. Due while the body's own record
    counts no aspire of the Mind's in this run, on the schedule both loops share (body_manners.first_aspire; why:
    core/config/rationale/first-aspire.md). When an aspire already waits for its proof, it is that one to send once
    more, with nothing to record. An urgent survival goal due now goes first, and its own aspire counts. With nothing
    to aim at the row is not handed out. Counted before it is handed out, and like `learn` nothing that goes wrong
    here stops the loop."""
    try:
        import body_manners
        first = body_manners.first_aspire(AGENT_DIR, PROJECT_ROOT, now)
        if first["by"] and not peek:
            body_manners.stamp_taken(AGENT_DIR, first["by"])
        if not first["due"] or first["taken"] is not False:  # None: the record cannot say, and the first context asked
            return None
        pairs = load_goals()
        due = pick(pairs, now)[0]
        if due and _urgent_survival(due[1]):
            return None
        flights = sends_in_flight(pairs, now)
        command, keys = body_manners.aspire_ask(PROJECT_ROOT, flights[-1][2][0] if flights else None)
        if keys is None:
            print("character-loop: the body counts no aspire yet, and its units list names nothing to aim at now",
                  file=sys.stderr)
            return None
        row = {"next": "aspire", "send": command}
        if keys:
            row["keys"] = keys
        how = ("run `send` with a key from `keys` in place of <key> (or another from: bash ../bin/body.sh units)" if keys
               else "run `send` exactly as it is")
        why = "Your body counts no aspire from you yet: none was sent, it was refused, or your body restarted since."
        if flights:
            source, goal, _ = flights[-1]
            row.update(goal_id=goal.get("id"), source=source)
            row["do"] = (f"{why} Send the one for {goal.get('id')} once more: {how}. It is not a second one, so "
                         "record nothing.")
        else:
            row["goals"] = _goal_lines(pairs, now)
            row["do"] = (f"{why} Choose what your character does first: {how}, with your goal phrase. Then record the "
                         "goal it serves, one of `goals`: bash core/scripts/character-record.sh --source <its source> "
                         "<goal-id> sent \"<the goal phrase>\"")
        if not peek and not body_manners.stamp_first(AGENT_DIR, now):
            return None
    except Exception as exc:
        print(f"character-loop: skipped asking for an aspire ({type(exc).__name__}: {exc})", file=sys.stderr)
        return None
    return emit(row)


def decide(peek):
    """One decision, printed as one JSON line (the module docstring lists them).

    Any failure in the call, an unreadable queue, a process that would not start or a bug alike,
    is an error decision named by its exception type: a traceback has no `next` and skips the error
    pause, so the skill would run the command again at once and spin the loop."""
    try:
        return _decide(peek)
    except Exception as exc:
        return error(f"{type(exc).__name__}: {exc}", peek)


def _decide(peek):
    """Stop first, then idle when the agent is not RUNNING, then an aspire while the body counts none of the
    Mind's in this run, then a line to keep when one is due (before
    the goals, or a busy queue starves it), then a due goal, then, once a run, the lessons to keep for
    good, else wait (in the call unless peek) and decide again. The state is read again after the wait:
    it is up to 500 s long."""
    if not AGENT_DIR:
        return error("no agent is bound (MIND_AGENT is not set), so no queue or stop signal can be read", peek)
    if stop_raised():
        return emit({"next": "stop"})
    if not agent_running():
        return emit({"next": "idle"})
    problem = _storage_problem()  # after the stop and idle checks: a Mind on a wrong backend can still be stopped
    if problem:
        return error(problem, peek)
    _note_recall_push(peek)  # before any row of the run: the line is its evidence of what the rows carry
    now = _now()
    parked = _parked(now, peek)  # before the keep step and the goals: a dead body's Mind spends nothing on them
    if parked is not None:
        return parked
    asked = _ask_to_aspire(now, peek)  # after the park: a dead body takes no aspire
    if asked is not None:
        return asked
    # A reaction to an act can be staged while the Mind works (the member's line arrives mid-task, as the stored
    # run's was), so the top keep site reads the staged envelope too: one reaction is one offer (reaction_seen).
    reaction = _reaction_envelope_id()
    asked = _ask_to_keep(now, peek, reaction)
    if asked is not None:
        return asked
    pairs = load_goals()
    first, next_due, held = pick(pairs, now)
    if first:
        return _offer(first, peek)
    asked = _ask_to_consolidate(peek)
    if asked is not None:
        return asked
    seconds = wait_seconds(next_due, _now())
    if peek:
        return _wait_line({"next": "wait", "seconds": seconds, "until": _iso(next_due), "held": held}, pairs, now)
    rc, wake_src = wait(seconds)
    if stop_raised():
        return emit({"next": "stop"})
    if not agent_running():
        return emit({"next": "idle"})
    if rc == 2:
        reaction = _reaction_envelope_id()  # : a reaction to an act arrives with the wake
        if reaction is not None:
            asked = _ask_to_keep(_now(), peek, reaction)
            if asked is not None:
                return asked
        row = {"next": "woke"}
        if wake_src:
            row["wake_source"] = _classify_wake_source(wake_src)
        recall, facts = _recall_point()
        if recall:
            row["recall"] = recall
        _note_point(peek, "wake", None, facts, row)
        return emit(row)
    if rc != 0:
        return error(f"interruptible-sleep.sh exited {rc}")
    pairs, now = load_goals(), _now()
    first, next_due, held = pick(pairs, now)
    if first:
        return _offer(first, peek)
    return _wait_line({"next": "wait", "until": _iso(next_due), "held": held}, pairs, now)


# --- the first context ---------------------------------------------------------------------

def _front_matter(text):
    """(front matter, body) of a markdown file; ({}, text) when it has no leading --- block.

    Read the way the served harness reads a rule's front matter (Zak-Code
    rules._split_frontmatter): one `key: value` per line, split at the first colon, quotes
    stripped, the last line of a key wins. Never as YAML: a body skill's description reads
    like "Use Bash, never Read: bash ...", which a YAML parser refuses."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            break
    else:
        return {}, text
    meta = {}
    for raw in lines[1:end]:
        line = raw.strip()
        if line and not line.startswith("#") and ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip().strip("\"'")
    return meta, "\n".join(lines[end + 1:])


def _self_excerpt():
    path = Path(AGENT_DIR) / "self.md" if AGENT_DIR else None
    if not path or not path.exists():
        return "(no self.md)"
    _, body = _front_matter(path.read_text(encoding="utf-8"))
    body = "\n".join(ln for ln in body.strip().splitlines() if ln.strip())
    return body if len(body) <= SELF_MAX_CHARS else body[:SELF_MAX_CHARS].rstrip() + " ..."


def _profile():
    """(profile dict, problem or None). The profile is read for body_skill, urgent_kinds and
    recall_ceiling_per_hour."""
    path = Path(AGENT_DIR) / "profile.yaml" if AGENT_DIR else None
    if not path or not path.exists():
        return {}, NO_PROFILE
    import yaml
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return {}, f"profile.yaml does not parse ({type(exc).__name__})"
    return (data if isinstance(data, dict) else {}), None


def _body_line(profile):
    rel = profile.get("body_skill")
    if not rel:
        return "(your profile names no body skill: body_skill is not set)"
    path = Path(PROJECT_ROOT) / str(rel)
    if not path.exists():
        return f"(the body skill {rel} is missing)"
    meta, _ = _front_matter(path.read_text(encoding="utf-8"))
    desc = " ".join(str(meta.get("description") or "").split())
    return f"{desc} (from {rel})" if desc else f"(the body skill {rel} has no description line: read it)"


def _urgent_line(profile):
    kinds = profile.get("urgent_kinds")
    if isinstance(kinds, list) and kinds:
        return ", ".join(str(k) for k in kinds) + " (from your profile)"
    return ", ".join(DEFAULT_URGENT_KINDS) + " (the defaults; your profile names none)"


def _recall_line(profile):
    """The owner's ceiling on recall reads as one line of the first context, or nothing when the profile sets
    none. The vessel's body verb counts the reads and refuses past the ceiling; this only tells the Mind."""
    ceiling = _per_hour(profile.get("recall_ceiling_per_hour"))
    if ceiling is None:
        return []
    if ceiling == 0:
        return ["RECALL: your owner lets you read your body's log and past 0 times an hour: such a read is refused."]
    return [f"RECALL: your owner lets you read your body's log and past at most {ceiling} times an hour; "
            "below that, how often is your choice."]


def _goal_lines(pairs, now):
    """The first context's goal list, due first, each goal's due time read as pick() reads it (a waiting aspire's
    hold included), so a restart inside the wait never lists a held goal as due."""
    import body_manners
    live = _live_ids(pairs)
    hold = _send_hold(pairs, now)
    rows = []
    for source, goal in pairs:
        due = due_at(goal, now, live, source)
        if due is not None:
            due = _held_for_send(goal, due, hold)
            rows.append((due > now, _rank(goal, due), source, goal))
    rows.sort(key=lambda r: (r[0], r[1]))
    lines = []
    for _, _, source, goal in rows[:GOALS_MAX_LINES]:
        title = body_manners.goal_title(goal, TITLE_MAX_CHARS)
        cadence = f"every {_interval_hours(goal):g} h" if goal.get("recurring") else "once"
        skill = f", skill {goal['skill']}" if goal.get("skill") else ""
        kept = _kept_phrase(goal)
        phrase = f", aspire as \"{kept}\"" if kept else ""  # never cut: it is sent as written
        lines.append(f"- {goal.get('id')} [{goal.get('priority') or 'MEDIUM'}] {title} "
                     f"({cadence}{skill}, source {source}{phrase})")
    if len(rows) > GOALS_MAX_LINES:
        lines.append(f"  (+{len(rows) - GOALS_MAX_LINES} more)")
    if any(_kept_phrase(goal) for _, _, _, goal in rows[:GOALS_MAX_LINES]):
        lines.append("  (aspire as: the phrase your last aspire for that goal sent, in this body or an earlier one. "
                     "Send it as written, unless you aim the goal somewhere new.)")
    return lines or ["(none)"]


def _environment():
    """The key of the environment this Mind's newest body was bound to, or None (body_manners.environment)."""
    import body_manners
    return body_manners.environment(PROJECT_ROOT)


INACTIVE_STATUSES = frozenset(("retired", "superseded", "archived"))  # the store's own inactive set (store_dupe_warn.py)


def _kept_records(measured=False):
    """[(created, line, world, id)] of the lines this Mind kept with --learn and is still active, newest first. The reading
    is body_manners.kept_records, which the one loop hands them out by too (g-391-372)."""
    import body_manners
    return body_manners.kept_records(WORLD_DIR, AGENT_NAME, measured)


def _kept_lines():
    """The first context's block of the newest lines this Mind kept (body_manners.kept_block); empty when none is kept. A
    reasoning bank that cannot be read shows none: it never stops iteration 1."""
    try:
        import body_manners
        return body_manners.kept_block(_kept_records(), _environment())
    except Exception as exc:
        print(f"character-loop: the kept lines could not be read ({type(exc).__name__}: {exc})", file=sys.stderr)
        return []


# --- the recall step: kept lines that fit the moment -----------------------------------------

_RECALL_TOKEN_RE = re.compile(r"[a-z0-9]+")
# Tokens too common in goal titles to carry meaning: the overlap score ignores them, so a line about the
# channel's own mechanics does not recall itself onto every goal.
_RECALL_STOP = frozenset("""a an and are as at be by for from has have in is it its of on or that the this to was
were will with your you my me i""".split())


def _recall_tokens(text):
    """The meaningful tokens of a text: lowercase word characters, stop words and one-character tokens out, and
    digit-only tokens out (a goal id's digits, a count or a time are not what a line is about; g-391-218 M7).
    Plural tokens of four or more letters are folded to their singular form (strip a final 's' or 'es'), so a lesson
    worded as 'furs' or 'millers' matches a goal that says 'fur' or 'miller' (g-391-218 M8). 'es' goes only where
    English adds it, after ss, zz, x, ch or sh (bosses, boxes, churches), and a final 'ss' is no plural (boss,
    glass), so 'horses' and 'trees' fold to 'horse' and 'tree', and 'glasses' and 'glass' to one token."""
    tokens = set()
    for t in _RECALL_TOKEN_RE.findall(str(text).lower()):
        if t in _RECALL_STOP or len(t) <= 1 or t.isdigit():
            continue
        if len(t) >= 4 and t.endswith("es") and t[:-2].endswith(("ss", "zz", "x", "ch", "sh")):
            tokens.add(t[:-2])  # folds "bosses" -> "boss", "boxes" -> "box"
        elif len(t) >= 4 and t.endswith("s") and not t.endswith("ss"):
            tokens.add(t[:-1])  # folds "furs" -> "fur", "horses" -> "horse", "trees" -> "tree"
        else:
            tokens.add(t)
    return tokens


def _recall_view(goal, kept, lessons=(), wider=()):
    """What fits a goal among the kept lines, the lessons kept for good and the wider knowledge: _recall_fit over the
    tokens of its title and id."""
    return _recall_fit(_recall_tokens(goal.get("title")) | _recall_tokens(goal.get("id")), kept, lessons, wider)


def _recall_fit(tokens, kept, lessons=(), wider=()):
    """What fits a moment among the kept lines, the lessons kept for good and the wider knowledge (_wider),
    relevance-first: each scored by how many of the moment's `tokens` it shares (a goal's title and id, or what a wake
    delivered), ties broken newest first, at most RECALL_MAX_LINES in all, whatever their sources, so a guardrail that
    fits better than a kept line takes its place. A tie is settled by date alone, whatever the source, and a
    convention's date is its file's mtime (_conventions): at equal score a newer convention, guardrail or node takes
    the slot of an older kept line. Each is {at, line, world, score}, plus the key of its source when
    it is not a kept line: `node` (a lesson or other knowledge in the tree), `guardrail` or `convention`; world is the
    environment key or None. A lesson both kept and in the tree shows once, and so does any text two sources share.
    Empty when nothing shares a token: a moment recalls nothing rather than everything, and the row prints with no
    `recall` field then. Each entry comes with its id, as [(entry, id)]: a lesson's reasoning-bank id, a guardrail's
    id, a tree node's key or a convention's file name. The decision-point row records the id, and the row handed out
    does not carry it."""
    if not tokens:
        return []
    found = {}  # the line's text -> (created, entry, id, the Mind's own)
    for created, line, world, rb_id, _, _ in kept:
        found.setdefault(" ".join(line.split()), (created, _recall_row(created, line, world), rb_id, True))
    for key, node in lessons:
        text = " ".join(str(node.get("summary") or "").split())
        if text:
            at = str(node.get("last_updated") or "")
            created, row, rb_id, _ = found.get(text) or (at, _recall_row(at, text, None), _lesson_id(key), True)
            found[text] = (created, {**row, "node": key}, rb_id, True)
    for kind, ident, text, at in wider:  # text is already collapsed and cut at LEARN_MAX_CHARS, as a row shows it
        found.setdefault(text, (at, {**_recall_row(at, text, None), kind: ident}, ident, False))
    scored = []
    for text, (created, row, rb_id, own) in found.items():
        score = len(_recall_tokens(text) & tokens)
        if score:
            # A kept line or a lesson kept for good is the Mind's own, a promoted lesson's `node` key or not; at
            # equal score it wins over a wider entry (convention, guardrail, node) so the lesson the Mind learned
            # is not displaced by a wider entry that merely shares one word ( M6).
            scored.append((score, own, created, {**row, "score": score}, rb_id))
    scored.sort(key=lambda s: s[:3], reverse=True)  # the best fit, then the Mind's own lesson, then the newest
    return [(row, rb_id) for _, _, _, row, rb_id in scored[:RECALL_MAX_LINES]]


def _recall_row(created, line, world):
    """One kept line as a `recall` entry."""
    return {"at": created[:10], "line": " ".join(line.split())[:LEARN_MAX_CHARS], "world": world or None}


def _delivered_envelope(path):
    """(envelope, why): the envelope staged at `path`, read without consuming it, or None and why not. `why` is "" when
    the file is absent (the ordinary case: another signal woke the Mind, or the harness has already taken the frame),
    else a fixed phrase naming the kind of fault and never a quotation of the file."""
    try:
        if path.stat().st_size > DELIVERED_MAX_BYTES:
            return None, "it is over the size bound"
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError, RecursionError) as exc:  # unreadable, not UTF-8, not JSON, nested too deep
        return None, f"it could not be read ({type(exc).__name__})"
    if not (isinstance(envelope, dict) and envelope.get("envelopeVersion") == DELIVERED_ENVELOPE_VERSION):
        return None, "it is not an envelope of the version this loop reads"
    return envelope, ""


def _delivered_strings(value, found, depth=0):
    """Add the string values under a staged slice to `found`, never more than DELIVERED_MAX_STRINGS and never deeper
    than 8 levels. Keys are the vessel's own vocabulary and say nothing of what happened, so only values are read."""
    if len(found) >= DELIVERED_MAX_STRINGS or depth > 8:
        return
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _delivered_strings(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _delivered_strings(item, found, depth + 1)


def _delivered_tokens():
    """(tokens, problem) of what the vessel last staged for this Mind: the meaningful tokens (_recall_tokens, digit-only
    ones out: a count, a position and a time are not what a line is about) of the string values under each staged
    envelope's `observation` and of its `kind`. `problem` is "" when at least one frame was read, else WAKE_NO_FRAME. A
    slot that is there and cannot be read is said on stderr by a fixed phrase, because an exception's message can quote
    the file. It never raises and never writes: the frame stays where the vessel put it for the harness to deliver,
    and what was read leaves here only as a set of tokens that become a score, never as text in a row, a note, a
    diary line or a kept line (.claude/rules/perception-reaction.md rules 5 and 7)."""
    found, read = [], 0
    for name in DELIVERED_SLOTS:
        envelope, why = _delivered_envelope(Path(PROJECT_ROOT) / name)
        if why:
            print(f"character-loop: the delivered frame {name} was not read: {why}", file=sys.stderr)
        if envelope is None:
            continue
        read += 1
        if isinstance(envelope.get("kind"), str):
            found.append(envelope["kind"])
        _delivered_strings(envelope.get("observation"), found)
    tokens = {t for t in _recall_tokens(" ".join(found)) if not t.isdigit()}
    return tokens, ("" if read else WAKE_NO_FRAME)


def _recall_push():
    """(pushed, why): whether goal and wake rows, and the first context's kept lines, carry what the Mind learned, from
    profile.yaml's `recall_push` key (rationale: "Why the recall push has a switch"). On when the key is absent:
    today's behaviour. YAML reads an unquoted `off` as False and `on` as True, so a boolean and its word are one
    value (RECALL_PUSH_WORDS). A value in neither set, and a profile that cannot be read, leave the push on and
    `why` says so: a typo never turns the push off by accident and never passes unseen. `why` is "" when there is
    nothing to say, a Mind with no profile.yaml included. It never raises: the push is a service to the row, never
    a gate on it."""
    try:
        profile, problem = _profile()
    except Exception as exc:  # a profile the reader cannot take (a date YAML refuses): the push stays on
        return True, f"profile.yaml could not be read ({type(exc).__name__})"
    if RECALL_PUSH_KEY not in profile:
        return True, ("" if problem in (None, NO_PROFILE) else problem)
    value = profile[RECALL_PUSH_KEY]
    word = ("on" if value else "off") if isinstance(value, bool) else str(value).strip().lower()
    if word in RECALL_PUSH_WORDS:
        return RECALL_PUSH_WORDS[word], ""
    return True, f"{RECALL_PUSH_KEY} {' '.join(str(value).split())[:40]!r} is not on or off"


def _recall_pushed():
    """(pushed, why): whether this call's rows carry what the Mind learned, and why the switch's value was not
    understood ("" when it was). A value the switch did not understand, or a profile it could not read, is said on
    stderr every time, as every other recall failure is."""
    pushed, why = _recall_push()
    if why:
        print(f"character-loop: {why}, so the recall stays on", file=sys.stderr)
    return pushed, why


def _note_recall_push(peek):
    """Write the push's value to the execution diary, so the run's evidence shows which rows it was given: once per
    run, at its first decision, and again only if the profile changes the value mid-run. The run's state
    (LEARN_STATE) records what was written, and only once the line landed, so a line that did not is tried again at
    the next call. The line is {"push_on": bool}, plus a "note" when the value was not understood: g-391-124's
    per-row diary rows carry the same `push_on`. Peeking writes nothing. Nothing that goes wrong here stops the
    loop: it is said on stderr."""
    if peek:
        return
    try:
        pushed, why = _recall_push()
        state = _learn_state(_run_started())
        if state.get(RECALL_PUSH_KEY) == pushed:
            return
        row = {"push_on": pushed, **({"note": why} if why else {})}
        landed, problem = _diary({"entry_type": "observation", "content": f"{RECALL_DIARY_PREFIX}{json.dumps(row)}"})
        if landed:
            _save_learn_state({**state, RECALL_PUSH_KEY: pushed})
        else:
            print(f"character-loop: the {RECALL_PUSH_KEY} diary line was not written ({problem})", file=sys.stderr)
    except Exception as exc:
        print(f"character-loop: the {RECALL_PUSH_KEY} diary line was not written ({type(exc).__name__}: {exc})",
              file=sys.stderr)


def _recall_point(goal=None):
    """(recall, facts) of one goal row (`goal` is its record) or one wake row (None): the `recall` field to hand out,
    or None when there is nothing to show, the profile turns the push off or the store cannot be read (the failure is
    said on stderr and the row prints without the field: recall never stops the loop), and what the decision-point
    row records of it: {"push_on", "pushed" (the ids shown), "store_has" (the ids of the lessons the store holds),
    "notes"}. A goal is scored against its title and id; a wake against what was delivered (_delivered_tokens), by the
    same scoring (_recall_fit): a wake with no readable frame, or one nothing fits, shows nothing, and `notes` says
    which (WAKE_NO_FRAME, WAKE_NOTHING_FITS). The lessons are read when the push is off too: the row's storage check
    reads `store_has` in a run whose rows carry no recall; the delivered frame is not, nor is the wider knowledge
    (_wider), which `store_has` never lists: it holds the lessons alone, so the row stays small."""
    pushed, why = _recall_pushed()
    facts = {"push_on": pushed, "pushed": [], "store_has": [], "notes": [why] if why else []}
    try:
        nodes = _tree_read()
        kept, lessons = _kept_records(), _lessons(nodes)
        facts["store_has"] = _lesson_ids(kept, lessons)
        if not pushed:
            return None, facts
        wider = _wider(nodes)
        if goal is not None:
            shown = _recall_view(goal, kept, lessons, wider)
        else:
            tokens, problem = _delivered_tokens()
            shown = _recall_fit(tokens, kept, lessons, wider)
            if problem or not shown:
                facts["notes"].append(problem or WAKE_NOTHING_FITS)
    except Exception as exc:
        print(f"character-loop: the recall lines could not be read ({type(exc).__name__}: {exc})", file=sys.stderr)
        facts["notes"].append("the kept lines could not be read")
        return None, facts
    facts["pushed"] = [str(i) for _, i in shown if i]
    return [row for row, _ in shown] or None, facts


# --- the decision-point row: what each goal and wake row was handed out with -------------------

def _turn_state(run):
    """The decision-turn counter of the run that began at `run`: {"run", "turn", "compactions",
    "last_compaction_turn", "consolidate_turn"}. A file that is missing, unreadable, odd or from another run reads as
    a counter at zero."""
    fresh = {"run": _iso(run), "turn": 0, "compactions": 0, "last_compaction_turn": None, "consolidate_turn": None}
    try:
        state = json.loads(_session_file(TURN_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fresh
    if not isinstance(state, dict) or state.get("run") != fresh["run"]:
        return fresh
    for key in fresh:
        value = state.get(key)
        if key != "run" and not (value is None and key.endswith("_turn")) and not (
                isinstance(value, int) and not isinstance(value, bool) and value >= 0):
            return fresh
    return {key: state.get(key) for key in fresh}


def _compactions_since(run):
    """How many compactions the Mind's context went through since `run`: the rows of COMPACTION_LOG (one per
    compaction) stamped at or after it. 0 when there is no log."""
    count = 0
    for row in _tail(_session_file(COMPACTION_LOG), STORE_TAIL_BYTES):
        at = _when(row.get("ts"))
        if at is not None and at >= run:
            count += 1
    return count


def _count_compactions(run, state):
    """`state`, the decision-turn counter (_turn_state), raised by the compactions logged since its last count: each
    takes a turn ahead of the row that follows, the last of them is `last_compaction_turn`, and `compactions` becomes
    the total counted. The one place a compaction is counted: _tick writes the result, and _keep_recall_call only reads
    it, so a call made after a compaction is stamped with the turn the next row will count it at."""
    seen = _compactions_since(run)
    if seen > state["compactions"]:
        state["turn"] += seen - state["compactions"]
        state["last_compaction_turn"] = state["turn"]
    state["compactions"] = seen
    return state


def _tick(consolidate=False):
    """Count one more decision turn and return the counter's state, or None (said on stderr) when it could not be
    kept. The turn rises by 1 at each goal, wake, consolidate and learn row and each first context, and by 1 at each
    compaction since the last count, so a row's turn is the one the harness's counter gives the row in the
    transcript (the control's SPEC, section 1); an aspire, wait, stop, idle or error row takes none. `consolidate`
    stamps this turn as the consolidate row's. Nothing that goes wrong here stops the loop."""
    try:
        run = _run_started()
        state = _count_compactions(run, _turn_state(run))
        state["turn"] += 1
        if consolidate:
            state["consolidate_turn"] = state["turn"]
        _session_file(TURN_STATE).write_text(json.dumps(state), encoding="utf-8")
        return state
    except Exception as exc:
        print(f"character-loop: the decision turn could not be counted ({type(exc).__name__}: {exc})", file=sys.stderr)
        return None


def _lesson_id(key):
    """The reasoning-bank id of a lesson kept for good: its tree node's key without the prefix promote() gave it."""
    return key[len(LESSON_NODE_PREFIX):] if key.startswith(LESSON_NODE_PREFIX) else key


def _lesson_ids(kept, lessons):
    """The ids of every lesson in the store: each kept line's reasoning-bank id, then the id of each lesson kept for
    good that no kept line holds, each once."""
    ids = [str(k[3]) for k in kept if k[3]]
    ids += [_lesson_id(key) for key, _ in lessons]
    return list(dict.fromkeys(ids))


def _note_point(peek, kind, goal_id, facts, row):
    """Write the decision-point row of the goal or wake `row` about to be handed out: one execution-diary line,
    POINT_DIARY_PREFIX and a JSON object (character-loop.md, "The decision-point row"). It is built and written here,
    never by the Mind, and the turn is counted (_tick) whether or not the line lands, so the counter stays the
    harness's. `bytes_added` is what the recall added to the line handed out. `called` lists the Mind's own lookups
    since the last row (_recall_calls), each at the turn it was made, and they leave the state only once the line that
    listed them has landed, so a row that did not land leaves them for the next. Peeking counts, writes and lists
    nothing. Nothing that goes wrong here stops the loop: it is said on stderr, and the row is handed out all the
    same."""
    if peek:
        return
    try:
        state = _tick()
        if state is None:  # the counter could not be kept: said on stderr
            return
        if kind == "goal" and not (isinstance(goal_id, str) and goal_id):
            raise ValueError("the goal has no id")
        without = {k: v for k, v in row.items() if k != "recall"}
        notes, unread = list(facts["notes"]), False
        with _recall_calls_lock():  # the calls and the lost count are read in one step
            try:
                calls = _recall_calls(state["run"])
            except ValueError:  # a state that cannot be read as calls is neither a none nor a count: the row says so
                calls, unread = [], True
                notes.append(CALLS_UNREADABLE)
            # Read the count of calls lost to a previous run change ( M13).
            try:
                lost_n = _lost_n(state["run"])
            except ValueError:
                lost_n = 0
        point = {
            "v": POINT_ROW_VERSION, "kind": kind, "turn": state["turn"], "goal_id": goal_id if kind == "goal" else None,
            "push_on": facts["push_on"], "pushed": facts["pushed"],
            "called": CALLED_UNKNOWN if unread else calls, CALLS_LOST_KEY: unread, "store_has": facts["store_has"],
            "bytes_added": len(_decision_text(row).encode("utf-8")) - len(_decision_text(without).encode("utf-8")),
            "last_compaction_turn": state["last_compaction_turn"], "consolidate_turn": state["consolidate_turn"],
            "run": state["run"],
        }
        if lost_n:
            point[CALLS_LOST_N_KEY] = lost_n
        if notes:
            point["note"] = "; ".join(notes)
        landed, why = _diary({"entry_type": "observation",
                              "content": POINT_DIARY_PREFIX + json.dumps(point, separators=(",", ":"))})
        if not landed:
            print(f"character-loop: the decision-point diary row was not written ({why})", file=sys.stderr)
        elif calls or unread or lost_n:  # listed, so out of the state; an unreadable state starts over
            _forget_recall_calls(state["run"], len(calls))
            if lost_n:  # clear the lost count now that the row has named it (M13)
                with _recall_calls_lock():
                    _save_recall_calls(state["run"], _recall_calls(state["run"]) if not unread else [])
    except Exception as exc:
        print(f"character-loop: the decision-point diary row was not written ({type(exc).__name__}: {exc})",
              file=sys.stderr)


# --- the Mind's own recall: a lookup it starts itself, listed by the next row ---------------

def _estimate_tokens(text):
    """The tokens of a text, as an estimate: this loop has no tokenizer (RECALL_CHARS_PER_TOKEN)."""
    return math.ceil(len(text) / RECALL_CHARS_PER_TOKEN)


def _is_call(call):
    """True when `call` is one the row's parser takes (world/scripts/use_diary_row.py): an object with a `query`
    string, a `hit_ids` list of strings and a `turn` that is a whole number, and a whole number in each cost field it
    carries. A row that parser refuses is an error to every reader, so a call that is not one is never copied into a
    row."""
    def whole(value):
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    return (isinstance(call, dict) and isinstance(call.get("query"), str) and isinstance(call.get("hit_ids"), list)
            and all(isinstance(i, str) for i in call["hit_ids"]) and whole(call.get("turn"))
            and all(whole(call[field]) for field in RECALL_COST_FIELDS if field in call))


def _read_recall_state():
    """The raw JSON object from the recall-calls state file, or None when missing/unreadable. Raises ValueError when
    the file is there but is not a valid JSON object (caller decides what to do)."""
    try:
        state = json.loads(_session_file(RECALL_CALLS_STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{RECALL_CALLS_STATE} could not be read ({type(exc).__name__})") from None
    if not isinstance(state, dict):
        raise ValueError(f"{RECALL_CALLS_STATE} is not an object")
    return state


def _recall_calls(run):
    """The calls the Mind made to `recall` in the run that began at `run` (its ISO text) that no row has listed yet,
    oldest first, each as the row carries it: {"query", "hit_ids", "turn", "tokens_in", "tokens_out", "latency_ms"}.
    [] when the file is missing or is another run's. A file that is there and cannot be read as calls raises
    ValueError: the row then says `unknown`, because a list it could not read is neither a none nor a count."""
    state = _read_recall_state()
    if state is None:
        return []
    if state.get("run") != run:
        return []
    calls = state.get("calls")
    if not (isinstance(calls, list) and all(_is_call(call) for call in calls)):
        raise ValueError(f"{RECALL_CALLS_STATE} holds something that is not a call")
    return calls


def _lost_n(run):
    """The count of calls lost to a run change ( M13): 0 when the state file is this run's, the stored count
    when it is the same run (accumulated across multiple run changes within a run), or the stored count plus the
    orphaned calls when the file is another run's (not yet cleared). Raises ValueError on an unreadable state."""
    state = _read_recall_state()
    if state is None:
        return 0
    stored = state.get(CALLS_LOST_N_KEY, 0)
    if not isinstance(stored, int) or stored < 0:
        stored = 0
    if state.get("run") != run:
        # Another run's file: count its calls as additionally lost.
        calls = state.get("calls")
        if isinstance(calls, list):
            stored += len(calls)
    return stored



@contextlib.contextmanager
def _recall_calls_lock():
    """Hold the one lock every read and write of the calls' state takes, so two recall calls made at once (two tool
    calls in one turn) never read the same list and each write the other's call away (found by the research desk on
    Dec 12, 2026). An OS lock on a sidecar file, as _evolution_spool takes: the OS drops it when its holder dies, so a
    killed call blocks nobody, and the file is never unlinked, which would let two processes lock two inodes. Reads
    take it too: on Windows a reader's open handle makes the writer's os.replace fail."""
    fd = os.open(str(_session_file(RECALL_CALLS_STATE + ".lock")), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # retries for about 10 s, then raises OSError
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)  # on POSIX this is the unlock


def _save_recall_calls(run, calls, lost_n=0):
    """True when the calls landed on disk; else it is said on stderr. The file is written beside itself and moved into
    place, so a reader never meets half of it. The caller holds _recall_calls_lock."""
    path, tmp = _session_file(RECALL_CALLS_STATE), None
    try:
        obj = {"run": run, "calls": calls}
        if lost_n:
            obj[CALLS_LOST_N_KEY] = lost_n
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj))
        os.replace(tmp, str(path))
    except OSError as exc:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        print(f"character-loop: {RECALL_CALLS_STATE} could not be written ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return False
    return True


def _forget_recall_calls(run, listed):
    """Take the first `listed` calls out of the state: the row that listed them has landed. A state that cannot be read
    as calls starts over empty, so the one row that said `unknown` is the last to. One locked step, so a call kept
    after the row read the list stays."""
    with _recall_calls_lock():
        try:
            rest = _recall_calls(run)[listed:]
        except ValueError:
            rest = []
        _save_recall_calls(run, rest)


def _keep_recall_call(call):
    """Keep one call until a row lists it, stamped with the turn the loop stands on: the counter's own, with the
    compactions logged since its last count counted as the next row will count them (_count_compactions), read and never
    written (_tick alone counts), so the call is read at the decision point the Mind made it at, after a compaction too.
    It never raises: a lookup that answered is not undone by a call that could not be kept, and the failure is said on
    stderr. When the state file holds another run's calls, they are counted into `calls_lost_n` (g-391-218 M13) so
    the next decision-point row names the loss rather than overwriting them silently."""
    try:
        began = _run_started()
        run = _iso(began)
        turn = _count_compactions(began, _turn_state(began))["turn"]
        with _recall_calls_lock():  # read, count, add and write as one step: a call made at the same moment is not lost
            # Detect orphaned calls from another run and carry the count forward (M13).
            try:
                lost_n = _lost_n(run)
            except ValueError as exc:
                print(f"character-loop: this recall call was not kept: {exc}", file=sys.stderr)
                return
            try:
                calls = _recall_calls(run)
            except ValueError:
                calls = []
            _save_recall_calls(run, [*calls, {**call, "turn": turn}], lost_n)
    except Exception as exc:
        print(f"character-loop: this recall call was not kept ({type(exc).__name__}: {exc})", file=sys.stderr)


def _not_looked_up(detail):
    return emit({"recall": False, "state": "not-looked-up", "detail": detail}, rc=RC_NOT_SENT)


def recall(words):
    """The Mind's own lookup (rationale: "Why the Mind looks up its own lessons"): the kept lines, the lessons kept for
    good and the rest of what its tree, guardrails and conventions hold (_wider) that share a word with `words`, scored
    as a row's recall is (_recall_fit: at most RECALL_MAX_LINES, the best fit first, then the newest), whether or not
    the push is on, because the switch gates what a row carries and never what the Mind asks for. The words are the
    Mind's own and are read as typed, at most RECALL_QUERY_MAX_CHARS of
    them; this reads no delivered frame and no body note, so no perception reaches the answer. One JSON line and an
    exit code:

      0 looked up      {"recall": [{"at", "line", "world", "score"[, "node" | "guardrail" | "convention"]}, ...]}:
                       the entries a row's `recall` carries, an empty list when nothing fits. The call is kept for the
                       next goal or wake row to list (_note_point)
      3 not looked up  {"recall": false, "state": "not-looked-up", "detail"}: no agent is bound, no words were given,
                       the storage backend is not local, or the stores could not be read. Nothing is kept of the call

    A call that answered and could not be kept is said on stderr and still answers."""
    started = time.monotonic()
    query = " ".join(" ".join(words).split())[:RECALL_QUERY_MAX_CHARS]
    if not AGENT_DIR:
        return _not_looked_up("no agent is bound (MIND_AGENT is not set), so nothing can be looked up")
    if not query:
        return _not_looked_up("no words were given: say what you want to look up")
    try:
        problem = _storage_problem()  # the stores are read directly, as the picker reads its queues
        if problem:
            return _not_looked_up(problem)
        nodes = _tree_read()
        shown = _recall_fit(_recall_tokens(query), _kept_records(), _lessons(nodes), _wider(nodes))
    except Exception as exc:
        return _not_looked_up(f"the kept lines could not be read ({type(exc).__name__}: {exc})")
    latency_ms = round((time.monotonic() - started) * 1000)
    answer = _decision_text({"recall": [row for row, _ in shown]})
    _keep_recall_call({"query": query, "hit_ids": [str(i) for _, i in shown if i], "tokens_in": _estimate_tokens(query),
                       "tokens_out": _estimate_tokens(answer), "latency_ms": latency_ms})
    print(answer)
    return 0


# --- the wider recall: what the Mind's world holds besides its own lines () -----------

def _knowledge(nodes):
    """[(key, text, at)] of the tree `nodes` that carry knowledge: all but the lessons kept for good (the recall holds
    those already), the node that holds them (LESSONS_NODE) and the routing nodes, those whose depth is under
    TREE_MIN_DEPTH. A node with no depth reads as knowledge and one with no summary as nothing. `text` is the summary
    as a row shows it: spaces collapsed, cut at LEARN_MAX_CHARS."""
    found = []
    for key, node in nodes.items():
        depth = node.get("depth")
        if node.get("parent") == LESSONS_NODE or key == LESSONS_NODE or (
                isinstance(depth, int) and not isinstance(depth, bool) and depth < TREE_MIN_DEPTH):
            continue
        text = " ".join(str(node.get("summary") or "").split())[:LEARN_MAX_CHARS]
        if text:
            found.append((str(key), text, str(node.get("last_updated") or "")))
    return found


def _guardrails():
    """[(id, text, at)] of the guardrails of the Mind's world that are still active (not retired, superseded or
    archived), read from the newest STORE_TAIL_BYTES of guardrails.jsonl as the reasoning bank is (an older one is
    not seen). `text` is the rule as a row shows it; a record with no id or no rule is left out. [] when there is no
    file; any other read error reaches the caller."""
    found = []
    for record in _tail(Path(WORLD_DIR) / "guardrails.jsonl", STORE_TAIL_BYTES):
        ident, rule = record.get("id"), record.get("rule")
        if isinstance(ident, str) and ident and isinstance(rule, str) and record.get("status") not in INACTIVE_STATUSES:
            text = " ".join(rule.split())[:LEARN_MAX_CHARS]
            if text:
                found.append((ident, text, str(record.get("created") or "")))
    return found


def _convention_text(head):
    """The words a convention is recalled by, out of the start of its file: its first heading and the first paragraph
    of prose under it (a hard-wrapped paragraph reads whole), as "heading: prose", the front matter left out, spaces
    collapsed, cut at LEARN_MAX_CHARS. "" when the start says neither."""
    lines = head.splitlines()
    if lines and lines[0].strip() == "---":  # front matter: skip to its close, or read nothing when the head ends first
        close = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
        lines = lines[close + 1:] if close else []
    title, prose = "", []
    for line in map(str.strip, lines):
        if line.startswith("#"):
            if prose:
                break
            title = title or line.lstrip("#").strip()
        elif line:
            prose.append(line)
        elif prose:
            break
    return " ".join(": ".join(part for part in (title, " ".join(prose)) if part).split())[:LEARN_MAX_CHARS]


def _conventions():
    """[(file name, text, at)] of the conventions of the Mind's world: the first WIDER_MAX_FILES `.md` files of its
    conventions directory by name, each read for its first CONVENTION_HEAD_BYTES only (_convention_text), `at` the day
    the file was last changed. A file that cannot be read, or says nothing, is left out; [] when there is no
    directory."""
    folder, found = Path(WORLD_DIR) / "conventions", []
    try:
        names = sorted(e.name for e in os.scandir(folder) if e.name.endswith(".md") and e.is_file())
    except FileNotFoundError:
        return found
    for name in names[:WIDER_MAX_FILES]:
        try:
            with open(folder / name, "rb") as fh:
                head = fh.read(CONVENTION_HEAD_BYTES).decode("utf-8", "replace")
                changed = _iso(datetime.fromtimestamp(os.fstat(fh.fileno()).st_mtime))
        except OSError:
            continue
        text = _convention_text(head)
        if text:
            found.append((name, text, changed))
    return found


def _wider(nodes):
    """[(kind, id, text, at)] of what the recall reads besides the Mind's kept lines and lessons: the knowledge in its
    tree `nodes` (kind "node"), its guardrails ("guardrail") and its conventions ("convention"), `kind` being the key an
    entry names its source by. A row and the verb read the same candidates. Each store is read on its own: one that
    cannot be read is said on stderr and leaves the others, so the recall never stops for the want of one."""
    found = []
    for kind, read in (("node", lambda: _knowledge(nodes)), ("guardrail", _guardrails), ("convention", _conventions)):
        try:
            found += [(kind, *item) for item in read()]
        except Exception as exc:
            print(f"character-loop: the {kind}s could not be read ({type(exc).__name__}: {exc})", file=sys.stderr)
    return found


# --- consolidating: the lessons worth keeping for good ----------------------------------------

def _tree_nodes():
    """The Mind's knowledge-tree nodes by key; {} when it has no tree."""
    import yaml  # lazy: only the recall and consolidate steps pay for it
    try:
        text = (Path(WORLD_DIR) / "knowledge" / "tree" / "_tree.yaml").read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = yaml.safe_load(text)
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return {k: n for k, n in nodes.items() if isinstance(n, dict)} if isinstance(nodes, dict) else {}


def _tree_read():
    """The Mind's knowledge-tree nodes (_tree_nodes), read once for a recall; {} when the tree cannot be read, which is
    said on stderr: the recall still shows the kept lines and what the other stores hold."""
    try:
        return _tree_nodes()
    except Exception as exc:
        print(f"character-loop: the tree could not be read ({type(exc).__name__}: {exc})", file=sys.stderr)
        return {}


def _lessons(nodes):
    """[(key, node)] of the lessons kept for good among the tree `nodes`: the children of LESSONS_NODE."""
    return [(k, n) for k, n in nodes.items() if n.get("parent") == LESSONS_NODE]


def _consolidate_state():
    """{"run", "offered"} of the consolidate step; a file that is missing, unreadable or odd reads as nothing offered."""
    try:
        state = json.loads(_session_file(CONSOLIDATE_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}
    offered = state.get("offered")
    return {"run": state.get("run"), "offered": offered if isinstance(offered, list) else []}


def _ask_to_consolidate(peek):
    """Print the `consolidate` row and return its exit code, or None and the call goes on to the wait. Asked when
    nothing is due, once a run, and only about lessons never offered before: kept lines whose record carries the
    body-log entry that measured them. Offered means offered, promoted or not, except a lesson whose promote did not
    land, which promote() takes back off the list (_offer_again). Like `learn` it is optional, so
    nothing that goes wrong here stops the loop, and it is stamped before it is handed out so no call can repeat it."""
    try:
        run = _iso(_run_started())
        state = _consolidate_state()
        if state["run"] == run:
            return None
        offered = set(state["offered"])
        fresh = [(c, line, i) for c, line, _, i, _, _ in _kept_records(measured=True)
                 if i and i not in offered][:CONSOLIDATE_MAX_LINES]
        if not fresh:
            return None
        problem = _daemon_problem()  # the promotion is written through it
    except Exception as exc:
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        print(f"character-loop: skipped asking to consolidate ({problem})", file=sys.stderr)
        return None
    if not peek:
        ids = (state["offered"] + [i for _, _, i in fresh])[-CONSOLIDATE_OFFERED_MAX:]
        try:
            _session_file(CONSOLIDATE_STATE).write_text(json.dumps({"run": run, "offered": ids}), encoding="utf-8")
        except OSError as exc:
            print(f"character-loop: {CONSOLIDATE_STATE} could not be written ({type(exc).__name__}: {exc})",
                  file=sys.stderr)
            return None
        _tick(consolidate=True)  # the consolidate row is a delivery row: it takes a turn
    return emit({"next": "consolidate", "lines": [{"id": i, "at": c[:10], "line": line} for c, line, i in fresh],
                 "do": CONSOLIDATE_DO})


def _offer_again(ids):
    """Take `ids` back off the consolidate step's offered list, and say so in words for a row's `detail` ("" when none
    of them was on it, or the list could not be written): a lesson the Mind chose, whose promote did not land, was not
    passed over, so a later run offers it again (g-391-218, finding M5). It never raises: what promote reports does
    not turn on it."""
    try:
        state = _consolidate_state()
        back = [i for i in dict.fromkeys(ids) if i in state["offered"]]
        if not back:
            return ""
        left = [i for i in state["offered"] if i not in back]
        _session_file(CONSOLIDATE_STATE).write_text(json.dumps({"run": state["run"], "offered": left}),
                                                    encoding="utf-8")
    except Exception as exc:
        print(f"character-loop: {CONSOLIDATE_STATE} could not be written ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return ""
    return f"; {', '.join(back)} will be offered again on a later run"


def _add_node(parent, key, summary, content):
    """One knowledge-tree child node, through tree-add-child-node.sh: None when it landed, else why not."""
    argv = bash_cmd(SCRIPTS / "tree-add-child-node.sh", "--parent", parent, "--key", key, "--summary", summary,
                    "--poignancy", "6", "--no-dedup", "--reason", "kept for good by the consolidate step")
    window = dict(os.environ, RT_CURL_TIMEOUT=str(RECORD_CURL_TIMEOUT_S))
    code, out = _run(argv, WRITE_TIMEOUT_S, text=content, env=window)
    if code == 0:
        return None
    how = f"did not finish within {WRITE_TIMEOUT_S} s" if code is None else f"exited {code}"
    return f"tree-add-child-node.sh for {key} {how}: {' '.join(out.split())[-300:]}"


def promote(ids):
    """Keep the named kept lines for good: each becomes one node under LESSONS_NODE in the Mind's knowledge tree
    (LESSONS_NODE itself added under LESSONS_PARENT the first time), where the recall step reads it. Only a kept line
    whose record carries the body-log entry that measured it can be kept for good (KEPT_ENTRY_FIELD, g-391-98: the
    text of a line is never the proof). One JSON line and an exit code:

      0 kept for good      {"recorded": "promote", "promoted": [{"id", "node", "file"}], "diary": true}, plus
                           "refused": [{"id", "why"}] for any id that could not be
      3 nothing sent       {"recorded": false, "state": "not-sent", "refused" or "detail"}
      4 diary line missing the nodes are written, the diary line is not
      5 outcome unknown    a write did not report success: {"state": "unknown", "promoted": [...], "detail"}

    A lesson named here that is not kept for good because a read or a write failed (the read behind exit 3, the write
    behind exit 5) goes back on the consolidate step's offer, and `detail` says so (_offer_again)."""
    try:
        kept = {i: (c, line, w) for c, line, w, i, _, _ in _kept_records(measured=True) if i}
        nodes = _tree_nodes()
    except Exception as exc:
        return emit({"recorded": False, "state": "not-sent",
                     "detail": f"the kept lines or the tree could not be read: {type(exc).__name__}: {exc}"
                               f"{_offer_again(ids)}"}, rc=RC_NOT_SENT)
    promoted, refused, asked = [], [], list(dict.fromkeys(ids))
    for at, rb_id in enumerate(asked):
        found = kept.get(rb_id)
        if found is None:
            refused.append({"id": rb_id,
                            "why": "not a kept line of yours whose record carries the entry that measured it"})
            continue
        key = f"{LESSON_NODE_PREFIX}{rb_id}"
        if key not in nodes:
            created, line, world = found
            try:
                failure = None
                if LESSONS_NODE not in nodes:
                    failure = _add_node(LESSONS_PARENT, LESSONS_NODE,
                                        "Lessons this character learned from what its body measured",
                                        "One lesson per child node: a kept line that cites the body-log entry "
                                        "that measured it.\n")
                where = f" in world {world}" if world else ""
                failure = failure or _add_node(LESSONS_NODE, key, " ".join(line.split()),
                                               f"- Kept {created[:10]}{where}, reasoning bank {rb_id}.\n")
                nodes = _tree_nodes()
            except Exception as exc:
                failure = f"{type(exc).__name__}: {exc}"
            if failure:
                return emit({"recorded": False, "state": "unknown", "promoted": promoted,
                             "detail": f"{failure}{_offer_again(asked[at:])}"}, rc=RC_UNKNOWN)
        promoted.append({"id": rb_id, "node": key, "file": (nodes.get(key) or {}).get("file")})
    if not promoted:
        return emit({"recorded": False, "state": "not-sent", "refused": refused}, rc=RC_NOT_SENT)
    row = {"recorded": "promote", "promoted": promoted}
    if refused:
        row["refused"] = refused
    said = ", ".join(f"{p['id']} as {p['node']}" for p in promoted)
    landed, why = _diary({"entry_type": "decision", "content": f"{PROMOTE_DIARY_PREFIX}({said})"})
    if not landed:
        return emit({**row, "state": "diary-missing", "diary": False,
                     "detail": f"the lessons are kept, the diary line is not ({why})"}, rc=RC_DIARY_MISSING)
    return emit({**row, "diary": True})


def _first_ask(now, flights, urgent):
    """What body_manners.aspire_ask says about the aspire the first context asks for: a new one, or the newest that
    waits, once more, when the body's record counts none of the Mind's in this run (body_manners.first_aspire). None
    when an aspire waits and that record does not say so, when `urgent` goes first, and when any of it could not be
    read (said on stderr): the context then names no keys. The ask is counted, so the loop's next one keeps the
    schedule."""
    try:
        import body_manners
        first = body_manners.first_aspire(AGENT_DIR, PROJECT_ROOT, now)
        if flights and (urgent or first["taken"] is not False):
            return None
        ask = body_manners.aspire_ask(PROJECT_ROOT, flights[-1][2][0] if flights else None)
        if first["due"]:
            body_manners.stamp_first(AGENT_DIR, now)
        return ask
    except Exception as exc:
        print(f"character-loop: the first context names no keys ({type(exc).__name__}: {exc})", file=sys.stderr)
        return None


def _aspire_lines(ask):
    """How to send the aspire `ask` (_first_ask) is about: the keys to choose from when there is one to choose, then the
    command. No line when there is no ask or the body lists nothing to aim at."""
    command, keys = ask or (None, None)
    if keys is None:
        return []
    return ([f"Keys it lists now: {keys}."] if keys else []) + [f"Send it like this:  {command}"]


def _waiting_lines(flights, urgent, ask):
    """The first context's NOW lines when a restart comes inside a waiting aspire's wait (rationale: "Why a restart
    keeps the hold"): no new aspire, which would replace the one that waits and leave its goal with no proof, unless
    `urgent` is (source, goal) of an urgent survival goal due now, the one goal that goes through. With `ask`
    (_first_ask) the body never took the one that waits, so that same one is sent once more."""
    lines = ["NOW: an aspire you sent before this restart still waits for your body's proof:"]
    for source, goal, send in flights:
        lines.append(f"- {goal.get('id')} (source {source}): \"{send[0][:TITLE_MAX_CHARS]}\", sent {_iso(send[1])}, "
                     f"waits until {_iso(_proof_window_end(send))}")
    lines.append("A new aspire would replace it, and its goal could never close with proof. Answer anything urgent "
                 "first. If your body log already shows its goal entry, record it done --body-entry <logId>:<seq>.")
    if urgent:
        lines.append(f"{urgent[1].get('id')} (source {urgent[0]}) is an urgent survival goal and goes through: send "
                     f"exactly one aspire for it, as YOUR BODY says, then record it:  bash core/scripts/"
                     f"character-record.sh --source {urgent[0]} {urgent[1].get('id')} sent \"<the goal phrase>\"")
    elif ask:
        lines.append(f"Else send the one for {flights[-1][1].get('id')} once more: your body counts no aspire from you "
                     "yet. It is not a new one, so record nothing.")
        lines += _aspire_lines(ask)
    else:
        lines.append("Do NOT aspire now: the loop holds your other goals until the wait ends.")
    return lines


def first_context():
    now = _now()
    flights, urgent = [], None
    try:
        storage = _storage_problem()  # the picker refuses a non-local backend, so this list says so too
        if storage:
            goals = [f"({storage})"]
        else:
            pairs = load_goals()
            goals = _goal_lines(pairs, now)
            flights = sends_in_flight(pairs, now)
            urgent = pick(pairs, now)[0] if flights else None  # under a hold only an urgent survival goal is due
    except Exception as exc:
        goals = [f"(your goals could not be read: {type(exc).__name__}: {exc})"]
    ask = _first_ask(now, flights, urgent)
    profile, problem = _profile()
    lines = [
        ("FIRST CONTEXT (game-character loop, iteration 1). Read it; an aspire still waits for its proof (NOW, "
         "below), then run the loop." if flights else
         "FIRST CONTEXT (game-character loop, iteration 1). Read it, send ONE aspire and record it before any "
         "listed goal's skill, then run the loop."),
        "",
        "WHO YOU ARE:",
        _self_excerpt(),
        "",
        "YOUR GOALS (due first at the top):",
        *goals,
        "",
        *(_kept_lines() if _recall_pushed()[0] else []),
        "YOUR BODY: " + _body_line(profile),
        "URGENT (answer before any goal): " + _urgent_line(profile),
        *_recall_line(profile),
        "THE MENU: a perception listing your reusable plans ranks what to do first.",
    ]
    if problem:
        lines.append(f"(profile: {problem})")
    lines += [""] + (_waiting_lines(flights, urgent, ask) if flights else [
        "NOW: choose what your character does first. With the Bash tool, send exactly one aspire, as YOUR BODY says.",
        "The aspire's target is a key from your body's own units list, never a queue name (world or agent).",
        *_aspire_lines(ask),
        "Then record the goal it served, with the goal phrase your aspire sent:  "
        "bash core/scripts/character-record.sh --source <its source> <goal-id> sent \"<the goal phrase>\"  "
        "(--source is that goal's queue and belongs to this call, not the aspire)",
    ]) + ["Then run the loop, with a 600000 ms Bash timeout:  bash core/scripts/character-next.sh"]
    _tick()  # the first context is a delivery row: it takes a turn
    print(_printable("\n".join(lines)))
    return 0


# --- the body's proof ----------------------------------------------------------------------

class _NoProof(Exception):
    """The body log does not back a done: the message says why, and nothing is written."""


class _OtherWords(_NoProof):
    """It backs one, but of an aspire sent in other words than the goal's."""


def _reaction_ref(ref):
    """The envelope id a --reaction value cites, as a token of the shape the vessel prints on a frame's second
    line. Raises _NoProof for anything else, so a reaction is cited by an id and never by its words: what the
    id names stays out of the record entirely (.claude/rules/perception-reaction.md rule 5)."""
    value = str(ref).strip()
    if not value or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9._:+-]+", value):
        raise _NoProof(f"--reaction {ref!r} is not an envelope id: a token of letters, digits, '.', '_', ':' , '+' "
                       f"or '-', 1 to 128 long, the id the vessel prints on the frame's second line")
    return value


def _quoted(line):
    """True when the line carries a quotation mark, so it repeats someone's words instead of saying them in
    the Mind's own: the reaction rule's third condition, the one part of it a line can be checked against.
    The double, curly-double and guillemet marks always mark a quotation. An apostrophe counts only when it
    delimits a quoted span — an opening one at a line start or after a non-word character, and a closing one
    at a line end or before a non-word character, a later closing after an earlier opening. An apostrophe
    inside a word (didn't, it's, member's, river's) delimits no span, so a contraction or a possessive is
    kept with a reaction cited (g-391-263 F2). The curly single mark opens a span too (g-391-267 F1): the
    parent refused a paired U+2018 ... U+2019 span, so it is an opener here; only a lone U+2019 (a contraction
    or a possessive) is kept."""
    for mark in ("\"", "\u201c", "\u201d", "\u00bb", "\u00ab"):
        if mark in line:
            return True
    size = len(line)
    opened = -1
    for i, ch in enumerate(line):
        if ch not in ("'", "\u2019", "\u2018"):
            continue
        before = line[i - 1] if i else ""
        after = line[i + 1] if i + 1 < size else ""
        opens = not before or not before.isalnum()
        closes = not after or not after.isalnum()
        if opened >= 0 and closes:
            return True
        if opens and not closes:
            opened = i
    return False


def _player_speech(line):
    """True when the line reports what a named person said or told the Mind ( F1): a
    capitalised word that is not a stand-in or the loop's own tool/document name, followed by a
    reporting verb. That names a player and repeats the member's words, so it is not the Mind's
    own. Narrowed in g-391-267 F2: a capitalised stand-in (nobody, everybody) or the loop's own
    tool or document name (pytest, journal, docs, git) before a reporting verb is not a name, so
    those ordinary lessons are kept; what it cannot see is stated in learn()'s docstring."""
    for match in _PLAYER_SPEECH_RE.finditer(line):
        if match.group(1).lower() not in _PLAYER_WORDS:
            return True
    return False


def _whispered(line):
    """True when the line names the whisper it came from ( F1): a whisper is private
    (perception-reaction rule 7), so a kept line that says it came from one repeats the member's
    words instead of saying the lesson. An unmarked whisper's text carries no marker and stays
    with the rule."""
    return bool(_WHISPER_RE.search(line))


def _entry_ref(ref):
    """(logId, seq) of a --body-entry value `<logId>:<seq>`. A log id may hold a colon itself, so the seq is what
    follows the last one. Raises _NoProof for a value that is not a log id and a whole seq of 1 or more."""
    log_id, colon, seq = str(ref).rpartition(":")
    if not colon or not LOG_ID_RE.match(log_id) or not re.fullmatch(r"[0-9]{1,18}", seq) or int(seq) < 1:
        raise _NoProof(f"--body-entry {ref!r} is not <logId>:<seq>, the log id and the seq of one body-log entry "
                       f"(the logId is on the log's cursor line, the seq on the entry)")
    return log_id, int(seq)


def _read_entry(log_id, seq):
    """Entry `seq` of the body log `log_id`, as the body verb prints it from the workspace root:
    `bash ../bin/body.sh log --since <seq - 1> --log-id <logId> --max 1`. Read whole and checked as body-log/v0
    (its header, its count of entries, its cursor line), or _NoProof says why it is not that entry. The verb's
    output and its error lines arrive together (_run), so the answer is found by its header line."""
    if not (Path(PROJECT_ROOT) / BODY_VERB).is_file():
        raise _NoProof(f"there is no body verb at {BODY_VERB} from the workspace root: this Mind is not on a "
                       f"vessel, so no body log can be read")
    try:
        code, out = _run(bash_cmd(BODY_VERB, "log", "--since", seq - 1, "--log-id", log_id, "--max", 1),
                         BODY_LOG_TIMEOUT_S, cwd=str(PROJECT_ROOT))
    except (OSError, ValueError) as exc:  # the verb did not start, or (win32) bash_cmd refused the log id
        raise _NoProof(f"the body verb could not be run: {type(exc).__name__}: {exc}") from None
    if code is None:
        raise _NoProof(f"the body verb gave no answer within {BODY_LOG_TIMEOUT_S} s")
    if code != 0:
        raise _NoProof(f"the body verb exited {code}: {' '.join(out.split())[-300:]}")
    lines = [ln.rstrip("\r") for ln in out.split("\n")]
    start = next((i for i, ln in enumerate(lines) if BODY_LOG_HEADER_RE.match(ln)), None)
    if start is None:
        raise _NoProof("the body verb's answer does not open with the body-log/v0 header")
    count = int(BODY_LOG_HEADER_RE.match(lines[start]).group(1))
    last = BODY_LOG_LAST_RE.match(lines[start + 1 + count]) if start + 1 + count < len(lines) else None
    if not last:
        raise _NoProof(f"the body verb's answer counts {count} entries and does not end with its cursor line")
    if last.group(2) != log_id or last.group(5) != "false":
        raise _NoProof(f"the body's log is no longer {log_id} (it answered as log {last.group(2)}, a new body "
                       f"since), so that entry cannot be read")
    if count == 0:
        raise _NoProof(f"the body log {log_id} holds no entry at or after seq {seq}")
    try:
        entry = json.loads(lines[start + 1])
    except ValueError:
        raise _NoProof("the body verb printed an entry that is not JSON") from None
    found = entry.get("seq") if isinstance(entry, dict) else None
    if found != seq:
        raise _NoProof(f"seq {seq} is no longer in the body log {log_id}, which keeps only its newest entries "
                       f"(the first it holds after seq {seq - 1} is {found})")
    return entry


def _phrase_key(text):
    """A phrase as it is compared ( M3): NFKC, case-folded, punctuation as spaces, spaces collapsed.
    The proof is the body's act for that aspire, not a string match, so a capital, a full stop or a typographic
    apostrophe the Mind typed into the title does not turn a true proof into "no proof"."""
    return " ".join(re.sub(r"[^\w\s]", " ", unicodedata.normalize("NFKC", str(text)).casefold()).split())


def _title_matches(entry, phrase):
    """True when the entry's title is the phrase sent (compared through _phrase_key,  M3), or, for a
    title the vessel cut to fit (it ends in an ellipsis and the entry says truncated), a start of it
    TITLE_PREFIX_MIN_CHARS or more long."""
    raw = str(entry.get("title") or "").rstrip()
    cut = raw.endswith(TITLE_ELLIPSIS)
    title, phrase = _phrase_key(raw.rstrip(TITLE_ELLIPSIS)), _phrase_key(phrase)
    if title and title == phrase:
        return True
    if entry.get("truncated") is not True or not cut:
        return False
    stem = title
    return len(stem) >= TITLE_PREFIX_MIN_CHARS and phrase.startswith(stem)


def _check_entry(entry, send, log_id, seq):
    """Raise _NoProof unless `entry` is the body's report that the aspire `send` was achieved: a goal entry,
    outcome done, origin mind (every Mind aspire, and nothing else), titled with the phrase sent, written no
    earlier than PROOF_SKEW_S before the send. Returns the entry's time as written."""
    phrase, sent_at = send
    where = f"entry {log_id}:{seq}"
    if entry.get("kind") != "goal":
        raise _NoProof(f"{where} is a {entry.get('kind')!r} entry, not a goal entry")
    if entry.get("outcome") != "done":
        raise _NoProof(f"{where} reads outcome {entry.get('outcome')!r}, not done: if the body failed or is stuck "
                       f"on this goal, record failed")
    if entry.get("origin") != "mind":
        raise _NoProof(f"{where} has origin {entry.get('origin')!r}, not mind: it is not a goal the Mind aspired to")
    if not _title_matches(entry, phrase):
        raise _OtherWords(f"{where} is titled {entry.get('title')!r}, not the aspire sent for this goal ({phrase!r})")
    written = _when(entry.get("t"))
    if written is None:
        raise _NoProof(f"{where} has no time that reads as one ({entry.get('t')!r})")
    if written < sent_at - timedelta(seconds=PROOF_SKEW_S):
        raise _NoProof(f"{where} was written at {entry.get('t')}, before the aspire was sent at {_iso(sent_at)}: "
                       f"it is an earlier aspire's")
    return str(entry.get("t"))


def entry_of_send(entries, send):
    """The entry that says how the aspire `send` (phrase, sent_at) went, among the Mind's own goal entries, newest first: titled
    and timed as _check_entry asks of a proof. A done one before any other, because the body may try a failed act again; else
    the newest. None when none does."""
    phrase, sent_at = send
    about = [e for e in entries if _title_matches(e, phrase) and _when(e.get("t")) is not None
             and _when(e.get("t")) >= sent_at - timedelta(seconds=PROOF_SKEW_S)]
    return next((e for e in about if e.get("outcome") == "done"), about[0] if about else None)


def _entry_to_learn_from(send):
    """<logId>:<seq> of the entry that says how a failed act went. None when no aspire was sent, or no entry of it can be read."""
    try:
        import body_manners
        log_id, entries = (body_manners.own_goal_entries(PROJECT_ROOT, _own_look()) if send else None) or (None, [])
        entry = entry_of_send(entries, send) if entries else None
    except Exception:  # noqa: BLE001 - the record has landed, and its answer then names no entry
        return None
    return f"{log_id}:{entry.get('seq')}" if entry else None


def _proof_note(goal, send, log_id, seq, written):
    """The outcome_note a proven done writes: ONE evidence row when the goal declares exactly one verification
    outcome (the vessel's seeded goals declare their title), which the closure-evidence check grades as MET; else
    the same fact on one line with no row, because one body-log entry proves one act and never several outcomes,
    and a row per outcome would claim the others met. The closure-would-block check (structural, no I/O) is run on
    the row: it must pass, or the record refuses rather than write a row the counter would grade defective."""
    phrase, sent_at = send
    fact = (f"{log_id}:{seq} reads outcome done, origin mind, for the aspire \"{phrase.replace(chr(34), chr(39))}\" "
            f"sent {_iso(sent_at)}Z; the body logged it done at {written}. "
            f"Source: `bash {BODY_VERB} log --since {seq - 1} --log-id {log_id} --max 1`.")
    row = PROOF_ROW_PREFIX + fact
    verdict = _would_block(dict(goal, outcome_note=row), closure_path="complete_by", closer_role=CLOSER_ROLE)
    if verdict["n_outcomes"] != 1:
        return PROOF_LINE_PREFIX + fact
    if verdict["would_block"]:
        raise _NoProof(f"the evidence row built for this goal would not pass the closure-evidence check "
                       f"({verdict['decision_path']}, {verdict['n_problems']} problem(s)), so it was not written")
    return row


def _note_is_ours(goal):
    """True when the goal's outcome_note is empty or one this loop wrote (OWN_NOTE_PREFIXES): only such a note is
    replaced. A note another writer left is never touched."""
    note = goal.get("outcome_note")
    return not isinstance(note, str) or not note.strip() or note.startswith(OWN_NOTE_PREFIXES)


# --- the record ----------------------------------------------------------------------------

def _why_not_taken(goal_id, source):
    """Why no goal of this id is recorded, and the goals that would be (): recorded_goals leaves the framework's
    upkeep goals out, so "not a goal of an active aspiration" was untrue of one that stands in the queue."""
    where = f"the {source} queue" if source else "the world or agent queue"
    said = f"{goal_id} is not a goal of an active aspiration in {where}"
    try:
        import body_manners
        seeds, upkeep = _framework_seeds(), {(s, g.get("id")) for s, g in upkeep_goals()}
        for queue, base in (("world", WORLD_DIR), ("agent", AGENT_DIR)):
            for asp in _read_queue(Path(base) / "aspirations.jsonl"):
                if (isinstance(asp, dict) and _seed_key(asp) in seeds
                        and any(isinstance(g, dict) and g.get("id") == goal_id for g in asp.get("goals") or [])):
                    if source not in (None, queue):
                        said += f"; the {queue} queue has one with that id"
                        continue
                    said = f"{goal_id} is one of the framework's upkeep goals, which " + (
                        "the loop closes itself: this record takes only an aspire sent for one" if (queue, goal_id) in upkeep
                        else "this recorder leaves out")
        known = {(s, g.get("id")) for s, g in recorded_goals()}
        takes = [(s, g) for s, g in body_manners.recordable_goals(AGENT_DIR, WORLD_DIR, PROJECT_ROOT) if (s, g.get("id")) in known]
        if takes:
            said += f". It takes: {body_manners.named_goals(takes)}"
    except Exception:  # noqa: BLE001 - the refusal itself never fails on naming the others
        pass
    return said


def _not_sent(goal_id, detail):
    """The record sent nothing, so the goal is not written (RC_NOT_SENT)."""
    return emit({"recorded": False, "state": "not-sent", "goal_id": goal_id, "detail": detail}, rc=RC_NOT_SENT)


def _no_proof(goal_id, source, detail, way=""):
    """A done the body log does not back: nothing was sent (RC_NO_PROOF). `way`: what _proves_kept says, last, because it ends in
    a command."""
    return emit({"recorded": False, "state": "no-proof", "goal_id": goal_id, "source": source,
                 "detail": f"{detail}. Nothing was written.{way}"}, rc=RC_NO_PROOF)


def _reflect_ask(outcome, proof):
    """What a record asks the Mind to do with a measured outcome of its own act (): compare it with what it
    expected and keep what that taught. None for a sent, or a done no body entry backs: nothing was measured."""
    if outcome not in ("done", "failed") or (outcome == "done" and not proof):
        return None
    import body_manners
    command = (f"in {body_manners.line_room(proof)}, {body_manners.SAVE_ALONE}: bash core/scripts/character-record.sh --learn "
               f"--body-entry {proof or '<logId>:<seq>'} \"<one line>\"")
    if outcome == "done":
        return ("Your body measured this. If it differs from what you expected, or taught you something you would "
                f"want next time, keep it, {command}")
    return f"It did not work. If your body log shows why, keep what you learned, {command}"


def _kept_send(source, goal_id, send, now):
    """(phrase, sent_at) of the aspire the body keeps, as its own files have it, when a `sent` of this goal can be of that one: the
    world took it in this run, its wait is open, no other goal records it, and this goal has not answered it. Else None."""
    try:
        import body_manners
        kept = body_manners.taken_send(AGENT_DIR, PROJECT_ROOT, now)
        by = {(s, g.get("id")) for s, g, _ in body_manners.aspire_records(kept, AGENT_DIR, WORLD_DIR)} if kept else set()
    except Exception as exc:  # noqa: BLE001 - the record does not wait on it
        print(f"character-loop: the aspire the body keeps was not read: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    return None if by - {(source, goal_id)} or by and send is None else kept


def _sent_in_its_words(source, goal_id, kept):
    """The record of the aspire the body keeps, in the words its entry carries."""
    import body_manners
    return f"bash core/scripts/character-record.sh --source {source} {goal_id} sent {body_manners._shell_word(kept[0])}"


# Words of an aspire that say nothing of what it is about: "Go to the lamp" is not about a goal "Go to the well".
_GOING = frozenset("go walk run head move come get take look see find visit check".split())


def _of_another_goal(source, goal_id, kept, then):
    """The sentence that asks for the record of the kept aspire when its words are not of this goal alone: they share more telling
    words with another open goal's title, or no more with one than with the next. It names the goals to choose from and never
    prints the command of one the Mind did not name: words alone can mislead. "" when they are of this goal, or no other is open.
    `then` says why, or what comes after the record."""
    import body_manners
    words, titles = _recall_tokens(kept[0]) - _GOING, {(source, goal_id): ""}
    titles.update({(s, g.get("id")): str(g.get("title") or "")
                   for s, g in body_manners.recordable_goals(AGENT_DIR, WORLD_DIR, PROJECT_ROOT)})
    shared = {key: len(words & _recall_tokens(title)) for key, title in titles.items()}
    best = [key for key, n in shared.items() if n == max(shared.values())]
    if best == [(source, goal_id)]:
        return ""

    def named(keys):
        return body_manners.named_goals([(s, {"id": gid, "title": titles[s, gid] or "the goal you named"}) for s, gid in keys])
    said = (f"Its words fit another goal better, {named(best)}, than the one you named, {named([(source, goal_id)])}." if len(best) == 1
            else f"It can be of any of these goals: {named(best)}.")
    return (f"{said} Put in the id and the source of the one you sent it for, {then}: "
            f"bash core/scripts/character-record.sh {body_manners.RECORD_GAPS} sent {body_manners._shell_word(kept[0])}")


def _proves_kept(source, goal_id, send, now, body_entry):
    """The end of a refused proof when the cited entry does prove an aspire, the one the body keeps, and no other goal records it: the
    Mind recorded that one in other words, or not at all, and here it holds the entry. "" else."""
    kept = _kept_send(source, goal_id, send, now)
    try:
        if kept is None or not _check_entry(_read_entry(*_entry_ref(body_entry)), kept, *_entry_ref(body_entry)):
            return ""
    except _NoProof:
        return ""
    said = f" The entry proves \"{kept[0]}\", an aspire that your body took at {_iso(kept[1])} and no goal records."
    # The small loop's text stays as it is.
    other = "" if _runs_this_loop() else _of_another_goal(source, goal_id, kept, "then cite the entry for that goal")
    if other:
        return f"{said} {other}"
    return (f"{said} If that is what you sent for this goal, record it in those words, then cite the entry again: "
            f"{_sent_in_its_words(source, goal_id, kept)}")


def _not_kept(goal_id, source, note, now, kept):
    """What the record of a send says when the body does not keep that aspire, so that no entry will prove it: the Mind recorded
    it in other words than it sent (`kept` is then the aspire it can be of, from _kept_send), or the body's tool refused the
    call, at a mistyped key say, and kept nothing. This script cannot tell which, so it names both. None when the body keeps one
    in these words whose wait is open (one the world did not take, the body sends again by itself), and for a body whose tool
    keeps none."""
    import body_manners
    if not body_manners._keeps_aspires(PROJECT_ROOT):
        return None
    path = Path(PROJECT_ROOT) / body_manners.ASPIRE_KEPT
    try:
        phrase = " ".join(json.loads(path.read_text(encoding="utf-8"))["goal"].split())
        at = datetime.fromtimestamp(int(path.stat().st_mtime))
    except FileNotFoundError:
        said = "it keeps none."
    else:
        if _phrase_key(phrase) == _phrase_key(note) and now < _proof_window_end((phrase, at)):
            return None
        said = f"the last one it keeps is \"{phrase}\", sent at {_iso(at)}."
    text = (f"Your body does not keep this aspire: {said} If your call for it ended in ERROR, nothing went out and no proof will come: "
            "correct it as that ERROR says and send it once more. That is not a second aspire.")
    other = _of_another_goal(source, goal_id, kept, "or its proof will not be found") if kept else ""
    return f"{text} About \"{kept[0]}\": {other}" if other else text if kept is None else (
        f"{text} If \"{kept[0]}\" is what you sent for this goal, record it in those words, or its proof will not be found: "
        + _sent_in_its_words(source, goal_id, kept))


def _sent_ask(goal_id, source, note, now, kept):
    """What the record of a send asks the Mind to read in the world's answer to it, which this script does not see ():
    the world takes an aspire at a target the body cannot find, says so there, and no proof of it ever comes. What _not_kept says
    goes before that. None on the small loop, whose Mind is told to do what a record's `reflect` asks and is offered its other
    goals meanwhile, and for a Mind that speaks for a whole environment: its aspire goes through another door, which gives no such
    answer."""
    import body_manners
    if _runs_this_loop() or not body_manners.rests(PROJECT_ROOT):
        return None
    try:
        doubt = _not_kept(goal_id, source, note, now, kept)
    except Exception:  # noqa: BLE001 - what the body keeps cannot be read, so nothing is said of it
        doubt = None
    if doubt:
        return doubt
    return ("If the answer to this aspire said \"placeable\": false, no proof will come: your body cannot find its target. Then run "
            f"bash core/scripts/character-record.sh --source {source} {goal_id} failed \"<why>\" and aspire at another key, one you "
            "have perceived.")


def record(goal_id, outcome, note, source=None, body_entry=None):
    """sent: the aspire the Mind just sent for the goal, `note` being its phrase, as the goal's body_aspire
    {phrase, sent_at}; the picker then holds the goal PENDING_PROOF_MINUTES while the body's proof is awaited. sent_at is
    the moment the body had that aspire, where its own files show it (_kept_send), else this one.
    done: aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts, a one-shot goal
    closes), sent with X-Mind-Body-Role character so the close counter can count it. With `body_entry`
    (<logId>:<seq>), the body log's entry for the unproven send is read and checked (_read_entry, _check_entry)
    and the evidence written as the goal's outcome_note first (_proof_note). Without it, a done is refused while
    an unproven send's wait is open. Once that wait is over, it records a lapse and closes nothing: a one-shot
    goal is set expired; a recurring goal's body_aspire gets lapsed_at and its deferred_until moves one interval
    out, so this cycle is skipped and lastAchievedAt and its counts stay as they were. The row says "lapsed".
    A done on a goal with no send waiting closes with no proof; a proof note this loop left from an earlier
    cycle is first replaced by a no-proof line, so the counter never grades a stale proof.
    failed: deferred_until FAILED_RETRY_MINUTES out.
    A goal the loop closes itself (upkeep_goals) stays as it is whatever is recorded: what became of its aspire is written on
    the send, as `outcome` ("done <logId>:<seq>" or "failed <time>") or lapsed_at. So does a goal that was closed since its
    send (_overtaken_send) when a done cites the entry. A sent for an upkeep goal is taken only for an aspire that the body's
    own mark shows the world took and that no other goal records (body_manners.py), and is written with the words and the time
    of that mark. The same aspire or the same entry recorded again writes nothing.
    Then one execution-diary line. One JSON line says what
    happened, and the exit code is the same fact:

      0 recorded           {"recorded": "sent"|"done"|"failed"|"lapsed", "goal_id", "source", "wrote",
                           "diary": true}, and "proof": "<logId>:<seq>" on a proven done
      3 nothing sent       {"recorded": false, "state": "not-sent", "goal_id", "detail"}: the queues
                           could not be read, the goal is in no queue or in both, a sent names no phrase, a plain
                           done names a one-shot goal no longer open (one a lapse expired), or the write could not start
      4 diary line missing {"recorded": <outcome>, "state": "diary-missing", ..., "diary": false, "detail"}:
                           the goal write landed (a retry would close a recurring cycle twice)
      5 outcome unknown    {"recorded": false, "state": "unknown", "goal_id", "source", "detail"}: a write
                           timed out or exited non-zero. That does not prove nothing was written: rt_call
                           reports a reply it never got as exit 1, and the daemon can fail a write that landed.
      6 no proof           {"recorded": false, "state": "no-proof", "goal_id", "source", "detail"}: a done the
                           body log does not back (the entry is not the body's done for the aspire sent, or
                           cannot be read, or no entry is cited while the wait is open). Nothing was sent.

    Whatever the code, a caller never repeats the act and never runs the record again: a write that may
    have landed is checked by reading the store, which the next call of the loop does. A no-proof done may be
    recorded again once its cause is gone: the entry is in the log, or the wait has ended (then it lapses).
    `source` (world or agent, the queue character-next.sh named) picks the queue. Without it the id
    must name a goal in one queue only: the record never guesses between two goals."""
    if outcome == "sent":
        # Before any refusal: the body took the aspire whether or not this record stands (), and its mark is still
        # the one the Mind's own send wrote ().
        try:
            import body_manners
            body_manners.remember_taken(AGENT_DIR, PROJECT_ROOT, _now())
        except Exception as exc:  # noqa: BLE001 - the record does not wait on it
            print(f"character-loop: the body's mark was not read: {type(exc).__name__}: {exc}", file=sys.stderr)
    try:
        matches = [(s, g) for s, g in recorded_goals() if g.get("id") == goal_id and source in (None, s)]
        upkeep = [] if matches else [(s, g) for s, g in upkeep_goals() if g.get("id") == goal_id and source in (None, s)]
        matches = matches or upkeep
    except Exception as exc:
        return _not_sent(goal_id, f"the queues could not be read: {type(exc).__name__}: {exc}")
    if not matches:
        return _not_sent(goal_id, _why_not_taken(goal_id, source))
    if len({s for s, _ in matches}) > 1:
        return _not_sent(goal_id, f"{goal_id} is a goal in both the world and the agent queue: run it again with "
                                  f"--source world or --source agent (character-next.sh named the source)")
    source, goal = matches[0]
    if upkeep:  # its state and its note are the loop's doing and say nothing of the aspire
        goal = dict(goal, status=OPEN_STATUSES[0], lastAchievedAt=None, outcome_note=None)
    status = str(goal.get("status") or "").lower()
    if outcome == "done" and body_entry is None and not goal.get("recurring") and status not in OPEN_STATUSES:
        # complete-by would mark it completed whatever closed it, so a lapse's expired would not hold (a done that cites
        # its entry is taken below, and leaves the goal as it is)
        return _not_sent(goal_id, f"{goal_id} is {status or 'without a status'}, a one-shot goal no longer open: "
                                  f"a done would mark it completed, so nothing was sent")
    if outcome == "sent" and not note:
        return _not_sent(goal_id, "a sent record names the aspire it sent: character-record.sh --source <source> "
                                  f"{goal_id} sent \"<the goal phrase of your aspire>\"")
    now = _now()
    send = _unproven_send(goal)
    proof, evidence = None, None
    lapsed_send = False  # a send this record reads back after a lapse ( M2); False unless set below
    stays = None  # why this record leaves the goal as it is and writes what became of the aspire on its send alone
    if body_entry is not None and isinstance(goal.get("body_aspire"), dict) and goal["body_aspire"].get("outcome") == f"done {body_entry}":
        return emit({"recorded": "done", "goal_id": goal_id, "source": source, "proof": body_entry,
                     "wrote": "nothing: this entry is on record already"})
    aspire, words, kept = (note, now), "", None  # what a sent writes: the Mind's words and this moment
    if upkeep:
        stays = "the loop closes this goal itself"
        if outcome == "sent":  # the words and the time are the body's own, so the record is of the aspire the world took
            taken = body_manners.taken_send(AGENT_DIR, PROJECT_ROOT, now)
            if taken and _phrase_key(note) != _phrase_key(taken[0]):
                words = f" as \"{taken[0]}\", the words of your body's mark"
            if taken and isinstance(goal.get("body_aspire"), dict) and _when(goal["body_aspire"].get("sent_at")) == taken[1]:
                if words:  # a later aspire that was refused leaves the mark of the one before it
                    return _not_sent(goal_id, f"{goal_id} records the one aspire that your body's own mark shows already, \"{taken[0]}\". "
                                              f"It shows no other one, so none was taken as \"{note}\"")
                return emit({"recorded": "sent", "goal_id": goal_id, "source": source,
                             "wrote": "nothing: this aspire is on record already"})
            other = [g.get("id") for s, g, _ in body_manners.aspire_records(taken, AGENT_DIR, WORLD_DIR)
                     if (s, g.get("id")) != (source, goal_id)] if taken else []
            if taken is None or other:
                return _not_sent(goal_id, f"{goal_id} is one of the framework's upkeep goals, and a sent for one is taken only for an "
                                          "aspire that your body's own mark shows and no other goal records. It shows "
                                          + (f"\"{taken[0]}\", which {other[0]} records" if taken else "none that waits"))
            aspire = taken
        elif send is None and (_lapsed_send(goal) is None or outcome == "done" and body_entry is None):
            return _not_sent(goal_id, _why_not_taken(goal_id, source))
    elif outcome == "sent":
        kept = _kept_send(source, goal_id, send, now)
        if kept and _phrase_key(note) == _phrase_key(kept[0]):
            aspire = kept  # from the moment the body had it: its entry can be older than this record, and proves it all the same
    if outcome == "done" and body_entry is not None:
        lapsed_send = send is None and _lapsed_send(goal) is not None
        send = send or _lapsed_send(goal)
        if send is None:
            send, stays = _overtaken_send(goal), "the goal was closed before this record and stays as it is"
        if send is None:
            way = _proves_kept(source, goal_id, None, now, body_entry)
            return _no_proof(goal_id, source, f"no aspire sent for {goal_id} waits for proof, so no body-log entry "
                                              f"can be linked to it" + ("" if way else
                                              f". Do not record sent now for an act your body has "
                                              f"already finished (an entry older than the send is refused): record "
                                              f"done with no --body-entry, which closes on your word"), way)
        try:
            log_id, seq = _entry_ref(body_entry)
            written = _check_entry(_read_entry(log_id, seq), send, log_id, seq)
            evidence = None if stays else _proof_note(goal, send, log_id, seq, written)
        except _NoProof as exc:
            return _no_proof(goal_id, source, str(exc),
                             _proves_kept(source, goal_id, send, now, body_entry) if isinstance(exc, _OtherWords) else "")
        proof = f"{log_id}:{seq}"
    elif outcome == "done":
        if send is not None and now < _proof_window_end(send):
            return _no_proof(goal_id, source, (
                f"the aspire \"{send[0]}\" sent for {goal_id} at {_iso(send[1])} waits for the body's proof until "
                f"{_iso(_proof_window_end(send))}: record done --body-entry <logId>:<seq> once your body log shows "
                f"its goal entry with outcome done, or failed \"<why>\" if it shows failed or stuck"))
        note_now = goal.get("outcome_note")
        if send is None and isinstance(note_now, str) and note_now.strip() and _note_is_ours(goal):
            evidence = (f"{NO_PROOF_PREFIX}character-record.sh recorded done at {_iso(now)}Z on the Mind's word, "
                        f"citing no body-log entry.")
    # A done that cites no entry once its send's wait is over closes nothing: the goal is not done (rationale:
    # "Why a lapse is not a close").
    lapsed = outcome == "done" and proof is None and send is not None
    kind = "lapse" if lapsed else outcome  # names the write in what the record tells
    writes = []  # (argv, env, what it wrote), sent in order; each must succeed before the next is sent
    window = dict(os.environ, RT_CURL_TIMEOUT=str(RECORD_CURL_TIMEOUT_S))
    try:
        if outcome == "sent":
            value = json.dumps({"phrase": aspire[0], "sent_at": _iso(aspire[1])}, ensure_ascii=False)
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, goal_id,
                                    "body_aspire", value), window, f"body_aspire sent_at {_iso(aspire[1])}{words}"))
        elif stays:
            key, value = ("lapsed_at", _iso(now)) if lapsed else ("outcome", f"done {proof}" if proof else f"failed {_iso(now)}")
            marked = json.dumps(dict(goal["body_aspire"], **{key: value}), ensure_ascii=False)
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, goal_id,
                                    "body_aspire", marked), window, f"body_aspire {key} {value}; {stays}"))
        elif lapsed and goal.get("recurring"):
            # The send is marked first, so a cut-short record leaves no send that a later plain done would lapse
            # again. An interval too large for a date defers the goal past every date: no date holds its next cycle.
            marked = json.dumps(dict(goal["body_aspire"], lapsed_at=_iso(now)), ensure_ascii=False)
            until = _iso(_add_hours(now, _interval_hours(goal)) or datetime.max.replace(microsecond=0))
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, goal_id,
                                    "body_aspire", marked), window, f"body_aspire lapsed_at {_iso(now)}"))
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source,
                                    goal_id, "deferred_until", until), window, f"deferred_until {until}"))
        elif lapsed:
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source,
                                    goal_id, "status", "expired"), window, "status expired"))
        elif outcome == "done":
            told = []  # what the complete-by label adds: a note left as another writer wrote it
            if lapsed_send:
                #  M2: a plain done lapsed a recurring goal's send (deferred_until one interval out);
                # the body entry now proves the act, so clear the deferral the lapse wrote before closing.
                writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, goal_id,
                                        "deferred_until", "null"), window, "deferred_until cleared"))
            if evidence is not None and _note_is_ours(goal):
                what = f"outcome_note (proof {proof})" if proof else "outcome_note (no proof)"
                writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, goal_id,
                                        "outcome_note", evidence), window, what))
            elif evidence is not None:
                told.append("outcome_note left as another writer wrote it")
            head = (SCRIPTS / "aspirations-complete-by.sh", goal_id, AGENT_NAME, "--source", source)
            closer = dict(window, BODY_ROLE=CLOSER_ROLE)
            try:
                cmd, what = bash_cmd(*head, *(("--key-finding", note) if note else ())), "complete-by"
            except ValueError:  # win32 only: bash_cmd refuses a note Windows would corrupt in transit
                cmd, what = bash_cmd(*head), "complete-by, the note in the diary line only"
            writes.append((cmd, closer, ", ".join([what, *told])))
        else:
            until = _iso(now + timedelta(minutes=FAILED_RETRY_MINUTES))
            writes.append((bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source,
                                    goal_id, "deferred_until", until), window, f"deferred_until {until}"))
    except ValueError as exc:  # win32 only: bash_cmd refuses an argument Windows would corrupt
        return _not_sent(goal_id, f"the {kind} write for {goal_id} was not sent: {exc}")
    landed = []
    for argv, env, what in writes:
        try:
            code, text = _run(argv, WRITE_TIMEOUT_S, env=env)
        except OSError as exc:  # the script did not start
            if not landed:
                return _not_sent(goal_id, f"the {kind} write for {goal_id} could not be started: "
                                          f"{type(exc).__name__}: {exc}")
            code, text = 127, f"{type(exc).__name__}: {exc}"
        if code != 0:
            how = f"did not finish within {WRITE_TIMEOUT_S} s" if code is None else f"exited {code}"
            before = f" ({', '.join(landed)} landed before it)" if landed else ""
            return emit({"recorded": False, "state": "unknown", "goal_id": goal_id, "source": source,
                         "detail": f"the {kind} write for {goal_id} {how}, so the goal may or may not be "
                                   f"written{before}: {' '.join(text.split())[-600:]}"}, rc=RC_UNKNOWN)
        landed.append(what)
    wrote = ", ".join(landed)
    said = f"lapsed, no proof for the aspire sent {_iso(send[1])}" if lapsed else outcome
    entry = {"entry_type": "decision", "goal_id": goal_id,
             "content": f"character-record: {said} ({wrote}): {note}".rstrip(": ")}
    landed_diary, why = _diary(entry)
    row = {"recorded": "lapsed" if lapsed else outcome, "goal_id": goal_id, "source": source, "wrote": wrote}
    if proof:
        row["proof"] = proof
    reflect = (_sent_ask(goal_id, source, aspire[0], now, kept) if outcome == "sent" else
               _reflect_ask(outcome, _entry_to_learn_from(send) if outcome == "failed" else proof))
    if reflect:
        row["reflect"] = reflect
    if not landed_diary:
        return emit({**row, "state": "diary-missing", "diary": False,
                     "detail": f"the goal write landed, the diary line did not ({why})"}, rc=RC_DIARY_MISSING)
    return emit({**row, "diary": True})


# --- the line to keep: keeping it -------------------------------------------------------------

def _journal_session(state):
    """The journal session number this run's kept lines go under: the one its first kept line took, else the next free
    one. Given none, journal-append.sh adds to the newest record dated today, so a second visit on one day would leave
    no record of its own."""
    number = state.get("journal_session")
    if isinstance(number, int) and number > 0:
        return number
    numbers = [r.get("session") for r in _tail(Path(AGENT_DIR) / "journal.jsonl", STORE_TAIL_BYTES)]
    return 1 + max((n for n in numbers if isinstance(n, int)), default=0)


class _Refused(Exception):
    """The reasoning bank answered and did not take the line: the message says which record the line is too much like.
    The line is not kept."""


def _bank_wrote(code, out, kept):
    """What the reasoning-bank write of the record `kept` did, in words, or None when it did not report success.

    The bank refuses a line whose title is 0.75 or more like ANY active record, and names that record. The line is
    kept already only when the record it names is this Mind's own kept line with the same words and the same entry: a
    second copy, or a write that landed and was sent twice (guard-6981). A reaction the first copy does not carry is
    then said not to be on it. Every other refusal raises _Refused: this write put nothing in the bank, and the
    message names and quotes the record it collided with and says what the loop could read of it (the Mind's own line
    in other words, its own copy that cites no entry, a record that is not one of its kept lines, or one the loop
    cannot find in its copy of the bank), so the Mind can tell a lesson it already
    holds from one that only reads like another (g-391-218, finding M4). The loop does not send a refused line past
    the check itself (the daemon's allow_near_dup): which of two near lines is the lesson is the Mind's call, and it
    can keep the lesson in other words. When the bank cannot be read to tell which case this is, the answer is None,
    as for any write whose outcome is not known: "already kept" and "not kept" would each be a guess."""
    if code == 0:
        found = BANK_ID_RE.search(out)
        return f"reasoning bank {found.group(1)}" if found else "reasoning bank"
    if code is None or not NEAR_DUPLICATE_RE.search(out):
        return None
    found, score = NEAREST_ID_RE.search(out), NEAR_SIMILARITY_RE.search(out)
    if not found:
        raise _Refused("the reasoning bank refused the line as a near duplicate and named no record. The line is NOT "
                       "kept. Keep it in other words of your own, or leave it")
    near = found.group(1)
    scored = f"it scores {float(score.group(1)):.2f} against" if score else "it is too much like"
    try:
        own = {i: " ".join(line.split()) for _, line, _, i, _, _ in _kept_records()}
        # The whole bank, as _kept_records reads it ( M9): a record read from the tail alone would hide
        # the entry of the Mind's own line older than the tail, and its copy would be refused as citing none.
        named = [r for r in _tail(Path(WORLD_DIR) / "reasoning-bank.jsonl", None) if r.get("id") == near]
    except Exception:
        return None
    record = named[-1] if named else {}
    if near in own:
        if own[near] == kept["title"] and record.get(KEPT_ENTRY_FIELD) == kept.get(KEPT_ENTRY_FIELD):
            if kept.get(KEPT_REACTION_FIELD) in (None, record.get(KEPT_REACTION_FIELD)):
                return f"reasoning bank (already kept as {near})"
            return f"reasoning bank (already kept as {near}, without this reaction: a kept line is never changed)"
        what = f'your kept line {near} ("{own[near][:REFUSED_QUOTE_CHARS]}")'
        if kept.get(KEPT_ENTRY_FIELD) and not record.get(KEPT_ENTRY_FIELD):
            raise _Refused(f"the reasoning bank did not take the line: {scored} {what}, which cites no body-log entry "
                           "and so can never be kept for good. The measured line is NOT kept: to keep it, say it in "
                           "other words of your own with the same --body-entry")
    else:
        try:
            said = " ".join(json.loads(NEAR_EXISTING_RE.search(out).group(1)).split())[:REFUSED_QUOTE_CHARS]
        except (AttributeError, ValueError):
            said = ""
        quote = f' ("{said}")' if said else ""
        whose = ("which is not one of your kept lines" if named else
                 "which the loop cannot find in its copy of the bank, so it is never handed back to you")
        what = f"{near}{quote}, {whose}"
    raise _Refused(f"the reasoning bank did not take the line: {scored} {what}. The line is NOT kept. If it says "
                   "something that record does not, keep it in other words of your own; if that record already says "
                   "it, leave it")


def _journal_wrote(code, out):
    """What the journal write did, in words, or None when it did not report success. It exits 0 over an entry it
    skipped, and over an index record that did not land, so its words are read too."""
    return "journal" if code == 0 and JOURNAL_OK in out and JOURNAL_INDEX_MISSED not in out else None


def _entries_that_count():
    """What a refused citation adds (): the newest body-log entries a line may cite, that there is none, or, when the
    log does not answer, the command that lists them."""
    listing = f"bash {BODY_VERB} log --kind goal"
    try:
        import body_manners
        read = body_manners.own_goal_entries(PROJECT_ROOT, _own_look())
    except Exception:  # noqa: BLE001 - the refusal stands whether or not it can name them
        read = None
    if read is None:
        return f"The entries that count are the ones with origin mind in: {listing}"
    log_id, entries = read
    if not entries:
        return ("Your body log holds no goal entry of your own, so no entry would count now. A line that is "
                "not about an act goes with --not-an-act in place of --body-entry; one about an act waits for its goal entry")
    named = ", ".join(f"{log_id}:{e.get('seq')} ({e.get('outcome')}, "
                      f"\"{' '.join(str(e.get('title') or '').split())[:REFUSED_QUOTE_CHARS]}\")" for e in entries[:3])
    return (f"Your newest entries that count: {named} (all of them: {listing}). If one measured the act, run this again with "
            "--body-entry and that entry; if the line is not about an act, with --not-an-act")


def learn(line, body_entry=None, not_an_act=False, reaction=None):
    """Keep one line: in the Mind's own reasoning bank (reasoning-bank-add.sh, tagged LEARN_TAG, with the environment
    it happened in when the workspace can say), where `first` finds it and a later visit can retrieve it, and in its
    journal (journal-append.sh, the writer of the day's page, its index and a host's view of it), then one diary line.
    The two writes are independent, so one that fails does not stop the other. One JSON line and an exit code:

      0 kept               {"recorded": "learn", "wrote": "reasoning bank rb-N, journal", "diary": true}; the Mind's
                           own line sent a second time reads "reasoning bank (already kept as rb-N)"
      3 nothing sent       {"recorded": false, "state": "not-sent", "detail"}: no line, the command's own blank in place
                           of one (LEARN_BLANK_RE), or neither write could start
      4 diary line missing {"recorded": "learn", "state": "diary-missing", "wrote", "diary": false, "detail"}
      5 outcome unknown    {"recorded": false, "state": "unknown", "wrote", "detail"}: a write did not report success,
                           so that half may or may not be kept; `wrote` names the half that landed ("" for neither)

      6 no proof           {"recorded": false, "state": "no-proof", "detail"}: the line says neither which body-log entry
                           measured the act it is about (body_entry) nor that it is not about an act (not_an_act), a
                           reaction is cited without the act it is a reaction to, the entry cited is not a goal entry
                           of the Mind's own, or the line with its citation is over LEARN_MAX_CHARS (the detail gives its
                           length and the limit; the line is never cut); nothing is written
      7 refused            {"recorded": false, "state": "refused", "wrote", "detail"}: the bank answered and did not
                           take the line, which is 0.75 or more like a record that is not this line. `detail` names
                           and quotes that record; `wrote` names the journal when that half landed. The line is
                           not kept, and no diary line says it is

    A line about an act cites the body-log goal entry that measured it (g-391-71): the entry is read as record() reads
    one, must be a goal entry with origin mind, and its `<logId>:<seq>` is kept at the end of the line and in the
    record's KEPT_ENTRY_FIELD, the one thing the consolidate step asks (g-391-98). A line that is not about an act
    (how the channel behaves, what a wake means) says so with not_an_act, cites nothing and has no such field. A frame
    is never the source of either (.claude/rules/perception-reaction.md rule 5).

    A reaction (g-391-181) is the member's answer to the act the line is about. It arrives as the envelope's id and is
    kept beside the entry citation, never in place of it and never as words: a reaction alone proves nothing, a quoted
    reaction is not the Mind's own words. The kept line stays in the Mind's own stores
    (.claude/skills/character-loop/SKILL.md, "Keep it light").

    A reaction also refuses what the Mind's own words must not repeat (g-391-263 F1): a line that carries a quotation
    mark (_quoted), a line that names a player and repeats what that person said or told the Mind (_player_speech),
    and a line that names the whisper it came from (_whispered, perception-reaction rule 7 — a whisper is private).
    What this can and cannot recognise: the player and whisper checks read the line's own words, not the cited entry
    (the entry carries no sender field), so they see a capitalised name before a reporting verb and the word "whisper"
    in the line. They cannot see an unmarked whisper's text (the key is under the third stone), a name the Mind never
    capitalises, or a player's identity behind a pronoun; those stay with the skill's rule and the convention. The
    player check is narrow (g-391-267 F2): a capitalised stand-in — nobody, everybody, or the loop's own tool or
    document name (pytest, journal, docs, git) — before a reporting verb is not a name, so those ordinary lessons are
    kept; the false-positive class it cannot close (any other capitalised non-player word before a reporting verb)
    stays with the skill's rule.

    Only a line in the Mind's own words is published in the knowledge bundle (g-374-17445): the record carries
    LEARN_SOURCE, the mark the bundle's projection publishes a kept line by, only when the line as kept passes those
    three checks, which run on every line for this, with or without a reaction. A line that fails one is still kept, in
    both stores and for the Mind's own recall, and LEARN_WITHHELD_FIELD names the check: it is only left out of the
    bundle, which other people read.

    NOTHING REPLACES a kept line. The one bank writer is reasoning-bank-add.sh, and it refuses a line whose title is
    0.75 or more similar to ANY active record, not only to the Mind's own copy. _bank_wrote reads that refusal against
    the record it names: the Mind's own copy of this line is "already kept", and any other record is exit 7, the line
    not kept and the Mind told which record it collided with (g-391-218, finding M4; until then every such refusal
    read "already kept", and a measured line that followed an unmeasured copy of the same words was never stored).

    A caller runs it again for the same line only when the bank half is not confirmed kept, which `detail` says
    (LEARN_ONCE_MORE, finding M11): after `not-sent`, or `unknown` with no reasoning bank in `wrote`. After `refused`
    it may keep the lesson in other words."""
    line = " ".join(line.encode("utf-8", "replace").decode("utf-8").split())
    if not line:
        return emit({"recorded": False, "state": "not-sent",
                     "detail": "there was no line to keep. Nothing worth keeping is fine: run character-next.sh again"},
                    rc=RC_NOT_SENT)
    if LEARN_BLANK_RE.fullmatch(line):
        return emit({"recorded": False, "state": "not-sent",
                     "detail": f"nothing was kept: {line} is the blank that the command leaves for your own words. Put what "
                               "you learned in its place, without the < and the >, and run it again. If nothing was worth "
                               "keeping, keep nothing and go on"}, rc=RC_NOT_SENT)
    if reaction is not None and body_entry is None:
        return emit({"recorded": False, "state": "no-proof",
                     "detail": "--reaction names a member's answer to an act and cites nothing on its own: a kept "
                               "line about a reaction also needs --body-entry <logId>:<seq>, the body-log goal entry "
                               "that measured the act. Nothing was kept"}, rc=RC_NO_PROOF)
    if not_an_act and reaction is not None:
        return emit({"recorded": False, "state": "no-proof",
                     "detail": "--reaction is an answer to an act, so it cannot go with --not-an-act: the two say "
                               "opposite things about the line. Nothing was kept"}, rc=RC_NO_PROOF)
    cite = ""
    if body_entry is None and not not_an_act:
        return emit({"recorded": False, "state": "no-proof",
                     "detail": "a line about an act needs --body-entry <logId>:<seq>, the body-log goal entry that "
                               "measured it; a line that is not about an act (how the channel behaves) needs "
                               "--not-an-act. Nothing was kept"}, rc=RC_NO_PROOF)
    if body_entry is not None:
        try:
            log_id, seq = _entry_ref(body_entry)
            entry = _read_entry(log_id, seq)
            if entry.get("kind") != "goal" or entry.get("origin") != "mind":
                raise _NoProof(f"entry {log_id}:{seq} is a {entry.get('kind')!r} entry with origin "
                               f"{entry.get('origin')!r}: only a goal entry of the Mind's own measures its act")
        except _NoProof as exc:
            return emit({"recorded": False, "state": "no-proof",
                         "detail": f"{exc}. {_entries_that_count()}. Nothing was kept"}, rc=RC_NO_PROOF)
        cite = f" [{log_id}:{seq}]"
    if reaction is not None:
        try:
            reaction = _reaction_ref(reaction)
        except _NoProof as exc:
            return emit({"recorded": False, "state": "no-proof", "detail": str(exc)}, rc=RC_NO_PROOF)
        if _quoted(line):
            return emit({"recorded": False, "state": "no-proof",
                         "detail": "a kept line is in the Mind's own words: the line carries a quotation mark, so it "
                                   "repeats someone's answer instead of saying the lesson. Say it in your own words "
                                   "and cite the reaction by its envelope id. Nothing was kept"}, rc=RC_NO_PROOF)
        if _player_speech(line):
            return emit({"recorded": False, "state": "no-proof",
                         "detail": "a kept line is in the Mind's own words: the line names a player and repeats what "
                                   "that person said or told the Mind, so it is not the Mind's own lesson. Say it in "
                                   "your own words and cite the reaction by its envelope id. Nothing was kept"},
                        rc=RC_NO_PROOF)
        if _whispered(line):
            return emit({"recorded": False, "state": "no-proof",
                         "detail": "a kept line is in the Mind's own words: the line names a whisper it came from, "
                                   "and a whisper is private (perception-reaction rule 7), so the line repeats the "
                                   "member's words instead of saying the lesson. Say it in your own words and cite "
                                   "the reaction by its envelope id. Nothing was kept"}, rc=RC_NO_PROOF)
    if len(line) + len(cite) > LEARN_MAX_CHARS:
        # Refused whole, as a spoken line over its limit is: a cut line is kept mid-sentence with no notice of its own
        # (), and the Mind can only say the lesson whole if it is told the length and the limit.
        return emit({"recorded": False, "state": "no-proof",
                     "detail": f"a kept line is at most {LEARN_MAX_CHARS} characters, its citation included: this one is "
                               f"{len(line) + len(cite)} ({len(line)} for the line, {len(cite)} for the citation). "
                               f"Say the lesson whole in fewer words. Nothing was kept"}, rc=RC_NO_PROOF)
    # Whether the bundle may show the line (LEARN_SOURCE), read on the words as they are kept, before the citation.
    withheld = ("quoted" if _quoted(line) else "player-speech" if _player_speech(line)
                else "whispered" if _whispered(line) else None)
    line += cite
    # source_goal and origin_goal_id are set, to none: left out, the daemon fills them from the goal the agent's
    # team-state row names, which on this loop can only be a goal of some earlier run.
    # The provenance is a field of its own (), never read back from the text: a line whose text happens to
    # end like a citation (--not-an-act with "[bob:1]" typed in) is still "not-act". The consolidate offer and promote
    # read KEPT_ENTRY_FIELD, the entry that measured an act line, and nothing else; kept_provenance and measured_by,
    # written before they did, are read by nothing yet ().
    kept = {"title": line, "content": line, "type": "success", "category": LEARN_TAG, "applies_to": "any",
            "tags": [LEARN_TAG], "source_goal": None, "origin_goal_id": None,
            "kept_provenance": LEARN_PROVENANCE_NOT_ACT if not_an_act else LEARN_PROVENANCE_ACT,
            "measured_by": f"{log_id}:{seq}" if body_entry is not None else None}
    if withheld:
        kept[LEARN_WITHHELD_FIELD] = withheld  # kept for the Mind, left out of the bundle
    else:
        kept["source"] = LEARN_SOURCE  # the mark the bundle publishes it by
    if body_entry is not None:
        kept[KEPT_ENTRY_FIELD] = f"{log_id}:{seq}"  # the entry read above, never the line's own text
    if reaction is not None:
        kept[KEPT_REACTION_FIELD] = reaction  # the envelope id the Mind cited, never the reaction's words
    world = _environment()
    if world:
        kept["environment"] = world
    try:
        state = _learn_state(_run_started())
        session = _journal_session(state)
    except Exception:  # no agent-state, or an index that cannot be read: the journal's own writer picks the record
        state, session = {}, None
    entry = ("--goal", LEARN_TAG, "--outcome-class", "deep", "--summary", line)
    if session:
        entry += ("--session", session)
    window = dict(os.environ, RT_CURL_TIMEOUT=str(RECORD_CURL_TIMEOUT_S))
    wrote, missed, sent, refused = [], [], False, None
    for half, script, args, text, read in (
            ("reasoning-bank", "reasoning-bank-add.sh", (), json.dumps(kept),
             lambda code, out: _bank_wrote(code, out, kept)),
            ("journal", "journal-append.sh", entry, None, _journal_wrote)):
        try:
            code, out = _run(bash_cmd(SCRIPTS / script, *args), WRITE_TIMEOUT_S, text=text, env=window)
        except (OSError, ValueError) as exc:  # it did not start, or (win32) bash_cmd refused an argument
            missed.append(f"the {half} write could not be started: {type(exc).__name__}: {exc}")
            continue
        sent = True
        try:
            what = read(code, out)
        except _Refused as exc:  # the bank answered: the line is not in it. The journal half is still written
            refused = str(exc)
            continue
        if what:
            wrote.append(what)
        else:
            how = f"did not finish within {WRITE_TIMEOUT_S} s" if code is None else f"exited {code}"
            missed.append(f"the {half} write {how}, so that half may or may not be kept: "
                          f"{' '.join(out.split())[-400:]}")
    if session and "journal" in wrote and state.get("journal_session") != session:
        _save_learn_state({**state, "journal_session": session})
    said, detail = ", ".join(wrote), "; ".join(missed)
    if refused:
        return emit({"recorded": False, "state": "refused", "wrote": said, "detail": "; ".join([refused, *missed])},
                    rc=RC_REFUSED)
    again = "" if any(w.startswith("reasoning bank") for w in wrote) else f". {LEARN_ONCE_MORE}"
    if missed and not sent:
        return emit({"recorded": False, "state": "not-sent", "detail": f"{detail}{again}"}, rc=RC_NOT_SENT)
    if missed:
        return emit({"recorded": False, "state": "unknown", "wrote": said, "detail": f"{detail}{again}"},
                    rc=RC_UNKNOWN)
    landed, why = _diary({"entry_type": "decision", "content": f"{LEARN_DIARY_PREFIX}({said}): {line}"})
    if not landed:
        return emit({"recorded": "learn", "state": "diary-missing", "wrote": said, "diary": False,
                     "detail": f"the line is kept, its diary line is not ({why})"}, rc=RC_DIARY_MISSING)
    return emit({"recorded": "learn", "wrote": said, "diary": True})


# The flags of `record` and `learn`: does the flag take a value.
RECORD_FLAGS = {"--source": True, "--body-entry": True, "--reaction": True, "--not-an-act": False}


def _in_order(argv):
    """argv as the parser takes it, in whatever order a record or a learn was typed (): its flags first, also one
    written after the text or as `--flag=value`, then the rest, an unquoted note as one argument. argparse refuses a flag
    between a goal's outcome and its note, and character-record.sh stops reading a learn's flags at the first other word, so
    a citation after the line was lost or kept as the line's text. Flags may come before `--learn` too, never a goal: a record
    and a learn in one command stay an error. A learn has no queue, so its --source is dropped. A flag that is none of these
    is the parser's to refuse in a record and, as before, a word of the line in a learn."""
    if argv[:1] not in (["record"], ["learn"]):
        return argv
    verb, words, flags, rest, unknown = argv[0], argv[1:], [], [], []
    while words:
        word = words.pop(0)
        name, equals, value = word.partition("=")
        flag = re.fullmatch(r"--?[a-z][a-z-]*", name) and not re.search(r"\s", value.strip())  # no value holds a space
        meant = [known for known in RECORD_FLAGS if flag and len(name) > 2 and known.startswith(name)]  # as argparse does
        if word == "--learn" and not rest + unknown:
            verb = "learn"
        elif len(meant) == 1 and (equals or words or not RECORD_FLAGS[meant[0]]):
            flags.append([meant[0], *([value if equals else words.pop(0)] if RECORD_FLAGS[meant[0]] else [])])
        elif flag and verb == "record":
            unknown.append(word)
        elif word != "--":  # the wrapper's mark before a line's text
            rest.append(word)
    typed = [part for flag in flags if verb == "record" or flag[0] != "--source" for part in flag]
    note = [" ".join(rest[2:])] if rest[2:] else []
    return [verb, *typed, "--", *rest] if verb == "learn" else [verb, *typed, *rest[:2], *note, *unknown]


def main(argv=None):
    argv = _in_order(sys.argv[1:] if argv is None else list(argv))
    parser = argparse.ArgumentParser(prog="character-loop.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    nxt = sub.add_parser("next")
    nxt.add_argument("--peek", action="store_true")
    sub.add_parser("first")
    rec = sub.add_parser("record")
    rec.add_argument("--source", choices=("world", "agent"), default=None)
    rec.add_argument("goal_id")
    rec.add_argument("--body-entry", default=None, metavar="<logId>:<seq>",
                     help="on done: the body log's goal entry that proves the aspire sent for the goal")
    rec.add_argument("outcome", choices=("sent", "done", "failed"))
    rec.add_argument("note", nargs="?", default="")
    lrn = sub.add_parser("learn")
    lrn.add_argument("--body-entry", default=None, metavar="<logId>:<seq>",
                     help="the body-log goal entry that measured the act the line is about")
    lrn.add_argument("--not-an-act", action="store_true", help="the line is not about an act, so it cites no entry")
    lrn.add_argument("--reaction", default=None, metavar="<envelope-id>",
                     help="a member's reaction to the act: its envelope id, cited beside the entry. Not a player's "
                          "name and never a whisper: neither is checkable from an id, so both stay with the "
                          "skill's rule and the convention")
    lrn.add_argument("line", nargs="*")
    pro = sub.add_parser("promote")
    pro.add_argument("ids", nargs="+", metavar="rb-N", help="kept lines to keep for good")
    rcl = sub.add_parser("recall")
    rcl.add_argument("words", nargs="+", metavar="word", help="words of your own to look up in what you kept and know")
    args = parser.parse_args(argv)
    if args.cmd == "record" and args.body_entry is not None and args.outcome != "done":
        parser.error("--body-entry goes with done only")
    if args.cmd == "next":
        return decide(args.peek)
    if args.cmd == "first":
        # Like decide(): any failure, an unreadable self.md or body skill, a date yaml refuses, a bug, ends in
        # the error line after its pause. A traceback has no `next` and skips the pause.
        try:
            if not AGENT_DIR:
                return error("no agent is bound (MIND_AGENT is not set), so no first context can be read")
            if not agent_running():
                return emit({"next": "idle"})
            return first_context()
        except Exception as exc:
            return error(f"{type(exc).__name__}: {exc}")
    if args.cmd == "learn":
        if not AGENT_DIR:
            return emit({"recorded": False, "state": "not-sent", "detail": "no agent is bound (MIND_AGENT is not "
                         "set), so no line can be kept"}, rc=RC_NOT_SENT)
        if args.body_entry is not None and args.not_an_act:
            parser.error("--body-entry and --not-an-act exclude each other")
        return learn(" ".join(args.line), args.body_entry, args.not_an_act, args.reaction)
    if args.cmd == "promote":
        if not AGENT_DIR:
            return emit({"recorded": False, "state": "not-sent", "detail": "no agent is bound (MIND_AGENT is not "
                         "set), so nothing can be kept for good"}, rc=RC_NOT_SENT)
        return promote(args.ids)
    if args.cmd == "recall":
        return recall(args.words)
    if not AGENT_DIR:
        return _not_sent(args.goal_id, "no agent is bound (MIND_AGENT is not set), so no goal can be recorded")
    return record(args.goal_id, args.outcome, " ".join(args.note.split()), args.source, args.body_entry)


if __name__ == "__main__":
    sys.exit(main())
