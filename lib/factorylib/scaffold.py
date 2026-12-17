"""Install and maintain the factory files inside a project."""
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

from .common import (
    CONF, KIT, TEMPLATE, TEXT, VERSION, WINDOWS, FactoryError, cv, git, has, is_on, main_root, posix_shell, read_conf,
    read_flat, run, say, shell_name,
)

CORE = ("<!-- factory:core:start -->", "<!-- factory:core:end -->")
CMDS = ("<!-- factory:commands:start -->", "<!-- factory:commands:end -->")
NOTES_HEADING = "## Project notes"

COMMAND_KEYS = [
    ("dev", "Start dev build"),
    ("build", "Build"),
    ("typecheck", "Typecheck"),
    ("lint", "Lint"),
    ("test", "Tests"),
    ("e2e", "End-to-end / UI verification"),
    ("arch_check", "Architecture / import boundaries"),
    ("seed", "Seed test data"),
]
REQUIRED = ["name", "test"]
RECOMMENDED = ["lint", "typecheck", "e2e", "arch_check", "seed", "reference_example"]

# Overwritten on init and sync: the kit owns them.
MANAGED_FILES = [".factory/gates.py", ".githooks/pre-push", ".githooks/commit-msg"]
# Created only when missing: the project owns them afterwards.
COPY_IF_MISSING = [
    ".factory/.gitignore",
    "docs/feature-map.md",
    "odd/tasks/.gitkeep",
    ".github/workflows/factory-gates.yml",
    ".github/pull_request_template.md",
    ".claude/settings.json",
]


def render_commands(conf):
    def code(key, empty="(not set)"):
        value = conf.get(key, "").strip()
        return f"`{value}`" if value else empty

    lines = [
        "## Project commands",
        "",
        "Generated from `factory.project.conf` by `factory render`. Do not edit here.",
        "If a value is `(not set)`, do not invent one: say so and ask the human, or fix the config.",
        "",
        "| Purpose | Command |",
        "|---|---|",
    ]
    for key, label in COMMAND_KEYS:
        lines.append(f"| {label} | {code(key)} |")
    lines += [
        "",
        f"- Project: {conf.get('name') or '(not set)'}",
        f"- Main branch: {code('main_branch', '`main`')}",
        f"- Integration branch: {code('integration_branch', '(none, branch from the main branch)')}",
        f"- Feature Map: {code('feature_map', '`docs/feature-map.md`')}",
        f"- Features directory: {code('features_dir')}",
        f"- Reference example for new code: {code('reference_example')}",
        "",
        "### Never do",
        "",
    ]
    never = [x.strip() for x in conf.get("never_do", "").split(";") if x.strip()]
    lines += [f"- {item}" for item in never] or ["- (not set)"]
    return "\n".join(lines)


def replace_block(text, markers, inner):
    start, end = markers
    i, j = text.find(start), text.find(end)
    if i == -1 or j == -1 or j < i:
        return None
    return text[: i + len(start)] + "\n" + inner.strip("\n") + "\n" + text[j:]


