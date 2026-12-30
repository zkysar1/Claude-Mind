# Rules Loading and `paths:` Scoping

How `.claude/rules/*.md` reaches the model, and how to stop a rule from
reaching it on every turn.

**Status: VERIFIED from the shipped implementation.** Claude Code **2.1.226**
(`claude --version`), measured 2026-08-17 on `uname -r`
**6.8.0-137-generic**. This is not a docs claim and not an inference from
behavior — the loader was read out of the binary. Re-derivation procedure is at
the bottom so a future version can be re-checked rather than trusted.

## The verdict

`paths:` YAML front matter on a rule file **works**, and does exactly what a
preamble diet needs:

| rule has `paths:` | in the always-on preamble? | injected when? |
|---|---|---|
| no | **yes, every turn** | always |
| yes | **no** | only when a touched file matches one of its globs |

So converting a rule to path-scoped is a **metadata change**, not a rewrite. A
rule does not lose its content; it loses its unconditional seat.

## The mechanism

One directory walker, `szt({rulesDir, type, conditionalRule, …})`, is called
twice with opposite values of `conditionalRule`, and each call keeps exactly
the rules the other discards:

```js
// inside szt(), per .md file found under .claude/rules/
c.push(...S.filter(b => o ? b.globs : !b.globs))   // o === conditionalRule
```

- **Always-on pass** — `conditionalRule: false`, called from the main memory
  load for every ancestor directory's `.claude/rules`. Keeps only rules with
  **no** globs. This is the pass that builds the per-turn preamble.
- **Conditional pass** — `conditionalRule: true`, reached through a wrapper
  that takes a FILE PATH. Keeps only rules **with** globs, then filters them
  against that path.

Front matter is parsed before either pass:

```js
function li_(e){
  let {frontmatter:t, content:r} = qp(e);
  if (!t.paths) return {content:r};
  let n = gvo(t.paths).map(o => o.endsWith("/**") ? o.slice(0,-3) : o)
                      .filter(o => o.length > 0);
  if (n.length === 0 || n.every(o => o === "**")) return {content:r};
  return {content:r, paths:n};
}
```

and the wrapper does the matching:

```js
let s = type === "Project" ? dirname(dirname(rulesDir)) : cwd();   // = project root
let a = isAbsolute(file) ? relative(s, file) : file;               // repo-relative
return i.filter(l => {
  if (!l.globs || l.globs.length === 0) return false;
  if (!a || a.startsWith("..") || isAbsolute(a)) return false;     // outside the root
  return ignore().add(l.globs).ignores(a);
});
```

## Semantics that will bite you

1. **Globs are matched with gitignore semantics, not picomatch.** The matcher is
   the `ignore` package (`ignore().add(globs).ignores(path)`). A pattern with no
   slash matches at any depth. This differs from `claudeMdExcludes`, which the
   settings help text says uses picomatch — two glob dialects in one product, so
   do not carry intuition from one to the other.

2. **Paths are relative to the PROJECT ROOT** (the rules dir's grandparent for
   project rules). Write `core/scripts/**`, not `/opt/…/core/scripts/**`.

3. **A file outside the project root can never match.** The `a.startsWith("..")`
   guard returns false before any glob is consulted. So path-scoping a rule
   whose subject files live in a SIBLING repository does not defer that rule —
   it retires it from context entirely. That is sometimes the right trade (see
   the worked example below), but it is never the trade you think you are
   making, so check where the trigger files actually live first.

4. **A trailing `/**` is stripped**: `src/**` becomes `src`, which under
   gitignore semantics still matches the directory and everything beneath it.
   Harmless, but it means `src/**` and `src` are the same pattern here.

5. **`paths: ["**"]` is an escape hatch, not a wildcard scope.** If every entry
   is `**`, the loader discards the globs and the rule stays always-on. Same for
   an empty list. Use it to mark "deliberately unconditional" without deleting
   the key.

