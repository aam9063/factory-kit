# 02. Existing project

The goal is to break nothing and get verification working before asking for any work.

## Steps

1. **Working branch**:
   ```bash
   cd my-project
   git switch -c chore/factory-setup
   ```
2. **Install**:
   ```bash
   factory init
   ```
   What it does with what you already have:
   - Existing `AGENTS.md`: adds the factory blocks on top and moves your old content under "Project notes". Review it with `git diff` and prune what is no longer true.
   - Existing `CLAUDE.md`: appends an `@AGENTS.md` line. Remove duplicated rules so AGENTS.md is the single source of truth.
   - `factory.project.conf`, `docs/feature-map.md` and `odd/tasks/`: created only if missing.
   - It never overwrites your files.
3. **Onboard with an agent**:
   ```bash
   factory onboard
   ```
   Paste the prompt into your runtime. The agent explores the repo, fills the config with commands it actually ran, creates the first Feature Map entries, proposes hard constraints and commits on `chore/factory-onboarding`. It does not touch application code.
4. **Verify by hand**:
   ```bash
   factory check --run
   ```
   If a command fails, fix it before going on. If the project has no tests, your first job is a minimal base.
5. **Review the diff** and merge into your integration branch yourself.

## If the project has no tests or lint

The most common case in older projects. The factory's first feature is a verification base (a test that boots the app, plus a linter). Ask for it as a normal ODD feature so it is recorded in its own document.

## Feature Map in large projects

Do not map everything. Start with 3 to 5 features and grow it with the work: whenever an agent cannot find something with the map, the map gets fixed (a core rule).

## Gentle AI install scope

If the project is shared with other people, consider `gentle-ai install --scope workspace` so agent files live in the repo. For personal use the global install is enough.
