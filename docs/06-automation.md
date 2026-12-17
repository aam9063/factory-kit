# 06. Automation

Everything the factory can do without you, and the one thing it never does: **merging the integration branch into the main branch is always yours.**

## The pipeline

```
factory go <feature> --prompt "..."

  create worktree + branch feat/<feature> from the integration branch (dev)
  -> planner writes odd/tasks/<feature>.md            (plan = auto | always)
     medium, large or high risk? stops at plan-review until: factory approve <feature> --run
  -> implementer runs headless in the worktree        (runner_implement), follows the plan slice by slice
     its prompt includes the shared board: other features in progress, overlaps, their notes
  -> gates run (typecheck, lint, test, arch_check)    deterministic, no LLM
  -> red check: new tests run against dev's code      they must FAIL there (test_red)
  -> runtime verification                              verify command and/or verifier agent (verify, verify_agent)
     fail? the output goes back to the implementer, up to max_attempts and the feature budget
  -> sync with dev (rebase), gates again
  -> RDD assessment (Gentle AI)                       risk: high / not high / unknown
  -> reviewer runs on the diff                        (runner_review), ends with VERDICT
     FAIL? the review goes back to the implementer, up to max_review_cycles
  -> push branch, open PR into dev                    (gh)
  -> wait for CI checks                               (ci_wait)
  -> trust gate: has this project earned automerge?   (trust_gate) no: the PR stays open for you
  -> merge into dev, delete branch and worktree       (automerge = dev)
  -> delivery record + scorers grade the run          (scoring), feeds factory improve
```

If anything fails, it stops where it is and tells you the state with `factory status`. Nothing past the failing step happens.

### Statuses that are not about the code

| Status | What happened | What to do |
|---|---|---|
| `runner-unavailable` | A runner could not work at all: quota ("You've hit your 5-hour limit"), rate limit or login. Nothing was opened as if reviewed or verified. | When it is back: `factory go <feature>`. It resumes at the stage that failed; a build that already passed on the same commit is not repeated. |
| `acceptance-failed` | `acceptance = on` and the acceptance author failed (broken runner). | Fix the runner (`factory runners`), then `factory go <feature>`. With `acceptance = auto` the delivery goes on, the run prints a WARNING and the PR says the suite is **NOT AVAILABLE**. |
| `worktree-broken` | The worktree is gone, is not a worktree, or HEAD is off the feature branch. `git worktree repair` was tried. No agent attempt was spent. | Fix it, or `factory abort <feature>` and `factory go <feature>`. |
| `blocked-conflict` | Only with `factory ship --no-resolve` or after `conflict_retries`: `factory ship` resolves conflicts itself. | `factory ship <feature>`, or resolve by hand in the worktree. |

A queue run stops starting items when one ends `runner-unavailable`, and the queue items always follow their
features: a story you ship or approve by hand is updated in the queue too.

## Commands

| Command | What it does |
|---|---|
| `factory feature NAME` | Branch + worktree from the integration branch, runs `setup` |
| `factory run NAME --prompt TEXT` | Implement headless, run gates, feed failures back (no push) |
| `factory gates [path]` | Run the configured gates in a folder |
| `factory review NAME [--high]` | Review a feature branch and print the verdict |
| `factory ship NAME [--no-merge]` | Gates, RDD, review, push, PR, CI wait, merge into dev |
| `factory go NAME --prompt TEXT` | plan (if on) + `run` + `ship` with review cycles |
| `factory approve NAME [--run]` | Approve the plan of a feature stopped at plan-review, and deliver it |
| `factory queue add "title" [--prompt TEXT]` | Add a task to the queue |
| `factory queue pull [--label factory]` | Turn open GitHub issues with that label into queue items |
| `factory queue run [--parallel N] [--limit N]` | Process the queue, one worktree per feature |
| `factory autopilot [--pull-issues] [--max-features N] [--once]` | Loop: pull issues, run the queue, wait, repeat. Bounded |
| `factory status` | Features and queue |
| `factory board` | Features in progress, files that overlap between them, and the notes their agents shared |
| `factory stats [--all] [--days N]` | Runner, delivery and scorer statistics (see `07-measurement.md`) |
| `factory score NAME` / `factory improve [--project]` | Grade a delivery now / self-improvement PR on the kit or on the project |
| `factory trust` / `factory prose` | Trust gate status / tokens your instructions cost per conversation |
| `factory abort NAME` / `prune` | Remove a feature / remove merged ones |
| `factory runners` | Show runner commands and which tools are installed |
| `factory hooks` | Install the git hooks |
| `factory protect [--apply]` | Branch protection on the remote (dry run by default) |
| `factory sync-all ROOT [--commit]` | Sync every factory project under a folder |

Create the file `.factory/STOP` while autopilot is running to make it stop after the current batch.

## Shared board (agents that see each other)

Agents in parallel features do not chat. They share through the board, which the factory keeps:

- After every implement run, the factory records the files the branch changed, and any `## Board notes` section the
  agent wrote at the end of its final message (shared helpers, traps, decisions that affect shared code).
- Every planner and implementer prompt includes the other features in progress (task, status, files, notes), marks
  the files that overlap with its own branch, and shows the notes of features merged in the last `board_days` days.
