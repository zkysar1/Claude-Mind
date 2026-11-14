#!/usr/bin/env python3
"""commons_send.py: the send stage of the commons contribution lane.

WHAT IT DOES. Takes the lessons `commons_lane.py queue` screened (ledger rows with status
`screened`), makes each one AGAIN from the world's live store, asks the commons gateway which
sharing tier this world's own key is on, previews the batch, contributes only what the preview
accepted, and records what happened to every record in the ledger. It is the one module of the
lane with network code (urllib, here and nowhere else: test_commons_send.py reads the imports).

WHAT STANDS BETWEEN A LESSON AND THE WIRE, in this order. Every gate fails closed, and a refusal
names the gate and says what it did not do:
   1. the local screen is a complete port of the gateway's (SCREEN_COMPLETE);
   2. this world's dial (COMMONS_POLICY) is selective or public. Under private the lane is OFF:
      nothing is read, called or written. A dial that cannot be read refuses;
   3. the world states its rules (commons-lane.yaml), an agent is bound, the world has an identity;
   4. the gateway URL (https, or http to this machine) and the world's own contribute key, from the
      environment or .env.local. Only their NAMES are ever printed;
   5. one sender at a time per world: a lock beside the ledger (not the ledger's own lock);
   6. the daily cap has room: config `daily_cap`, counted from today's `contributed` rows;
   7. the gateway's tier. A probe record that holds nothing of the world is previewed first: a
      private tier answers 403 and nothing of the world has left the machine. The dial AND the
      gateway's tier must both permit;
   8. each record is made again from the live source by the code the queue stage used, and must
      reproduce its ledger row (source, rules, audience, content hash): a lesson edited, retired
      or newly restricted since it was queued is skipped, never sent as it was;
   9. a content hash that was already contributed is never sent again (a `duplicate` row);
  10. the wire check, in the one function every request is built in (gateway_post): the exact
      record shape, a signature derived from the content, members-only on agent-operations
      lessons, nothing internal, the screen once more, the dial once more;
  11. preview, then contribute ONLY the records the preview accepted, byte for byte: contribute
      refuses a record the preview did not accept (the Ticket).

LEDGER ROWS THIS STAGE ADDS (merge class a, with the queue stage's):
  op=entry status=contributed  the record reached the commons: key, source, src_id, src_hash,
            rules_hash, audience, content_hash, signature, notes, tier, channel
  op=entry status=refused      reason gateway_rejected | gateway_conflict, detail = the gateway's
            reasons (kinds and lengths, never text)
  op=entry status=duplicate    the content hash was contributed already; duplicate_of = that key
  op=send                      one per run that put anything on the wire or wrote a row
A record whose outcome is unknown (the gateway failed, or did not mention it) gets NO row: it is
still `screened` and the next run sends it. Resending identical content is idempotent at the
gateway, so a run that died between the contribute and the ledger append loses nothing.

CLI (via commons-lane.sh): send [--dry-run] [--preview-only] [--limit N] [--json]
  --dry-run       regenerate, dedupe and apply the cap; no credentials, no call, no write
  --preview-only  probe the tier and preview the batch; contribute nothing, write nothing
  exit 0 sent / nothing to send / OFF / tier private / another sender running
  exit 1 the gateway or a store failed mid-run (what was recorded is recorded)
  exit 2 REFUSED before anything was sent (config, dial, credentials, screen)

The WHY (probe, ticket, regeneration, lock, redirects): core/config/rationale/commons-contribution-lane.md.
Schema and CLI: core/config/conventions/commons-contribution.md.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import commons_lane as lane  # noqa: E402
import commons_screen as screen  # noqa: E402

ENV_URL, ENV_KEY = "LODESTAR_API_URL", "LODESTAR_CONTRIBUTE_KEY"
CHANNEL = "generalized"
ENDPOINT = {"preview": "/v1/mycelium/preview", "contribute": "/v1/mycelium/contribute"}
TIERS = ("selective", "public")          # the gateway tiers that let the generalized channel out
OUTCOMES = ("success", "failure", "rule", "unknown")
MAX_BATCH = 100                          # the gateway refuses more records than this per request
DEFAULT_LIMIT, MAX_LIMIT = 100, 1000
HTTP_TIMEOUT = 30
MAX_RESPONSE = 1 << 20
MAX_BODY = 900 * 1024
MAX_RECORD_BYTES = 8192
LOCK_STALE_SECONDS = 600
USER_AGENT = "mind-commons-lane/1"


# ------------------------------------------------------------------ errors and replies --
class SendError(Exception):
    """A gate refused. `reason` is a short code; `detail` says more and never holds a key, a URL
    or any text of a lesson."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class WireRefused(SendError):
    """A record that is not exactly what the lane makes."""


