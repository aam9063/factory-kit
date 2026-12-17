# 07. Measurement, trust and self-improvement

The automation in `06-automation.md` delivers features. This part makes the factory better over time: it plans
before big changes, refuses tests that prove nothing, stops when it spends too much, grades every delivery, and turns
repeated failures into a pull request on this kit that you review.

```
deliveries -> telemetry -> scorers -> failing grades -> factory improve -> PR on the kit -> you merge -> factory sync
     ^                                                                                                     |
     +-----------------------------------------------------------------------------------------------------+
```

The ideas come from published work on software factories: Warp's scorers and self-improvement agent, Addy Osmani's
"autonomy only as far as you can verify" (back pressure), StrongDM's finding that agents game narrow tests, Dex
Horthy's case for reviewing plans in thin vertical slices, and O'Reilly's warning against changes without evidence.

## 1. Planning gate (`plan`)

| Value | Behavior |
|---|---|
| `off` | Implement straight away (the v0.2 behavior) |
| `auto` | A planner writes `odd/tasks/<feature>.md` (specs, vertical slices of 100 to 200 lines, open questions). Small and low-risk plans continue on their own. The rest stop at `plan-review` |
| `always` | Every plan waits for you |

At `plan-review`, open the document in the feature worktree, edit it if needed, then:

```bash
factory approve my-feature --run     # commits your edits to the plan and delivers it
```

Without `--run`, `factory go my-feature` later continues from the approved plan. The planner never runs twice for
the same delivery. `runner_plan` and `model_plan` let you plan with a stronger model than you implement with (by default Claude Opus,
see `models.conf`).

Why: reviewing 30 lines of plan is cheaper than reviewing 1000 lines of code that went the wrong way.

## 2. Red check (`test_red`)

After the gates pass, the factory takes the test files the change added or modified, copies them onto a clean
checkout of the base branch, and runs them there. They must fail. If they pass on the old code, they do not prove
the change, and the implementer gets that as feedback.

- `test_red_cmd` runs only those files, with `{files}` replaced: `npx vitest run {files}`, `npx jest {files}`,
  `pytest {files}`. Empty means the whole `test` command, which is slower.
- `test_red_missing = fail` refuses deliveries without any test change. `warn` (default) only records it.
- `test_pattern` decides what counts as a test file.
- The base checkout runs `setup` first. If setup fails there, the check is recorded as skipped, not as the agent's
  fault.
- The result goes into the PR body and into the delivery record.

## 3. Budgets

| Key | Limit |
|---|---|
| `max_feature_minutes` | Agent minutes for one delivery (plan, implement, review) |
| `max_feature_cost` | USD for one delivery, when the runner reports cost |
| `daily_minutes` | Agent minutes per day across every project on this machine |
| `daily_cost` | USD per day across every project |

0 means no limit. A feature that hits its budget stops as `over-budget` (exit code 2). The queue skips items and
autopilot stops when the daily budget is spent. With a subscription, minutes are the useful limit: they protect your
plan's usage window.

## 4. Telemetry

Every plan, implement, review, red check, score and delivery writes one JSON line to the project's
`.factory/runs.jsonl` and to `~/.factory/telemetry/runs.jsonl`. The central file is what lets learnings cross
projects. Set `FACTORY_HOME` to move it.

### Cost and tokens

The factory reads cost and tokens from runner output in two forms:

1. A JSON result object on the last lines, with `total_cost_usd` (or `cost_usd`), `usage` and `result`. Claude Code
   prints one with `--output-format json`; the factory then reads `RESULT:` and `VERDICT:` from its `result` field.
   This is not verified against your installed version: try it on one feature before switching.
2. A plain line printed by a wrapper script: `FACTORY_USAGE: cost=0.12 tokens=34000`.

With neither, statistics show minutes and attempts, and cost stays empty. On a flat subscription the cost figure is
notional anyway; minutes per merged PR and first-pass rate are the numbers to watch.

```bash
factory stats                   # this project
factory stats --all --days 30   # every project, last 30 days
```

It shows, per runner and model: runs, successes, average seconds and cost. Per delivery: merged count, first-pass
rate (one attempt and one review cycle), average attempts, agent minutes and cost per merged PR, red check results.
Per scorer: runs, pass rate, average score.

