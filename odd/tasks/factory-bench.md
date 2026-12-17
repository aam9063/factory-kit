# factory-bench

Status: done on feat/factory-bench, waiting for the user's review. Size: large. Risk: medium (touches the delivery pipeline, adds a new command).
Target version: 0.10.0.

Idea taken from Warp's Open Factory Spec (benchmarks: tasks pinned to commit SHAs, replayed under several model
configurations). Adapted to this kit: grading uses the sealed acceptance suites we already have, so the main verdict
is deterministic, not an LLM judge.

Goal: answer "which model for which role" with data from the user's own projects. First questions to answer:
DeepSeek V4 Flash vs Sonnet as implementer, GLM 5.3 Flash vs Haiku as reviewer.

## Specs

- S1. A benchmark task is a past delivery made replayable: the task prompt, the base commit SHA it started from, and
  the name of its sealed acceptance suite. Optionally the approved plan document of that delivery.
- S2. A suite is a list of tasks plus named configurations. A configuration overrides only factory config keys
  (`runner_implement`, `model_implement`, `runner_review`, `model_review`, ...). Everything else is held constant.
- S3. Definitions are versioned in the project: `.factory/bench/<suite>/suite.conf` and
  `.factory/bench/<suite>/tasks/<task>.md`. They hold no tests and no secrets. Results live outside the project, next
  to the sealed suites: `~/.factory/bench/<project-key>/<suite>/<run-stamp>/`.
- S4. A trial = one task under one configuration. It runs in its own worktree checked out at the task's base SHA, on a
  local branch `bench/<suite>/<task>/<config>/<n>`. It goes through implement, gates, red check, sealed acceptance
  (own suite only) and optional verify, with the same `max_attempts` and timeout as normal deliveries.
- S5. A trial never pushes, never opens a PR, never merges, never touches `main` or `dev`, never edits the board, the
  backlog, the queue, lessons or GitHub issues. The worktree and branch are removed at the end; the final diff and
  logs are kept in the results folder.
- S6. Fair context: no shared board text, no lessons block, no regression suites (later features did not exist at the
  base SHA). With `plan = reuse` (default) the trial gets the delivery's approved plan document, so the run measures
  implementation only. With `plan = fresh` the planner runs too and is measured with it.
- S7. Telemetry isolation: trial records go only to the bench results file. Nothing is written to the project
  `runs.jsonl` or the central telemetry, so `factory stats`, `factory trust` and `factory improve` are unaffected.
- S8. Primary grade per trial (deterministic): `solved` = gates pass and the sealed acceptance suite passes.
  Also recorded: solved on the first attempt, attempts, agent minutes, cost and tokens when the runner reports them,
  diff size, final status.
- S9. Reviewer leg: for every finished trial, each configuration's reviewer reviews the trial's diff. The ground truth
  is S8's `solved`. Reported per reviewer: agreement rate, false approvals (approved but acceptance failed), false
  rejections. Reviewers never see the acceptance result.
- S10. Optional `--score` runs the existing scorers on each trial, with results kept in the bench store only.
- S11. Budget: a suite run stops before a new trial when `bench_max_minutes` (default 120) of agent time is spent.
  Trials run one at a time by default (subscription quotas). `--dry-run` prints the trial matrix and an estimate.
- S12. The report is a table per configuration (solved, first try, mean attempts, minutes, cost) and per reviewer
  (agreement, false approvals, false rejections), printed and saved as `report.md` and `results.json`.
- S13. Going forward, every delivery records the base SHA in its sealed suite meta and in its `feature` telemetry
  record, so any merged feature can become a task. For older features the SHA is recovered from the merge commit
  (merge base of its two parents); when that fails, the user gives it by hand.
- S14. Zero new dependencies (stdlib only). File formats follow the existing scorer style: `key: value` front matter.

## File formats

`.factory/bench/implementers/suite.conf`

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

`.factory/bench/implementers/tasks/add-csv-export.md`

```
---
base_sha: 4b825dc642cb6eb9a060e54bf8d69288fbee4904
acceptance: add-csv-export
plan_doc: odd/tasks/add-csv-export.md
plan_sha: 9fceb02d0ae598e95dc970b74767f19372d61af8
---
<the original task prompt>
```

## Commands

```
factory bench candidates                      # merged features that can become tasks (suite + SHA + prompt found)
factory bench new SUITE                       # create suite.conf
factory bench add SUITE FEATURE [FEATURE...]  # create task files from past deliveries
factory bench run SUITE [--config a,b] [--trials N] [--dry-run] [--score]
factory bench report SUITE [--run STAMP]      # latest run by default
```

