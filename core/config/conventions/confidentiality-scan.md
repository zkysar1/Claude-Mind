# Confidentiality Scan (planted-tree gate)

The promotion chain plants a framework tree into downstream repositories, and a
downstream repository can become public. So the tree that is about to be committed
and pushed must be read for private data first, and a tree that cannot be read must
not ship. This convention is the contract of that gate: where it runs, what it
checks, what its exit codes mean, and how to clear a block.

Origin: owner directive 2026-10-21 (g-115-13015). Client, host and network names,
cloud resource identifiers and personal addresses had reached a downstream tree
because the plant PRESERVES what the destination already holds and nothing read the
planted result for it. Chain mechanics: `.claude/rules/promotion-cycle.md`; run
procedure: `promotion-runbook.md`.

## Where it runs

| Site | When | On a bad verdict |
|---|---|---|
| `seed-transplant.sh` Step 12.4 | on the destination as it will be committed, BEFORE `git add -A` | exit 12 / 13, nothing staged, HEAD unmoved |
| `promote-to-upstream.sh` Step 5.5 | on the planted tree, BEFORE any push | exit 12 / 13, no push, no PR, no merge |
| standalone | any tree, any time | the scanner's own codes |

```bash
bash core/scripts/confidentiality-scan.sh <tree> [--source <repo>] [--verdict-out F] [--pr-body-out F]
bash core/scripts/confidentiality-scan.sh --gate <tree> ...      # pipeline exit vocabulary
```

Promote also puts the verdict section in the PR body, and its `--auto-merge` arm
tests the verdict again before it merges. Step 5.5 already stops a non-clean run, so
that second test is the merge decision defending itself, not a second policy.

Staging to downstream is a pull and runs no plant (`pull-promotion.md`), so this
push-side gate is where the published tree is read.

The seed site runs only on a plant that commits. A plant run without a commit stages
nothing and is not scanned, so scan its tree standalone before anyone commits it.

## Exit codes

| Scanner | Meaning | `--gate` / pipeline |
|---|---|---|
| 0 | CLEAN | 0 |
| 3 | BLOCKED: private data found | 12 |
| 4 | COULD NOT RUN (unreadable registry, rules failed their own canaries, unreadable tree) | 13 |
| 2, a crash, a missing interpreter, anything else | not a verdict | 13 |

Only 0 is a pass and only 3 is a verdict. A mapping that treated "not 3" as a pass
would publish on the day the scanner broke, so `--gate` maps every other code to 13
in one place. `promote-to-upstream.sh` keeps a plant's own 12 / 13 distinct from a
generic plant fault.

## What it checks

Protected names are DERIVED at run time from the SOURCE repo's deployment registry
(`core/config/environments/*.yaml`) and the fleet manifest (read at both of its
locations, see "The fleet manifest source" below), and never typed into a
shipped file. Every finding carries a class and a rule:

| Class | Rules |
|---|---|
| named-entity | registry-entry, path-name, derived-name, derived-identifier, derived-address, owner-term, owner-term-path (the optional owner list, below) |
| network-cloud-id | tailnet-ipv4, tailnet-ipv6, tailnet-name, windows-default-hostname, private-ipv4, cloud account ids, ARNs, resource ids, object-store URIs |
| personal-id | email |
| secret | access-key ids, private-key blocks, VCS / chat / API tokens, signed web tokens |
| compliance-vocab | regulatory acronyms, contract language |
| scan-integrity | unscannable (a file over the size cap), opaque (a compressed container the scan cannot read inside) |

The scanner holds the vocabulary, built from fragments; this file lists none of it.
A short allowlist of conventional example values (documentation domains, reserved
test addresses and ranges, placeholder account ids, and the numbered placeholder form
an owner redaction writes for a fleet address) keeps fixtures and redacted files
passable. The address placeholder relaxes the shape rule only: an address the fleet
manifest actually holds is derived and caught exactly, whichever range it sits in.
A placeholder bucket name is decided label by label (split on hyphen, underscore and
dot): it passes only when every label is made of placeholder words and digits, or the
name carries a template character, so a real name that merely contains a placeholder
word is still caught. For the email rule, an `@` in the authority part of a URL
(credentials before the host) is not an address; one in a URL's path, query or
fragment is.

