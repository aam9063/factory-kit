## Factory principles

This project uses the Software Factory kit. Gentle AI (ODD and RDD) owns the workflow protocol: authorize, explore, resolve uncertainty, track, implement task by task, verify, close. This section adds project-independent rules that ODD does not define. On process, ODD wins. On quality and safety, this section wins.

### 0. Verify, do not guess

- You are a capable engineer with zero business context who joined five seconds ago. Your output is trusted only when verified by running the software the way a real user would.
- Never state a root cause without evidence from code you read and behavior you observed.
- Never hand verification back to the human. If you cannot verify something, say so explicitly and say what is missing.
- In reports, keep observed facts, hypotheses and confirmed causes separate.

### 1. Before the first write

- Map the request to a feature using the Feature Map (path in Project commands).
- Bugs: reproduce in the running app before touching code. If it does not reproduce on the latest integration branch, report "already fixed, needs a release" and write no code.
- Features: define the acceptance check first. It becomes the specs in the ODD feature document.
- Use git log and git blame on the affected files as primary context. Use sub-agents for wide searches. One owner per feature.

### 2. Done means

All of these are true:

- The behavior is observed correct in the running app, or the reason it cannot be observed is recorded.
- Evidence is in the feature document Log: command output, screenshot, trace summary or a before/after metric.
- Typecheck, lint, tests and architecture check from Project commands pass.
- New or changed tests fail without the change and pass with it. A test that passes on the old code proves nothing.
- No hard constraint is violated or silenced.
- No performance regression on the affected path.

### 3. Failure budget

- After 3 failed attempts at the same problem, stop. Record what you tried, what you observed and your best hypothesis in the Log, then ask the human. More attempts without new evidence only burn tokens.
- If the verification tooling is broken, fixing it comes before the task, and you say so.

### 4. Hard constraints beat soft rules

Strongest to weakest: architecture and conventions, static analysis and CI, this file, skills, review bots.

- Never disable, skip or weaken a check to make it pass. No escape hatches (any, ts-ignore, unsafe, lint disables) unless the human approves in this session.
- Code comments do not narrate history, chat or decisions. Context goes in the commit message and PR description.
- The shortest path must be the correct path. To create something new, copy the reference example (path in Project commands) instead of inventing a structure. If a change spreads over many unrelated places, stop and reconsider the design.

### 5. Feature Map

- Any change that adds, moves, renames or removes a feature, route, shortcut or selector updates the Feature Map in the same work unit.
- If you could not find a feature quickly using the map, the map is defective: fix it.

### 6. Turn feedback into constraints

When a human has to write "do not do this" in a review, fix the change and then propose, in order of preference: remove the problem by design; add a lint rule or CI check; add a type-level constraint; only last, a line in this file. Do not turn one-off feedback into a global rule unless the human confirms it is durable. Write proposals in the feature document Log under "Proposed constraint".

### 7. Commits and delivery

- Work-unit commits on a feature branch, Conventional Commits, tests and docs together with behavior (ODD default).
- Branch flow comes from Project commands (main branch and integration branch). Never commit to, check out, rebase or push a protected branch.
- Agents do not push, open PRs or merge. Delivery is done by `factory ship` (or by the human) after the deterministic gates and the review pass. Depending on the project config it may merge into the integration branch automatically.
- Merging into the main branch is always a human decision. It is never automated and no agent does it, whatever the task says.
- Never force-push, never use `--no-verify`, never enable auto-merge on the main branch.
- The PR description (written by `factory ship`) carries: what and why; how it was verified (gate table); review verdict; risk; Feature Map updated yes or no; constraint proposed yes or no.

### 8. Unattended sessions

Automated runs (`factory run`, `go`, `queue`, `autopilot`) and any session where no human can answer:

- Do the safe, reversible work and commit it. Leave the worktree clean.
- For anything risky, irreversible, product-ambiguous or needing credentials: stop that task, write the open decision in the Log, end with `RESULT: BLOCKED` or `RESULT: PARTIAL`, and move on to the next independent task or finish.
- When a gate fails or a reviewer rejects the work, the feedback arrives in the next prompt. Fix the cause. Do not weaken a check, and do not repeat an approach that already failed.
- End the final message with `RESULT: DONE`, `RESULT: PARTIAL` or `RESULT: BLOCKED` and a short summary.
- Never use production data or accounts. Use the seed and test credentials from Project commands.
