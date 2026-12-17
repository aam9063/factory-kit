"""From a brief to delivered stories: backlog with epics and user stories, dependencies, and a kanban board.

  factory brief docs/brief.md      an agent turns the brief into odd/backlog.md (epics, stories, acceptance, order)
  factory backlog                  show and validate the backlog
  factory backlog approve          load every story into the queue, with its dependencies (optionally GitHub issues)
  factory autopilot                the orchestrator delivers stories as their dependencies get merged
  factory board                    kanban: To do, Blocked, In progress, In review, Needs you, Done

The board is computed by the factory from its own state (queue items, feature states, PRs), never written by
agents, so a story is only Done when it is really merged into the integration branch.
"""
import html
import json
import re
from pathlib import Path

from .common import FactoryError, all_states, cv, fdir, git, has, is_on, main_root, now, read_conf, run, run_dir, say, stamp, write_json

BACKLOG_FILE = "odd/backlog.md"
COLUMNS = ("To do", "Blocked", "In progress", "In review", "Needs you", "Done")
LABELS = {"To do": "status:todo", "Blocked": "status:blocked", "In progress": "status:in-progress",
          "In review": "status:in-review", "Needs you": "status:needs-you", "Done": "status:done"}
IN_PROGRESS = ("created", "planning", "acceptance", "implementing", "implemented", "approved", "shipping", "running")
NEEDS_YOU = ("needs-human", "plan-review", "blocked-conflict", "over-budget", "failed", "error", "review-failed", "blocked", "ci-failed", "gates-failed", "merge-failed")

BRIEF_PROMPT = """You are the product planner of an automated software factory, running unattended.

Read the brief at {brief}, then the repository (README, AGENTS.md, docs/feature-map.md, the code layout) so the plan
fits what already exists. Turn the brief into a backlog and write it to {backlog}, in exactly the format below.
Do not write code. Do not edit any other file. Do not commit.

## Format

```
# Backlog

One short paragraph: the product goal.

## E1 Epic title
One to three lines: what this epic achieves for users.

### S1 setup: Project foundation | size M | risk low | after: -
As a developer, I want ..., so that ...
Acceptance:
- observable, testable criterion
- ...
Notes: optional technical hints taken from the brief

### S2 coach-login: Coaches log in with email | size S | risk high | after: setup
As a coach, I want ..., so that ...
Acceptance:
- ...

## Open questions
- product decisions the brief does not settle
```

## Rules

- Each story is a vertical slice that one pull request can deliver (roughly 100 to 400 changed lines) and that can
  be verified on its own. Size S, M or L; split every L.
- Story ids S1, S2, ... are unique across the whole backlog. Slugs are short, unique, lowercase kebab-case, in English.
- `after:` lists the slugs that must be merged first, or `-`. Only real dependencies: fewer dependencies let more
  stories run in parallel. No cycles.
- Order stories in the order they should be delivered.
- If the repository has no application code yet, the first story is `setup`: project skeleton, test runner, lint,
  CI, and the commands the factory needs. Every other story depends on it.
- If the brief already defines epics or stories, keep them and their intent; only normalize the format, split
  oversized stories, and add acceptance criteria and dependencies.
- Risk high: auth, permissions, payments, personal data, data migrations or deletion, public APIs, infrastructure,
  or anything that depends on an open question.
- Never invent product decisions: put them under Open questions.
- Write the story text in the language of the brief.

End your final message with: RESULT: DONE
"""


# ---------------------------------------------------------------- parsing

EPIC_RE = re.compile(r"^##\s+(E\d+)\s+(.+?)\s*$")
STORY_RE = re.compile(r"^###\s+(S[\d.]+)\s+([a-z0-9][a-z0-9-]*)\s*:\s*([^|]+?)\s*(?:\|\s*(.*))?$")


SETTLED_RE = re.compile(r"^-\s*(\[x\]|~~|(settled|resolved|decided|answered|answer)\s*[:\-])", re.I)


def settled(line):
    """An open-question bullet that already carries its answer: '- [x] ...', '- ~~...~~', '- Settled: ...'."""
    return bool(SETTLED_RE.match(line.strip()))