## 5. Scorers

A scorer is a Markdown file with a rubric and labels. After each delivery (merged or not, except `plan-review`),
each scorer in `scorers` gets the factory events, the agent transcripts and the final diff, and must answer with a
`LABEL:` and a `REASON:` line. Each label maps to a score from 0 to 1.

```markdown
---
name: efficiency
description: ...
passing_score: 0.5
sampling_rate: 100
self_improvement: on
label: highly_efficient | 1 | The task took a direct path...
label: mostly_efficient | 0.8 | ...
label: mostly_inefficient | 0.4 | ...
label: highly_inefficient | 0.2 | ...
---
Rubric text...
```

- `sampling_rate`: percentage of deliveries graded. Lower it when a subscription's quota matters.
- `self_improvement: off` keeps a scorer's failures out of `factory improve`.
- Lookup order: `<project>/.factory/scorers/`, `~/.factory/scorers/`, then the kit's `scorers/`. Copy one there to
  change it for a project or for you.
- The kit ships `efficiency` and `test-quality`. A label meant for "nothing to judge" should score just above
  `passing_score`, so those runs never count as failures.
- `runner_score` and `model_score`: a cheap model, ideally from a different family than the implementer. Judges
  are lenient with their own family.
- Scoring never changes a delivery's outcome. If a scorer fails, the delivery is unaffected.
- `factory score NAME` grades one delivery now, ignoring sampling and `scoring = off`.

Each grade is in `.factory/runs/<feature>/*-score-<scorer>.md` (full report) and in the telemetry (label, score,
reason).

## 6. Self-improvement (`factory improve`)

```bash
factory improve --dry-run          # writes the evidence prompt, changes nothing
factory improve                    # needs 10 failing grades not used before (--min-failures)
```

It collects the failing grades from the central telemetry (last 14 days, `--days`) that earlier runs did not use,
and with enough of them it:

1. Creates a worktree of the kit on `improve/<timestamp>` from `main`.
2. Runs an agent (`--runner claude` by default) with the evidence. Its instructions: only fix patterns seen in at
   least 3 runs, prefer a check over a prose rule, remove what is no longer needed, keep project-specific causes out of
   the kit and list them as recommendations, and write everything in `docs/improvement-log.md`.
3. Runs the kit's own smoke test (`--gate`). If it fails, the branch stays local for you to inspect.
4. Pushes the branch and opens a PR against the kit's `main`. **It never merges.**

After you merge it, `factory sync` (or `factory sync-all ~/projects --commit`) brings the improved rules to every
project. Watch `factory stats --all` over the following weeks: the pass rate of the scorer that triggered the change
should go up. If it does not, revert the change.

### Running it on a schedule

Everything is local, so use your machine's scheduler. Examples:

```bash
# cron (Linux, macOS): Mondays at 08:40
40 8 * * 1  cd ~ && ~/factory-kit/bin/factory improve >> ~/.factory/telemetry/improve.log 2>&1
```

On Windows, a Task Scheduler task with `python3 %USERPROFILE%\factory-kit\bin\factory improve`. The machine must be
on at that time; if it is not, the next run picks up the same failures.

## 7. Trust gate (`trust_gate`)

"Don't automate a bad loop." Automerge is something a project earns. With `trust_gate = on`, `factory ship` merges
into the integration branch only when the last `trust_window` deliveries of this project show:

- at least `trust_min_deliveries` deliveries,
- a first-pass rate (one implement attempt, one review cycle, PR opened or merged) of at least `trust_first_pass`,
- when scores exist, a scorer pass rate of at least `trust_scorer_pass`.

Until then every PR stays open for you to review and merge. `factory trust` shows where the project stands. If
quality drops later, the gate closes again on its own.

## 8. Prose budget (`prose_budget`)

Every conversation pays, in tokens, for `AGENTS.md`, `CLAUDE.md` and the description of every skill, whether the
agent needs them or not, and agents can still ignore them. `factory prose` lists what each file costs (about one token
per four characters). `factory check` warns above `prose_budget`.

The fix is to move rules down the pyramid, from the most expensive layer to the cheapest:

