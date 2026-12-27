# Secrets & Credentials Convention

## File Locations
- `.env.example` — Committed template at repo root. Key names + descriptions.
- `.env.local` — Gitignored values at repo root. User-managed.

## Access Pattern
- Check: `env-read.sh has KEY_NAME` (exit 0 = present)
- Check several: `env-read.sh has KEY_A KEY_B` prints `KEY: true|false|unknown (<reason>)` per key; exit 0 = all present, 1 = one is false, 2 = none false but one unknown
- Read: `env-read.sh value KEY_NAME` (consume in same Bash call)
- Register new: `env-read.sh register KEY_NAME "description"`
- Status: `env-read.sh status` (JSON array of all keys)
- Missing: `env-read.sh missing` (JSON array of missing keys)

All backed by `core/scripts/env.py` (Python 3, stdlib only).

## Naming
- Key names: `UPPER_SNAKE_CASE`

## Security Rules
- Credential values MUST NEVER appear in journal, knowledge tree, working memory,
  handoff, or any file in `world/`, `<agent>/`, or `meta/`
- When using `value`, consume in the same Bash invocation (shell variable, not disk)
- If an API response echoes the credential, redact before writing to `world/`, `<agent>/`, or `meta/`

## Command Lines Are Not A Secret Channel
- A credential passed as a command-line argument (a header, user, data or URL-query argument of curl, or of any other
  tool) is readable by every local process from `/proc/<pid>/cmdline` for the life of the call, and by anything that
  dumps command lines (ps, a crash dump, a support bundle). Never interpolate one into argv.
- curl with no request body on stdin: `curl ... -K - <<CFG`, with `header = "Name: $VALUE"` inside the here-doc.
- curl with stdin already carrying the body: `curl ... -K /dev/fd/3 ... 3<<<"header = \"Name: $VALUE\""`. Escape
  backslash, double quote and newline in the value first: a newline inside a quoted config value starts a new
  directive (`output=PATH` writes a file), a bare carriage return does not (curl 8.5.0, measured).
- A bash-builtin `printf` piped into `curl -K -` is clean too, because a builtin is not a process; `/usr/bin/printf` and
  `env printf` put the value in their own argv (measured at 50 Hz: 0 sightings for the builtin, 232 for the external).
- An unreadable `-K` config makes curl exit 26 and send nothing: a loud failure, never an unauthenticated request.
- Verify a fix with a /proc sampler that prints predicates only (counts, never the value), with a matcher control and an
  enumerator control firing in the same run. A zero without both is UNMEASURED, not clean.
- Enforced by `core/scripts/tests/test_core_credential_argv_ratchet.py` over the framework tree, through
  `core/scripts/credential_argv_census.py`; the domain trees run the same engine in the domain suite. The allowlist
  only shrinks, and every entry carries its reason.

## Missing Credential Flow
1. Skill calls `env-read.sh has KEY` → missing
2. Skill creates `user_action` goal with `participants: [user]` (if not already exists)
3. Skill falls back to unauthenticated alternative or skips
4. Boot Phase -0.5 also detects missing keys and creates user goals
5. Session-end Step 8.7 recaps all user goals
6. Boot Step 0 auto-completes user credential goals when key appears in .env.local
