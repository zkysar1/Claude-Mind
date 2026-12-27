# Destructive-Op Gate (guard-939@ayoai-mind, archive-before-delete)

`core/scripts/destructive_op_gate.py` turns the honor-system rule
`.claude/rules/archive-before-delete.md` into a PreToolUse[Bash] refusal. It is
called from `core/scripts/bash-store-write-guard.py` (already registered on the
Bash matcher, so no hook-definition change) after that hook's store-write and
store-parse checks, and again on its `STORE_WRITE_GUARD_OVERRIDE` branch: the
override waives the store-write refusal only. Registry row: `destructive-op-gate`
in `core/config/gates.yaml`. Design reasons: `core/config/rationale/destructive-op-gate.md`.

## What is refused

| Half | Refused when | Needs |
|---|---|---|
| LOCAL | a recursive `rm` (`-r`, `-R`, `-fr`, `--recursive`) names a **non-empty directory** that is governed | proof (below) in the same command |
| REMOTE | a command matches an entry of the world registry (below) | nothing: it is refused outright and names the canonical executor |

**Governed** = an agent directory, a direct or deeper child of `WORLD_PATH` or
`META_PATH`, any ancestor that contains one of those roots, and the filesystem root.
Roots resolve through the bound agent's `local-paths.conf`, the way the path hooks do.
On a POSIX host a name that matches no root is read again as the directory it leads to, with
every link on the way followed, as `rm` follows them (and again with only the links in front of a
later one followed, so a link inside a root that leads out of it stays inside), and a root configured through a link
counts under both names: where `world` is a link to `WORLD_PATH`, `rm -rf world/knowledge` is refused.
A variable the gate cannot read is not followed, but the path in front of it is (`rm -rf world/$X` is refused).

**Exempt** (not data the system cannot regenerate): any path component in
`temp tmp scratch __pycache__ .pytest_cache node_modules .cache`; anything under
`agents/<agent>/sessions/<SID>/`; a target that does not exist, is empty, is a file, or is a
symlink named without a trailing slash (removed as the link alone). A command that
`mkdir`s a wildcard target itself is exempt for that target.

A governed target the gate cannot resolve (`rm -rf agents/$X` with `$X` unset) is
**refused**: measuring nothing must never read as nothing wrong (guard-2560@ayoai-mind). A path
that STARTS with an unresolved variable is only noted (`unresolved_target:`).

## Path spelling (Windows hosts)

On a Windows host (`os.name == "nt"`; `Ctx.win`, which tests set through the
`is_windows` constructor argument) the roots and every target are compared in ONE
spelling: backslashes become `/`, an MSYS `/c/x` becomes `c:/x`, the drive letter and
every segment are lower-case (Windows paths are case-insensitive), a drive-letter path is
absolute, and a relative target resolves against the payload cwd as tracked through `cd`.
The path the gate reports and asks the filesystem about is `c:/...`. A POSIX host reads
none of this. The tests inject `is_windows=True`, so the Windows branch runs on every box.

## The proof

```
ARCHIVE_COPY=<archive dir | .tar | .tgz> rm -rf <target>
```

The assignment may be inline, assigned earlier in the command, or `export`ed earlier
in it. The gate does not trust the token: it re-reads both trees and requires, for every
regular file and symlink under the target, the same relative path in the archive
(directly or under the target's basename) with the same size and sha256 (guard-6388@ayoai-mind,
guard-6946@ayoai-mind), a top-level `RECEIPT` / `RECEIPT.*` of at least 40 bytes that names the
target path or basename (`archive-before-delete.md` step 6; beside the tarball for a
tar), and an archive that is not inside the target nor the target inside it.
Budgets: 50000 files, 512 MiB hashed (archive and target reads both count), 20 s; over
budget refuses. **A copy made by the same command cannot satisfy it** — the archive is
read at hook time, so archive, verify, THEN delete are separate commands.

The refusal names this proof and no override. Do not add a waiver flag (guard-5502@ayoai-mind).

## A WORLD_PATH target on an own-cloud store (g-115-14911)

