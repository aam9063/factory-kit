"""Automated work: worktrees, headless runs, gates, review, ship (push, PR, merge into the integration branch)."""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from contextlib import nullcontext
from fnmatch import fnmatch
from pathlib import Path

from . import acceptance, board, lessons
from .common import (
    FactoryError, all_states, cv, fdir, git, has, is_on, load_state, log_run, main_root, now, parse_usage, read_conf,
    TEXT, WINDOWS, read_flat, unavailable, read_jsonl, run, run_dir, runs_log, save_state, shell_command, say, slugify, stamp, tail, telemetry_dir, wait_seconds,
)
from .scaffold import KIT, load_runners

MAX_DIFF = 200_000
BASE_ALLOWED = [
    "Edit", "Write", "MultiEdit",
    "Bash(git add:*)", "Bash(git commit:*)", "Bash(git status:*)", "Bash(git diff:*)",
    "Bash(git log:*)", "Bash(git show:*)", "Bash(git restore:*)", "Bash(git blame:*)",
    "Bash(ls:*)", "Bash(mkdir:*)", "Bash(mv:*)",
]
BASE_DISALLOWED = [
    "Bash(git push:*)", "Bash(git merge:*)", "Bash(git rebase:*)", "Bash(git reset --hard:*)",
    "Bash(git commit --no-verify:*)", "Bash(git commit -n:*)", "Bash(gh:*)",
]
COMMAND_GATE_KEYS = ["build", "typecheck", "lint", "test", "e2e", "arch_check", "seed"]


# ---------------------------------------------------------------- git helpers

def rev_exists(ref, cwd):
    return git("rev-parse", "--verify", "--quiet", ref, cwd=cwd).returncode == 0


def is_ancestor(older, newer, cwd):
    return git("merge-base", "--is-ancestor", older, newer, cwd=cwd).returncode == 0


def commits_ahead(cwd, ref):
    result = git("rev-list", "--count", f"{ref}..HEAD", cwd=cwd)
    return int(result.stdout.strip() or 0)


def is_dirty(cwd):
    return bool(git("status", "--porcelain", cwd=cwd).stdout.strip())


def dirty_files(cwd):
    """Paths with uncommitted changes, tracked or untracked (ignored files excluded)."""
    rows = git("status", "--porcelain", "--untracked-files=all", cwd=cwd).stdout.splitlines()
    return [r[3:].split(" -> ")[-1].strip('"') for r in rows if len(r) > 3]


def run_setup(conf, worktree, name, quiet=False):
    """Run the setup command in a fresh worktree. Returns (result or None, note).

    A setup must not change tracked files: npm install, for example, can rewrite package-lock.json, and the agents
    would then start on a dirty tree. Tracked files it changed are restored, with a warning (npm ci avoids it)."""
    setup_cmd = cv(conf, "setup")
    if not setup_cmd:
        return None, ""
    res = run(setup_cmd, cwd=worktree)
    if res.returncode != 0:
        return res, ""
    changed = git("diff", "--name-only", cwd=worktree).stdout.split()
    untracked = [f for f in dirty_files(worktree) if f not in changed]
    note = ""
    if changed:
        git("checkout", "--", *changed, cwd=worktree)
        note = (f"setup ({setup_cmd}) changed tracked files ({', '.join(changed[:5])}); they were restored so the work "
                f"starts on a clean tree. Use a setup that leaves tracked files alone (npm ci instead of npm install).")
    if untracked:
        note += (" " if note else "") + (f"setup created files git does not ignore ({', '.join(untracked[:5])}); add "
                                         f"them to .gitignore, or the agents may commit them.")
    if note:
        say(f"  [{name}] WARNING: {note}", False)
    return res, note


def worktree_problem(state):
    """Why the feature worktree cannot take an implement attempt, or ''. Checked before spending agent time."""
    worktree = Path(state["worktree"])
    if not worktree.exists():
        return f"the worktree folder is gone ({worktree})"
    top = git("rev-parse", "--show-toplevel", cwd=worktree)
    if top.returncode != 0:
        return "the folder is no longer a git worktree: " + (top.stderr.strip() or "git rev-parse failed")
    head = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=worktree).stdout.strip()
    if head != state["branch"]:
        return f"HEAD is on {head or 'a detached commit'}, not on {state['branch']}"
    return ""


def base_ref(root, conf, base):
    """The freshest ref for the base branch: the remote-tracking one when it is ahead of the local one.

    A full commit SHA (a benchmark trial) is its own base."""
    if re.fullmatch(r"[0-9a-f]{40}", base or ""):
        return base
    remote = cv(conf, "remote")
    git("fetch", remote, base, "--quiet", cwd=root)
    local = rev_exists(f"refs/heads/{base}", root)
    remote_ref = f"refs/remotes/{remote}/{base}"
    remote_ok = rev_exists(remote_ref, root)
    if local and remote_ok:
        if is_ancestor(f"refs/heads/{base}", remote_ref, root):
            return f"{remote}/{base}"
        if is_ancestor(remote_ref, f"refs/heads/{base}", root):
            return base
        raise FactoryError(f"local '{base}' and '{remote}/{base}' have diverged. Resolve that first.")
    if remote_ok:
        return f"{remote}/{base}"
    if local:
        return base
    raise FactoryError(f"base branch '{base}' does not exist. Create it first (git branch {base}) and push it.")


def default_base(conf):
    return cv(conf, "integration_branch") or cv(conf, "main_branch")


def worktrees_root(root, conf):
    custom = cv(conf, "worktrees_dir")
    return Path(custom).expanduser() if custom else root.parent / f"{root.name}.worktrees"


def guard_feature_branch(branch, conf):
    protected = {cv(conf, "main_branch"), cv(conf, "integration_branch")} - {""}
    if branch in protected:
        raise FactoryError(f"refusing to operate on protected branch '{branch}'")


# ---------------------------------------------------------------- features

def create_feature(root, conf, name, base=None, setup=True, lock=None, title=None, task=None, issue=None):
    slug = slugify(name)
    state = load_state(root, slug)
    if state and Path(state["worktree"]).exists():
        return state
    base = base or default_base(conf)
    branch = f"feat/{slug}"
    guard_feature_branch(branch, conf)
    worktree = worktrees_root(root, conf) / slug
    with (lock or nullcontext()):
        ref = base_ref(root, conf, base)
        worktree.parent.mkdir(parents=True, exist_ok=True)
        result = git("worktree", "add", "-b", branch, str(worktree), ref, cwd=root)
        if result.returncode != 0:
            if rev_exists(f"refs/heads/{branch}", root):
                result = git("worktree", "add", str(worktree), branch, cwd=root)
            if result.returncode != 0:
                raise FactoryError(f"could not create worktree: {result.stderr.strip()}")
    res, setup_note = run_setup(conf, worktree, slug) if setup else (None, "")
    if res is not None and res.returncode != 0:
        raise FactoryError(f"setup failed in worktree ({cv(conf, 'setup')}):\n{tail(res.stdout + res.stderr, 15)}")
    if setup_note:
        log_run(root, {"kind": "setup", "feature": slug, "note": setup_note[:500]})
    state = {
        "name": slug, "title": title or name, "branch": branch, "base": base, "worktree": str(worktree),
        "status": "created", "created": now(), "task": task or "", "issue": issue, "pr_url": None,
        "base_sha": git("rev-parse", "HEAD", cwd=worktree).stdout.strip() or None,
    }
    save_state(root, slug, state)
    return state


def require_state(root, name):
    state = load_state(root, slugify(name))
    if not state:
        raise FactoryError(f"unknown feature '{name}'. Create it with: factory feature {name}")
    if not Path(state["worktree"]).exists():
        raise FactoryError(f"worktree for '{name}' is gone ({state['worktree']})")
    return state


def cleanup_feature(root, conf, state, delete_remote=False):
    worktree = state["worktree"]
    if Path(worktree).exists():
        git("worktree", "remove", "--force", worktree, cwd=root)
    git("branch", "-D", state["branch"], cwd=root)
    if delete_remote:
        git("push", cv(conf, "remote"), "--delete", state["branch"], cwd=root)
    git("worktree", "prune", cwd=root)


# ---------------------------------------------------------------- budgets

AGENT_KINDS = ("plan", "implement", "review")


def _limit(conf, key):
    try:
        return float(cv(conf, key) or 0)
    except ValueError:
        raise FactoryError(f"{key} must be a number, not '{cv(conf, key)}'")


def feature_spend(root, state):
    """Agent minutes and cost spent on this feature since its delivery started."""
    since = state.get("started_epoch", 0)
    minutes, cost = 0.0, 0.0
    for r in read_jsonl(runs_log(root)):
        if r.get("feature") == state["name"] and r.get("kind") in AGENT_KINDS and r.get("epoch", 0) >= since:
            minutes += r.get("seconds", 0) / 60
            cost += r.get("cost") or 0
    return minutes, cost


def today_spend():
    """Agent minutes and cost across every project today (central telemetry, local time)."""
    midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    minutes, cost = 0.0, 0.0
    for r in read_jsonl(telemetry_dir() / "runs.jsonl"):
        if r.get("epoch", 0) >= midnight and r.get("kind") in AGENT_KINDS + ("score",):
            minutes += r.get("seconds", 0) / 60
            cost += r.get("cost") or 0
    return minutes, cost


