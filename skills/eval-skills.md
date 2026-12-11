# Skill eval playbook

Load this only when you create or modify a skill. It is not part of AGENTS.md, so it does not cost context in normal work.

A skill encodes a lesson from an observed failure mode of agents ("stop guessing, read the code", "how to drive the app", "how to take a trace"). A skill that was never evaluated is a guess.

## Procedure

1. The coordinator agent writes a rubric: what the skill must achieve, as 5 to 10 observable items.
2. The coordinator spawns N sub-agents, each in its own directory with neutral names. Sub-agents must not realize they are being evaluated, because that changes their behavior.
3. Each sub-agent does a realistic task that needs the skill.
4. The coordinator scores every run against the rubric (0 to 10).
5. A judge agent on a different model cross-checks the scores, to remove self-bias.
6. Repeat across the models and runtimes you actually use.
7. Hill-climb: modify the skill, re-run, until every rubric item reaches the target or progress stalls. Then report.

## Where things live

- Skill: your skills directory for the runtime.
- Evals: `evals/<skill-name>/` in the repo that owns the skill (rubric, task prompts, scores, judge notes).

## Rules

- Record scores per model. A skill that works on one model and fails on another is a finding, not a pass.
- Keep the rubric stable while hill-climbing. Changing it mid-run hides regressions.
- Retire a skill when a hard constraint (lint, CI, type check) can replace it.
