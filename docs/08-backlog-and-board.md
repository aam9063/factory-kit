# 08. From a brief to done: backlog, orchestrator and board

You write a brief. The factory turns it into a backlog of epics and user stories, delivers the stories in dependency
order, and keeps a kanban board up to date. You review the backlog once, then only step in when something needs a
human: a risky plan, a PR the trust gate does not let it merge yet, or a story that got stuck.

```
factory brief docs/brief.md          # 1. a planner writes odd/backlog.md
factory backlog                      # 2. you read it, edit it, answer the open questions
factory backlog approve [--github]   # 3. every story goes into the queue with its dependencies
factory autopilot --max-features 10  # 4. the orchestrator delivers them
factory board                        # 5. kanban in the terminal, also .factory/board.html
```

## 1. The brief

Any Markdown file: goals, users, features, constraints, even epics and stories if you already have them. The planner
also reads the repository (README, AGENTS.md, Feature Map, code layout) so the backlog fits what exists.

## 2. The backlog (`odd/backlog.md`)

```markdown
# Backlog

Product goal in one paragraph.

## E1 Epic title
What the epic achieves for users.

### S1 setup: Project foundation | size M | risk low | after: -
As a developer, I want ..., so that ...
Acceptance:
- observable, testable criterion

### S2 coach-login: Coaches log in with email | size S | risk high | after: setup
As a coach, I want ..., so that ...
Acceptance:
- ...

## Open questions
- product decisions the brief does not settle
```

- Each story is a vertical slice one PR can deliver, with acceptance criteria. Large stories are split.
- `after:` lists the stories that must be merged first. Only real dependencies, so independent stories run in parallel.
- A new project starts with `setup` (skeleton, tests, lint, CI, factory commands); everything depends on it.
- Unknown product decisions go to Open questions instead of being invented. `approve` refuses while there are open
  questions, unless you pass `--allow-questions`. Mark an answered one as `- [x] ...`, `- ~~...~~` or
  `- Settled: ...`, or move it to a `## Settled questions` section: neither blocks approval. Other `## ` sections that
  are not epics (Decisions, Notes) are ignored with a warning.
- It is your file: edit, reorder, split or delete stories before approving. `factory backlog` validates it (unique
  slugs, known dependencies, no cycles) and warns about L stories and missing acceptance criteria. Commit it.

You can also write the backlog by hand in this format and skip `factory brief`.

## 3. Approving

`factory backlog approve` adds one queue item per story, in backlog order, with its dependencies, epic and story id.
Running it again after adding stories only queues the new ones.

With `--github` (or `backlog_github = on`) it also creates one issue per epic (label `epic`) and one per story
(labels `story` and `status:todo`, linked to its epic).

## 4. The orchestrator

`factory queue run --parallel N` and `factory autopilot` start every story whose dependencies are merged into the
integration branch, up to N at a time, and start the next ones as soon as those are merged. Each story goes through
the normal pipeline (plan, implement, gates, red check, verification, review, PR, trust gate).

Nothing has to be said to the agents: each one gets its story with the epic, the acceptance criteria and what is
already merged, plus the shared board (what the other stories in progress are changing and what they learned).

When the trust gate leaves a PR open for you, the stories that depend on it wait. After you merge it on GitHub, the
next `queue run` or autopilot cycle notices (it checks open PRs) and continues. Autopilot keeps checking every
`--interval` seconds, so you can merge from your phone and let it carry on.

## 5. The board

| Column | Meaning |
|---|---|
| To do | Queued, dependencies merged, waiting for a free slot |
| Blocked | Queued, waiting for stories it depends on |
| In progress | Being planned, implemented, verified or reviewed |
| In review | PR open into the integration branch, waiting for CI or for you to merge |
| Needs you | Stopped for a human: plan to approve, review asked for a human, conflict, budget, failure |
| Done | Merged into the integration branch |

The factory computes the board from its own state, never from what an agent claims, so Done always means merged.
It is regenerated whenever a story changes state:

- `factory board`: in the terminal, plus the agents' shared notes and overlaps.
- `.factory/board.html`: open it in a browser; it reloads itself every `board_refresh` seconds.
- `.factory/board.md`: the same in Markdown.
- GitHub (with `--github`): each story issue moves between `status:*` labels and is closed when merged. A GitHub
  Project can show them as a board (group or filter by label).

`main` is never touched: when the backlog is done, merging `dev` into `main` is still your release decision.
