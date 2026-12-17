# factory-kit

Your personal Software Factory: one repo you apply to any project, new or existing, so AI agents can plan,
build, verify, review and ship features with as little babysitting as the project has earned.

It does not replace your agent workflow, it wraps it. Gentle AI (ODD + RDD) defines how an agent works on a
feature, on any runtime (Claude Code, Codex, OpenCode, Pi). This kit adds everything around it:

- **Rules and setup:** verification principles (based on Lauren Tan's agent workflow), hard constraints, a Feature
  Map, and one command to install all of it into any project and keep it up to date.
- **Automation:** headless agents in isolated git worktrees, deterministic gates, sealed acceptance checks the
  implementer never sees, runtime verification, a reviewer from a different model, RDD risk checks, pull requests,
  automatic fixes for CI failures and merge conflicts, and merges into `dev`.
- **One model per role:** Opus plans, Sonnet implements, Haiku reviews, verifies, scores and fixes conflicts by
  default (`models.conf`), or any mix with Pi and NaN models. `factory runners` shows who does what.
- **Coordination:** a shared board, so features running in parallel see what the others change and learn.
- **Measurement and trust:** budgets, scorers that grade every delivery, statistics, and a trust gate: the factory
  only merges on its own once the numbers say it deserves to.
- **Benchmarks:** `factory bench` replays your past deliveries under several model configurations and tells you,
  with your own tasks, which implementer solves more and which reviewer lets fewer bugs through.
- **Self-improvement:** `factory improve` turns repeated failures into a pull request, on the kit or on the project.

**One rule is never automated: merging `dev` into `main` is always yours.**

## Contents

- [The big picture](#the-big-picture)
- [How a feature is delivered](#how-a-feature-is-delivered)
- [Sealed acceptance checks](#sealed-acceptance-checks)
- [What is automated and what waits for you](#what-is-automated-and-what-waits-for-you)
- [Branches and what is never automated](#branches-and-what-is-never-automated)
- [Who does what: agents, models and tools](#who-does-what-agents-models-and-tools)
- [From a brief to done: backlog and board](#from-a-brief-to-done-backlog-and-board)
- [Parallel features and the shared board](#parallel-features-and-the-shared-board)
- [How the factory gets better](#how-the-factory-gets-better)
- [Benchmarks: which model for which role](#benchmarks-which-model-for-which-role)
- [Where checks belong: the pyramid](#where-checks-belong-the-pyramid)
- [Safety layers](#safety-layers)
- [Install](#install-once-per-machine), [Quick use](#quick-use), [Updating the kit](#updating-the-kit)
- [Repository layout](#repository-layout) and [Guides](#guides)

## The big picture

The kit lives in one repo on your machine. `factory init` installs it into a project, `factory sync` keeps every
project in line with the kit. Each project keeps only its own data: commands, branches and notes.

```mermaid
flowchart LR
    KIT["factory-kit repo<br/>rules, templates, scorers,<br/>runners, CLI"]
    subgraph P1["Project A"]
        A1["AGENTS.md<br/>managed blocks + your notes"]
        A2["factory.project.conf"]
        A3[".githooks, CI workflow,<br/>gates, Feature Map"]
    end
    subgraph P2["Project B"]
        B1["same structure"]
    end
    HOME["~/.factory<br/>central telemetry,<br/>your runners and scorers"]
    KIT -- "factory init / sync" --> P1
    KIT -- "factory init / sync" --> P2
    P1 -- "every run is logged" --> HOME
    P2 -- "every run is logged" --> HOME
    HOME -- "factory improve:<br/>PR with fixes" --> KIT
```

- **`AGENTS.md`** is what every agent reads. The kit writes its managed blocks (core rules, project commands).
  The `## Project notes` section is yours and is never overwritten. `CLAUDE.md` only imports it.
- **`factory.project.conf`** is the only per-project data: commands (setup, typecheck, lint, test, verify),
  branches, runners and models, and every automation switch. Each key is explained in `template/factory.project.conf`.
- **`~/.factory/telemetry`** collects every run from every project, so learnings cross projects.

## How a feature is delivered

`factory go NAME --prompt "..."` (or `factory queue run`, or `factory autopilot`) runs the whole pipeline.
Every step is a separate process; every check that can be deterministic is.

```mermaid
flowchart TD
    START(["factory go add-login --prompt ..."]) --> WT["Create worktree and branch feat/add-login from dev"]
    WT --> BUD{"Budget left?<br/>minutes, cost, daily"}
    BUD -- no --> OB(["over-budget: stops, exit 2"])
    BUD -- yes --> PLANQ{"plan = auto / always?"}
    PLANQ -- off --> ACC
    PLANQ -- yes --> PLAN["Planner writes odd/tasks/add-login.md<br/>specs + vertical slices"]
    PLAN --> SIZE{"Small and low risk?"}
    SIZE -- yes --> ACC
    SIZE -- "no, low risk,<br/>plan_approval = agent" --> PREV["Plan reviewer agent"]
    PREV -- PASS --> ACC
    PREV -- "FAIL / NEEDS_HUMAN" --> PR1
    SIZE -- "high risk" --> PR1(["plan-review: waits for you<br/>factory approve add-login --run"])
    PR1 -. approved .-> ACC
    ACC["Acceptance author (another model) writes<br/>sealed tests in ~/.factory + an interface contract"] --> IMPL
    IMPL["Implementer runs headless<br/>task + plan + contract + board + lessons"] --> GATES["Gates: typecheck, lint, test, arch_check"]
    GATES --> RED["Red check: new tests must FAIL on dev's code"]
    RED --> SEAL["Sealed acceptance checks + suites of<br/>features already merged (regression)"]
    SEAL --> VER["Runtime verification:<br/>verify command and/or verifier agent"]
    VER --> PASS{"All passed?"}
    PASS -- "no, attempts left" --> FB["Failures become feedback<br/>(acceptance only as symptoms)<br/>the fix leaves a LESSON"] --> BUD
    PASS -- "no, out of attempts" --> FAIL(["failed: PR not opened"])
    PASS -- yes --> REB["Sync with dev, gates again"]
    REB -- conflict --> CONF["Factory merges dev in,<br/>implementer resolves the conflict<br/>(no cycle spent)"] --> IMPL
    REB -- "gates fail" --> FB
    REB --> RDD["RDD risk assessment (Gentle AI)"]
    RDD --> REV["Reviewer, a different model: VERDICT"]
    REV -- "FAIL, cycles left" --> FB
    REV -- "NEEDS_HUMAN, high risk<br/>or risky paths" --> NH(["PR opened, needs-human"])
    REV -- PASS --> PR["Push branch, open PR into dev,<br/>post the review as a comment"]
    PR --> CI["Wait for CI checks"]
    CI -- "fail, cycles left" --> FB
    CI --> TRUST{"Trust gate:<br/>has this project earned automerge?"}
    TRUST -- no --> OPEN(["pr-open: you review and merge"])
    TRUST -- yes --> MERGE(["merged into dev, worktree cleaned,<br/>acceptance suite joins the regression set"])
    MERGE --> SCORE["Delivery record + scorers grade the run"]
    OPEN --> SCORE
    NH --> SCORE
    FAIL --> SCORE
```

Step by step:

1. **Worktree.** Each feature gets its own git worktree and branch, so features never step on each other.
2. **Budgets.** Agent minutes and cost per feature and per day. When they run out, the factory stops instead of
   burning your subscription.
3. **Planning gate.** A planner writes the ODD feature document with specs and thin vertical slices. Small,
   low-risk plans continue on their own. Larger low-risk plans can be approved by a reviewer agent
   (`plan_approval = agent`). High-risk plans always wait for you, because reviewing 30 lines of plan is cheaper
   than reviewing 1000 lines of code that went the wrong way.
4. **Acceptance author.** A separate agent, ideally another model family, turns the task's acceptance criteria into
   tests, stored outside the project. The implementer only receives the interface contract.
   See [Sealed acceptance checks](#sealed-acceptance-checks).
5. **Implementer.** Runs headless with your chosen runtime and model, follows the plan and the contract, reads the
   recent lessons, commits per slice, and ends with `RESULT: DONE`, `PARTIAL` or `BLOCKED`.
6. **Gates.** Your project's own commands. Deterministic, no LLM, no tokens.
7. **Red check.** The implementer's new tests are copied onto the old code and run there. If they pass on code
   without the change, they prove nothing and go back to the implementer.
8. **Sealed acceptance and regression.** The hidden tests run once in the worktree and are removed. The suites of
   features already merged run too. Failures go back only as symptoms.
9. **Runtime verification.** A command such as `npx playwright test`, and optionally an agent that starts the app
   and uses it like a demanding user.
10. **Fix loop.** Any failure becomes feedback for the next attempt, up to `max_attempts`. After fixing, the
    implementer writes one `LESSON:` line that later implement calls read.
11. **Sync, RDD, review.** The branch is synced with `dev`. A conflict with work merged meanwhile goes back to the
    implementer to resolve, without spending a review cycle (`conflict_retries`). Gentle AI assesses risk; a reviewer
    from a different model family judges the diff. Review failures go back to the implementer, up to
    `max_review_cycles`. Files matching `risky_paths` always wait for you.
12. **PR, CI, trust gate, merge.** The PR body records every check, and the review is also posted as a PR comment.
    A failing CI run goes back to the implementer with the failed log (`ci_fix`). The factory merges into `dev`
    only if CI passes and the trust gate is open.
13. **Scoring.** Every delivery, merged or not, is recorded and graded. That data drives the trust gate and
    self-improvement.

## Sealed acceptance checks

An implementer that writes its own tests is grading its own homework: the red check proves its tests are not
empty, not that they test the right thing. Sealed acceptance checks close that gap.

```mermaid
sequenceDiagram
    autonumber
    participant F as factory
    participant A as Acceptance author<br/>(another model)
    participant S as ~/.factory/acceptance<br/>(outside the project)
    participant I as Implementer
    participant W as Feature worktree
    F->>A: task with its acceptance criteria, in a throwaway checkout of dev
    A-->>F: tests in acceptance-NAME/ + FACTORY_CONTRACT.md
    F->>F: run them on dev's code: they must FAIL (else discarded as vacuous)
    F->>S: store the tests, keep the contract
    F->>I: task + interface contract (never the tests)
    I-->>W: commits
    F->>W: copy the sealed tests in, run them once, remove them
    alt failing
        F->>I: symptoms only: "total() should be 36.0, got 40.0"
    else passing
        F->>F: continue to verification, review and PR
    end
    F->>S: after the merge, the suite joins the regression set
```

- **Interface contract.** The author also writes `FACTORY_CONTRACT.md`: module paths, function signatures, routes,
  props and error types its tests rely on. The implementer gets it as a fixed contract, so failures mean wrong
  behavior, not a different function name.
- **Symptoms, not tests.** Every assertion message starts with `SYMPTOM:` and reads like a bug report. Only those
  lines go back, so the implementer fixes the behavior instead of fitting the code to the test.
- **Regression.** When a feature merges, its suite is kept. Later features run the suites of the last
  `acceptance_regression_max` merged features too, so they cannot silently break delivered criteria.
- **When it runs.** `acceptance = auto` (default) writes a suite only when the task has acceptance criteria, as
  every story from `factory brief` does. `on` forces it, `off` disables it.
- **When the suite is wrong.** If the checks still fail after every attempt, the feature stops with a note.
  `factory acceptance show NAME` shows the files and the contract; `regen` writes a new suite and `drop` discards it.
- **Limits.** Sealed means hidden from the agent, not a security boundary: the store is outside the project and
  Claude Code is denied reading it, but tests run with your user. Use it on code you would run yourself.
  Writing good acceptance tests is the real cost: the checks are only as good as the criteria in the task.

## What is automated and what waits for you

| Phase | Automated by | Waits for you when |
|---|---|---|
| Brief to backlog (epics, stories, criteria, dependencies) | planner agent (`factory brief`) | always: you approve the backlog (`factory backlog approve`) |
| Queue and order by dependencies | orchestrator (`queue run`, `autopilot`) | a dependency is not merged yet |
| Plan of a feature | planner agent | high risk, or `plan_approval = human` for medium and large plans |
| Acceptance tests | acceptance author agent | the suite keeps failing after every attempt |
| Implementation and fixes | implementer agent | `max_attempts` used up, or the agent reports `BLOCKED` |
| Gates, red check, regression | factory, no LLM | never |
| Runtime verification | verify command and/or verifier agent | never |
| Merge conflicts with `dev` | factory + implementer | still conflicting after `conflict_retries` |
| Code review | reviewer agent, posted on the PR | `NEEDS_HUMAN`, RDD high risk (`high_risk = stop`), `risky_paths` |
| PR and CI | factory (`gh`), CI failures fixed by the implementer | still failing after `max_review_cycles` |
| Merge into `dev` | factory | trust gate not met yet, or `automerge = off` |
| Lessons and self-improvement | implementer lessons, scorers, `factory improve` | the improvement PR is never merged by the factory |
| **Merge `dev` into `main`** | **never** | **always** |

## Branches and what is never automated

```mermaid
gitGraph
    commit id: "main"
    branch dev
    checkout dev
    commit id: "integration"
    branch feat/add-login
    checkout feat/add-login
    commit id: "plan"
    commit id: "slice 1"
    commit id: "slice 2"
    checkout dev
    merge feat/add-login id: "factory merges (if trusted)"
    branch feat/dark-mode
    checkout feat/dark-mode
    commit id: "slice 1 "
    checkout dev
    merge feat/dark-mode
    checkout main
    merge dev id: "YOU merge dev into main"
```

- Agents work only on `feat/*` branches inside their worktrees. They never push, open PRs or merge: `factory ship`
  does that, with its own checks.
- The factory merges only into the integration branch (`dev`), only after GitHub confirms the PR targets it, and
  only when review, CI and the trust gate allow it.
- `main` is protected by a pre-push hook, the headless deny-list and the ship guard. Merging `dev` into `main` is
  your release decision, always.

## Who does what: agents, models and tools

Each role is a separate headless process with its own runtime, model and subscription. They never share a
session, so one subscription per role is enough: for example Pi with NaN models to implement, and Claude Code with
your Claude plan to review.

```mermaid
sequenceDiagram
    autonumber
    participant You
    participant F as factory CLI
    participant P as Planner
    participant I as Implementer
    participant G as Gates and red check
    participant V as Verifier
    participant R as Reviewer
    participant GH as GitHub
    participant S as Scorers
    You->>F: factory go add-login --prompt "..."
    F->>P: plan prompt + shared board
    P-->>F: odd/tasks/add-login.md, PLAN_SIZE, PLAN_RISK
    F->>I: task + plan + board + feedback
    I-->>F: commits, RESULT: DONE
    F->>G: typecheck, lint, test, tests on old code
    G-->>F: pass or failure output
    F->>V: start the app and use it
    V-->>F: VERIFY: PASS or FAIL
    F->>R: diff + context
    R-->>F: VERDICT: PASS
    F->>GH: push, open PR into dev, wait for CI
    F->>GH: merge into dev (only if trusted)
    F->>S: transcripts + events + diff
    S-->>F: LABEL and REASON per rubric
    F-->>You: result, PR link, exit code
```

| Role | Config keys | Typical choice |
|---|---|---|
| Role | Config keys | Default with Claude (`models.conf`) | Typical choice |
|---|---|---|---|
| Orchestrator (brief to backlog) | `runner_orchestrate`, `model_orchestrate` | Opus | the strongest model, runs once per brief |
| Planner | `runner_plan`, `model_plan` | Opus | a strong model, it runs once per feature |
| Implementer | `runner_implement`, `model_implement` | Sonnet | your main coding model (Sonnet, or DeepSeek on Pi) |
| Quick fixes (conflicts, red CI) | `runner_fix`, `model_fix` | Haiku | cheap and fast (Haiku, or GLM on Pi) |
| Acceptance author | `runner_acceptance`, `model_acceptance` | Sonnet | a different model family than the implementer |
| Verifier | `runner_verify`, `model_verify` | Haiku | read-only, can run the app |
| Reviewer (and plan reviewer) | `runner_review`, `model_review` | Haiku | a different family than the implementer (Haiku, or GLM on Pi) |
| High-risk reviewer | `runner_review`, `model_review_high` | Sonnet | stronger than the normal reviewer |
| Scorers | `runner_score`, `model_score` | Haiku | cheap, also from a different family |

**How a role gets its model.** First `model_<role>` in `factory.project.conf`; then `models.conf` (kit defaults
per role and tool, overridable in `~/.factory/models.conf` or `.factory/models.conf`); then the model of the role
it falls back to, only when both run the same tool; otherwise the tool's own default. A Claude role never ends on
`claude -p`'s own default (Opus) by accident: `factory check` warns if one would, and `model_<role> = default`
asks for it on purpose. `factory runners` prints the table of what every role resolves to, and telemetry records
the model each call really used.

`runners.conf` says how to call each CLI headless (`claude -p`, `pi -p`, `codex exec`). Override it in
`~/.factory/runners.conf` or per project in `.factory/runners.conf`. `factory runners` shows the resolved commands.

## From a brief to done: backlog and board

You write a brief; the factory does the rest. A planner turns it into a backlog of epics and user stories with
acceptance criteria and dependencies. You review it once and approve it. From then on the orchestrator decides what
runs, in which order and how many at a time, and the board shows where every story is.

```mermaid
flowchart LR
    BRIEF["docs/brief.md<br/>written by you"] -- "factory brief" --> BL["odd/backlog.md<br/>epics, stories,<br/>acceptance, after:"]
    BL -- "you review and edit" --> BL
    BL -- "factory backlog approve" --> Q[("Queue<br/>stories + dependencies")]
    BL -. "--github" .-> GH["GitHub issues<br/>epic, story, status labels"]
    Q -- "dependencies merged" --> ORCH["Orchestrator<br/>queue run / autopilot"]
    ORCH -- "one pipeline per story,<br/>N in parallel" --> PIPE["plan, implement, verify,<br/>review, PR, merge"]
    PIPE --> Q
    ORCH --> BOARD["Board<br/>terminal, board.html,<br/>GitHub labels"]
```

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Blocked: approved, dependencies pending
    [*] --> ToDo: approved, no pending dependencies
    Blocked --> ToDo: dependencies merged
    ToDo --> InProgress: orchestrator starts it
    InProgress --> InReview: PR opened
    InProgress --> NeedsYou: plan to approve, failure, budget
    InReview --> Done: merged into dev (factory or you)
    InReview --> NeedsYou: review asks for a human
    NeedsYou --> InProgress: you approve or retry
    Done --> [*]
    ToDo: To do
    InProgress: In progress
    InReview: In review
    NeedsYou: Needs you
```

- **The board is computed, not reported.** The factory derives each column from its own state (queue, feature
  state, PR), so a story is only Done when it is really merged. Agents never move cards; they share notes with
  each other on the shared board.
- **You only step in for human decisions:** the backlog, risky plans, PRs the trust gate leaves for you, and stuck
  stories. When you merge a PR on GitHub, the next cycle notices and the stories waiting for it start on their own.
- `.factory/board.html` reloads itself in the browser; with `--github` every story issue moves between `status:*`
  labels and is closed when merged.

Full guide: `docs/08-backlog-and-board.md`.

## Parallel features and the shared board

With `factory queue run --parallel 2`, several features are built at once. The agents never chat with each other
(that costs several times more tokens and only works inside one runtime). They share through a board the factory
keeps.

```mermaid
flowchart LR
    subgraph A["feat/add-login (agent A)"]
        IA["Implementer A"]
    end
    subgraph B["feat/dark-mode (agent B)"]
        IB["Implementer B"]
    end
    BOARD[("Shared board<br/>files each branch changes,<br/>overlaps, board notes")]
    IA -- "files changed +<br/>## Board notes" --> BOARD
    IB -- "files changed +<br/>## Board notes" --> BOARD
    BOARD -- "other features in prompt,<br/>OVERLAP warnings" --> IA
    BOARD -- "other features in prompt,<br/>OVERLAP warnings" --> IB
    BOARD -- "overlaps listed" --> PRB["PR bodies"]
    BOARD -- "factory board" --> YOU["You"]
```

- After every implement run the factory records the files the branch changed, plus anything the agent wrote under
  `## Board notes` (a shared helper it added, a trap in the codebase, a slow command).
- Every planner and implementer prompt shows the other features in progress, marks overlapping files, and includes
  the notes of features merged in the last `board_days` days.
- PR bodies list overlaps, so you know which PRs may conflict. `factory board` shows the same view to you.

## How the factory gets better

A factory is a trigger plus a loop. The loop only deserves automation when it is good, so the kit measures it,
uses the numbers to decide how much autonomy to give, and turns repeated failures into fixes.

```mermaid
flowchart LR
    D["Deliveries"] --> T[("Telemetry<br/>project + ~/.factory")]
    CP["Your own sessions:<br/>Claude Code, Codex, OpenCode,<br/>Pi, Grok Build, Copilot"] -- "factory import all" --> T
    T --> SC["Scorers<br/>efficiency, test-quality"]
    D -- "factory bench" --> BN["Benchmarks<br/>replay past deliveries<br/>per model configuration"]
    BN -- "which model for which role" --> MC["models.conf<br/>factory.project.conf"]
    MC --> D
    SC --> T
    T --> ST["factory stats<br/>minutes and cost per merged PR,<br/>first-pass rate, pass rates"]
    T --> TG{"Trust gate"}
    TG -- "earned" --> AM["Automerge into dev"]
    TG -- "not yet" --> HR["PRs wait for you"]
    T -- "10+ failing grades" --> IMP["factory improve"]
    IMP -- "kit causes" --> KPR["PR on factory-kit"]
    IMP -- "--project:<br/>project causes" --> PPR["PR on the project"]
    KPR -- "you merge, factory sync" --> D
    PPR -- "you merge" --> D
```

- **Telemetry.** Every plan, implement, review, verification, score and delivery writes one JSON line, locally and
  to `~/.factory/telemetry`. Cost and tokens are recorded when the runner reports them. All your other AI work
  joins it with `factory import all`: Claude Code, Codex, OpenCode, Pi and Grok Build from their session logs, and
  GitHub Copilot from a local OpenTelemetry file. Only usage metadata is read, never content.
- **Scorers.** LLM-as-a-judge rubrics (`scorers/*.md`) grade each delivery from 0 to 1 and explain the dominant
  problem and its likely fixable cause. Sampling keeps the cost under control.
- **Trust gate.** Automerge opens only after enough recent deliveries passed on the first try and scored well. If
  quality drops, it closes again on its own. `factory trust` shows where you stand.
- **`factory improve`.** With enough failing grades, an agent looks for patterns seen in at least 3 runs and opens a
  PR: on the kit for causes in the rules, prompts or CLI, or on the project (`--project`) for causes in its code,
  scripts or setup. It never merges. Each run is written to an improvement log, so you can check that the pass rate
  of the scorer that triggered it goes up afterwards.

## Benchmarks: which model for which role

`factory bench` replays deliveries you already made under several configurations (for example DeepSeek V4 Flash vs
Sonnet as implementer, GLM 5.3 Flash vs Haiku as reviewer) and compares them on your own tasks.

- **A task** is a past delivery: its prompt, the commit it started from, its approved plan and its sealed acceptance
  suite. `factory bench add` builds it from the delivery's records.
- **A trial** runs one task under one configuration in its own worktree at that commit, through the same loop as a
  delivery. It is solved when the gates and the sealed suite pass: a deterministic verdict, not an LLM judge.
- **Reviewers** review every trial; their verdicts are compared with the sealed suite (agreement, false approvals,
  false rejections).
- **Nothing leaves a trial:** no push, PR, merge, board, lessons or project telemetry. Results go to
  `~/.factory/bench/`, with a report per run.

```bash
factory bench candidates                       # deliveries that can become tasks
factory bench new models && factory bench add models feat-a feat-b feat-c
factory bench run models --dry-run             # trial matrix, budget, estimate
factory bench run models                       # run and print the report
```

Details, file formats and how to read the report: `docs/10-benchmarks.md`.

## Where checks belong: the pyramid

Instructions in prose are the most expensive way to steer agents: every conversation pays for them in tokens, and
agents can still ignore them. Mechanical checks cost nothing per conversation and cannot be ignored.

```mermaid
flowchart TB
    L1["1. Codebase and API design<br/>remove the foot-gun: safer API, generator, script"]
    L2["2. Types and static analysis<br/>a type, a lint rule, a compiler flag"]
    L3["3. Tests and runtime verification<br/>red check, property-based tests, verify"]
    L4["4. Gates and CI<br/>checks on every change"]
    L5["5. Prose: AGENTS.md, rules, skills<br/>paid in tokens every conversation"]
    L6["6. Human review<br/>your time, the most expensive"]
    L1 --> L2 --> L3 --> L4 --> L5 --> L6
    style L1 fill:#d9f2d9,stroke:#2e7d32
    style L2 fill:#d9f2d9,stroke:#2e7d32
    style L3 fill:#e8f5e9,stroke:#2e7d32
    style L4 fill:#fff8e1,stroke:#f9a825
    style L5 fill:#ffe0b2,stroke:#ef6c00
    style L6 fill:#ffcdd2,stroke:#c62828
```

Fix problems as high in this list as possible. `factory prose` shows what your instructions cost and
`factory check` warns above `prose_budget`. `factory improve` must name the layer of every change it makes and
prefers deleting prose that a check now enforces.

## Safety layers

Several independent layers stop a mistake, so no single one has to be perfect.

```mermaid
flowchart TD
    AG["Agent action"] --> L1{"Headless deny-list<br/>no push, merge, gh,<br/>reset --hard, --no-verify"}
    L1 -- blocked --> X1(["refused"])
    L1 --> L2{"Git hooks<br/>pre-push: no push to main,<br/>commit-msg: Conventional Commits"}
    L2 -- blocked --> X2(["refused"])
    L2 --> L3{"Factory checks<br/>gates, red check, sealed acceptance,<br/>verify, review, RDD, risky paths, budgets"}
    L3 -- failed --> X3(["feedback or stop"])
    L3 --> L4{"Ship guard<br/>GitHub confirms base is dev,<br/>never main"}
    L4 -- wrong base --> X4(["not merged"])
    L4 --> L5{"CI checks + trust gate"}
    L5 -- "not passed / not trusted" --> X5(["PR left open for you"])
    L5 --> M(["merged into dev"])
    M -. "your decision only" .-> MAIN(["dev into main"])
```

Also: `factory protect` sets GitHub branch protection (dry run by default), the CI workflow runs the same gates on
every PR, `.factory/STOP` stops the autopilot, and the failure budget limits retries. `gh` runs with your identity:
use a separate bot account or token if you want a hard wall.

## Install (once per machine)

```bash
git clone https://github.com/aam9063/factory-kit ~/factory-kit
chmod +x ~/factory-kit/bin/factory
mkdir -p ~/.local/bin && ln -s ~/factory-kit/bin/factory ~/.local/bin/factory
factory version
```

Requires Python 3 (standard library only), git, and for automation the GitHub CLI (`gh`). Gentle AI and your agent
runtimes are assumed to be installed and logged in already.

**Windows.** Install Git for Windows and run the factory from Git Bash. The commands in `runners.conf` and the gates
are POSIX shell, so the factory runs them through Git Bash's bash (or `FACTORY_SHELL`); `factory check` fails if it
finds none. The CLI switches itself to Python's UTF-8 mode, so agent output with any character is safe. Use a
`setup` that does not rewrite tracked files (`npm ci`, not `npm install`).

## Quick use

```bash
# New project
mkdir my-project && cd my-project
factory init --git-init
factory onboard            # prints a prompt; paste it into your agent to fill in the config
factory check --run

# Existing project
cd my-project
git switch -c chore/factory-setup
factory init
factory onboard
factory check --run
```

### From a brief

```bash
factory brief docs/brief.md                           # backlog with epics, user stories and dependencies
factory backlog approve --github                      # queue every story (and create GitHub issues)
factory autopilot --max-features 10 --parallel 2      # the orchestrator delivers them in order
factory board                                         # kanban: To do, Blocked, In progress, In review, Needs you, Done
```

### Automation

```bash
factory go add-login --prompt "add a login form"      # the whole pipeline for one feature
factory approve add-login --run                       # approve a plan that stopped at plan-review
factory queue add "dark mode" --prompt "..."          # queue several features
factory queue pull                                    # GitHub issues labeled "factory" become tasks
factory queue run --parallel 2
factory autopilot --pull-issues --max-features 5      # unattended loop, bounded
factory status                                        # features and queue
factory acceptance list                               # sealed acceptance suites (show, regen, drop NAME)
factory lessons                                       # lessons recorded after rejections
```

### Measure, trust and improve

```bash
factory stats --all --days 30       # minutes and cost per merged PR, first-pass rate, scorer pass rates
factory trust                       # has this project earned automerge?
factory prose                       # tokens your instructions cost per conversation
factory score add-login             # grade one delivery now
factory improve                     # failing grades become a PR on the kit (never merged)
factory improve --project           # ... or a PR on the project's own setup (never merged)
factory import all                  # usage of Claude Code, Codex, OpenCode, Pi, Grok Build and Copilot, from local logs
factory import all --init-prices    # model rates, to estimate API-equivalent cost
factory import copilot --init-prices # model rates, to estimate Copilot AI Credits
factory bench run models            # compare model configurations on past deliveries
```

Read `docs/06-automation.md` before the first automated run, and `docs/07-measurement.md` for the feedback loop.

## Updating the kit

```bash
cd ~/factory-kit && git pull && factory version
factory sync-all ~/projects --commit     # or `factory sync` inside each project
```

`sync` refreshes the managed rules and files. It never edits your `factory.project.conf`: new settings use safe
defaults, and `template/factory.project.conf` lists every key with an explanation, so copy the ones you want.
`factory check` warns when a project is behind the kit version.

## Repository layout

```
factory-kit/
├── bin/factory               CLI entry point
├── lib/factorylib/           the CLI (Python standard library only)
│   ├── scaffold.py           init, sync, check, hooks, protect, runners
│   ├── work.py               worktrees, plan, implement, gates, red check, verify, review, ship, conflicts, budgets
│   ├── acceptance.py         sealed acceptance suites: author, store, run, symptoms, regression
│   ├── lessons.py            lessons from rejections, shown to later implement calls
│   ├── board.py              shared board between parallel features (files, overlaps, notes)
│   ├── backlog.py            brief to backlog, approval, kanban board, GitHub issue sync
│   ├── queue.py              queue with dependencies, GitHub issue intake, autopilot
│   ├── measure.py            telemetry, scorers, stats, trust gate, prose budget, improve
│   ├── bench.py              benchmarks: replay past deliveries under several model configurations
│   ├── agents.py             imports usage from Claude Code, Codex, OpenCode, Pi and Grok Build session logs
│   └── copilot.py            imports GitHub Copilot OpenTelemetry files into the telemetry
├── runners.conf              how to call each agent CLI headless
├── models.conf               default model per role and tool (Opus plans, Sonnet implements, Haiku reviews)
├── scorers/                  rubrics that grade each delivery (efficiency, test-quality)
├── template/
│   ├── core.md               shared rules (synced into every project)
│   ├── AGENTS.md             skeleton with managed zones and your own zone
│   ├── factory.project.conf  every per-project setting, explained
│   ├── .githooks/            pre-push and commit-msg guards
│   ├── .github/              CI workflow (gates) and PR template
│   ├── .claude/settings.json deny rules for headless Claude Code
│   ├── .factory/gates.py     gates runner used by CI
│   ├── docs/feature-map.md
│   └── odd/tasks/            ODD creates one document per feature here
├── prompts/onboarding.md     prompt for an agent to fill in a project's config
├── skills/eval-skills.md     eval playbook (only when creating or editing skills)
├── runtimes.yaml             your policy in words (not read by the CLI; models.conf is)
├── tests/smoke_test.py       end-to-end test with fake agents and a fake gh (277 checks)
├── docs/                     step-by-step guides
└── VERSION
```

## Guides

| Guide | Purpose |
|---|---|
| `docs/00-machine-setup.md` | Install the kit and check Gentle AI |
| `docs/01-new-project.md` | Start a project from scratch |
| `docs/02-existing-project.md` | Add the factory to a project that already has code |
| `docs/03-daily-workflow.md` | Working a feature, RDD, branches, parallel work |
| `docs/04-improving-the-factory.md` | Turn failures into rules by hand and propagate improvements |
| `docs/05-open-questions.md` | What could not be confirmed in the documentation |
| `docs/06-automation.md` | The automation: pipeline, commands, shared board, safety model, setup checklist |
| `docs/07-measurement.md` | Planning gate, red check, budgets, scorers, stats, trust gate, prose budget, verification, improve, agent and Copilot usage |
| `docs/08-backlog-and-board.md` | From a brief to done: backlog, orchestrator and kanban board |
| `docs/09-acceptance-and-automation.md` | Sealed acceptance checks, regression, lessons, conflicts, CI fixes, risky paths, plan approval |
| `docs/10-benchmarks.md` | Benchmarks: compare implementer and reviewer models on your own past deliveries |
| `docs/improvement-log.md` | What each self-improvement run changed and why |
