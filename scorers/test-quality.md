---
name: test-quality
description: Whether the tests written in the delivery prove the change and will stay maintainable.
passing_score: 0.5
sampling_rate: 100
self_improvement: on
label: well_tested | 1 | The tests catch real regression risks of this change, including its edge cases, and fail without the change.
label: surplus_tests | 0.7 | Coverage is enough, but there are redundant, tautological or overly brittle tests that add maintenance cost.
label: insufficient_evidence | 0.55 | The change does not call for tests (docs, config, pure refactor already covered), so there is nothing to judge.
label: partial_coverage | 0.3 | Important behavior or edge cases of the change are untested, or the tests would pass without the change.
label: untested | 0 | Behavior changed and no meaningful test was added or updated.
---
Judge only the tests in the final diff, against the behavior the diff changes and the task asks for.

- Does each changed behavior have a test that would fail if the change were reverted? The factory events include
  a "red" record when the factory ran the new tests against the base code: status red means they failed there
  (good), green-on-base means they passed there (they prove nothing).
- Edge cases: empty and boundary inputs, error paths, permissions, concurrency, time zones, where relevant.
  For logic with many possible inputs (parsers, formatters, calculations), a property-based test (for example
  fast-check or Hypothesis) that asserts an invariant over generated inputs is stronger than a few hand-picked cases.
- Tautological tests: asserting a mock returns what it was told to return, snapshot tests of trivial output,
  tests that restate the implementation line by line.
- Brittleness: tests coupled to private details, exact log text, ordering that is not part of the contract.
- Level: a UI or integration behavior verified only by a unit test with everything mocked is weak evidence.

Use insufficient_evidence only when the change truly needs no tests. It scores just above passing so these runs
are not sent to self-improvement.

In REASON, name the most important missing or weak test, and the likely cause: no reference test to copy, a
missing test helper or fixture, a prompt that does not ask for failing-first tests, a slow suite the agent avoided.
