# 10. Benchmarks: which model for which role (v0.10)

`runtimes.yaml` and the `model_*` keys say which model does what. Until now that choice came from impressions.
`factory bench` replays deliveries you already made under several configurations and tells you, with your own
tasks, which one solves more, on the first try, for how many minutes and how much money. It also measures
reviewers: how often each one approves work that does not do what the task asked.

The idea comes from Warp's Open Factory Spec (benchmark tasks pinned to commit SHAs, replayed across model and
harness configurations). The difference: here the verdict is the sealed acceptance suite of the original delivery,
a deterministic check, not an LLM judge. Scorers are optional on top.

## What a trial is

```mermaid
flowchart LR
    T["Task<br/>prompt + base SHA +<br/>sealed suite + plan"] --> W["Worktree at the base SHA<br/>branch bench/suite/task/config/n"]
    C["Config<br/>e.g. model_implement=deepseek-v4-flash"] --> W
    W --> B["Implement, gates, red check,<br/>sealed suite, verify<br/>(same loop as a delivery)"]
    B --> G{"Solved?<br/>gates + sealed suite pass"}
    G --> R["Each reviewer reviews the result<br/>verdict vs solved"]
    R --> X["Results folder<br/>diff, logs, results.json"]
    X --> D["Worktree and branch removed"]
```

- **Same start.** Every trial of a task starts from the commit the delivery started from, with the same prompt.
- **Same context.** No shared board, no lessons, no regression suites: those depend on what happened after the
  delivery, so they would favour whichever configuration runs later.
- **Same plan.** With `plan = reuse` (default) each trial gets the delivery's approved plan, committed as the planner
  would have, so only the implementation is measured. `plan = fresh` runs the planner too.
- **Same limits.** `max_attempts`, timeouts and gates come from your project config unless a configuration
  overrides them.
- **Nothing leaves the trial.** No push, PR, merge, GitHub call, board or lessons update. Telemetry goes to the
  results folder only, so `factory stats`, `factory trust` and `factory improve` never see benchmark runs.
- **Reviewers cannot cheat.** If a reviewer changes or commits anything, the bench undoes it before the next one
  and reports it in the "Changed code" column.

## Quick use

```bash
factory bench candidates                          # deliveries that can become tasks
factory bench new implementers                    # creates .factory/bench/implementers/suite.conf
factory bench add implementers add-csv-export fix-login-redirect paginate-orders
# edit suite.conf: add config: and reviewer: lines (below)
factory bench run implementers --dry-run          # trial matrix, budget and an estimate
factory bench run implementers                    # runs it and prints the report
factory bench report implementers                 # the latest report again (--run STAMP for an older one)
```

`suite.conf`:

```
name = implementers
description = DeepSeek V4 Flash vs Sonnet on small backend features
plan = reuse
trials =
tasks = add-csv-export, fix-login-redirect, paginate-orders
config: deepseek | runner_implement=pi | model_implement=deepseek-v4-flash
config: sonnet | runner_implement=claude | model_implement=claude-sonnet-5-5
reviewer: haiku | runner_review=claude-review | model_review=claude-haiku-5-5
reviewer: glm | runner_review=pi-review | model_review=glm-5.3-flash
```

A `config:` line can override any `factory.project.conf` key (unknown keys are rejected, so typos fail early).
`reviewer:` lines are optional: every reviewer reviews every trial that produced code.

Options: `--config a,b` runs only some configurations, `--trials N` overrides `trials`, `--score` also runs the
scorers on every trial (more cost, adds one column per scorer).

## Where things live

| What | Where | Why |
|---|---|---|
| Suites and tasks | `.factory/bench/<suite>/` in the project | Versioned with the project; no tests or secrets in them |
| Sealed suites that grade the trials | `~/.factory/acceptance/<project>/` | Already there from the deliveries |
| Results | `~/.factory/bench/<project>/<suite>/<run>/` | `results.json`, `report.md`, `runs.jsonl`, one folder per trial with prompts, logs and `final.diff` |

A task file:

```
---
title: add-csv-export
base_sha: 4b825dc642cb6eb9a060e54bf8d69288fbee4904
acceptance: add-csv-export
plan_doc: odd/tasks/add-csv-export.md
plan_sha: 9fceb02d0ae598e95dc970b74767f19372d61af8
source: delivery add-csv-export, merged at 5c560e3e26d8
---
<the original task prompt>
```

`bench add` fills it in. Since v0.10 every delivery records its base SHA; for older ones the SHA is recovered from
the merge commit (merge base of its two parents) and the task says so in `source`. The plan SHA is the last commit of
the branch that only touched the plan document, so a reused plan is the approved one, without the implementer's Log
entries.

## Reading the report

**Implementers:** solved (gates plus sealed suite), solved on the first try, mean attempts, mean agent minutes
(plan, implement, verify), cost and tokens when the runner reports them, and a mean per scorer with `--score`.
Trials that failed for infrastructure reasons (worktree or setup) are listed apart and not counted.

**Reviewers:** agreement with the sealed suite, false approvals (PASS on work that does not solve the task, the
dangerous one), false rejections (FAIL on work that does, the expensive one), reviews with no verdict, and reviews
that tried to change code.

**Per task:** one cell per task and configuration, to see whether a difference comes from one hard task.

How to decide:

- Prefer the cheapest configuration whose solved rate is within one task of the best one. First-try rate matters
  as much: every extra attempt costs minutes and quota.
- For reviewers, false approvals weigh more than agreement. A reviewer with fewer false approvals is the safer
  choice even if it rejects more.
- Change `model_implement`, `model_review` or `runtimes.yaml` only after a difference holds across tasks. Record the
  decision and the run stamp in the improvement log or the project notes.

## How many tasks, and what it costs

- **Tasks.** 6 to 8 is a useful first signal. Mix sizes and kinds (a small fix, a feature with a plan, one with UI
  if you verify UI). One trial per cell is enough to spot big gaps; add `--trials 2` when two configurations are close.
- **Which deliveries.** Only those with a sealed suite (`active` or `merged`). Prefer ones whose suite you trust: a
  suite that missed a bug once will miss it in the bench too.
- **Cost.** Each trial costs about one delivery of that configuration, plus one review per reviewer. Claude
  configurations spend the Claude Pro quota like a normal feature; NaN models (DeepSeek, GLM) are cheap. `--dry-run`
  shows the trial count and an estimate from your history. `bench_max_minutes` (default 120 agent minutes per run)
  stops before the next trial. The daily budgets are checked too, but bench minutes are not added to the daily
  totals (they stay out of the telemetry). Trials run one at a time.

## Limits

- A sealed suite checks behaviour through its contract. A configuration can pass it with worse code; `--score`
  (test quality, efficiency) covers part of that, the diffs in the results folder cover the rest.
- Deliveries merged with squash or rebase leave no merge commit: if their SHA was not recorded, write `base_sha` by
  hand.
- If a branch merged its base midway (conflict resolution), the recovered base is the later one. Recorded SHAs do
  not have this problem.
- The runner templates for Pi on NaN (`pi`, `pi-review`) follow Pi's documentation but are not tested against your
  installed version. The first real run confirms them.
