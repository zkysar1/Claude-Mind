#!/usr/bin/env python3
"""notify_dispatch.py -- the FRAMEWORK notification chokepoint.

User directive (2026-08-16): "I want the framework to want to notify the user,
and double-check before that notifying happens; each deployment figures out
what 'notify user' physically IS -- a text message, an email." So:

  * core owns the INTENT + every CHECK + the RECORD (this file);
  * the domain owns only the TRANSPORT, through one existence-gated executable
    slot: ``$WORLD_DIR/scripts/notify-transport.sh``. Core never names an
    email/SMS/webhook script (domain-hooks.md, Pattern B, executable form).

Pipeline (in order; each step is skippable only by an explicit, recorded flag):

  0. data-class gate   -- outbound_data_class.check(): the owner's personal address
                          or a credential in the subject, body or payload -> refuse
                          before anything is ledgered or re-routed (g-306-571,
                          guard-4061, guard-4525). exit 7. --override-data-class
                          '<why it is a false positive>' (recorded).
  0c. recipient gate   -- outbound_recipient_gate.check_payload(): a payload that names
                          a RecipientEmail outside the owner/fleet set and the owner's
                          approved list -> refuse before routing or the ledger sees it
                          (g-306-572, guard-3834). exit 8. No override flag: the owner's
                          yes is recorded in the world's approved-recipients registry.
  1. routing gate      -- notification_routing_gate.decide(): "is the fleet
                          telling him something it can handle itself?"
                          SUPPRESS -> re-route to the findings board, never
                          drop (g-335-1097). exit 3.
  1b. approval gate    -- notification_approval_gate.check(): the text asks the
                          owner for something grant-036 retires (merge a PR,
                          allow a command, permit sudo, edit a machine's
                          permission settings) AND the capability register
                          lists it as fleet work -> refuse, after the routing
                          gate so a suppressed copy is still re-routed
                          (g-115-15701). exit 9. No override flag.
  2. prior-outreach    -- notification_outreach.find_prior(): "has ANY agent in
                          ANY world already told him this?" (rb-7986 ledger).
                          duplicate -> record the suppression, exit 4, unless
                          --allow-duplicate '<what is new>' (recorded). A payload
                          may state its own match key and repeat window in the
                          XOutreach field (g-115-13510); see OUTREACH_FIELD.
  3. payload           -- notify-build-payload.py (identity line, empty-body
                          guard, finding-disproof gate) unless --payload-stdin
                          carries an already-built, provenance-stamped payload.
  3b. email subject    -- compose_email_subject(): '<Kind>: <Title> · #REF', a
                          fresh ref per send, ledgered as conversation_ref.
  4. transport slot   -- run the domain executable with the payload on stdin
                          and NOTIFY_DISPATCHED=1 in env. Missing/non-exec slot
                          -> exit 5 (caller falls back to pending question /
                          participant goal). Non-zero -> exit 6.
  5. record            -- append the send to world/notifications-sent.jsonl,
                          mirror a user-outreach line to reachable peer worlds.

Exit codes: 0 sent | 2 usage/build error | 3 suppressed by routing (re-routed)
| 4 duplicate | 5 no transport configured | 6 transport failed
| 7 refused by the data-class gate | 8 refused by the recipient gate
| 9 refused by the approval gate.

--record-sent (notify-user Step 2): on rc 0, also run notify-sent-record.sh with
the same --category, --subject and --message / --message-file, so the per-agent
working-memory rows land without a second call that retypes the message. One
stderr line says what happened: `record: written <its JSON>`, `record: NOT
WRITTEN (...)`, `record: UNKNOWN (timed out ...)` (rows may be partly written),
or `record: not run (...)` under --dry-run / --payload-stdin. The record never
changes the exit code: rc 0 still means sent.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _paths import WORLD_DIR, PROJECT_ROOT  # noqa: E402
import notification_outreach as outreach  # noqa: E402
import outbound_data_class as data_class  # noqa: E402

TRANSPORT_SLOT = "scripts/notify-transport.sh"

RC_SENT, RC_USAGE, RC_ROUTED, RC_DUP, RC_NO_TRANSPORT, RC_TRANSPORT_FAIL = 0, 2, 3, 4, 5, 6
RC_DATA_CLASS = 7   # : the text carries the owner's personal address or a credential
RC_RECIPIENT = 8    # : the payload names a recipient the owner has not approved (guard-3834)
RC_APPROVAL = 9     # : the text asks the owner for something grant-036 retires and the register lists as fleet work

# . `reply` is an ALWAYS_SEND category, so it is the one shape that
# can walk past the 2026-08-10 suppression directive. The citation is what keeps
# it from becoming a bypass: every reply must state, in the message itself, what
# the user asked and when. That reaches him (so a wrong claim is visible and he
# can say so), the routing gate's text, and the outreach ledger's stored body.
#
# APPENDED, NEVER PREPENDED, for two independent reasons. He asked a question:
# the answer belongs at the top of the mail, not behind a bookkeeping line. And
# notification_outreach.body_fingerprint() is the normalized HEAD of the body
# (BODY_FP_CHARS=400), so a fixed prefix on every reply would seed a shared
# fingerprint across unrelated replies and make the dedup gate refuse the second
# one as a duplicate of the first.
REPLY_CITATION_PREFIX = "Replying to what you asked: "

# EMAIL SUBJECT + CONVERSATION REF (user directive 2026-09-28: "make better email
# subject lines and make them unique for each new conversation"). The domain
# transport titles the mail from InfoType (ErrorFrom on the blocker shape), and
# every builder puts only the KIND label there ("Decision Needed") and the
# caller's descriptive subject in Title, which reaches the body alone. So every
# decision-needed mail carried one subject and the mail client threaded unrelated
# sends into one conversation. Composed at this chokepoint so every builder's
# payload gets it, and AFTER the gates and the ledger's `subject` have read the
# caller's text: the ref differs per send, so it must never reach a dedup key
# (guard-3249); the ledger keeps it beside the subject as `conversation_ref`.
# Vowel-free alphabet: a ref cannot spell a word, so it cannot trip a
# downstream subject classifier's keyword test (guard-3251).
CONVERSATION_REF_ALPHABET = "23456789BCDFGHJKMNPQRSTVWXZ"
CONVERSATION_REF_LEN = 4


def _bash_argv(script: str, *args: str) -> list:
    # guard-580/581: never a bare "bash" argv[0]; _runtime_bash resolves it.
    from _runtime_bash import bash_cmd  # noqa: WPS433
    return list(bash_cmd(script, *args))


def _log(msg: str) -> None:
    print(f"[notify-dispatch] {msg}", file=sys.stderr)


def transport_path(world: Path | None = None) -> Path:
    return Path(world or WORLD_DIR) / TRANSPORT_SLOT


def _subject_body_from_payload(d: dict) -> tuple:
    subj = (d.get("Title") or d.get("InfoType") or d.get("ErrorFrom") or "")
    body = d.get("Body") or d.get("InfoMessage") or d.get("ErrorMessage") or ""
    if not isinstance(body, str):
        body = json.dumps(body)
    return str(subj)[:300].replace("\n", " "), body


# . A producer that knows the exact identity of its notice, and how soon the same
# notice may recur, states both in this local-contract payload field (the sibling of
# XPayloadProvenance): {"key": "<any string>", "window_hours": <number>}. The duplicate check
# then compares keys instead of guessing from the text, and the ledger row carries the key's
# digest. The dispatcher reads the field and REMOVES it, so no transport ever sees it. Absent,
# or unreadable, means the old fuzzy matching -- a bad declaration never stops a send.
OUTREACH_FIELD = "XOutreach"


def _outreach_identity(payload) -> tuple:
    """(match-key digest, declared window hours) a payload states; ("", None) for what it does not."""
    raw = payload.get(OUTREACH_FIELD) if isinstance(payload, dict) else None
    if raw is None:
        return "", None
    if not isinstance(raw, dict):
        _log(f"WARN: {OUTREACH_FIELD} is not an object -- ignored, fuzzy matching applies")
        return "", None
    try:
        hours = float(raw["window_hours"])
    except (KeyError, TypeError, ValueError):
        hours = None
    if hours is not None and not (0 < hours < float("inf")):
        hours = None
    if "window_hours" in raw and hours is None:
        _log(f"WARN: {OUTREACH_FIELD}.window_hours is not a positive number -- the category window applies")
    return outreach.key_digest(raw.get("key")), hours


def conversation_ref() -> str:
    return "#" + "".join(secrets.choice(CONVERSATION_REF_ALPHABET) for _ in range(CONVERSATION_REF_LEN))


def compose_email_subject(payload: dict, category: str, ref: str) -> dict:
    """Copy of ``payload`` whose subject field reads '<Kind>: <Title> · <ref>'
    (info shape) or '<ErrorFrom> · <ref>' (blocker shape, already the caller's
    subject). The `info` kind ("Notification") says nothing, so it is dropped.
    No Title, or a Title equal to InfoType (the HTML passthrough carries the
    subject IN InfoType), keeps InfoType as the text."""
    out = dict(payload)
    if "ErrorFrom" in out:
        out["ErrorFrom"] = f"{out['ErrorFrom']} · {ref}"
    elif "InfoType" in out:
        kind = str(out.get("InfoType") or "").strip()
        title = str(out.get("Title") or "").strip()
        if title and title != kind:
            text = title if (not kind or (category or "").strip().lower() == "info") else f"{kind}: {title}"
        else:
            text = kind
        out["InfoType"] = f"{text} · {ref}"
    return out


def _category_from_payload(d: dict) -> str:
    import re
    it = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", d.get("InfoType") or "").strip().lower()
    m = {"notification": "info", "completion report": "completion", "aspiration update": "update",
         "infrastructure alert": "blocker", "decision needed": "decision-needed", "user digest": "user-digest",
         "fleet digest": "user-digest", "goals waiting on you": "user-digest",
         "reply": "reply",
         # A SCHEDULED daily instrument, not a fleet digest (). It reaches
         # here via a payload-stdin re-entry (world/scripts/daily-cost-report.sh pipes
         # into email-send.sh, which has no --category flag for info payloads), so
         # without this entry the category derives "" -> the 168h _default window,
         # non-digest, matched by subject Jaccard. Measured over the whole ledger
         # 2026-08-17..09-05: 15 attempts, 3 delivered -- exactly one per 168h.
         # NOT "user-digest": that pool dedups by CATEGORY alone fleet-wide at 20h,
         # so any peer's fleet digest suppresses the spend report. Counterfactual on
         # the real ledger: 6/15. No peer digest carries this report's spend
         # figures, so the one-consolidated-digest-per-window rationale, which
         # assumes several agents each produce the SAME digest, does not apply.
         "dailycostreport": "cost-report"}
    if it in m:
        return m[it]
    return "blocker" if ("ErrorMessage" in d or "ErrorFrom" in d) else ""


def route_check(category: str, subject: str, body: str):
    """Returns (suppress: bool, reason, destination). The gate's verdict is an
    INT constant (SEND/SUPPRESS), so compare against nrg.SUPPRESS, never a
    string -- a string compare silently sends everything (caught 2026-08-17)."""
    try:
        import notification_routing_gate as nrg  # noqa: WPS433
        verdict, reason, destination = nrg.decide(category, subject, body)
        return (verdict == nrg.SUPPRESS), reason, destination
    except Exception as exc:  # fail-open: an unknown gate error must not make the user unreachable
        return False, f"routing gate unavailable ({exc}); fail-open SEND", None


def single_agent_deployment(world: Path | None = None) -> bool:
    """True only when the team-state roster lists exactly ONE non-retired agent.

    On such a deployment a findings-board re-route reaches no other agent (g-115-11658),
    so it is the one place the suppression's premise -- "the fleet handles this" --
    cannot hold. Any unreadable roster, an empty one or a larger one answers False: the
    status quo (re-route) stays the default, and the only thing a wrong False costs is
    the old behaviour (guard-4349: a wrong True would email the owner, a wrong False
    does not)."""
    try:
        import _team_state as team_state  # noqa: WPS433
        rows = team_state.load_rows(Path(world or WORLD_DIR))
        return sum(1 for r in rows.values() if not team_state._is_retired(r)) == 1
    except Exception:
        return False


def gate_log(gate: str, outcome: str, category: str, subject: str) -> None:
    """Best-effort telemetry (meta/gate-firings.jsonl) -- parity with the calls
    notify-user SKILL.md Step 1.5b used to make by hand."""
    script = HERE / "gate-log.sh"
    if not script.exists():
        return
    try:
        subprocess.run(_bash_argv(str(script), gate, outcome, "--caller", "notify_dispatch.py",
                                  "--trigger", category or "", "--payload", subject[:200]),
                       capture_output=True, text=True, timeout=30)
    except Exception:
        pass


def reroute_to_board(subject: str, body: str, category: str, reason: str) -> bool:
    """Best-effort re-route of a routing-suppressed message to the findings board.

    WITHHELD under pytest (g-115-6721). board-post.sh writes through the shared
    daemon, which resolves its OWN world, so neither a test's MIND_WORLD nor
    STORAGE_BACKEND=local can redirect the post: a fixture that walked a
    suppressed notification through here landed on the LIVE findings board every
    time the suite ran. Emitter-side per guard-1041 (a test-side stub covers only
    the tests that exist today); same chokepoint as the daemon-spawn refusal
    (g-115-3329). Returns True -- withholding is the intended outcome, and False
    would print the "board post FAILED -- file a goal" alarm for nothing."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        _log("board re-route WITHHELD under pytest (PYTEST_CURRENT_TEST set): the post would "
             "land on the LIVE findings board, not the test's world (g-115-6721)")
        return True
    script = HERE / "board-post.sh"
    if not script.exists():
        return False
    text = (f"{subject}\n\n{body}\n\n(suppressed from the user channel per the 2026-08-10 directive; "
            f"category={category}; reason: {reason})")
    try:
        p = subprocess.run(_bash_argv(str(script), "--channel", "findings", "--type", "finding",
                                      "--tags", f"suppressed-notification,{category or 'uncategorized'}"),
                           input=text, capture_output=True, text=True, timeout=60)
        return p.returncode == 0
    except Exception:
        return False


