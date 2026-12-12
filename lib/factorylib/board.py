"""Shared board: what each feature in progress is changing and what its agent learned.

Agents running in parallel never talk to each other directly. Instead, the factory keeps one small record per
feature (files changed on its branch, plus the notes its agent chose to share) and puts the other features' records
into every prompt. Communication goes through files the factory controls, so it works with any runtime, costs no
extra agent calls, and stays auditable.
"""
import json
import re
import time
from pathlib import Path

from .common import all_states, cv, fdir, is_on, now

MAX_FILES_SHOWN = 25
MAX_NOTES_KEPT = 10
MAX_NOTE_CHARS = 1500
FINISHED = ("merged", "abandoned")

NOTES_INSTRUCTION = """## Board notes (for the other agents)

If you learn something other features should know (a shared helper you added or changed, a trap in the codebase,
a decision that affects shared code, a command that is slow or flaky), end your final message, before the RESULT
line, with a section `## Board notes` and up to five short bullets. Skip the section if there is nothing worth sharing."""


def enabled(conf):
    return is_on(conf, "board")


def _path(root, name):
    return fdir(root) / "features" / "board" / f"{name}.json"


def read(root, name):
    path = _path(root, name)
    if not path.exists():
        return {"name": name, "files": [], "notes": []}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {"name": name, "files": [], "notes": []}


def update(root, name, files=None, notes=None):
    record = read(root, name)
    if files is not None:
        record["files"] = sorted(set(files))
    if notes:
        record["notes"] = (record.get("notes", []) + [{"ts": now(), "text": notes}])[-MAX_NOTES_KEPT:]
    record["updated"] = now()
    record["epoch"] = round(time.time(), 1)
    path = _path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n")
    return record


def remove(root, name):
    path = _path(root, name)
    if path.exists():
        path.unlink()


def parse_notes(text):
    """The '## Board notes' section of an agent's final message, or an empty string."""
    match = re.search(r"^#{2,3}\s*Board notes\s*$(.*?)(?=^#{1,3}\s|^\s*RESULT:|\Z)", text, re.M | re.S | re.I)
    if not match:
        return ""
    return match.group(1).strip()[:MAX_NOTE_CHARS]


def _others(root, conf, name):
    """(active, recently merged) states of the other features, newest first."""
    days = float(cv(conf, "board_days") or 2)
    cutoff = time.time() - days * 86400
    active, merged = [], []
    for state in all_states(root):
        if state["name"] == name:
            continue
        if state.get("status") not in FINISHED and Path(state.get("worktree", "")).exists():
            active.append(state)
        elif state.get("status") == "merged" and read(root, state["name"]).get("epoch", 0) >= cutoff:
            merged.append(state)
    key = lambda s: s.get("updated", "")
    return sorted(active, key=key, reverse=True), sorted(merged, key=key, reverse=True)


def overlaps(root, conf, name, files):
    """Files this feature changes that active features change too: {other feature: [files]}."""
    if not enabled(conf):
        return {}
    mine = set(files)
    found = {}
    for state in _others(root, conf, name)[0]:
        common = sorted(mine & set(read(root, state["name"]).get("files", [])))
        if common:
            found[state["name"]] = common
    return found


def _files_line(files):
    if not files:
        return "none committed yet"
    shown = ", ".join(files[:MAX_FILES_SHOWN])
    return shown + (f" (+{len(files) - MAX_FILES_SHOWN} more)" if len(files) > MAX_FILES_SHOWN else "")


def _notes_block(record, limit=3):
    notes = record.get("notes", [])[-limit:]
    return "\n".join(f"  [{n['ts'][:16]}]\n" + "\n".join("  " + line for line in n["text"].splitlines()) for n in notes)


def context(root, conf, state, files):
    """Prompt section with the other features, plus the overlaps found. Empty when the board is off."""
    if not enabled(conf):
        return "", {}
    active, merged = _others(root, conf, state["name"])
    found = overlaps(root, conf, state["name"], files)
    parts = []
    if active:
        lines = ["## Other features in progress (shared board)", "",
                 "Other agents are working on these features in parallel, in their own worktrees. Use what they learned.",
                 "Avoid editing the files they are changing unless your task needs it. If it does, keep that change minimal",
                 "and mention it in your board notes. Their work is not on your base yet: do not copy or depend on it.", ""]
        for other in active:
            record = read(root, other["name"])
            task = (other.get("task") or other.get("title") or "").strip().splitlines()
            lines.append(f"### {other['name']} ({other.get('status', '?')}), branch {other.get('branch', '?')}")
            lines.append(f"- Task: {task[0][:200] if task else '-'}")
            lines.append(f"- Files changed: {_files_line(record.get('files', []))}")
            if other["name"] in found:
                lines.append(f"- OVERLAP with your branch: {', '.join(found[other['name']])}")
            if record.get("notes"):
                lines.append("- Notes:\n" + _notes_block(record))
            lines.append("")
        parts.append("\n".join(lines).rstrip())
    if merged:
        base = cv(conf, "integration_branch") or cv(conf, "main_branch")
        lines = [f"## Recently merged into {base}", "",
                 "These are on the integration branch. If your base is older, the factory rebases your branch before shipping.", ""]
        for other in merged:
            record = read(root, other["name"])
            if record.get("notes"):
                lines.append(f"### {other['name']}\n" + _notes_block(record, limit=2))
        if len(lines) > 4:
            parts.append("\n".join(lines).rstrip())
    parts.append(NOTES_INSTRUCTION)
    return "\n\n".join(parts), found


def board_text(root, conf):
    """Human view for `factory board`."""
    states = [s for s in all_states(root)]
    active = [s for s in states if s.get("status") not in FINISHED and Path(s.get("worktree", "")).exists()]
    if not active:
        return "No features in progress."
    out = []
    for state in active:
        record = read(root, state["name"])
        found = overlaps(root, conf, state["name"], record.get("files", []))
        out.append(f"{state['name']}  [{state.get('status')}]  {len(record.get('files', []))} file(s) changed")
        for other, files in found.items():
            out.append(f"  overlaps {other}: {', '.join(files)}")
        if record.get("notes"):
            out.append(_notes_block(record, limit=2))
    return "\n".join(out)
