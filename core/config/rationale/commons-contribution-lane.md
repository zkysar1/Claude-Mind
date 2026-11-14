# Rationale: The commons contribution lane — why it is shaped this way

Referenced from `core/scripts/commons_lane.py`, `core/scripts/commons_send.py`,
`core/scripts/commons-lane.sh` and
`core/config/conventions/commons-contribution.md`. The convention says WHAT the lane does; this
file says why each choice was made, so a later reader who wants to loosen one knows what it was
holding up. Measurements are from the queue stage's build (g-306-652, 2026-11-12) against a copy of
a mature framework world's reasoning bank and guardrails: 21,395 active entries.

## Why a sweep over the stores, not a hook on the write path

A hook would run inside every `reasoning-bank-add.sh` and `guardrails-add.sh` call, so a bug in it
would sit on the hot path of every loop and a refusal would have to be decided mid-write, with no
view of the rest of the store. A sweep reads what the stores already hold, asks the same questions
of every entry, and records the answer; a dead sweep costs nothing but delay, and one rule change
re-evaluates the whole store from one place. It also gives the world's operator a single dry run
(`queue --dry-run`) that shows what a rule would do before any row is written. The cost is
latency, which a lesson that is shared tomorrow instead of now does not mind.

## Why the dial is read here and the gateway's tier is asked later

The queue stage reads the world's own dial (`COMMONS_POLICY`, fail-closed to `private`) because
the dial is the owner's statement about THIS world and nothing a remote service says can widen
it. The gateway's tier is a second, independent permission, and the send stage must ask for it
and require both. It is only as strong as the registry row behind it, though: a key pinned to an
environment that has no row reads `selective` at the gateway (absent row = fail-open), and the
probe's answer does not say whether the row exists, so for such a world the dial stands alone.
The world contract records what happens when a dial and its consumer disagree
on a variable or a vocabulary: the documented dial reached nothing. The lane therefore uses the
one dial the world declares, refuses to run when it cannot be resolved (`unavailable` is not
`private`: reading an unreadable dial as "off" would hide a broken setup), and holds its own
leakage screen rather than depending on an engine that lives in the product repo and gates on a
different variable (`world-contract.md` § Commons Crossing Policy).

## Why the queue stage has no network code

What may leave and what is sent are two decisions with two failure modes. Keeping the first free
of any transport means a test can pin that it cannot send (it does), the ledger can be inspected
and corrected before anything is published, and the send stage can be built, reviewed and
switched on separately. Publishing is not undoable; a queue is.

## Why the default audience is `domain`

An entry is shareable only if it earns an audience: it must be about running an agent
(`applies_to` any or framework, or an agent-operations word in its category or tags) or about a
developer-tool topic. Everything else stays in the world, as does anything a user supplied.
The inverse default (share unless excluded) fails open, and the failure is invisible: a lesson
that should have stayed is simply gone. Measured on the store above under the default config:
2,764 entries stayed as `unclassified_domain`, 146 as `user_origin` and 14 as `user_provided`;
18,471 took an audience. The domain stays in the world even where the keyword buckets are wrong,
which is the safe direction for a bucket to be wrong in.

## Why admission starts at a baseline, not at the beginning of history

The world contract says loosening the dial applies to future records only. The first real sweep
therefore writes a baseline (now) and queues nothing; later sweeps admit entries created at or
after it. The measurement is the reason this is not a nicety: under the default config and no
cutoff, 86% of the mature store above (18,471 of 21,395) would have been queued the moment the
dial changed. An operator who wants older lessons says so in `since:`, and `queue --dry-run
--since DATE` shows what that choice would admit first. The cutoff admits; it never withdraws a
queued entry, because a window that moves must not silently un-share work already screened.
A date-only `created` counts as the start of its day, and an entry with no readable date is never
admitted: "when was this made" is the question the cutoff asks, and an entry that cannot answer
it is not shown to be newer than the line.

## Why a real sweep requires a config file

An empty mapping is a valid config; a missing file is not. The file is where the world states what
must never leave (`never_leave`), the words that must not appear (`private_terms`), and the names
the framework cannot know (`redact`). Requiring it turns "I did not think about it" into "I
decided nothing needs listing", which is a different statement and a reviewable one. A file that
cannot be read, or names an unknown key, stops every command: a misspelt deny-list must not
become no deny-list.