def budget_problem(root, conf, state=None):
    """A message when a budget is exhausted, otherwise None. 0 means no limit."""
    daily_minutes, daily_cost = _limit(conf, "daily_minutes"), _limit(conf, "daily_cost")
    if daily_minutes or daily_cost:
        minutes, cost = today_spend()
        if daily_minutes and minutes >= daily_minutes:
            return f"daily budget reached: {minutes:.0f} of {daily_minutes:.0f} agent minutes used today"
        if daily_cost and cost >= daily_cost:
            return f"daily budget reached: ${cost:.2f} of ${daily_cost:.2f} spent today"
    if state is not None:
        max_minutes, max_cost = _limit(conf, "max_feature_minutes"), _limit(conf, "max_feature_cost")
        if max_minutes or max_cost:
            minutes, cost = feature_spend(root, state)
            if max_minutes and minutes >= max_minutes:
                return f"feature budget reached: {minutes:.0f} of {max_minutes:.0f} agent minutes"
            if max_cost and cost >= max_cost:
                return f"feature budget reached: ${cost:.2f} of ${max_cost:.2f}"
    return None


# ---------------------------------------------------------------- headless runs

def allowed_tools(conf):
    tools = list(BASE_ALLOWED)
    for key in COMMAND_GATE_KEYS:
        command = conf.get(key, "").strip()
        if command:
            tools.append(f"Bash({command}:*)")
    tools += [t.strip() for t in conf.get("allowed_extra", "").split(";") if t.strip()]
    return tools


def disallowed_tools(conf, root=None):
    tools = list(BASE_DISALLOWED)
    if root is not None:
        tools += acceptance.deny_rules(root)
    for branch in {cv(conf, "main_branch"), cv(conf, "integration_branch")} - {""}:
        tools += [f"Bash(git checkout {branch}:*)", f"Bash(git switch {branch}:*)"]
    return tools


# role: (runner key, model key, role it falls back to when its own runner key is empty)
ROLES = {
    "plan": ("runner_plan", "model_plan", "implement"),
    "orchestrate": ("runner_orchestrate", "model_orchestrate", "plan"),
    "implement": ("runner_implement", "model_implement", None),
    "fix": ("runner_fix", "model_fix", "implement"),
    "acceptance": ("runner_acceptance", "model_acceptance", "implement"),
    "review": ("runner_review", "model_review", None),
    "review_high": ("runner_review", "model_review_high", "review"),
    "verify": ("runner_verify", "model_verify", None),
    "score": ("runner_score", "model_score", None),
}


def kit_models(root):
    models = {}
    for path in (KIT / "models.conf", Path.home() / ".factory" / "models.conf", Path(root) / ".factory" / "models.conf"):
        models.update(read_flat(path))
    return models


def runner_tool(root, runner):
    """The binary a runner calls (claude, pi, codex...), skipping VAR=value prefixes."""
    template = load_runners(root).get(runner, "")
    for token in template.split():
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            name = Path(token.strip("\"'")).name
            return name[:-4] if name.lower().endswith(".exe") else name
    return ""


def resolve(root, conf, role, runner=None, model=None, base=None):
    """(runner, model, source) for a role.

    The model comes from, in order: what this call was given (a CLI flag or a queue item), model_<role> in
    factory.project.conf ('default' means the tool's own default, on purpose), models.conf for the role and the
    runner's tool, the fallback role's model when both use the same runner, and finally nothing (the tool's
    default). A model is never borrowed from a role that runs another tool, so a Claude planner cannot receive
    the model name of a Pi implementer. base = (runner, model) given to the fallback role (a feature's --runner).
    """
    runner_key, model_key, fallback = ROLES[role]
    parent = None
    if fallback:
        given_runner, given_model = base or (None, None)
        parent = resolve(root, conf, fallback, given_runner, given_model)
    configured = cv(conf, runner_key) or (parent[0] if parent else "")
    chosen = runner or configured
    if model:
        return chosen, ("" if model == "default" else model), "given"
    # model_<role> belongs to the configured runner: a runner given for this call (--runner, a queue item) on another
    # tool must not receive it
    value = conf.get(model_key, "").strip() if chosen == configured else ""
    if value == "default":
        return chosen, "", "tool default"
    if value:
        return chosen, value, "project"
    kit = kit_models(root).get(f"{role}.{runner_tool(root, chosen)}", "")
    if kit:
        return chosen, kit, "kit"
    if parent and parent[0] == chosen and parent[1]:
        return chosen, parent[1], f"as {fallback}"
    return chosen, "", "tool default"


def build_command(root, conf, runner, model, prompt_file):
    runners = load_runners(root)
    if runner not in runners:
        raise FactoryError(f"runner '{runner}' not defined. See: factory runners")
    template = runners[runner]
    if not model:
        template = re.sub(r"\s*--model\s+\{model\}", "", template)
    mapping = {  # bash on Windows reads C:/x/y.md fine, while backslashes would need escaping
        "prompt_file": shlex.quote(Path(prompt_file).as_posix() if WINDOWS else str(prompt_file)),
        "model": shlex.quote(model) if model else "",
        "allowed_tools": shlex.quote(",".join(allowed_tools(conf))),
        "disallowed_tools": shlex.quote(",".join(disallowed_tools(conf, root))),
    }
    return re.sub(r"\{(\w+)\}", lambda m: mapping.get(m.group(1), m.group(0)), template)


def run_logged(command, cwd, log_path, timeout, quiet=False):
    """Run a shell command, stream and save its output. Returns (returncode, output, seconds, timed_out)."""
    start = time.time()
    flag = {"timeout": False}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    args, shell = shell_command(command)
    process = subprocess.Popen(
        args, shell=shell, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **TEXT,
        start_new_session=not WINDOWS, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if WINDOWS else 0,
    )

    def kill():
        flag["timeout"] = True
        try:
            if WINDOWS:  # no process groups: end the whole tree the agent started
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, OSError):
            pass

    timer = threading.Timer(timeout, kill)
    timer.start()
    chunks = []
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            for line in process.stdout:
                chunks.append(line)
                log.write(line)
                log.flush()
                if not quiet:
                    print(line, end="", flush=True)
        code = process.wait()
    finally:
        timer.cancel()
    return (124 if flag["timeout"] else code), "".join(chunks), wait_seconds(start), flag["timeout"]


def parse_result(text):
    found = re.findall(r"^\s*RESULT:\s*(DONE|PARTIAL|BLOCKED)\b", text, re.M)
    return found[-1] if found else None


def changed_files(worktree, bref):
    """Files changed on the feature branch since it left the base (committed work only)."""
    return git("diff", "--name-only", f"{bref}...HEAD", cwd=worktree).stdout.split()


def compose_implement_prompt(conf, state, task, feedback, board_text="", extra=()):
    protected = ", ".join(sorted({cv(conf, "main_branch"), cv(conf, "integration_branch")} - {""}))
    parts = [
        f"""You are running inside the Software Factory, unattended, in an isolated git worktree.
Branch: {state['branch']} (based on {state['base']}). Protected branches: {protected}.
Follow AGENTS.md and the ODD protocol.

## Task

{task.strip()}

## Rules for this automated run

- Work only inside this worktree.
- Commit each work unit on this branch with a Conventional Commit message, tests and docs together with the behavior. Leave the worktree clean when you finish.
- Do not push, open pull requests, merge, rebase, or check out protected branches. The factory delivers the branch after the gates and the review pass.
- Verify with the project commands listed in AGENTS.md and record the evidence in the ODD feature document Log (odd/tasks/{state['name']}.md) when the work is large.
- If something is risky, irreversible, product-ambiguous or needs credentials, stop that part, record the open decision in the Log, and finish the rest.
- Your final message must end with one line: RESULT: DONE, RESULT: PARTIAL or RESULT: BLOCKED, followed by a three-line summary.""",
    ]
    if state.get("plan"):
        parts.append(f"""## Approved plan

Follow the plan in odd/tasks/{state['name']}.md. Implement it slice by slice, one commit per slice, and record
the evidence for each spec in its Log. If the plan turns out to be wrong, stop and explain why instead of improvising.""")
    parts += [block for block in extra if block]
    if board_text:
        parts.append(board_text)
    if feedback:
        ask = "" if state.get("feedback_source") == "conflict" else "\n\n" + lessons.ASK
        parts.append("## Feedback from the previous attempt (fix this first)\n\n" + feedback + ask)
    return "\n\n".join(parts) + "\n"


def implement(root, conf, state, task, feedback="", runner=None, model=None, timeout=None, quiet=False):
    if state.get("feedback_source") in ("conflict", "ci"):
        runner, model, _ = resolve(root, conf, "fix", base=(runner, model))
    else:
        runner, model, _ = resolve(root, conf, "implement", runner, model)
    timeout = int(timeout or cv(conf, "timeout"))
    worktree = Path(state["worktree"])
    folder = run_dir(root, state["name"])
    label = stamp()
    prompt_file = folder / f"{label}-implement.prompt.md"
    bref = base_ref(root, conf, state["base"])
    board_text, found = board.context(root, conf, state, changed_files(worktree, bref))
    if found:
        log_run(root, {"kind": "overlap", "feature": state["name"], "with": {k: len(v) for k, v in found.items()}})
    acceptance.sweep(root, state["name"], worktree)
    extra = (acceptance.contract_text(root, acceptance.suite_of(state), allow_merged=bool(state.get("bench"))),
             lessons.prompt_block(root, conf))
    prompt_file.write_text(compose_implement_prompt(conf, state, task, feedback, board_text, extra))
    command = build_command(root, conf, runner, model, prompt_file)
    say(f"  [{state['name']}] implement with runner '{runner}'" + (f", model {model}" if model else ""), quiet)
    code, output, seconds, timed_out = run_logged(command, worktree, folder / f"{label}-implement.log", timeout, quiet)
    text, cost, tokens = parse_usage(output)
    result = parse_result(text)
    if feedback and state.get("feedback_source") != "conflict" and not state.get("bench"):
        lessons.record(root, state["name"], text, state.get("feedback_source") or "retry")
    ahead = commits_ahead(worktree, bref)
    dirty = is_dirty(worktree)
    if board.enabled(conf):
        board.update(root, state["name"], files=changed_files(worktree, bref), notes=board.parse_notes(text))
    log_run(root, {
        "kind": "implement", "feature": state["name"], "runner": runner, "model": model, "rc": code,
        "seconds": seconds, "result": result, "ahead": ahead, "timed_out": timed_out, "cost": cost, "tokens": tokens,
    })
    down = unavailable(text) if result is None and not timed_out else ""
    return {"rc": code, "result": result, "ahead": ahead, "dirty": dirty, "timed_out": timed_out, "output": output,
            "unavailable": down, "runner": runner}


