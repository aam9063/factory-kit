You are onboarding the project at {{PROJECT}} into the Software Factory. Follow ODD. This task changes configuration and documentation only: do not modify application source code.

Goal: make `factory.project.conf` and the Feature Map true, so that future agents can verify their own work.

1. Explore the repo: package.json scripts, Makefile, pyproject, CI workflows, README, test config, lint config, env examples. Work out how to run, build, typecheck, lint, test and (if it exists) run end-to-end tests.
2. Fill `factory.project.conf`. Rules:
   - Only write a command if you ran it and saw it work. Record the exact command you ran.
   - If something does not exist (no typecheck, no e2e), leave it empty and list it as a gap. Never invent a command.
   - `seed` and test credentials: only if the project already has them. Never use production data or accounts.
   - `reference_example`: pick the cleanest existing example of how a new feature, endpoint or component is built.
   - Also set `setup` (the command that installs dependencies in a fresh checkout, for example `pnpm install`) and check `gates`. Verify `setup` works in a clean worktree: `factory feature onboarding-check`, then `factory abort onboarding-check`.
3. Run `factory render` so AGENTS.md picks up the values.
4. Build the Feature Map in `docs/feature-map.md` for the 3 to 5 most important features. Use the entry format in that file. Explore the code and, if the app can be run, the running app. Include selectors or test ids only if you saw them in the code.
5. Under "Project notes" in AGENTS.md, fill Stack, Repo layout, Environments and Known pitfalls from what you actually read. Leave Domain glossary and project-specific constraints for the human.
6. Propose, but do not implement, up to 5 hard constraints worth enforcing in CI for this project (import boundaries, banned patterns, strict typing). For each: the problem it prevents, the tool that would enforce it, and the effort.
7. Run `factory check --run` and include the output.
8. Commit on a branch named `chore/factory-onboarding` using Conventional Commits. Do not push.

Final report, in this order: commands verified (with output), gaps, Feature Map entries created, proposed constraints, open questions for the human. Keep facts, hypotheses and open questions separate.
