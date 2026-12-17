"""Measurement and self-improvement: scorers (LLM as a judge), statistics and the improvement agent."""
import json
import random
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from .common import (
    KIT, FactoryError, cv, factory_home, fdir, git, has, is_on, log_run, main_root, now, parse_usage, read_conf, read_json,
    read_jsonl, run, run_dir, runs_log, say, stamp, tail, telemetry_dir, write_json,
)
from . import work

MAX_TRANSCRIPT = 12_000
MAX_SCORE_DIFF = 40_000


# ---------------------------------------------------------------- scorer files

def find_scorer(root, name):
    for folder in (Path(root) / ".factory" / "scorers", factory_home() / "scorers", KIT / "scorers"):
        path = folder / f"{name}.md"
        if path.exists():
            return path
    raise FactoryError(f"scorer '{name}' not found in .factory/scorers, ~/.factory/scorers or the kit")


def parse_scorer(path):
    """Read a scorer file: a front matter block of 'key: value' lines and 'label:' lines, then the rubric."""
    text = Path(path).read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if not match:
        raise FactoryError(f"{path}: missing the --- front matter block")
    meta, labels = {}, []
    for raw in match.group(1).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        if key == "label":
            parts = [p.strip() for p in value.split("|", 2)]
            if len(parts) != 3:
                raise FactoryError(f"{path}: a label line needs 'value | score | description'")
            labels.append({"value": parts[0], "score": float(parts[1]), "description": parts[2]})
        else:
            meta[key] = value
    if not labels:
        raise FactoryError(f"{path}: no label lines")
    return {
        "name": meta.get("name") or Path(path).stem,
        "description": meta.get("description", ""),
        "passing_score": float(meta.get("passing_score", "0.5")),
        "sampling_rate": float(meta.get("sampling_rate", "100")),
        "self_improvement": meta.get("self_improvement", "on").lower() in ("on", "true", "yes", "1"),
        "labels": labels,
        "rubric": match.group(2).strip(),
    }


# ---------------------------------------------------------------- scoring

def _transcripts(root, state):
    """Plan, implement and review transcripts of this delivery, newest last, each cut to its tail."""
    folder = run_dir(root, state["name"])
    since = state.get("started_epoch", 0) - 1
    parts = []
    for path in sorted(folder.iterdir()):
        if path.stat().st_mtime < since or ".prompt." in path.name:
            continue
        if path.name.endswith(("-plan.log", "-implement.log", "-review.md")):
            text = path.read_text(errors="replace")
            cut = text[-MAX_TRANSCRIPT:]
            prefix = f"[first {len(text) - MAX_TRANSCRIPT} characters cut]\n" if len(text) > MAX_TRANSCRIPT else ""
            parts.append(f"### {path.name}\n\n```\n{prefix}{cut}\n```")
    return "\n\n".join(parts) or "(no transcripts found)"


def _events(root, state):
    since = state.get("started_epoch", 0)
    lines = []
    for r in read_jsonl(runs_log(root)):
        if r.get("feature") == state["name"] and r.get("epoch", 0) >= since and r.get("kind") != "score":
            keep = {k: v for k, v in r.items() if k not in ("ts", "project", "feature") and v not in (None, "")}
            lines.append("- " + json.dumps(keep))
    return "\n".join(lines) or "(none)"


def compose_score_prompt(scorer, root, state, status):
    diff_path = run_dir(root, state["name"]) / "final.diff"
    diff = diff_path.read_text(errors="replace")[:MAX_SCORE_DIFF] if diff_path.exists() else "(no diff saved)"
    labels = "\n".join(f"- {l['value']} (score {l['score']}): {l['description']}" for l in scorer["labels"])
    values = ", ".join(l["value"] for l in scorer["labels"])
    return f"""You are a scorer for an automated software factory. Judge how one delivery went, using only the rubric.
You cannot edit files. Do not try to. Base every claim on the material below, not on assumptions.

## Rubric ({scorer['name']})

{scorer['rubric']}

## Labels

{labels}

## The delivery

- Project: {Path(root).name}
- Feature: {state['name']}
- Final status: {status}
- Task: {(state.get('task') or state.get('title') or '').strip()[:2000]}

### Factory events, in order

{_events(root, state)}

### Agent transcripts

{_transcripts(root, state)}

### Final diff

```diff
{diff}
```

## Answer

Write a short assessment. Then end with exactly two lines:
LABEL: <one of: {values}>
REASON: <one to three sentences: the dominant problem, the stage or agent it came from, a rough count, and the likely fixable cause>
"""


