"""Benchmarks: replay past deliveries under several model configurations and compare them.

A task is a delivery made replayable: its prompt, the commit it started from and its sealed acceptance suite. A suite
lists tasks and configurations (factory.project.conf overrides, such as another implementer model). Each trial runs
one task under one configuration in its own worktree at that commit, is graded by the sealed suite, and leaves
nothing behind: no push, no PR, no merge, no board or lessons, no project telemetry.

Definitions live in the project (.factory/bench/<suite>/), results next to the sealed suites
(~/.factory/bench/<project-key>/<suite>/<run>/), so agents working in the project never read the results.
"""
import re
import shutil
import time
from pathlib import Path

from . import acceptance, measure, work
from .common import (
    DEFAULTS, FactoryError, cv, factory_home, fdir, git, load_state, main_root, now, read_conf, read_json, read_jsonl,
    run, runs_log, save_state, say, set_sink, slugify, stamp, tail, write_json,
)

HEX40 = re.compile(r"^[0-9a-f]{40}$")
KNOWN_KEYS = set(DEFAULTS) | set(work.COMMAND_GATE_KEYS)
TASK_KEYS = ("base_sha", "acceptance", "plan_doc", "plan_sha", "title", "source")
# Fair context for every trial: nothing that depends on what happened after the replayed delivery.
FORCED = {"board": "off", "lessons_max": "0", "acceptance_regression": "off", "scoring": "off"}
BUILD_KINDS = ("plan", "implement", "verify")

SUITE_TEMPLATE = """# Benchmark suite. Guide: docs/10-benchmarks.md in the factory kit.
name = {name}
description =
# reuse: each trial gets the delivery's approved plan, so only the implementation is measured.
# fresh: the planner runs in every trial and is measured with it.
plan = reuse
trials = 1
tasks =
# One line per configuration. Any factory.project.conf key can be overridden; the rest stays as configured.
# config: deepseek | runner_implement=pi | model_implement=deepseek-v4-flash
# config: sonnet | runner_implement=claude | model_implement=claude-sonnet-5-5
# Optional reviewers. Each one reviews every finished trial; the sealed suite is the ground truth.
# reviewer: haiku | runner_review=claude-review | model_review=claude-haiku-5-5
# reviewer: glm | runner_review=pi-review | model_review=glm-5.3-flash
"""


# ---------------------------------------------------------------- locations

def suites_root(root):
    return fdir(root) / "bench"


def suite_path(root, name):
    return suites_root(root) / slugify(name)


def results_root(root, name):
    return factory_home() / "bench" / acceptance.project_key(root) / slugify(name)


# ---------------------------------------------------------------- definitions

def parse_overrides(spec, where):
    """'name | key=value | key=value' -> (name, {key: value})."""
    parts = [p.strip() for p in spec.split("|")]
    name = parts[0]
    if not name or slugify(name) != name:
        raise FactoryError(f"{where}: the name '{name}' must be lowercase letters, digits and dashes")
    values = {}
    for part in parts[1:]:
        if not part:
            continue
        if "=" not in part:
            raise FactoryError(f"{where}: '{part}' is not key=value")
        key, value = (x.strip() for x in part.split("=", 1))
        if key not in KNOWN_KEYS:
            raise FactoryError(f"{where}: unknown config key '{key}'")
        values[key] = value
    return name, values


def load_suite_def(root, name):
    folder = suite_path(root, name)
    path = folder / "suite.conf"
    if not path.exists():
        raise FactoryError(f"no benchmark suite '{name}'. Create it with: factory bench new {name}")
    suite = {"name": slugify(name), "dir": folder, "description": "", "plan": "reuse", "trials": "1",
             "tasks": [], "configs": [], "reviewers": []}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        where = f"{path.name} line {number}"
        if line.startswith(("config:", "reviewer:")):
            kind, spec = line.split(":", 1)
            entry = parse_overrides(spec, where)
            bucket = suite["configs"] if kind == "config" else suite["reviewers"]
            if any(existing[0] == entry[0] for existing in bucket):
                raise FactoryError(f"{where}: {kind} '{entry[0]}' is declared twice")
            bucket.append(entry)
        elif "=" in line:
            key, value = (x.strip() for x in line.split("=", 1))
            if key == "tasks":
                suite["tasks"] = [slugify(t) for t in re.split(r"[,\s]+", value) if t.strip()]
            elif key in ("name", "description", "plan", "trials"):
                suite[key] = value
            else:
                raise FactoryError(f"{where}: unknown key '{key}'")
        else:
            raise FactoryError(f"{where}: expected 'key = value', 'config: ...' or 'reviewer: ...'")
    if suite["plan"] not in ("reuse", "fresh"):
        raise FactoryError(f"{path}: plan must be reuse or fresh, not '{suite['plan']}'")
    try:
        suite["trials"] = int(suite["trials"])
    except ValueError:
        raise FactoryError(f"{path}: trials must be a whole number")
    if suite["trials"] < 1:
        raise FactoryError(f"{path}: trials must be at least 1")
    return suite