def build_payload(agent: str, category: str, subject: str, message: str | None, message_file: str | None,
                  builder_args: list) -> tuple:
    argv = [sys.executable, str(HERE / "notify-build-payload.py"), "--agent", agent, "--category", category,
            "--subject", subject]
    if message_file:
        argv += ["--message-file", message_file]
    else:
        argv += ["--message", message or ""]
    argv += builder_args
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        return None, p.returncode, (p.stderr or p.stdout).strip()
    try:
        return json.loads(p.stdout), 0, ""
    except Exception as exc:
        return None, 2, f"builder emitted non-JSON: {exc}"


def run_transport(payload: dict, *, world: Path | None, env_extra: dict) -> tuple:
    slot = transport_path(world)
    if not slot.exists():
        return RC_NO_TRANSPORT, f"no transport configured: {slot} is absent"
    # Invoked via bash, so the slot's mode bits do not matter -- an own-cloud
    # pull does not preserve +x, and a "not executable" refusal would silence
    # every box that synced the file rather than authored it.
    env = dict(os.environ)
    env.update(env_extra)
    env["NOTIFY_DISPATCHED"] = "1"
    try:
        p = subprocess.run(_bash_argv(str(slot)), input=json.dumps(payload), env=env,
                           capture_output=True, text=True, timeout=300)
    except Exception as exc:
        return RC_TRANSPORT_FAIL, f"transport raised: {exc}"
    if p.stdout.strip():
        print(p.stdout.rstrip())
    if p.stderr.strip():
        print(p.stderr.rstrip(), file=sys.stderr)
    return (RC_SENT if p.returncode == 0 else RC_TRANSPORT_FAIL), f"transport rc={p.returncode}"