| Layer | Cost per conversation | Can the agent ignore it? |
|---|---|---|
| Codebase and API design (a safer API, a generator, a script) | none | no |
| Types and static analysis (a type, a lint rule) | none | no |
| Tests and runtime verification | none | no |
| Gates and CI | none | no |
| Prose (AGENTS.md, rules, skills) | every conversation | yes |
| Human review | your time | not applicable |

`factory improve` (kit and project) must name the layer of every change it makes, prefer the cheapest one that
works, report the net change in prose tokens, and delete prose that a check now enforces.

## 9. Runtime verification (`verify`, `verify_agent`)

Gates prove the code compiles and the tests pass. Verification proves the app works when it runs. Both run after
the gates and the red check, and a failure goes back to the implementer like a failing gate.

- `verify`: a command that builds, starts and exercises the app, and exits non-zero on problems, for example
  `npx playwright test`. Deterministic and cheap: prefer it.
- `verify_agent = on`: an agent (`runner_verify`, default `claude-verify`) starts the app with `verify_start` and
  uses it like a demanding user: the changed flows, edge cases, invalid input, reloads, console errors. It ends with
  `VERIFY: PASS`, `FAIL` or `SKIPPED`. It cannot edit files, and anything it leaves in the worktree is removed before
  the next commit. It costs one agent call per attempt, so turn it on for UI-heavy projects.

The result appears in the PR body. Property-based tests (fast-check, Hypothesis) complement both: the
`test-quality` scorer values them for logic with many possible inputs.

## 10. Improving a project (`factory improve --project`)

The kit-level `improve` leaves project-specific causes as recommendations. With `--project`, the evidence comes
from this project's scored deliveries, and the fix lands in the project itself: a missing setup or verify command,
a script or generator, a test helper, a lint rule, the Feature Map, and only as a last resort the "Project notes" of
AGENTS.md. It runs as a normal delivery (plan, implement, gates, review) and opens a PR into the integration branch
that the factory never merges. Its own runs are never counted as evidence for the next improvement.

```bash
factory improve --project --dry-run     # writes the task with the evidence
factory improve --project               # needs 10 unused failing grades (--min-failures)
```

## 11. GitHub Copilot telemetry (`factory import copilot`)

Work you do in Copilot Chat (VS Code) or Copilot CLI can join the same statistics, with no server, collector or
Docker: Copilot writes its OpenTelemetry data to a local JSON-lines file, and the factory imports it.

1. Print the settings with the right path for your machine, and paste them into VS Code's `settings.json`:

   ```bash
   factory import copilot --print-settings
   ```

   They turn on `github.copilot.chat.otel.enabled`, set `exporterType` to `file` and `outfile` to
   `~/.factory/copilot/otel.jsonl`, and keep `captureContent` off. For Copilot CLI, set the
   `COPILOT_OTEL_FILE_EXPORTER_PATH` variable it prints.
2. Use Copilot as usual. Then import:

   ```bash
   factory import copilot              # new interactions only, safe to run any time
   factory import copilot --truncate   # also empties the file afterwards
   factory stats --all                 # shows a "Copilot (imported)" section
   ```

Each agent interaction (one trace) becomes one record with kind `copilot`: main model, input and output tokens,
tokens served from cache, duration, model calls, tool calls, and which tools failed. Interactions still running are
left for the next import. Already imported traces are remembered, so nothing is counted twice.

What it does not record, by design: prompts, responses, code, file names and tool arguments. Copilot does not
capture content unless you turn it on, and the importer never reads it. On a work laptop, check your company's
policy anyway, and note that an enterprise can enforce its own telemetry settings over yours.

### AI Credits estimate

Since June 2026 Copilot bills GitHub AI Credits instead of premium requests: each plan includes a monthly amount of
credits (expressed in USD), and every interaction consumes credits according to its tokens (input, output and cached)
at the published rate of its model. The importer already records exactly those tokens, per model, so the factory
can estimate the credits:

```bash
factory import copilot --init-prices    # creates ~/.factory/copilot/prices.conf with the models you have used
```

Fill in each model's rates from GitHub's Copilot billing documentation, in USD per 1 million tokens
(`model = input, output, cached_input`, `*` allowed as a wildcard), and your plan's monthly `allowance`.
`factory stats --all` then shows the estimated credits per model, for the period and for this month, and the share of
your allowance used. Run `--init-prices` again after you start using a new model: it appends the new ones.