Recall limit: the name rules see only the names the registry, the fleet manifest and the
optional owner list (below) hold. A deployment, client or host named in none is invisible
to them (the address, secret, cloud-id and vocabulary rules still apply), so declare
every deployment in the registry instead of typing its name into a file. A protected name found by hand that
the scan missed is a gap in the scan to report and fix, never evidence that the tree
was clean. Names also match as whole words: a name must be bounded on both sides by
something other than a letter or digit (a hyphen, underscore, dot, space or other
punctuation all count), so a name glued into a longer token (CamelCase, a digit
suffix, a run-on form) is not matched. That is a deliberate precision trade, and it
makes the name rules a floor, not proof of absence.

The file set is what the commit would carry: tracked files plus untracked files git
does not ignore. A symlink is read, not followed: its own name and its target text are
scanned, so a link cannot carry a name the tree's files do not. An unreadable or
oversized file is a finding, never a skip, and so is a compressed container (gzip,
zip, bzip2, xz, 7z, zstd, rar): the scan cannot read inside one, and a clean verdict over it
would be a claim about nothing. UTF-16 text is decoded before the rules run. Text that
is merely encoded (base64 and the like) is out of scope: the scan reads what the tree
says, not what it could be turned into. A tree with no readable file is COULD NOT RUN
(exit 4), never CLEAN.

## `public_name: true`

A registry entry may declare that its NAME is framework lore: the deployments of the
promotion chain are named in shipped rules. That is the only way a deployment name
can appear in shipped text.

- The default is PROTECTED, so a new registry entry is fail-closed until someone
  declares it.
- It covers name fields only. The entry's resource ids (buckets, tables, addresses)
  stay protected.
- The path rule reads the SOURCE registry: a non-generic entry in the planted tree is
  allowed iff its stem is declared public THERE, never by a marker in the planted copy.
  The generic default entry is always allowed. Content rules still run on an allowed
  entry.

To reverse a declaration, delete the line; the next plant that names the deployment
is blocked until it is restored or the naming is removed.

## Preserved files are scanned too

The seed engine preserves what the destination already holds (registry entries,
backup directories, deployment-local files). The gate scans the whole destination
tree about to be committed, so a leak that is ALREADY at a destination blocks every
plant until it is removed there. That is intended: it is the persistence path the
gate exists to close.

There is no bypass. No in-file exemption marker applies to these classes, and the
promotion drift override and the plan override do not reach the gate.

## The verdict never carries the matched text

Operator output lists `path:line  class/rule  fp=<8 hex>`: where and what kind, plus
a short hash for correlating repeat findings. The matched text is never printed or
stored. The PR-body section carries counts, the class list, and a tree digest binding
the verdict to the exact content scanned; it names no path. The operator listing is
not safe to paste into a pull request or board post either: for a path-name or
registry-entry finding the path IS the name, and a blocked listing says so.

Counts are exact; the listing is capped (per file-and-rule and overall) and says so.

## The rules test themselves

Every run first executes in-process canaries: a positive and a lookalike negative per
shape rule; a probe derivation that must be matched by name, identifier and address;
the path rules on a registry-entry path and on the generic entry; a synthetic fleet
manifest at each of its two locations (below); and a two-file tree
walk that must find its planted positive through the same path the real scan takes. A
rule that no longer matches its own positive exits 4, so a broken regex becomes exit 13
instead of a confident clean. A verdict is only as good as its instrument; the canaries
are how a silent zero is made loud. A run that derived no protected terms at all says
so in its summary (a WARNING that only the shape rules ran) instead of printing a clean
tree as if the name rules had looked.

## Clearing a block