On an own-cloud box `WORLD_PATH` is the synced world store, and the proof above ends in a plain `rm`. The gate lets that `rm` run once the archive verifies, and on that store it does not stick: `world_delete.py` gives it as the reason the tool exists ("On own-cloud a plain delete does not stick"; guard-7748@ayoai-mind). Observed 2026-11-11 (the relay behind g-115-14911, from g-376-362): an `rm -rf` of a world directory returned 0 and listed clean, and about two minutes later 132 of the 161 deleted files were back. Plausible mechanism (inferred, not re-verified: the sweep log on the box that re-read this on 2026-12-18 starts 2026-12-16, so that window is not in it): the store copy survives a local `rm`, and the own-cloud sync materializes a file that is absent locally.

The tool that makes a world delete stick is `core/scripts/world-delete.sh` (`world_delete.py`): it archives each file offsite and verifies the copy, records the deletion in `world/deletions.jsonl` where every box reads it, deletes both lanes and reads back. It is a dry run until `--apply`.

The refusal for a `WORLD_PATH` target therefore ends with that command, in both branches that finish in a plain `rm`: no proof at all, and a proof that does not verify. The text is added only when the target's label is exactly `WORLD_PATH`. For `META_PATH`, an agent directory, and an ancestor that contains a governed root (the world root itself reads `contains WORLD_PATH`) it would send the reader to a tool that cannot take the target, because `world-delete.sh` takes world-relative paths (guard-5593@ayoai-mind). Like the rest of the refusal it names no bypass flag; the tool's own refusals (a JSONL store, the tree index, a file live text still cites) are listed in its docstring.

`world-delete.sh` takes **file paths, not directories**. Measured 2026-12-18 (g-115-14911) on a world directory of 15 files: the dry run for the directory read `SKIP <dir>  absent from the store and from this box` (`PLAN delete=0 refuse=0 skip=1`), the dry run for one file inside it read `DELETE <file>  bytes=2041` (`PLAN delete=1 refuse=0 skip=0`), and neither wrote a row to the record. To remove a tree, pass every file under it, one path each, or a `--from-file` JSONL. Teaching the tool a directory is a larger change with its own consultation; the refusal says what the tool takes today.

`world-delete.sh` is a script that deletes internally, so this gate does not see its calls (Known limits): its own archive, record, delete and read-back is the protocol that holds there.

Pinned in `test_destructive_op_gate.py` by `test_world_path_refusal_*`, `test_world_delete_is_named_only_for_a_world_path_target` and `test_hook_deny_payload_for_a_world_path_*`: ten single-site sabotages of the note, one per property, are each killed (`mutation-partition-proof.sh`, 10 of 10).

## The remote registry (world overlay)

`world/config/destructive-op-registry.yaml`, read through `_world_config`; absent or
malformed means inert. The core ships no verb list: the domain names its own.

```yaml
remote:
  - id: widget-store                  # reported in the refusal
    program: cloudcli                 # argv[0] basename once wrappers are stripped
    prefixes: ["store rm", "store rb"]  # leading positionals; the LAST word of each must pass the prefilter
    require_flags: ["--delete"]       # optional: every flag must be present
    arg_regex: "widget-prod"          # optional: must match the joined arguments
    on_unresolved: refuse             # optional: refuse when an argument is an unresolved variable
    why: "production widgets"         # shown in the refusal
    use_instead: "widget-graveyard.sh"  # the executor that archives, verifies, deletes and receipts
wrappers: { "cloudcli-wrap.sh": "cloudcli" }   # wrapper script basename -> program
value_options: ["--region", "--profile"]       # options that consume a value (a default list applies when absent)
remote_exec_wrappers: ["remote-shell"]         # a quoted argument runs elsewhere: remote entries only
```

The hook rejects most commands before building a context, on a fixed vocabulary
(`prefilter`: `rm rb rmdir unlink shred delete remove purge destroy terminate drop sync
truncate wipe erase prune`). A prefix whose last word is outside it can never fire.
After every registry edit run:

```
py -3 core/scripts/destructive_op_gate.py --check-registry     # rc 1 on any inert or over-broad entry
```

## Failure posture and telemetry

Every internal fault **fails open** (a broken gate is recoverable, a fail-closed one
stalls every loop) and is reported in the verdict's notes; a missing gate file reads as
"could not run", never as a block (guard-5430@ayoai-mind). Hits go to
`core/logs/hook-fires/store-write-guard.jsonl`: kind `deny-destructive` and
`fail-open-destructive`. Notes: `partial_parse` (an unclosed quote: the text before the
break is checked, the command it broke inside is dropped), `unresolved_target:<raw>`,
`unresolved_remote:<id>`, `registry_entry_error:<id>`, `verified:<path>:<why>`.

