#!/bin/sh
# Pretend to be an implementing agent (also planner and improvement agent). $1 is the prompt file.
name=$(basename "$PWD")
if grep -q "You are the planner" "$1"; then
  mkdir -p odd/tasks
  printf '# %s\n\n## Specs\n\n- S1: the file exists\n\n## Tasks\n\n- slice 1\n\n## Log\n' "$name" > "odd/tasks/$name.md"
  git add -A && git commit -q -m "docs(odd): plan $name"
  echo "FACTORY_USAGE: cost=0.01 tokens=500"
  echo "PLAN_SIZE: ${FAKE_PLAN_SIZE:-small}"
  echo "PLAN_RISK: ${FAKE_PLAN_RISK:-low}"
  echo "RESULT: DONE"
  exit 0
fi
if grep -q "You are the product planner" "$1"; then
  mkdir -p odd
  cat > odd/backlog.md <<'BACKLOG'
# Backlog

A tool for athletics coaches to plan training.

## E1 Foundation
The project skeleton.

### S1 setup: Project foundation | size M | risk low | after: -
As a developer, I want a skeleton, so that stories can be delivered.
Acceptance:
- tests run

## E2 Coaching
Coaches manage athletes.

### S2 login: Coaches log in | size S | risk low | after: setup
As a coach, I want to log in, so that my data is private.
Acceptance:
- a coach can log in

### S3 reports: Weekly report | size S | risk low | after: setup
As a coach, I want a weekly report.
Acceptance:
- the report lists sessions

### S4 profile: Coach profile | size S | risk low | after: login
As a coach, I want a profile page.
Acceptance:
- the profile shows the name

## Open questions
BACKLOG
  if [ -n "$FAKE_BRIEF_QUESTION" ]; then echo "- Which units, km or miles?" >> odd/backlog.md; fi
  echo "RESULT: DONE"
  exit 0
fi
if grep -q "self-improvement agent" "$1"; then
  mkdir -p docs
  echo "## $(date +%F) improvement" >> docs/improvement-log.md
  git add -A && git commit -q -m "docs: record improvement findings"
  echo "RESULT: DONE"
  exit 0
fi
if grep -q "Feedback from the previous attempt" "$1"; then
  echo good > "$name.txt"
else
  echo "${FAKE_FIRST_CONTENT:-good}" > "$name.txt"
fi
if [ -n "$FAKE_TESTS" ]; then
  mkdir -p tests
  if [ "$FAKE_TESTS" = tauto ] && ! grep -q "do not prove the change" "$1"; then
    echo "true" > "tests/${name}_test.sh"
  else
    echo "grep -q good $name.txt" > "tests/${name}_test.sh"
  fi
fi
date +%s%N > "$name-$$.note"
if [ -n "$FAKE_SHARED" ]; then echo "$name" >> shared.txt; fi
git add -A
git commit -q -m "feat: add $name"
echo "implemented $name"
echo "FACTORY_USAGE: cost=${FAKE_COST:-0.05} tokens=1000"
if [ -n "$FAKE_NOTE" ]; then printf '## Board notes\n\n- %s from %s\n\n' "$FAKE_NOTE" "$name"; fi
echo "RESULT: DONE"
