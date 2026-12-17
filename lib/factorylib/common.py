"""Shared helpers for the factory CLI. Python 3 standard library only."""
import json
import os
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
    # trust gate: automerge only after the factory has earned it in this project
    "trust_gate": "off",
    "trust_window": "10",
    "trust_min_deliveries": "5",
    "trust_first_pass": "0.6",
    "trust_scorer_pass": "0.8",
    # prose budget: tokens of instructions every conversation pays for (approximate, chars / 4)
    "prose_budget": "6000",
    # runtime verification after the gates
    "verify": "",
    "verify_agent": "off",
    "verify_start": "",
    "runner_verify": "claude-verify",
    "model_verify": "",
    # backlog and kanban
    "backlog_github": "off",
    "board_refresh": "20",
    # shared board between parallel features
    "board": "on",
    "board_days": "2",
    # planning stage: off | auto | always
    "plan": "off",
    "model_plan": "",
    # who plans each feature and who turns a brief into a backlog (model: models.conf when empty)
    "runner_plan": "claude",
    "runner_orchestrate": "claude",
    "model_orchestrate": "",
    # conflict and red-CI fixes; empty runner: the implementer's
    "runner_fix": "",
    "model_fix": "",
    # tests must fail on the base code
    "test_red": "off",
    "test_red_cmd": "",
    "test_red_missing": "warn",
    "test_pattern": r"(^|/)(tests?|__tests__|spec|specs)/|[._-](test|spec)s?\.[A-Za-z0-9]+$|(^|/)test_[^/]+\.py$",
    # scorers (LLM as a judge after each delivery)
    "scoring": "off",
    "scorers": "efficiency,test-quality",
    "runner_score": "claude-review",
    "model_score": "",
    # budgets, 0 means no limit
    "max_feature_minutes": "0",
    "max_feature_cost": "0",
    "daily_minutes": "0",
    "daily_cost": "0",
    # sealed acceptance checks: auto (when the task has criteria) | on | off
    "acceptance": "auto",
    "acceptance_cmd": "",
    "runner_acceptance": "",
    "model_acceptance": "",
    "acceptance_regression": "on",
    "acceptance_regression_max": "20",
    # lessons from rejections, shown to later implement calls
    "lessons_max": "12",
    "lessons_days": "14",
    # more automation
    "conflict_retries": "2",
    "ci_fix": "on",
    "review_comment": "on",
    "plan_approval": "human",
    "risky_paths": "",
    # benchmarks (factory bench): agent minutes one suite run may spend, trials per task and configuration
    "bench_max_minutes": "120",
    "bench_trials": "1",
}

_log_lock = threading.Lock()
# Bench mode: one folder that receives this process's telemetry, feature states and run logs instead of the project.
_SINK = {}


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


WINDOWS = os.name == "nt"
# Child output is decoded as UTF-8 everywhere. On Windows the locale codec (cp1252) would crash on the first
# byte it cannot map, and the agent's work would be lost with it.
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


UNAVAILABLE_RE = re.compile(
    r"hit your [\w\s-]{0,30}limit|usage limit|rate[ -]?limit|quota (?:exceeded|reached)|exceeded your (?:current )?quota"
    r"|insufficient (?:credit|balance|quota)|credit balance is too low|\boverloaded\b|not logged in|please run /?login"
    r"|invalid api key|authentication (?:failed|error)|(?:api error|http)\W{0,3}(?:code\W{0,3})?(?:401|429|529)\b",
    re.I)


def unavailable(text):
    """The line where a runner says it could not work at all (quota, rate limit, login), or ''.

    Only meaningful when the role did not produce its expected answer: a working agent may well mention rate limits
    in its normal output."""
    lines = [l for l in (text or "").strip().splitlines() if l.strip()]
    for line in reversed(lines[-8:]):  # a CLI that gives up says so at the end
        if UNAVAILABLE_RE.search(line):
            return line.strip()[:300]
    return ""


def posix_shell():
    """The bash that runs the kit's shell commands on Windows: FACTORY_SHELL, Git for Windows' bash, or a bash on
    PATH that is not WSL's launcher. None when there is none."""
    forced = os.environ.get("FACTORY_SHELL", "").strip()
    if forced:
        return forced
    found_git = shutil.which("git")
    if found_git:
        home = Path(found_git).resolve().parent.parent  # ...\Git\cmd\git.exe -> ...\Git
        for candidate in (home / "bin" / "bash.exe", home / "usr" / "bin" / "bash.exe"):
            if candidate.exists():
                return str(candidate)
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