# ---------------------------------------------------------------- plan

PLAN_PROMPT = """You are the planner in an automated software factory, running unattended in an isolated git worktree.
Branch: {branch} (based on {base}). Follow AGENTS.md and the ODD protocol. Do not write production code.

## Task

{task}

## What to produce

1. Read the code the task touches (targeted searches, not whole-repo reads).
2. Write the ODD feature document odd/tasks/{name}.md with:
   - ## Specs: numbered S1, S2, ... Each one observable, with how it will be verified (test, command or UI check).
   - ## Tasks: vertical slices, each end to end and roughly 100 to 200 changed lines, in delivery order,
     each naming the specs it covers and its verification. No horizontal layers (all DB, then all API, ...).
   - ## Open questions: product decisions you cannot make. Empty if none.
   - ## Log: empty.
3. Commit only that document: docs(odd): plan {name}
4. End your final message with exactly these three lines:
PLAN_SIZE: small | medium | large
PLAN_RISK: low | high
RESULT: DONE

small means one slice of under about 150 changed lines. high risk means any of: auth, permissions, payments,
data migrations or deletion, public API contracts, security, infrastructure, or open product questions.
"""


def plan_feature(root, conf, state, task, quiet=False):
    runner, model, _ = resolve(root, conf, "plan")
    worktree = Path(state["worktree"])
    folder = run_dir(root, state["name"])
    label = stamp()
    prompt_file = folder / f"{label}-plan.prompt.md"
    board_text, _ = board.context(root, conf, state, [])
    prompt_file.write_text(PLAN_PROMPT.format(branch=state["branch"], base=state["base"], task=task.strip(), name=state["name"])
                           + ("\n" + board_text + "\n" if board_text else ""))
    command = build_command(root, conf, runner, model, prompt_file)
    say(f"  [{state['name']}] plan with runner '{runner}'" + (f", model {model}" if model else ""), quiet)
    code, output, seconds, timed_out = run_logged(command, worktree, folder / f"{label}-plan.log", int(cv(conf, "timeout")), quiet)
    text, cost, tokens = parse_usage(output)
    if board.enabled(conf):
        board.update(root, state["name"], notes=board.parse_notes(text))
    size = (re.findall(r"^\s*PLAN_SIZE:\s*(small|medium|large)\b", text, re.M | re.I) or ["large"])[-1].lower()
    risk = (re.findall(r"^\s*PLAN_RISK:\s*(low|high)\b", text, re.M | re.I) or ["high"])[-1].lower()
    doc = f"odd/tasks/{state['name']}.md"
    why = ""
    if timed_out:
        why = "the planner timed out"
    elif code:
        why = f"the planner exited {code}"
    elif not (worktree / doc).exists():
        why = f"the planner did not write {doc}"
    elif git("ls-files", "--error-unmatch", doc, cwd=worktree).returncode != 0 or \
            git("status", "--porcelain", "--", doc, cwd=worktree).stdout.strip():
        why = f"{doc} was written but not committed"
    leftovers = [f for f in dirty_files(worktree) if f != doc] if not why else []
    if leftovers:  # a planner only writes the plan: anything else is discarded, not a reason to fail
        git("checkout", "--", ".", cwd=worktree)
        git("clean", "-fdq", cwd=worktree)
        say(f"  [{state['name']}] the planner left changes outside the plan ({', '.join(leftovers[:5])}); discarded", False)
    down = unavailable(text) if why and not timed_out else ""
    ok = not why
    log_run(root, {"kind": "plan", "feature": state["name"], "runner": runner, "model": model, "rc": code,
                   "seconds": seconds, "size": size, "risk": risk, "ok": ok, "cost": cost, "tokens": tokens,
                   "why": why or None, "discarded": leftovers or None})
    if not ok:
        return {"ok": False, "reason": why, "unavailable": down, "runner": runner}
    return {"ok": True, "size": size, "risk": risk, "doc": doc}


# ---------------------------------------------------------------- tests must fail on the base code

def red_check(root, conf, state, quiet=False):
    """Run the new or changed test files against the base code. They should fail there.

    Returns None when disabled, otherwise a dict with ok, note and details. Infrastructure problems
    (the base worktree cannot be set up) are reported as skipped, not as a failure of the agent.
    """
    if not is_on(conf, "test_red"):
        return None
    worktree = Path(state["worktree"])
    bref = base_ref(root, conf, state["base"])
    pattern = re.compile(cv(conf, "test_pattern"))
    rows = git("diff", "--name-status", "--no-renames", f"{bref}...HEAD", cwd=worktree).stdout.splitlines()
    files = []
    for row in rows:
        parts = row.split("\t")
        if len(parts) == 2 and parts[0][:1] in ("A", "M") and pattern.search(parts[1]):
            files.append(parts[1])
    if not files:
        fail = cv(conf, "test_red_missing") == "fail"
        return {"ok": not fail, "status": "no-tests", "files": [],
                "note": "no test files were added or changed" + (" (test_red_missing = fail)" if fail else "")}
    red = worktrees_root(root, conf) / f".red-{state['name']}"
    if red.exists():
        git("worktree", "remove", "--force", str(red), cwd=root)
    added = git("worktree", "add", "--detach", str(red), bref, cwd=root)
    if added.returncode != 0:
        return {"ok": True, "status": "skipped", "files": files, "note": "could not create the base worktree: " + added.stderr.strip()}
    try:
        for rel in files:
            target = red / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(worktree / rel, target)
        setup_cmd = cv(conf, "setup")
        if setup_cmd and run(setup_cmd, cwd=red).returncode != 0:
            return {"ok": True, "status": "skipped", "files": files, "note": "setup failed in the base worktree"}
        command = cv(conf, "test_red_cmd") or conf.get("test", "").strip()
        if not command:
            return {"ok": True, "status": "skipped", "files": files, "note": "no test command configured"}
        command = command.replace("{files}", " ".join(shlex.quote(f) for f in files))
        say(f"  [{state['name']}] red check: new tests against {bref}", quiet)
        try:
            res = run(command, cwd=red, timeout=int(cv(conf, "timeout")))
            code, out = res.returncode, res.stdout + res.stderr
        except subprocess.TimeoutExpired:
            return {"ok": True, "status": "skipped", "files": files, "note": "timed out on the base code"}
        if code != 0:
            return {"ok": True, "status": "red", "files": files, "note": "the new tests fail on the base code, as they should"}
        return {"ok": False, "status": "green-on-base", "files": files, "tail": tail(out, 20),
                "note": "the new tests also pass on the base code, so they do not prove the change"}
    finally:
        git("worktree", "remove", "--force", str(red), cwd=root)
        git("worktree", "prune", cwd=root)


# ---------------------------------------------------------------- runtime verification

VERIFY_PROMPT = """You are the verifier in an automated software factory. Check that the change works when the
application actually runs, like a demanding user would. You cannot edit files. Do not try to.

Branch: {branch} (based on {base})

## What the change is supposed to do

{task}

## Changed files

{files}

## How to run the application

{start}

## What to do

1. Start the application as described (in the background), and wait until it answers.
2. Exercise every behavior the change touches, through the real interface: a browser tool if you have one, otherwise
   HTTP requests or the CLI. Try edge cases: empty and very long input, invalid input, repeated clicks, going back,
   reloading, keyboard only, a narrow window.
3. Look for crashes, console errors, failed requests, broken layout, wrong data, and regressions next to the change.
4. Stop the application.

Report what you did and what you saw, with evidence (commands, URLs, errors). End with exactly one line:
VERIFY: PASS, VERIFY: FAIL or VERIFY: SKIPPED (only when the application cannot start for reasons outside the change).
"""


