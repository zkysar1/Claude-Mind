---
description: "What a forged skill is. Before improvising an action pseudocode names, check world/forged-skills.yaml triggers for a skill that does it."
---

# Forged Skill Resolution

## Principle

A **forged skill** is any skill the core framework does not ship, whoever wrote it:
this mind, its owner or its host. An update replaces core skills and keeps forged
ones. A skill is forged when it stands in `.claude/skills/<name>/`, says
`forged: true` in its front matter and has a row in `world/forged-skills.yaml`.

Core pseudocode names actions in plain words ("notify the user", "deploy the
build"). The domain's way to do them lives in forged skills.

## Rules

1. **When pseudocode names an action in plain words**, check that registry for a
   skill whose `triggers` match. If found, invoke it, never do it inline.

2. **Never reason about whether a skill "should" exist.** Check the registry. No
   match: proceed with the best available approach.

## Notification Calls in Base Skills

Canonical phrasing: `domain-free-examples.md` § "Preferred Phrasing for Notification
Calls", which loads when you edit `core/**` or `.claude/skills/**`.
