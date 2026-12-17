"""Benchmarks: replay past deliveries under several model configurations and compare them.

A task is a delivery made replayable: its prompt, the commit it started from and its sealed acceptance suite. A suite
lists tasks and configurations (factory.project.conf overrides, such as another implementer model). Each trial runs
one task under one configuration in its own worktree at that commit, is graded by the sealed suite, and leaves
nothing behind: no push, no PR, no merge, no board or lessons, no project telemetry.

Definitions live in the project (.factory/bench/<suite>/), results next to the sealed suites
(~/.factory/bench/<project-key>/<suite>/<run>/), so agents working in the project never read the results.
"""
import re
from pathlib import Path

from . import acceptance, work
from .common import DEFAULTS, FactoryError, factory_home, fdir, git, load_state, main_root, read_conf, slugify

HEX40 = re.compile(r"^[0-9a-f]{40}$")
KNOWN_KEYS = set(DEFAULTS) | set(work.COMMAND_GATE_KEYS)
TASK_KEYS = ("base_sha", "acceptance", "plan_doc", "plan_sha", "title", "source")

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


ACTIONS = {"candidates": cmd_candidates, "new": cmd_new, "add": cmd_add}


def cmd_bench(args):
    root = main_root(args.project)
    conf = read_conf(root)
    if args.action != "candidates" and not args.suite:
        raise FactoryError(f"factory bench {args.action} needs a suite name")
    raise SystemExit(ACTIONS[args.action](root, conf, args))
