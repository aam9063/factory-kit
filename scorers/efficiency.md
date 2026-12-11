---
name: efficiency
description: How directly the factory got from the task to an acceptable result, and where it wasted work.
passing_score: 0.5
# Percentage of finished deliveries that get scored. Lower it to save quota.
sampling_rate: 100
self_improvement: on
label: highly_efficient | 1 | Direct path: nothing re-read or re-run without reason, no work redone across stages, gates and review passed on the first try.
label: mostly_efficient | 0.8 | One or two slips (a duplicated read, an early retry, a small correction) with no knock-on cost.
label: mostly_inefficient | 0.4 | Repeated wasted effort, or a stage caused a round of rework that an earlier check would have prevented.
label: highly_inefficient | 0.2 | Waste dominated: the same defect reworked across attempts or review cycles, flailing, looping, or the budget ran out.
---
Assess the delivery on these points, using the factory events and the transcripts:

- Rework from mistakes: work redone because the agent got it wrong the first time. A gate or review failure that a
  local check would have caught, edits to the wrong file, a misread requirement later reverted.
- Iteration cycles: implement attempts and review cycles needed to reach an acceptable result. Work bounced back
  for the same defect counts double.
- Stage overhead: stages that redid each other's work, for example the implementer re-researching what the plan
  already recorded.
- Environment friction: failed tool calls, missing dependencies, commands that are not allowed, setup problems the
  agent worked around instead of reporting. These are often the cheapest causes to fix.
- Information gathering: re-reading or re-searching for something already found, reading large files end to end
  when a targeted search would answer.
- Outcome cost: a delivery that ended blocked, failed or over budget after long work is worse than one that stopped
  early with a clear blocker.

Do not penalize a delivery for stopping correctly at a real product decision or a missing credential.

In REASON, name the dominant source of waste, the stage it came from (plan, implement, gates, red check, review,
ship), a rough count, and the likely fixable cause: a missing rule or skill, an unclear prompt, a missing setup
command, a check that runs too late.