1. Read the findings: paths and rules.
2. Fix it where it lives. Private content leaves the framework tree (domain content
   belongs in the deployment's own stores); a leak already at a destination is
   removed at that destination's tip.
3. Re-run the standalone scan on the tree and only then re-plant.

Rewriting history and changing a repository's visibility are the owner's decisions
and are outside this gate.

## The owner-term source (g-115-13016)

The names above come from the registry and the fleet manifest, so the scan cannot see
the literals that belong to a deployment's owner (a person's name, a handle, the
workspace directory). Those live in a deployment-local overlay under the world
directory, `config/seed-local-scrub.yaml`, which no plant carries: its `rules:` rewrite
them out of a plant and its `sentinels:` list names what a clean plant must no longer
contain. That list is an OPTIONAL second term source of this scan, read at run time by
`_seed_local_overlay.py` from the overlay the source's seed manifest points at. It is
one list in one place, and both plant steps already call the scan, so it needs no gate
of its own (fleet-manager decision, board msg-20261022-035623-bravo-077).

- A finding is `named-entity/owner-term` (in a file, with its line) or
  `named-entity/owner-term-path` (the term is in the path, line 0), plus the
  fingerprint, never the term. A path finding's listing carries the term in the path
  itself, like `path-name`.
- Matching is literal, ASCII case-insensitive and NOT whole-word: a handle or a
  workspace name is glued into slugs, paths and run-on tokens, and a word boundary
  would make exactly those terms dead. Binary and UTF-16 files are read like every
  other file. `LICENSE` is exempt by exact name, at any depth (the copyright holder is
  named there).
- Counts per source are in the summary and the verdict: `terms by source: registry ...;
  fleet manifest ...; overlay N sentinel(s)`. A zero is DECLARED in so many words (the
  overlay file is absent, the overlay lists none, or the source's seed manifest names no
  overlay) and each says nothing was checked for deployment-local sentinels. The
  PR-body section says the same and carries no value.
- A PRESENT overlay that cannot be read (empty, not a mapping, an empty sentinel) is
  COULD NOT RUN (4; 13 through `--gate`), never a clean tree (rb-100152@ayoai-mind). An ABSENT one
  is not an error: a destination whose source is already scrubbed needs none.
- Built-in canaries: every run plants a synthetic term (upper-case, glued into a longer
  word, inside a path, in a path name, in a two-file tree) and the rule must report it,
  and a lost `LICENSE` exemption must show. Then EACH listed term is planted in three
  real shapes and must be reported, or the run is COULD NOT RUN naming the term's
  ordinal and never the term (guard-6233@ayoai-mind: a term that matches nothing reads exactly like
  a clean tree).
- There is no override. Fix the file at the SOURCE (a neutral placeholder; a hard-coded
  default becomes configuration) and re-plant. To retire the source, empty or delete the
  overlay's `sentinels:`; the scan then declares a zero.
- Neither this scan's source nor its tests carry a term: the values are read at run time
  and the fixtures are synthetic.

## The fleet manifest source (g-115-13036)

The fleet manifest lists a deployment's machines, so a node's address and its qualified host name are protected
terms (finding `network-cloud-id/derived-address`). It is deployment data: since g-115-13016 the
current one lives in the world directory, `<world>/config/fleet-manifest.yaml`, and no plant carries it. Older tags
still ship one at `core/config/fleet-manifest.yaml`. The scan reads BOTH locations and counts each on its own:

