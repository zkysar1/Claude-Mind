# Commons Contribution Lane

A world may share what its agents learn with a commons, under its sharing tier. This lane decides
WHAT may leave, WHAT it looks like when it does, and WHETHER it goes. It is built in stages; this
file describes the stages that exist and names the contracts still open.

| Stage | State | What it does |
|---|---|---|
| queue | built | Reads the world's reasoning bank, guardrails and settled pattern signatures, decides who may read each lesson, replaces everything internal with plain words, screens the result locally, records one ledger row per lesson. **Sends nothing; has no network code** (a test pins that). |
| send | built | Makes each queued lesson again from the live store, reads the gateway's tier, previews, and contributes only what the preview accepted, with this world's OWN key. Records `contributed`, `refused` and `duplicate` rows; enforces `daily_cap`; one sender per world. **The only code of the lane with network code** (`commons_send.py`; a test pins that). |
| trigger | built | One self-throttled, fail-open sweep per loop iteration (`commons-lane-tick.py`, below); per-world counts in the status output. A world is armed by `commons-lane.sh arm`. It sends nothing itself: it spawns the queue and send stages. |

The reasons behind the shape (sweep not hook, fail-closed default, the signature, the dial gate):
`core/config/rationale/commons-contribution-lane.md`.

## Files

| Path | What |
|---|---|
| `core/scripts/commons_lane.py`, `commons-lane.sh` | The queue stage and its wrapper. Not daemon-routed: a local append-only ledger with no policy half to keep pure (the `grant-use.sh` shape). |
| `core/scripts/commons_send.py` | The send stage; `commons-lane.sh send` routes to it. Its `gateway_post` is the one function a request is built in. Nothing else imports it (a test reads the importers). |
| `core/scripts/commons_screen.py` | This world's local copy of the gateway's leakage test: all 33 residual entries and the secret scan, ported from the gateway version `SCREEN_SOURCE` names and held to that gateway's recorded answers by `test_commons_screen_parity.py`. `SCREEN_COMPLETE` is `True`; a re-port that leaves a detector out must set it `False`, and the send stage refuses to run under a partial screen. |
| `core/scripts/commons_screen_fuzz.py`, `tests/fixtures/commons-screen-fuzz.cjs` | The differential fuzz of that port against the gateway's compiled gate, run at every re-port (§ "Independent review", last paragraph). Needs node and the gateway's compiled `dist/engine`; `test_commons_screen_fuzz.py` keeps the tool honest and skips its end-to-end test without them. |
| `<world>/commons-lane.yaml` | Per-world config (below). A real sweep requires the file; an empty mapping is valid. `commons-lane.sh arm` creates it and `add-term` adds one private term to it (§ "Arming a world"). |
| `<world>/commons-lane-ledger.jsonl` | Append-only ledger, merge class (a). Its decision record: `governed-store-write-classes.md`. |

## What a run does, in order

```
bash core/scripts/commons-lane.sh queue [--dry-run] [--since DATE] [--source reasoning-bank|guardrail|pattern-signature|all] [--json]
bash core/scripts/commons-lane.sh send [--dry-run] [--preview-only] [--limit N] [--json]
bash core/scripts/commons-lane.sh status [--json]
bash core/scripts/commons-lane.sh arm --agent NAME (--never-leave-category C | --never-leave-tag T | --private-term W | --redact REGEX | --nothing-private)... [--every-minutes N] [--write]
```

`queue` is the numbered list below; `send` follows it in "The send stage, in order"; `arm` has its own section, "Arming a world".

1. **Dial.** A real run needs the world's `COMMONS_POLICY` to be `selective` or `public`
   (`commons-policy-check.sh` prints the resolved value; `_paths` fails closed to `private`).
   `private` prints `OFF`, exits 0, and reads, queues and writes nothing. A dial that cannot be
   resolved exits 2. `--dry-run` has no dial requirement and writes nothing.
2. **Config.** A real run needs `commons-lane.yaml` to exist (exit 2 otherwise). A file that
   cannot be parsed, or names an unknown key, exits 2 for every command: a misspelt deny-list
   must not become no deny-list.
3. **Admission.** An entry with no ledger row is evaluated only if it was created at or after
   the cutoff: config `since`, else the world's earliest `baseline` row. With neither, the run
   is the world's first: it writes the baseline (now) and evaluates nothing. Loosening the dial
   therefore shares what is learned from then on and never the history (`world-contract.md`
   Rule 3). The cutoff admits; it never withdraws a queued entry. `--since` is a preview flag
   and is refused without `--dry-run`. A bare date counts as the start of its day, and an
   entry with no readable date is never admitted.
4. **Classification**, first match wins:

   | Order | Rule | Result (`audience`, `reason`) |
   |---|---|---|
   | 1 | category is in `never_leave.categories` | `domain`, `never_leave_category` |
   | 2 | any tag is in `never_leave.tags` | `domain`, `never_leave_tag` |
   | 3 | reasoning-bank type `user_provided` | `domain`, `user_provided` |
   | 4 | guardrail `source` names a user, owner, operator, directive, customer, client or stakeholder | `domain`, `user_origin` |
   | 5 | `applies_to` is `any` or `framework`, or the category or a tag names the agent-operations vocabulary | `agent-operations`, `operations` |
   | 6 | the category or a tag names a developer-tool topic (twelve of the thirteen buckets of one shared taxonomy; the thirteenth, `agent`, is the vocabulary of rule 5) | `developer-tool`, `developer_topic` |
   | 7 | none of the above | `domain`, `unclassified_domain` |

   `domain` never leaves the world. The default is `domain`: a lesson must earn a shareable audience.
   Only an entry whose status is `active` and which has usable text is a candidate at all.