The kit never hardcodes prices, because they change. The figure is an estimate built from your telemetry and your
price file, not your bill: the real amount is in GitHub's billing pages, and when your employer pays for the licence
only its administrators can see it. Plans still on the old premium request billing (some annual Pro and Pro+ plans)
are not priced by tokens, so the estimate does not apply to them.

The file format of Copilot's exporter is not documented in detail. The importer accepts the two usual shapes (OTLP
JSON and flat spans). If an import finds nothing, `factory import copilot --inspect` shows the line shapes and span
names (never the content), which is what is needed to adjust the parser.

To import automatically, schedule `factory import copilot` (Windows Task Scheduler, cron or launchd), for example
once an hour.

## 12. Usage of your coding agents (`factory import claude|codex|opencode|pi|grok|all`)

Every agent you use already writes its sessions to disk. The factory reads only their usage metadata, so all your
AI work (not only the factory's own headless runs) lands in one place, without servers, collectors or Docker.

| Source | Where it reads | Override |
|---|---|---|
| `claude` | Claude Code: `~/.claude/projects/<project>/<session>.jsonl` | `CLAUDE_CONFIG_DIR` |
| `codex` | Codex CLI: `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` (and `.zst` with Python 3.14+), `archived_sessions` | `CODEX_HOME` |
| `opencode` | OpenCode: `opencode.db` (SQLite) or `storage/message/` under `~/.local/share/opencode` (also `%APPDATA%` and `~/Library/Application Support`) | `OPENCODE_DATA_DIR` |
| `pi` | Pi agents (gentle-shell included): `~/.pi/agent/sessions/` | `PI_CODING_AGENT_DIR` |
| `grok` | Grok Build: `~/.grok/sessions/`, best effort (format not documented) | `GROK_HOME` |
| `copilot` | GitHub Copilot: the OpenTelemetry file (section 11) | `--file` |

```bash
factory import all                    # every agent, then Copilot if its file exists
factory import claude --days 30       # one agent, only files changed in the last 30 days
factory import pi --inspect           # what would be read: files, sessions, models (never content)
factory import all --init-prices      # ~/.factory/prices.conf with the models that need a price
factory stats --all                   # "Agent usage (imported from session logs)"
```

What is read: model, input, output, cache read, cache write and reasoning tokens, the cost the agent reports
itself, tool names and whether a call failed, timestamps, and the working directory (only its last folder name, to
group by project). What is never written to the telemetry: prompts, responses, code, tool arguments or outputs.

How it stays correct: sessions keep growing, so each import appends only what each session used since the previous
import, and unchanged files are skipped by size and modification time. Run it as often as you like, or schedule it.

Details per agent:

- **Claude Code** logs each streamed response several times; the importer keeps the last line of each request. Its
  logs are known to under-report uncached input tokens on some versions, so treat Claude input figures as a lower
  bound. Cache reads and writes are reported separately.
- **Codex** writes cumulative totals; its input includes cached tokens, which the importer separates.
- **OpenCode** and **Pi** report their own cost per message, which `stats` uses as is.
- **Claude Code, Codex and Grok Build** report no cost. `stats` prices them with `~/.factory/prices.conf`
  (same format as the Copilot file, rates per 1 million tokens). On a subscription this is the API-equivalent value
  of the work, not what you pay.
- **Grok Build**: the session format is not documented, so any record with a usage block is counted. If nothing is
  imported, `factory import grok --inspect` prints the line shapes (keys only) needed to adjust the reader.

Note that the factory's own runs (`claude -p`, `pi -p`) also leave session logs, so their tokens appear here as well.
The delivery statistics above them count minutes and attempts; this section counts tokens, so nothing is added twice
within one section.

## What this does not do (yet)

- It does not measure the escape rate (bugs found after merge). Until it does, note reverts and hotfixes in the
  feature's ODD Log, so the next scorer and `improve` run can see them.
- It does not keep acceptance scenarios hidden from the implementer (holdout sets). The red check and the separate
  reviewer are the current defenses against tests that game the gate.
- Scorers judge transcripts, so a runner that prints little gives them little to judge.
