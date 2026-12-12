# factory-kit

Your personal Software Factory. One repo you apply to any project, new or existing.

Gentle AI (ODD + RDD) provides the work protocol on every runtime (Claude Code, Codex, OpenCode, Pi). This kit adds what ODD does not define:

- **Rules and setup:** verification principles (based on Lauren Tan's agent workflow), hard constraints, a Feature Map, a runtime policy, and one command to install all of it into any project and keep it up to date.
- **Automation:** headless agents in isolated worktrees, deterministic gates, a reviewer from another model, RDD risk checks, PRs and merges into `dev`. Merging `dev` into `main` is always yours.
- **Coordination:** a shared board, so features running in parallel see what the others change and learn.
- **Measurement and self-improvement:** a planning gate for risky work, tests that must fail on the old code, budgets, scorers that grade every delivery, and `factory improve`, which turns repeated failures into a PR on this kit.

## Contents

```
factory-kit/
├── bin/factory               CLI entry point
├── lib/factorylib/           the CLI code (Python standard library only)
├── runners.conf              how to call each agent CLI headless
├── scorers/                  rubrics that grade each delivery (efficiency, test-quality)
├── tests/smoke_test.py       end-to-end test with fake runners and a fake gh
├── template/
│   ├── core.md               shared rules (synced into every project)
│   ├── AGENTS.md             skeleton with managed zones and your own zone
│   ├── factory.project.conf  the only per-project data (commands, branches, automation)
│   ├── .githooks/            pre-push and commit-msg guards
│   ├── .github/              CI workflow (gates) and PR template
│   ├── .factory/gates.py     gates runner used by CI
│   ├── docs/feature-map.md
│   └── odd/tasks/            ODD creates one document per feature here
├── prompts/onboarding.md     prompt for an agent to fill in a project's config
├── skills/eval-skills.md     eval playbook (only when creating or editing skills)
├── runtimes.yaml             which runtime and model you use for what
├── docs/                     step-by-step guides
└── VERSION
```

## Install (once per machine)

```bash
git clone https://github.com/aam9063/factory-kit ~/factory-kit
chmod +x ~/factory-kit/bin/factory
mkdir -p ~/.local/bin && ln -s ~/factory-kit/bin/factory ~/.local/bin/factory
factory version
```

Requires Python 3 (standard library only). Gentle AI and your runtimes are assumed to be installed already.

## Quick use

```bash
# New project
mkdir my-project && cd my-project
factory init --git-init
factory onboard            # prints a prompt; paste it into your agent
factory check --run

# Existing project
cd my-project
git switch -c chore/factory-setup
factory init
factory onboard
factory check --run

# After improving the kit
cd ~/factory-kit && git commit -am "..." && cd -
factory sync               # in each project
```

## Updating the kit

```bash
cd ~/factory-kit && git pull && factory version
factory sync-all ~/projects --commit     # or `factory sync` inside each project
```

`sync` refreshes the managed rules and files. It never edits your `factory.project.conf`: new settings use safe defaults, and `template/factory.project.conf` lists every key with an explanation, so copy the ones you want. `factory check` warns when a project is behind the kit version.

## Automation in one minute

```bash
factory go add-login --prompt "add a login form"      # implement, gates, review, PR, merge into dev
factory queue add "dark mode" --prompt "..."          # or queue several
factory queue pull                                    # turn GitHub issues labeled "factory" into tasks
factory queue run --parallel 2
factory autopilot --pull-issues --max-features 5      # unattended loop, bounded
factory board                                         # what parallel features change and share
```

It merges into your integration branch (`dev`) only. Merging `dev` into `main` is always yours. Read `docs/06-automation.md` before the first run.

## Measure and improve in one minute

```bash
factory approve add-login --run     # big or risky features stop for your OK on the plan first
factory stats --all --days 30       # cost and minutes per merged PR, first-pass rate, scorer pass rates
factory score add-login             # grade one delivery now
factory improve                     # 10+ failing grades: a PR on this kit that fixes the pattern (never merged)
```

Read `docs/07-measurement.md` for the feedback loop.

## Guides

| Guide | Purpose |
|---|---|
| `docs/00-machine-setup.md` | Install the kit and check Gentle AI |
| `docs/01-new-project.md` | Start a project from scratch |
| `docs/02-existing-project.md` | Add the factory to a project that already has code |
| `docs/03-daily-workflow.md` | Working a feature, RDD, branches, parallel work |
| `docs/04-improving-the-factory.md` | Turn failures into rules and propagate improvements |
| `docs/05-open-questions.md` | What could not be confirmed in the documentation |
| `docs/06-automation.md` | The automation: pipeline, commands, safety model, setup checklist |
| `docs/07-measurement.md` | Planning gate, red check, budgets, scorers, statistics and self-improvement |
| `docs/improvement-log.md` | What each self-improvement run changed and why |
