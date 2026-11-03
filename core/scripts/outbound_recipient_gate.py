#!/usr/bin/env python3
"""outbound_recipient_gate.py -- who the fleet may write to (, guard-3834).

WHY IT EXISTS. guard-3834 is the owner's standing directive: never contact a customer, a
prospect or a signup of a product without asking him first and getting an explicit yes. It
has no expiry and a fixed product does not lift it. It was honor-system: nothing looked at
the recipient of an outbound message, so the only defence was an agent remembering the rule
at the moment it composed a send. This module is the check at that moment.

THE POLICY IS DEFAULT-DENY ON THE RECIPIENT. An address is allowed when it is one of:
  * the owner's or the fleet's own: every address in USER_EMAIL, NOTIFY_RECIPIENTS and
    AGENTS_GROUP_EMAIL (the environment first, then .env.local through the framework's own
    parser -- tool shells do not auto-source it), or
  * one the owner has approved, recorded in the world's registry
    world/config/approved-recipients.yaml.
Everything else is refused. A recipient that cannot be read off the message at all is
refused too (it cannot be checked). The module names no recipient, no domain of a
deployment and no product: the owner's side comes from the environment, the approved side
from the registry.

THE REGISTRY IS THE SATISFACTION PATH (guard-5488). A gate that refuses on an unmet
precondition needs a way to meet it, or it refuses forever. The precondition here is "the
owner said yes". When he does, record it and send again:

    recipients:
      - address: someone@example.org         # exactly one of address / domain
        approved_by: "<his words and where: an email id, a board message id, a date>"
        valid_to: 2026-12-01                 # optional; the approval lapses after that day

An entry with no `approved_by` is not honored, so a bare address cannot be added without
saying whose decision it is. A `domain:` entry approves every address at exactly that domain
(no subdomains); a consumer mail provider's domain is refused as a domain entry, because
approving it approves every customer on it. The registry is agent-editable by design, so
this gate stops the unreasoned send; it does not stop a deliberate one made in two steps. The
edit is dated, cited and visible in the world's change history, which is what makes a
deliberate one auditable. The refusal text does not name this route on purpose (guard-5502,
guard-5593): a refusal that ends with its own exception is read as a procedure. The route
is documented here, in the registry header and in gates.yaml.

THREE VERDICTS, NEVER TWO (guard-5287). allow / refuse / unavailable. A registry that is
absent, empty or unreadable leaves only the owner/fleet set, so a foreign recipient is still
REFUSED: absence of authorization is a denial, and an absent file is a legitimate empty. The
gate's OWN failure is the other bias: when no owner or fleet address is configured anywhere
and the registry names none, the allowlist cannot be built, so the verdict is `unavailable`
and the caller sends unchecked after a loud WARN and a fail_open firing row. An internal error
is `unavailable` too (guard-142, guard-3737). The two are pinned DISTINCT by a paired test.

SEAMS (where this runs). One: notify_dispatch.py, in-process, after the payload exists and
before the transport. A payload's `RecipientEmail` is the one field the mail service honors
as a recipient, and email-send.sh re-enters the dispatcher, so every dispatched send is
covered. Exit 8. A second seam, on the PreToolUse[Bash] hook for a mail command typed
directly, was designed and deliberately NOT built (g-306-572 unit 6): one box's session
transcripts held no such command, the mail services refuse by recipient domain, and a defect
in that hook would break every Bash call. It is relayed to g-115-11854 (the mailer-log
reconcile) rather than built here.

KNOWN LIMITS, stated so a clean verdict is not over-read. A send that does not pass through
the dispatcher: a mail command typed into Bash, a script run from Bash that calls a mail
service itself, an SDK call inside an interpreter, a service invoked from another host, a
waiver that skips the dispatcher (NOTIFY_DISPATCHED=1, EMAIL_SEND_ALLOW_DIRECT), a channel that
is not mail (a chat message, a web form, a webhook), an address spelled so it does not match
(obfuscated, URL-encoded, a quoted local part), a single string that holds one readable
address beside other text with an `@` in it (judged on the readable address only), and a
product path that sends on its own (the owner's approval queue is gated by his click, outside
this gate). The mail service has its own recipient-domain allowlist; this gate is
address-level and stricter, not a replacement for it. Rows carry counts and shaped addresses
(first character, then ***), never a full address.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

GATE_ID = "outbound-recipient-gate"
REGISTRY_REL = ("config", "approved-recipients.yaml")
REFUSAL_RC = 8      # 0 allow, 1 crash, 2 argparse, 8 refused (guard-5430: a block must not look like a crash)
BASELINE_ENV_KEYS = ("USER_EMAIL", "NOTIFY_RECIPIENTS", "AGENTS_GROUP_EMAIL")
PAYLOAD_RECIPIENT_KEYS = ("RecipientEmail",)
RULE_REF = "guard-3834"

# Approving one of these as a DOMAIN would approve every customer on it. An address on one
# can still be approved by its full address.
PUBLIC_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "yahoo.com", "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
    "protonmail.com", "gmx.com", "gmx.net", "mail.com", "yandex.com", "zoho.com",
})

# Every quantifier is bounded, so one failed attempt costs a constant and the scan is linear in the
# text. Unbounded ones made a long run of local-part characters quadratic, and a command can carry a
# heredoc of tens of kilobytes. A local part over 64 characters is not an address a mail service
# accepts; the scan reads its last 64, which is then not on any list (refused, never missed).
_ADDR_RE = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63}){1,8}")
_DOMAIN_RE = re.compile(r"^[a-z0-9\-]+(?:\.[a-z0-9\-]+)+$")
_MAX_SHAPES_SHOWN = 5


@dataclass
class Policy:
    exact: dict = field(default_factory=dict)       # normalized address -> why it is allowed
    domains: dict = field(default_factory=dict)     # normalized domain  -> why it is allowed
    baseline: int = 0                               # how many addresses the environment supplied
    registry: str = "absent"                        # absent | ok | unreadable
    problems: list = field(default_factory=list)    # registry entries skipped, named

    def allows(self, addr):
        a = normalize(addr)
        return a in self.exact or a.rpartition("@")[2] in self.domains


@dataclass
class Verdict:
    decision: str                                   # allow | refuse | unavailable
    message: str = ""                               # refusal text for the caller (refuse only)
    notes: list = field(default_factory=list)       # WARN lines: why unavailable, what the registry skipped
    path: str = ""                                  # the branch taken (one label per branch, guard-502)
    recipients: int = 0
    foreign: list = field(default_factory=list)     # shaped, never full
    opaque: list = field(default_factory=list)      # why a recipient could not be read


def normalize(addr):
    a = (addr or "").strip().lower()
    local, _, dom = a.rpartition("@")
    return f"{local}@{dom.rstrip('.')}"


def shape(addr):
    """o***@e***.com: the first character of the local part and of the domain, then the last
    label. Enough to tell two recipients apart in a log; not enough to write to anyone."""
    local, sep, dom = (addr or "").partition("@")
    labels = dom.rstrip(".").split(".")
    if not sep or not local or len(labels) < 2 or not labels[0]:
        return "<malformed>"
    return f"{local[0]}***@{labels[0][0]}***.{labels[-1]}"


def addresses_in(text):
    """Every address in the text, normalized, in order, once each."""
    seen, out = set(), []
    for m in _ADDR_RE.finditer(text or ""):
        a = normalize(m.group(0))
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def _scan_value(value, depth=0):
    """(addresses, unreadable) for one recipient field's value: the addresses it holds, and how
    many non-empty leaf values held none. A recipient the scan cannot read (a non-ASCII domain, a
    word, an address spelled out) is not "no recipient": the service may still read it."""
    if depth > 4:
        return [], 1
    if isinstance(value, str):
        found = addresses_in(value)
        return found, (0 if found or not value.strip() else 1)
    if isinstance(value, (list, tuple)):
        parts = [_scan_value(v, depth + 1) for v in value]
    elif isinstance(value, dict):
        parts = [_scan_value(v, depth + 1) for v in value.values()]
    elif value is None or isinstance(value, bool):
        return [], 0
    else:
        return [], 1
    return [a for p in parts for a in p[0]], sum(p[1] for p in parts)


def recipients_in_payload(payload):
    """(addresses, unreadable_reasons) a payload names as recipients. Only PAYLOAD_RECIPIENT_KEYS
    count: an address in a title, a body or a sender field is text, not a recipient."""
    if not isinstance(payload, dict):
        return [], []
    seen, out, reasons = set(), [], []
    for key in PAYLOAD_RECIPIENT_KEYS:
        found, unreadable = _scan_value(payload.get(key))
        for a in found:
            if a not in seen:
                seen.add(a)
                out.append(a)
        if unreadable:
            reasons.append(f"{key} holds {unreadable} value(s) that are not a readable address")
    return out, reasons


def _env_value(key):
    """The ENVIRONMENT first -- even when empty, which means "deliberately none" -- then
    .env.local. Never raises."""
    if key in os.environ:
        return os.environ[key]
    try:
        import env as _env      # core/scripts/env.py -- the one .env.local parser
        return _env.parse_local().get(key) or ""
    except Exception:
        return ""


def _valid_to(value):
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        try:
            return _dt.date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def parse_registry(raw, today=None):
    """(exact, domains, problems) from the loaded registry mapping. NEVER raises.

    A malformed or expired entry is skipped and NAMED in `problems`; the entries around it
    stay honored. A registry with no `recipients` key is empty, not broken."""
    exact, domains, problems = {}, {}, []
    today = today or _dt.date.today()
    try:
        entries = raw.get("recipients") if isinstance(raw, dict) else None
        if entries is None:
            return exact, domains, problems
        if not isinstance(entries, list):
            return exact, domains, ["recipients is not a list"]
        for i, e in enumerate(entries, 1):
            if not isinstance(e, dict):
                problems.append(f"entry {i} skipped: not a mapping")
                continue
            approved_by = e.get("approved_by")
            if not isinstance(approved_by, str) or not approved_by.strip():
                problems.append(f"entry {i} skipped: no approved_by (whose decision it is)")
                continue
            has_a, has_d = e.get("address") is not None, e.get("domain") is not None
            if has_a == has_d:
                problems.append(f"entry {i} skipped: needs exactly one of address / domain")
                continue
            if e.get("valid_to") is not None:
                end = _valid_to(e.get("valid_to"))
                if end is None:
                    problems.append(f"entry {i} skipped: valid_to is not a date")
                    continue
                if end < today:
                    problems.append(f"entry {i} skipped: expired {end.isoformat()}")
                    continue
            why = f"registry: {approved_by.strip()[:120]}"
            if has_a:
                found = addresses_in(str(e["address"]))
                if len(found) != 1:
                    problems.append(f"entry {i} skipped: address does not hold exactly one address")
                    continue
                exact.setdefault(found[0], why)
            else:
                dom = str(e["domain"]).strip().lower().lstrip("@").rstrip(".")
                if not _DOMAIN_RE.match(dom):
                    problems.append(f"entry {i} skipped: domain is not a bare domain")
                    continue
                if dom in PUBLIC_MAIL_DOMAINS:
                    problems.append(f"entry {i} skipped: a consumer mail provider cannot be approved as a domain")
                    continue
                domains.setdefault(dom, why)
    except Exception as exc:    # a registry must never take the gate down
        problems.append(f"registry could not be read ({type(exc).__name__})")
    return exact, domains, problems


def default_registry_path():
    from _paths import WORLD_DIR
    return Path(WORLD_DIR).joinpath(*REGISTRY_REL)


def load_policy(registry_path=None, today=None):
    """The allowlist as this box sees it. Never raises. The registry is read straight from
    the local file (not through the storage backend): a registry that exists only in remote
    storage is, on a box that has not materialised it, EMPTY -- and empty refuses a foreign
    recipient, so the cost of that gap is a refused approved recipient, never a missed one."""
    pol = Policy()
    for key in BASELINE_ENV_KEYS:
        for a in addresses_in(_env_value(key)):
            pol.exact.setdefault(a, f"env: {key}")
    pol.baseline = len(pol.exact)
    try:
        path = Path(registry_path) if registry_path else default_registry_path()
        if not path.exists():
            return pol
        import yaml
        raw = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        pol.registry = "unreadable"
        pol.problems.append(f"approved-recipients registry unreadable ({type(exc).__name__}); only the owner/fleet set applies")
        return pol
    pol.registry = "ok"
    exact, domains, problems = parse_registry(raw, today=today)
    for a, why in exact.items():
        pol.exact.setdefault(a, why)
    pol.domains.update(domains)
    pol.problems.extend(problems)
    return pol


def evaluate(addresses, policy, opaque=()):
    """The verdict for these recipients under this policy. Pure: no I/O, no telemetry."""
    notes = [f"[outbound-recipient-gate] WARN: registry: {p}" for p in policy.problems]
    if not addresses and not opaque:
        return Verdict("allow", notes=notes, path="no_recipient")
    if not policy.exact and not policy.domains:
        return Verdict(
            "unavailable", path="no_allowlist", recipients=len(addresses), notes=notes + [
                "[outbound-recipient-gate] WARN: no owner or fleet address is configured here "
                f"({', '.join(BASELINE_ENV_KEYS)} are all empty) and the approved-recipients registry names "
                "none, so the allowlist cannot be built -- sending UNCHECKED."])
    foreign = [shape(a) for a in addresses if not policy.allows(a)]
    if foreign or opaque:
        lines = []
        if foreign:
            shown = ", ".join(foreign[:_MAX_SHAPES_SHOWN])
            more = f" (+{len(foreign) - _MAX_SHAPES_SHOWN} more)" if len(foreign) > _MAX_SHAPES_SHOWN else ""
            lines.append(f"[outbound-recipient-gate] REFUSED: {len(foreign)} recipient(s) outside the owner/fleet set "
                         f"and the approved list: {shown}{more}.")
            lines.append(f"{RULE_REF}: contacting a customer, prospect or signup needs the owner's explicit yes first. "
                         "Not sent. Ask him and wait for his answer.")
        if opaque:
            lines.append("[outbound-recipient-gate] REFUSED: " + "; ".join(opaque) +
                         ". A recipient that cannot be read cannot be checked. Not sent. Name each recipient "
                         "as a plain address.")
        if policy.registry == "unreadable":
            lines.append("(The approved-recipients registry could not be read on this box, so only the owner/fleet "
                         "set applied. Report that rather than retrying.)")
        return Verdict("refuse", message="\n".join(lines), notes=notes,
                       path="opaque_recipient" if opaque and not foreign else "foreign_recipient",
                       recipients=len(addresses), foreign=foreign, opaque=list(opaque))
    return Verdict("allow", notes=notes, path="all_allowed", recipients=len(addresses))


def _telemetry(verdict, surface, policy=None, error=None):
    """One gate-firings row for EVERY verdict, the clean ones included: a gate wrapped in a
    fail-open handler is indistinguishable from an inert one unless the call itself leaves a
    trace (guard-3737, guard-3385). Counts and shaped addresses only. Best-effort, never raises."""
    try:
        import _gate_log
        _gate_log.log(
            GATE_ID, {"allow": "noop", "refuse": "block", "unavailable": "fail_open"}[verdict.decision],
            caller=surface, trigger_matched=verdict.path or None, gate_error=error,
            extra={"surface": surface, "decision_path": verdict.path, "recipients": verdict.recipients,
                   "foreign": verdict.foreign[:_MAX_SHAPES_SHOWN], "opaque": len(verdict.opaque),
                   "baseline": getattr(policy, "baseline", None), "registry": getattr(policy, "registry", None),
                   "registry_problems": len(getattr(policy, "problems", []) or [])})
    except Exception:
        pass


def _judge(surface, addresses, opaque, record, policy):
    try:
        pol = policy if policy is not None else load_policy()
        verdict = evaluate(addresses, pol, opaque)
    except Exception as exc:
        verdict = Verdict("unavailable", path="internal_error", notes=[
            f"[outbound-recipient-gate] WARN: the gate could not run ({type(exc).__name__}: {exc}) -- sending UNCHECKED."])
        if record:
            _telemetry(verdict, surface, None, error=f"{type(exc).__name__}: {exc}"[:300])
        return verdict
    if record:
        _telemetry(verdict, surface, pol, error=verdict.path if verdict.decision == "unavailable" else None)
    return verdict


def check_payload(surface, payload, *, record=True, policy=None):
    """Judge a notification payload's recipients. Never raises."""
    try:
        addresses, unreadable = recipients_in_payload(payload)
    except Exception as exc:
        verdict = Verdict("unavailable", path="internal_error", notes=[
            f"[outbound-recipient-gate] WARN: the gate could not run ({type(exc).__name__}: {exc}) -- sending UNCHECKED."])
        if record:
            _telemetry(verdict, surface, None, error=f"{type(exc).__name__}: {exc}"[:300])
        return verdict
    return _judge(surface, addresses, unreadable, record, policy)