def parse(text):
    """Parse odd/backlog.md into {goal, epics: [{id, title, description, stories}], questions, errors, warnings}."""
    epics, questions, errors, warnings = [], [], [], []
    epic = story = None
    section = "goal"
    goal = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if line.startswith("## "):
            story = None
            match = EPIC_RE.match(line)
            if match:
                epic = {"id": match.group(1), "title": match.group(2), "description": [], "stories": []}
                epics.append(epic)
                section = "epic"
            elif "open question" in line.lower():
                epic, section = None, "questions"
            else:  # Settled questions, Decisions, Notes...: kept for people, ignored by the factory
                epic, section = None, "other"
                if not re.search(r"settled|decision|resolved|answered|note", line, re.I):
                    warnings.append(f"line {number}: section '{line[3:].strip()}' is not an epic (## E<n> Title): ignored")
            continue
        if line.startswith("### "):
            match = STORY_RE.match(line)
            if not match or epic is None:
                errors.append(f"line {number}: story heading must be '### S<n> slug: Title | size S | risk low | after: -' inside an epic")
                story = None
                continue
            attrs = {"size": "M", "risk": "low", "after": []}
            for part in (match.group(4) or "").split("|"):
                part = part.strip()
                if not part:
                    continue
                key, _, value = part.replace(":", " ", 1).partition(" ")
                key, value = key.lower(), value.strip()
                if key == "after":
                    attrs["after"] = [d.strip() for d in value.split(",") if d.strip() and d.strip() != "-"]
                elif key in ("size", "risk"):
                    attrs[key] = value.split()[0] if value else attrs[key]
            story = {"id": match.group(1), "slug": match.group(2), "title": match.group(3).strip(), "epic": epic["id"],
                     "body": [], **attrs}
            epic["stories"].append(story)
            section = "story"
            continue
        if section == "questions":
            if line.strip().startswith("-") and line.strip() not in ("-", "- none", "- None") and not settled(line):
                questions.append(line.strip()[1:].strip())
        elif section == "story" and story is not None:
            story["body"].append(line)
        elif section == "epic" and epic is not None:
            epic["description"].append(line)
        elif section == "goal" and line and not line.startswith("#"):
            goal.append(line)
    stories = [s for e in epics for s in e["stories"]]
    for s in stories:
        s["body"] = "\n".join(s["body"]).strip()
    for e in epics:
        e["description"] = "\n".join(e["description"]).strip()
        if not e["stories"]:
            warnings.append(f"epic {e['id']} has no stories")
    slugs = [s["slug"] for s in stories]
    for dup in sorted({x for x in slugs if slugs.count(x) > 1}):
        errors.append(f"duplicate slug: {dup}")
    ids = [s["id"] for s in stories]
    for dup in sorted({x for x in ids if ids.count(x) > 1}):
        errors.append(f"duplicate story id: {dup}")
    known = set(slugs)
    for s in stories:
        for dep in s["after"]:
            if dep not in known:
                errors.append(f"{s['slug']}: depends on unknown story '{dep}'")
        if s["size"].upper() == "L":
            warnings.append(f"{s['slug']} is size L: split it into smaller stories")
        if "acceptance" not in s["body"].lower():
            warnings.append(f"{s['slug']} has no acceptance criteria")
    if not errors and _has_cycle(stories):
        errors.append("dependencies contain a cycle")
    if not stories:
        errors.append("no stories found")
    return {"goal": " ".join(goal).strip(), "epics": epics, "stories": stories, "questions": questions,
            "errors": errors, "warnings": warnings}


def _has_cycle(stories):
    graph = {s["slug"]: s["after"] for s in stories}
    state = {}

    def visit(node):
        if state.get(node) == 1:
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        if any(visit(dep) for dep in graph.get(node, [])):
            return True
        state[node] = 2
        return False

    return any(visit(node) for node in graph)


def story_task(backlog, story):
    epic = next(e for e in backlog["epics"] if e["id"] == story["epic"])
    deps = ", ".join(story["after"]) or "none"
    return (f"Epic {epic['id']}: {epic['title']}\n{epic['description']}\n\n"
            f"User story {story['id']} ({story['slug']}): {story['title']}\n"
            f"Size {story['size']}, risk {story['risk']}.\n\n{story['body']}\n\n"
            f"This story is part of the backlog in {BACKLOG_FILE}. Implement only this story and meet every acceptance "
            f"criterion. Stories it depends on, already merged into your base: {deps}.").strip()


