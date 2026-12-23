# Rationale: Forge-gap writes (skill-gaps.yaml)

Referenced from `core/scripts/skill-gap-record.py`, the one writer that registers a skill
gap or counts an encounter of one. `.claude/skills/aspirations-spark/SKILL.md` (forge
awareness), `.claude/skills/encode-session/SKILL.md` (Lane 4.4) and `/forge-skill request`
call it; each used to carry the protocol below as prose. This file says why the id, the
slot, the type and the checks are what they are.

## Why {next} comes from the parsed file, never from the length or a print

skill-gaps.yaml is an id-keyed list with no allocator: the writer supplies the id. Ids and
positions drift apart as records are added and removed, so the record at index N-1 can
already hold gap-N, and an id taken from the length collides with it (guard-2159, measured
with gap-063 on 2026-07-31). A printed capture fails the same way from the other end: a
shell result keeps about 1 MiB of a file that runs to several. On 2026-12-06 a capture cut
at 1,048,016 of 2,550,643 characters showed a highest id one below a record the list
already held, so the new gap took that record's id and was folded into it without an error
(guard-7990). Parse the whole file with a script and take the maximum over every id, plus
one.

## Why a refusal is retried once, and never read as success

Both writers refuse, writing nothing:

- duplicate_id: an append whose id an element of the list already carries.
- id_mismatch: a positional set that would replace a record carrying one id with a record
  carrying another. `gaps[<len>]` appends only while <len> is the list's true length. A
  length read before a peer's append, or counted from a truncated print, names a slot that
  already holds a record, and before the refusal the set replaced that record whole at exit
  0 (guard-4739: gap-016, a 1.5 KB forged record, was lost this way).

Either refusal says only that the id or the slot is taken, never that the caller's own gap
landed (rb-3044), so the lane recomputes both values from a fresh parse and writes once
more. A refusal of that retry goes to the ordinary failure branch, so a retry loop cannot
form. To put back a record that a stale write replaced, use meta-set.sh --repair with a
--reason: the daemon skips the id_mismatch check for a declared repair.

## Why the type is always written

A gap's `type` sets the developmental bar the forge gate applies. When it was optional, 22
of 24 gaps had none, and the gate's default decided for all of them (g-115-3131).

## Why a new gap is one whole-element call

A per-field dotpath such as `gaps[<len>].id` raises navigate_error: the path walker
bounds-checks the intermediate segments, not the final key. That dead end pushes a writer
toward rewriting the whole array, which is the operation behind the g-115-3433 corruption.
Writing the whole element at index == length needs no read-modify-write of the array.
Updating an existing gap's array field is a read-modify-write across two daemon calls, so
where a concurrent writer is possible, use _fileops.locked_modify_yaml (guard-661).

The lanes used to mirror each other as prose. On 2026-09-11 encode-session's lane had no
working command while aspirations-spark already carried the whole-object form, and eight
leaf calls failed before anyone read the mirror (g-115-9761, rb-10618). That drift is why
the protocol moved into one script: a lane now passes its judgement (new gap or which
existing one, the type, the encounter) and the script does the write. reflect-on-outcome
Step 8 Q6 still writes by hand and is the next lane to move.

## Why the exit code is checked, and the read-back is a separate question

Before g-115-3177 the lane journalled "gap registered" without reading the exit code. On
2026-07-26 one box hit write_conflict on five of five attempts (g-335-275). The state was
per object and per box, and permanent where it landed until the daemon's write path moved
to locked_rmw with a fresh read (rb-2639, rb-3280), so that box registered nothing while its
journal said it did. The exit code is the write's verdict; the read-back answers a different
question (g-115-3522).

## Why a lookup replaced the size caps (g-378-18783, 2026-12-21)

The lanes judged "does a gap already cover this procedure?" from a print of the whole
store. By then it held 605 gaps in 2.8 MB and one command result showed about 30,000
characters of it (1%), so the judgement missed almost every gap; even one line per open
gap was 79 KB. `{"find": ...}` prints the 10 nearest gaps of any status (the TF-IDF
ranker tree retrieval uses, over name and description), bounded to fit one result. Over
155 later encounters of existing gaps the right gap was in the top 10 for 80% and first
for 54%.

The `max_gaps` (20) and `encounter_log_limit` (5) caps were read only by an audit that
failed on them every run. Enforcing them would have discarded open gaps or their
evidence, and the cross-box merge unions gaps and logs, so a removal comes back on a
concurrent edit.

## Cross-references

- guard-661, guard-1578, guard-2159, guard-4739, guard-7990, guard-3177, guard-4821
- rb-2639, rb-3044, rb-3280, rb-10618
- g-115-3131, g-115-3177, g-115-3433, g-115-3462, g-115-3522, g-115-9761, g-378-17479
- `core/scripts/skill-gap-record.py` (the writer) and its tests,
  `core/scripts/tests/test_skill_gap_record.py`
- `core/scripts/meta-yaml.py` refuse_duplicate_id and refuse_id_overwrite;
  `mind_api/src/meta/meta_yaml.py` holds the same two checks for the daemon