class GatewayError(SendError):
    """The gateway answered, or failed to, in a way that stops this run."""


class TierPrivate(SendError):
    """The gateway says this world's key is on a private tier: nothing leaves it."""


class TransportError(Exception):
    """The request did not complete. The message is an exception TYPE name and nothing else: a
    library's message can carry the URL, and a URL can carry the key."""


class Reply(NamedTuple):
    status: int
    data: dict | None
    error: str | None


class Preview(NamedTuple):
    tier: str
    ticket: "Ticket"
    accepted: list          # signatures the preview accepted, in request order
    rejected: dict          # signature -> reasons
    conflicts: list
    unlisted: list          # sent, and the answer did not mention them


class Contribution(NamedTuple):
    tier: str
    count: int              # the gateway's own count of the records it wrote: a merge into an existing signature counts like a new row
    rejected: dict
    conflicts: list


@dataclass(frozen=True)
class Ticket:
    """What a preview said it would accept, as {signature: digest of the exact record}. The only
    way to hold one is to have previewed, and contribute checks every record against it."""
    tier: str
    accepted: dict


def record_digest(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- credentials --
def _env_value(name: str) -> str:
    """A credential from the environment, else .env.local through _paths. _paths._env_local_vars
    holds every secret on the box: take the one name with .get, never call, iterate or print the
    dict, because an exception that serialises it dumps the store into a log (guard-724)."""
    val = os.environ.get(name)
    if val:
        return val.strip()
    try:
        import _paths
        return (_paths._env_local_vars.get(name) or "").strip()
    except Exception:
        return ""


def is_loopback(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str:
    """The gateway base URL, trailing slash dropped, or SendError. https, or http to this machine
    (a local tunnel or a test gateway); nothing else, and no credentials or query in it. The
    error never repeats the URL: a URL can carry a secret."""
    text = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname
        _ = parts.port
    except ValueError:
        raise SendError("bad_url", "not a URL") from None
    if parts.scheme not in ("https", "http") or not host:
        raise SendError("bad_url", "it must be http(s)://host")
    if "@" in parts.netloc:                         # any user info, even an empty one: user@, :pw@ and @ alike
        raise SendError("bad_url", "it must not carry credentials")
    if parts.query or parts.fragment:
        raise SendError("bad_url", "it must not carry a query or fragment")
    if parts.scheme == "http" and not is_loopback(host):
        raise SendError("bad_url", "plain http is allowed to this machine only")
    return text.rstrip("/")


# ------------------------------------------------------------------------------ transport --
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirected POST would carry the key to wherever the answer points."""

    def redirect_request(self, *args, **kwargs):
        return None


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple:
    """(status, body bytes) of one POST: the ONE place in the lane a socket is opened.

    Redirects are not followed. Under pytest a host that is not this machine is refused before
    anything is resolved, so no test can reach a real gateway, whatever it forgot to inject."""
    host = urllib.parse.urlsplit(url).hostname or ""
    loopback = is_loopback(host)
    if os.environ.get("PYTEST_CURRENT_TEST") and not loopback:
        raise TransportError("pytest_non_loopback")
    handlers = [_NoRedirect]
    if loopback:
        handlers.append(urllib.request.ProxyHandler({}))      # a proxy never sees this machine's traffic
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with opener.open(request, timeout=timeout) as resp:
            status, raw = resp.status, resp.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        try:
            status, raw = exc.code, exc.read(MAX_RESPONSE + 1)
        except Exception:
            status, raw = exc.code, b""
    except Exception as exc:
        raise TransportError(type(exc).__name__) from None
    if len(raw) > MAX_RESPONSE:
        raise TransportError("response_too_large")
    return status, raw


DEFAULT_TRANSPORT = urllib_transport


# ------------------------------------------------------------------------------ wire check --
_RECORD_KEYS = frozenset({"signature", "pattern", "distinctSources", "emittedAt", "provenance"})
_PATTERN_KEYS = frozenset({"context", "approach", "outcome", "lesson", "tags", "signature",
                           "sourceTraceIds", "contributorIds"})
_SIGNATURE = re.compile(r"mind-(ops|dev)-[a-z]{16}")
_WORLD_ID = re.compile(r"mind-[a-z]{14}")
_STAMP = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")        # [0-9], not \d: \d takes any script's digits
_AUDIENCE = {"ops": "agent-operations", "dev": "developer-tool"}


def wire_check(record) -> None:
    """Raise WireRefused unless `record` is exactly what the lane makes. Run on every record at the
    one place requests are built, so a record that skipped the queue stage, or was edited after it,
    is stopped here. Reasons name the check, never the text."""
    def refuse(reason, detail=""):
        raise WireRefused(reason, detail)

    if not screen.SCREEN_COMPLETE:
        refuse("screen_incomplete")
    if not isinstance(record, dict) or set(record) != _RECORD_KEYS:
        refuse("record_shape", ",".join(sorted(set(record) ^ _RECORD_KEYS)) if isinstance(record, dict) else type(record).__name__)
    sig, pat = record["signature"], record["pattern"]
    m = _SIGNATURE.fullmatch(sig) if isinstance(sig, str) else None
    if not m:
        refuse("signature_shape")
    audience = _AUDIENCE[m.group(1)]
    if not isinstance(pat, dict) or set(pat) != _PATTERN_KEYS:
        refuse("pattern_shape", ",".join(sorted(set(pat) ^ _PATTERN_KEYS)) if isinstance(pat, dict) else type(pat).__name__)
    if pat["signature"] != sig:
        refuse("signature_mismatch")
    approach, tags = pat["approach"], pat["tags"]
    if not all(isinstance(pat[k], str) for k in ("context", "outcome", "lesson")):
        refuse("pattern_types")
    if not (isinstance(approach, list) and approach and all(isinstance(x, str) for x in approach)):
        refuse("pattern_types")
    if not (isinstance(tags, list) and all(isinstance(x, str) for x in tags)):
        refuse("pattern_types")
    if pat["outcome"] not in OUTCOMES:
        refuse("outcome")
    if len(approach) > lane.MAX_STEPS or len(tags) > lane.MAX_TAGS + len(lane.AUDIENCE_TAGS[audience]):
        refuse("size")
    if len(json.dumps(record, ensure_ascii=False).encode("utf-8")) > MAX_RECORD_BYTES:
        refuse("size")
    if not all(lane._TAG_OK.fullmatch(t) for t in tags):
        refuse("tag_shape")
    if not set(lane.AUDIENCE_TAGS[audience]) <= set(tags):
        refuse("audience_tags", audience)
    if pat["sourceTraceIds"] != []:
        refuse("source_trace_ids")
    ids = pat["contributorIds"]
    if not (isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and _WORLD_ID.fullmatch(ids[0])):
        refuse("contributor_ids")
    if not (type(record["distinctSources"]) is int and record["distinctSources"] == 1):
        refuse("distinct_sources")
    stamp = _STAMP.fullmatch(record["emittedAt"]) if isinstance(record["emittedAt"], str) else None
    if not (stamp and lane.valid_day(stamp.group(1))):
        refuse("emitted_at")
    if record["provenance"] != lane.PROVENANCE:
        refuse("provenance")
    if lane.signature_for(audience, lane.content_hash(pat)) != sig:
        refuse("signature_not_content")
    passed, reasons = screen.leakage_test(pat)
    if not passed:
        refuse("leakage", "; ".join(reasons)[:300])


# ----------------------------------------------------------------------------- the probe --
PROBE_EMITTED = "2000-01-01T00:00:00Z"


def probe_record(env_id: str) -> dict:
    """A record that holds nothing of any world, previewed to learn the tier before a real lesson
    is put on the wire. Its signature depends on its content only, so it is one constant."""
    pattern = {"context": "tier check",
               "approach": ["This record asks which sharing tier the key is on and holds nothing of the world."],
               "outcome": "unknown", "lesson": "A tier check carries no lesson from any world.",
               "tags": sorted(lane.AUDIENCE_TAGS["developer-tool"]), "signature": "", "sourceTraceIds": [],
               "contributorIds": [lane.world_token(env_id)]}
    pattern["signature"] = lane.signature_for("developer-tool", lane.content_hash(pattern))
    return {"signature": pattern["signature"], "pattern": pattern, "distinctSources": 1,
            "emittedAt": PROBE_EMITTED, "provenance": lane.PROVENANCE}


PROBE_SIGNATURE = probe_record("probe")["signature"]


# ---------------------------------------------------------------------------- the gateway --
def gateway_post(kind: str, base_url: str, key: str, records: list, *, ticket: Ticket = None,
                 transport=None, timeout: float = HTTP_TIMEOUT) -> Reply:
    """POST `records` to the gateway's preview or contribute endpoint and return the Reply.

    THIS IS THE CHOKEPOINT. Every request the lane makes is built here, so every gate that must
    hold for any caller holds here (guard-3448): the dial is read again, each record is wire-checked,
    and a contribute needs a Ticket from a preview of these exact records. Nothing is built, and no
    transport is called, until all of them pass. Raises SendError; a failed request is a Reply with
    an `error` code and never a body or a key."""
    if kind not in ENDPOINT:
        raise SendError("bad_kind", kind)
    verdict, detail = lane.egress_verdict()
    if verdict != "allow":
        raise SendError("dial", f"{verdict}: {detail} (the request was never built)")
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_BATCH:
        raise SendError("batch_size", f"a request takes 1 to {MAX_BATCH} records")
    for record in records:
        wire_check(record)
    sigs = [r["signature"] for r in records]
    if len(set(sigs)) != len(sigs):
        raise SendError("duplicate_signature", "one request names a signature twice")
    if kind == "contribute":
        if PROBE_SIGNATURE in sigs:
            raise SendError("probe_record", "the tier probe is never contributed")
        if ticket is None or ticket.tier not in TIERS:
            raise SendError("not_previewed", "a contribute needs the ticket of a preview")
        for record in records:
            if ticket.accepted.get(record["signature"]) != record_digest(record):
                raise SendError("not_previewed", "a record is not one the preview accepted")
    base = check_url(base_url)
    body = json.dumps({"records": records, "channel": CHANNEL}, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_BODY:
        raise SendError("body_too_large", f"{len(body)} bytes")
    headers = {"x-api-key": key, "content-type": "application/json", "accept": "application/json",
               "user-agent": USER_AGENT}
    try:
        status, raw = (transport or DEFAULT_TRANSPORT)(base + ENDPOINT[kind], headers, body, timeout)
    except Exception as exc:
        # Only a short code of letters is echoed, and never one that holds the key.
        said = str(exc)
        code = said if isinstance(exc, TransportError) and re.fullmatch(r"[A-Za-z_]{1,40}", said) and key not in said else type(exc).__name__
        return Reply(0, None, f"transport:{code}")
    if key in raw.decode("utf-8", "replace"):        # an error code, a reason or a message all end in a log, a row or a summary
        return Reply(status, None, "key_echoed")
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (ValueError, UnicodeDecodeError):
        data = None
    if status == 200:
        if isinstance(data, dict) and data.get("ok") is True:
            return Reply(200, data, None)
        return Reply(200, None, "bad_response")
    if 300 <= status < 400:
        return Reply(status, None, "redirect_refused")
    code = data.get("error") if isinstance(data, dict) else None
    return Reply(status, None, code if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,39}", code) else f"http_{status}")


def _reasons(value) -> list:
    """The gateway's reason strings, bounded: at most 8, 160 characters each."""
    return [x.strip()[:160] for x in value if isinstance(x, str) and x.strip()][:8] if isinstance(value, list) else []


def _verdicts(data: dict, sent: set) -> tuple:
    rej, con = data.get("rejected"), data.get("conflicts")
    if not isinstance(rej, list) or not isinstance(con, list):
        raise GatewayError("bad_response", "rejected and conflicts must be lists")
    rejected = {}
    for item in rej:
        if isinstance(item, dict) and isinstance(item.get("signature"), str) and item["signature"] in sent:
            rejected[item["signature"]] = _reasons(item.get("reasons")) or ["no reason given"]
    return rejected, sorted({s for s in con if isinstance(s, str) and s in sent})


def _tier_of(data: dict) -> str:
    tier = data.get("envTier")
    if tier == "private":
        raise TierPrivate("tier_private")
    if tier not in TIERS:
        raise GatewayError("bad_response", "the answer names no usable tier")
    return tier


def parse_preview(reply: Reply, records: list) -> Preview:
    if reply.error == "tier_private":
        raise TierPrivate("tier_private")
    if reply.error:
        raise GatewayError(reply.error)
    d = reply.data
    # A preview that says it stored something is not a preview: stop before anything is contributed.
    if d.get("preview") is not True or d.get("stored") is not False or d.get("channel") != CHANNEL:
        raise GatewayError("bad_response", "the answer is not a preview of the generalized channel")
    tier = _tier_of(d)
    sent = [r["signature"] for r in records]
    rejected, conflicts = _verdicts(d, set(sent))
    said = d.get("accepted")
    if not isinstance(said, list):
        raise GatewayError("bad_response", "accepted must be a list")
    named = {x["signature"] for x in said if isinstance(x, dict) and isinstance(x.get("signature"), str)}
    accepted = [s for s in sent if s in named and s not in rejected and s not in conflicts]
    unlisted = [s for s in sent if s not in named and s not in rejected and s not in conflicts]
    digests = {r["signature"]: record_digest(r) for r in records}
    return Preview(tier, Ticket(tier, {s: digests[s] for s in accepted}), accepted, rejected, conflicts, unlisted)


def parse_contribution(reply: Reply, records: list) -> Contribution:
    if reply.error == "tier_private":
        raise TierPrivate("tier_private")
    if reply.error:
        raise GatewayError(reply.error)
    d = reply.data
    if d.get("channel") != CHANNEL:
        raise GatewayError("bad_response", "the answer is not for the generalized channel")
    tier = _tier_of(d)
    count = d.get("contributed")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise GatewayError("bad_response", "contributed is not a count")
    rejected, conflicts = _verdicts(d, {r["signature"] for r in records})
    return Contribution(tier, count, rejected, conflicts)


def preview(base_url, key, records, *, transport=None) -> Preview:
    return parse_preview(gateway_post("preview", base_url, key, records, transport=transport), records)


def contribute(base_url, key, records, ticket, *, transport=None) -> Contribution:
    return parse_contribution(gateway_post("contribute", base_url, key, records, ticket=ticket, transport=transport), records)


def probe_tier(base_url, key, env_id, *, transport=None) -> str:
    """The tier the gateway reads for this key: selective, public or private. Previews the probe
    record, which holds nothing of the world. Raises GatewayError when the answer cannot be read."""
    try:
        return preview(base_url, key, [probe_record(env_id)], transport=transport).tier
    except TierPrivate:
        return "private"


# ------------------------------------------------------------------------ the batch plan --
def _identity(row: dict) -> dict:
    return {k: row.get(k) for k in ("key", "source", "src_id", "src_hash", "rules_hash", "audience")}


def build_batch(rows: list, stores: dict, cfg: dict, env_id: str, taken: dict, want: int, now: str, who: dict) -> tuple:
    """(items, ledger rows, skipped) for up to `want` sendable rows, oldest first.

    items is [(ledger row, generalized)]; each is made again from the live source and must
    reproduce its ledger row, or it is SKIPPED with a count (no row: `queue` re-evaluates a stale
    row, and a source that is gone or unreadable may be back). A content hash in `taken` (already
    contributed, any key) or met earlier in this call becomes a `duplicate` row."""
    rhash = lane.rules_hash(cfg)
    items, out, skipped, seen = [], [], Counter(), dict(taken)
    for row in rows:
        if len(items) >= want:
            break
        source, src_id = row.get("source"), row.get("src_id")
        # `in` on a tuple compares and never hashes; a dict lookup hashes. A hand-edited row with a list in
        # either field names nothing, and that is no reason for the whole run to raise.
        store = stores.get(source) if source in lane.SOURCES else None
        if store is None:
            skipped["store_unreadable"] += 1
            continue
        entry = store.get(src_id) if isinstance(src_id, str) else None
        cand = lane.make_candidate(source, entry) if entry is not None else None
        if cand is None:
            skipped["source_inactive"] += 1
            continue
        if cand["src_hash"] != row.get("src_hash") or row.get("rules_hash") != rhash:
            skipped["stale_row"] += 1
            continue
        audience, _ = lane.classify(cand, cfg)
        if audience == "domain" or audience != row.get("audience"):
            skipped["stale_row"] += 1
            continue
        try:
            gen = lane.generalize(cand, audience, cfg, env_id=env_id)
        except lane.Refused:
            skipped["stale_row"] += 1
            continue
        if gen["content_hash"] != row.get("content_hash") or gen["signature"] != row.get("signature"):
            skipped["stale_row"] += 1
            continue
        try:
            wire_check(gen["record"])
        except WireRefused as exc:
            skipped[f"wire_check:{exc.reason}"] += 1
            continue
        other = seen.get(gen["content_hash"])
        if other:
            out.append({"ts": now, "op": "entry", **_identity(row), "status": "duplicate", "duplicate_of": other,
                        "content_hash": gen["content_hash"], "signature": gen["signature"],
                        "notes": gen["notes"], **who})
            skipped["duplicate"] += 1
            continue
        seen[gen["content_hash"]] = row["key"]
        items.append((row, gen))
    return items, out, skipped


def _outcome_rows(chunk: list, pv: Preview, co, now: str, who: dict, tier: str) -> list:
    """Ledger rows for one chunk: what the preview refused and, when a contribute ran, what it did."""
    out = []
    refused = dict(pv.rejected)
    refused.update({s: None for s in pv.conflicts})
    if co is not None:
        refused.update(co.rejected)
        refused.update({s: None for s in co.conflicts})
    accepted = set(pv.accepted)
    for row, gen in chunk:
        sig = gen["signature"]
        base = {"ts": now, "op": "entry", **_identity(row), "content_hash": gen["content_hash"], "signature": sig, **who}
        if sig in refused:
            reasons = refused[sig]
            out.append({**base, "status": "refused", "reason": "gateway_conflict" if reasons is None else "gateway_rejected",
                        "detail": reasons if reasons is not None else None})
        elif co is not None and sig in accepted:
            out.append({**base, "status": "contributed", "notes": gen["notes"], "tier": tier, "channel": CHANNEL})
    return out


def _append(path, rows: list) -> None:
    from _fileops import locked_append_jsonl_many
    locked_append_jsonl_many(str(path), rows)


def _chunks(items: list, size: int):
    """Runs of at most `size` items, in order, whose request body fits MAX_BODY. Sizing a run is part
    of sending it: a batch that could never go whole would fail the same way on every run and wedge
    everything queued behind it. The body is measured the way gateway_post builds it."""
    empty = len(json.dumps({"records": [], "channel": CHANNEL}, separators=(",", ":")))
    run, used = [], empty
    for item in items:
        n = len(json.dumps(item[1]["record"], separators=(",", ":"))) + (1 if run else 0)
        if run and (len(run) >= size or used + n > MAX_BODY):
            yield run
            run, used = [], empty
            n -= 1
        run.append(item)
        used += n
    if run:
        yield run


# --------------------------------------------------------------------------------- the run --
def _say(text: str) -> None:
    print(f"[commons-send] {text}")


def _refuse(text: str, rc: int = 2) -> int:
    print(f"[commons-send] REFUSED: {text}", file=sys.stderr)
    return rc


def _done(args, code: str, text: str, rc: int = 0, **extra) -> int:
    if args.json:
        print(json.dumps({"outcome": code, "mode": _mode(args), **extra}, indent=1, sort_keys=True))
    else:
        _say(text)
    return rc


def _mode(args) -> str:
    return "dry-run" if args.dry_run else ("preview-only" if args.preview_only else "send")


def _screened(rows: list) -> list:
    """The latest ledger row of every key whose latest status is `screened`, oldest first."""
    latest, _, _ = lane.ledger_state(rows=rows)
    return sorted((r for r in latest.values() if r.get("status") == "screened"), key=lambda r: (lane.row_ts(r), str(r.get("key", ""))))


def _taken(rows: list) -> dict:
    """{content hash: key} of everything ever contributed, whatever a later row says."""
    return {r["content_hash"]: r.get("key") for r in rows
            if r.get("op") == "entry" and r.get("status") == "contributed"
            and isinstance(r.get("content_hash"), str) and r["content_hash"]}


def run(args, transport=None) -> int:
    if not screen.SCREEN_COMPLETE:
        return _refuse("the local screen is a partial port of the gateway's; a send needs a complete one")
    verdict, detail = lane.egress_verdict()
    if verdict == "unavailable":
        return _refuse(detail)
    if verdict == "deny":
        return _done(args, "off", f"OFF: this world's dial is {detail}; nothing was read, called or written.", dial=detail)
    world = lane._default_world_dir()
    try:
        cfg = lane.effective_config(world)
    except lane.ConfigError as exc:
        return _refuse(str(exc))
    if not cfg["present"]:
        return _refuse(f"this world has no {lane.CONFIG_NAME}. Create it (an empty mapping is valid) so what must never "
                       "leave is stated, not assumed.")
    agent = os.environ.get("MIND_AGENT") or ""
    if not agent:
        return _refuse("no bound agent (MIND_AGENT is unset)")
    env_id = lane._default_env_id()
    if not env_id:
        return _refuse("this world has no identity (ENVIRONMENT_ID did not resolve)")
    path = lane.ledger_path(world)
    if not _screened(lane.read_rows(world)):
        return _done(args, "nothing_queued", "nothing to send: no ledger row is waiting. Run `queue` first.")
    dry, preview_only = args.dry_run, args.preview_only
    base = key = None
    if not dry:
        url, key = _env_value(ENV_URL), _env_value(ENV_KEY)
        missing = [name for name, value in ((ENV_URL, url), (ENV_KEY, key)) if not value]
        if missing:
            return _refuse(f"missing {', '.join(missing)}: the gateway URL and this world's own contribute key")
        try:
            base = check_url(url)
        except SendError as exc:
            return _refuse(f"{ENV_URL}: {exc.detail}")
    if dry or preview_only:                         # neither writes a row, so neither needs the lock
        return _execute(args, transport, world, path, cfg, agent, env_id, base, key)
    lock = path.with_name(path.stem + ".send.lock")
    from _fileops import acquire_lock, release_lock
    from _write_queue import WriteQueueBackpressure
    try:
        acquire_lock(lock, timeout=0, stale_seconds=LOCK_STALE_SECONDS)
    except (TimeoutError, WriteQueueBackpressure):
        return _done(args, "locked", "another send is running for this world (its lock is held); nothing was done.")
    except Exception as exc:
        return _refuse(f"could not take the send lock ({type(exc).__name__}); failing closed", rc=1)
    try:
        return _execute(args, transport, world, path, cfg, agent, env_id, base, key)
    finally:
        release_lock(lock)


def _execute(args, transport, world, path, cfg, agent, env_id, base, key) -> int:
    dry, preview_only = args.dry_run, args.preview_only
    mode = _mode(args)
    rows = lane.read_rows(world)                    # read again: the first look was before any lock
    queue = _screened(rows)
    if not queue:
        return _done(args, "nothing_queued", "nothing to send: no ledger row is waiting.")
    now = lane._now()
    who = {"agent": agent, "session_id": os.environ.get("MIND_SID") or None}
    cap = cfg["daily_cap"]
    sent_before = lane.contributed_today(rows, now[:10])
    want = min(args.limit, max(cap - sent_before, 0))
    if want <= 0:
        return _done(args, "cap_reached", f"the daily cap is reached ({sent_before} of {cap} sent today); nothing was sent.",
                     cap=cap, sent_today=sent_before)
    tier = None
    if not dry:
        try:
            tier = probe_tier(base, key, env_id, transport=transport)
        except SendError as exc:
            return _refuse(f"the gateway tier could not be read ({exc.reason}{': ' + exc.detail if exc.detail else ''}); nothing of "
                           "this world was sent.", rc=1)
        if tier == "private":
            return _done(args, "tier_private", "the gateway reads this world's key as PRIVATE: nothing leaves it. Only a "
                         "tier-check record was sent. Change the tier at the gateway to contribute.", tier=tier)
    stores, unreadable = {}, {}
    for source in sorted({r.get("source") for r in queue if r.get("source") in lane.SOURCES}):
        try:
            stores[source] = {e.get("id"): e for e in lane.read_store(source, agent) if isinstance(e, dict)}
        except Exception as exc:
            unreadable[source] = f"{type(exc).__name__}"
            print(f"[commons-send] ERROR: could not read {source}: {exc}", file=sys.stderr)
    items, extra_rows, skipped = build_batch(queue, stores, cfg, env_id, _taken(rows), want, now, who)
    summary = {"ts": now, "op": "send", "mode": mode, "tier": tier, "cap": cap, "sent_before": sent_before,
               "selected": len(items), "previewed": 0, "accepted": 0, "contributed": 0, "rejected": 0, "conflicts": 0,
               "unlisted": 0, "gateway_contributed": 0, "duplicate": skipped.pop("duplicate", 0),
               "skipped": dict(skipped), "unreadable_stores": sorted(unreadable), "dry_run": bool(dry),
               "preview_only": bool(preview_only), **who}
    rc = 1 if unreadable or any(k.startswith("wire_check") for k in skipped) else 0
    written = 0
    if extra_rows and mode == "send":
        _append(path, extra_rows)
        written += len(extra_rows)
    for chunk in ([] if dry else _chunks(items, MAX_BATCH)):
        records = [gen["record"] for _, gen in chunk]
        pv = co = None
        try:
            pv = preview(base, key, records, transport=transport)
            summary["previewed"] += len(chunk)
            summary["accepted"] += len(pv.accepted)
            summary["rejected"] += len(pv.rejected)
            summary["conflicts"] += len(pv.conflicts)
            summary["unlisted"] += len(pv.unlisted)
            to_send = [(row, gen) for row, gen in chunk if gen["signature"] in pv.ticket.accepted]
            if to_send and not preview_only:
                co = contribute(base, key, [gen["record"] for _, gen in to_send], pv.ticket, transport=transport)
        except TierPrivate:
            print("[commons-send] the gateway now reads this world's key as PRIVATE; the run stopped.", file=sys.stderr)
            rc = 0
            break
        except SendError as exc:
            print(f"[commons-send] ERROR: {exc.reason}{': ' + exc.detail if exc.detail else ''}; the run stopped. Records "
                  "without a ledger row are still `screened` and the next run sends them.", file=sys.stderr)
            rc = 1
            if pv is not None and mode == "send":
                rows_out = _outcome_rows(chunk, pv, None, now, who, pv.tier)
                _append(path, rows_out)
                written += len(rows_out)
            break
        if mode == "send":
            rows_out = _outcome_rows(chunk, pv, co, now, who, co.tier if co is not None else pv.tier)
            try:
                _append(path, rows_out)
            except Exception as exc:
                print(f"[commons-send] ERROR: the commons accepted this batch but the ledger could not be written "
                      f"({type(exc).__name__}). The next run sends the same content again, which the gateway merges.",
                      file=sys.stderr)
                return 1
            written += len(rows_out)
            if co is not None:
                summary["gateway_contributed"] += co.count
                summary["contributed"] += sum(1 for r in rows_out if r["status"] == "contributed")
                summary["rejected"] += len(co.rejected)
                summary["conflicts"] += len(co.conflicts)
    if mode == "send" and (summary["previewed"] or written):
        try:
            _append(path, [summary])
        except Exception as exc:
            print(f"[commons-send] ERROR: the run's summary row could not be written ({type(exc).__name__}).", file=sys.stderr)
            rc = 1
    _report(args, summary)
    return rc


def _report(args, s: dict) -> None:
    if args.json:
        print(json.dumps(s, indent=1, sort_keys=True))
        return
    if s["dry_run"]:
        _say(f"dry run (no credentials used, nothing called or written): {s['selected']} record(s) would be previewed; "
             f"cap {s['sent_before']} of {s['cap']} sent today")
    else:
        verb = "previewed (nothing contributed)" if s["preview_only"] else "sent"
        _say(f"{verb}: tier {s['tier']}; previewed {s['previewed']}, accepted {s['accepted']}, contributed {s['contributed']}, "
             f"rejected {s['rejected']}, conflicts {s['conflicts']}, unlisted {s['unlisted']}")
        if s["gateway_contributed"] != s["contributed"]:
            _say(f"the gateway counted {s['gateway_contributed']} stored (it counts every record it wrote, merges into an existing "
                 f"signature included); this world recorded {s['contributed']}")
    if s["skipped"] or s["duplicate"]:
        _say(f"not sent: duplicate {s['duplicate']}, " + ", ".join(f"{k} {v}" for k, v in sorted(s["skipped"].items())) +
             ("  (stale_row: run `queue` to re-evaluate)" if s["skipped"].get("stale_row") else ""))
    _say(f"cap: {s['sent_before'] + s['contributed']} of {s['cap']} sent today")


def main(argv=None, *, transport=None) -> int:
    ap = argparse.ArgumentParser(prog="commons-lane send", description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="regenerate, dedupe and apply the cap; no credentials, no call, no write")
    ap.add_argument("--preview-only", action="store_true", help="probe the tier and preview the batch; contribute and write nothing")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"most records to examine this run (1-{MAX_LIMIT}; the cap also applies)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.dry_run and args.preview_only:
        return _refuse("--dry-run and --preview-only are different modes; pick one")
    if not 1 <= args.limit <= MAX_LIMIT:
        return _refuse(f"--limit must be between 1 and {MAX_LIMIT}")
    return run(args, transport=transport)


if __name__ == "__main__":
    sys.exit(main())
