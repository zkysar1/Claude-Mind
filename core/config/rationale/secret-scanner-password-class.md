# Rationale: Secret Scanner, Password Class (`--scan-password-class`)

Referenced from `core/scripts/check-no-hardcoded-secrets.sh`. Why the password class is
an audit mode that tiers and redacts its findings rather than four more patterns in the
commit gate, what was measured to choose that shape, and what must be true before the
gate is armed with it. Pinned by `core/scripts/tests/test_secret_scanner_password_class.py`.

## Why a separate audit and not more patterns in Gate 8

Every token shape the scanner knew (`ghp_`, `github_pat_`, `gho_`/`ghu_`/`ghs_`/`ghr_`,
`AKIA`) is anchored on a vendor prefix. A plaintext password carries no prefix, so it
matches none of them, in every repo the scanner runs in, including the one that hosts it.

The recurring HEAD audit never surfaced the gap because its positive control was a known
token. That control exercises the covered pattern class, so it certifies the traversal
and says nothing about the class the scanner cannot see. A control drawn from the covered
set can never reveal the uncovered one. The remedy is a control from the NEW class, which
is why this mode ships with its own built-in self-check and with one positive control per
sub-class in its tests.

Widening the four token patterns instead would put a noisy class into the one place a
false positive blocks a commit. A secret gate that blocks legitimate work gets bypassed
(`ALLOW_SECRETS_IN_COMMIT` exists) and is then worse than none, so the class lands first
as REPORTING scope and the blocking scope (diff-scoped, staged) stays exactly as it was.

## Why Gate 8 is not armed with it (yet)

Two independent reasons, either sufficient.