## Tasks

- [x] T1. Record the base SHA (S13). `create_feature` stores `base_sha`; `acceptance.prepare` writes it into the
  suite meta; `record_delivery` adds it to the `feature` record. Helper `recover_base_sha(root, feature)` for older
  merges. Smoke test: a delivery with fakes ends with `base_sha` in meta and telemetry.
- [x] T2. Definitions (S1 to S3, S14). Parser for `suite.conf` and task files with clear errors (unknown task,
  duplicate config name, missing SHA, suite not found in the sealed store). `bench new`, `bench add`,
  `bench candidates`. `bench add` reads the prompt from the delivery's first implement prompt in `.factory/runs/`,
  the plan document from the merged branch. Smoke tests for parsing and for `add` from a fake delivery.
- [x] T3. Isolated trial runner (S4 to S8, S11). Bench mode flag in the feature state that switches off board
  context, lessons, regression suites and shipping; a log sink so `log_run` writes to the bench results file. Config
  overlay per configuration. Budget check between trials. `bench run --dry-run` and `bench run`. Smoke tests with the
  fake runners: a solved trial, a failed trial, project `runs.jsonl` unchanged, no branch or worktree left behind,
  `dev` and `main` untouched.
- [x] T4. Reviewer leg (S9). Reuse `review_feature` against the trial's diff with each reviewer configuration; parse
  the verdict; compute agreement. Add a `pi-review` runner template to `runners.conf` (today only `pi` exists and it
  can edit); a reviewer must not be able to change files, so if Pi has no read-only mode the trial reviews a copy of
  the diff in a throwaway checkout that is discarded. Smoke test with `fake_review.sh` approving a failed trial (one
  false approval).
- [x] T5. Report and scoring (S10, S12). `report.md`, `results.json`, `bench report`; `--score` runs scorers into the
  bench store. Smoke test on a two-config, two-task fake run.
- [x] T6. Docs and release. `docs/10-benchmarks.md` (how to choose tasks, how many, cost, how to read the report,
  limits), README section and contents entry, new keys `bench_max_minutes` and `bench_trials` in
  `template/factory.project.conf`, VERSION 0.10.0. (`docs/improvement-log.md` left alone: `factory improve` owns it.)

Each task is one commit (about 400 changed lines at most), tests first, on a feature branch; `main` is never touched.

## Limits and risks

- Few tasks give noisy numbers. One trial per task and config is a first signal, not proof. The doc will say so and
  suggest 6 to 8 tasks and a second trial for close results.
- Sonnet and Opus trials spend the Claude Pro quota like a normal feature. NaN models are cheap. `--dry-run` shows the
  count first.
- A sealed suite checks behavior through the contract; a configuration can pass acceptance with worse code.
  `--score` (test-quality, efficiency) covers part of that.
- Only features delivered with a sealed suite in `active` or `merged` state can become tasks. Features merged with
  `merge_method = squash` or `rebase` need the SHA by hand (no merge commit).
- Runner flags for Pi with NaN models are unverified templates, like today's `pi`; the new `pi-review` is too, and
  whether Pi can run read-only is unknown. The first real run confirms them.

## Out of scope (later)

- Consolidating the model-per-role settings of `runtimes.yaml`, `runners.conf` and `model_*` keys into one place.
- Per-role skills, stage-only scorers, parallel trials.

## Log

- L1. User request (2026-12-17): after reviewing warpdotdev/open-factory-spec, "ok dale con lo que propones":
  plan `factory bench` before writing code.
- L2. User approved the plan ("dale"). Work on branch feat/factory-bench, local commits only, no push.
- L3. T1: create_feature, the sealed suite meta and the feature record store base_sha. Evidence: smoke KK.
- L4. T2: bench candidates, new, add; base SHA recovered from the merge commit for older deliveries; plan SHA is the
  last plan-only commit. Evidence: smoke LL.
- L5. T3 and T4 in one commit (the reviewer leg shares the trial runner): bench mode via a sink folder for telemetry,
  states and run logs; a SHA is its own base; the sealed suite is found by name, merged suites allowed in bench mode;
  no lessons recorded. Reviewer changes are undone and counted. pi-review uses Pi's documented read-only mode
  (--tools read,grep,find,ls), checked in Pi's docs, not against an installed Pi. Evidence: smoke MM, including
  untouched project and central telemetry, lessons, states, branches, worktrees, remote dev and main, gh.
- L6. T5: report per implementer, reviewer and task, --score into the bench store. Evidence: smoke NN.
- L7. T6: docs/10-benchmarks.md, README, config template keys, docs/04 and docs/05, VERSION 0.10.0.