def verify_feature(root, conf, state, task, quiet=False):
    """Run the verify command and, if enabled, an agent that uses the running app. None when both are off."""
    command = cv(conf, "verify")
    agent = is_on(conf, "verify_agent")
    if not command and not agent:
        return None
    worktree = Path(state["worktree"])
    folder = run_dir(root, state["name"])
    timeout = int(cv(conf, "timeout"))
    if command:
        say(f"  [{state['name']}] verify: {command}", quiet)
        start = time.time()
        try:
            res = run(command, cwd=worktree, timeout=timeout)
            code, out = res.returncode, res.stdout + res.stderr
        except subprocess.TimeoutExpired:
            code, out = 124, f"verify timed out after {timeout} s"
        (folder / f"{stamp()}-verify.log").write_text(out)
        log_run(root, {"kind": "verify", "feature": state["name"], "mode": "command", "rc": code, "seconds": wait_seconds(start)})
        if code != 0:
            return {"ok": False, "status": "failed", "note": f"verify command failed (exit {code})", "detail": tail(out, 40)}
    if not agent:
        return {"ok": True, "status": "passed", "note": "verify command passed"}
    bref = base_ref(root, conf, state["base"])
    files = changed_files(worktree, bref)
    label = stamp()
    prompt_file = folder / f"{label}-verify.prompt.md"
    prompt_file.write_text(VERIFY_PROMPT.format(
        branch=state["branch"], base=state["base"], task=task.strip()[:4000],
        files="\n".join(f"- {f}" for f in files[:60]) or "(none)",
        start=cv(conf, "verify_start") or "Not configured. Use the project's README and package scripts to find out."))
    runner, model, _ = resolve(root, conf, "verify")
    command = build_command(root, conf, runner, model, prompt_file)
    say(f"  [{state['name']}] verify with agent '{runner}'", quiet)
    code, output, seconds, timed_out = run_logged(command, worktree, folder / f"{label}-verify.md", timeout, quiet)
    text, cost, tokens = parse_usage(output)
    found = re.findall(r"^\s*VERIFY:\s*(PASS|FAIL|SKIPPED)\b", text, re.M | re.I)
    verdict = found[-1].upper() if found and code == 0 else "SKIPPED"
    down = unavailable(text) if not found and not timed_out else ""
    if down:
        verdict = "UNAVAILABLE"
    log_run(root, {"kind": "verify", "feature": state["name"], "mode": "agent", "runner": runner, "model": model, "rc": code,
                   "seconds": seconds, "verdict": verdict, "cost": cost, "tokens": tokens})
    if is_dirty(worktree):  # the verifier must not leave anything behind for the next commit
        git("checkout", "--", ".", cwd=worktree)
        git("clean", "-fdq", cwd=worktree)
    if down:
        return {"ok": False, "status": "unavailable", "note": down, "runner": runner}
    if verdict == "FAIL":
        return {"ok": False, "status": "failed", "note": "the verifier found problems in the running app", "detail": tail(text, 60)}
    note = "verifier passed" if verdict == "PASS" else ("verifier could not run the app" if not timed_out else "verifier timed out")
    return {"ok": True, "status": verdict.lower(), "note": note}


# ---------------------------------------------------------------- gates

def run_gates(cwd, conf, timeout=1800):
    names = [g.strip() for g in cv(conf, "gates").split(",") if g.strip()]
    results = []
    for name in names:
        command = conf.get(name, "").strip()
        if not command:
            continue
        start = time.time()
        try:
            res = run(command, cwd=cwd, timeout=timeout)
            code, out = res.returncode, res.stdout + res.stderr
        except subprocess.TimeoutExpired:
            code, out = 124, f"timed out after {timeout}s"
        results.append({"gate": name, "cmd": command, "rc": code, "seconds": wait_seconds(start), "tail": tail(out, 40)})
    if not any(r["gate"] == "test" for r in results):
        results.append({"gate": "(config)", "cmd": "", "rc": 1, "seconds": 0, "tail": "No test gate configured. Refusing to treat unverified work as verified."})
    return all(r["rc"] == 0 for r in results), results


def gates_failure_text(results):
    parts = []
    for r in results:
        if r["rc"] != 0:
            parts.append(f"### {r['gate']}: `{r['cmd']}` exited {r['rc']}\n```\n{r['tail'][-3000:]}\n```")
    return "\n\n".join(parts)


def gates_table(results):
    lines = ["| Gate | Command | Result | Seconds |", "|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['gate']} | `{r['cmd']}` | {'pass' if r['rc'] == 0 else 'FAIL'} | {r['seconds']} |")
    return "\n".join(lines)


def cmd_gates(args):
    root = main_root(args.path)
    conf = read_conf(root)
    cwd = Path(args.path).expanduser().resolve()
    ok, results = run_gates(cwd, conf)
    for r in results:
        print(f"  {'ok  ' if r['rc'] == 0 else 'FAIL'}  {r['gate']}: {r['cmd']}")
        if r["rc"] != 0:
            print("        " + r["tail"].replace("\n", "\n        "))
    print("\nGates passed." if ok else "\nGates failed.")
    raise SystemExit(0 if ok else 1)


# ---------------------------------------------------------------- build loop

def runner_unavailable(root, state, role, runner, line):
    """A runner that cannot work (quota, rate limit, login) is not a code problem and not a question for a human."""
    note = (f"the {role} runner '{runner}' is unavailable: {line}. Nothing is lost: when it is back, resume with: "
            f"factory go {state['name']}")
    state.update(status="runner-unavailable", note=note, unavailable={"role": role, "runner": runner, "line": line})
    save_state(root, state["name"], state)
    log_run(root, {"kind": "unavailable", "feature": state["name"], "role": role, "runner": runner, "line": line})
    return False


def build_feature(root, conf, state, task, feedback="", runner=None, model=None, attempts=None, timeout=None, quiet=False):
    """Implement, run the gates, and feed failures back to the implementer within the failure budget."""
    attempts = int(attempts or cv(conf, "max_attempts"))
    worktree = Path(state["worktree"])
    for attempt in range(1, attempts + 1):
        over = budget_problem(root, conf, state)
        if over:
            state.update(status="over-budget", note=over)
            save_state(root, state["name"], state)
            return False
        broken = worktree_problem(state)
        if broken:  # try git's own repair once, then stop before an agent spends an attempt on it
            git("worktree", "repair", str(worktree), cwd=root)
            broken = worktree_problem(state)
            if not broken and cv(conf, "setup"):
                run_setup(conf, worktree, state["name"], quiet)
        if broken:
            state.update(status="worktree-broken", note=f"{broken}. No agent attempt was spent. Fix it, or start "
                                                        f"again with: factory abort {state['name']} and factory go {state['name']}")
            save_state(root, state["name"], state)
            return False
        state["status"] = "implementing"
        state["attempts"] = state.get("attempts", 0) + 1
        save_state(root, state["name"], state)
        outcome = implement(root, conf, state, task, feedback, runner, model, timeout, quiet)
        if outcome["unavailable"]:
            return runner_unavailable(root, state, "implementer", outcome["runner"], outcome["unavailable"])
        if outcome["rc"] != 0:
            reason = "timed out" if outcome["timed_out"] else f"runner exited {outcome['rc']}"
            state.update(status="failed", note=f"implement attempt {attempt}: {reason}")
            save_state(root, state["name"], state)
            return False
        if outcome["result"] == "BLOCKED":
            state.update(status="blocked", note="implementer reported RESULT: BLOCKED. See the feature Log.")
            save_state(root, state["name"], state)
            return False
        problems, sources = [], []
        if outcome["dirty"]:
            problems.append("The worktree has uncommitted changes. Commit every work unit (Conventional Commits) and leave the tree clean.")
        if outcome["ahead"] == 0:
            problems.append("No commits were made on the feature branch.")
        start = time.time()
        ok, results = run_gates(worktree, conf)
        log_run(root, {"kind": "gates", "feature": state["name"], "ok": ok, "seconds": wait_seconds(start)})
        if not ok:
            problems.append("The gates failed:\n\n" + gates_failure_text(results))
            sources.append("gates")
        elif not problems:
            red = red_check(root, conf, state, quiet)
            if red is not None:
                state["red"] = {k: red[k] for k in ("ok", "status", "note", "files")}
                log_run(root, {"kind": "red", "feature": state["name"], "ok": red["ok"], "status": red["status"], "files": len(red["files"])})
                if not red["ok"]:
                    sources.append("red-check")
                    problems.append(
                        "Test check failed: " + red["note"] + ".\n\nFiles: " + ", ".join(red["files"]) +
                        "\n\nWrite tests that fail without your change and pass with it. Do not keep tautological tests."
                        if red["status"] == "green-on-base" else
                        "Test check failed: " + red["note"] + ". Add tests that prove the change.")
        if not problems:
            accepted = acceptance.check(root, conf, state, quiet)
            if accepted is not None:
                state["acceptance"] = {k: accepted[k] for k in ("ok", "own", "regression")}
                if not accepted["ok"]:
                    problems.append(acceptance.feedback(accepted))
                    sources.append("acceptance")
        if not problems:
            verified = verify_feature(root, conf, state, task, quiet)
            if verified is not None and verified["status"] == "unavailable":
                return runner_unavailable(root, state, "verifier", verified["runner"], verified["note"])
            if verified is not None:
                state["verify"] = {k: verified[k] for k in ("ok", "status", "note")}
                if not verified["ok"]:
                    sources.append("verify")
                    problems.append("Runtime verification failed: " + verified["note"] + ".\n\n" + verified.get("detail", ""))
        if not problems:
            state.update(status="implemented", gates=results, note=f"implemented in {attempt} attempt(s)",
                         built=git("rev-parse", "HEAD", cwd=worktree).stdout.strip())
            save_state(root, state["name"], state)
            return True
        feedback = f"Attempt {attempt} of {attempts} did not pass.\n\n" + "\n\n".join(problems)
        state["feedback_source"] = ",".join(sources) or "commits"
        say(f"  [{state['name']}] attempt {attempt} did not pass, retrying" if attempt < attempts else f"  [{state['name']}] attempt {attempt} did not pass", quiet)
    note = f"gates or commits still failing after {attempts} attempts"
    if (state.get("acceptance") or {}).get("regression") == "fail" and (state.get("acceptance") or {}).get("own") != "fail":
        note = (f"still breaks the sealed acceptance checks of delivered features after {attempts} attempts. "
                f"See factory acceptance list, and the run logs in .factory/runs/{state['name']}")
    elif (state.get("acceptance") or {}).get("ok") is False:
        note = (f"sealed acceptance checks still failing after {attempts} attempts. If the suite is wrong, inspect it "
                f"(factory acceptance show {state['name']}), then regen or drop it and run: factory go {state['name']}")
    state.update(status="failed", note=note)
    save_state(root, state["name"], state)
    return False


# ---------------------------------------------------------------- review

