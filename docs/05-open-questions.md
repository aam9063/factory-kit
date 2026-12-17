# 05. Open questions

Things that could not be confirmed in Gentle AI's public documentation. Check them before depending on them.

| Topic | What is missing | Where to look |
|---|---|---|
| Model routing | The README says agent and review-role models can be configured "where available", with no commands or keys. Unknown whether RDD review can use a different provider than the one that implemented. | `docs/trigger-rules.md` and `docs/agents.md` in the gentle-ai repo |
| ODD's effect on AGENTS.md | The docs do not say whether ODD modifies AGENTS.md. The kit assumes it does not. | Run a feature and `git diff` AGENTS.md |
| Exact task ID format | Not specified in the docs. | A real `odd/tasks/*.md` |
| `ask-on-risk` with no human | What the harness does exactly when nobody can answer. | `readme-reference.md` of gentle-pi |
| Shared Engram memory | How to share or isolate memory across runtimes and projects. | `docs/engram.md` |
| `gentle-ai review mode` | The subcommand appears in the README but `usage.md` does not document it. | `gentle-ai review --help` |
| Context files of other runtimes | Gemini CLI reads `GEMINI.md`; the kit only creates `CLAUDE.md`. If you use it, configure it to read `AGENTS.md` or create `GEMINI.md` with an import. | Gemini CLI documentation |
| Subscription terms | Using subscriptions with CLIs and in automated or unattended modes. | Each provider's terms |
| Headless flags in `runners.conf` | `--allowedTools`, `--disallowedTools`, `--permission-mode acceptEdits` for Claude Code, `codex exec --full-auto`, and `pi -p --provider nan --model` are best guesses. | `factory runners`, then `--help` of each CLI |
| Codex sandbox and worktrees | Codex's sandbox may block writes to the shared `.git` directory that linked worktrees use, which would break its commits. | Try one small feature with the `codex` runner |
| `gentle-ai review assess` output | The kit reads `review_due` and `review_due_reason` from the JSON, as the docs describe. Other fields and the `--agent` value (`rdd_agent`) are unverified. | `gentle-ai review assess --help` |
| `gh pr checks --watch` | The kit treats "no checks reported" as passed. Behavior may differ across gh versions. | `gh --version`, one real PR |
| Branch protection API | `factory protect` is untested against GitHub and classic protection on private repos needs a paid plan. | Use the dry run first |
| Headless command per runtime | `claude -p`, `codex exec` and `pi -p` per each tool's docs; confirm flags on your version. | `--help` of each CLI |

Also: the kit (`bin/factory`) was tested locally with a new and an existing project, but not against real Gentle AI or a real agent. Your first real feature is the missing test.

## Added in 0.3.0

- Whether `claude -p --output-format json` prints a single JSON object with `total_cost_usd`, `usage` and `result`
  in your installed version. The `claude-json` runners depend on it.
- Whether Pi or Codex print cost or token usage in headless mode. If not, a wrapper script can print
  `FACTORY_USAGE: cost=... tokens=...`.
- How much quota scorers use on a subscription. Start with `sampling_rate` at 100, check `factory stats`, lower it if needed.
- Whether the red check is fast enough with your test runner. Set `test_red_cmd` to run only `{files}`.

## Added in 0.10.0

- Whether `pi -p ... --tools read,grep,find,ls` keeps Pi read-only in print mode on your version, as its docs say.
  The `pi-review` runner depends on it; the bench undoes reviewer changes anyway, normal reviews do not.
- The exact model names NaN exposes for GLM 5.3 Flash and DeepSeek V4 Flash (NaN's docs or Pi's model selector).
- How long a real benchmark trial takes and costs per configuration. Start with `--dry-run` and one trial per cell.

## Added in 0.11.0

- Whether your `claude` version accepts the full model IDs in `models.conf` (`claude-opus-5-5`, `claude-sonnet-5-5`,
  `claude-haiku-5-5`) with `--model`. If not, use the aliases (`opus`, `sonnet`, `haiku`) in `~/.factory/models.conf`.
- The Windows path (Git Bash for the runners, UTF-8 mode, `taskkill` on timeouts) is tested by simulating Windows
  on Linux, not on a Windows machine. The next real run on Windows confirms it: `factory runners` must print Git
  Bash's bash, and `factory check` must not fail on the shell.
- The phrases that mark a runner as unavailable (quota, rate limit, login) are matched on the CLI's output. If a CLI
  words its quota message differently, the stage ends as before (needs-human or failed): add the phrase to
  `UNAVAILABLE_RE` in `lib/factorylib/common.py`.