6. **A glob the matcher rejects is dropped silently** (`cyt` probes each pattern
   and filters the bad ones, emitting telemetry rather than an error). A
   malformed glob therefore does not fail loudly — it just narrows the rule to
   nothing, or, if all globs are dropped, makes the rule unreachable while the
   file still looks scoped. Positive-control a newly scoped rule; do not assume
   the pattern parsed.

7. **The same key exists for skills** (`skill_paths` appears alongside
   `claudemd_rule_globs` in the glob-validation table). Not investigated here;
   do not assume identical semantics without reading it.

## Measured baseline (before any scoping)

On 2026-08-17, immediately after integrating the first prose-cut commit:

| | bytes |
|---|---|
| `CLAUDE.md` | 59,560 |
| 33 files in `.claude/rules/` | 258,749 |
| **always-on total** | **318,309** |

**0 of 33** rule files carried `paths:`. Largest four:
`run-full-suite-after-deep-code.md` 37,319 · `check-team-state-before-silent.md`
15,572 · `retrieve-before-deciding.md` 13,864 · `verify-before-assuming.md`
13,540.

Consumer-side confirmation that the whole set really is unconditional: all 33
appeared as `Contents of …/.claude/rules/<name>.md` headers in the `claudeMd`
system-reminder delivered to a live session on this box.

## How to observe the preamble (and how not to)

**Do** count the headers in the `claudeMd` block a session actually receives.
The loader emits one `Contents of <path> (project instructions, checked into
the codebase):` header per loaded file, so the header count IS the loaded set.
A fresh session or a post-compaction re-injection both carry the full set.

**Do not** try to recover the preamble from the session transcript
(`~/.claude/projects/<slug>/<sid>.jsonl`). Measured on this box with a positive
control: it is not persisted there. Both apparent hits in a 40k-line transcript
were the probing Bash command echoed back — a `guard-1238@ayoai-mind` self-match. Rule out
self-matches before believing any transcript grep for preamble text.

## Worked example: the first scoped rule

`.claude/rules/gradle-tests-pattern.md` was scoped first, deliberately, because
its enforcement does not depend on the rule text:
`core/scripts/gradle-tests-gate.sh` is a PreToolUse[Bash] hook wired in
`.claude/settings.json`, and `gradle-tests-audit.py` is the detective. Both were
re-run after the edit and are unaffected — the gate still refuses a
package-qualified pattern and prints the full mechanism in its deny message, and
the audit is clean.

Note this rule hits semantic (3): its trigger files live in sibling product
repos, outside this project root, so scoping it removes it from context rather
than deferring it. That is acceptable **only** because the gate carries the
mechanism to the moment of use. Do not generalize the choice — generalize the
question: *if this rule never loads again, what still enforces it?*

## Worked example: three behavioral rules, two scoped (2026-12-26)

**A broad glob saves nothing.** Every session reads files under `core/` and
`.claude/` in its first minutes, so a rule scoped to `core/**` is back for the
rest of the session. Name the few files that belong to the rule's own moment.

| rule | its moment | what reaches the Mind then |
|---|---|---|
| `git-pull-rebase` | the rebase command | The gate's refusal, which carries the whole instruction: the own-merge lane, which also clears a rebase already begun, that a plain `git pull` is safe, never `--abort`, and the logged override. Scoped to the gate's own files. |
| `promotion-cycle` | promoting; and three decisions that touch no file | Scoped to the promotion scripts, runbooks and skills. The decisions (where a framework change goes, no "promote X" goal, no sign-off for infrastructure) are one paragraph in `CLAUDE.md`, because a glob cannot match them. |
| `perception-reaction` | a perception frame arriving mid-turn | **Not scoped.** A frame touches no file, and nothing here shows how Zak-Code treats a rule with both `paths:` and `alwaysApply: true`. Scoping it is worth another 4.6 KB per Claude Code call once either Zak-Code is shown to honor the pin over `paths:`, or the frame itself names the rule. |