def shell_command(command):
    """(args, shell) to run one shell command string.

    runners.conf and the gates are POSIX shell ($(cat file), &&, quotes). On Linux and macOS that is /bin/sh. On
    Windows cmd.exe would pass $(cat file) through as text, so the command goes through bash (Git Bash) instead.
    FACTORY_SHELL forces a shell on any system."""
    forced = os.environ.get("FACTORY_SHELL", "").strip()
    if WINDOWS or forced:
        bash = forced or posix_shell()
        if bash:
            return [bash, "-c", command], False
    return command, True


def shell_name():
    args, shell = shell_command("true")
    if not shell:
        return args[0]
    return "cmd.exe (no bash found: runners that use $(...) will not work)" if WINDOWS else "/bin/sh"


def run(cmd, cwd=None, timeout=None, input_text=None, env=None):
    shell = False
    if isinstance(cmd, str):
        cmd, shell = shell_command(cmd)
    return subprocess.run(cmd, cwd=cwd, shell=shell, capture_output=True, timeout=timeout, input=input_text, env=env,
                          **TEXT)


def git(*args, cwd=None, check=False):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, **TEXT)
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


def set_sink(folder=None):
    """Bench mode on (a folder) or off (None). Nothing a trial does may reach the project's records."""
    _SINK.clear()
    if folder:
        _SINK["dir"] = Path(folder)
        _SINK["dir"].mkdir(parents=True, exist_ok=True)


def sink():
    return _SINK.get("dir")


def runs_log(root):
    return sink() / "runs.jsonl" if sink() else fdir(root) / "runs.jsonl"


def _states_dir(root):
    return sink() / "features" if sink() else fdir(root) / "features"


def run_dir(root, slug):
    path = (sink() / "trials" / slug) if sink() else (fdir(root) / "runs" / slug)
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path, data):
    """Write JSON atomically, so a parallel reader never sees a half-written file."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def read_json(path):
    """Parsed JSON, or None when the file is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def load_state(root, slug):
    return read_json(_states_dir(root) / f"{slug}.json")


def save_state(root, slug, state):
    folder = _states_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    state["updated"] = now()
    write_json(folder / f"{slug}.json", state)


def all_states(root):
    folder = _states_dir(root)
    if not folder.exists():
        return []
    states = (read_json(p) for p in sorted(folder.glob("*.json")))
    return [s for s in states if s]


def factory_home():
    """Per-user factory folder: runners, scorers and the central telemetry of every project."""
    return Path(os.environ.get("FACTORY_HOME") or (Path.home() / ".factory"))


def telemetry_dir():
    path = factory_home() / "telemetry"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def log_run(root, record):
    """Append to the project log and to the central telemetry shared by every project."""
    record = {"ts": now(), "epoch": round(time.time(), 1), "project": Path(root).name, **record}
    line = json.dumps(record) + "\n"
    if sink():
        with _log_lock, (sink() / "runs.jsonl").open("a") as handle:
            handle.write(line)
        return
    with _log_lock:
        with (fdir(root) / "runs.jsonl").open("a") as handle:
            handle.write(line)
        try:
            with (telemetry_dir() / "runs.jsonl").open("a") as handle:
                handle.write(line)
        except OSError:
            pass


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse_usage(output):
    """Find the agent's final text, cost (USD) and tokens in a runner's output.

    Understands a JSON result object (for example Claude Code with --output-format json) on the
    last lines, and a plain line a wrapper script can print: FACTORY_USAGE: cost=0.12 tokens=34000.
    Returns (text, cost or None, tokens or None).
    """
    text, cost, tokens = output, None, None
    candidates = [output.strip()] + list(reversed(output.strip().splitlines()[-30:]))
    for candidate in candidates:
        candidate = candidate.strip()
        if not (candidate.startswith("{") and candidate.endswith("}")):
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        if isinstance(data.get("result"), str):
            text = data["result"]
        cost = _number(data.get("total_cost_usd", data.get("cost_usd")))
        usage = data.get("usage")
        if isinstance(usage, dict):
            total = sum(v for k, v in usage.items() if k.endswith("tokens") and _number(v) is not None)
            tokens = int(total) or None
        break
    for line in re.findall(r"^\s*FACTORY_USAGE:\s*(.+)$", output, re.M):
        for key, value in re.findall(r"(cost|tokens)\s*=\s*([0-9.]+)", line):
            if key == "cost":
                cost = float(value)
            else:
                tokens = int(float(value))
    return text, cost, tokens


def tail(text, lines=40):
    return "\n".join(text.strip().splitlines()[-lines:])


def wait_seconds(start):
    return round(time.time() - start, 1)


def print_error(message):
    print(f"error: {message}", file=sys.stderr)
