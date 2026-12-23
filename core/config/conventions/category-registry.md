# Category Registry

Records in the reasoning bank, the guardrails, the hypothesis pipeline and the goal queues are
filed under a category label. A label is only a spelling: two spellings of one subject file its
records apart, and nothing in a label says which tree node holds that subject. The registry
gives each category an id, a label and a definition, so that a label leads to one category and
one tree node, or to a clear "there is none".

| What | Where |
|---|---|
| The registry | `world/config/categories.yaml`, one row per category |
| Look a label up | `core/scripts/category-resolve.sh` (read-only) |
| Change the registry | `core/scripts/category-registry.sh` (the only writer) |
| For Python callers | `core/scripts/_category_registry.py` |
| How much of the stores it covers | `core/scripts/knowledge-model-census.sh --sections labels` |

## A row

```yaml
schema_version: 1
categories:
- id: cat-1f0c9a2b
  label: release-notes
  definition: What each release changed and who has to know about it
  parent: cat-77aa01c4
  aliases: [cat-5d2e0b13, changelog]
  tree_node: release-process
  updated: '2026-01-31T09:00:00'
```

| Field | Meaning |
|---|---|
| `id` | `cat-` and 8 hex digits, made from the first label. It never changes. |
| `label` | The main spelling. |
| `definition` | One line that says what belongs in the category. `null` means that nobody has reviewed the category yet; only `seed` writes that. |
| `parent` | The id of a broader category. Optional. |
| `aliases` | Other spellings, and the ids of categories that this one absorbed. Optional. |
| `tree_node` | The key of the tree node that holds this category's knowledge. Optional. |
| `accuracy_node` | The key of the node that takes the accuracy of this category's hypotheses, when that is another node than `tree_node`. Optional. |
| `updated` | When the row last changed. A merge goes by it. |

## Looking a label up

```bash
bash core/scripts/category-resolve.sh --label "release-notes"
```

The lookup tries the id, then the exact label or alias, then the name without its case and
separators (`Release Notes` and `release_notes` find `release-notes`). It never matches part of
a name, or a name that is only similar: a wrong category reads exactly like a right one.
It prints one JSON object per `--label`. With a `node` answer come `file` and `node_type`, as the
tree index states them for that node. `accuracy_node` is the node that takes the accuracy of the
category's hypotheses: the one registered for that, else `tree_node`. A category can have it
without a `tree_node`.

| `answer` | What it means | What a step does |
|---|---|---|
| `node` | The category has the node in `tree_node` | Use that node. |
| `no-node` | The category is known, but it has no node, or the node it names is gone (`reason` says which) | Do not take a node with a similar name. Choose one on purpose, or add one, and register it with `set --tree-node`. Without time for that, queue the encoding and report that there was no node. |
| `no-category` | Nothing has this name, or several categories share it (`candidates`) | Use a category that exists, or register a new one with a definition. |

Exit 2 is not an answer. It means that the registry or the tree index could not be read: report
that, and do not treat the label as unknown.

## The node a step works on

A step that holds a record's category and needs the node for it asks the registry. It does not
search the tree for the label. The tree search matches parts of words in node summaries, so it
returns some node for almost any text, and a wrong node reads exactly like a right one.

- **`node`**: work on `file`. When `node_type` is `interior` and the finding belongs in one of
  its children, list them and take the child whose summary covers the finding:
  `bash core/scripts/tree-read.sh --children <tree_node>`.
- **`no-node` or `no-category`**: say so, with `reason`. Then search by what the finding says,
  not by the label:
  `bash core/scripts/retrieve.sh --category "<the finding in one line>" --depth shallow`.
  Take a node from that search only when the finding belongs in it, and say that it came from
  a search. Otherwise queue the encoding as knowledge debt with `node_key: null` and the label
  in `reason`, or add a node on purpose. Register a node with `set --tree-node` only when it is
  the home of the whole category.

No step writes accuracy. `tree-accuracy-sync.sh` counts the resolved hypotheses of each category
and writes the result onto its `accuracy_node`. A category without one is listed in the sync's
output under `unresolved_categories`, and nothing is written for it.

## Changing the registry

Any agent may add a category, if it says in one line what belongs in it. A category without a
definition is refused, and so is a name that another category already has.