`core/scripts/tests/test_scoped_rule_moments.py` holds all three.

## Choosing what to scope

Ranked by how safe the trade is:

1. **Rule has an automated gate that carries its own explanation** — safest.
   The rule text is documentation; the gate is the enforcement.
2. **Rule's trigger files are inside the project root and easy to name**
   (`core/scripts/**`, `mind_api/**`, `.claude/skills/**`) — the intended case.
   The rule appears exactly when someone touches that surface.
3. **Rule is behavioral and fires at a moment with no file trigger** — e.g. a
   rule about how to word a conclusion, or one that governs a decision rather
   than an edit. **Do not scope these.** There is no file to match, so scoping
   them is deletion with extra steps.

Category 3 is the one to be careful about, and it is not rare: a rule that
governs *reasoning* has no glob. Sizing alone will point you at the biggest
files, and the biggest file is not automatically the most scopeable one.

## Re-deriving this on a future version

The CLI ships as a single compiled binary. To re-check after an upgrade:

```bash
B=$(readlink -f "$(command -v claude)")
S=agents/$MIND_AGENT/temp/scratch/$MIND_SID; mkdir -p "$S"
strings -n 6 "$B" > "$S/cc-strings.txt"        # ~2 min, ~550k lines
grep -n 'conditionalRule' "$S/cc-strings.txt"  # the two-pass loader
grep -n 'claudemd_rule_globs' "$S/cc-strings.txt"
```

Avoid `grep -o -E '.{300}<pat>.{300}'` directly against the binary — it does not
finish in a reasonable time on a ~300 MB file. Extract strings once to a file,
then grep the file.

**One recorded false lead.** The binary contains the string `alwaysApply: false`,
which is the front-matter key Cursor uses for exactly this feature. It is **not**
Claude Code's. It comes from a `.cursor/rules/use-bun-instead-of-node…mdc`
template embedded by Bun, which is what the CLI is compiled with. Chasing it
leads to a Bun scaffolding blob, not to a rules loader. The real keys are
`paths` (rules front matter) and `globs` (the parsed result on the loaded entry).

## `description:` and `alwaysApply:` — what a NON-Claude-Code runtime sees (2026-08-29)

Claude Code folds every unscoped rule's full body into the preamble. A Zak-Code Body
does not: its full render is capped at 32 KB total / 8 KB per file (only the first
seven rules by name fit; 27 are dropped with a note), so the coach fleet runs the
**lean rules index** — one line per rule (`- name: summary [path]`, summary ≤ 140
chars) plus a `read_rule` tool. Measured 2026-08-29 over one hour of eight sessions on
a 35B model: 252 turns, **zero** `read_rule` calls, and the summary line was the rule's
TITLE because no rule carried a `description:`. The index line is therefore the only
part of a rule a small-model Body ever sees. Two front-matter keys fix that; Claude
Code's loader ignores both (its only rules key is `paths`, verified above):

| key | who reads it | contract |
|---|---|---|
| `description: "<imperative>"` | Zak-Code lean index (and any Cursor-style loader) | ≤ 140 chars, one sentence, the rule's imperative — not its title. Every rule carries one; `core/scripts/tests/test_rules_frontmatter_index.py` pins length and presence. |
| `alwaysApply: true` | Zak-Code (ADR-0105) | the FULL body rides in the prompt ahead of the index (8 KB per-file cap — the test pins that a pinned body fits) and is folded first under the full render. Budget ≈ 25 KB across pins by the test's formula — a ceiling, not a guarantee that the index fits (see "The always-on core" below). **Pinned now: `perception-reaction`, `return-protocol`, `verify-before-assuming`** — the always-on core decided 2026-09-28 (g-374-171) and applied by g-374-160 the same day. The pins it replaced (2fa1504d78; 971fbcaead): `return-protocol`, `verify-before-assuming`, `read-before-edit`, `no-scratchpad`, `plan-completion-verdict`. **A resident also carries one pin from OUTSIDE the framework** (since 2026-09-30): its boot recipe re-plants a companion-safety rule, `alwaysApply: true`, in the Zak-Code USER rules root (`~/.config/zakcode/rules`, which the resident cannot rewrite). It counts against the same budget. |

