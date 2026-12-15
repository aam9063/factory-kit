"""Lessons from rejections.

When an implementer fixes a rejection (failed gate, red check, acceptance check, review, CI), it ends its message
with one LESSON: line, a general rule that would have avoided the rejection. The factory keeps those lines in
.factory/lessons.jsonl and shows the recent ones to every later implement call in the project. They are short-lived
on purpose: factory improve --project reads them and turns the ones that keep coming back into something mechanical
(a lint rule, a helper, a test) or a line in AGENTS.md.
"""
import re
import time

from .common import cv, fdir, log_run, main_root, now, read_conf, read_jsonl

ASK = ("When you have fixed it, add one line to your final message, before the RESULT line:\n"
       "LESSON: <one general, reusable rule that would have avoided this rejection. No feature names, no file names.>")


def path(root):
    return fdir(root) / "lessons.jsonl"


def parse(text):
    found = []
    for line in re.findall(r"^\s*LESSON:\s*(.+?)\s*$", text, re.M):
        line = line.strip().strip("<>").strip()
        if 12 <= len(line) <= 240 and line not in found:
            found.append(line)
    return found[:2]


def record(root, feature, text, source):
    import json
    lines = parse(text)
    if not lines:
        return []
    with open(path(root), "a") as handle:
        for line in lines:
            handle.write(json.dumps({"ts": now(), "epoch": round(time.time(), 1), "feature": feature,
                                     "source": source, "lesson": line}) + "\n")
    log_run(root, {"kind": "lesson", "feature": feature, "count": len(lines), "source": source})
    return lines


def recent(root, conf):
    try:
        limit = int(cv(conf, "lessons_max") or 12)
        days = float(cv(conf, "lessons_days") or 14)
    except ValueError:
        limit, days = 12, 14
    if limit <= 0:
        return []
    cutoff = time.time() - days * 86400
    seen, out = set(), []
    for row in reversed(read_jsonl(path(root))):
        if row.get("epoch", 0) < cutoff:
            continue
        key = row.get("lesson", "").lower()
        if key and key not in seen:
            seen.add(key)
            out.append(row["lesson"])
        if len(out) >= limit:
            break
    return list(reversed(out))


def prompt_block(root, conf):
    items = recent(root, conf)
    if not items:
        return ""
    return ("## Lessons from rejections in this project\n\nOther attempts here were rejected for these reasons. "
            "Do not repeat them.\n\n" + "\n".join(f"- {line}" for line in items))


def evidence(root, days=30):
    cutoff = time.time() - days * 86400
    rows = [r for r in read_jsonl(path(root)) if r.get("epoch", 0) >= cutoff]
    if not rows:
        return ""
    lines = [f"## Lessons the implementers recorded after rejections ({len(rows)}, last {days} days)", ""]
    lines += [f"- [{r.get('source')}] {r.get('lesson')} (feature `{r.get('feature')}`)" for r in rows[-60:]]
    return "\n".join(lines) + "\n"


def cmd_lessons(args):
    root = main_root(args.project)
    conf = read_conf(root)
    if args.clear:
        path(root).unlink(missing_ok=True)
        print("Lessons cleared.")
        return
    rows = read_jsonl(path(root))
    if not rows:
        print("No lessons yet. They appear when an implementer fixes a rejection.")
        return
    active = set(recent(root, conf))
    for r in rows[-40:]:
        mark = "*" if r.get("lesson") in active else " "
        print(f"{mark} {r.get('ts', '')[:10]}  {r.get('source', ''):<10} {r.get('lesson')}  ({r.get('feature')})")
    print("\n* = shown to new implement calls. Promote recurring ones with: factory improve --project")
