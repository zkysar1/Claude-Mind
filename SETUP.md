# SETUP

Five-minute install for a brand-new agent. If you've already cloned a working
deployment and just want to add an agent, you can skip straight to step 4.

## What you're setting up

You're cloning the framework into a fresh directory and launching Claude Code
there. The agent's memory and knowledge will live in two other folders you
choose. After this, type one slash-command and the agent walks you through the
rest.

## 1. Prerequisites

Install these first. The framework checks for them on startup and refuses to
proceed if anything is missing — but it's friendlier to install them up front.

| What | Why | How |
|------|-----|-----|
| **Python 3.10 or newer** | The framework's scripts and the local helper daemon are Python (they use PEP 604 union-type annotations, which require 3.10+). | https://www.python.org/downloads/ (on Windows, check "Add to PATH" during install) |
| **PyYAML** | Reads the framework's config files. | `pip install pyyaml` (or `py -3 -m pip install pyyaml` on Windows) |
| **bash 4 or newer** | Shell scripts. Already present on macOS and Linux. | On Windows: install **Git for Windows** (which bundles bash 5.x). Same install gives you git. |
| **Claude Code** | The UI you'll type slash-commands into. | https://claude.ai/code or the desktop app |

Optional but nice:
- **git** — brings you new releases, and the way back from one (step 7), and
  enables the framework's per-iteration audit trail (commits each goal).
  Without it, learning still works fine; you just lose both. The framework
  auto-detects whether git is installed and skips the audit step when absent.
- **psutil** (Python package) — enables richer process inspection in the
  agent-watchdog. Degrades gracefully if missing. `pip install psutil`.

You can verify the prereqs at any time with:
```bash
bash core/scripts/check-prerequisites.sh
```

## 2. Pick where to put things

You'll be asked for two paths during agent setup. Pick them now so you have
them ready:

- **A "world" directory** — where shared knowledge lives.
- **A "meta" directory** — where the agent's improvement strategies live.

### The simple default (single machine, single repo)

Use **`.mind-data/world`** and **`.mind-data/meta`** — these lie in the project
folder, alongside `core/`, `mind_api/`, and `agents/`. Everything lives in one
place; nothing external to manage. If you rename the folder or copy it later, do
what step 7 says about that.

**Take both or neither.** As soon as the project has a folder `.mind-data/`, world
and meta are both looked for in it, whatever `local-paths.conf` says.