def check_addresses(surface, addresses, *, record=True, policy=None):
    """Judge a plain list of addresses. Never raises."""
    return _judge(surface, [normalize(a) for a in addresses if a], (), record, policy)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Judge outbound recipients against the owner/fleet set and the approved list.")
    ap.add_argument("--surface", default="cli")
    ap.add_argument("--address", action="append", default=[], help="an address to judge (repeatable)")
    ap.add_argument("--payload-stdin", action="store_true", help="stdin carries a notification payload JSON")
    ap.add_argument("--no-record", action="store_true", help="leave no firing row (a probe)")
    args = ap.parse_args(argv)
    try:
        record = not args.no_record
        if args.payload_stdin:
            verdict = check_payload(args.surface, json.load(sys.stdin), record=record)
        else:
            verdict = check_addresses(args.surface, args.address, record=record)
    except Exception as exc:    # the CLI must not turn its own crash into a refusal (guard-5430)
        print(f"[outbound-recipient-gate] WARN: the gate could not run ({type(exc).__name__}: {exc}) -- not judged.",
              file=sys.stderr)
        return 0
    for note in verdict.notes:
        print(note, file=sys.stderr)
    if verdict.decision == "refuse":
        print(verdict.message, file=sys.stderr)
        return REFUSAL_RC
    print(verdict.decision)
    return 0


if __name__ == "__main__":
    sys.exit(main())