def parse_label(text, scorer):
    values = {l["value"]: l for l in scorer["labels"]}
    found = re.findall(r"^\s*LABEL:\s*([A-Za-z0-9_\-]+)\s*$", text, re.M)
    label = values.get(found[-1]) if found else None
    reasons = re.findall(r"^\s*REASON:\s*(.+)$", text, re.M)
    return label, (reasons[-1].strip() if reasons else "")


def score_one(root, conf, state, status, name, force=False, quiet=False):
    scorer = parse_scorer(find_scorer(root, name))
    if not force and random.uniform(0, 100) >= scorer["sampling_rate"]:
        return None
    folder = run_dir(root, state["name"])
    label_stamp = stamp()
    prompt_file = folder / f"{label_stamp}-score-{scorer['name']}.prompt.md"
    prompt_file.write_text(compose_score_prompt(scorer, root, state, status))
    runner, model, _ = work.resolve(root, conf, "score")
    command = work.build_command(root, conf, runner, model, prompt_file)
    timeout = min(int(cv(conf, "timeout")), 900)
    code, output, seconds, _ = work.run_logged(command, root, folder / f"{label_stamp}-score-{scorer['name']}.md", timeout, True)
    text, cost, tokens = parse_usage(output)
    label, reason = parse_label(text, scorer) if code == 0 else (None, "")
    down = "" if label else work.unavailable(text)
    record = {
        "kind": "score", "feature": state["name"], "scorer": scorer["name"], "status": status, "runner": runner,
        "model": model, "rc": code, "seconds": seconds, "cost": cost, "tokens": tokens,
        "label": label["value"] if label else None, "score": label["score"] if label else None,
        "unavailable": down or None,
        "passed": (label["score"] >= scorer["passing_score"]) if label else None,
        "self_improvement": scorer["self_improvement"], "reason": reason[:600],
        "report": str(folder / f"{label_stamp}-score-{scorer['name']}.md"),
    }
    log_run(root, record)
    shown = f"{record['label']} ({record['score']})" if label else "no valid LABEL line"
    say(f"  [{state['name']}] scorer {scorer['name']}: {shown}", quiet)
    return record


def run_scorers(root, conf, state, status, force=False, quiet=False, names=None):
    if not force and not is_on(conf, "scoring"):
        return []
    names = names or [n.strip() for n in cv(conf, "scorers").split(",") if n.strip()]
    results = []
    for name in names:
        try:
            record = score_one(root, conf, state, status, name, force=force, quiet=quiet)
        except FactoryError as error:
            say(f"  [{state['name']}] scorer {name} skipped: {error}", quiet)
            continue
        if record:
            results.append(record)
            if record.get("unavailable"):  # the judge is out of quota: the other scorers would fail the same way
                say(f"  [{state['name']}] scoring stopped, runner unavailable: {record['unavailable']}", quiet)
                break
    return results


def cmd_score(args):
    root = main_root(args.project)
    conf = read_conf(root)
    from .common import load_state, slugify
    state = load_state(root, slugify(args.name))
    if not state:
        raise FactoryError(f"unknown feature '{args.name}'")
    names = [n.strip() for n in args.scorers.split(",")] if args.scorers else None
    results = run_scorers(root, conf, state, state.get("status", "unknown"), force=True, names=names)
    for r in results:
        print(f"{r['scorer']:<16} {str(r['label']):<22} {r['score']}  {r['reason']}")
    if not results:
        print("No scores recorded.")


# ---------------------------------------------------------------- statistics