5. **Generalization.** Everything internal is REPLACED, in this order, then the result is screened:

   | Found | Becomes |
   |---|---|
   | empty brackets (always first: `f()/g()` must read `f/g` before any detector looks) | removed |
   | URL; email; UUID; IP address; money amount | a link; an address; an identifier; a network address; an amount |
   | an address whose name part holds a `<placeholder>`, `{placeholder}` or `[placeholder]` segment (read by a second pattern right after the email row: the screen's pattern cannot read one, and the host rule skips a host that follows an at-sign, so the host would stay). A name must come before the at-sign, so a decorator or a package scope is left alone | an address |
   | Windows path; path of two or more segments; one segment under a well-known root; `dir/file.ext`. A segment may be a `<placeholder>` (`dir/<name>/file`), and a path does not start right after a `>` | a path |
   | file name with a known extension (a short list of public names is kept) | a script (`.sh`, `.py`, `.ts`, `.tsx`, `.cjs`, `.mjs`), a document (`.md`), a data file (any other known extension, `.txt` and `.out` among them) |
   | host name under a known suffix | a host |
   | internal record id (`rb-`, `guard-`, `g-`, `asp-`, `pt-`, `bel-`, `trans-`, `sq-`, `sig-`, `sa-`, `grant-`, `gap-`, `msg-`, `exp-`; a goal's id may end in one letter, `g-12-3-d`) | an earlier lesson, a rule, a task, a project, a prep task, a belief, a transition, a question, a pattern, a strategy, a standing permission, a skill gap, a message, an experience |
   | pipeline id; 12 or more hex characters | a hypothesis; a hash |
   | config `redact` pattern | a private name |
   | agent name (the checkout's agents and config `agent_names`) | an agent |
   | slash command | a command |
   | framework words (reasoning bank, knowledge tree, guardrail, aspiration, reducer, worker body, Mind) | plain words |
   | a leading underscore | removed |
   | a long token whose parts are all plain words (`a/b`, `a+b`, `k=v`) | the same words with spaces around the joint |
   | any other long high-entropy slug | an identifier |
   | a base64-looking run | left in place: the screen refuses it. Splitting it first would launder a secret past the detector. |
   | 7 to 11 hex characters that hold a digit and a letter (a session's or a commit's short id; a number or a word made of the letters a to f has no digit and a letter, so it stays) | a hash |
   | a setting's name: capitals and digits joined by underscores (`SOME_SETTING`), also after a minus sign. Not after a dot (`lane.SOME_NAME` is read off a module), and not a code or ref of the operating system, a protocol or git: names that open with `E_`, `ERR_`, `ERROR_`, `STATUS_`, `O_`, `AF_` or `SIG_`, and the refs `ORIG_HEAD`, `FETCH_HEAD`, `MERGE_HEAD`, `CHERRY_PICK_HEAD` and `REBASE_HEAD` | a setting |

   The last two rows run after the long-token rows, and each leaves whole a match that touches a token the screen flags: what the
   long-token pass left standing is a base64-looking run, and a hash cut out of one leaves pieces under the screen's length floor, so
   a run the screen would refuse would pass. A setting's name that holds the world's own id, or a private term of two or more words,
   is left whole too, so that rule 6 still refuses the entry (`residual:WORLD_ID`, `residual:PRIVATE_TERM`) and a name the world
   chose for itself is not turned into `a setting` before that look.

   Tags. An agent-operations lesson keeps its entry's own tags, each only when it is plain letters
   and hyphens and names nothing internal: no agent name, redaction, private term, record id or
   world id, even as one part. A tag holds only letters and hyphens (two to 28 of them), so a private
   term of two or more words and the world's own id are met in any spelling (`Willow Hollow` also
   drops `willow-hollow` and `willowhollow`, and `Rosie's Bakery` drops `rosies-bakery`). A developer-tool lesson keeps NONE of its entry's own
   tags: its tags are the topic words of rule 6 that its category, tags and title reach, and its
   audience tag. Its tags are public beside its signature, and an entry's tags are the words of
   the world that wrote it, so a skill name or an internal label passes every check above (a dry
   run of 2026-11-14 found one in 5 of the first 6 such records). The audience tags always stay.
6. **Screen.** The residual patterns of `commons_screen` over the text the gateway would scan
   (`leakage_text` of the whole record, signature included), the gateway's secret scan over the
   same text (refused as `residual:SECRET`; the ledger names the kind, never what matched), plus
   the lane's own residual checks: an internal id, an agent name, a credential shape, a config
   `private_terms` entry, an at-sign followed by a host under the host rule's known suffixes (`residual:AT_DOMAIN`; it refuses a bare domain that cleaning left, or an address no rule above could read, and a host under an unlisted suffix is as unseen here as it is by the host rule), and the world's own id (`residual:WORLD_ID`; the lane always holds it, so it needs no
   config). The id and a `private_terms` entry of two or more words are met in any spelling and case: the marks
   between and around the words are no part of the name (hyphens, underscores, spaces, line breaks, an apostrophe in
   either form, U+0027 or U+2019, a quotation mark, a full stop, a symbol, an emoji, or nothing at all), so
   `Rosie's Bakery` is also `Rosies Bakery` and `rosie's-bakery`, and `Willow Hollow` followed by an emoji is also the
   plain `Willow Hollow` (measured in g-374-16919). In a text the name is met as a whole token, like a one-word term:
   `Maple Hollow Homes` is not `Maple Hollow Home`. A term that is one word once its marks are set aside, such as `C++`, is no name in this
   sense: it is matched as typed, like any one-word term. That look skips the two fields the lane
   makes from nothing of the lesson, the signature and the contributor id, so a world named `mind` does not
   refuse every lesson. The look does not meet a part of a name, a plural of it in a text, a lookalike spelling (a
   letter of another script, an accent, or a mark that Unicode counts as a letter, such as the modifier letter apostrophe
   U+02BC, which is part of its word: declare that spelling too), or a name the lane was not given. A world whose id is one common word
   refuses every lesson that uses the word and drops every tag that holds it, and has no way round that: the lane
   cannot tell the id from the word. Any hit refuses the entry. A credential in the SOURCE refuses it before cleaning
   (`secret_in_source`), and the credential is never written to the ledger. So does an entry whose lesson,
   body, conditions and category together run past `MAX_SOURCE_CHARS` (20,000 characters; `source_too_long`,
   the length in `detail`). It is refused and not cut: a redact pattern that matches along a long run costs time
   in proportion to the square of the run, and cutting before cleaning could leave half of a private name at the
   cut. On the box that measured it (2026-11-13) 7 of 21,489 active entries are that long.
7. **Dedupe and record.** Two entries that generalize to the same content hash: the first is
   `screened`, the later is `duplicate` (`duplicate_of` names the first).

The lane reads each store through its reader script (`reasoning-bank-read.sh --active`,
`guardrails-read.sh --active`, `pattern-signatures-read.sh --active`) as the bound agent; with none
bound the run is refused (exit 2). A store that cannot be read is reported and the run exits 1, and
the other stores are still swept: an entry that was not read this run is never withdrawn by its
absence.

## The send stage, in order

Every gate fails closed, and a refusal names the gate and says what it did not do. Exit 0: sent,
nothing to send, OFF, the gateway's tier is private, or another sender is running. Exit 1: the
gateway or a store failed mid-run (what was recorded is recorded). Exit 2: refused before anything
was sent.

1. **Screen.** `commons_screen.SCREEN_COMPLETE` must be `True`.
2. **Dial.** `private` prints `OFF` and exits 0: nothing is read, called or written. A dial that
   cannot be resolved exits 2. The dial is read AGAIN where each request is built.
3. **Preconditions** (exit 2): `commons-lane.yaml` exists, an agent is bound, the world has an
   identity. With no `screened` ledger row the run says "nothing to send" and exits 0.
4. **Credentials** (not for `--dry-run`): `LODESTAR_API_URL` and `LODESTAR_CONTRIBUTE_KEY`, from the
   environment, else `.env.local`. Only their NAMES are ever printed. The URL is https, or http to
   this machine (a tunnel or a test gateway), and carries no credentials (any user info, even an
   empty one), query or fragment. The
   key must be pinned to ONE environment at the gateway: a key that is not names its world in the
   request body, which this lane never sends (the gateway answers `missing_world_id`).
5. **Lock** (not for `--dry-run` or `--preview-only`, which write nothing): one sender per world,
   a lock file beside the ledger (`commons-lane-ledger.send.lock`, not the ledger's own lock),
   stale after 10 minutes. Held: "another send is running", exit 0. A lock that cannot be taken
   for any other reason exits 1.
6. **Cap.** `want = min(--limit, daily_cap - contributed today)`. `contributed today` counts the
   `contributed` rows whose `ts` falls on today's UTC date (`contributed_today()`, the count
   `status` prints). `want <= 0` says "cap reached" and calls nothing, not even the tier check.
7. **Gateway tier.** A PROBE record is previewed first: one constant synthetic developer-tool
   lesson that holds nothing of any world. `403 tier_private` (or an `envTier` of `private`) means
   the gateway reads this key as private: exit 0, and only the probe was sent. The dial AND the
   gateway's tier must both permit; either alone is not enough. An answer that names no usable
   tier exits 1. The probe is never contributed. What the probe cannot tell (gateway source read
   2026-11-13, `mycelium-gateway/handler.ts`): for a key pinned to an environment whose registry row
   is missing the gateway reads `selective` (`readEnvRegistration`, absent row = fail-open), and
   the answer does not say whether the row exists. For such a world the local dial (default
   `private`) is the only guard, and the tier a probe prints proves nothing about registration.
   The preview also skips the claim check a contribute makes: a key that carries the agent-starter
   role passes the probe and the preview and is refused `403 claim_required` at every contribute,
   so the run exits 1 and records nothing, every run, until an operator claims the agent.
8. **Made again.** Each `screened` row, oldest first, is regenerated from the live store by the
   code the queue used and must reproduce its ledger row: `src_hash`, `rules_hash`, audience,
   `content_hash` and `signature`. A source that is gone, retired or unreadable, a rule that
   changed, a lesson edited or newly restricted: the row is SKIPPED with a count and gets NO row
   (`queue` re-evaluates a stale row, so run it). A record that fails the wire check is skipped and
   the run exits 1.
9. **Duplicates.** A content hash already `contributed` under any key, or met earlier in this run,
   becomes a `duplicate` row (`duplicate_of` names the key) and is not sent.
10. **Batches.** Runs of at most 100 records whose request body fits 900 KiB, in order. A batch
    that could never be sent whole would fail the same way on every run and wedge everything
    queued behind it, so the size is part of the split.
11. **Wire check and request** (`gateway_post`, the one function a request is built in): the dial
    again; 1 to 100 distinct records; each record EXACTLY the shape the lane makes (key sets; a
    signature `mind-ops-` or `mind-dev-` plus sixteen letters that the content derives; the
    audience tags, with `members-only` on every agent-operations lesson; `sourceTraceIds: []`; one
    world-token `contributorIds` entry; `distinctSources: 1`; an `emittedAt` stamp; the lane's
    `provenance`; size caps; tag shape) and the screen once more. A contribute needs the `Ticket`
    of a preview of these exact bytes (the ticket is this sender's own guard: the gateway issues
    and checks none). No redirect is followed (reply code `redirect_refused`): it
    would carry the key to wherever the answer points. A transport failure is a reply with a short
    code, never a body, a URL or the key, and an answer that holds the key anywhere is refused whole
    (reply code `key_echoed`; nothing of it is kept). Under pytest any host that is not this machine
    is refused before anything resolves.
12. **Preview, then contribute.** The preview must say `preview: true`, `stored: false`, the
    generalized channel and a usable tier, or the run stops before any contribute. Only records the
    preview accepted are contributed. Rows are appended per batch: `contributed` (the record
    reached the commons) and `refused` with reason `gateway_rejected` or `gateway_conflict` (a
    signature the commons holds under other content; not retried). A record the gateway did not
    mention gets no row and is sent again next run: resending identical content is idempotent
    there, so a run that died between the contribute and the ledger append loses nothing.
13. **Summary row.** One `send` row per run that put anything on the wire or wrote a row.

`--dry-run` regenerates, dedupes and applies the cap: no credentials, no call, no write.
`--preview-only` probes and previews, contributes nothing and writes nothing. The gateway's own
`contributed` count is the number of records it wrote (`DynamoCommonsStore.contribute` returns
`toStore.length`), so a record that merged into an existing signature counts like a new one; the
report shows it beside the ledger's count and trusts neither over the ledger.

## The record the send stage builds

The ledger holds hashes, not lesson text. The send stage regenerates the record from the source
entry with `generalize()` and skips a row whose regenerated `content_hash` differs from the
ledger's, or whose source entry is no longer active. The record is
`{signature, pattern, distinctSources: 1, emittedAt, provenance}`:

- `pattern.context` (300 characters; the entry's conditions, else its category in words, else
  `general`), `approach` (at most 8 steps, 600 characters each, 1800 in all), `outcome`
  (`success` or `failure` for a lesson of that type, `unknown` for any other lesson, `rule` for a
  guardrail), `lesson` (240 characters, at least 12 after cleaning), `tags` (at most 16, plus the
  audience tags, which always stay; a developer-tool lesson's are its topic words and nothing
  else), `sourceTraceIds: []`,
  `contributorIds: [world_token(environment id)]` (a stable opaque per-world id: `mind-` plus
  fourteen letters, see open contract 6).
- `signature` is `mind-ops-` or `mind-dev-` plus sixteen letters derived from the content hash:
  never a digit, never a title word, never the public `zds:omni:` prefix. It is a function of the
  content alone: no world, id or name enters it, and the same lesson from two worlds has the same
  signature (the lane's tests pin both). The gateway does not scan a signature of letters and hyphens
  as text, so the wire check is the only guard on it: `signature_shape`, `signature_mismatch` and
  `signature_not_content` refuse any signature the content did not derive, a world's name spelled in
  letters included. Agent-operations
  lessons carry the tags `agent-operations` and `members-only`. Those two are labels: nothing at
  the gateway or in the pinned library reads them (checked 2026-11-13). What keeps such a lesson off
  the public summaries is the signature (only `zds:omni:` ones get a summary) and the dial.
- `emittedAt` is the DAY the entry was created at midnight UTC (`YYYY-MM-DDT00:00:00Z`; today's UTC
  date when `created` is missing, is not a real calendar day in ASCII digits, or is in the future). The gateway stores it as the lesson's
  public contribution time and the pages show and rank by it, so it carries no time of day: the
  second a lesson was learned says more about the world than a reader needs. It is a function of
  the entry alone and not part of the content hash, so a record rebuilt later still matches its
  ledger row.
- `provenance` is `mind-commons-lane/1 consent:generalized`. It and `distinctSources` are the
  lane's own labels, and the gateway keeps neither: it recomputes the count from the contributor ids
  (plus one for a source tag) and sets the record's `provenance` to its own value, which the library
  never stores, because it writes a provenance only when the call's `source` carries one and the
  gateway's carries none (gateway `handler.ts` and the pinned library's `contribute`, 2026-11-13).
- The content hash covers `context`, `approach`, `outcome`, `lesson` and `tags`.

### What a stored lesson shows, and how to take one back

Read from the gateway and web app sources on 2026-11-13 (the library's behavior from its pinned
v1.0.9 source), not yet measured against the deployed stack. A stored lesson that is not vaulted gets
a public page (`/commons/<signature>`) showing its signature, tags, tier, channel, maturity,
distinct-source count, coarse source domains, contribution day and retrieval count; never its body or
a contributor's identity. The signature and the tags are therefore the two fields where a world's name (its
environment id, or the display name of its home) must never appear. The commons' owner read the gateway and
web app code and the live list page again on 2026-11-14 and confirmed that a page lists every tag as stored,
and that the topic line is the signature's kind label and the first three tags as written. So a developer-tool
lesson, which is not members-only, sends no tag but its topic words and its audience tag (rule 5 above), and
an agent-operations lesson's tags are open contract 7. It is listed publicly through the browse
page's tag and name filters, which
reach every lesson. The default browse view and the sitemap list only the lessons whose page shows a
one-line summary, which is the `zds:omni:` lessons that are not on the gateway's members-only list
(`hasPublicSummary`), so a `mind-dev-` lesson has a page and no sitemap entry. A `mind-ops-` lesson has no page at all: the web app lists that prefix as members-only, so the page answers 404 and no list, filter or sitemap shows it. Measured 2026-11-23: the live site answered 404 for each of the three `mind-ops-` lessons this lane had contributed and for a seeded members-only lesson, all four stored in the commons table, and 200 for a public lesson in the same minute; the sitemap named no `mind-ops-` lesson; the gateway's list route refused a call without a key. The body goes to any agent holding a commons key (`GET /retrieve`), so `members-only` is a
label and not an access control. A key cannot withdraw a lesson. Taking one back is an admin act:
`POST /admin/mycelium/vault-mark` (Cognito `admin` group) marks the rows vault and appends a
retraction, deleting nothing; or the account owner sets the environment's tier to private (or deletes
the environment), which vault-marks every record from that world. A vaulted row is not un-vaulted by
a resend. Plan the withdrawal BEFORE the first real contribute.

### Open contracts

These are shape choices the lane had to make without a gateway to ask. Each is one function or one
field, so changing one is local. Nothing in the send stage has talked to a live gateway: the
answer shapes, the `403 tier_private` and the probe's acceptance come from the recorded gateway
handler's source and from a fake that mirrors it, so the first run against a test world with a test
key is the measurement, not a formality.

1. **Signature: per-record or structural.** The signature derives from the content hash, so no
   two records collide. The gateway aggregates by signature across contributing worlds, and an
   existing world-side publisher deliberately builds a cross-world-stable structural digest so
   equal shapes from different worlds aggregate. A per-record signature never aggregates, so a
   lesson may stay `unproven` at the gateway however many worlds send it. The first preview
   against a test world must show whether such a record is stored and drawn. If it must
   aggregate, `signature_for` takes its letters from a structural digest instead (still letters,
   still the audience prefix, still content-free) and `RULES_VERSION` goes up. The wire check
   calls `signature_for`, so it follows the change; the decision belongs to the commons' owner.
2. **Provenance: `sourceTraceIds`.** It is empty here, and the wire check refuses anything else
   (`source_trace_ids`). The gateway's curated-provenance test reads an empty list as NOT curated
   (every id must carry one fixed prefix). Settle which label the sharing plan expects for
   lessons from these stores. If a prefixed id is required it must not be the record id, and a
   prefix plus a run of letters reads as a long token to the gateway's entropy detector, so its
   shape has to be agreed with the gateway's owner and previewed first.
3. **Outcome vocabulary.** `rule` for a guardrail is this lane's own word. The wire check allows
   `success`, `failure`, `rule` and `unknown`; the recorded handler stores the outcome as given,
   so the first preview confirms it, or `rule` maps to `success`.
4. **One publisher per lesson.** A world may already publish the same stores through its own
   script, and a dial of `public` enables that script as well. `send` does not know of it. The two
   must not both send one lesson: retire the old path or partition the sources BEFORE setting
   `public` in any world where both exist.
5. **Key scope.** The lane needs a contribute key pinned to one environment. An unpinned key is
   refused by the gateway (`missing_world_id`) because the lane sends no `worldId`; naming the
   world in the body is the gateway owner's design to extend, not this lane's to guess.
6. **The contributor id against the gateway's secret scan. SETTLED 2026-11-14, before any world's
   first send.** `world_token(environment id)` is `mind-` plus fourteen letters, 19 characters, and the
   gateway scans contributor ids as text. Its high-entropy detector takes any run of 20 or more
   characters from `A-Za-z0-9_-/+=` whose Shannon entropy is 4.0 bits or more, with no exemption for
   letters, so a token under 20 characters is never a finding of that detector whatever its letters.
   The first shape, `mind-` plus sixteen letters (21 characters), was a finding for 13.65% of tokens
   (measured 2026-11-14 over this port, `commons_screen.secret_findings`, 20,000 random tokens per
   shape), fifteen letters for 9.08%, and fourteen letters or fewer for none. A world whose token was a
   finding had every lesson refused as `residual:SECRET`, whatever the lesson said (the id
   `acme-demo-01` was one). A smaller alphabet was no remedy: eight letters keep the secret scan quiet
   and trip the `ID` residual in 0.94% of tokens (187 of 20,000). Measured again on the day of the
   change over the whole screen (`leakage_test`, the token in an otherwise clean record, 20,000 ids per
   shape): none at twelve, thirteen or fourteen letters, 9.12% at fifteen, 13.99% at sixteen. The token
   is how the gateway counts a world as one distinct source, so it changed before any world had sent;
   changing it after a world has sent would count that world twice. The change is `world_token`
   (`_letters(.., 14)`), the wire pattern `_WORLD_ID` in `commons_send.py`, and `RULES_VERSION` (the change raised it to 3). It
   is pinned in `test_commons_lane.py` by a sweep of 3,000 ids through the whole screen, with the two
   old shapes as its positive controls, and in `test_commons_send.py` by wire-check rows that refuse a
   token one letter short, one letter long and sixteen letters long. The 20-character floor is the
   gateway's; the sweep runs this port of the whole screen, so a re-port that lowers the floor is read
   there and not assumed.
7. **The tags of an agent-operations lesson. SETTLED 2026-11-23.** Its page lists them as stored, like any lesson's (the
   commons' owner, 2026-11-14), so `members-only` does not keep them off a page that someone reaches
   by its address or by a tag filter. They are kept today (the checks of rule 5 above apply) because
   the owner's decision made the class members-only and searchable by agents with a key. Whether a
   page that lists them is acceptable for that class, or whether it too should send only the topic
   words and its audience tags, is the owner's decision. The change is one condition in
   `generalize()` (`audience == "agent-operations"`), and `RULES_VERSION` goes up.
   SETTLED 2026-11-23 on a decision of record (decisions board, tag `contract-7`; override by
   replying there). The first sentence's premise does not hold for this class: the web app lists
   the `mind-ops-` prefix as members-only and gives such a lesson no page (see "What a stored lesson
   shows" above), so the readers of these tags are agents holding a commons key, and a keyed search
   returns the lesson text beside the tags: they show less than the body that caller already gets.
   The tags stay as stored, with the checks of rule 5 above; no code changes and `RULES_VERSION`
   does not move. Reopen it if the web app's members-only prefix list ever drops `mind-ops-`.

## Config (`commons-lane.yaml`)

Unknown keys are an error.

| Key | Meaning |
|---|---|
| `never_leave: {categories: [..], tags: [..]}` | Entries that never leave this world (matched case-insensitively, by whole label or label part). |
| `private_terms: [..]` | A hit on any of these words REFUSES the entry, and a tag that holds one, even as a part, is dropped. A term of two or more words is met in any spelling (step 6 above). **This is where a world declares the display name of its home**: the lane knows the environment id and no other name for it. A name learned or changed after the arming is added with `add-term`, and the earlier names stay. |
| `redact: [..]` | Regexes replaced by "a private name". **This is where a world declares its host names and code names**: the framework cannot know them, and nothing box-local joins the config. Matching is case-insensitive. Each pattern is compiled and applied on its own, at every position in the text, and the spans all of them match are merged, so neither the order of the list nor the length of a pattern's text changes what is replaced, and groups, back-references and a leading `(?i)` mean what they say. Within ONE pattern the regex rules hold: `acme\|acme-prod` takes `acme` and leaves `-prod`, so write the longer alternative first. Refused when the file is read: a pattern that is not a regex; one that matches the empty text (`x*`, `a?`); and one that holds any character NFKC rewrites (full-width forms, ligatures, non-breaking spaces, an accent typed as two characters), because the text is in that form before a pattern runs on it and a rewritten pattern can mean something else: type it in that form yourself, which the message shows. A pattern with an alternative that can match nothing at some position (`(?:\b\|acme)`) is accepted, and where that alternative matches nothing the pattern replaces nothing, so give every alternative at least one character. |
| `agent_names: [..]` | Names stripped on top of the checkout's agent directories that hold a `self.md`. List here any agent a lesson names whose directory is not in this checkout. |
| `since: DATE \| DATETIME` | The cutoff, in place of the baseline: the operator's decision to share older lessons. |
| `daily_cap: N` | Whole number, default 20. The send stage sends at most this many records a day, counted from today's `contributed` rows (UTC date of `ts`). `0` pauses the lane. Not part of the rules hash. |

`private_terms` and `agent_names` are read in Unicode NFKC form, the form the lesson text is put in before anything is
compared, so a term typed decomposed (`e` plus a combining accent) or full-width still matches the text it is meant to catch.
A `redact` pattern is regex syntax, and NFKC can turn one of its characters into other syntax: a full-width parenthesis into a
group, a full-width letter after a backslash into an escape such as `\b`, one after `(?` into a flag, a no-break space into
the space that `(?x)` ignores. So a pattern holding any character NFKC would rewrite is refused, and the message shows what it
would read; type the plain characters, with a backslash before a character you mean literally (`\(x\)` finds the text `(x)`).
A pattern is used exactly as typed or refused, never rewritten: an accent typed as two characters is refused too, because
composing it could move the end of a character class's range (`[a-e` plus a combining acute accent would read `[a-é]`, which
takes in `z`) or turn an escape into a letter (`\s` plus a combining cedilla would read `\ş`); paste the composed form the
message shows. A pattern that names such a character by an ASCII escape (the fi ligature, say) passes the check and usually
matches nothing, because the text no longer holds that character. Agent names are kept as
written and matched without regard to case by Unicode rules (`Zoë` finds `ZOË`), and the full case fold of a name is listed
with it, so `Strauß` finds `STRAUSS` (a name written `ss` does not find `STRAUẞ`). A name beside a non-ASCII letter still matches,
the dotless and the dotted I included, and one inside an ASCII word (`macme` for `acme`) does not.

## The trigger (`commons-lane-tick.py`, the `tick:` block)

One call per loop iteration, from `iteration-close.sh` (productivity-check), decides whether a sweep is
due and spawns it detached. It adds no rule about WHAT may leave: the queue and send stages keep every
gate they have. Why a tick, one sender, report first: `core/config/rationale/commons-lane-tick.md`.

`tick:` in `commons-lane.yaml` is validated like the other keys: a wrong type or a misspelt key is an
error, never a default, and the block is not part of `rules_hash` (it decides WHEN and WHO, not WHAT).

| Key | Meaning |
|---|---|
| `agent: NAME` | The one agent that runs the sweep for this world. Absent: the tick is inert everywhere. |
| `every_minutes: N` | Wall-clock minutes between sweeps, default 60; 0 is every iteration. |
| `send: true \| false` | Default `false`: the run queues for real and runs `send --dry-run`, so nothing leaves and the tick log shows what would. `true` runs the real send stage. |

The tick ends at the first gate that fails, and `last_decision` in the state file names it: `no_world`,
`no_config` (both leave nothing on disk, so a world that never opts in has no footprint), `unbound`,
`config_error`, `tick_not_armed`, `other_agent`, `worker_body`, `dial_deny`, `dial_unavailable`,
`already_running` (a run began less than the queue and send timeouts plus 5 minutes ago), `not_due`.
Past them it stamps `last_run`, then spawns `commons-lane-tick.py --run` detached. A stamp that cannot be
saved (a state directory that is a file, a full disk) spawns nothing and warns on stderr: it would not hold
the next tick off, and a run would start every time. With no state file to remember that it already said so,
the tick also appends one `claim_unsaved` record to the tick log, and appends another only after a record of
some other verdict has followed: the log is the one place to read why a lane that was armed is not running.

A run calls `queue --json`, then `send --json` (with `--dry-run` unless `tick.send`), and appends one
record of counts to `core/logs/commons-lane-tick-<agent>.jsonl`, never a lesson's text. Its `verdict`
is `ok`, `off` (the dial turned private after the gate), `queue_refused`, `queue_failed`,
`queue_timeout`, `send_refused`, `send_failed`, `send_timeout` or `unreadable` (the tick itself writes
`claim_unsaved`, above); the send stage does not run after a queue stage that did not complete. State: `agents/<agent>/session/commons-lane-tick-state.json`
(`last_run`, `running_since`, `last_decision`, `last_result`, `consecutive_failures`). The status output
(`status.sh`) shows a `commons_lane` section, and a line, only for a world that has the config.

To arm a world: `commons-lane.sh arm` (next section) writes `commons-lane.yaml` with `tick.agent` set
and `send: false`. Read the log after a cycle (`python3 core/scripts/commons-lane-tick.py --tick
--dry-run` prints why a tick would or would not run), then set `send: true` by hand. Nothing in the
tick sends: the only network code of the lane is the send stage's, behind its own gates.

## Arming a world (`arm`)

```
bash core/scripts/commons-lane.sh arm --agent NAME \
    (--never-leave-category C | --never-leave-tag T | --private-term W | --redact REGEX | --nothing-private)... \
    [--every-minutes N] [--write]
```

`arm` creates the world's `commons-lane.yaml`, which is what the whole lane waits for. Nothing else
creates it (`init-world.sh` does not, so a world that never opts in has no footprint), and it is for the
world's operator to run once the world is meant to contribute: an agent does not arm a world on its own
initiative. Why it is one narrow verb: `core/config/rationale/commons-lane-tick.md`.

| Rule | What `arm` does |
|---|---|
| Dry run | Without `--write` it prints the file it would create, the dial, and what stays closed, and writes nothing. |
| Statement | The caller states what never leaves: at least one of `--never-leave-category`, `--never-leave-tag`, `--private-term`, `--redact` (each repeats), or `--nothing-private`. None of them, or `--nothing-private` beside a list, is refused (exit 2). A blank value is not a statement. |
| Agent | `--agent` must name an agent with a `self.md` in this checkout. It is lowercased and written as `tick.agent`. |
| Never replaces | A `commons-lane.yaml` that exists (empty, populated or broken) is refused, in a dry run too, and so is one that appears while the lock is held. Edit it by hand, move it aside, or add one private term to it with `add-term` (below). |
| What it writes | `never_leave`, `private_terms`, `redact` and `tick` (`agent`, `every_minutes`, `send: false`), as the loader normalizes them. `since`, `daily_cap` and `agent_names` stay at their defaults, and sharing older lessons (`since`) stays a hand edit. There is no flag for `send`: turning sending on is a hand edit after the tick log has been read. |
| Check, write, read back | The text is composed and read back through the loader's own validation (`parse_config`) BEFORE anything is written. The write is `_fileops.locked_modify_yaml` (lock, refresh from the store, history, changelog, write-through on an own-cloud box), and the file is then loaded again and must equal what was composed (exit 1 otherwise). That read-back is local: on an own-cloud box run the `backend-cat.sh head <path> --exit-on-drift` line `arm` prints to see the store's copy. |
| Dial | Arming under a private or unresolved dial is allowed, and the output says the lane is OFF or refused. It checks nothing about the gateway or the key. |

Exit codes: 0 printed or created; 1 the write or its read-back failed; 2 refused, with the reason.

### Adding a private term to an armed world (`add-term`)

```
bash core/scripts/commons-lane.sh add-term --private-term TERM [--write]
```

`arm` never replaces a config, so an armed world holds the names it was armed with. A name that changes afterwards, or one
learned after the arming, is then not refused by the screen until it is in the file. `add-term` is the one narrow way to put
it there: it adds ONE term to the config that is already there, and does nothing else. It carries no say-so of its own: it
extends an arming that was already decided, and it refuses a world that was never armed. A caller that has the term in hand on
every boot (a provisioning recipe acting on its member's sharing choice) repeats it safely. Why a second verb, and why it only
adds: `core/config/rationale/commons-lane-tick.md`.

| Rule | What `add-term` does |
|---|---|
| Dry run | Without `--write` it says whether it would add the term, and writes and locks nothing. |
| Adds, never removes | Every earlier term and every other key stays as it was, `tick.send` included: a world that sends keeps sending, and one that does not is not turned on. There is no flag for it. A name once used stays private. |
| Held | A term the config already holds (compared in the loader's NFKC form, case as typed) writes nothing and takes no lock, so a repeat call changes nothing. A name that only changed its case is added again, which costs one redundant term and never a spelling the screen would miss. |
| Needs a config | A world with no `commons-lane.yaml` is refused (`arm` creates one), and so is a config the loader refuses or cannot read: a rewrite would carry the fault along. The refusal says where to read why (`status`) and does not quote the file, because a YAML error prints the line it stopped at and that line can be a term. |
| One term | Exactly one `--private-term` per call (a second is refused, not dropped). A term that starts with a dash is given as `--private-term=TERM`, since argparse reads the separate form as an option. A blank term is refused, and so is one that cannot be written as UTF-8 (a byte on the command line that is not text), before the lock and without quoting it. |
| Check, write, read back | The change is composed and read back through `parse_config` before the lock, composed again inside the lock (a term a peer added meanwhile is kept), written by `_fileops.locked_modify_yaml` with `skip_if_unchanged`, and the file is loaded again and must equal what was composed (exit 1 otherwise). The file is re-serialized from its parsed content, so a comment in it is not kept. |
| Output | Counts and the path, never the term, on every path the verb reports itself. The one text it does not own is argparse's: a misquoted command line (an unquoted term of several words) is answered with the stray words, so give the term as ONE argument, as a recipe does. On an own-cloud box it prints the `backend-cat.sh head <path> --exit-on-drift` line to run after a write. |

Exit codes: 0 added, already held, or a dry run; 1 the write or its read-back failed; 2 refused, with the reason.

## Sources

A source is a store the lane reads through its reader script (`<script> --active`, as the bound
agent) and turns into candidates. Journals, experience rows and the knowledge tree are not sources.
`queue --source NAME` limits a run to one. Why the signature source is shaped as it is:
`core/config/rationale/commons-lane-signature-source.md`.

| Source | Reader | A candidate when | Lesson; approach; outcome |
|---|---|---|---|
| `reasoning-bank` | `reasoning-bank-read.sh` | active, with a title and a body | the title; the body's paragraphs; `success` or `failure` by the entry's type, else `unknown` |
| `guardrail` | `guardrails-read.sh` | active, with a rule | the title, else the rule's first sentence; the rule and its action hint; `rule` |
| `pattern-signature` | `pattern-signatures-read.sh` | active and settled (below), with a name and an expected outcome | the name, a slug read as words; the evidence, the expected outcome, the description; `unknown` |

A pattern signature has settled when its `outcome_stats` record at least 5 cases and at least three
fifths of them confirmed. The check reads the raw counters (`total`, `confirmed`) and never the stored
`accuracy`; a value that is not a whole number, or a `confirmed` above `total`, is not settled. What
leaves says how well it held in words and never in counts, so a new outcome does not make a new
record: `Recorded outcomes (N or more cases): this pattern held <almost every time | most of the time
| more often than not>.`, with N one of 5, 10, 20 or 50. That sentence is the first step of the
approach, so the cut that ends a long approach never removes it. The context is the conditions and
the tags are the signature's own, cleaned as for any entry. A signature has no `applies_to`, so
classification reads its category and tags, and its `source` field is the origin: one a person
directed is `domain`. Admission follows `created`, as for every source. The constants are
`SIG_MIN_OUTCOMES`, `SIG_SCALES` and `SIG_BANDS` in `commons_lane.py`.

Resolved hypotheses are not a source yet; the rationale file says why. To see what the signature
source would queue, run `commons-lane.sh queue --dry-run --source pattern-signature --since 2000-01-01`.
Tests: `core/scripts/tests/test_commons_lane_signatures.py`.

## Ledger rows

Read with `ledger_state()`: the latest entry row per key is chosen by `ts`, never by position, because a
line union keeps no order. Rows are never rewritten or deleted.

| `op` | Fields |
|---|---|
| `baseline` | `ts`, `agent`, `session_id`. One per world in practice; the earliest wins. |
| `entry` | `key` (`<source>:<id>`), `source`, `src_id`, `src_hash`, `rules_hash`, `audience`, `status` (`screened`, `refused`, `duplicate`; the send stage adds `contributed`), `reason`, `detail`, `content_hash`, `signature`, `notes` (the kinds of replacement made), `duplicate_of`. A `contributed` row also carries `tier` and `channel`; a send-stage `refused` row has `reason` `gateway_rejected` or `gateway_conflict` and a `detail` of the gateway's reasons (kinds and lengths, never lesson text). |
| `sweep` | `evaluated`, `inactive`, `unchanged`, `before_cutoff`, `screened`, `duplicate`, `refused` and `not_shared` (counts by reason), `cutoff`, `baseline_set`, `contributed_now_unshareable`, `dry_run`, `rules_hash`. |
| `send` | One per send run that put anything on the wire or wrote a row: `mode` (`send`), `tier`, `cap`, `sent_before`, `selected`, `previewed`, `accepted`, `contributed` (rows this run recorded), `gateway_contributed` (the gateway's count of the records it wrote, merges included), `rejected`, `conflicts`, `unlisted` (previewed, and the answer did not mention them), `duplicate`, `skipped` (counts by reason: `stale_row`, `source_inactive`, `store_unreadable`, `wire_check:<reason>`), `unreadable_stores`, `agent`, `session_id`. |

A lesson classified `domain` gets no entry row: it is counted in the sweep row, so a world's
whole backlog does not become rows. A queued lesson that later classifies `domain` gets a
`refused` row (a withdrawal). A contributed one is only counted: a contribution is not unsent.

A row is evaluated again only when its source entry (`src_hash`) or the rules (`rules_hash`:
rules version, screen source and completeness, `never_leave`, `private_terms`, `agent_names`,
`redact`) changed, which makes a second sweep a no-op. `since` is not part of the rules hash:
admission is not a verdict. A contributed row is the exception to the rules half: a sweep after a rules
change leaves it contributed when the lesson would be sent again exactly as it was (the same content
hash), because a new `screened` row would hide the contribution from the counts and the next send would
call the lesson a duplicate of itself (measured on a tmp world, 2026-11-14: `contributed` 1 became 0). It is
never sent twice either way, since the send stage reads every contributed row ever. `status` does not count
a contributed row as under older rules. A contributed lesson that was edited, or that the new rules would
refuse, is queued or refused like any other.

## Refusal reasons

`secret_in_source`, `source_too_long` (the entry's lesson, body, conditions and category together
are over 20,000 characters; the row's `detail` holds the length), `empty_after_cleaning` (no lesson of twelve
characters, or no approach text, is left after cleaning), `not_shareable`, `no_world_identity`, and `residual:<KIND>` where KIND
is the first hit (the row's `detail` lists every kind found): a screen kind (`EMAIL`, `URL`,
`UUID`, `IP`, `PHONE`, `MONEY`, `PATH`, `ID`, `SSN`, `CREDIT_CARD`, `HIGH_ENTROPY_TOKEN`,
`PERSON_NAME`) or a lane kind (`INTERNAL_ID`, `AGENT_NAME`, `SECRET`, `PRIVATE_TERM`, `AT_DOMAIN`, `WORLD_ID`). A person's name in a contact or
possessive context refuses the entry rather than being replaced: the same shape matches product
names, and a refusal is the safe side of that ambiguity.

The send stage's wire check names the fault, never the text: `record_shape`, `signature_shape`,
`pattern_shape`, `signature_mismatch`, `pattern_types`, `outcome`, `size`, `tag_shape`,
`audience_tags`, `source_trace_ids`, `contributor_ids`, `distinct_sources`, `emitted_at`,
`provenance`, `signature_not_content`, `leakage` (the detail lists the screen's reasons), and
`screen_incomplete`. The chokepoint adds `dial`, `batch_size`, `duplicate_signature`,
`probe_record`, `not_previewed`, `body_too_large`, `bad_url` and `bad_kind`.

## Operating it

- Read `status` first: it prints the dial, whether the config exists, the cutoff and its source,
  the per-world counts and the refusals by reason.
- Run `queue --dry-run --since <date>` before turning a world on, to see what a given cutoff would
  admit, and read the `not_shared` and refusal counts against what the world considers private.
- Reading a store through its reader script takes about 12 s and 46 MB for a mature reasoning
  bank, so the trigger stage must throttle.
- Before a world sends for the first time: `queue --dry-run`, then `send --dry-run` (no
  credentials, no call: what would be previewed and what the cap allows), then `send
  --preview-only` with a test key (the gateway's tier and verdicts, nothing stored, nothing
  written). Only then `send`. `status` prints what was sent today, the cap, and the last send and
  the gateway tier it read.
- A world that has not turned the lane on never sends: with no `commons-lane.yaml` the lane is
  dormant, and a private dial or a private gateway tier stops it whatever the config says.
- Read a `skipped` count in the `send` row as a question for `queue`: `stale_row` means the
  source, the rules or the audience moved since the row was written.

## Tests

`core/scripts/tests/test_commons_lane.py` and `test_commons_screen.py`. Every gate has a positive
control beside its negative. Nine mutations of the lane (dial gate, default audience, admission,
secret refusal, config requirement, idempotence, never-leave, the screen, the split-laundering
guard) each turn a named test red.
`test_commons_send.py` (238 tests) holds the send stage: a fake gateway that answers in the recorded
handler's shapes and in hostile ones (the key in each position, the wrong type in each field),
and loopback servers for the one real transport. No test reaches a real gateway: under pytest the
transport refuses any host that is not this machine. 224 one-site mutations of `commons_send.py`
and of the send-stage edits to `commons_lane.py` each turn a named test red (the account is in the
rationale, "How the send stage's tests were held to account").
The names that must not reach a reader (a signature made from the content alone, the world's id and a declared
name of two words in a tag and in a text, the id read in NFKC form) are held by tests in `test_commons_lane.py`
and one end-to-end test in `test_commons_send.py`; eleven one-site mutations (2026-11-14, each kill attributed
from the result XML) turn a named test red.
`test_commons_lane_arm.py` (38 tests) holds `arm`: the dry run, the statement, never replacing (a file
that appears while the lock is held included), the sanctioned writer, a write that did not land, and the
seam with the tick (the tick reads what `arm` wrote as armed for that agent and no other). 21 one-site
mutations of `commons_lane.py` and of the wrapper each turn the test named for them red.
`test_commons_lane_add_term.py` (78 tests) holds `add-term`: the dry run, keeping every earlier term and every other key (`tick.send`
as the operator left it), a held term writing and locking nothing, the refusals (no config, a config the loader refuses, a blank
term, a second term) leaving the bytes as they were, a peer's term or the file's removal while the lock is held, a write that
did not land, 23 terms that are data and not YAML structure, the term's absence from every output, and the seams with the screen
(a lesson naming the term is refused after the add, and one naming an earlier term still is), the tick and the wrapper. 22
one-site mutations of `commons_lane.py` (2026-12-03, the canonical `mutation-proof-test.sh` on a throwaway copy of the tree)
each turn the test named for them red.
`test_fileops_snapshot_blacklist_and_gzip.py` pins the ledger's snapshot blacklist entry.

**Independent review before the first live use (2026-11-13).** Reviewers with no authoring context
read the lane in four rounds, the first with one more on the gateway contract, each later round on the
previous round's fix diff and the author's claims about it. Each finding was probed before anything
changed, and each confirmed one was fixed with a regression test of its own. 44 one-site mutations
each turn a named test red on the final code, and the files came back byte-identical: the eight of the
first round's twelve whose sites the later rounds left in place (the other four, a redact pattern typed
in another Unicode form, the capture-group and inline-flag refusals and the longest-first join, were
superseded when a pattern became compiled and applied on its own and refused when NFKC would rewrite
it), and 36 for the later fixes (redactions as sets of spans, agent names and their edges, the NFKC
refusal, the length cap, the day stamp, the readers of the ledger and of the send queue, the tick's log
of an unsaved stamp). The local screen was also measured against
the pinned gateway code at each version it was ported from, built from the lockfile commit
(`npm ci --ignore-scripts`, then `npm run build`). At lodestar-commons v1.0.9 the golden file
regenerated byte-for-byte (385 cases), and 550,000 generated patterns gave the same verdict and the
same reasons in the same order from the gateway's `leakageTest` and from this port, with all 24
reason families seen and no difference. At v1.0.10 (tag `v1.0.10`, commit `6dc63fa0cda4`, four
entries appended after entry 28; the compiled `privacyGate.js` and `scrub.js` hash the same as
v1.0.9's, only `lift-residuals.js` changed) the golden file again regenerates byte-for-byte (448
cases: the 385, one of them with a second PERSON_NAME reason now, and 63 for the four entries), and
550,000 generated patterns (five seeds of 110,000) gave no difference, with all 25 reason families
seen and all 33 table entries reached. The comparison was shown able to see a fault. At v1.0.9, five
in-memory sabotages of the port (a dropped entry, an always-true Luhn check, UTF-16 unit counting off,
a hostname boundary, entropy plus 0.02) each produced 54 to 4,596 differences. At v1.0.10, nine
sabotages (those five, with the dropped entry tried on entries 0, 29, 30, 31 and 32, and the hostname
boundary of entry 29) each produced 7 to 4,683 differences over 20,000 patterns, and the unported
v1.0.9 port differs from the v1.0.10 gate on 41,132 of 110,000 patterns while it differs from the
v1.0.9 gate on none. The four entries' sites were also run as 104 single-site sabotages through
`mutation-partition-proof.sh`: all red, 71 by the recorded cases and the other 33 only by the
table-verbatim comparison in `test_commons_screen_parity.py`. The known limit: the gateway's Node 22 normalizes 37 more code points under
NFKC (outlined Latin letters and digits, one Latin letter) than this Python's `unicodedata` does; on
the box that ran the v1.0.10 measurement Node 22.23 reads Unicode 17.0 and Python 3.12 reads 15.0.0,
and the 36 outlined characters U+1CCD6 to U+1CCF9 differ. The driver votes a designed pool of candidate
characters through both runtimes and leaves out of the text it generates each one they normalise
differently; it does not sweep every code point. The gateway is the stricter side: it can refuse after a preview, and the port never
refuses what the gateway admits. Repeat the measurement at every re-port of the screen:
`python3 core/scripts/commons_screen_fuzz.py --dist <gateway dist/engine> --work-dir <scratch dir>
--seed N --count 110000` for five seeds, then `--sabotage all`; exit 0 is no difference with every
family measured, 1 a difference, 2 a run that could not measure. The driver is
`core/scripts/commons_screen_fuzz.py` with its gateway half `core/scripts/tests/fixtures/commons-screen-fuzz.cjs`
(landed with the v1.0.10 re-port; the v1.0.9 driver lived in the review's scratch).

## Cross-references

- `core/config/rationale/commons-contribution-lane.md` — why
- `core/config/conventions/world-contract.md` § "Commons Crossing Policy", Rules 3 (loosening
  applies to future records only) and 4 (any value but the three is `private`)
- `core/config/conventions/governed-store-write-classes.md` — the ledger's class (a) decision
- `core/config/conventions/history.md` — the snapshot blacklist row
- `core/scripts/commons-policy-check.sh` — the resolved dial, as a gate
- `core/config/rationale/commons-lane-tick.md` — why the trigger is a tick, with one sender, report first
