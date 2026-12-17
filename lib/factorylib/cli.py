"""Command line entry point for the factory kit."""
import argparse
import sys

from . import acceptance, backlog, bench, copilot, lessons, measure, queue, scaffold, work
from .common import VERSION, FactoryError, print_error

EPILOG = """\
Set up a project:   init, onboard, render, check, hooks, sync, sync-all, protect
Automated work:     feature, run, gates, review, ship, go, approve, acceptance, lessons
Queue and autopilot: queue add|list|pull|run|clear, autopilot, status, board
Measure and improve: stats, score, trust, prose, improve, import copilot,
                     bench candidates|new|add|run|report
Housekeeping:       runners, abort, prune
Merging the integration branch into the main branch is never automated.
"""


def add_task_args(p):
    p.add_argument("--prompt", help="task text")
    p.add_argument("--prompt-file", help="file with the task text")


def add_run_args(p):
    add_task_args(p)
    p.add_argument("--runner", help="runner name from runners.conf")
    p.add_argument("--model", help="model for the implementer")
    p.add_argument("--attempts", type=int, help="max implement attempts (default max_attempts)")
    p.add_argument("--timeout", type=int, help="seconds per runner call")
    p.add_argument("--quiet", action="store_true")


def build_parser():
    parser = argparse.ArgumentParser(prog="factory", description="Software Factory kit", epilog=EPILOG,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def project(p):
        p.add_argument("--project", default=".", help="project path (default: current directory)")

    p = sub.add_parser("init", help="add the factory to a project")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--git-init", action="store_true")
    p.set_defaults(fn=scaffold.cmd_init)

    for name, fn, helptext in (
        ("render", scaffold.cmd_render, "re-render the commands block of AGENTS.md"),
        ("sync", scaffold.cmd_sync, "pull the latest core rules and managed files"),
        ("onboard", scaffold.cmd_onboard, "print the onboarding prompt"),
        ("hooks", scaffold.cmd_hooks, "install the git hooks"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("path", nargs="?", default=".")
        p.set_defaults(fn=fn)

    p = sub.add_parser("sync-all", help="sync every factory project under a folder")
    p.add_argument("root")
    p.add_argument("--commit", action="store_true", help="commit each sync on chore/factory-sync-<version>")
    p.add_argument("--depth", type=int, default=3)
    p.set_defaults(fn=scaffold.cmd_sync_all)

    p = sub.add_parser("check", help="health check")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--run", action="store_true", help="execute typecheck, lint, test and arch_check")
    p.add_argument("--doctor", action="store_true", help="also run gentle-ai doctor")
    p.add_argument("--timeout", type=int, default=600)
    p.set_defaults(fn=scaffold.cmd_check)

    p = sub.add_parser("runners", help="show runner commands and whether the tools are installed")
    project(p)
    p.set_defaults(fn=scaffold.cmd_runners)

    p = sub.add_parser("protect", help="set branch protection on the remote (dry run unless --apply)")
    project(p)
    p.add_argument("--apply", action="store_true")
    p.set_defaults(fn=scaffold.cmd_protect)

    p = sub.add_parser("acceptance", help="sealed acceptance suites: list, show NAME, regen NAME, drop NAME")
    p.add_argument("action", choices=["list", "show", "regen", "drop"])
    p.add_argument("name", nargs="?")
    project(p)
    p.set_defaults(fn=acceptance.cmd_acceptance)

    p = sub.add_parser("bench", help="benchmarks: replay past deliveries under several model configurations")
    p.add_argument("action", choices=["candidates", "new", "add", "run", "report"])
    p.add_argument("suite", nargs="?", help="suite name (all actions but candidates)")
    p.add_argument("features", nargs="*", help="delivered features to add as tasks (add)")
    p.add_argument("--config", help="run only these configurations (comma list)")
    p.add_argument("--trials", type=int, help="trials per task and configuration (default: the suite's)")
    p.add_argument("--dry-run", action="store_true", help="print the trial matrix and an estimate, run nothing")
    p.add_argument("--score", action="store_true", help="also run the scorers on every trial")
    p.add_argument("--run", dest="run_id", help="report: which run (default: the latest)")
    p.add_argument("--quiet", action="store_true")
    project(p)
    p.set_defaults(fn=bench.cmd_bench)

    p = sub.add_parser("lessons", help="lessons implementers recorded after rejections (shown to later implement calls)")
    p.add_argument("--clear", action="store_true", help="forget every lesson")
    project(p)
    p.set_defaults(fn=lessons.cmd_lessons)

    p = sub.add_parser("gates", help="run the configured gates in a folder")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(fn=work.cmd_gates)

    p = sub.add_parser("feature", help="create a branch and worktree for a feature")
    p.add_argument("name")
    p.add_argument("--base")
    p.add_argument("--no-setup", action="store_true")
    project(p)
    p.set_defaults(fn=work.cmd_feature)

    p = sub.add_parser("run", help="implement a feature headless: runner, gates, fix loop")
    p.add_argument("name")
    add_run_args(p)
    project(p)
    p.set_defaults(fn=work.cmd_run)

    p = sub.add_parser("review", help="review a feature branch with the reviewer runner")
    p.add_argument("name")
    p.add_argument("--high", action="store_true", help="use the high-risk reviewer model")
    p.add_argument("--runner")
    p.add_argument("--model")
    project(p)
    p.set_defaults(fn=work.cmd_review)

    p = sub.add_parser("ship", help="gates, review, push, PR and (if allowed) merge into the integration branch")
    p.add_argument("name")
    p.add_argument("--no-merge", action="store_true")
    p.add_argument("--no-resolve", action="store_true", help="stop at a conflict instead of letting the fix runner resolve it")
    project(p)
    p.set_defaults(fn=work.cmd_ship)

    p = sub.add_parser("go", help="run + ship, with review cycles")
    p.add_argument("name")
    add_run_args(p)
    p.add_argument("--base")
    p.add_argument("--no-merge", action="store_true")
    project(p)
    p.set_defaults(fn=work.cmd_go)

    p = sub.add_parser("approve", help="approve a feature's plan (after plan-review) and optionally deliver it")
    p.add_argument("name")
    p.add_argument("--run", action="store_true", help="deliver right after approving (like factory go)")
    p.add_argument("--no-merge", action="store_true")
    p.add_argument("--quiet", action="store_true")
    project(p)
    p.set_defaults(fn=work.cmd_approve)

    p = sub.add_parser("brief", help="turn a brief into odd/backlog.md: epics, user stories, acceptance criteria, dependencies")
    p.add_argument("path")
    p.add_argument("--force", action="store_true", help="replace an existing backlog")
    p.add_argument("--runner")
    p.add_argument("--model")
    p.add_argument("--quiet", action="store_true")
    project(p)
    p.set_defaults(fn=backlog.cmd_brief)

    p = sub.add_parser("backlog", help="show (default) or approve odd/backlog.md: approve queues every story with its dependencies")
    p.add_argument("action", nargs="?", default="show", choices=["show", "approve"])
    p.add_argument("--github", action="store_true", help="also create one GitHub issue per epic and story, kept in sync with the board")
    p.add_argument("--allow-questions", action="store_true", help="approve even if the backlog has open questions")
    project(p)
    p.set_defaults(fn=backlog.cmd_backlog)

    p = sub.add_parser("board", help="kanban (To do, Blocked, In progress, In review, Needs you, Done) plus agents' shared notes")
    project(p)
    p.set_defaults(fn=backlog.cmd_board)

    p = sub.add_parser("status", help="features and queue")
    project(p)
    p.set_defaults(fn=work.cmd_status)

    p = sub.add_parser("abort", help="remove a feature worktree and branch")
    p.add_argument("name")
    p.add_argument("--remote", action="store_true", help="also delete the remote branch")
    project(p)
    p.set_defaults(fn=work.cmd_abort)

    p = sub.add_parser("prune", help="remove worktrees of merged or abandoned features")
    project(p)
    p.set_defaults(fn=work.cmd_prune)

    p = sub.add_parser("queue", help="task queue")
    p.add_argument("action", choices=["add", "list", "pull", "run", "clear"])
    p.add_argument("title", nargs="?")
    add_task_args(p)
    p.add_argument("--after", help="add: comma list of features that must be merged first")
    p.add_argument("--runner")
    p.add_argument("--model")
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--limit", type=int)
    p.add_argument("--label", default="factory", help="issue label for 'pull'")
    project(p)
    p.set_defaults(fn=queue.cmd_queue)

    p = sub.add_parser("autopilot", help="loop: pull issues, run the queue, repeat (bounded)")
    p.add_argument("--max-features", type=int, default=3)
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--pull-issues", action="store_true")
    p.add_argument("--label", default="factory")
    p.add_argument("--once", action="store_true")
    project(p)
    p.set_defaults(fn=queue.cmd_autopilot)

    p = sub.add_parser("stats", help="runner, model, delivery and scorer statistics")
    p.add_argument("--all", action="store_true", help="every project, from the central telemetry")
    p.add_argument("--days", type=int, help="only the last N days")
    project(p)
    p.set_defaults(fn=measure.cmd_stats)

    p = sub.add_parser("score", help="run the scorers on a feature now (ignores sampling and scoring = off)")
    p.add_argument("name")
    p.add_argument("--scorers", help="comma list, default: the scorers key")
    project(p)
    p.set_defaults(fn=measure.cmd_score)

    p = sub.add_parser("improve", help="self-improvement: failing scores become a PR on the kit, or on a project with --project (never merges)")
    p.add_argument("--project", nargs="?", const=".", default=None,
                   help="improve this project's setup instead of the kit: a PR into its integration branch")
    p.add_argument("--min-failures", type=int, default=10)
    p.add_argument("--days", type=int, default=14, help="only failures from the last N days")
    p.add_argument("--runner", default=None, help="kit mode default: claude. Project mode default: runner_implement")
    p.add_argument("--model")
    p.add_argument("--kit", help="path to the factory kit clone (default: this kit)")
    p.add_argument("--base", default="main", help="kit branch the PR targets")
    p.add_argument("--remote", default="origin")
    p.add_argument("--gate", default="python3 tests/smoke_test.py", help="kit check that must pass before the PR")
    p.add_argument("--timeout", type=int, default=3600)
    p.add_argument("--dry-run", action="store_true", help="only write the prompt with the evidence")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(fn=measure.cmd_improve)

    p = sub.add_parser("import", help="import agent usage into ~/.factory/telemetry from local files: claude, codex, opencode, pi, grok, copilot, or all")
    p.add_argument("source", choices=["all", "claude", "codex", "opencode", "pi", "grok", "copilot"])
    p.add_argument("--days", type=int, help="only session files changed in the last N days (agents)")
    p.add_argument("--inspect", action="store_true", help="show what would be read: files, sessions, models, shapes (never content)")
    p.add_argument("--init-prices", action="store_true",
                   help="create or extend the price file: ~/.factory/prices.conf (agents) or ~/.factory/copilot/prices.conf (copilot)")
    p.add_argument("--file", help="copilot: JSON-lines file written by Copilot's OpenTelemetry file exporter")
    p.add_argument("--print-settings", action="store_true", help="copilot: print the VS Code settings and CLI variable that write that file")
    p.add_argument("--truncate", action="store_true", help="copilot: empty the file after a successful import")
    p.set_defaults(fn=cmd_import)

    p = sub.add_parser("trust", help="has the factory earned automerge in this project? (trust gate)")
    project(p)
    p.set_defaults(fn=measure.cmd_trust)

    p = sub.add_parser("prose", help="approximate tokens of AGENTS.md, CLAUDE.md and skill descriptions every conversation pays for")
    project(p)
    p.set_defaults(fn=measure.cmd_prose)

    p = sub.add_parser("version")
    p.set_defaults(fn=lambda a: print(VERSION))
    return parser


def cmd_import(args):
    from . import agents
    if args.source == "copilot":
        return copilot.cmd_import_copilot(args)
    agents.cmd_import_agents(args)
    if args.source == "all" and not (args.inspect or args.init_prices) and copilot.default_file().exists():
        copilot.cmd_import_copilot(args)


def main():
    args = build_parser().parse_args()
    try:
        args.fn(args)
    except FactoryError as error:
        print_error(str(error))
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
