# 04. Improving the factory

The factory improves when each repeated failure becomes a constraint.

This guide is the manual loop. `factory improve` automates it from scored deliveries and opens the PR for you: see `07-measurement.md`.

## The loop

1. An agent fails, or you write "do not do this" in a review.
2. You fix the PR.
3. You decide how to make it impossible next time, in this order:
   1. Eliminate it by design (change the architecture or API so the error cannot exist).
   2. A lint rule or CI check.
   3. A type-level constraint.
   4. Only as a last resort, a line in AGENTS.md or a skill.
4. Do not turn a one-off comment into a global rule unless you confirm it is durable.

## Where each lesson goes

| Kind of lesson | Destination |
|---|---|
| Applies only to this project | "Project notes" in its `AGENTS.md`, or better, a check in its CI |
| Applies to all your projects | `template/core.md` in the kit |
| A repeatable procedure | A skill (evaluate it with `skills/eval-skills.md`) |
| About how you like to work | Each runtime's global file |

## Propagating an improvement

```bash
# 1. Edit template/core.md in the kit and commit it
cd ~/factory-kit
# edit, commit, bump VERSION if needed

# 2. In each project
cd ~/projects/my-project
git switch -c chore/factory-sync
factory sync
git diff        # review
```

`factory sync` only rewrites what is between the `factory:` markers. Your "Project notes" and your config are never touched. `factory check` warns when a project is behind the kit version.

## Kit versioning

- Wording change or small rule: bump the patch (0.1.0 to 0.1.1).
- New rule or behavior change: bump the minor (0.1.x to 0.2.0).
- Template structure or markers change: bump the major and document the migration.

## When to retire a rule

A prose rule that a lint or test already covers is dead weight. Remove it and let the check decide.

## Useful metrics

To decide which runtime goes with which kind of feature, do not wait for impressions: replay 6 to 8 past deliveries
under each candidate configuration with `factory bench` (see `10-benchmarks.md`). It reports solved and first-try
rates, attempts, minutes and cost per implementer, and false approvals per reviewer.