**A line that wants an act names the command (g-391-228).** The line of `user-interaction` named the respond skill, and in
a run whose seed carried it the Mind answered four messages from a person with no lookup before any of them. It now names
the lookup itself, the tool that runs it and the order. Claude Code reads the body, which still routes to respond.

A rule that had no front matter gained a block; a rule that already had `paths:` gained
the keys inside its block. The HTML-comment `domain-leak-exempt` marker on rules without
front matter still sits below the block (the scanner greps the whole file). Byte cost:
+125 lines / ~5 KB across 34 files, paid on every Claude Code turn — accepted with a
`size-budget-override` because the alternative was 34 rules a Body never applies.

### The always-on core (decided 2026-09-28, g-374-171)

`perception-reaction` has to ride in full. The run grade's perception checkpoint scores
"delivered but never reacted to" as a C and wants the rule's `perception-reaction:`
diary line, a format its index line cannot carry (g-373-160: 0 reads of the body over a
195-frame run). Pinning it on top of the five pins at 2fa1504d78 costs 26,272 > 25,000,
so pins had to leave.

**The binding constraint is a served resident's render, not the test.** A resident sees
absolute workspace paths (~136 chars per rule path), so an index line averages 300 chars
and the index for 35 unpinned rules takes 10,859 chars — not the ~8 KB the test comment
assumed. Measured with Zak-Code's own `render_index()` (its rules module is identical at
the vessel's build 6bbeac84) over the 37 rules at 2fa1504d78 plus the planted findings
rule:

| pin set | test formula | resident slack | index lines lost |
|---|---|---|---|
| HEAD as is (perception-reaction not pinned) | 21,123 | +1,234 | 0 |
| + perception-reaction, drop none | 26,272 | -3,614 | 12 |
| + perception-reaction, drop `no-scratchpad` | 24,320 | -1,945 | 7 |
| + perception-reaction, drop `plan-completion-verdict` | 24,024 | -1,670 | 6 |
| + perception-reaction, drop `read-before-edit` | 22,486 | -121 | 1 |
| + perception-reaction, drop `no-scratchpad` + `plan-completion-verdict` | 22,072 | -1 | 1 |
| + perception-reaction, drop `read-before-edit` + `no-scratchpad` | 20,534 | +1,548 | 0 |
| **+ perception-reaction, drop the three below** | **18,286** | **+3,492** | **0** |

Applied (g-374-160, 2026-09-28): the test formula reads 18,286, as predicted. The same
`render_index()` (Zak-Code 750449d) at a 99-char resident workspace path, over the 37
fleet rules WITHOUT a planted findings rule, renders 28,902 chars: slack +3,786, 34
index lines, 0 omitted, and the perception-reaction body sits under the pinned header.
The same measurement before the change read +1,528 and 32 lines. Each reading is about
294 chars above the table's. That is one index line: the planted findings rule, which
this measurement did not include.

Test formula: `min(len(body), 8192) + len(stem) + 5` per pin — no-scratchpad 1,952,
plan-completion-verdict 2,248, read-before-edit 3,786, perception-reaction 5,149,
verify-before-assuming 6,422, return-protocol 6,715. Slack: 32,768 − 80 (the renderer's
note reserve) − the full render length. Below zero, the renderer drops index lines from
the alphabetical tail, `user-interaction` first.

Leaving. Each keeps its index line, which carries its imperative. Claude Code ignores
`alwaysApply`, so nothing changes there.
- `no-scratchpad` has no referent on Zak-Code. That harness injects no scratchpad
  directory, and there the word names the model's reasoning channel.