def dispatch(*, agent: str, category: str, subject: str = "", message: str | None = None,
             message_file: str | None = None, payload: dict | None = None, goal_id: str = "",
             allow_duplicate: str = "", builder_args: list | None = None, world: Path | None = None,
             mirror_peers: bool = True, dry_run: bool = False, in_reply_to: str = "",
             override_data_class: str = "", principal_bound: bool = False) -> int:
    builder_args = builder_args or []
    to_shape_src = os.environ.get("USER_EMAIL", "")

    if payload is not None:
        subject = subject or _subject_body_from_payload(payload)[0]
        body = _subject_body_from_payload(payload)[1]
        category = category or _category_from_payload(payload)
    else:
        if message_file:
            body = Path(message_file).read_text(encoding="utf-8", errors="replace") if Path(message_file).exists() else ""
        else:
            body = message or ""
    match_key, window_hours = _outreach_identity(payload)

    # 0. reply citation (). One rule covers BOTH entry paths: a reply
    # either supplies --in-reply-to (composed here) or already carries the
    # citation in its body (a pre-built payload). Neither = refuse. Enforcing it
    # here rather than in main() is deliberate — the payload path derives its
    # category after main() has run, so a main()-only check would leave exactly
    # the shape that can bypass the directive unguarded.
    if (category or "").strip().lower() == "reply":
        if in_reply_to.strip():
            citation = f"\n\n{REPLY_CITATION_PREFIX}{in_reply_to.strip()}"
            body += citation
            if payload is None:
                # Route the augmented text to the builder as an inline message so
                # the citation reaches the EMAIL too, not just the gate and the
                # ledger. message_file is dropped on purpose: its content is
                # already folded into body above, and leaving it set would make
                # the builder re-read the un-augmented file and win.
                message, message_file = body, None
        elif REPLY_CITATION_PREFIX not in body:
            _log("--category reply requires --in-reply-to '<what he asked, and when>'. "
                 "reply is an ALWAYS_SEND category, so the citation is the only thing "
                 "separating an answer he asked for from a re-send of a message the "
                 "routing gate refused (guard-4722). If this is not an answer to "
                 "something he asked, use a different category.")
            return RC_USAGE

    # 0b. outbound data-class gate (). BEFORE the routing gate and the outreach
    # ledger on purpose: both copy the text into a durable store (a re-route posts it to
    # the board, a suppressed duplicate ledgers its body fingerprint), so a match caught
    # after them has already been written. It runs under --dry-run too -- the verdict is
    # the point of a dry run -- and a dry run records nothing. The checker's own crash
    # fails OPEN and LOUD (guard-142, guard-3737): it must not take notification down.
    texts = [("subject", subject), ("body", body)]
    if payload is not None:
        texts += list(data_class.iter_strings(payload))
    try:
        verdict = data_class.check("notify-user", texts, override=override_data_class, record=not dry_run)
    except Exception as exc:
        _log(f"WARN: outbound data-class gate could not run ({type(exc).__name__}: {exc}) -- sending UNCHECKED.")
    else:
        for note in verdict.notes:
            print(note, file=sys.stderr)
        if verdict.decision == "refuse":
            print(verdict.message, file=sys.stderr)
            return RC_DATA_CLASS

    # 0c. recipient gate (, guard-3834). Before the routing gate on purpose: a refusal
    # there must leave a firing row for the ATTEMPT, and the routing gate would otherwise answer a
    # customer-addressed payload with "re-routed to the board". Only a pre-built payload can name a
    # recipient (the builder has no recipient field), so there is one call site. The import is lazy
    # and a crash fails OPEN and LOUD (guard-142, guard-5430): a missing or broken module must not
    # take notification down, and must never read as a refusal.
    if payload is not None:
        try:
            import outbound_recipient_gate as recipient_gate  # noqa: WPS433
            rverdict = recipient_gate.check_payload("notify-user", payload, record=not dry_run)
        except Exception as exc:
            _log(f"WARN: outbound recipient gate could not run ({type(exc).__name__}: {exc}) -- sending UNCHECKED.")
        else:
            for note in rverdict.notes:
                print(note, file=sys.stderr)
            if rverdict.decision == "refuse":
                print(rverdict.message, file=sys.stderr)
                return RC_RECIPIENT

    # 1. routing gate
    suppress, reason, destination = route_check(category, subject, body)
    if not dry_run:
        gate_log("notify-user-routing-gate", "block" if suppress else "pass", category, subject)
    if suppress:
        # The verdict is stated BEFORE anything is posted or sent (), and --dry-run
        # reaches it too, so a caller can read the answer without dispatching.
        _log(f"ROUTING VERDICT: SUPPRESS ({reason}) -> destination: {destination or 'findings board'}")
        if principal_bound and single_agent_deployment(world):
            # The caller declared this message principal-bound, and the roster lists one agent, so
            # the findings board has no other reader: the suppression's premise does not hold.
            _log("single-agent deployment and --principal-bound: a findings-board re-route reaches "
                 "no other agent -> sending instead")
            if not dry_run:
                gate_log("notify-user-routing-gate-principal-bound", "pass", category, subject)
            suppress = False
        else:
            _log("To reach the owner anyway: category decision-needed (an open decision) or reply "
                 "(answering what he asked); on a single-agent deployment, --principal-bound.")
    if suppress:
        ok = reroute_to_board(subject, body, category, reason) if not dry_run else True
        _log(f"SUPPRESSED by routing gate ({reason}) -> re-routed to {destination or 'findings board'}"
             + ("" if ok else " [board post FAILED -- file a goal so this is not lost]"))
        return RC_ROUTED

    # 1b. approval-request gate (, grant-036). AFTER the routing gate on purpose: whatever
    # the routing gate suppressed never reaches the owner and is already re-routed to the board, so
    # refusing it here would only discard that copy. It runs under --dry-run too -- the verdict is the
    # point of a dry run -- and a dry run records nothing. Lazy import, and a crash fails OPEN and LOUD
    # (guard-142): a broken module must not take notification down, and must never read as a refusal.
    try:
        import notification_approval_gate as approval_gate  # noqa: WPS433
        averdict = approval_gate.check(category, subject, body, agent=agent, record=not dry_run)
    except Exception as exc:
        _log(f"WARN: approval-request gate could not run ({type(exc).__name__}: {exc}) -- sending UNCHECKED.")
    else:
        for note in averdict.notes:
            print(note, file=sys.stderr)
        if averdict.decision == "refuse":
            print(averdict.message, file=sys.stderr)
            return RC_APPROVAL

    # 2. prior outreach
    hits = outreach.find_prior(subject, body, category, world=world, match_key=match_key,
                               window_hours=window_hours)
    if not dry_run:
        gate_log("notify-user-outreach-gate", "block" if (hits and not allow_duplicate) else "pass", category, subject)
    if hits and not allow_duplicate:
        _log(f"DUPLICATE: the user was already contacted about this topic ({len(hits)} prior within "
             f"{int(outreach.window_for(category, window_hours).total_seconds() // 3600)}h):")
        for h in hits[:8]:
            _log(f"  - {h['ts']}  {h.get('env') or '-'}/{h.get('agent') or '-'}  [{h.get('category') or '-'}]  "
                 f"{(h.get('subject') or '')[:90]}  ({h['why']}; {h.get('source') or 'ledger'} {h.get('id')})")
        _log("Not sent. Does your message ADD anything he has not been told? If yes: say what is new, "
             "reference the earlier note, and re-run with --allow-duplicate '<what is new>'.")
        if not dry_run:
            rec = outreach.build_record(agent=agent, category=category, subject=subject, body=body, goal_id=goal_id,
                                        transport="none", rc=RC_DUP, to=to_shape_src,
                                        suppressed_duplicate_of=str(hits[0].get("id") or "unknown"),
                                        match_key=match_key)
            outreach._append(outreach.ledger_path(world), rec)
        return RC_DUP
    if hits and allow_duplicate:
        _log(f"duplicate ALLOWED by override: {allow_duplicate}")

    # 3. payload
    if payload is None:
        payload, rc, err = build_payload(agent, category, subject, message, message_file, builder_args)
        if payload is None:
            _log(f"payload builder refused (rc={rc}): {err}")
            return RC_USAGE

    # 3b. email subject -- after every gate, so none of them sees the per-send ref
    ref = conversation_ref()
    payload = compose_email_subject(payload, category, ref)
    payload.pop(OUTREACH_FIELD, None)   # read above (a copy: the caller's dict is untouched); no transport sees it

    if dry_run:
        print(json.dumps({"would_send": True, "category": category, "subject": subject,
                          "email_subject": payload.get("ErrorFrom") or payload.get("InfoType") or "",
                          "transport": str(transport_path(world)), "payload_keys": sorted(payload)}))
        return RC_SENT

    # 4. transport
    rc, note = run_transport(payload, world=world, env_extra={
        "NOTIFY_CATEGORY": category or "", "NOTIFY_GOAL_ID": goal_id or "", "NOTIFY_AGENT": agent or ""})
    if rc == RC_NO_TRANSPORT:
        _log(note + " -- fall back to a pending question / participant goal (notify-user Step 4)")
        return rc
    if rc != RC_SENT:
        _log(note)
        # Ledger the FAILURE too (2026-09-02). Until now only successes and
        # duplicates were recorded, so a refused delivery left no trace and a
        # census of the ledger could not tell "sent" from "never arrived" --
        # which is exactly how a day of statusCode-403 refusals (the 2026-09-01
        # recipient allowlist vs the user's own address) read as 25 sent emails.
        # The row is marked delivery_failed so find_prior never treats it as
        # prior outreach. Best-effort: a ledger write must not mask the rc.
        try:
            rec = outreach.build_record(agent=agent, category=category, subject=subject, body=body,
                                        goal_id=goal_id, transport=transport_path(world).name, rc=rc,
                                        to=to_shape_src, override_reason=allow_duplicate,
                                        match_key=match_key)
            rec["delivery_failed"] = True
            rec["transport_note"] = note
            rec["conversation_ref"] = ref
            outreach._append(outreach.ledger_path(world), rec)
        except Exception as exc:  # noqa: BLE001
            _log(f"ledger write for the failed send skipped: {exc}")
        return rc

    # 5. record + mirror
    try:
        rec = outreach.build_record(agent=agent, category=category, subject=subject, body=body, goal_id=goal_id,
                                    transport=transport_path(world).name, rc=0, to=to_shape_src,
                                    override_reason=allow_duplicate, match_key=match_key)
        rec["conversation_ref"] = ref
        outreach._append(outreach.ledger_path(world), rec)
        if mirror_peers:
            # Capture the per-peer result. mirror_to_peers COMPUTES a
            # [{"peer","rc"}] list and returns it; discarding that return made a
            # silently-skipped unroutable peer (rc=3) indistinguishable from a
            # delivering one, which is why "outreach never reaches a peer" went
            # unnoticed across 12,077 board posts (). Measured
            # 2026-08-27 on this box: all 4 registered peers returned rc=3.
            # Log-only and best-effort by design -- the mirror must never affect
            # the send's exit code (notification_outreach.mirror_to_peers docstring).
            mirror = outreach.mirror_to_peers(rec)
            if mirror:
                _log("mirror: " + " ".join(
                    f"{m.get('peer')}=rc{m.get('rc')}" for m in mirror))
            else:
                _log("mirror: no peer attempted (no registry entries, "
                     "missing peer-board-post.sh, or bash helper unavailable)")
    except Exception as exc:
        _log(f"WARN: ledger record failed ({exc}) -- the notification WAS sent")
    return RC_SENT


