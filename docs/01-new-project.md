# 01. New project

## Steps

```bash
mkdir my-project && cd my-project
factory init --git-init      # git init -b main + AGENTS.md, CLAUDE.md, config, feature map, odd/tasks
```

1. **Create the project skeleton** (framework, package manager, linter, tests) before asking for features. The factory verifies with real commands; without them there is nothing to verify. Commit the skeleton first.
2. **Fill in `factory.project.conf`** with the skeleton's commands. Every command must work when you run it by hand.
3. **Create the integration branch** if you use the main, dev, feature-branch flow:
   ```bash
   git switch -c dev
   ```
4. **Render and check**:
   ```bash
   factory render
   factory check --run
   ```
5. **Fill in "Project notes"** in `AGENTS.md`: stack, layout, environments, glossary, project-specific constraints.
6. **First hard constraint**: before the first feature, turn on whatever the project allows (strict typing, lint, import boundaries). It is cheapest now and most expensive to add later.
7. **Commit**: `chore: add software factory` (on a branch; you do the merge).
8. **First feature**: describe it in the runtime you chose and let ODD create `odd/tasks/<feature>.md`. See `03-daily-workflow.md`.

## What to ask at the start

Tell the agent the project goal and to follow ODD. You do not need to explain the workflow: Gentle AI applies it on every request.

## Common mistakes

- Asking for features before there are tests and lint. The agent cannot verify, and the factory degrades to "looks like it works".
- Leaving `test` empty in the config. It is the only required key for a reason.
- Putting project rules inside the managed block of `AGENTS.md`. `factory sync` rewrites it. Project rules go under "Project notes".