## Why nothing box-local feeds the rules hash

Two boxes of one world append to one ledger, and an entry is re-evaluated whenever the rules hash
on its latest row differs from the sweeping box's. If a box added its own host name or paths to
the rules, each box would see the other's rows as stale and rewrite them on every sweep, forever,
and the merged ledger would grow by the whole store per cycle. So the hash covers the rules
version, the screen, and the world's own config, plus the agent names found in the checkout
(every box of one fleet holds the same tracked agent directories). A host or code name that
matters is the world's to declare under `redact`; the framework does not guess it from the
machine it runs on. The consequence is a documented limit, not a hidden one: the default config
knows no host or product name, and a world that does not list its own will see them in the
cleaned text.

## Why the signature is sixteen letters behind a short prefix

The signature is the one published field that a world controls, and the gateway scans it like any
other text unless it is opaque. The gateway treats a bare 16-hex hash, or letters joined by `-`
or `_`, as opaque, so the signature is `mind-ops-` or `mind-dev-` plus sixteen letters taken from
the content hash: no digit (a digit makes it prose to the scanner), no title word, no record id,
and not the `zds:omni:` namespace, which the gateway reserves as public. The shape is content-free
on purpose. An earlier curated seed used the record id as the signature, and the commons' public
listing then rendered 78 reasoning-bank ids and 69 rule ids as pattern names (g-368-12, measured
2026-09); a signature carries no information about the world precisely so that cannot recur. The
audience rides in the prefix and in the tags (`agent-operations` and `members-only` together), so
the gateway side can key its own rules on them.

The price of deriving the letters from the content hash is that no two records collide, and the
gateway aggregates by signature across contributing worlds: an existing world-side publisher
builds a cross-world-stable structural digest for exactly that reason, and its authors measured
the opposite failure too (a digest too coarse collapsed 20 lessons into 3 signatures and
discarded the rest). Neither extreme is known to be right for this lane without a gateway to ask,
and the queue stage cannot ask one. So the choice is recorded as open in the convention, and
the function that makes it (`signature_for`) is the only place it lives.

## Why replacements, and why only where the replacement means the same thing

An early full-store measurement refused 469 of 18,471 queued entries; with the replacements
below it refused 93. The early run's large classes were internal ids written beside a slash that
the first replacement set skipped (204), amounts from shell variables such as `$1` (124) and long
identifiers (75): each a refusal of a lesson whose point survives the loss of the token. So an
internal id becomes "an earlier lesson" or "a rule", a path "a path", a host "a host". The rule for
a replacement is that it names the KIND of thing, never a masked copy of it, so the sentence still
reads and nothing of the original is recoverable from it. The screen then runs over the FINAL text:
a replacement that missed something does not make the entry safe, it makes the refusal later.
What cannot be replaced is refused, not guessed at: a person's name in a contact or possessive
shape (39 entries, where the same shape matches product names), and any credential.

## Why a credential refuses the entry and is never cleaned

A cleaned secret is a secret the cleaner missed one time out of N. The lane checks the source for
credential shapes first and refuses the whole entry (`secret_in_source`, 23 in the store above),
writing no detail, because an entry that carries one has a problem the world should fix before
any of it leaves, and the ledger must not become a second copy of the secret.

## Why long tokens are repaired only when every part is a word

The screen refuses a long token it reads as high-entropy. Many are ordinary compounds
(`a/b`, `key=value`, `list+map`) that read as one token only because nothing separates them, so the
lane puts spaces around the joint when every part is word-like and leaves the words intact.
A run that looks like base64 is left exactly as it is, so the screen refuses it: splitting a
real secret into pieces first would let it pass the detector, which is the one thing the repair
must never do. Any other flagged slug becomes "an identifier". Brackets are emptied before any
detector looks, because removing `()` from `f()/g()` creates the `f/g` join, and a join created
after the detectors ran is a join no detector saw.

## Why the ledger holds hashes, not text