Five rows in the live log were written by the build itself, not by traffic, and the
log was left append-only: two `deny-destructive` rows (2026-11-01T10:40:21 and :22,
a smoke test that sent a governed `rm -rf` payload through the real hook entry; nothing
ran) and three `fail-open-destructive` rows (2026-11-01T11:08:45, 11:15:55, 11:42:21,
command `git status`, error `'NoneType' object has no attribute 'registry'`). The
three came from mutation runs: with the prefilter check sabotaged, a test that did not
redirect `PROJECT_ROOT` or capture `_log` reached `evaluate(cmd, None)` and logged to
the live file. That test now isolates both. Any test that drives `_destructive_check`
in-process must do the same, or a red run pollutes the live telemetry.

## Known limits

Not seen by a Bash-visible check: a delete typed inside an interpreter program
(`shutil.rmtree`, a cloud SDK), `find -delete`, `git clean`, a script that deletes
internally (its own protocol must hold), a variable at the START of a path, a `cd`
through a variable, `xargs rm`, a program fed to a shell by here-string or pipe
(`bash <<< "rm -rf x"`, `echo "rm -rf x" | bash`: only a heredoc body and `bash -c STR`
are read as code), and the race between this check and the delete. The archive's
durability (no retention clock, outside every sync root) is a human judgment the gate
cannot see. The device-path detector (/dev, /proc, /sys) reads cp, ln, mv, install, rm,
truncate and redirects only: `dd of=`, `tee` and a path built inside a script are not read. It
refuses a verb on ANY device path (/dev/shm files aside, judged on the normalised path), a
redirect or a non-forcing cp or ln except to the usual sinks, an unresolved suffix after a device
root (`/dev/$f`), and `-t` targets; `bash -o NAME -c STR` is unpacked. g-378-19993 measured it over
94,450 recorded Bash calls of one transcript: 2 device-path refusals (both `rm -f /dev/null`
shapes), and the wrapper's device needle started the guard on 2 calls, with a positive control
(`ln -sfn x /dev/null`) refused. These are stated so a green run is not read as total coverage. Each limit
is pinned by a `test_known_limit_*` case, so closing one is a deliberate edit.

A script that deletes internally can hold the same proof by calling
`verify_archive(target, archive)` from this module right before its delete, with a
top-level `RECEIPT.*` in the archive naming the target. housekeeping-tick lane T does
this (g-115-9955).

## Measured (2026-11-01)

Replay of 160248 recorded Bash calls (21 transcripts), every classified target treated
as an existing non-empty directory so the result is an upper bound: 4 local refusals,
all probe or fixture directories, and with the world registry loaded 1 more (a typed
`s3 rm` against the synced store's graveyard prefix); 0 fail-open; at most 1 call over
250 ms; 28 to 39 s for the whole corpus across runs. Positive and negative controls run first.
14 commands (registry loaded) end in `partial_parse`; `bash -n` rejects all 14, and
accepts 400 of 400 sampled commands the gate parsed completely, so the partial parses
are faithful to bash, not gate losses. 77 mutations over 22 cases are all killed
(`mutation-partition-proof.sh`, run without a `control_cmd`; every mutation is a
single-site edit). The Windows path branch is held to the same bar: 27 single-site
mutations over 55 test rows, all killed. Method for re-running after a change: iterate the tool_use Bash
commands of the transcripts, override `_is_data_dir` to return True, call `evaluate`,
and assert the controls before trusting the count.

The here-string case is why replay alone is not enough: of 225 recorded commands
containing `<<<`, 49 pass the prefilter, and the first build mis-parsed 6 of them: its
second `<` read as a heredoc opener, so the substitution after it was never lifted and
at the next newline the rest of the command was swallowed as that heredoc's body. Text
was dropped in 4 of the 6 (3 of those tails held a deletion verb); in the other 2 a
substitution was left unlifted. None held a governed delete, so no verdict changed, but
`read X <<< "$(rm -rf <governed>)"` was allowed through until a probe found it; a
recorded corpus only shows the shapes people happened to type.

## Cross-references

- `.claude/rules/archive-before-delete.md` — the rule this enforces
- `core/scripts/tests/test_destructive_op_gate.py` — 301 cases incl. the real hook entry point and the Windows spellings
- `core/config/rationale/destructive-op-gate.md` — why the parser is built this way
- `core/config/conventions/governed-store-write-classes.md` — the store-write half of the same hook