REVIEW_PROMPT = """You are the reviewer in an automated software factory. Review the change below.
You cannot edit files. Do not try to.

Check, in this order:
1. Every spec or acceptance criterion in the feature document (if there is one) has evidence in its Log. With no feature document, judge the commits against the task.
2. The change does what the task asks and nothing unrelated.
3. The hard constraints in AGENTS.md: no disabled checks, no type escape hatches, no history-narrating comments, the reference example conventions.
4. Tests cover the behavior and are meaningful, not tautological.
5. Risks: security, data loss, migrations, auth, concurrency, performance.

Report findings as a list with severity (blocker, major, minor) and file references.
Finish with exactly one last line, in one of these forms:
VERDICT: PASS
VERDICT: FAIL
VERDICT: NEEDS_HUMAN
Use PASS when there are no blockers or majors. Use FAIL when there are blockers or majors the implementer can fix. Use NEEDS_HUMAN when a product decision or credentials are needed, or you cannot judge.
"""


def parse_verdict(text):
    found = re.findall(r"^\s*VERDICT:\s*(PASS|FAIL|NEEDS_HUMAN)\s*$", text, re.M)
    return found[-1] if found else "NEEDS_HUMAN"


def compose_review_prompt(state, bref, results):
    worktree = state["worktree"]
    diff = git("diff", f"{bref}...HEAD", cwd=worktree).stdout
    note = ""
    if len(diff) > MAX_DIFF:
        diff, note = diff[:MAX_DIFF], "\n[diff truncated at 200000 characters]\n"
    commits = git("log", "--oneline", f"{bref}..HEAD", cwd=worktree).stdout.strip()
    docs = ""
    changed = git("diff", "--name-only", f"{bref}...HEAD", "--", "odd/tasks", cwd=worktree).stdout.split()
    for rel in changed:
        path = Path(worktree) / rel
        if path.exists():
            docs += f"\n### {rel}\n\n{path.read_text()[:20000]}\n"
    return (
        REVIEW_PROMPT
        + f"\n## Task\n\n{state.get('task') or state.get('title')}\n"
        + f"\n## Commits\n\n{commits}\n"
        + (f"\n## Feature documents\n{docs}" if docs else "\n## Feature documents\n\n(none changed)\n")
        + f"\n## Gate results\n\n{gates_table(results)}\n"
        + f"\n## Diff against {bref}\n\n```diff\n{diff}\n```{note}"
    )


def review_feature(root, conf, state, bref, results, high=False, runner=None, model=None, quiet=False):
    runner, model, _ = resolve(root, conf, "review_high" if high else "review", runner, model)
    worktree = Path(state["worktree"])
    folder = run_dir(root, state["name"])
    label = stamp()
    prompt_file = folder / f"{label}-review.prompt.md"
    prompt_file.write_text(compose_review_prompt(state, bref, results))
    command = build_command(root, conf, runner, model, prompt_file)
    say(f"  [{state['name']}] review with runner '{runner}'" + (f", model {model}" if model else "") + (" (high risk)" if high else ""), quiet)
    code, output, seconds, timed_out = run_logged(command, worktree, folder / f"{label}-review.md", int(cv(conf, "timeout")), True)
    text, cost, tokens = parse_usage(output)
    verdict = parse_verdict(text) if code == 0 else "NEEDS_HUMAN"
    down = unavailable(text) if not re.search(r"^\s*VERDICT:", text, re.M) and not timed_out else ""
    if down:
        verdict = "UNAVAILABLE"
    head = git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
    log_run(root, {"kind": "review", "feature": state["name"], "runner": runner, "model": model, "rc": code,
                   "seconds": seconds, "verdict": verdict, "cost": cost, "tokens": tokens})
    return {"verdict": verdict, "text": text, "sha": head, "model": model, "runner": runner, "unavailable": down}


# ---------------------------------------------------------------- RDD

def rdd_assess(conf, worktree, bref):
    """Ask Gentle AI's RDD classifier. None: not used. due=None: assessment failed (treated as high risk)."""
    if not is_on(conf, "use_rdd") or not has("gentle-ai"):
        return None
    res = run(["gentle-ai", "review", "assess", "--cwd", str(worktree), "--agent", cv(conf, "rdd_agent"),
               "--base-ref", bref, "--committed-only", "--json"], cwd=worktree)
    try:
        data = json.loads(res.stdout)
    except (ValueError, TypeError):
        return {"due": None, "reason": "assessment output was not JSON"}
    due = data.get("review_due")
    if not isinstance(due, bool):
        return {"due": None, "reason": "assessment had no review_due field"}
    return {"due": due, "reason": str(data.get("review_due_reason", ""))}


# ---------------------------------------------------------------- ship

def gh_json(args, cwd):
    res = run(["gh", *args], cwd=cwd)
    if res.returncode != 0:
        raise FactoryError(f"gh {' '.join(args[:2])} failed: {res.stderr.strip() or res.stdout.strip()}")
    try:
        return json.loads(res.stdout or "null")
    except ValueError:
        return None


def compose_pr(root, conf, state, results, review, risk, bref):
    worktree = state["worktree"]
    commits = git("log", "--format=- %h %s", f"{bref}..HEAD", cwd=worktree).stdout.strip()
    changed = git("diff", "--name-only", f"{bref}...HEAD", cwd=worktree).stdout.split()
    fm = conf.get("feature_map", "docs/feature-map.md")
    docs = [c for c in changed if c.startswith("odd/tasks/")]
    constraint = any("Proposed constraint" in (Path(worktree) / d).read_text() for d in docs if (Path(worktree) / d).exists())
    named = (state.get("title") or "").strip()
    if named and named != state["name"]:  # a story or queue item: its own title, so the PR list tells them apart
        named = named.splitlines()[0]
        title = (named if re.match(r"^[a-z]+(\([^)]+\))?!?: ", named) else f"feat({state['name']}): {named}")[:72]
    else:
        first = (state.get("task") or state.get("title")).strip().splitlines()[0][:72]
        title = first if re.match(r"^[a-z]+(\([^)]+\))?!?: ", first) else f"feat: {first}"
    risk_line = "RDD not used" if risk is None else (
        "RDD assessment failed (treated as high risk)" if risk["due"] is None else
        ("high risk" if risk["due"] else "not high risk") + (f" ({risk['reason']})" if risk["reason"] else ""))
    red = state.get("red")
    red_line = "not checked (test_red = off)" if not red else f"{red['status']}: {red['note']}"
    verified = state.get("verify")
    verify_line = "not configured" if not verified else f"{verified['status']}: {verified['note']}"
    if verified and verified.get("status") == "skipped":
        verify_line = f"**SKIPPED**: {verified['note']}. Nobody used the running app for this change."
    acc = state.get("acceptance")
    suite = acceptance.load_suite(root, state["name"]) or {}
    acceptance_line = ("no sealed suite" + (f" ({suite.get('status')}: {suite.get('note')})" if suite.get("note") else "")
                       if not acc else f"own suite {acc.get('own') or 'none'}, regression {acc.get('regression') or 'none'}")
    if not acc and suite.get("status") in ("failed", "unavailable"):
        acceptance_line = f"**NOT AVAILABLE**: the acceptance author failed ({suite.get('note')}). Only the gates checked this."
    risky = state.get("risky") or []
    risky_line = "none" if not risky else ", ".join(risky[:10]) + " (waits for you)"
    found = board.overlaps(root, conf, state["name"], changed)
    overlap_line = "none" if not found else "; ".join(f"{k} ({', '.join(v[:5])})" for k, v in found.items())
    plan = state.get("plan")
    plan_line = "no planning stage" if not plan else (
        f"{plan['size']}, {plan['risk']} risk, approved by {state.get('plan_approved') or 'nobody'} ({plan['doc']})")
    review_block = "Review skipped (review = off)." if review is None else (
        f"Verdict: **{review['verdict']}** (runner {review['runner']}, model {review['model'] or 'default'})\n\n"
        f"<details><summary>Reviewer notes</summary>\n\n{review['text'].strip()[:4000]}\n\n</details>")
    body = f"""## What and why

{(state.get('task') or state.get('title')).strip()[:1500]}

Commits:
{commits}

## How it was verified

{gates_table(results)}

- New tests against the base code: {red_line}
- Runtime verification: {verify_line}
- Sealed acceptance checks: {acceptance_line}
- Risky paths touched: {risky_line}
- Plan: {plan_line}
- Overlaps with features in progress: {overlap_line}

## Review

{review_block}

## Risk

{risk_line}

## Checklist

- Feature Map updated: {'yes' if fm in changed else 'not in this change'}
- Feature document: {', '.join(docs) if docs else 'none (small change)'}
- New constraint proposed: {'yes, see the feature Log' if constraint else 'no'}
{('Refs #' + str(state['issue'])) if state.get('issue') else ''}

---
Opened by `factory ship` (feature `{state['name']}`). Merging the integration branch into `{cv(conf, 'main_branch')}` is a human decision.
"""
    return title, body


def wait_for_ci(url, cwd, timeout):
    res = run(["gh", "pr", "checks", url, "--watch"], cwd=cwd, timeout=timeout)
    text = (res.stdout + res.stderr).lower()
    if res.returncode == 0:
        return True, "checks passed"
    if "no checks reported" in text:
        return True, "no CI checks reported, relying on local gates"
    return False, tail(res.stdout + res.stderr, 10)


def snapshot_diff(root, state, bref):
    """Keep the final diff next to the run logs, so scorers can read it after the worktree is gone."""
    worktree = state["worktree"]
    if Path(worktree).exists():
        diff = git("diff", "--stat", "--patch", f"{bref}...HEAD", cwd=worktree).stdout
        (run_dir(root, state["name"]) / "final.diff").write_text(diff[:MAX_DIFF])


def finish(root, state, status, message, **extra):
    state.update(status=status, note=message, **extra)
    save_state(root, state["name"], state)
    return {"status": status, "message": message, "pr_url": state.get("pr_url"), **extra}


