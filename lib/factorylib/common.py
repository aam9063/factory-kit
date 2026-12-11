"""Shared helpers for the factory CLI. Python 3 standard library only."""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent.parent
TEMPLATE = KIT / "template"
VERSION = (KIT / "VERSION").read_text().strip()
CONF = "factory.project.conf"

DEFAULTS = {
    "main_branch": "main",
    "integration_branch": "",
    "remote": "origin",
    "worktrees_dir": "",
    "setup": "",
    "gates": "typecheck,lint,test,arch_check",
    "runner_implement": "claude",
    "runner_review": "claude-review",
    "model_implement": "",
    "model_review": "",
    "model_review_high": "",
    "review": "on",
    "automerge": "dev",
    "high_risk": "stop",
    "merge_method": "merge",
    "ci_wait": "on",
    "ci_timeout": "1800",
    "max_attempts": "3",
    "max_review_cycles": "2",
    "timeout": "3600",
    "use_rdd": "on",
    "rdd_agent": "claude-code",
    "allowed_extra": "",
}

_log_lock = threading.Lock()


class FactoryError(Exception):
    """A problem the user can fix. Printed without a traceback."""


def say(message="", quiet=False):
    if not quiet:
        print(message, flush=True)


def read_flat(path):
    """Read a flat 'key = value' file. Comments are whole lines starting with #."""
    data = {}
    path = Path(path)
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def read_conf(project):
    return read_flat(Path(project) / CONF)


def cv(conf, key):
    """Config value with the kit default when empty or missing."""
    value = conf.get(key, "").strip()
    return value if value else DEFAULTS.get(key, "")


def is_on(conf, key):
    return cv(conf, key).lower() in ("on", "true", "yes", "1")


def run(cmd, cwd=None, timeout=None, input_text=None, env=None):
    return subprocess.run(
        cmd,
        cwd=cwd,
        shell=isinstance(cmd, str),
        capture_output=True,
        text=True,
        timeout=timeout,
        input=input_text,
        env=env,
    )


def git(*args, cwd=None, check=False):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise FactoryError(f"git {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def has(binary):
    return shutil.which(binary) is not None


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:50].strip("-") or "feature"


def main_root(path):
    """Root of the main checkout, even when called from inside a linked worktree."""
    start = Path(path).expanduser().resolve()
    result = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=start)
    if result.returncode != 0:
        result = git("rev-parse", "--git-common-dir", cwd=start)
        if result.returncode != 0:
            return start
        common = (start / result.stdout.strip()).resolve()
    else:
        common = Path(result.stdout.strip())
    return common.parent if common.name == ".git" else start


def fdir(root):
    path = Path(root) / ".factory"
    path.mkdir(exist_ok=True)
    return path


def run_dir(root, slug):
    path = fdir(root) / "runs" / slug
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_state(root, slug):
    path = fdir(root) / "features" / f"{slug}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def save_state(root, slug, state):
    folder = fdir(root) / "features"
    folder.mkdir(exist_ok=True)
    state["updated"] = now()
    (folder / f"{slug}.json").write_text(json.dumps(state, indent=2) + "\n")


def all_states(root):
    folder = fdir(root) / "features"
    if not folder.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]


def log_run(root, record):
    record = {"ts": now(), **record}
    with _log_lock:
        with (fdir(root) / "runs.jsonl").open("a") as handle:
            handle.write(json.dumps(record) + "\n")


def tail(text, lines=40):
    return "\n".join(text.strip().splitlines()[-lines:])


def wait_seconds(start):
    return round(time.time() - start, 1)


def print_error(message):
    print(f"error: {message}", file=sys.stderr)