```bash
bash core/scripts/category-registry.sh add --label release-notes \
     --definition "What each release changed and who has to know about it"
bash core/scripts/category-registry.sh set --category release-notes --tree-node release-process
bash core/scripts/category-registry.sh alias --category release-notes --name changelog
```

- **`add`** is for a subject that no category covers. Look the label up first. A narrower
  subject gets its own row and a `--parent`.
- **`set`** changes the definition, the parent, the tree node (`--tree-node`) or the accuracy
  node (`--accuracy-node`). `''` clears a parent or a node.
- **`alias`** gives a category another name. If the name is the label of another category, that
  category is absorbed: its names and its id become aliases, its row goes, and the command prints
  the row under `absorbed`, so that you can carry over what is worth keeping. Do this only when
  both mean the same. A name that is an alias of another category is refused.
- **Nothing deletes a category.** One that should not exist is absorbed by the one it belongs to,
  so that its label on old records still leads somewhere.

Exit codes: 0 done, 1 refused and nothing written, 2 usage or a store that cannot be read or
written, 3 refused for a subagent.

## At write time

The writers of reasoning-bank entries, guardrails and goals take any text as a category. When
the label is not in the registry, `category_label_advise.py` says so on stderr and the write
goes through. It never refuses a write and it never changes a record.

```text
[category-label-advise] ADVISORY: category release-note is not in the category registry. The write was NOT blocked, ...
[category-label-advise]   Registered labels that share most of its words: release-notes. If one of them is what you meant, ...
[category-label-advise]   If it is a category of its own, register it:
[category-label-advise]     bash core/scripts/category-registry.sh add --label release-note --definition "<one line: what belongs in it>"
```

- A registered label is named when the two labels share at least three fifths of their words,
  word endings aside. Letters are not compared: by letters `framework-notification` is close to
  `framework-verification`.
- A label that is the key of a tree node gets `--tree-node` in the command.
- It reads what the caller wrote. A goal filed with no category is stored as `uncategorized`,
  and the response says so. Nothing guesses a label from the text: a wrong one is read as if
  somebody had chosen it.
- A world with no registry file is told nothing.

Every call lands one row in the gate ledger under `category-label-advise`: `pass` when the
advisory was printed, `noop` when it was not. `extra.state` says why (`unregistered`,
`registered`, `no-label`, `no-registry`, `shared-name`) and `extra.store` names the store. The
share of writes it speaks on is `pass` over `pass` plus `noop`, leaving out `no-registry`. Read
the rows from the files that `_gate_log.firings_paths()` lists. A box keeps its rows in
`gate-firings.spool.jsonl` until `gate-firings-flush.sh` runs, so flush before you count.

## Stored labels are never rewritten

No record gets its `category` field changed because a category was renamed, absorbed or given a
parent, and never in bulk (guard-7946@ayoai-mind). A label is turned into a category when it is
read. The registry can then be corrected at any time without a record losing the label that its
author gave it.

## Starting in a world that already has records

A new world starts with an empty registry. In a world with records, `seed` counts the labels on
them that name no category yet, and `seed --apply` writes one row for each. Archived hypotheses
count as records, because the accuracy of a category is counted over them too.

```bash
bash core/scripts/category-registry.sh seed
bash core/scripts/category-registry.sh seed --apply
```

It joins no two labels, leaves every definition `null`, and links a node only where the label is
itself a key in the tree index. Run it again at any time: it only adds what is missing. The rows
without a definition are the review queue: `definition_status` is `unreviewed` in a lookup.

A world that kept a map from category to node before the registry carries its links over by
judgment, one category at a time: a link from the old map is kept only when the node's subject
is the category's subject. Until a category is linked, the accuracy sync writes nothing for it.

## Two boxes

Copies of the file merge by row (`coordination_merge.merge_category_registry`). The newest copy of
a row wins, the aliases of all copies are kept, and an absorbed row stays gone. Two boxes that
register the same label agree on its id, and end with one row. If they gave one name to two
categories, both stay, and that name answers `no-category` with both as `candidates`, until
`alias` joins them.

```bash
bash core/scripts/category-resolve.sh --check
```

lists every problem of this kind, and stale parents and nodes. Exit 1 means that it found some.