def risky_files(conf, files):
    """Changed files that match risky_paths (comma separated globs). A match always waits for a person."""
    patterns = [p.strip() for p in cv(conf, "risky_paths").split(",") if p.strip()]
    found = []
    for path in files:
        for pattern in patterns:
            if fnmatch(path, pattern) or (pattern.startswith("**/") and fnmatch(path, pattern[3:])):
                found.append(path)
                break
    return found


def post_review_comment(root, state, url, review):
    """Put the reviewer's report in the PR conversation, once per reviewed commit."""
    if state.get("review_commented") == review.get("sha"):
        return
    body = (f"**Factory review: {review['verdict']}** (runner {review['runner']}, model {review['model'] or 'default'}, "
            f"commit {str(review.get('sha', ''))[:8]})\n\n{(review.get('text') or state.get('review_text') or '').strip()[:60000]}")
    path = run_dir(root, state["name"]) / f"{stamp()}-review-comment.md"
    path.write_text(body)
    if run(["gh", "pr", "comment", url, "--body-file", str(path)], cwd=root).returncode == 0:
        state["review_commented"] = review.get("sha")
        save_state(root, state["name"], state)


def ci_failure_log(root, state, lines=150):
    """The failed steps of the newest failed workflow run on the branch, for the implementer."""
    res = run(["gh", "run", "list", "--branch", state["branch"], "--limit", "5", "--json", "databaseId,conclusion"], cwd=root)
    try:
        runs = json.loads(res.stdout or "[]") if res.returncode == 0 else []
    except ValueError:
        runs = []
    failed = [r for r in runs if str(r.get("conclusion", "")).lower() in ("failure", "timed_out", "startup_failure")]
    if not failed:
        return ""
    log = run(["gh", "run", "view", str(failed[0]["databaseId"]), "--log-failed"], cwd=root)
    return tail(log.stdout + log.stderr, lines) if log.returncode == 0 else ""


def ship_feature(root, conf, name, merge=True, quiet=False):
    state = require_state(root, name)
    worktree = Path(state["worktree"])
    branch, base = state["branch"], state["base"]
    main, integ, remote = cv(conf, "main_branch"), cv(conf, "integration_branch"), cv(conf, "remote")
    guard_feature_branch(branch, conf)
    if is_dirty(worktree):
        raise FactoryError("the worktree has uncommitted changes. Commit them (or discard them) before shipping.")

    say(f"  [{state['name']}] sync with {base}", quiet)
    bref = base_ref(root, conf, base)
    if not is_ancestor(bref, "HEAD", worktree):
        if state.get("sync") == "merge":  # the branch has a merge commit: rebasing would replay the conflicts
            if git("merge", "--no-edit", bref, cwd=worktree).returncode != 0:
                git("merge", "--abort", cwd=worktree)
                return finish(root, state, "blocked-conflict", f"conflicts with {bref}. Run factory ship {state['name']} (the fix "
                                                              f"runner resolves them) or resolve them in {worktree}.")
        elif git("rebase", bref, cwd=worktree).returncode != 0:
            git("rebase", "--abort", cwd=worktree)
            return finish(root, state, "blocked-conflict", f"conflicts with {bref}. Run factory ship {state['name']} (the fix "
                                                          f"runner resolves them) or resolve them in {worktree}.")
    if commits_ahead(worktree, bref) == 0:
        raise FactoryError("no commits to ship on this branch")

    say(f"  [{state['name']}] gates", quiet)
    ok, results = run_gates(worktree, conf)
    state["gates"] = results
    if not ok:
        return finish(root, state, "gates-failed", "gates failed:\n" + gates_failure_text(results))

    risk = rdd_assess(conf, worktree, bref)
    high = risk is not None and risk["due"] is not False
    policy = cv(conf, "high_risk")
    head = git("rev-parse", "HEAD", cwd=worktree).stdout.strip()

    review = None
    needs_human = False
    if is_on(conf, "review") and not (high and policy == "stop"):
        previous = state.get("review")
        if previous and previous.get("sha") == head and previous.get("verdict") == "PASS":
            review = previous
        else:
            review = review_feature(root, conf, state, bref, results, high=high, quiet=quiet)
            state["review"] = {k: review[k] for k in ("verdict", "sha", "model", "runner")}
            state["review_text"] = review["text"][-6000:]
            save_state(root, state["name"], state)
        if review["verdict"] == "UNAVAILABLE":
            runner_unavailable(root, state, "reviewer", review["runner"], review["unavailable"])
            return finish(root, state, "runner-unavailable", state["note"] + " No PR was opened as if it had been reviewed.")
        if review["verdict"] == "FAIL":
            return finish(root, state, "review-failed", review["text"][-6000:])
        if review["verdict"] == "NEEDS_HUMAN":
            needs_human = True
    if high and policy == "stop":
        needs_human = True
    risky = risky_files(conf, changed_files(worktree, bref))
    state["risky"] = risky
    if risky:
        needs_human = True

    if not has("gh"):
        return finish(root, state, "ready", "gates and review passed, but gh is not installed. Push the branch and open the PR yourself.")
    if git("remote", "get-url", remote, cwd=root).returncode != 0:
        return finish(root, state, "ready", f"gates and review passed, but there is no git remote '{remote}'.")

    snapshot_diff(root, state, bref)
    say(f"  [{state['name']}] push and PR", quiet)
    push = git("push", "-u", "--force-with-lease", remote, branch, cwd=worktree)
    if push.returncode != 0:
        raise FactoryError("push failed: " + push.stderr.strip())
    existing = gh_json(["pr", "list", "--head", branch, "--state", "open", "--json", "url,baseRefName"], root) or []
    if existing:
        url = existing[0]["url"]
    else:
        title, body = compose_pr(root, conf, state, results, review, risk, bref)
        body_file = run_dir(root, state["name"]) / f"{stamp()}-pr-body.md"
        body_file.write_text(body)
        created = run(["gh", "pr", "create", "--base", base, "--head", branch, "--title", title, "--body-file", str(body_file)], cwd=root)
        if created.returncode != 0:
            raise FactoryError("gh pr create failed: " + (created.stderr.strip() or created.stdout.strip()))
        url = created.stdout.strip().splitlines()[-1]
    state["pr_url"] = url
    save_state(root, state["name"], state)

    if review is not None and is_on(conf, "review_comment"):
        post_review_comment(root, state, url, review)
    if needs_human:
        reason = ("RDD flagged high risk" if high else
                  f"it touches risky paths ({', '.join(risky[:5])})" if risky else "the reviewer asked for a human")
        return finish(root, state, "needs-human", f"PR opened, not merged: {reason}.", pr_url=url)

    review_ok = (review is not None and review["verdict"] == "PASS") or (review is None and not is_on(conf, "review") and not high)
    allowed = bool(merge and cv(conf, "automerge") == "dev" and integ and base == integ and base != main and review_ok)
    if not allowed:
        why = "automerge is off, or the PR does not target the integration branch, or --no-merge was given"
        return finish(root, state, "pr-open", f"PR opened, not merged ({why}).", pr_url=url)
    if is_on(conf, "trust_gate"):
        from .measure import trust_check
        trusted, why = trust_check(root, conf)
        log_run(root, {"kind": "trust", "feature": state["name"], "ok": trusted, "why": why})
        if not trusted:
            return finish(root, state, "pr-open", f"PR opened, not merged: trust gate not met yet ({why}). Review and merge it yourself.", pr_url=url)

    # Hard guard: ask GitHub what the PR really targets. Never merge anything into the main branch.
    info = gh_json(["pr", "view", url, "--json", "baseRefName"], root) or {}
    target = info.get("baseRefName")
    if target != integ or target == main:
        return finish(root, state, "pr-open", f"PR targets '{target}', not the integration branch '{integ}'. Not merging.", pr_url=url)

    if is_on(conf, "ci_wait"):
        say(f"  [{state['name']}] waiting for CI", quiet)
        passed, info_text = wait_for_ci(url, root, int(cv(conf, "ci_timeout")))
        if not passed:
            return finish(root, state, "ci-failed", f"CI did not pass:\n{info_text}", pr_url=url)

    method = cv(conf, "merge_method")
    if method not in ("merge", "squash", "rebase"):
        raise FactoryError(f"merge_method must be merge, squash or rebase, not '{method}'")
    say(f"  [{state['name']}] merge into {integ} ({method})", quiet)
    merged = run(["gh", "pr", "merge", url, f"--{method}"], cwd=root)
    if merged.returncode != 0:
        return finish(root, state, "merge-failed", "gh pr merge failed: " + (merged.stderr.strip() or merged.stdout.strip()), pr_url=url)
    git("fetch", remote, integ, "--quiet", cwd=root)
    result = finish(root, state, "merged", f"merged into {integ}", pr_url=url)
    acceptance.mark_merged(root, state["name"])
    cleanup_feature(root, conf, state, delete_remote=True)
    return result


# ---------------------------------------------------------------- deliver (build + ship with review cycles)

def deliver(root, conf, name, task, merge=True, runner=None, model=None, attempts=None, timeout=None,
            quiet=False, lock=None, title=None, issue=None, base=None):
    start = time.time()
    state = create_feature(root, conf, name, base=base, lock=lock, title=title, task=task, issue=issue)
    state["task"] = task
    state.setdefault("started_epoch", round(start, 1))
    save_state(root, state["name"], state)
    outcome = _deliver(root, conf, state, task, merge, runner, model, attempts, timeout, quiet)
    record_delivery(root, conf, state["name"], outcome, start, quiet)
    return outcome