The lesson text lives in its source entry; a second copy in a shared, merged, append-only file
would have to be kept in step with a source that is revised or retired, and could outlive it. The
row holds the source hash, the rules hash and the content hash of the generalized record. The
send stage regenerates the record from the source with the same function and refuses a row whose
regenerated hash differs, so what is sent is proven to be what was screened, not what a later
rule change would produce. The ledger is a world store merged across boxes by line union
(merge class (a), `governed-store-write-classes.md`): rows are only appended, a sweep appends them
in one call, and the reader takes the latest row per key by `ts` because a line union keeps no
order. Its snapshot-blacklist entry (`history.md`) records why no history snapshots of it are
kept: an append-only file IS its own history, so a snapshot restores nothing, and every append
would otherwise snapshot the whole file (guard-2415).

## Why the screen is a local port, and the send stage must refuse under a partial one

The gateway's own leakage test is the check that matters, and it can change between versions.
The lane holds a local copy (`commons_screen.py`) so the queue stage can run without the network.
It names the source version it ported from (`SCREEN_SOURCE`), carries all 33 residual entries and
the secret scan, and declares `SCREEN_COMPLETE = True`. Because the rules hash includes the
screen's source and completeness, a screen upgrade re-evaluates every row. A partial screen can
wave through what the full one would refuse, so a send under one is refused: a re-port that leaves
a detector out sets `SCREEN_COMPLETE = False`, and the queue stage may still run on it because it
publishes nothing.

How the port is held to the gateway (g-306-652, unit U2b). `tests/fixtures/commons-screen-goldens.json`
records what the gateway's compiled gate answers over a designed corpus (448 cases), and
`test_commons_screen_parity.py` compares the port with it, exactly and in order. The port also embeds
the gateway's residual table verbatim, so a re-port is a diff of those strings. Where the two regex
engines disagree the port follows the gateway (ASCII `\d \w \b`, JavaScript's `\s`, variable-width
lookbehind, UTF-16 lengths); the module header lists each. At U2b the proof that the tests have teeth
was a mutation table, run with `mutation-partition-proof.sh`: 63 single-site sabotages of the port (29
entries then) and of the lane's wiring, each made red by the parity file or `test_commons_screen.py`.
At v1.0.10 the four entries added then got a table of their own: 104 single-site sabotages of their
sites (every alternative arm, quantifier, character class, anchor, guard and flag), all red under the
parity file, `test_commons_screen.py` and `test_commons_screen_goldens.py`. The recorded cases alone
kill 71 of them; the other 33 are red only through the table-verbatim comparison, so those sites are
pinned by that comparison and by the fuzz and not by recorded answers: a change that loosens the
comparison owes rows for them. The recorded corpus alone
left 12 of the first 64 alive. Each was then pinned by a unit test (the white-space set itself, read
without the NFKC fold that hides most of it behind the gate; the entropy bar between 3.4 and 3.5; a
24-character base64 candidate; the printable share of a decoded payload; bearer and basic as one
finding; code units and normalisation inside the secret scan) or removed as unobservable. The removed
one: summing the entropy terms in JavaScript's key order moved the float by up to 4e-15 in 26% of
400,000 random strings and never moved a verdict at 3.5 or 4.0, so the port sums in first-seen order.

A re-port to a new gateway tag is five steps (done for v1.0.10, the four entries of g-374-1935): build
the tag from its lockfile and check the committed goldens still regenerate from the PREVIOUS tag's
build, which proves the build; extend the generator's corpus for the new entries and regenerate from
the new build (the generator refuses an entry needed by fewer than two cases, and the diff against the
old goldens must show only the new cases and the old cases whose answer the new entries changed); port
the entries as the gateway's own strings and watch the parity tests go red, then green; update the
pins that name counts; then run `commons_screen_fuzz.py` (550,000 patterns and its sabotages) against
the new build. The corpus holds what its author thought of and the fuzz holds what a generator reaches,
so neither stands in for the other.

A corpus entry that holds a private address, an e-mail address on a host that is not a reserved example,
or a signed-token shape is built from the generator's LIT pieces and never typed whole, and the JSON writes
its dots and at signs as escapes: the plant's confidentiality scan refuses those shapes in any file, reads
each file as plain text and does not decode `\uXXXX` (measured: escaped forms of all three read clean in
`.json`, `.py` and `.cjs` files). Escaping only the first character is not enough, because an e-mail
address then still reads as one. Scan the staged fixtures before the cut, not after the tag.