- `source tree`: `core/config/fleet-manifest.yaml` of the `--source` repo.
- `world`: `<world>/config/fleet-manifest.yaml` of the world the scan runs in, resolved the way the owner-term
  overlay is resolved (`MIND_WORLD` pins it, else the agent's `local-paths.conf`; `_world_config.py`). It is the
  scanning box's own copy: a box that holds none reads none, and says so.
- The two lists are unioned; a node listed in both counts in both. `fleet_nodes` in the verdict is the sum, and
  `fleet_nodes_source` / `fleet_nodes_world` with `fleet_source_state` / `fleet_world_state` (`read`, `absent`, or for
  the world `unresolved`) give the split. The summary line and the PR-body section state both, for example
  `fleet manifest source tree: no file, world: 3 node(s) -> 3 address(es)`.
- A zero is DECLARED in so many words (`declared zero: no fleet node was read, so nothing was checked for fleet
  addresses or qualified host names`), in the summary and in the PR-body section, whether both files are absent, the
  world is unresolved, or the manifests list no node. A count of 0 never reads as a pass by itself.
- A PRESENT manifest that cannot be read (unparseable, or `nodes` not a list) is COULD NOT RUN (4; 13 through
  `--gate`), naming the location, never a clean tree. An ABSENT one is not an error: a fleet with no manifest has
  none. The scan reads the local copy and does not materialize a file the shared store holds and this box does not.
- Only a node's `addr` and a qualified `host` (a name with a dot, or an address) are terms. A bare host label is
  the fleet's provenance idiom in shipped prose and is not one. The one exception is a Windows default
  machine name, a `DESKTOP` or `LAPTOP` prefix and a generated suffix of 6 to 9 letters and digits holding a digit:
  it names one of the owner's own computers, so the `windows-default-hostname` shape rule refuses it (2026-12-19).
- Built-in canary: every run derives a synthetic source holding the legacy copy and a synthetic world holding the
  current one, each with a node the other lacks, the world passed explicitly so the real one is never read. A
  three-file tree must produce exactly three `derived-address` findings, and a source with no manifest at either
  location must be declared a zero. The fixtures sit at the literal paths, not at the constants the reads use, so a
  read pointed at the wrong place turns the self-test red; a fixture built from the constant would move with it and
  pass over a dead read.
- `fleet_config_parity.py` reads the same world file (`MANIFEST`). The scanner keeps its own constant for the
  relative path so it does not import that module, and a test pins the two to one path
  (`test_the_world_relative_path_is_the_one_the_parity_module_reads`).

## Shipped files and fixtures

The gate ships in the seed and scans its own source, wrapper, tests and this file.
Literals shaped like addresses, secrets, account ids or vocabulary are assembled from
fragments in shipped files, and test fixtures are synthetic only. A literal in any of
them would block every plant.

## Tests

- `core/scripts/tests/test_confidentiality_scan.py`: the scanner, both directions per
  rule, the verdict-never-carries-text property, the canaries, the tree walk (links,
  containers, encodings, an empty tree), the exit codes.
- `core/scripts/tests/test_seed_confidentiality_gate.py`: the plant refuses to commit,
  and the neutral commit identity.
- `core/scripts/tests/test_promote_confidentiality_gate.py`: the push, the PR and the
  merge refuse; the verdict rides in the PR body.
- `core/scripts/tests/test_confidentiality_owner_terms.py`: the owner-term source in both
  directions (a hit by rule, file and line, never the term; case, glued and path forms;
  the `LICENSE` exemption; binary and UTF-16), the declared zeros, an unreadable overlay
  as 4 / 13, the canaries going red under a dead matcher, a word boundary and a lost
  exemption, and the PR-body line.
- `core/scripts/tests/test_confidentiality_fleet_manifest.py`: the fleet manifest at both locations (the world node
  count against the parity module's own read of the same file; a planted address flagged with the manifest and not
  without it; per-location counts and the declared zero in the summary, the verdict and the PR body; an unreadable
  manifest at either location as 4 / 13; the self-test going red when either read is disabled; the one-path pin).
  Every test fixes the world dir, so none reads the real one.

## Cross-references

- `.claude/rules/promotion-cycle.md`: the chain this gate sits on.
- `core/config/conventions/promotion-runbook.md`: the run procedure.
- `core/scripts/_seed_local_overlay.py` (`sentinel_report`): the one list the owner-term
  source reads; `core/config/conventions/domain-overlay-pattern.md` lists the overlay file.
- `core/scripts/_peer_registry.py`: `is_deployment_registry_entry`, the path predicate.
- `core/scripts/_world_config.py` (`_resolve_world_dir`): how the scan finds the world for the fleet manifest and the
  owner list; `core/scripts/fleet_config_parity.py` reads the same `<world>/config/fleet-manifest.yaml`.
- `.claude/rules/verify-before-assuming.md`: why an unreadable verdict is not a pass.
- guard-5430@ayoai-mind, rb-11699@ayoai-mind, guard-4349@ayoai-mind: the gate maps every non-verdict code to a refusal.
- guard-1475@ayoai-mind: each guard in this chain is proven by mutation, not by a green run.