def _deliver(root, conf, state, task, merge, runner, model, attempts, timeout, quiet):
    def stop(status, message):
        state.update(status=status, note=message)
        save_state(root, state["name"], state)
        return {"status": status, "message": message, "pr_url": state.get("pr_url")}

    over = budget_problem(root, conf, state)
    if over:
        return stop("over-budget", over)

    mode = cv(conf, "plan")
    if mode not in ("off", "auto", "always"):
        raise FactoryError(f"plan must be off, auto or always, not '{mode}'")
    if mode != "off" and not state.get("plan_approved"):
        if not state.get("plan"):
            state["status"] = "planning"
            save_state(root, state["name"], state)
            planned = plan_feature(root, conf, state, task, quiet)
            if not planned["ok"] and planned.get("unavailable"):
                runner_unavailable(root, state, "planner", planned["runner"], planned["unavailable"])
                return {"status": "runner-unavailable", "message": state["note"], "pr_url": state.get("pr_url")}
            if not planned["ok"]:
                return stop("failed", "planning failed: " + planned["reason"])
            state["plan"] = {k: planned[k] for k in ("size", "risk", "doc")}
        plan = state["plan"]
        if mode == "always" or plan["size"] != "small" or plan["risk"] != "low":
            approved = None
            if mode != "always" and plan["risk"] == "low" and cv(conf, "plan_approval") == "agent":
                approved = review_plan(root, conf, state, task, quiet)
            review = state.get("plan_review") or {}
            if not approved and review.get("verdict") == "UNAVAILABLE":
                runner_unavailable(root, state, "plan reviewer", review.get("runner"), review.get("unavailable"))
                return {"status": "runner-unavailable", "message": state["note"], "pr_url": state.get("pr_url")}
            if not approved:
                return stop("plan-review", f"plan ready for review ({plan['size']}, {plan['risk']} risk): "
                            f"{state['worktree']}/{plan['doc']}. Edit it if needed, then run: factory approve {state['name']} --run")
            state["plan_approved"] = approved
        else:
            state["plan_approved"] = "auto (small, low risk)"
        save_state(root, state["name"], state)

    suite = acceptance.load_suite(root, state["name"]) or {}
    required = cv(conf, "acceptance").lower() in ("on", "always", "true", "yes", "1")
    if not suite or (suite.get("status") == "failed" and required) or suite.get("status") == "unavailable":
        state["status"] = "acceptance"
        save_state(root, state["name"], state)
        acceptance.prepare(root, conf, state, task, quiet, retry=bool(suite))
        suite = acceptance.load_suite(root, state["name"]) or {}
        if suite.get("status") == "unavailable":
            author = suite.get("author") or {}
            runner_unavailable(root, state, "acceptance author", author.get("runner"), suite.get("note"))
            return {"status": "runner-unavailable", "message": state["note"], "pr_url": state.get("pr_url")}
        if required and suite.get("status") == "failed":
            return stop("acceptance-failed", f"the sealed acceptance suite could not be written ({suite.get('note')}), and "
                                             f"acceptance = on requires one. Fix the runner (factory runners), then run: "
                                             f"factory go {state['name']}")

    feedback = ""
    cycles = int(cv(conf, "max_review_cycles"))
    max_conflicts = int(cv(conf, "conflict_retries") or 0)
    cycle, conflicts, outcome = 1, state.get("conflicts", 0), None
    while True:
        state["review_cycles"] = cycle
        save_state(root, state["name"], state)
        head = git("rev-parse", "HEAD", cwd=state["worktree"]).stdout.strip() if Path(state["worktree"]).exists() else ""
        if not feedback and state.get("built") and state["built"] == head:
            say(f"  [{state['name']}] already built and checked at {head[:12]}: continuing with review and ship", quiet)
        elif not build_feature(root, conf, state, task, feedback, runner, model, attempts, timeout, quiet):
            return {"status": state["status"], "message": state.get("note", ""), "pr_url": state.get("pr_url")}
        over = budget_problem(root, conf, state)
        if over:
            return stop("over-budget", over)
        outcome = ship_feature(root, conf, state["name"], merge=merge, quiet=quiet)
        state = load_state(root, state["name"]) or state
        status = outcome["status"]
        if status == "blocked-conflict" and conflicts < max_conflicts:
            # Someone else merged first. That is not the implementer's mistake: no review cycle is spent.
            conflicts += 1
            state["conflicts"] = conflicts
            feedback = start_conflict_merge(root, conf, state)
            if feedback:
                state["feedback_source"] = "conflict"
                save_state(root, state["name"], state)
                say(f"  [{state['name']}] conflict with {state['base']}: the implementer resolves it ({conflicts} of {max_conflicts})", quiet)
                continue
            return outcome
        if cycle >= cycles:
            return outcome
        if status == "review-failed":
            feedback = "A reviewer rejected the previous version. Fix every blocker and major finding:\n\n" + outcome["message"]
            state["feedback_source"] = "review"
        elif status == "ci-failed" and is_on(conf, "ci_fix"):
            log = ci_failure_log(root, state)
            feedback = ("The pull request's CI failed. Reproduce the failure locally, fix the cause and keep every local "
                        "gate green.\n\n" + outcome["message"] + (f"\n\nFailed CI steps (log tail):\n```\n{log}\n```" if log else ""))
            state["feedback_source"] = "ci"
        elif status == "gates-failed":
            feedback = ("After syncing with the latest base branch, the gates fail. Fix the integration:\n\n" + outcome["message"])
            state["feedback_source"] = "gates"
        else:
            return outcome
        save_state(root, state["name"], state)
        say(f"  [{state['name']}] {status}: back to the implementer, cycle {cycle} of {cycles}", quiet)
        cycle += 1


CONFLICT_NOTE = """Another change was merged into {base} while you worked, and it conflicts with your branch.
The factory has started merging the latest {base} into your branch. The merge is in progress, with conflict markers in:

{files}

Resolve every conflict so that both changes keep working (theirs is already delivered and verified), remove every
conflict marker, run the project checks, then finish the merge with: git add <files> and git commit --no-edit
Do not abort the merge, do not rebase, do not discard the other change."""


def start_conflict_merge(root, conf, state):
    """Merge the latest base into the feature branch and leave the conflicts for the implementer. '' if not possible."""
    worktree = Path(state["worktree"])
    if not worktree.exists() or is_dirty(worktree):
        return ""
    bref = base_ref(root, conf, state["base"])
    merged = git("merge", "--no-ff", "--no-edit", bref, cwd=worktree)
    state["sync"] = "merge"
    save_state(root, state["name"], state)
    if merged.returncode == 0:  # it merged cleanly this time: nothing to resolve, gates run again
        return f"The latest {state['base']} was merged into your branch. Make sure everything still works together."
    files = git("diff", "--name-only", "--diff-filter=U", cwd=worktree).stdout.split()
    if not files:
        git("merge", "--abort", cwd=worktree)
        return ""
    log_run(root, {"kind": "conflict", "feature": state["name"], "files": len(files)})
    return CONFLICT_NOTE.format(base=state["base"], files="\n".join(f"- {f}" for f in files))


PLAN_REVIEW_PROMPT = """You are the plan reviewer in an automated software factory. Approve or reject the plan below.
You cannot edit files. Do not try to.

Approve only if all of these hold:
1. Every requirement of the task maps to at least one spec, and every spec is observable and has a verification.
2. Tasks are vertical slices in a sensible order, each small enough for one pull request.
3. There are no open product questions, and nothing touches auth, permissions, payments, data migrations or deletion,
   public API contracts, security or infrastructure.
4. Nothing in the plan is outside the task.

Report your findings briefly. Finish with exactly one last line: VERDICT: PASS, VERDICT: FAIL or VERDICT: NEEDS_HUMAN
"""


def review_plan(root, conf, state, task, quiet=False):
    """An agent approves a low-risk plan instead of you (plan_approval = agent). Returns the approval label or None."""
    worktree = Path(state["worktree"])
    doc = worktree / state["plan"]["doc"]
    if not doc.exists():
        return None
    folder = run_dir(root, state["name"])
    label = stamp()
    prompt_file = folder / f"{label}-plan-review.prompt.md"
    prompt_file.write_text(PLAN_REVIEW_PROMPT + f"\n## Task\n\n{task.strip()[:8000]}\n\n## Plan\n\n{doc.read_text()[:30000]}\n")
    runner, model, _ = resolve(root, conf, "review")
    say(f"  [{state['name']}] plan review with runner '{runner}'", quiet)
    code, output, seconds, _ = run_logged(build_command(root, conf, runner, model, prompt_file), worktree,
                                          folder / f"{label}-plan-review.md", int(cv(conf, "timeout")), True)
    text, cost, tokens = parse_usage(output)
    verdict = parse_verdict(text) if code == 0 else "NEEDS_HUMAN"
    down = unavailable(text) if not re.search(r"^\s*VERDICT:", text, re.M) else ""
    if down:
        verdict = "UNAVAILABLE"
    log_run(root, {"kind": "review", "feature": state["name"], "runner": runner, "model": model, "rc": code,
                   "seconds": seconds, "verdict": verdict, "cost": cost, "tokens": tokens, "stage": "plan"})
    state["plan_review"] = {"verdict": verdict, "text": text[-3000:], "runner": runner, "unavailable": down}
    save_state(root, state["name"], state)
    return f"agent ({runner})" if verdict == "PASS" else None