1. **The hook protects the wrong repo.** The pre-commit chain runs in the framework
   repository only. Every measured instance sits in product repositories that have no such
   hook and deploy on push. Arming Gate 8 would defend the repository that needs it least.
   The lever that reaches the product repositories is a scheduled audit with a repository
   list (the audit consumes this mode's exit code), not the hook.
2. **No added-lines classifier exists.** Gate 8 is diff-scoped. Blocking on this class
   means classifying only the ADDED lines of a staged diff, and that code path has not
   been written or measured. The audit mode reads whole files at HEAD.

**Arming conditions** (all four, in this order): (a) the added-lines classifier exists and
reuses this file's awk classifier rather than copying it; (b) its false-positive rate is
measured on the added lines of at least 200 real commits across more than one repository,
with LIKELY precision reported; (c) only the LIKELY tier blocks, `possible`/`test-path`
never do; (d) the per-line `# secret-scanner: skip` marker is documented in the block
message. The test `test_gate_8_is_not_armed_with_this_class` must change deliberately,
in the same commit, when this happens.

## Why the findings are tiered

Measured on two real repositories before any tiering (round 1: password-named identifier
followed by a quoted literal, or a trailing default argument after a comma, over every
tracked text file):

| repository | tracked files | raw hits | where they came from |
|---|---|---|---|
| framework repo | 19,229 | 142 | 136 default-argument-after-comma hits in 13 files, mostly prose and JSONL data |
| product web app | 863 | 46 | 27 fallback, 18 assignment, 1 connection string; 12 of the 46 were placeholder words |

The raw pattern is therefore unusable as a pass/fail signal. Four decisions took it from
142 and 46 raw hits to 0 and 11 LIKELY hits (exit 0 on the framework repo, exit 1 on the
product web app):

* **Drop the comma as a fallback operator.** `a, "literal"` is any function call. The
  fallback sub-class keeps `??`, `||`, `?:` and the `or` keyword; default arguments are
  recognised only in anchored forms (`getenv(NAME, "lit")`, `.get(NAME, "lit")`,
  `${NAME:-lit}`).
* **Scope by exclusion list.** Prose and data (`*.md`, `*.jsonl`, `*.txt`, `*.csv`,
  `*.log`, `*.lock`, `*.svg`, `*.map`, `*.min.*`, `*package-lock.json`) are out; everything
  else is in. An inclusion list silently misses the next file type; an exclusion list is
  wrong only in the safe direction. Measured: the inclusion list and the exclusion list
  returned byte-identical reports over all 66 repository refs (zero extra hits from file
  types the inclusion list would have missed), so the wider scope costs nothing today.
* **Tier the rest.** LIKELY is a RICH literal (10+ characters, 3+ of lower/upper/digit/
  symbol) outside a test or fixture path. `test-path` and `possible` are listed and never
  fail the run; `placeholder` (a vocabulary word such as an example or default marker) is
  counted and not listed.
* **Rich beats placeholder.** A weak real password often contains a dictionary word, so a
  rich literal outside a test path stays LIKELY even if it contains one. Measured: this
  rule moved zero hits on the 65 repositories, so it costs no precision and keeps recall.

Test and fixture paths are demoted but LISTED, not hidden, because live test-account
passwords are committed there too. The listing cap (25 per tier) never applies to LIKELY.

## Why the report is redacted

The audit's output is stored: recurring-audit logs, goal notes, chat transcripts. A report
that echoed the matched line would re-expose the value into every one of those, once per
run. The classifier therefore extracts the literal only to measure it and emits path, line
number, sub-class, length and character-class letters (`classes=lUds`). The test
`test_each_subclass_is_found_and_the_value_is_never_printed` asserts the value and slices
of the matched line are absent; mutating the row builder to append the line fails it.

## Why a self-check and a population guard

A classifier that silently finds nothing is indistinguishable from a clean repository.
Two guards turn that silence into exit 2 (INCONCLUSIVE): a scan whose in-scope population
is zero, and a built-in self-check that classifies one synthetic hit per sub-class (plus a
test-path twin and a placeholder) before the real scan and refuses to continue if the tally
is not exactly `likely=6 possible=0 test_path=1 placeholder=1`. The self-check also catches
an `awk` that lacks POSIX character classes, the failure that would otherwise be a clean
report on that box.

## Measured, 2026-10-19 (the shipped scanner, each repository at its checked-out HEAD)

* 65 repository checkouts (two product families plus the framework repositories),
  11,663 in-scope text files.
* **LIKELY: 16 hits in 2 repositories** (11 and 5). Zero in the other 63. Every one is a
  password-named identifier bound to, or defaulting to, a rich literal in a non-test script.
  No false positive was observed at this tier.
* possible 3, test-path 31, placeholder 1: all kept off the exit code.
* **Differential vs the prototype** replayed at the same revisions: LIKELY identical in all
  65 repositories. Total non-LIKELY hits differ in exactly 2 repositories, by 1 each, and
  both lines were read (masked) and are the shape the connection-string anchor below was
  written to drop: an identifier assignment (`const password = <expression>;`) and the input
  string of a redaction test. No line in these repositories matched two sub-classes, so the
  de-duplication (pinned by its own test) explains none of the difference.
* **Other basic-auth shapes** (an `Authorization: Basic` header literal, `curl -u user:pass`,
  a `requests`-style `auth=("user","pw")` tuple): 0 hits in 65 repositories, positive-
  controlled on a throwaway repository (1/1/1). Not in the class; revisit if one appears.
* **Mutation check:** 15 mutants of the scanner (leak the matched line, exit 0 on LIKELY,
  promote test paths, demote rich literals, drop the population guard, drop the
  self-check, drop de-duplication, cap LIKELY, ignore each bypass, shrink the scope,
  kill an extractor, honor the commit-scoped override) were each caught by at least one
  test.
* **Parity:** the committed scanner and the edited one produce byte-identical stdout,
  stderr and exit code in 24 of 27 cases over staged and `--scan-head` modes (six fixture
  repositories, with and without `ALLOW_SECRETS_IN_COMMIT`). The other 3 are the intended
  text changes: `--help` gains 7 lines and the unknown-argument message names the new flag.

## What is not in the class

* **Identifiers other than password-named ones.** `secret`, `token`, `api_key` literals are
  outside this class, and g-374-47 measured none of them. Adding them needs their own tier
  and their own false-positive measurement first.
* **A connection string written with spaces around `=`.** The ADO form is `Password=x;`
  with no spaces; requiring that (and a leading delimiter) removed identifier assignments
  such as `password = userInput;` that the unanchored form matched in code (the differential
  measured in g-374-47, above).
* **Comparisons** (`password == "lit"`): a hard-coded check, but a different shape, and one
  that g-374-47 did not sample.
* **History.** HEAD only. A credential removed from HEAD is still in history; rotation, not
  deletion, is the remedy (order and prerequisites: g-374-827), and a history scan is a
  separate decision.

## Cross-references

* `core/scripts/check-no-hardcoded-secrets.sh` header (`WHY --scan-password-class EXISTS`)
* `core/scripts/tests/test_secret_scanner_password_class.py`
* `core/scripts/tests/test_secret_scanner_scan_head.py` (the token audit this mode sits beside)
* `core/config/conventions/secrets.md`, `.claude/rules/no-auto-memory.md`