- The PR body lists overlaps with features still in progress, so you know which PRs may conflict.
- `factory board` shows the same view to you. `factory prune` clears old records.

This works with every runtime (Claude Code, Pi, Codex), costs no extra agent calls, and leaves a written trace. For
work where agents must argue in real time (several hypotheses for one hard bug), use Claude Code's agent teams by hand
instead; they cost several times more tokens. `board = off` disables the board.

## Safety model

The automation is allowed to merge into `integration_branch` only. These guards are independent of each other:

1. **Agents cannot publish.** The headless Claude runner has `git push`, `git merge`, `git rebase`, `gh`, `--no-verify` and checkouts of protected branches in its deny list. Delivery is done by `factory ship`, not by the agent.
2. **`ship` refuses to merge into the main branch.** It merges only when the PR base equals `integration_branch` and differs from `main_branch`, and it asks GitHub what the PR really targets right before merging.
3. **Git hooks** (`.githooks/pre-push`) block pushes to the main branch and non-fast-forward pushes to main and the integration branch. You override with `FACTORY_ALLOW_MAIN=1`. A `commit-msg` hook enforces Conventional Commits.
4. **Gates are mandatory.** No `test` gate configured means nothing ships.
5. **High risk stops by default.** If RDD flags the change as high risk, or its assessment fails, `ship` opens the PR and waits for you (`high_risk = stop`). Set `high_risk = review` to let the stronger reviewer (`model_review_high`) decide instead.
6. **Failure budget.** `max_attempts` per feature and `max_review_cycles`. After that it stops and reports. `autopilot` has `--max-features`.
7. **CI and branch protection** (`factory protect`) add server-side checks.

Limits you should know:

- `gh` runs with **your** GitHub identity. Server-side protection cannot tell the factory from you. If you want a hard wall, give the factory a separate machine user or token that has no right to merge into main.
- The hooks stop accidents, not a determined `--no-verify`. The runner deny list covers the agent, not you.
- Reviews by an LLM are a filter, not a guarantee. `automerge = off` is one line away.

## Setup checklist

1. `gh auth login`, and the repo needs a remote called `origin`.
2. Create `dev` and push both branches (`FACTORY_ALLOW_MAIN=1 git push origin main`, then `git push origin dev`).
3. Fill `setup`, `typecheck`, `lint`, `test` and `gates` in `factory.project.conf`.
4. Edit `.github/workflows/factory-gates.yml` to install your toolchain (Node, pnpm, Python). The job is named `gates`.
5. `factory runners` and compare each command with `<tool> --help`. Fix flags in `~/.factory/runners.conf`.
6. Optional: `factory protect` (dry run), then `factory protect --apply`.
7. Try it: `factory go hello --prompt "add a hello endpoint" --no-merge`, read the PR, then drop `--no-merge`.

## Runners

`runners.conf` maps a name to a shell command with placeholders (`{prompt_file}`, `{model}`, `{allowed_tools}`, `{disallowed_tools}`). The defaults for `claude`, `claude-review`, `codex` and `pi` are best guesses from the tools' documentation, **not verified** on your machine. Override any of them in `~/.factory/runners.conf` or `<project>/.factory/runners.conf`.

The commands are POSIX shell (`$(cat {prompt_file})`). On Linux and macOS they run through `/bin/sh`; on Windows
through Git Bash, found next to `git`, or the bash in `FACTORY_SHELL`. `factory runners` prints which shell is used and
`factory check` fails on Windows when there is none: cmd.exe would hand the agents the literal text `$(cat ...)`.

Which model each role gets is in `models.conf` and `factory runners` prints the table (see the README, "Who does
what").

A new runner is one line. It must read the prompt from `{prompt_file}`, work in the current directory, and exit non-zero on failure. The implementer must end with `RESULT: DONE|PARTIAL|BLOCKED`. The reviewer must end with `VERDICT: PASS|FAIL|NEEDS_HUMAN`.

To use DeepSeek through Pi for implementation and Claude for review:

```
runner_implement = pi
model_implement = deepseek-v4-flash
runner_review = claude-review
model_review = claude-haiku-5-5
model_review_high = claude-sonnet-5-5
```

Leaving a `model_*` key empty is fine: `models.conf` fills it in. It never means "Opus" by accident any more.

## Where things are stored

- `<project>.worktrees/<feature>/`: the worktrees, next to the project.
- `.factory/features/*.json`, `.factory/queue/*.json`: state. Git-ignored.
- `.factory/runs/<feature>/`: every prompt and log of every run. Git-ignored.
- `.factory/features/board/*.json`: the shared board, one record per feature. Git-ignored.
- `.factory/runs.jsonl`: one line per run, used by `factory stats`.
- `~/.factory/telemetry/runs.jsonl`: the same lines from every project, used by `stats --all`, the daily budget and `improve`.

## Testing the kit itself

`python3 tests/smoke_test.py` runs 133 checks end to end with fake runners, a fake `gh`, a fake RDD and a local bare remote. It proves the pipeline logic and the guards. It does not prove that the real CLIs accept the flags in `runners.conf`.
