# 09. Sealed acceptance checks and the rest of the automation (v0.9)

This version closes the last loops that still needed you between "task queued" and "PR merged into dev":
an independent check of what the implementer built, regression of features already delivered, lessons that carry
across attempts, merge conflicts, CI failures, risky files and plan approval.

## 1. Sealed acceptance checks

### Why

The implementer writes its own tests, and the red check proves they fail without the change. That proves the tests
are not empty, not that they test what the task asked. An agent that misunderstood the task writes code and tests
that agree with each other. A second agent that only sees the task, and writes tests the implementer never sees,
breaks that agreement.

### How it works

1. **Author.** Before implementing, `runner_acceptance` / `model_acceptance` (empty runner means
   `runner_implement`) runs in a throwaway checkout of the base branch with the task. It writes:
   - tests inside a folder named `acceptance-<feature>`, where your test command collects them,
   - `FACTORY_CONTRACT.md`: the public interface the tests rely on.
   Every assertion message starts with `SYMPTOM:` and reads like a bug report.
2. **Base check.** The suite runs on the base code. It must fail (the feature does not exist yet). A suite that
   passes is discarded as vacuous.
3. **Store.** Tests go to `~/.factory/acceptance/<project>/<feature>/`, outside the project and every worktree.
   Headless Claude Code calls get a deny rule for that folder. The implementer receives only the contract.
4. **Run.** After the gates and the red check pass, the factory copies the suite into the worktree, runs
   `acceptance_cmd` once and removes the files again (also after a crash, on the next run).
5. **Feedback.** Only the `SYMPTOM:` lines go back. Without them, the factory sends the failing check names and
   the error type, never the test code or the sealed file names.
6. **Regression.** On merge (by the factory, or by you on GitHub, picked up by `refresh_prs`) the suite is marked
   `merged`. Later features also run the suites of the last `acceptance_regression_max` merged features.

### Configuration

```ini
acceptance = auto            # auto: only when the task has acceptance criteria | on | off
acceptance_cmd = pytest {files}
runner_acceptance = codex    # another model family than the implementer, if you have it
model_acceptance =
acceptance_regression = on
acceptance_regression_max = 20
```

`acceptance_cmd` examples: `pytest {files}`, `npx vitest run {files}`, `npx jest {files}`. For .NET, point it at a
test project filter, for example `dotnet test --filter FullyQualifiedName~Acceptance`. Empty means `test_red_cmd`,
then the test command with the files appended.

### When the suite itself is wrong

The author can misread the task too. If the checks still fail after `max_attempts`, the feature stops with a note:

```bash
factory acceptance show add-login     # files, status, contract
factory acceptance regen add-login    # write a new suite
factory acceptance drop add-login     # discard it and continue with the gates only
factory go add-login                  # resume
```

Stories from `factory brief` always have acceptance criteria, so they always get a suite. The better the criteria,
the better the suite: that is where your time goes now, not in reviewing code.

### Limits

Hidden is not a security boundary: tests run as your user, and an agent with a broad shell could look for them.
The implementer's shell is limited to your gate commands, and it is never told where the suites are.

## 2. Lessons from rejections

When an implementer receives feedback (gates, red check, acceptance, verification, review, CI), it is asked to end
its fix with one line:

```
LESSON: normalize text before comparing, lookups are case-insensitive
```

The factory keeps them in `.factory/lessons.jsonl`. The last `lessons_max` (12) of the last `lessons_days` (14 days)
go into every implement prompt of the project. They are short-lived on purpose: `factory improve --project` reads
them with the scores, and turns the ones that keep coming back into a lint rule, a helper, a test or a line in
AGENTS.md. `factory lessons` lists them, `factory lessons --clear` forgets them. Conflict fixes never record lessons.

## 3. Merge conflicts

Before: a conflict with work merged meanwhile stopped the feature at `blocked-conflict`.
Now: the factory merges the latest base into the branch, leaves the conflict markers, and sends the implementer
the list of files to resolve. It finishes the merge with `git commit --no-edit`. This does not spend a review cycle,
up to `conflict_retries` (2) times. From then on the branch syncs by merge instead of rebase, so the resolved
conflicts are not replayed.

Since 0.11 `factory ship <feature>` does the same when the conflict appears outside a delivery, for example after you
merged another PR because the trust gate asked you to. The conflict goes to the fix runner (`runner_fix`, Haiku with
Claude). `factory ship <feature> --no-resolve` stops at the conflict as before.

## 4. CI failures and late gate failures

- `ci_fix = on`: when the PR checks fail, the factory fetches the failed steps (`gh run view --log-failed`) and sends
  them to the implementer as one more review cycle. The PR is updated in place.
- When the gates fail after syncing with the base branch, the output goes back the same way.
- Both stop at `max_review_cycles`.

## 5. Review on the PR

The reviewer agent already ran before the PR (`review = on`): `FAIL` goes back to the implementer, `NEEDS_HUMAN`
stops. With `review_comment = on` its report is also posted as a comment on the PR, once per reviewed commit, so the
review lives where your team expects it.

## 6. Risky paths

```ini
risky_paths = **/auth/**,**/payments/**,**/migrations/**,*.sql,.github/workflows/**,**/.env*
```

A feature that changes a matching file is fully built, verified, reviewed and opened as a PR, but never merged on
its own: status `needs-human`, column "Needs you". The PR body lists the files.

## 7. Plan approval by an agent

```ini
plan_approval = agent
```

Medium or large plans with low risk are approved by the reviewer runner (`VERDICT: PASS`) instead of waiting for
you. High-risk plans, plans with open questions and `plan = always` still wait for `factory approve NAME --run`.

## What still waits for you

- Approving the backlog (`factory backlog approve`): it is the product decision.
- High-risk plans, `NEEDS_HUMAN` reviews, RDD high risk with `high_risk = stop`, and `risky_paths`.
- Anything that ran out of attempts, cycles, conflicts or budget.
- The trust gate, until the project has earned automerge.
- Merging `dev` into `main`. Always.