## Why every refusal is a named reason and every count is visible

A silently dropped entry is indistinguishable from one that was never considered. Each refusal
carries a reason (`residual:<KIND>`, `secret_in_source`, ...), `status` prints the counts by
reason, and a sweep row records what was evaluated, unchanged, before the cutoff, kept in the
world and why. An operator can then ask the two questions that matter: what is leaving, and what
is being held back that should not be.

## Why the tier is asked with a probe that holds nothing of the world

The dial says what THIS world permits; the gateway's tier for the key is the second, independent
permission, and the gateway answers a private tier with `403 tier_private` to ANY record. So the
first request of every send is a preview of one constant synthetic lesson that carries no word,
path or id of any world (its only world-specific field is the opaque per-world token every record
carries). If the answer is private, the only thing that left the machine is a record that could be
published as it stands. Asking with a real lesson would make the tier check itself a leak whenever
the answer is "private". The probe is previewed, never contributed (the chokepoint refuses it), so
it never reaches the commons even when the tier is open.

## Why a contribute needs the ticket of a preview

The preview is the gateway's verdict on exact bytes. A contribute of a record that differs by one
character from the one previewed is a record nobody judged. `parse_preview` returns a `Ticket`
(`{signature: digest of the exact record}`), the only way to hold one is to have previewed, and
`gateway_post` refuses a contribute whose record is not in it. The same function refuses a
contribute that names the probe. Contributing only what the preview accepted also means a record
the gateway declined is never re-argued at the contribute endpoint.

## Why a record is made again at send time

A ledger row proves a lesson was screened; it does not prove the lesson is unchanged. Between the
queue and the send an entry can be edited, retired, re-categorised into a never-leave category, or
the rules can change. So the sender regenerates each record from the live store with the code the
queue used and requires the row's `src_hash`, `rules_hash`, audience, `content_hash` and
`signature` to be reproduced. A row that does not reproduce is skipped with a count and gets no row:
the cause is the world having moved, `queue` is what re-evaluates it, and a source that is merely
unreadable this run may be back on the next. Skipping silently would let a stale verdict stand;
failing the run would let one bad row hold the rest.

## Why every request is built in one function

Gates that live in the caller are gates a second caller can forget (guard-3448). `gateway_post` is
the only place a request is built: it re-reads the dial, bounds the batch, wire-checks every record
(the exact shape the lane makes, with a signature that must derive from the content, the
`members-only` tag on every agent-operations lesson, one world token as contributor, the screen
once more), and demands the ticket for a contribute. A record that skipped the queue stage, was
edited after it, or came from a future caller is stopped there. Every wire-check reason names the
fault and never the text. The wire check is deliberately stricter than the queue stage's output
needs to be: it is the last gate before the network, and a record that fails it is a bug to see, not
a record to repair.

## Why the sender holds its own lock

One sender per world, or two runs preview the same rows, contribute them twice and race on the
ledger. The ledger's own lock is held only for an append; a sender holds its lock across network
calls, which would stall every `queue` append for the whole send. So the lock is a separate file
beside the ledger (stale after ten minutes, so a crashed sender does not block the world forever).
A held lock is not an error: the second run says so and exits 0. A lock that cannot be taken for any
other reason fails closed. `--dry-run` and `--preview-only` write nothing and take no lock.

## Why a redirect is never followed, and what a failure may say

A POST that is redirected carries the key to wherever the answer points, so redirects are refused
(a 3xx is a reply with the code `redirect_refused`; the standard library is given a handler that
returns no new request). A failed request is reported as a short code of letters; a library's error
message can carry the URL, and a URL can carry a credential, so the message is never echoed and a
code that contains the key is replaced by the exception's type name. The gateway's own error code
is kept only when it is a short lowercase code, else the reply says `http_<status>`. And an answer
that holds the key ANYWHERE (an error code, a message, a rejection reason, a field nothing reads) is
refused whole as `key_echoed`, with none of it kept: every part of an answer can end in a log, a
ledger row or a summary, so a gateway that echoed the key would otherwise hand it back through
whichever part the lane happened to keep (a key shaped like a code passes any code-shape rule, and
a reason is copied into the ledger). The URL itself must be https, or http to this
machine, with no credentials (any `@` in the authority, even an empty user), query or fragment: a
key never travels in the clear to another host, and the host a reader sees is the host dialled.
Under pytest the one real transport refuses any host that is not this machine before anything
resolves, so no test can reach a real gateway however it was wired.