def load(root):
    path = Path(root) / BACKLOG_FILE
    if not path.exists():
        raise FactoryError(f"{BACKLOG_FILE} not found. Create it with: factory brief <your-brief.md>")
    return parse(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- commands: brief and backlog

def cmd_brief(args):
    from . import work
    root = main_root(args.project)
    conf = read_conf(root)
    brief = Path(args.path).expanduser()
    if not brief.is_absolute():
        brief = (Path.cwd() / brief).resolve()
    if not brief.exists():
        raise FactoryError(f"brief not found: {brief}")
    target = root / BACKLOG_FILE
    if target.exists() and not args.force:
        raise FactoryError(f"{BACKLOG_FILE} already exists. Edit it, or run again with --force to replace it.")
    before = set(git("status", "--porcelain", cwd=root).stdout.splitlines())
    folder = run_dir(root, "backlog")
    label = stamp()
    prompt_file = folder / f"{label}-brief.prompt.md"
    rel = brief.relative_to(root) if brief.is_relative_to(root) else brief
    prompt_file.write_text(BRIEF_PROMPT.format(brief=rel, backlog=BACKLOG_FILE))
    runner, model, _ = work.resolve(root, conf, "orchestrate", args.runner, args.model)
    target.parent.mkdir(parents=True, exist_ok=True)
    command = work.build_command(root, conf, runner, model, prompt_file)
    say(f"brief: the planner ('{runner}'{', ' + model if model else ''}) is writing {BACKLOG_FILE}", False)
    code, _, _, timed_out = work.run_logged(command, root, folder / f"{label}-brief.log", int(cv(conf, "timeout")), args.quiet)
    if code != 0 or not target.exists():
        raise FactoryError(f"the planner did not write {BACKLOG_FILE} ({'timed out' if timed_out else 'exit ' + str(code)}). "
                           f"Log: {folder / (label + '-brief.log')}")
    after = set(git("status", "--porcelain", cwd=root).stdout.splitlines())
    others = [line for line in after - before if not line.endswith(BACKLOG_FILE)]
    backlog = load(root)
    print_backlog(backlog)
    if others:
        print("\nWarning: the planner also changed other files. Review them before committing:")
        print("\n".join("  " + line for line in others))
    print(f"\nNext: review and edit {BACKLOG_FILE}, then run: factory backlog approve")


def print_backlog(backlog):
    print(backlog["goal"] or "(no product goal)")
    for epic in backlog["epics"]:
        print(f"\n{epic['id']} {epic['title']}")
        for s in epic["stories"]:
            deps = ", ".join(s["after"]) or "-"
            print(f"  {s['id']:<5} {s['slug']:<28} size {s['size']:<2} risk {s['risk']:<5} after {deps}")
    if backlog["questions"]:
        print("\nOpen questions:")
        print("\n".join(f"  - {q}" for q in backlog["questions"]))
    for w in backlog["warnings"]:
        print(f"warning: {w}")
    for e in backlog["errors"]:
        print(f"ERROR: {e}")


def ensure_labels(root):
    for name in list(LABELS.values()) + ["epic", "story"]:
        run(["gh", "label", "create", name, "--force"], cwd=root)


def gh_issue(root, title, body, labels):
    path = run_dir(root, "backlog") / f"{stamp()}-issue.md"
    path.write_text(body)
    cmd = ["gh", "issue", "create", "--title", title, "--body-file", str(path)]
    for label in labels:
        cmd += ["--label", label]
    res = run(cmd, cwd=root)
    if res.returncode != 0:
        raise FactoryError("gh issue create failed: " + (res.stderr.strip() or res.stdout.strip()))
    match = re.search(r"/issues/(\d+)", res.stdout)
    return int(match.group(1)) if match else None


def cmd_backlog(args):
    from . import queue
    root = main_root(args.project)
    conf = read_conf(root)
    backlog = load(root)
    if args.action == "show":
        print_backlog(backlog)
        raise SystemExit(1 if backlog["errors"] else 0)
    if backlog["errors"]:
        print_backlog(backlog)
        raise FactoryError("fix the errors in the backlog before approving it")
    if backlog["questions"] and not args.allow_questions:
        print("Open questions:\n" + "\n".join(f"  - {q}" for q in backlog["questions"]))
        raise FactoryError("the backlog has open questions. Answer them in the backlog (remove them when settled), "
                           "or approve anyway with --allow-questions (stories that depend on them should be risk high).")
    github = args.github or is_on(conf, "backlog_github")
    if github and not has("gh"):
        raise FactoryError("--github needs the gh CLI")
    existing = {i["feature"]: i for i in queue.list_items(root)}
    states = {s["name"]: s for s in all_states(root)}
    if github:
        ensure_labels(root)
    epic_issue = {}
    added = skipped = 0
    for epic in backlog["epics"]:
        if github and any(s["slug"] not in existing for s in epic["stories"]):
            body = f"{epic['description']}\n\nStories:\n" + "\n".join(f"- {s['id']} {s['title']} (`{s['slug']}`)" for s in epic["stories"])
            epic_issue[epic["id"]] = gh_issue(root, f"{epic['id']} {epic['title']}", body, ["epic"])
        for s in epic["stories"]:
            if s["slug"] in existing or (states.get(s["slug"]) or {}).get("status") == "merged":
                skipped += 1
                continue
            issue = None
            if github:
                part = f"\n\nPart of #{epic_issue[epic['id']]}" if epic_issue.get(epic["id"]) else ""
                issue = gh_issue(root, f"{s['id']} {s['title']}", story_task(backlog, s) + part, ["story", LABELS["To do"]])
            item = queue.add_item(root, s["title"], story_task(backlog, s), issue=issue, feature=s["slug"],
                                  after=s["after"], extra={"epic": epic["id"], "epic_title": epic["title"], "story": s["id"],
                                                           "risk": s["risk"], "size": s["size"],
                                                           "gh_status": LABELS["To do"] if issue else None})
            added += 1 if item else 0
    write_json(fdir(root) / "backlog.json", {"approved": now(), "file": BACKLOG_FILE, "goal": backlog["goal"],
                                             "epics": [{k: e[k] for k in ("id", "title")} for e in backlog["epics"]],
                                             "github": github})
    render_board(root)
    print(f"Backlog approved: {added} story(ies) queued, {skipped} already queued or done.")
    if git("status", "--porcelain", "--", BACKLOG_FILE, cwd=root).stdout.strip():
        print(f"Commit {BACKLOG_FILE} so the backlog is versioned with the code.")
    print("Next: factory autopilot --max-features 10   (or factory queue run --parallel 2)   and watch: factory board")


# ---------------------------------------------------------------- kanban

def column_for(item, state, states):
    status = (state or {}).get("status")
    if status == "merged":
        return "Done"
    if status == "pr-open":
        return "In review"
    if item is not None:
        if item["status"] == "running" or status in IN_PROGRESS:
            return "In progress"
        if item["status"] == "queued":
            waiting = [d for d in item.get("after") or [] if (states.get(d) or {}).get("status") != "merged"]
            return "Blocked" if waiting else "To do"
        if item["status"] == "done":
            return "In review" if status != "merged" else "Done"
        return "Needs you"
    if status in NEEDS_YOU:
        return "Needs you"
    return "In progress"


def cards(root):
    from .queue import list_items
    states = {s["name"]: s for s in all_states(root)}
    items = list_items(root)
    seen, out = set(), []
    for item in items:
        state = states.get(item["feature"])
        seen.add(item["feature"])
        waiting = [d for d in item.get("after") or [] if (states.get(d) or {}).get("status") != "merged"]
        out.append({"feature": item["feature"], "title": item["title"], "epic": item.get("epic"), "story": item.get("story"),
                    "column": column_for(item, state, states), "pr": (state or {}).get("pr_url"),
                    "note": ((state or {}).get("note") or item.get("message") or "")[:160], "waiting": waiting,
                    "issue": item.get("issue"), "item": item})
    for state in states.values():
        if state["name"] in seen:
            continue
        out.append({"feature": state["name"], "title": state.get("title") or state["name"], "epic": None, "story": None,
                    "column": column_for(None, state, states), "pr": state.get("pr_url"), "note": (state.get("note") or "")[:160],
                    "waiting": [], "issue": state.get("issue"), "item": None})
    return out


def board_markdown(root, all_cards):
    lines = [f"# Board: {Path(root).name}", "", f"Updated {now()}. Generated by the factory: do not edit.", ""]
    for col in COLUMNS:
        mine = [c for c in all_cards if c["column"] == col]
        lines.append(f"## {col} ({len(mine)})")
        for c in mine:
            label = " ".join(x for x in (c["epic"], c["story"]) if x)
            extra = (f" waiting for {', '.join(c['waiting'])}" if c["waiting"] and col == "Blocked" else "") + \
                    (f" {c['pr']}" if c["pr"] else "") + (f" ({c['note']})" if col == "Needs you" and c["note"] else "")
            lines.append(f"- {label + ' ' if label else ''}**{c['feature']}**: {c['title']}{extra}")
        lines.append("")
    return "\n".join(lines)


def board_html(root, all_cards, refresh):
    esc = html.escape
    cols = []
    for col in COLUMNS:
        mine = [c for c in all_cards if c["column"] == col]
        items = []
        for c in mine:
            tag = esc(" ".join(x for x in (c["epic"], c["story"]) if x))
            meta = []
            if c["waiting"] and col == "Blocked":
                meta.append("waiting for " + esc(", ".join(c["waiting"])))
            if c["pr"]:
                meta.append(f'<a href="{esc(c["pr"])}">PR</a>')
            if col == "Needs you" and c["note"]:
                meta.append(esc(c["note"]))
            items.append(f'<div class="card"><div class="tag">{tag}</div><div class="slug">{esc(c["feature"])}</div>'
                         f'<div class="title">{esc(c["title"])}</div><div class="meta">{" · ".join(meta)}</div></div>')
        cols.append(f'<section class="col"><h2>{esc(col)} <span>{len(mine)}</span></h2>{"".join(items)}</section>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="{int(refresh)}">
<title>Board: {esc(Path(root).name)}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f5f5f4;color:#1c1917}}
header{{padding:16px 20px}} h1{{font-size:18px;margin:0}} header p{{margin:4px 0 0;color:#78716c;font-size:13px}}
main{{display:flex;gap:12px;padding:0 20px 20px;overflow-x:auto}}
.col{{flex:1 0 220px;background:#e7e5e4;border-radius:10px;padding:10px}}
h2{{font-size:13px;text-transform:uppercase;letter-spacing:.04em;margin:2px 4px 10px;display:flex;justify-content:space-between}}
h2 span{{color:#78716c}}
.card{{background:#fff;border-radius:8px;padding:10px;margin-bottom:8px;box-shadow:0 1px 2px rgba(0,0,0,.08)}}
.tag{{font-size:11px;color:#78716c}} .slug{{font-family:ui-monospace,monospace;font-size:12px;margin:2px 0}}
.title{{font-size:14px}} .meta{{font-size:12px;color:#57534e;margin-top:6px}} a{{color:#2563eb}}
</style></head><body>
<header><h1>Board: {esc(Path(root).name)}</h1><p>Updated {esc(now())}. Refreshes every {int(refresh)} s. Generated by the factory.</p></header>
<main>{"".join(cols)}</main></body></html>
"""


def render_board(root):
    """Write .factory/board.md and .factory/board.html. Returns the cards."""
    root = Path(root)
    try:
        conf = read_conf(root)
        refresh = int(cv(conf, "board_refresh") or 20)
    except FactoryError:
        refresh = 20
    all_cards = cards(root)
    (fdir(root) / "board.md").write_text(board_markdown(root, all_cards), encoding="utf-8")
    (fdir(root) / "board.html").write_text(board_html(root, all_cards, refresh), encoding="utf-8")
    return all_cards


def sync_github(root, all_cards=None):
    """Move each story's issue to the label of its column, and close it when done. Only items with an issue."""
    from .queue import save_item
    if not has("gh"):
        return
    for c in all_cards if all_cards is not None else cards(root):
        item = c["item"]
        if not item or not item.get("issue"):
            continue
        label = LABELS[c["column"]]
        if item.get("gh_status") == label:
            continue
        cmd = ["gh", "issue", "edit", str(item["issue"]), "--add-label", label]
        if item.get("gh_status"):
            cmd += ["--remove-label", item["gh_status"]]
        if run(cmd, cwd=root).returncode != 0:
            continue
        if c["column"] == "Done":
            run(["gh", "issue", "close", str(item["issue"]), "--comment",
                 f"Merged into the integration branch{': ' + c['pr'] if c['pr'] else ''}. Closed by the factory."], cwd=root)
        item["gh_status"] = label
        save_item(root, item, render=False)


def refresh(root, conf=None):
    """PR states from GitHub, board files, issue labels. Safe to call often."""
    from . import queue, work
    work.refresh_prs(root)
    queue.reconcile(root)
    all_cards = render_board(root)
    if (read_json_safe(fdir(root) / "backlog.json") or {}).get("github"):
        sync_github(root, all_cards)
    return all_cards


def read_json_safe(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def cmd_board(args):
    from . import board as shared
    root = main_root(args.project)
    conf = read_conf(root)
    all_cards = refresh(root, conf)
    print("\n".join(board_markdown(root, all_cards).splitlines()[4:]).rstrip())
    print(f"\nOpen in a browser: {fdir(root) / 'board.html'}")
    notes = shared.board_text(root, conf)
    if notes != "No features in progress.":
        print("\nShared notes and overlaps between features in progress:\n" + notes)