def _avg(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _fmt(value, pattern="{:.1f}", empty="-"):
    return empty if value is None else pattern.format(value)


def stats_text(records, scope):
    out = [f"Factory statistics ({scope})", ""]
    groups = {}
    for r in records:
        if r.get("kind") not in ("plan", "implement", "review", "score"):
            continue
        key = (r["kind"], r.get("runner", ""), r.get("model") or "default")
        g = groups.setdefault(key, {"runs": 0, "ok": 0, "seconds": 0.0, "cost": 0.0, "costed": 0})
        g["runs"] += 1
        g["seconds"] += r.get("seconds", 0)
        if r.get("cost") is not None:
            g["cost"] += r["cost"]
            g["costed"] += 1
        if r["kind"] == "implement":
            g["ok"] += int(r.get("rc") == 0 and r.get("result") != "BLOCKED" and r.get("ahead", 0) > 0)
        elif r["kind"] == "review":
            g["ok"] += int(r.get("verdict") == "PASS")
        elif r["kind"] == "plan":
            g["ok"] += int(bool(r.get("ok")))
        else:
            g["ok"] += int(r.get("passed") is True)
    out.append(f"{'kind':<10} {'runner':<14} {'model':<22} {'runs':>5} {'ok':>5} {'avg s':>8} {'cost $':>9}")
    for (kind, runner, model), g in sorted(groups.items()):
        cost = f"{g['cost']:.2f}" if g["costed"] else "-"
        out.append(f"{kind:<10} {runner:<14} {model:<22} {g['runs']:>5} {g['ok']:>5} {g['seconds'] / g['runs']:>8.1f} {cost:>9}")
    out.append("ok: implement with commits, review PASS, plan written, score passing.")

    features = [r for r in records if r.get("kind") == "feature"]
    if features:
        merged = [f for f in features if f.get("merged")]
        first_pass = [f for f in merged if f.get("attempts", 0) <= 1 and f.get("review_cycles", 0) <= 1]
        costs = [f.get("cost") for f in features if f.get("cost") is not None]
        minutes = sum(f.get("agent_minutes") or 0 for f in features)
        statuses = {}
        for f in features:
            statuses[f["status"]] = statuses.get(f["status"], 0) + 1
        out += ["", "Deliveries",
                f"  total {len(features)}, merged {len(merged)}: " + ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())),
                f"  first pass (1 attempt, 1 review cycle): {len(first_pass)} of {len(merged)} merged",
                f"  average implement attempts: {_fmt(_avg([f.get('attempts') for f in features]))}",
                f"  agent minutes: {minutes:.0f} total, {_fmt(minutes / len(merged) if merged else None)} per merged PR",
                "  cost: " + (f"${sum(costs):.2f} total, " + _fmt(sum(costs) / len(merged) if merged else None, '${:.2f}') + " per merged PR"
                              if costs else "not reported by the runners (see docs/07-measurement.md)")]
        reds = [f.get("red") for f in features if f.get("red")]
        if reds:
            counts = {k: reds.count(k) for k in sorted(set(reds))}
            out.append("  red check: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    copilot = [r for r in records if r.get("kind") == "copilot"]
    if copilot:
        tokens_in = sum(r.get("input_tokens", 0) for r in copilot)
        tokens_out = sum(r.get("output_tokens", 0) for r in copilot)
        cached = sum(r.get("cache_read_tokens", 0) for r in copilot)
        tools = sum(r.get("tool_calls", 0) for r in copilot)
        tool_errors = sum(r.get("tool_errors", 0) for r in copilot)
        out += ["", "Copilot (imported)",
                f"  interactions {len(copilot)}, model calls {sum(r.get('llm_calls', 0) for r in copilot)}, "
                f"average {_avg([r.get('seconds') for r in copilot]):.1f} s",
                f"  tokens: {tokens_in} in, {tokens_out} out" + (f", {100 * cached / tokens_in:.0f}% of input from cache" if tokens_in else ""),
                f"  tool calls {tools}, failed {tool_errors}" + (f" ({100 * tool_errors / tools:.0f}%)" if tools else "")]
        models = {}
        for r in copilot:
            m = models.setdefault(r.get("model") or "unknown", [0, 0])
            m[0] += 1
            m[1] += r.get("input_tokens", 0) + r.get("output_tokens", 0)
        from .copilot import estimate, load_prices
        rules, allowance, includes = load_prices()
        credits, missing = {}, set()
        for r in copilot:
            value, lacking = estimate(r, rules, includes)
            missing |= lacking
            credits[r.get("model") or "unknown"] = credits.get(r.get("model") or "unknown", 0) + value
        out += [f"  {name:<28} {count:>5} interactions {tok:>10} tokens" + (f"  ~${credits.get(name, 0):.2f}" if rules else "")
                for name, (count, tok) in sorted(models.items(), key=lambda x: -x[1][1])]
        if not rules:
            out.append("  AI Credits: no prices yet. Run: factory import copilot --init-prices")
        else:
            month = time.strftime("%Y-%m")
            this_month = sum(estimate(r, rules, includes)[0] for r in copilot if str(r.get("ts", "")).startswith(month))
            line = f"  AI Credits (estimate): ~${sum(credits.values()):.2f} in this period, ~${this_month:.2f} this month"
            out.append(line + (f" of ${allowance:.2f} included ({100 * this_month / allowance:.0f}%)" if allowance else ""))
            if missing:
                out.append("  no price for: " + ", ".join(sorted(missing)) + " (factory import copilot --init-prices)")
        failing = {}
        for r in copilot:
            for tool in r.get("failed_tools", []):
                failing[tool] = failing.get(tool, 0) + 1
        if failing:
            out.append("  failing tools: " + ", ".join(f"{k} {v}" for k, v in sorted(failing.items(), key=lambda x: -x[1])[:8]))

    usage = [r for r in records if r.get("kind") == "usage"]
    if usage:
        from .agents import estimate as usage_cost, prices_path
        from .copilot import load_prices
        rules, _, _ = load_prices(prices_path())
        out += ["", "Agent usage (imported from session logs)",
                f"  {'tool':<9} {'sessions':>8} {'input':>12} {'output':>11} {'cache %':>8} {'tools':>7} {'failed':>7} {'cost $':>9}"]
        missing = set()
        for tool in sorted({r["tool"] for r in usage}):
            mine = [r for r in usage if r["tool"] == tool]
            inp = sum(r["input_tokens"] for r in mine)
            cached = sum(r["cache_read_tokens"] for r in mine)
            costs = [usage_cost(r, rules) for r in mine]
            for _, lacking in costs:
                missing |= lacking
            cost = sum(c for c, _ in costs)
            share = 100 * cached / (inp + cached) if inp + cached else 0
            out.append(f"  {tool:<9} {len({r['session'] for r in mine}):>8} {inp:>12} {sum(r['output_tokens'] for r in mine):>11} "
                       f"{share:>7.0f}% {sum(r['tool_calls'] for r in mine):>7} {sum(r['tool_errors'] for r in mine):>7} "
                       f"{(f'{cost:.2f}' if cost else '-'):>9}")
        models = {}
        for r in usage:
            for model, u in (r.get("by_model") or {}).items():
                models[(r["tool"], model)] = models.get((r["tool"], model), 0) + u[0] + u[1]
        out.append("  top models: " + ", ".join(f"{m} ({t}) {n}" for (t, m), n in sorted(models.items(), key=lambda x: -x[1])[:6]))
        projects = {}
        for r in usage:
            projects[r["project"]] = projects.get(r["project"], 0) + r["input_tokens"] + r["output_tokens"]
        out.append("  top projects: " + ", ".join(f"{p} {n}" for p, n in sorted(projects.items(), key=lambda x: -x[1])[:6]))
        failing = {}
        for r in usage:
            for tool in r.get("failed_tools", []):
                failing[tool] = failing.get(tool, 0) + 1
        if failing:
            out.append("  failing tools (sessions): " + ", ".join(f"{k} {v}" for k, v in sorted(failing.items(), key=lambda x: -x[1])[:8]))
        if missing:
            out.append("  no price for: " + ", ".join(sorted(missing)) + " (factory import all --init-prices)")
        out.append("  cost: what Pi and OpenCode report, else API-equivalent prices from ~/.factory/prices.conf")

    scores = [r for r in records if r.get("kind") == "score" and r.get("score") is not None]
    if scores:
        out += ["", "Scorers", f"  {'scorer':<16} {'runs':>5} {'pass %':>7} {'avg':>6}"]
        for name in sorted({s["scorer"] for s in scores}):
            mine = [s for s in scores if s["scorer"] == name]
            rate = 100 * sum(1 for s in mine if s.get("passed")) / len(mine)
            out.append(f"  {name:<16} {len(mine):>5} {rate:>6.0f}% {_avg([s['score'] for s in mine]):>6.2f}")
    return "\n".join(out)


def cmd_stats(args):
    if args.all:
        records, scope = read_jsonl(telemetry_dir() / "runs.jsonl"), "all projects"
    else:
        root = main_root(args.project)
        records, scope = read_jsonl(fdir(root) / "runs.jsonl"), main_root(args.project).name
    if args.days:
        cutoff = time.time() - args.days * 86400
        records = [r for r in records if r.get("epoch", 0) >= cutoff]
        scope += f", last {args.days} days"
    if not records:
        print("No runs recorded yet.")
        return
    print(stats_text(records, scope))


# ---------------------------------------------------------------- trust gate

SUCCESS = ("merged", "pr-open", "ready")


def _float(conf, key):
    try:
        return float(cv(conf, key))
    except ValueError:
        raise FactoryError(f"{key} must be a number, not '{cv(conf, key)}'")


def trust_check(root, conf):
    """Has the factory earned automerge in this project? Returns (ok, explanation).

    Looks at the last trust_window deliveries: enough of them, enough first-pass successes, and, when there
    are scores for them, enough passing grades. "Don't automate a bad loop": until then, PRs stay open for you.
    """
    window = int(_float(conf, "trust_window"))
    minimum = int(_float(conf, "trust_min_deliveries"))
    records = read_jsonl(fdir(root) / "runs.jsonl")
    deliveries = [r for r in records if r.get("kind") == "feature" and r.get("status") not in ("plan-review",)][-window:]
    if len(deliveries) < minimum:
        return False, f"only {len(deliveries)} of {minimum} deliveries needed to judge trust"
    first = [d for d in deliveries if d.get("status") in SUCCESS and d.get("attempts", 0) <= 1 and d.get("review_cycles", 0) <= 1]
    rate = len(first) / len(deliveries)
    need = _float(conf, "trust_first_pass")
    parts = [f"first pass {rate:.0%} (need {need:.0%}) over the last {len(deliveries)} deliveries"]
    ok = rate >= need
    since = deliveries[0].get("epoch", 0)
    names = {d.get("feature") for d in deliveries}
    scores = [r for r in records if r.get("kind") == "score" and r.get("score") is not None
              and r.get("feature") in names and r.get("epoch", 0) >= since]
    if scores:
        passed = sum(1 for r in scores if r.get("passed")) / len(scores)
        need_scores = _float(conf, "trust_scorer_pass")
        parts.append(f"scorer pass {passed:.0%} (need {need_scores:.0%})")
        ok = ok and passed >= need_scores
    return ok, ", ".join(parts)


def cmd_trust(args):
    root = main_root(args.project)
    conf = read_conf(root)
    ok, why = trust_check(root, conf)
    state = "on" if is_on(conf, "trust_gate") else "off (automerge does not depend on it)"
    print(f"trust gate: {state}")
    print(f"{'TRUSTED' if ok else 'NOT YET'}: {why}")
    if is_on(conf, "trust_gate") and not ok:
        print("Until then, factory ship opens PRs into the integration branch but does not merge them.")


# ---------------------------------------------------------------- prose budget

SKIP_DIRS = {".git", "node_modules", "dist", "build", ".factory", ".angular", "bin", "obj", ".venv", "vendor"}
PROSE_FILES = ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md", "GEMINI.md")


def _tokens(text):
    return max(1, len(text) // 4) if text.strip() else 0


def _skill_description(text):
    match = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    if not match:
        return text[:300]
    found = re.search(r"^description:\s*(.+?)(?=^\w[\w-]*:|\Z)", match.group(1), re.M | re.S)
    name = re.search(r"^name:\s*(.+)$", match.group(1), re.M)
    return ((name.group(1) if name else "") + " " + (found.group(1) if found else "")).strip()


def prose_report(root):
    """Approximate tokens of the instructions every agent conversation pays for, and where they come from."""
    root = Path(root)
    rows = []
    for rel in PROSE_FILES:
        path = root / rel
        if path.exists():
            text = path.read_text(errors="replace")
            if rel == "CLAUDE.md" and text.strip() == "@AGENTS.md":
                continue
            rows.append((rel, _tokens(text), "always loaded"))
    skills = []
    for path in root.rglob("SKILL.md"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        text = path.read_text(errors="replace")
        skills.append((str(path.relative_to(root)), _tokens(_skill_description(text)), _tokens(text)))
    for rel, desc, body in sorted(skills):
        rows.append((rel, desc, f"description always loaded, {body} when used"))
    return rows, sum(r[1] for r in rows)


def cmd_prose(args):
    root = main_root(args.project)
    conf = read_conf(root)
    rows, total = prose_report(root)
    budget = int(_float(conf, "prose_budget"))
    for rel, tokens, note in rows:
        print(f"{tokens:>7}  {rel}  ({note})")
    print(f"{total:>7}  total, approximate tokens every conversation starts with (budget {budget})")
    if total > budget:
        print("Over budget. Move rules down the pyramid: a lint rule, a type, a test, a script or a CI check costs no tokens.")


# ---------------------------------------------------------------- self-improvement

PYRAMID = """## Where a fix belongs (cheapest first)

Classify every change you make by layer, and use the highest layer that can enforce it:

1. Codebase and API design: remove the foot-gun itself (a safer API, a generator, a template, a script).
2. Types and static analysis: a type, a lint rule, a compiler setting.
3. Tests and runtime verification: a test, a fixture, a property-based test, a verify command.
4. Gates and CI: a check the factory or CI runs on every change.
5. Prose: AGENTS.md rules, core rules, skills, prompts. Every conversation pays for these in tokens, and agents can
   ignore them. Add prose only when layers 1 to 4 cannot express the fix, and say why in the log.
6. Human review: the most expensive layer. Never the fix.

Deleting prose that a check now enforces, or that the evidence shows is useless, is a good change.
In the log, state the layer of each change and the net change in prose tokens (approximate: characters / 4).
"""

IMPROVE_PROMPT = """You are the self-improvement agent of a personal software factory. You are working, unattended,
in a git worktree of the factory kit itself (the repository that defines the factory for every project).

Below are deliveries that scorers graded as failing, with each scorer's reason, plus aggregate statistics.

{pyramid}

## Your job

1. Look for failure patterns supported by at least 3 different runs. Ignore one-off problems: do not overfit.
2. For each pattern, find the cause the kit controls and fix it with the smallest change that removes it:
   - template/core.md (the rules every agent reads), prompts/, scorers/, runners.conf,
   - template files (git hooks, .factory/gates.py, CI workflow, .claude/settings.json),
   - lib/factorylib (the factory CLI: stages, prompts, checks).
   Follow the layer order above.
3. Remove rules or steps that the evidence shows are no longer needed. Less instruction is a valid fix.
4. Causes that belong to one project (a missing setup command, a missing skill, flaky tests in one repo) do not
   go into the kit. List them as recommendations, per project.
5. Append a dated section to docs/improvement-log.md: patterns found (with the feature names as evidence),
   what you changed and why, what you removed, project recommendations, and patterns you saw but left alone.
6. If no pattern is supported by at least 3 runs, change nothing except docs/improvement-log.md, and say so.

## Rules

- Keep everything in English. Do not use the em dash character.
- Keep `python3 tests/smoke_test.py` passing. Add a scenario when you change CLI behavior.
- Do not change VERSION. Commit with Conventional Commits (for example `fix(core): ...`). Do not push.
- End your final message with one line: RESULT: DONE, RESULT: PARTIAL or RESULT: BLOCKED.
"""


def _iso_cutoff(days):
    return (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")


def collect_failures(records, last_ts, days):
    cutoff = _iso_cutoff(days)
    return [r for r in records if r.get("kind") == "score" and r.get("passed") is False
            and r.get("self_improvement", True) and r.get("ts", "") > last_ts and r.get("ts", "") >= cutoff
            and not str(r.get("feature", "")).startswith("factory-improve-")]


def improve_input(failures, records, days):
    lines = [f"## Failing runs ({len(failures)})", ""]
    for f in failures:
        lines.append(f"- [{f.get('project')}] feature `{f.get('feature')}` scorer **{f.get('scorer')}**: "
                     f"{f.get('label')} ({f.get('score')}), final status {f.get('status')}. {f.get('reason', '')}")
        if f.get("report"):
            lines.append(f"  report: {f['report']}")
    cutoff = time.time() - days * 86400
    window = [r for r in records if r.get("epoch", 0) >= cutoff]
    lines += ["", "## Statistics for the same window", "", "```", stats_text(window, f"all projects, last {days} days"), "```"]
    return "\n".join(lines) + "\n"


PROJECT_IMPROVE_TASK = """Self-improvement of this project's factory setup. Do not build product features.

Scorers graded the deliveries below as failing. Find patterns supported by at least 3 runs and fix their causes in
this repository, so future agents do better without more instructions:

- a missing or wrong command in factory.project.conf (setup, gates, test_red_cmd, verify),
- a missing script, generator, test helper, fixture or lint rule that would have prevented the waste,
- a confusing API or folder layout that agents keep misusing,
- the Feature Map (docs/feature-map.md) when agents could not find their way,
- the "## Project notes" section of AGENTS.md, only when nothing mechanical can do the job.

Lessons the implementers recorded after rejections are listed below the scores. A lesson that keeps coming back
is a pattern: prefer turning it into a check, helper or test over another line of instructions.

Do not edit the managed blocks of AGENTS.md (between factory markers): those come from the kit.
Do not overfit: if no pattern is supported by at least 3 runs, change nothing except the log.
Append a dated section to docs/factory-improvements.md: patterns, evidence (feature names), each change with its
layer, what you removed, and patterns you left alone. Ignore causes that belong to the factory kit itself; list
them there as notes for the kit.

{pyramid}
{evidence}"""


def cmd_improve_project(args):
    root = main_root(args.project)
    conf = read_conf(root)
    records = read_jsonl(fdir(root) / "runs.jsonl")
    state_path = fdir(root) / "improve-state.json"
    last_ts = (read_json(state_path) or {}).get("last_ts", "")
    failures = collect_failures(records, last_ts, args.days)
    print(f"improve: {len(failures)} failing scored run(s) in {root.name} since the last improvement (window {args.days} days).")
    if len(failures) < args.min_failures:
        print(f"improve: fewer than {args.min_failures}, nothing to do. Not enough evidence to change the project.")
        return
    evidence = improve_input(failures, records, args.days).replace("all projects", root.name)
    from .lessons import evidence as lesson_evidence
    evidence += "\n" + lesson_evidence(root, args.days)
    task = PROJECT_IMPROVE_TASK.replace("{pyramid}", PYRAMID).replace("{evidence}", evidence)
    label = stamp()
    name = f"factory-improve-{label[:8]}-{label[9:13]}"
    if args.dry_run:
        path = run_dir(root, name)
        (path / "improve-task.md").write_text(task)
        print(f"improve: task written to {path / 'improve-task.md'}")
        return
    outcome = work.deliver(root, conf, name, task, merge=False, runner=args.runner,
                           model=args.model, quiet=args.quiet, title=f"chore(factory): improve {root.name} setup")
    log_run(root, {"kind": "improve", "feature": name, "failures": len(failures), "status": outcome["status"]})
    if outcome["status"] in ("pr-open", "ready", "needs-human"):
        write_json(state_path, {"last_ts": max(f["ts"] for f in failures)})
        print("improve: the PR is never merged by the factory. Review it and merge it yourself.")
    work.report(outcome)


def cmd_improve(args):
    if args.project is not None:
        return cmd_improve_project(args)
    args.runner = args.runner or "claude"
    tele = telemetry_dir()
    records = read_jsonl(tele / "runs.jsonl")
    state_path = tele / "improve-state.json"
    last_ts = json.loads(state_path.read_text()).get("last_ts", "") if state_path.exists() else ""
    failures = collect_failures(records, last_ts, args.days)
    print(f"improve: {len(failures)} failing scored run(s) since the last improvement (window {args.days} days).")
    if len(failures) < args.min_failures:
        print(f"improve: fewer than {args.min_failures}, nothing to do. Not enough evidence to change the factory.")
        return
    folder = tele / "improve"
    folder.mkdir(exist_ok=True)
    label = stamp()
    prompt_file = folder / f"{label}-prompt.md"
    prompt_file.write_text(IMPROVE_PROMPT.replace("{pyramid}", PYRAMID) + "\n" + improve_input(failures, records, args.days))
    print(f"improve: prompt written to {prompt_file}")
    if args.dry_run:
        return

    kit = Path(args.kit).expanduser().resolve() if args.kit else KIT
    if git("rev-parse", "--git-dir", cwd=kit).returncode != 0:
        raise FactoryError(f"{kit} is not a git repository. Clone the factory kit with git to use improve.")
    base, remote = args.base, args.remote
    if git("remote", "get-url", remote, cwd=kit).returncode == 0:
        git("fetch", remote, base, "--quiet", cwd=kit)
        ref = f"{remote}/{base}" if work.rev_exists(f"refs/remotes/{remote}/{base}", kit) else base
    else:
        ref = base
    branch = f"improve/{label}"
    worktree = factory_home() / "improve-worktrees" / label
    worktree.parent.mkdir(parents=True, exist_ok=True)
    added = git("worktree", "add", "-b", branch, str(worktree), ref, cwd=kit)
    if added.returncode != 0:
        raise FactoryError("could not create the improvement worktree: " + added.stderr.strip())
    conf = {"test": args.gate}
    try:
        command = work.build_command(kit, conf, args.runner, args.model or "", prompt_file)
        print(f"improve: running '{args.runner}' in {worktree}")
        code, output, seconds, timed_out = work.run_logged(command, worktree, folder / f"{label}-run.log", args.timeout, args.quiet)
        text, cost, tokens = parse_usage(output)
        ahead = int(git("rev-list", "--count", f"{ref}..HEAD", cwd=worktree).stdout.strip() or 0)
        record = {"ts": now(), "epoch": round(time.time(), 1), "project": kit.name, "kind": "improve",
                  "runner": args.runner, "rc": code, "seconds": seconds, "cost": cost, "tokens": tokens,
                  "failures": len(failures), "commits": ahead, "branch": branch}
        with (tele / "runs.jsonl").open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        if code != 0:
            raise FactoryError(f"the improvement runner failed ({'timed out' if timed_out else 'exit ' + str(code)}). Log: {folder / (label + '-run.log')}")
        if work.is_dirty(worktree):
            raise FactoryError(f"the improvement agent left uncommitted changes in {worktree}")
        if ahead == 0:
            print("improve: the agent proposed no change.")
            write_json(state_path, {"last_ts": max(f["ts"] for f in failures)})
            return
        gate = run(args.gate, cwd=worktree, timeout=args.timeout)
        if gate.returncode != 0:
            raise FactoryError(f"the kit's own checks failed on {branch} ({args.gate}):\n{tail(gate.stdout + gate.stderr, 20)}\n"
                               f"The branch is kept locally for you to inspect.")
        write_json(state_path, {"last_ts": max(f["ts"] for f in failures)})
        if not has("gh") or git("remote", "get-url", remote, cwd=kit).returncode != 0:
            print(f"improve: {ahead} commit(s) on local branch {branch}. No gh or no remote: review and merge it yourself.")
            return
        push = git("push", "-u", remote, branch, cwd=worktree)
        if push.returncode != 0:
            raise FactoryError("push failed: " + push.stderr.strip())
        body = folder / f"{label}-pr-body.md"
        body.write_text(
            f"Self-improvement run from {len(failures)} failing scored run(s).\n\n"
            f"Read docs/improvement-log.md in this PR for the patterns and the evidence.\n\n"
            f"Kit checks: `{args.gate}` passed.\n\n"
            "---\nOpened by `factory improve`. It never merges: review it and merge it yourself.\n")
        created = run(["gh", "pr", "create", "--base", base, "--head", branch, "--title",
                       f"chore(factory): self-improvement {label[:8]}", "--body-file", str(body)], cwd=worktree)
        if created.returncode != 0:
            raise FactoryError("gh pr create failed: " + (created.stderr.strip() or created.stdout.strip()))
        print(f"improve: PR opened {created.stdout.strip().splitlines()[-1]}")
    finally:
        git("worktree", "remove", "--force", str(worktree), cwd=kit)
        git("worktree", "prune", cwd=kit)