def load_task(suite, slug):
    path = suite["dir"] / "tasks" / f"{slug}.md"
    if not path.exists():
        raise FactoryError(f"suite '{suite['name']}' lists task '{slug}' but {path} does not exist")
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if not match:
        raise FactoryError(f"{path}: missing the --- front matter block")
    task = {"slug": slug, "path": path, "prompt": match.group(2).strip()}
    for raw in match.group(1).splitlines():
        if ":" in raw and not raw.strip().startswith("#"):
            key, value = (x.strip() for x in raw.split(":", 1))
            if key in TASK_KEYS:
                task[key] = value
    problems = []
    if not HEX40.match(task.get("base_sha", "")):
        problems.append("base_sha must be a full 40-character commit SHA")
    if not task.get("acceptance"):
        problems.append("acceptance must name the sealed suite of the delivery")
    if bool(task.get("plan_doc")) != bool(task.get("plan_sha")):
        problems.append("plan_doc and plan_sha go together")
    if task.get("plan_sha") and not HEX40.match(task["plan_sha"]):
        problems.append("plan_sha must be a full 40-character commit SHA")
    if not task["prompt"]:
        problems.append("the task prompt (the text after the front matter) is empty")
    if problems:
        raise FactoryError(f"{path}: " + "; ".join(problems))
    task.setdefault("title", slug)
    return task


def check_task(root, task):
    """Problems that only show against the repository and the sealed store."""
    problems = []
    for key in ("base_sha", "plan_sha"):
        sha = task.get(key)
        if sha and git("cat-file", "-e", f"{sha}^{{commit}}", cwd=root).returncode != 0:
            problems.append(f"{key} {sha[:12]} is not a commit in this repository (fetch it first)")
    meta = acceptance.load_suite(root, task["acceptance"])
    if not meta or meta.get("status") not in ("active", "merged"):
        state = meta.get("status") if meta else "missing"
        problems.append(f"sealed suite '{task['acceptance']}' is {state}; only active or merged suites can grade a trial")
    return problems


# ---------------------------------------------------------------- tasks from past deliveries

def merge_of(root, conf, feature):
    """(first parent, second parent) of the merge commit that brought feat/<feature> into the integration branch."""
    branch = f"feat/{slugify(feature)}"
    target = work.default_base(conf)
    try:
        ref = work.base_ref(root, conf, target)
    except FactoryError:
        ref = target
    pattern = re.compile(rf"(^|[\s/]){re.escape(branch)}($|\s)")
    out = git("log", "--merges", "--format=%H %P%x09%s", ref, cwd=root).stdout
    for line in out.splitlines():
        shas, _, subject = line.partition("\t")
        parts = shas.split()
        if len(parts) >= 3 and pattern.search(subject):
            return parts[1], parts[2]
    return None


def plan_commit(root, base, head, doc):
    """The last commit of the leading run of commits that only touch the plan document: the approved plan."""
    found = None
    for sha in git("rev-list", "--reverse", "--first-parent", f"{base}..{head}", cwd=root).stdout.split():
        files = git("diff-tree", "--no-commit-id", "--name-only", "-r", sha, cwd=root).stdout.split()
        if files != [doc]:
            break
        found = sha
    return found


def delivered_prompt(root, feature, state):
    if (state or {}).get("task", "").strip():
        return state["task"].strip()
    folder = fdir(root) / "runs" / slugify(feature)
    for path in sorted(folder.glob("*-implement.prompt.md")) if folder.exists() else []:
        match = re.search(r"\n## Task\n\n(.*?)\n\n## Rules for this automated run", path.read_text(errors="replace"), re.S)
        if match:
            return match.group(1).strip()
    return ""