def _chmod_exec(path):
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _copy_managed(project, created, updated):
    for rel in MANAGED_FILES:
        src, dst = TEMPLATE / rel, project / rel
        new = src.read_text()
        if dst.exists():
            if dst.read_text() == new:
                continue
            updated.append(rel)
        else:
            created.append(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(new)
        if rel.startswith(".githooks/") or rel.endswith(".py"):
            _chmod_exec(dst)


def _copy_if_missing(project, created, kept):
    for rel in COPY_IF_MISSING:
        src, dst = TEMPLATE / rel, project / rel
        if dst.exists():
            kept.append(rel)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        created.append(rel)


def build_agents(project, conf, notes):
    path = project / "AGENTS.md"
    skeleton = (TEMPLATE / "AGENTS.md").read_text()
    if not path.exists():
        text = skeleton
    else:
        old = path.read_text()
        if CORE[0] in old:
            text = old
        else:
            head, _, _ = skeleton.partition(NOTES_HEADING)
            text = (
                head
                + NOTES_HEADING
                + "\n\nPre-existing content of this file. Review it, prune it and keep only what is still true:\n\n"
                + old.rstrip()
                + "\n"
            )
            notes.append("AGENTS.md already existed: factory blocks were added on top and your old content moved under 'Project notes'. Review with git diff.")
    text = replace_block(text, CORE, (TEMPLATE / "core.md").read_text())
    text = replace_block(text, CMDS, render_commands(conf))
    path.write_text(text)


def install_hooks(project, notes=None):
    """Point git at .githooks unless the project already uses another hooks path."""
    if not (project / ".git").exists():
        return "not a git repository"
    current = git("config", "--local", "--get", "core.hooksPath", cwd=project).stdout.strip()
    if current in ("", ".githooks"):
        git("config", "--local", "core.hooksPath", ".githooks", cwd=project, check=True)
        return "installed"
    message = f"core.hooksPath is already '{current}' (husky or similar). Factory hooks were not activated; call .githooks/pre-push and commit-msg from your hook manager."
    if notes is not None:
        notes.append(message)
    return message


def cmd_init(args):
    project = Path(args.path).expanduser().resolve()
    created, kept, updated, notes = [], [], [], []
    project.mkdir(parents=True, exist_ok=True)

    if not (project / ".git").exists():
        if args.git_init:
            subprocess.run(["git", "init", "-b", "main"], cwd=project, check=True, capture_output=True)
            created.append(".git (git init -b main)")
        else:
            notes.append("This folder is not a git repository. Worktrees, commits and the branch flow need git. Re-run with --git-init or run git init.")

    conf_path = project / CONF
    if not conf_path.exists():
        text = (TEMPLATE / CONF).read_text()
        text = re.sub(r"^name\s*=.*$", f"name = {project.name}", text, count=1, flags=re.M)
        conf_path.write_text(text)
        created.append(CONF)
    else:
        kept.append(CONF)
    conf = read_conf(project)

    build_agents(project, conf, notes)
    created.append("AGENTS.md (factory blocks)")

    claude = project / "CLAUDE.md"
    if not claude.exists():
        claude.write_text("@AGENTS.md\n")
        created.append("CLAUDE.md")
    elif "@AGENTS.md" not in claude.read_text():
        with claude.open("a") as handle:
            handle.write("\n@AGENTS.md\n")
        notes.append("CLAUDE.md already existed: appended an @AGENTS.md import. Remove duplicated rules so AGENTS.md is the single source of truth.")

    _copy_managed(project, created, updated)
    _copy_if_missing(project, created, kept)

    marker = project / ".factory" / "version"
    marker.write_text(VERSION + "\n")

    hooks = install_hooks(project, notes)
    if hooks == "installed":
        created.append("git hooks active (core.hooksPath = .githooks)")

    print(f"factory {VERSION}: initialized {project}")
    for item in created:
        print(f"  created  {item}")
    for item in updated:
        print(f"  updated  {item}")
    for item in kept:
        print(f"  kept     {item} (already existed, not touched)")
    for note in notes:
        print(f"  NOTE     {note}")
    print("\nNext steps:")
    print(f"  1. Fill in {CONF}, or run: factory onboard {args.path} and paste the prompt into your agent")
    print(f"  2. factory check {args.path} --run     (every command must work by hand)")
    print(f"  3. factory render {args.path}          (after editing {CONF})")
    print("  4. Commit on a branch, e.g. chore/factory-setup. Create the integration branch (dev) and push both.")
    print("  5. Automation needs: git remote + gh auth login. See docs/06-automation.md")


def cmd_render(args):
    project = Path(args.path).expanduser().resolve()
    path = project / "AGENTS.md"
    if not path.exists():
        raise FactoryError("No AGENTS.md here. Run: factory init")
    text = replace_block(path.read_text(), CMDS, render_commands(read_conf(project)))
    if text is None:
        raise FactoryError("AGENTS.md has no factory:commands markers. Run: factory init")
    path.write_text(text)
    print("Commands block re-rendered.")


def sync_project(project):
    path = project / "AGENTS.md"
    if not path.exists():
        raise FactoryError("No AGENTS.md here. Run: factory init")
    text = replace_block(path.read_text(), CORE, (TEMPLATE / "core.md").read_text())
    if text is None:
        raise FactoryError("AGENTS.md has no factory:core markers. Run: factory init")
    text = replace_block(text, CMDS, render_commands(read_conf(project)))
    path.write_text(text)
    created, updated = [], []
    _copy_managed(project, created, updated)
    marker = project / ".factory" / "version"
    old = marker.read_text().strip() if marker.exists() else "unknown"
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(VERSION + "\n")
    return old, created, updated


def cmd_sync(args):
    project = Path(args.path).expanduser().resolve()
    old, created, updated = sync_project(project)
    print(f"Synced core rules and managed files: {old} -> {VERSION}.")
    for item in created:
        print(f"  created  {item}")
    for item in updated:
        print(f"  updated  {item}")
    print("Review with git diff and commit.")


def cmd_sync_all(args):
    root = Path(args.root).expanduser().resolve()
    skip = {"node_modules", ".git", ".venv", "dist", "build"}
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [d for d in dirnames if d not in skip and not d.endswith(".worktrees")]
        if (Path(dirpath) / ".factory" / "version").exists():
            found.append(Path(dirpath))
            dirnames[:] = []
        elif depth >= args.depth:
            dirnames[:] = []
    if not found:
        print(f"No factory projects found under {root}")
        return
    for project in sorted(found):
        label = str(project)
        marker = (project / ".factory" / "version").read_text().strip()
        if marker == VERSION:
            print(f"  current  {label}")
            continue
        if args.commit:
            if git("status", "--porcelain", cwd=project).stdout.strip():
                print(f"  skipped  {label} (uncommitted changes)")
                continue
            branch = f"chore/factory-sync-{VERSION}"
            if git("checkout", "-b", branch, cwd=project).returncode != 0:
                print(f"  skipped  {label} (could not create {branch})")
                continue
        try:
            old, _, _ = sync_project(project)
        except FactoryError as error:
            print(f"  skipped  {label} ({error})")
            continue
        if args.commit:
            git("add", "AGENTS.md", ".factory", ".githooks", cwd=project)
            result = git("commit", "-m", f"chore: sync factory kit {VERSION}", cwd=project)
            state = "committed" if result.returncode == 0 else "synced, commit failed: " + result.stderr.strip()
            print(f"  {state}  {label} ({old} -> {VERSION}) on {branch}")
        else:
            print(f"  synced   {label} ({old} -> {VERSION})")


def cmd_hooks(args):
    project = Path(args.path).expanduser().resolve()
    created, updated = [], []
    _copy_managed(project, created, updated)
    print("Hooks: " + install_hooks(project))


def cmd_check(args):
    project = Path(args.path).expanduser().resolve()
    problems, warnings = 0, 0

    def ok(msg):
        print(f"  ok    {msg}")

    def warn(msg):
        nonlocal warnings
        warnings += 1
        print(f"  warn  {msg}")

    def fail(msg):
        nonlocal problems
        problems += 1
        print(f"  FAIL  {msg}")

    print(f"factory check: {project}")
    if (project / ".git").exists():
        ok("git repository")
    else:
        fail("not a git repository")

    agents = project / "AGENTS.md"
    if agents.exists() and CORE[0] in agents.read_text() and CMDS[0] in agents.read_text():
        ok("AGENTS.md has factory blocks")
    else:
        fail("AGENTS.md missing or without factory blocks (run factory init)")

    claude = project / "CLAUDE.md"
    if claude.exists() and "@AGENTS.md" in claude.read_text():
        ok("CLAUDE.md imports AGENTS.md")
    else:
        warn("CLAUDE.md does not import AGENTS.md")

    marker = project / ".factory" / "version"
    if marker.exists():
        installed = marker.read_text().strip()
        if installed == VERSION:
            ok(f"kit version {VERSION}")
        else:
            warn(f"project on kit {installed}, kit is {VERSION}: run factory sync")
    else:
        warn("no .factory/version marker")

    conf = read_conf(project)
    if not conf:
        fail(f"{CONF} missing or empty")
    for key in REQUIRED:
        if conf.get(key):
            ok(f"{key} set")
        else:
            fail(f"{key} not set in {CONF}")
    for key in RECOMMENDED:
        if not conf.get(key):
            warn(f"{key} not set (recommended)")

    fm = project / conf.get("feature_map", "docs/feature-map.md")
    if fm.exists() and fm.read_text().count("\n## ") > 1:
        ok("feature map has entries")
    else:
        warn("feature map is empty (agents cannot map vague reports to code)")

    if has("gentle-ai"):
        ok("gentle-ai found on PATH")
        if args.doctor:
            res = subprocess.run(["gentle-ai", "doctor"], cwd=project, capture_output=True, **TEXT)
            print(res.stdout.strip() or res.stderr.strip())
    else:
        warn("gentle-ai not on PATH (see docs/00-machine-setup.md)")

    print("  -- automation")
    hooks = git("config", "--local", "--get", "core.hooksPath", cwd=project).stdout.strip()
    if hooks == ".githooks":
        ok("git hooks active")
    else:
        warn("factory git hooks are not active (run: factory hooks)")
    if (project / ".github" / "workflows" / "factory-gates.yml").exists():
        ok("CI workflow factory-gates.yml present")
    else:
        warn("no .github/workflows/factory-gates.yml")
    remote = cv(conf, "remote")
    if git("remote", "get-url", remote, cwd=project).returncode == 0:
        ok(f"git remote '{remote}' configured")
    else:
        warn(f"no git remote '{remote}': ship, queue and autopilot cannot push")
    if has("gh"):
        auth = subprocess.run(["gh", "auth", "status"], capture_output=True, **TEXT)
        if auth.returncode == 0:
            ok("gh installed and authenticated")
        else:
            warn("gh installed but not authenticated (gh auth login)")
    else:
        warn("gh not installed: ship cannot open PRs or merge")
    integ = cv(conf, "integration_branch")
    if integ:
        if git("rev-parse", "--verify", "--quiet", f"refs/heads/{integ}", cwd=project).returncode == 0:
            ok(f"integration branch '{integ}' exists")
        else:
            warn(f"integration branch '{integ}' does not exist yet (git branch {integ})")
    else:
        warn("integration_branch not set: automerge is disabled and PRs would target the main branch")
    runners = load_runners(project)
    keys = ["runner_implement", "runner_review"]
    if is_on(conf, "scoring"):
        keys.append("runner_score")
        from .measure import find_scorer, parse_scorer
        for name in [n.strip() for n in cv(conf, "scorers").split(",") if n.strip()]:
            try:
                scorer = parse_scorer(find_scorer(project, name))
                ok(f"scorer {name} ({len(scorer['labels'])} labels, sampling {scorer['sampling_rate']:g}%)")
            except FactoryError as error:
                fail(str(error))
    from .measure import prose_report
    _, prose_total = prose_report(project)
    budget = int(cv(conf, "prose_budget") or 0)
    if budget and prose_total > budget:
        warn(f"instructions cost about {prose_total} tokens per conversation (budget {budget}). See: factory prose")
    else:
        ok(f"instructions cost about {prose_total} tokens per conversation (budget {budget})")
    if is_on(conf, "verify_agent") and not cv(conf, "verify_start"):
        warn("verify_agent = on but verify_start is empty: the verifier has to guess how to run the app")
    if is_on(conf, "test_red") and not (cv(conf, "test_red_cmd") or conf.get("test")):
        warn("test_red = on but there is no test or test_red_cmd command")
    if WINDOWS and not posix_shell():
        fail("no bash found (install Git for Windows or set FACTORY_SHELL): runners.conf and the gates are POSIX "
             "shell, and cmd.exe would pass $(cat file) to the agents as literal text")
    elif WINDOWS:
        ok(f"commands run through {posix_shell()}")
    for role in default_model_roles(project, conf):
        warn(f"{role} runs claude on the CLI's default model (Opus): set model_{role} or a {role}.claude line in "
             "models.conf. See: factory runners")
    if cv(conf, "plan") != "off":
        keys.append("runner_plan")
    for key in keys:
        name = cv(conf, key)
        template = runners.get(name)
        if not template:
            fail(f"{key} = {name}: no such runner (see factory runners)")
            continue
        binary = template.split()[0]
        if has(binary):
            ok(f"{key} = {name} ({binary} found)")
        else:
            warn(f"{key} = {name}: '{binary}' not on PATH")

    if args.run:
        print("  -- running gates")
        for key in ("typecheck", "lint", "test", "arch_check"):
            cmd = conf.get(key)
            if not cmd:
                continue
            try:
                res = run(cmd, cwd=project, timeout=args.timeout)
            except subprocess.TimeoutExpired:
                fail(f"{key}: timed out after {args.timeout}s ({cmd})")
                continue
            if res.returncode == 0:
                ok(f"{key} passes ({cmd})")
            else:
                last = "\n".join((res.stdout + res.stderr).strip().splitlines()[-5:])
                fail(f"{key} exit {res.returncode} ({cmd})\n{last}")

    print(f"\n{problems} failure(s), {warnings} warning(s)")
    raise SystemExit(1 if problems else 0)


def load_runners(project):
    runners = {}
    for path in (KIT / "runners.conf", Path.home() / ".factory" / "runners.conf", Path(project) / ".factory" / "runners.conf"):
        runners.update(read_flat(path))
    return runners


def role_table(root, conf):
    """Which runner and model each role will use, and where the model comes from."""
    from .work import ROLES, resolve
    lines = ["Who does each role (source: project = factory.project.conf, kit = models.conf,",
             "as <role> = same runner as that role, tool default = the CLI's own default):", "",
             f"  {'role':<13} {'runner':<16} {'model':<24} source"]
    for role in ROLES:
        runner, model, source = resolve(root, conf, role)
        lines.append(f"  {role:<13} {runner or '-':<16} {model or '-':<24} {source}")
    return "\n".join(lines)


def default_model_roles(root, conf):
    """Roles that would call the Claude CLI without a model: it would pick its own default (Opus)."""
    from .work import ROLES, resolve, runner_tool
    roles = [r for r in ROLES if r not in ("orchestrate", "fix", "acceptance", "verify", "review_high")]
    if is_on(conf, "verify_agent"):
        roles.append("verify")
    if cv(conf, "acceptance") != "off":
        roles.append("acceptance")
    found = []
    for role in roles:
        runner, model, _ = resolve(root, conf, role)
        if not model and runner_tool(root, runner) == "claude":
            found.append(role)
    return found


def cmd_runners(args):
    root = main_root(args.project)
    conf = read_conf(root)
    runners = load_runners(root)
    print(f"Commands run through: {shell_name()}")
    print(f"Runners available for {root.name}:\n")
    for name, template in runners.items():
        binary = template.split()[0]
        status = "found" if has(binary) else "NOT on PATH"
        print(f"[{name}]  {binary}: {status}")
        print(f"    {template}")
    print()
    print(role_table(root, conf))
    print("\nThe flags above are best guesses. Compare each with `<tool> --help` and edit runners in")
    print("~/.factory/runners.conf or <project>/.factory/runners.conf.")


def cmd_onboard(args):
    project = Path(args.path).expanduser().resolve()
    print((KIT / "prompts" / "onboarding.md").read_text().replace("{{PROJECT}}", str(project)))


def cmd_protect(args):
    root = main_root(args.project)
    conf = read_conf(root)
    main = cv(conf, "main_branch")
    integ = cv(conf, "integration_branch")
    if not has("gh"):
        raise FactoryError("gh is required for branch protection")
    repo = run(["gh", "repo", "view", "--json", "nameWithOwner"], cwd=root)
    if repo.returncode != 0:
        raise FactoryError("gh could not read the repository: " + repo.stderr.strip())
    name = json.loads(repo.stdout)["nameWithOwner"]
    plans = {
        main: {
            "required_status_checks": None,
            "enforce_admins": False,
            "required_pull_request_reviews": {"required_approving_review_count": 0},
            "restrictions": None,
            "allow_force_pushes": False,
            "allow_deletions": False,
        }
    }
    if integ:
        plans[integ] = {
            "required_status_checks": {"strict": False, "contexts": ["gates"]},
            "enforce_admins": False,
            "required_pull_request_reviews": None,
            "restrictions": None,
            "allow_force_pushes": False,
            "allow_deletions": False,
        }
    for branch, payload in plans.items():
        endpoint = f"repos/{name}/branches/{branch}/protection"
        if not args.apply:
            print(f"[dry run] gh api -X PUT {endpoint} --input -")
            print(json.dumps(payload, indent=2))
            continue
        result = run(["gh", "api", "-X", "PUT", endpoint, "--input", "-"], cwd=root, input_text=json.dumps(payload))
        status = "applied" if result.returncode == 0 else "FAILED: " + (result.stderr.strip() or result.stdout.strip())
        print(f"{branch}: {status}")
    if not args.apply:
        print("\nDry run only. Re-run with --apply to change the remote settings.")
        print("Notes: classic branch protection on private repos needs a paid GitHub plan. This command is untested against GitHub.")