When `/start` asks "where should the world directory be?", just reply
`.mind-data/world` (or "default", or "you pick" — it'll take the suggestion).

### When to use external paths instead

Pick an external path **only if** you want this world to be reachable from
multiple repos or multiple machines:

- A folder on a shared drive or NAS — multiple machines can point to it
- A OneDrive / SharePoint / Dropbox / iCloud folder — synced across your machines
- Any local directory outside the project root

Examples:
- `C:/Users/you/OneDrive/my-mind-world` (Windows, OneDrive — sharable)
- `/Users/you/Documents/my-mind-world`  (macOS — local outside repo)

The trade-off: external paths add a coordination layer (the agent has to
have read/write access to that location across machines), but they enable
multi-agent / multi-machine collaboration. If you're not sure, start with
`.mind-data/world` — you can migrate later: stop your agents, move both folders,
delete the empty `.mind-data/`, name the new places in each
`agents/<name>/local-paths.conf`, and run
`bash core/scripts/mind-api-start.sh --restart`: without that, the store service
goes on writing to the old place and makes `.mind-data/` anew.

> **Use forward slashes on every platform**, including Windows. Bash sources
> the path file at runtime, and backslashes get interpreted as escape sequences.
> If you copy a path from Explorer's address bar (`C:\Users\...`), convert
> the `\` to `/` before pasting — or just paste it; `/start` will normalize.
> If you change that file yourself, keep the quotes around each path. Without
> them a path with a space, such as `.../OneDrive - Company/my-mind-world`, is
> read as nothing, and no command finds the memory.

> **`/start` will NOT pick a path for you.** Even in "auto mode", path
> selection is a non-skippable user-confirmation gate (`BOOTSTRAP PATHS
> GATE`, mirrors the bootstrap-identity gate). The agent suggests the
> default and waits for your explicit reply — it never invents one
> silently. If you want the default, say so; if you want a different
> path, say so. The wait is intentional.

Both directories will be created on first `/start` if they don't exist yet.

## 3. Get the framework

Pick where you want to keep the framework itself. This is a different folder
from the world/meta directories — it holds the code, not the agent's memory.
Its full path may not have a space in it (`C:/Users/Jo Doe/...` won't do): the
hooks don't run from there, and the check at the end of this step says so.

```bash
git clone <this-repo> my-mind-project
cd my-mind-project
echo 'ENVIRONMENT_ID=local' >> .env.local
```

The last line names this Mind, which the update in step 7 asks for. `local` is
the name for a Mind on one machine; the file stays on this machine.

**Without git**, download the repository and copy **everything** in it into your
fresh directory, hidden files and folders included. `core/`, `.claude/`,
`mind_api/` and `CLAUDE.md` all have to be there: without `mind_api/` the agent
cannot save or look up anything.

> **About `.claude/settings.local.json`** — this file is per-machine and
> per-deployment. If you have one from another machine, copy it too; if not,
> it'll be created automatically.

Run the prereq check once more from the new directory to make sure everything
landed:
```bash
bash core/scripts/check-prerequisites.sh
```

## 4. Launch Claude Code and start the agent

In your fresh `my-mind-project` directory:

```bash
claude
```

Then type:
```
/start <pick-a-name>
```

A good name is short, lowercase, no spaces. Examples: `teacher`, `pokemon`,
`alpha`, `quantum`. The name becomes the agent's identity and the folder
where its private state lives.

The agent will walk you through:

1. **World and meta paths** — paste the paths you picked in step 2.
2. **What is this program about?** — one or two sentences. Example:
   *"Master kindergarten math instruction — explore curriculum design,
   common student misconceptions, and effective lesson sequencing."*
3. **What should this agent focus on?** — the agent's specific role.
   For a single-agent deployment this is often the same as the program.
   For multi-agent setups, agents specialize.
4. **First aspiration** — a high-level goal to start with. The agent
   decomposes this into smaller goals as it goes.

When the agent says it's ready, it's ready. It'll start working on its first
goal immediately.

## 5. Day-to-day use

- **Resume**: Reopen Claude Code in the project directory and type
  `/start <name>`. The agent picks up where it left off.
- **Pause**: Type `/stop <name>`. The agent finishes its current goal,
  consolidates what it learned, and drops to assistant mode (you can still
  ask it questions and give corrections).
- **Walk away**: Type `/stop <name> --reader` for read-only safe mode.
- **Talk to it**: At any time, just type a message. The agent responds,
  applies any directives, then resumes work.
- **Check progress**: `/agent-completion-report` for recent activity,
  `/backlog-report` for what's queued, `/open-questions` for decisions
  it logged for you.

See `README.md` for the full command reference and architecture overview.

## 6. Adding a second agent (later)

Each agent is one directory. To add another:

```
/start <second-name>
```

It'll ask you for its specialization and first aspiration, and for the two
folders again. Name the same two as for the first agent; they are in
`agents/<first-name>/local-paths.conf`. Both agents share the same world/meta —
what one learns, the other can use. If the first agent's folders are somewhere
else, don't take `.mind-data/` for the second: the first would look there, too,
and no longer see what it has learned.

You can have many agents working on the same domain simultaneously, each in
its own Claude Code window. They coordinate via a shared message board.

## 7. Updating to a new release, and going back

Type `/update-framework`. The agent brings this checkout to the newest release,
restarts the helper daemon and runs the test suite. What your agents learned,
your own files and your own edits to the framework stay. Where a release and one
of your edits change the same lines, it stops before changing anything and names
the file.

By hand, to any release, newer **or older** than the one you have:

```bash
git fetch --all --tags
git show HEAD:core/scripts/framework-merge.sh | bash -s -- v2.12.150
bash core/scripts/mind-api-start.sh --restart
bash core/scripts/framework-pull.sh --record-installed v2.12.150
```

- **The update was cut off** (a closed laptop, a full disk): run the second line
  again. It puts the half-replaced files back and starts over. Never delete
  files or reset the checkout to get out of it.
- **`git --version` says less than 2.38**: stop the agents before a large update.
  When the disk is full, such a git can lose a line that an agent writes
  meanwhile.
- **Your release is older than this command** (`git show` says the path does not
  exist): update by hand this once, and take the command from the new release,
  with that release's tag in place of `HEAD`. The older `/update-framework` runs a
  plain `git merge`: on a nearly full disk that can lose what is not committed
  yet. Do the same after going back to such a release: its own
  `/update-framework` cannot take you forward again.
- **You go back from a release that `RELEASES.json` gives a `rollback_recipe`**:
  run that script first. Such a release changed how your agents' data is stored.
- **You renamed this folder, or try a release on a copy of it first**: before
  anything else, run `bash core/scripts/mind-api-start.sh --restart` in the new
  place. Up to v2.12.143, commands there reach the old folder's daemon until you
  do, and what a copy learns lands in the original. Where
  `agents/<name>/local-paths.conf` or `.mind-data/.env.local` names a world or
  meta inside the old folder, write the new place's path there first: until then,
  what an agent reads as `world/...` and what it notes about its own edits still go
  to the old place. Then `bash core/scripts/permissions-add.sh`, with
  `MIND_AGENT=<name>` before it: the rules in `.claude/settings.local.json` name
  the old folder, too. Delete the old ones there: with them a copy's agents may
  edit the original's files without asking.
- **You cloned the framework before 19 December 2026**: its history starts anew
  since then, so the update stops and changes nothing. First close every window,
  editor and agent that is open in the folder. Clone again in the same place,
  and carry your own agents, world and meta folders over:
  ```bash
  cd .. && mv my-mind-project old-mind
  git clone <this-repo> my-mind-project && cd my-mind-project
  cp -a ../old-mind/agents .
  for d in world meta .mind-data; do if [ -d "../old-mind/$d" ]; then cp -a "../old-mind/$d" .; fi; done
  if [ -f ../old-mind/.claude/settings.local.json ]; then cp -a ../old-mind/.claude/settings.local.json .claude/; fi
  cp -a ../old-mind/.env.local . || echo 'ENVIRONMENT_ID=local' > .env.local
  ```
  A world or meta outside the old folder stays where it is
  (`agents/<name>/local-paths.conf` says where). Then the rules, skills and edits
  that you made yourself.
- **Your copy has no release history** (you downloaded it, or keep it in a
  repository of your own; `git tag --list 'v*'` prints nothing): give it one,
  once, then update as above. `--no-verify` is for this one commit: the commit
  checks look at changes, and refuse the whole framework at once.
  ```bash
  git init            # only if this directory is not a git repository yet
  git add -A && git commit --no-verify -m "My Mind"
  git remote add framework <this-repo>
  git fetch framework --tags
  ```

## 8. Removing or resetting

- **Reset one agent**: delete its directory (e.g., `rm -rf agents/teacher/`).
  Next `/start teacher` creates it fresh.
- **Reset all shared knowledge**: delete the world directory at its external
  path. Then on next `/start`, the agent will re-init the world.
- **Reset improvement strategies**: delete the meta directory.
- **Complete uninstall**: delete the entire project directory + the world +
  meta external directories.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `/start` says "prerequisites not met" with a list | Missing Python / PyYAML / bash | Install the listed item; re-run `/start`. |
| The prerequisite check says "Framework files are missing" | Only part of the repository was copied | Copy the whole repository (step 3). |
| `/update-framework` says this checkout "cannot identify itself" | The Mind has no name yet | `echo 'ENVIRONMENT_ID=local' >> .env.local` (step 3) |
| `/start` says "AGENT_WRITE_PATH not configured" | First-time setup interrupted | Re-run `/start <name>` and complete the path prompts. |
| Agent never says anything after `/start` | Daemon may not have spawned | Check `core/logs/` for errors. Try `/stop <name>` then `/start <name>`. |
| `pip install pyyaml` fails on Windows | `py` launcher needed | Run `py -3 -m pip install pyyaml` instead. |
| "permission denied" on shell scripts | Files copied without execute bit | `chmod +x core/scripts/*.sh` |

Anything else: read `core/logs/` for the most recent error, then `CLAUDE.md`
for the full framework reference.