def origin(root, conf, feature):
    """Everything needed to replay a delivery. Missing pieces are reported in 'problems'."""
    slug = slugify(feature)
    meta = acceptance.load_suite(root, slug) or {}
    state = load_state(root, slug) or {}
    found = {"feature": slug, "title": state.get("title") or slug, "problems": [], "how": "recorded"}
    if meta.get("status") not in ("active", "merged"):
        found["problems"].append(f"no usable sealed suite ({meta.get('status') or 'none'})")
    merged = merge_of(root, conf, slug)
    base = meta.get("base_sha") or state.get("base_sha")
    if not base and merged:
        base = git("merge-base", merged[0], merged[1], cwd=root).stdout.strip() or None
        found["how"] = "recovered from the merge commit"
    if not base:
        found["problems"].append("base commit unknown (no record and no merge commit found); set base_sha by hand")
    found["base_sha"] = base
    found["head_sha"] = merged[1] if merged else None
    doc = f"odd/tasks/{slug}.md"
    found["plan_doc"], found["plan_sha"] = None, None
    if base and found["head_sha"]:
        sha = plan_commit(root, base, found["head_sha"], doc)
        if sha:
            found["plan_doc"], found["plan_sha"] = doc, sha
    found["prompt"] = delivered_prompt(root, slug, state)
    if not found["prompt"]:
        found["problems"].append("task prompt not found (no feature state and no implement prompt in .factory/runs)")
    return found


def task_text(found):
    lines = ["---", f"title: {found['title']}", f"base_sha: {found['base_sha']}", f"acceptance: {found['feature']}"]
    if found["plan_sha"]:
        lines += [f"plan_doc: {found['plan_doc']}", f"plan_sha: {found['plan_sha']}"]
    source = f"delivery {found['feature']}"
    if found["head_sha"]:
        source += f", merged at {found['head_sha'][:12]}"
    if found["how"] != "recorded":
        source += f", base {found['how']}"
    lines += [f"source: {source}", "---", found["prompt"], ""]
    return "\n".join(lines)