- `plan-completion-verdict` is said by Zak-Code itself when the last plan step closes:
  its verdict rail (ADR-0108, `update_plan`'s `_COMPLETE_HINT`). The rail landed 45
  minutes after the pin (971fbcaead) for the same complaint, and it is in the vessel's
  build. The rule file itself was retired on 2026-12-19 (g-306-795), with
  `no-auto-memory`: on Claude Code the `plan-completion-reminder` hook and the
  auto-memory setting in `.claude/settings.local.json` do those two jobs. That is two
  fewer index lines than the table above measured.
- `read-before-edit`'s index line is the whole imperative. Zak-Code's edit tool also
  refuses an `old_string` that does not match exactly once, so a stale-context edit
  fails loudly. 95699a6fe2 pinned it in a batch of four, with no measurement specific to
  it.

Staying:
- `perception-reaction`, for the reason above.
- `return-protocol`. An index line can name the terminal call but not which call ends
  which turn, and a turn that ends on text ends a served run.
- `verify-before-assuming`. It carries six distinct signal rules; its index line
  carries one.

Before adding a rule or a pin, re-measure the RENDER, not just the test. The +3,492
margin above no longer holds for residents. It was measured without the planted findings
rule and before the planted safety pin. Measured 2026-09-30 with the same `render_index()`
(Zak-Code 71be630) over the 37 fleet rules, the findings rule, and the safety pin:

| resident workspace path | render | slack | index lines lost |
|---|---|---|---|
| 136 chars, without the safety pin | 30,502 | +2,186 | 0 |
| 136 chars | 32,041 | +647 | 0 |
| 146 chars (the longest on the shared filesystem: 4 of 138 workspaces; 124 are 99) | 32,391 | +297 | 0 |
| 155 chars | 32,410 | +278 after the drop | 1 |

At the longest real path the margin is about ONE index line. The next rule added to
`.claude/rules/` drops an index line (the alphabetical tail) on those residents, unless
something is unpinned or the paths get shorter. Printing workspace-relative paths in the
index line would free 3,500 more chars (the path share falls from 4,790 to 1,290). That
is a Zak-Code change and is not decided here.

The planted aspire rule (`act-through-your-body`, bootstrap step 3.69, g-377-77) is that next
rule. Re-measured 2026-10-02 with `render_index()` (Zak-Code d7e9a10, the build the vessel
runs) over the 37 fleet rules, the findings rule and both pins (safety, no-money), at exact
workspace path lengths. The harness reproduces the values above (32,041 / +647 at 136 and
32,391 / +297 at 146 with the safety pin alone), so it is validated:

| resident workspace path | slack before | slack after | fleet index lines pushed out |
|---|---|---|---|
| 99 chars | +1,683 | +1,383 | none |
| 120 | +948 | +627 | none |
| 136 | +388 | +51 | none |
| 137 | +353 | +15 | none |
| 138 | +318 | +258 | `user-interaction` |
| 146 | +38 | −22 | `user-interaction` |
| 155 | +19 (one line already dropped) | +23 | `stop-hook-compliance`, the second |

The rule's line costs 300 chars at a 99-char path and 337 at 136 (g-377-77). It fits through a 137-char
path; from 138 chars up it pushes the alphabetically last fleet rule's index line out, as the
paragraph above predicted for the next rule. The path counts (124 of 138 workspaces at 99,
4 at 146) are from the 2026-09-30 measurement, not re-measured. The Environment-Server test
`test_aspire_rule_planted` holds a ceiling on the rule's name plus description (160 chars), so
growing either forces this measurement to be redone.

## Cross-references

- `.claude/rules/gradle-tests-pattern.md` — the first scoped rule
- `core/config/conventions/retrieval-triggers.md` — what loads on demand vs
  always; this file is the always-on half of that picture
- `.claude/rules/verify-before-assuming.md` — the positive-control discipline
  applied to the transcript negative above