# notify-sent-record.py makes up to 2 + N wm calls of 60 s each; this cap sits above the
# usual case, and a timeout is reported as UNKNOWN, never as NOT WRITTEN, because the
# notification_log row may already be in (a by-hand re-run would then double it).
RECORD_TIMEOUT = 300
RECORD_FALLBACK = "run notify-sent-record.sh with the same arguments alone"


def record_sent(category: str, subject: str, message: str | None, message_file: str | None,
                run=None) -> str:
    """Run notify-sent-record.sh for a send that returned rc 0; returns the `record:` line.

    Never raises and never touches the send's exit code (notify-user Step 2)."""
    run = run or subprocess.run
    args = ["--category", category, "--subject", subject]
    args += ["--message-file", message_file] if message_file else ["--message", message or ""]
    try:
        p = run(_bash_argv(str(HERE / "notify-sent-record.sh"), *args),
                capture_output=True, text=True, timeout=RECORD_TIMEOUT)
    except subprocess.TimeoutExpired:
        return (f"record: UNKNOWN (timed out after {RECORD_TIMEOUT}s; the rows may be partly written) "
                f"-- check wm-read.sh notification_log, then {RECORD_FALLBACK} if the row is missing")
    except Exception as exc:  # noqa: BLE001
        return f"record: NOT WRITTEN (could not start: {type(exc).__name__}: {exc}) -- {RECORD_FALLBACK}"
    out = " ".join((p.stdout or "").split())
    if p.returncode != 0:
        why = out or " ".join((p.stderr or "").split())[-300:] or "no output"
        return f"record: NOT WRITTEN (rc {p.returncode}: {why}) -- {RECORD_FALLBACK}"
    return f"record: written {out or '(no output)'}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--category", default="")
    ap.add_argument("--subject", default="")
    ap.add_argument("--message", default=None)
    ap.add_argument("--message-file", default=None)
    ap.add_argument("--payload-stdin", action="store_true",
                    help="stdin carries an already-built payload JSON (from notify-build-payload.py); "
                         "subject/body/category are derived from it")
    ap.add_argument("--goal-id", default="")
    ap.add_argument("--in-reply-to", default="",
                    help="REQUIRED with --category reply: what the user asked, and when "
                         "(e.g. \"your 2026-08-15 email 'send me an email with exact "
                         "instructions'\"). Appended to the message body, so it reaches him, "
                         "the routing gate and the outreach ledger.")
    ap.add_argument("--allow-duplicate", default=os.environ.get("EMAIL_SEND_ALLOW_DUPLICATE", ""),
                    help="send even if prior outreach exists; state WHAT IS NEW (recorded)")
    ap.add_argument("--builder-arg", action="append", default=[],
                    help="extra flag passed through to notify-build-payload.py (repeatable), e.g. "
                         "--builder-arg=--disproof-probe --builder-arg='<cmd>'")
    ap.add_argument("--override-data-class", default="",
                    help="send despite a data-class match: the justification that it is a FALSE POSITIVE "
                         "(not the owner's address / a credential); recorded in the override ledger")
    ap.add_argument("--principal-bound", action="store_true",
                    help="this message is for the owner and cannot wait for a fleet agent; on a "
                         "single-agent deployment a routing-gate SUPPRESS is sent instead of "
                         "re-routed to a findings board nobody else reads (no effect elsewhere)")
    ap.add_argument("--record-sent", action="store_true",
                    help="on rc 0, also write the per-agent WM rows (notify-sent-record.sh, same "
                         "arguments); reported on stderr as 'record: ...', never changes the exit code")
    ap.add_argument("--no-mirror-peers", action="store_true")
    ap.add_argument("--world", default="", help="override world dir (tests)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not args.agent:
        _log("--agent (or MIND_AGENT) is required -- every notification identifies its sender")
        return RC_USAGE
    payload = None
    if args.payload_stdin:
        try:
            payload = json.load(sys.stdin)
        except Exception as exc:
            _log(f"--payload-stdin: invalid JSON: {exc}")
            return RC_USAGE
    elif not args.category or not args.subject or (args.message is None and not args.message_file):
        _log("need --category, --subject and --message/--message-file (or --payload-stdin)")
        return RC_USAGE

    rc = dispatch(agent=args.agent, category=args.category, subject=args.subject, message=args.message,
                  message_file=args.message_file, payload=payload, goal_id=args.goal_id,
                  allow_duplicate=args.allow_duplicate, builder_args=args.builder_arg,
                  world=Path(args.world) if args.world else None,
                  mirror_peers=not args.no_mirror_peers, dry_run=args.dry_run,
                  in_reply_to=args.in_reply_to, override_data_class=args.override_data_class,
                  principal_bound=args.principal_bound)
    if args.record_sent and rc == RC_SENT:
        if args.dry_run:
            _log("record: not run (--dry-run sends nothing)")
        elif args.payload_stdin:
            _log("record: not run (--payload-stdin carries no --message)")
        else:
            # Said before the record, which may take minutes: a cut-off call must still
            # show that the mail went, so it is never sent twice (review of PR 797).
            _log(f"sent (rc 0); recording, up to {RECORD_TIMEOUT}s -- if this call is cut off now, "
                 "do not send again")
            _log(record_sent(args.category, args.subject, args.message, args.message_file))
    return rc


if __name__ == "__main__":
    sys.exit(main())