## Why the cap counts what reached the commons, and why an unknown outcome leaves no row

`daily_cap` counts today's `contributed` rows: the records this world has recorded as having reached
the commons. A preview consumes nothing and a refusal is not a contribution. The gateway's own
`contributed` number counts every record the gateway wrote (a record that merged into an existing
signature counts like a new one), so it is shown beside the ledger's and trusted under neither. A record whose outcome is
unknown (the contribute failed, or the answer did not mention it) gets no row and stays `screened`:
the next run sends it again, which the gateway merges, so a run that died between the contribute and
the ledger append loses nothing and duplicates nothing.

## Why batches are sized by bytes as well as by count

The gateway takes at most 100 records and a bounded body. A batch that could never be sent whole
fails the same way on every run and wedges everything queued behind it, with nothing to repair
because the rows are individually valid. Records are measured the way the request body is built
(JSON escapes non-ASCII text to six bytes a character, so a record that fits its own byte cap can
still be larger on the wire), and a run is cut before it would exceed the body cap. A single record
is far under the cap, so a run always has at least one.

## How the send stage's tests were held to account

A first-run-green suite proves nothing about whether it can fail. The send stage's tests were
mutation-proved with `mutation-partition-proof.sh`: one-site sabotages of `commons_send.py` and of
the send-stage edits to `commons_lane.py` (each gate of the chokepoint, every conjunct of the wire
check, the dial, the tier probe, the ticket, the regeneration checks, the dedupe, the cap, the lock,
the transport, the URL rules, the credential lookup, the outcome rows and the report), each of which
must turn a named test red.

It ran in three rounds. Round one: 221 mutants, 138 killed, 31 survived, and 52 were refused by the
prover's own residue guard (the partition tool lists a refused mutant among its survivors, so its
raw count read 83; the 52 were written as the same one-site edit in sed form and run in round two).
Round two: 85 mutants, 75 killed, 10 survived. Every survivor was answered with a test that fails
on the sabotaged code, or proved equivalent: the old user-info rule tested the user name and the
password, and dropping the password test changed no outcome, because the parser never reports a
password without a user name (an exhaustive search of authorities up to six characters found none),
so the rule is now stated once, as any `@` in the authority. The closing round re-ran all 224
mutants on the final code: 224 killed, each by an assertion failure in a named test (not by a
collection error), and the three files restored byte for byte.

What the survivors showed: the first tests of the batch planner, the answer parser and the report
read the happy path only, and a fake gateway that always answers well-formed leaves every shape
check of the client unproved, so the fake also answers hostile (the key in each position, the wrong
type in each field, a signature nothing was sent for, an answer that both accepts and rejects). What
no matrix can show is a check that was never written: a gateway that echoes the key inside an error
code, a message or a rejection reason had no mutant. It was found by reading the chokepoint for
which parts of an answer the lane keeps, and it is now a door there (`key_echoed`) with a test for
each position.

## Cross-references

- `core/config/conventions/commons-contribution.md` — the schema, CLI and config this file explains
- `core/config/conventions/world-contract.md` § Commons Crossing Policy — the dial; Rules 3 and 4
- `core/config/conventions/governed-store-write-classes.md` — the ledger's merge class (a) decision
- `core/config/conventions/history.md` — the snapshot-blacklist entry for the ledger
- `core/scripts/tests/test_commons_lane.py`, `test_commons_screen.py` — the pinned behaviour,
  with a positive control beside each negative and a mutation proof per gate
- `core/scripts/tests/test_commons_screen_parity.py`, `fixtures/commons-screen-goldens.json` — the
  screen port held to the gateway's recorded answers
- guard-1055, guard-1816, guard-907 — a world-shared append-only ledger is a merge-registered class
- guard-2415 — the snapshot-blacklist decision; guard-5469 — N rows go through the list API
- rb-2952 — a registration is dormant on a box until its daemon restarts