def set_tasks_line(path, tasks):
    text = path.read_text(encoding="utf-8")
    line = "tasks = " + ", ".join(tasks)
    if re.search(r"^tasks\s*=.*$", text, re.M):
        text = re.sub(r"^tasks\s*=.*$", lambda m: line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    path.write_text(text, encoding="utf-8")


def candidates(root, conf):
    rows = []
    for meta in acceptance.all_suites(root):
        if meta.get("status") in ("active", "merged"):
            rows.append(origin(root, conf, meta["name"]))
    return rows


# ---------------------------------------------------------------- trials

def effective_conf(conf, overrides):
    merged = dict(conf)
    merged.update(overrides)
    merged.update(FORCED)
    return merged


def spend(rows, kinds):
    minutes = sum(r.get("seconds") or 0 for r in rows if r.get("kind") in kinds) / 60
    costs = [r["cost"] for r in rows if r.get("kind") in kinds and isinstance(r.get("cost"), (int, float))]
    tokens = [r["tokens"] for r in rows if r.get("kind") in kinds and isinstance(r.get("tokens"), (int, float))]
    return round(minutes, 2), (round(sum(costs), 4) if costs else None), (sum(tokens) if tokens else None)


def trial_rows(root, name):
    return [r for r in read_jsonl(runs_log(root)) if r.get("feature") == name]


def remove_trial(root, path, branch):
    if Path(path).exists():
        git("worktree", "remove", "--force", str(path), cwd=root)
        shutil.rmtree(path, ignore_errors=True)
    git("worktree", "prune", cwd=root)
    git("branch", "-D", branch, cwd=root)
    for parent in (Path(path).parent, Path(path).parent.parent):
        try:
            parent.rmdir()
        except OSError:
            pass


def reuse_plan(root, state, task):
    """Commit the delivery's approved plan into the trial, as the planner would have."""
    content = git("show", f"{task['plan_sha']}:{task['plan_doc']}", cwd=root)
    if content.returncode != 0:
        return False
    worktree = Path(state["worktree"])
    doc = f"odd/tasks/{state['name']}.md"
    (worktree / doc).parent.mkdir(parents=True, exist_ok=True)
    (worktree / doc).write_text(content.stdout)
    git("add", doc, cwd=worktree)
    committed = git("commit", "-q", "-m", f"docs(odd): plan {state['name']}", cwd=worktree)
    if committed.returncode != 0:
        return False
    state["plan"] = {"size": "reused", "risk": "reused", "doc": doc}
    return True


def run_reviews(root, base_conf, trial_conf, state, reviewers, solved, quiet):
    """Every reviewer reviews the same committed result. A reviewer that changes it is caught and undone."""
    worktree = Path(state["worktree"])
    head = git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
    results = state.get("gates") or work.run_gates(worktree, trial_conf)[1]
    reviews = []
    for name, overrides in reviewers:
        conf = effective_conf(base_conf, overrides)
        review = work.review_feature(root, conf, state, state["base"], results, runner=cv(conf, "runner_review"),
                                     model=cv(conf, "model_review"), quiet=quiet)
        tampered = git("rev-parse", "HEAD", cwd=worktree).stdout.strip() != head or work.is_dirty(worktree)
        if tampered:
            git("reset", "-q", "--hard", head, cwd=worktree)
            git("clean", "-fdq", cwd=worktree)
        verdict = review["verdict"]
        row = ([r for r in trial_rows(root, state["name"]) if r.get("kind") == "review"] or [{}])[-1]
        reviews.append({
            "reviewer": name, "verdict": verdict, "tampered": tampered,
            "agree": ((verdict == "PASS") == solved) if verdict in ("PASS", "FAIL") else None,
            "minutes": round((row.get("seconds") or 0) / 60, 2), "cost": row.get("cost"), "tokens": row.get("tokens"),
        })
        say(f"  [{state['name']}] reviewer {name}: {verdict}" + (" (it changed the code: undone)" if tampered else ""), quiet)
    return reviews


def run_trial(root, base_conf, suite, task, config, number, reviewers, score, quiet):
    cname, overrides = config
    conf = effective_conf(base_conf, overrides)
    name = slugify(f"{task['slug']}-{cname}-{number}")
    branch = f"bench/{suite['name']}/{task['slug']}/{cname}/{number}"
    path = work.worktrees_root(root, conf) / ".bench" / f"{suite['name']}-{cname}-{number}" / task["slug"]
    record = {"task": task["slug"], "config": cname, "trial": number, "name": name, "base_sha": task["base_sha"],
              "status": "error", "solved": None, "attempts": 0, "plan": None, "acceptance": None, "reviews": [],
              "started": now()}
    remove_trial(root, path, branch)
    path.parent.mkdir(parents=True, exist_ok=True)
    added = git("worktree", "add", "-q", "-b", branch, str(path), task["base_sha"], cwd=root)
    if added.returncode != 0:
        record["note"] = "could not create the trial worktree: " + added.stderr.strip()
        return record
    try:
        setup = cv(conf, "setup")
        if setup:
            res = run(setup, cwd=path)
            if res.returncode != 0:
                record["note"] = f"setup failed ({setup}): " + tail(res.stdout + res.stderr, 5)
                return record
        state = {
            "name": name, "title": task.get("title") or task["slug"], "branch": branch, "base": task["base_sha"],
            "base_sha": task["base_sha"], "worktree": str(path), "status": "created", "created": now(),
            "task": task["prompt"], "bench": True, "acceptance_suite": task["acceptance"],
            "started_epoch": round(time.time(), 1),
        }
        if suite["plan"] == "reuse" and task.get("plan_sha"):
            if not reuse_plan(root, state, task):
                record["note"] = "could not commit the reused plan into the trial"
                return record
            record["plan"] = "reused"
        elif suite["plan"] == "fresh":
            planned = work.plan_feature(root, conf, state, task["prompt"], quiet)
            record["plan"] = "fresh"
            if planned["ok"]:
                state["plan"] = {k: planned[k] for k in ("size", "risk", "doc")}
        save_state(root, name, state)
        if suite["plan"] == "fresh" and not state.get("plan"):
            state.update(status="failed", note="planning failed")
            ok = False
        else:
            ok = work.build_feature(root, conf, state, task["prompt"], quiet=quiet)
        state = load_state(root, name) or state
        own = (state.get("acceptance") or {}).get("own")
        solved = bool(ok and own == "pass")
        diff = git("diff", f"{task['base_sha']}...HEAD", cwd=path).stdout
        folder = work.run_dir(root, name)
        (folder / "final.diff").write_text(diff)
        stat = git("diff", "--shortstat", f"{task['base_sha']}...HEAD", cwd=path).stdout.strip()
        record.update(status=state.get("status"), note=state.get("note", ""), solved=solved, acceptance=own,
                      attempts=state.get("attempts", 0), diff=stat)
        if reviewers and work.commits_ahead(path, task["base_sha"]) > (1 if record["plan"] == "reused" else 0):
            record["reviews"] = run_reviews(root, base_conf, conf, state, reviewers, solved, quiet)
        if score:
            scores = measure.run_scorers(root, conf, state, state.get("status", ""), force=True, quiet=quiet)
            record["scores"] = {s["scorer"]: s.get("score") for s in scores}
        minutes, cost, tokens = spend(trial_rows(root, name), BUILD_KINDS)
        record.update(minutes=minutes, cost=cost, tokens=tokens,
                      total_minutes=spend(trial_rows(root, name), BUILD_KINDS + ("review", "score"))[0])
        return record
    finally:
        record["finished"] = now()
        remove_trial(root, path, branch)


def matrix(suite, configs, trials):
    """Trial by trial, then task by task, then configuration: a budget stop leaves comparable rows."""
    return [(task, config, n) for n in range(1, trials + 1) for task in suite["tasks"] for config in configs]


def history_minutes(root):
    rows = [r for r in read_jsonl(fdir(root) / "runs.jsonl") if r.get("kind") == "feature" and r.get("agent_minutes")]
    return (sum(r["agent_minutes"] for r in rows) / len(rows), len(rows)) if rows else (None, 0)


def cmd_run(root, conf, args):
    suite = load_suite_def(root, args.suite)
    if not suite["configs"]:
        raise FactoryError(f"suite '{suite['name']}' has no config: lines. Add at least one to {suite['dir'] / 'suite.conf'}")
    if not suite["tasks"]:
        raise FactoryError(f"suite '{suite['name']}' has no tasks. Add some with: factory bench add {suite['name']} FEATURE")
    configs = suite["configs"]
    if args.config:
        wanted = [c.strip() for c in args.config.split(",") if c.strip()]
        unknown = [c for c in wanted if c not in {name for name, _ in configs}]
        if unknown:
            raise FactoryError(f"unknown config(s): {', '.join(unknown)}. Defined: {', '.join(n for n, _ in configs)}")
        configs = [c for c in configs if c[0] in wanted]
    tasks = {slug: load_task(suite, slug) for slug in suite["tasks"]}
    problems = [f"{slug}: {p}" for slug, task in tasks.items() for p in check_task(root, task)]
    if problems:
        raise FactoryError("the suite cannot run:\n  " + "\n  ".join(problems))
    trials = args.trials or suite["trials"] or int(cv(conf, "bench_trials") or 1)
    plan = matrix(suite, configs, trials)
    budget = float(cv(conf, "bench_max_minutes") or 0)
    mean, seen = history_minutes(root)
    estimate = (f"about {mean * len(plan):.0f} agent minutes (mean of {seen} past deliveries), plus reviews"
                if mean else "no history to estimate from")
    print(f"Suite '{suite['name']}': {len(suite['tasks'])} task(s) x {len(configs)} config(s) x {trials} = {len(plan)} trial(s).")
    print(f"Reviewers per trial: {', '.join(n for n, _ in suite['reviewers']) or 'none'}. Plan: {suite['plan']}. "
          f"Budget: {budget:g} agent minutes (bench_max_minutes). Estimate: {estimate}.")
    if args.dry_run:
        for task, (cname, overrides), n in plan:
            shown = ", ".join(f"{k}={v}" for k, v in overrides.items()) or "project defaults"
            print(f"  trial {n}  {task:<24} {cname:<14} {shown}")
        return 0
    out = results_root(root, suite["name"]) / stamp()
    suffix = 1
    while out.exists():
        suffix += 1
        out = out.with_name(f"{out.name.split('.')[0]}.{suffix}")
    out.mkdir(parents=True)
    header = {"suite": suite["name"], "description": suite["description"], "plan": suite["plan"], "trials_per": trials,
              "configs": {n: o for n, o in configs}, "reviewers": {n: o for n, o in suite["reviewers"]},
              "tasks": {slug: {"base_sha": t["base_sha"], "acceptance": t["acceptance"]} for slug, t in tasks.items()},
              "started": now(), "trials": [], "stopped": None}
    write_json(out / "results.json", header)
    spent = 0.0
    set_sink(out)
    try:
        for index, (slug, config, n) in enumerate(plan, 1):
            over = work.budget_problem(root, conf)
            if budget and spent >= budget:
                over = f"bench budget reached: {spent:.0f} of {budget:g} agent minutes"
            if over:
                header["stopped"] = f"{over}; {len(plan) - index + 1} trial(s) not run"
                say(f"Stopped: {header['stopped']}")
                break
            say(f"[{index}/{len(plan)}] {slug} with {config[0]} (trial {n})", args.quiet)
            record = run_trial(root, conf, suite, tasks[slug], config, n, suite["reviewers"], args.score, args.quiet)
            spent += record.get("total_minutes") or 0
            header["trials"].append(record)
            write_json(out / "results.json", header)
            result = "solved" if record["solved"] else ("error: " + record.get("note", "") if record["status"] == "error" else "not solved")
            say(f"  -> {result} ({record.get('attempts', 0)} attempt(s))", args.quiet)
    finally:
        set_sink(None)
        header["finished"] = now()
        write_json(out / "results.json", header)
    print(f"Results: {out / 'results.json'}")
    return 0


# ---------------------------------------------------------------- commands

def cmd_candidates(root, conf, args):
    rows = candidates(root, conf)
    if not rows:
        print("No candidates yet: deliveries need a sealed acceptance suite (acceptance = auto or on).")
        return 0
    print(f"{'feature':<28} {'base':<14} {'plan':<5} ready")
    for row in rows:
        base = (row["base_sha"] or "-")[:12]
        ready = "yes" if not row["problems"] else "no: " + "; ".join(row["problems"])
        print(f"{row['feature']:<28} {base:<14} {'yes' if row['plan_sha'] else 'no':<5} {ready}")
    print("\nAdd them to a suite with: factory bench add SUITE FEATURE [FEATURE...]")
    return 0


def cmd_new(root, conf, args):
    folder = suite_path(root, args.suite)
    if (folder / "suite.conf").exists():
        raise FactoryError(f"suite '{args.suite}' already exists: {folder / 'suite.conf'}")
    (folder / "tasks").mkdir(parents=True, exist_ok=True)
    (folder / "suite.conf").write_text(SUITE_TEMPLATE.format(name=slugify(args.suite)), encoding="utf-8")
    print(f"Created {folder / 'suite.conf'}.")
    print(f"Next: factory bench add {slugify(args.suite)} FEATURE [FEATURE...], then add config: lines.")
    return 0


def cmd_add(root, conf, args):
    if not args.features:
        raise FactoryError("name at least one delivered feature: factory bench add SUITE FEATURE [FEATURE...]")
    suite = load_suite_def(root, args.suite)
    found = [origin(root, conf, f) for f in args.features]
    bad = [f"{f['feature']}: " + "; ".join(f["problems"]) for f in found if f["problems"]]
    if bad:
        raise FactoryError("cannot add:\n  " + "\n  ".join(bad))
    tasks = list(suite["tasks"])
    for item in found:
        path = suite["dir"] / "tasks" / f"{item['feature']}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(task_text(item), encoding="utf-8")
        if item["feature"] not in tasks:
            tasks.append(item["feature"])
        note = "" if item["how"] == "recorded" else f" (base {item['how']})"
        print(f"  {item['feature']}: base {item['base_sha'][:12]}, plan {'yes' if item['plan_sha'] else 'no'}{note}")
    set_tasks_line(suite["dir"] / "suite.conf", tasks)
    print(f"Suite '{suite['name']}' now has {len(tasks)} task(s).")
    return 0


ACTIONS = {"candidates": cmd_candidates, "new": cmd_new, "add": cmd_add, "run": cmd_run}


def cmd_bench(args):
    root = main_root(args.project)
    conf = read_conf(root)
    if args.action != "candidates" and not args.suite:
        raise FactoryError(f"factory bench {args.action} needs a suite name")
    raise SystemExit(ACTIONS[args.action](root, conf, args))
