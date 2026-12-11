# 03. Daily workflow

## Working a feature

Gentle AI runs ODD on every request. You do not need to ask for a plan.

1. **Describe what you want** in the runtime you chose (see `runtimes.yaml`).
2. ODD authorizes, explores, resolves uncertainty and classifies the work. Work is "large" when it could not be resumed from the request plus `git diff`. Small, understood work creates no document.
3. If large, it creates `odd/tasks/<feature>.md` with: `## Specs` (S1, S2... with exact strings, errors and examples, plus acceptance criteria), `## Tasks` (one line per task with its S# and its commit) and `## Log` (L1 is your original request; then corrections and evidence).
4. It implements task by task, test first when a runnable deterministic test exists, with **one commit per work unit** (about 400 lines as a heuristic), Conventional Commits, on a feature branch.
5. It verifies each spec against the real app and leaves the evidence in the Log.
6. It closes. **Push, PR and merge are yours.**

## Resuming a feature

Open a new session and say: "continue `odd/tasks/<feature>.md`". The document lets it resume without rebuilding the plan.

## RDD: risk-based review

RDD assesses each work-unit commit against the last reviewed boundary:

- Passive or low risk: silent, structural checks only.
- Medium: not reviewed on its own; it stays pending in its slice until a high-risk commit closes the slice or you ask for review.
- High: consent is requested, and review runs only if you grant it.

Check the state with:

```bash
gentle-ai review assess --cwd . --agent <runtime> --base-ref <last-reviewed-boundary> --committed-only --json
```

RDD evidence does not authorize commits, pushes, PRs or releases.

## Recommended Git flow

```
main  <-  dev  <-  feat/<name>
```

- Each feature on its own branch from `dev`. The agent commits there.
- You push, open the PR into `dev` and merge by hand. No auto-merge.
- `dev` goes to `main` when you decide.
- ODD delivery strategy per feature: `ask-on-risk` (default), `auto-chain`, `single-pr` or `exception-ok`. They only affect publishing (push or PR), never local commits.

## Automated delivery

Everything above can run without you: `factory go NAME --prompt "..."` does the implementation, gates, review, push, PR and merge into `dev`. In that mode the agent does not push or merge, the factory does, after the gates and the review pass. See `06-automation.md`.

## Several features in parallel

One feature, one owner, one session. To parallelize, one feature per worktree:

```bash
git worktree add ../my-project-feat-a -b feat/a dev
git worktree add ../my-project-feat-b -b feat/b dev
```

Or let `factory feature NAME` do it. Open each in its own folder and, if you want, in different runtimes per `runtimes.yaml`. Never two agents on the same feature. `factory queue run --parallel N` runs several features at once, one worktree each.

## Long runs without you watching

If you leave a session running and step away, the core rules (section 8 of `AGENTS.md`) apply: safe, reversible work gets committed; anything risky, irreversible, product-ambiguous or needing credentials is written in the Log as an open decision, and the agent moves on. Never use production data or accounts. In non-interactive runs, check what `ask-on-risk` does when nobody can answer (see `05-open-questions.md`).

## What to look at in a factory PR

- Every spec in the feature document has evidence in the Log.
- Commits are small and each carries its tests.
- The Feature Map is updated if routes, selectors or features changed.
- No disabled checks or type escapes.
- If a "Proposed constraint" appears in the Log, decide whether it becomes a rule (see `04-improving-the-factory.md`).