def record_delivery(root, conf, name, outcome, start, quiet=False):
    """One summary record per delivery, then the scorers. Scoring never changes the outcome."""
    state = load_state(root, name) or {"name": name}
    if outcome["status"] == "plan-review":
        return
    if state.get("worktree") and Path(state["worktree"]).exists() and not (run_dir(root, name) / "final.diff").exists():
        try:
            snapshot_diff(root, state, base_ref(root, conf, state["base"]))
        except FactoryError:
            pass
    minutes, cost = feature_spend(root, state) if state.get("started_epoch") else (0.0, 0.0)
    implements = [r for r in read_jsonl(runs_log(root))
                  if r.get("feature") == name and r.get("kind") == "implement" and r.get("epoch", 0) >= state.get("started_epoch", 0)]
    log_run(root, {
        "kind": "feature", "feature": name, "status": outcome["status"], "merged": outcome["status"] == "merged",
        "attempts": len(implements), "review_cycles": state.get("review_cycles", 0), "seconds": wait_seconds(start),
        "agent_minutes": round(minutes, 1), "cost": round(cost, 4) if cost else None,
        "red": (state.get("red") or {}).get("status"), "plan": (state.get("plan") or {}).get("size"),
        "base_sha": state.get("base_sha"),
    })
    try:
        from .backlog import render_board
        render_board(root)
    except Exception:
        pass
    try:
        from .measure import run_scorers
        if implements:  # nothing was built (planning failed, setup failed): nothing to grade
            run_scorers(root, conf, state, outcome["status"], quiet=quiet)
    except Exception as error:  # scoring is advisory
        say(f"  [{name}] scoring skipped: {type(error).__name__}: {error}", quiet)


# ---------------------------------------------------------------- commands

def read_task(args, state=None):
    if getattr(args, "prompt_file", None):
        return Path(args.prompt_file).expanduser().read_text()
    if getattr(args, "prompt", None):
        return args.prompt
    if state and state.get("task"):
        return state["task"]
    raise FactoryError("give the task with --prompt TEXT or --prompt-file FILE")


def cmd_feature(args):
    root = main_root(args.project)
    conf = read_conf(root)
    state = create_feature(root, conf, args.name, base=args.base, setup=not args.no_setup)
    print(f"Feature '{state['name']}' ready.\n  branch:   {state['branch']} (from {state['base']})\n  worktree: {state['worktree']}")
    print(f"\nWork in it by hand:  cd {state['worktree']}  and open your runtime there")
    print(f"Or automate it:      factory go {state['name']} --prompt \"...\"")


def cmd_run(args):
    root = main_root(args.project)
    conf = read_conf(root)
    existing = load_state(root, slugify(args.name))
    task = read_task(args, existing)
    state = create_feature(root, conf, args.name, task=task)
    state["task"] = task
    ok = build_feature(root, conf, state, task, runner=args.runner, model=args.model, attempts=args.attempts,
                       timeout=args.timeout, quiet=args.quiet)
    print(f"\n{state['name']}: {state['status']}" + (f" ({state.get('note')})" if state.get("note") else ""))
    if ok:
        print(f"Next: factory ship {state['name']}")
    raise SystemExit(0 if ok else 1)


def cmd_review(args):
    root = main_root(args.project)
    conf = read_conf(root)
    state = require_state(root, args.name)
    bref = base_ref(root, conf, state["base"])
    ok, results = run_gates(Path(state["worktree"]), conf)
    review = review_feature(root, conf, state, bref, results, high=args.high, runner=args.runner, model=args.model)
    print(review["text"].strip())
    print(f"\nVerdict: {review['verdict']}")
    raise SystemExit(0 if review["verdict"] == "PASS" else 2)


EXIT_OK = {"merged", "pr-open", "ready"}
EXIT_HUMAN = {"needs-human", "blocked-conflict", "blocked", "plan-review", "over-budget", "acceptance-failed",
              "worktree-broken", "runner-unavailable"}


def report(outcome):
    print(f"\nResult: {outcome['status']}")
    if outcome.get("message"):
        print(outcome["message"][:2000])
    if outcome.get("pr_url"):
        print(f"PR: {outcome['pr_url']}")
    if outcome["status"] in EXIT_OK:
        raise SystemExit(0)
    raise SystemExit(2 if outcome["status"] in EXIT_HUMAN else 1)


def ship_resolving(root, conf, name, merge=True, quiet=False):
    """Ship, and when the branch conflicts with its base, let the fix runner resolve it, as the delivery loop does.

    Someone merging another PR (the trust gate asks you to) is the usual reason: that must not turn into a manual
    merge."""
    outcome = ship_feature(root, conf, name, merge=merge, quiet=quiet)
    tries, limit = 0, int(cv(conf, "conflict_retries") or 0)
    while outcome["status"] == "blocked-conflict" and tries < limit:
        tries += 1
        state = load_state(root, slugify(name))
        feedback = start_conflict_merge(root, conf, state)
        if not feedback:
            break
        state["feedback_source"] = "conflict"
        state["conflicts"] = state.get("conflicts", 0) + 1
        save_state(root, state["name"], state)
        say(f"  [{state['name']}] conflict with {state['base']}: the fix runner resolves it ({tries} of {limit})", quiet)
        if not build_feature(root, conf, state, state.get("task") or "", feedback, quiet=quiet):
            state = load_state(root, state["name"]) or state
            return {"status": state["status"], "message": state.get("note", ""), "pr_url": state.get("pr_url")}
        outcome = ship_feature(root, conf, name, merge=merge, quiet=quiet)
    return outcome


def _reconcile_queue(root):
    try:
        from .queue import reconcile
        reconcile(root)
    except Exception:  # the queue is bookkeeping: never let it hide a delivery result
        pass


def cmd_ship(args):
    root = main_root(args.project)
    conf = read_conf(root)
    if args.no_resolve:
        outcome = ship_feature(root, conf, args.name, merge=not args.no_merge)
    else:
        outcome = ship_resolving(root, conf, args.name, merge=not args.no_merge)
    _reconcile_queue(root)
    report(outcome)


def cmd_go(args):
    root = main_root(args.project)
    conf = read_conf(root)
    existing = load_state(root, slugify(args.name))
    task = read_task(args, existing)
    outcome = deliver(root, conf, args.name, task, merge=not args.no_merge, runner=args.runner, model=args.model,
                      attempts=args.attempts, timeout=args.timeout, quiet=args.quiet, base=args.base)
    _reconcile_queue(root)
    report(outcome)


def cmd_approve(args):
    root = main_root(args.project)
    conf = read_conf(root)
    state = require_state(root, args.name)
    if not state.get("plan"):
        raise FactoryError(f"'{state['name']}' has no plan to approve")
    worktree = Path(state["worktree"])
    doc = state["plan"]["doc"]
    if git("status", "--porcelain", "--", doc, cwd=worktree).stdout.strip():
        git("add", "--", doc, cwd=worktree)
        git("commit", "-q", "-m", f"docs(odd): approve plan {state['name']}", cwd=worktree, check=True)
    if is_dirty(worktree):
        raise FactoryError(f"the worktree has other uncommitted changes. Commit or discard them first: {worktree}")
    state.update(plan_approved="human", status="approved", note="plan approved")
    save_state(root, state["name"], state)
    print(f"Plan for '{state['name']}' approved.")
    if args.run:
        outcome = deliver(root, conf, state["name"], state["task"], merge=not args.no_merge, quiet=args.quiet)
        _reconcile_queue(root)
        report(outcome)
    _reconcile_queue(root)
    print(f"Next: factory go {state['name']}")


def cmd_status(args):
    root = main_root(args.project)
    states = all_states(root)
    if not states:
        print("No features yet. Start one with: factory feature NAME")
    for s in states:
        print(f"{s['name']:<32} {s['status']:<16} {s['branch']}" + (f"  {s['pr_url']}" if s.get("pr_url") else ""))
        if s.get("note") and s["status"] not in ("merged", "created"):
            print(f"    {s['note'].splitlines()[0][:110]}")
    from .queue import list_items
    items = list_items(root)
    if items:
        print("\nQueue:")
        for item in items:
            print(f"  {item['id']:<34} {item['status']:<10} {item.get('result', '')}")


def cmd_abort(args):
    root = main_root(args.project)
    conf = read_conf(root)
    state = require_state(root, args.name)
    cleanup_feature(root, conf, state, delete_remote=args.remote)
    state["status"] = "abandoned"
    save_state(root, state["name"], state)
    print(f"Feature '{state['name']}' removed (worktree and local branch).")


def cmd_prune(args):
    root = main_root(args.project)
    conf = read_conf(root)
    removed = 0
    for state in all_states(root):
        if state["status"] in ("merged", "abandoned"):
            if Path(state["worktree"]).exists() or rev_exists(f"refs/heads/{state['branch']}", root):
                cleanup_feature(root, conf, state)
                removed += 1
    git("worktree", "prune", cwd=root)
    cutoff = time.time() - float(cv(conf, "board_days") or 2) * 86400
    for state in all_states(root):
        if state["status"] in ("merged", "abandoned") and board.read(root, state["name"]).get("epoch", 0) < cutoff:
            board.remove(root, state["name"])
    print(f"Pruned {removed} finished feature(s).")


def refresh_prs(root):
    """Features waiting in review: if you merged (or closed) their PR on GitHub, record it."""
    if not has("gh"):
        return 0
    changed = 0
    for state in all_states(root):
        if state.get("status") not in ("pr-open", "needs-human") or not state.get("pr_url"):
            continue
        res = run(["gh", "pr", "view", state["pr_url"], "--json", "state"], cwd=root)
        if res.returncode != 0:
            continue
        try:
            pr_state = str(json.loads(res.stdout or "{}").get("state", "")).upper()
        except ValueError:
            continue
        if pr_state == "MERGED":
            state.update(status="merged", note="PR merged by you")
            acceptance.mark_merged(root, state["name"])
        elif pr_state == "CLOSED":
            state.update(status="abandoned", note="PR closed without merging")
        else:
            continue
        save_state(root, state["name"], state)
        changed += 1
    return changed


def cmd_shared_board(args):
    root = main_root(args.project)
    print(board.board_text(root, read_conf(root)))
