"""Import token usage from the local session logs of coding agents into the factory telemetry.

Every supported agent already keeps its sessions on disk, so no server, collector or OpenTelemetry setup is needed:

  claude    Claude Code   ~/.claude/projects/<project>/<session>.jsonl              (CLAUDE_CONFIG_DIR)
  codex     Codex CLI     ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl[.zst]       (CODEX_HOME)
  opencode  OpenCode      ~/.local/share/opencode: opencode.db or storage/message   (OPENCODE_DATA_DIR)
  pi        Pi agents     ~/.pi/agent/sessions/--<path>--/<time>_<id>.jsonl        (PI_CODING_AGENT_DIR)
  grok      Grok Build    ~/.grok/sessions/                                          (GROK_HOME), best effort

Only usage metadata is read: model, tokens (input, output, cache read, cache write, reasoning), the cost the agent
itself reports, tool names and whether a tool call failed, timestamps, and the working directory (to name the
project). Prompts, responses, code and tool arguments are never read into the telemetry.

Sessions keep growing, so each import appends a delta: what each session used since the previous import. Unchanged
files are skipped by size and modification time.
"""
import glob
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .common import factory_home, read_json, telemetry_dir, write_json

TOOLS = ("claude", "codex", "opencode", "pi", "grok")
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")


# ---------------------------------------------------------------- helpers

def _home(env, *default):
    value = os.environ.get(env)
    return Path(value).expanduser() if value else Path.home().joinpath(*default)


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _epoch(value):
    """ISO string, seconds or milliseconds to epoch seconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _lines(path):
    """JSON objects from a JSON-lines file (plain or .zst when Python supports zstd)."""
    path = Path(path)
    if path.suffix == ".zst":
        try:
            from compression import zstd  # Python 3.14+
        except ImportError:
            raise UnsupportedFile("compressed .zst session (needs Python 3.14 or later)")
        handle = zstd.open(path, "rt", encoding="utf-8", errors="replace")
    else:
        handle = path.open(encoding="utf-8", errors="replace")
    with handle:
        for line in handle:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                yield data


class UnsupportedFile(Exception):
    pass


class Session:
    """Cumulative usage of one session, as read now."""

    def __init__(self, tool, sid):
        self.tool, self.id = tool, sid
        self.models = {}          # model -> [input, output, cache_read, cache_write, reasoning]
        self.cost = 0.0           # cost the agent itself reported
        self.messages = 0
        self.tool_calls = 0
        self.tool_errors = 0
        self.failed_tools = {}
        self.first = None
        self.last = None
        self.cwd = None

    def add(self, model, inp=0, out=0, cache_read=0, cache_write=0, reasoning=0, cost=0, when=None):
        usage = self.models.setdefault(model or "unknown", [0, 0, 0, 0, 0])
        for i, value in enumerate((inp, out, cache_read, cache_write, reasoning)):
            usage[i] += int(_num(value))
        self.cost += float(_num(cost))
        self.messages += 1
        self.seen(when)

    def seen(self, when):
        t = _epoch(when)
        if t:
            self.first = t if self.first is None else min(self.first, t)
            self.last = t if self.last is None else max(self.last, t)

    def tool_call(self, name, error=False):
        self.tool_calls += 1
        if error:
            self.tool_errors += 1
            self.failed_tools[name or "tool"] = self.failed_tools.get(name or "tool", 0) + 1

    def snapshot(self):
        return {"models": self.models, "cost": round(self.cost, 6), "messages": self.messages,
                "tool_calls": self.tool_calls, "tool_errors": self.tool_errors, "failed_tools": self.failed_tools,
                "first": self.first, "last": self.last, "cwd": self.cwd}


# ---------------------------------------------------------------- readers

def read_claude(files):
    """Claude Code: assistant lines carry message.usage. Streaming repeats a request: keep its last line."""
    sessions = {}
    for path in files:
        per_request = {}
        tool_names = {}
        session = None
        for data in _lines(path):
            sid = data.get("sessionId") or Path(path).stem
            session = sessions.setdefault(sid, Session("claude", sid))
            session.cwd = session.cwd or data.get("cwd")
            message = data.get("message") if isinstance(data.get("message"), dict) else {}
            if data.get("type") == "assistant" and isinstance(message.get("usage"), dict):
                key = data.get("requestId") or message.get("id") or data.get("uuid")
                per_request[(sid, key)] = (message.get("model"), message["usage"], data.get("timestamp"))
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_names[block.get("id")] = block.get("name")
            elif data.get("type") == "user" and isinstance(message.get("content"), list):
                for block in message["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        session.tool_call(tool_names.get(block.get("tool_use_id")), bool(block.get("is_error")))
            session.seen(data.get("timestamp"))
        for (sid, _), (model, usage, when) in per_request.items():
            if model == "<synthetic>":
                continue
            sessions[sid].add(model, usage.get("input_tokens"), usage.get("output_tokens"),
                              usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"), 0, 0, when)
    return sessions


def read_codex(files):
    """Codex: token_count events hold cumulative totals per session; the last one wins."""
    sessions = {}
    for path in files:
        sid, model, cwd, totals, when_last = Path(path).stem, None, None, None, None
        session = Session("codex", sid)
        for data in _lines(path):
            payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
            kind = data.get("type")
            session.seen(data.get("timestamp"))
            if kind == "session_meta":
                sid = payload.get("id") or sid
                cwd = payload.get("cwd") or cwd
            elif kind == "turn_context":
                model = payload.get("model") or model
                cwd = payload.get("cwd") or cwd
            elif kind == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info") or {}
                if isinstance(info.get("total_token_usage"), dict):
                    totals, when_last = info["total_token_usage"], data.get("timestamp")
            elif kind == "response_item" and payload.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
                session.tool_call(payload.get("name") or payload.get("type"))
        session.id, session.cwd = sid, cwd
        if totals:
            cached = _num(totals.get("cached_input_tokens"))
            # Codex input_tokens include the cached ones: store fresh input and cache read separately.
            session.add(model, _num(totals.get("input_tokens")) - cached, totals.get("output_tokens"), cached, 0,
                        totals.get("reasoning_output_tokens"), 0, when_last)
        sessions[sid] = session
    return sessions


def _opencode_message(sessions, data, sid_fallback=None):
    if not isinstance(data, dict) or data.get("role") != "assistant":
        return
    tokens = data.get("tokens") or {}
    cache = tokens.get("cache") or {}
    sid = data.get("sessionID") or sid_fallback or "unknown"
    session = sessions.setdefault(sid, Session("opencode", sid))
    session.cwd = session.cwd or (data.get("path") or {}).get("cwd") or (data.get("path") or {}).get("root")
    model = data.get("modelID") or (data.get("model") or {}).get("modelID") or (data.get("model") or {}).get("id")
    when = (data.get("time") or {}).get("completed") or (data.get("time") or {}).get("created")
    session.add(model, tokens.get("input"), tokens.get("output"), cache.get("read"), cache.get("write"),
                tokens.get("reasoning"), data.get("cost"), when)


def read_opencode(files):
    """OpenCode: SQLite (message.data JSON) in newer versions, one JSON file per message in older ones."""
    sessions = {}
    for path in files:
        path = Path(path)
        if path.suffix == ".db":
            uri = f"file:{path}?mode=ro"
            with sqlite3.connect(uri, uri=True) as db:
                columns = [row[1] for row in db.execute("PRAGMA table_info(message)")]
                if "data" not in columns:
                    raise UnsupportedFile("OpenCode database without a message.data column")
                sid_col = "session_id" if "session_id" in columns else ("sessionID" if "sessionID" in columns else None)
                query = f"SELECT data{', ' + sid_col if sid_col else ''} FROM message"
                for row in db.execute(query):
                    try:
                        data = json.loads(row[0])
                    except (TypeError, ValueError):
                        continue
                    _opencode_message(sessions, data, row[1] if sid_col else None)
        else:
            try:
                _opencode_message(sessions, json.loads(path.read_text(encoding="utf-8")), path.parent.name)
            except ValueError:
                continue
    return sessions


def read_pi(files):
    """Pi: assistant messages carry usage with its own cost; tool results carry isError."""
    sessions = {}
    for path in files:
        session = Session("pi", Path(path).stem)
        for data in _lines(path):
            if data.get("type") == "session":
                session.id = data.get("id") or session.id
                session.cwd = data.get("cwd")
                session.seen(data.get("timestamp"))
                continue
            message = data.get("message") if isinstance(data.get("message"), dict) else data
            role = message.get("role")
            if role == "assistant" and isinstance(message.get("usage"), dict):
                u = message["usage"]
                cost = (u.get("cost") or {}).get("total") if isinstance(u.get("cost"), dict) else u.get("cost")
                session.add(message.get("model"), u.get("input"), u.get("output"), u.get("cacheRead"), u.get("cacheWrite"),
                            0, cost, message.get("timestamp") or data.get("timestamp"))
            elif role == "toolResult":
                session.tool_call(message.get("toolName"), bool(message.get("isError")))
                session.seen(message.get("timestamp") or data.get("timestamp"))
            else:
                session.seen(data.get("timestamp"))
        sessions[session.id] = session
    return sessions


GENERIC_KEYS = {
    "input": ("input_tokens", "prompt_tokens", "inputTokens", "promptTokens", "input"),
    "output": ("output_tokens", "completion_tokens", "outputTokens", "completionTokens", "output"),
    "cache_read": ("cache_read_input_tokens", "cached_tokens", "cache_read_tokens", "cacheReadTokens", "cached_input_tokens"),
    "reasoning": ("reasoning_tokens", "reasoning_output_tokens", "reasoningTokens"),
}


def _find_usage(obj, depth=0):
    """(usage dict, model) found in a JSON object, looking a few levels down."""
    if not isinstance(obj, dict) or depth > 4:
        return None, None
    usage = obj.get("usage")
    if isinstance(usage, dict) and any(k in usage for keys in GENERIC_KEYS.values() for k in keys):
        return usage, obj.get("model") or obj.get("model_id") or obj.get("modelId")
    for value in obj.values():
        if isinstance(value, dict):
            found, model = _find_usage(value, depth + 1)
            if found:
                return found, model or obj.get("model")
    return None, None


def read_grok(files):
    """Grok Build: the session format is not documented. Best effort: any object with a usage block."""
    sessions = {}
    for path in files:
        sid = Path(path).parent.name if Path(path).parent.name != "sessions" else Path(path).stem
        session = sessions.setdefault(sid, Session("grok", sid))
        seen_ids = set()
        records = _lines(path) if str(path).endswith("l") else [json.loads(Path(path).read_text(encoding="utf-8"))]
        for data in records:
            usage, model = _find_usage(data)
            session.seen(data.get("timestamp") or data.get("created_at"))
            session.cwd = session.cwd or data.get("cwd")
            if not usage:
                continue
            uid = data.get("id") or data.get("response_id")
            if uid and uid in seen_ids:
                continue
            seen_ids.add(uid)
            pick = lambda name: next((usage[k] for k in GENERIC_KEYS[name] if k in usage), 0)
            session.add(model or "grok-build", pick("input"), pick("output"), pick("cache_read"), 0, pick("reasoning"),
                        usage.get("cost") if _num(usage.get("cost")) else 0, data.get("timestamp"))
    return sessions


# ---------------------------------------------------------------- discovery

def sources():
    claude = _home("CLAUDE_CONFIG_DIR", ".claude")
    codex = _home("CODEX_HOME", ".codex")
    pi = _home("PI_CODING_AGENT_DIR", ".pi", "agent")
    grok = _home("GROK_HOME", ".grok")
    opencode_dirs = [Path(os.environ["OPENCODE_DATA_DIR"]).expanduser()] if os.environ.get("OPENCODE_DATA_DIR") else [
        Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode",
        Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "opencode",
        Path.home() / "Library" / "Application Support" / "opencode"]
    return {
        "claude": (read_claude, [str(claude / "projects" / "**" / "*.jsonl")]),
        "codex": (read_codex, [str(codex / d / "**" / f"rollout-*.{ext}") for d in ("sessions", "archived_sessions") for ext in ("jsonl", "jsonl.zst")]),
        "opencode": (read_opencode, [str(d / p) for d in opencode_dirs for p in ("opencode*.db", "storage/message/**/*.json")]),
        "pi": (read_pi, [str(pi / "sessions" / "**" / "*.jsonl")]),
        "grok": (read_grok, [str(grok / "sessions" / "**" / e) for e in ("*.jsonl", "*.json")]),
    }


def find_files(patterns, days=None):
    cutoff = time.time() - days * 86400 if days else 0
    found = set()
    for pattern in patterns:
        for name in glob.glob(pattern, recursive=True):
            try:
                if os.path.getmtime(name) >= cutoff:
                    found.add(name)
            except OSError:
                continue
    return sorted(found)


# ---------------------------------------------------------------- import

def _delta(now, before):
    """What a session used since the last import."""
    before = before or {}
    models = {}
    for model, usage in now["models"].items():
        old = (before.get("models") or {}).get(model, [0] * 5)
        diff = [max(a - b, 0) for a, b in zip(usage, old)]
        if any(diff):
            models[model] = diff
    return {
        "models": models,
        "cost": max(now["cost"] - (before.get("cost") or 0), 0),
        "messages": max(now["messages"] - (before.get("messages") or 0), 0),
        "tool_calls": max(now["tool_calls"] - (before.get("tool_calls") or 0), 0),
        "tool_errors": max(now["tool_errors"] - (before.get("tool_errors") or 0), 0),
        "failed_tools": {k: v - (before.get("failed_tools") or {}).get(k, 0) for k, v in now["failed_tools"].items()
                         if v - (before.get("failed_tools") or {}).get(k, 0) > 0},
    }


def import_tool(tool, days=None, state=None):
    """Read one agent's sessions and return (records to append, files read, problems)."""
    reader, patterns = sources()[tool]
    state = state if state is not None else {}
    files_state = state.setdefault("files", {})
    sessions_state = state.setdefault("sessions", {})
    changed, problems = [], []
    for name in find_files(patterns, days):
        stat = os.stat(name)
        key = f"{tool}:{name}"
        if files_state.get(key) == [stat.st_size, int(stat.st_mtime)]:
            continue
        changed.append(name)
    sessions = {}  # one entry per (file, session): a file's usage only grows, so deltas stay correct
    for name in changed:
        try:
            for sid, session in reader([name]).items():
                sessions[f"{tool}:{name}:{sid}"] = session
        except UnsupportedFile as error:
            problems.append(f"{name}: {error}")
        except (OSError, sqlite3.Error) as error:
            problems.append(f"{name}: {type(error).__name__}: {error}")
    records = []
    for key, session in sessions.items():
        sid = session.id
        now = session.snapshot()
        delta = _delta(now, sessions_state.get(key))
        sessions_state[key] = now
        if not delta["models"] and not delta["tool_calls"]:
            continue
        totals = [sum(u[i] for u in delta["models"].values()) for i in range(5)]
        when = session.last or time.time()
        records.append({
            "ts": datetime.fromtimestamp(when).astimezone().isoformat(timespec="seconds"), "epoch": round(when, 1),
            "project": Path(session.cwd).name if session.cwd else tool, "kind": "usage", "tool": tool, "runner": tool,
            "session": sid, "model": max(delta["models"], key=lambda m: sum(delta["models"][m][:2])) if delta["models"] else "unknown",
            "by_model": delta["models"], "input_tokens": totals[0], "output_tokens": totals[1],
            "cache_read_tokens": totals[2], "cache_write_tokens": totals[3], "reasoning_tokens": totals[4],
            "tokens": (totals[0] + totals[1]) or None, "reported_cost": round(delta["cost"], 6) or None,
            "messages": delta["messages"], "tool_calls": delta["tool_calls"], "tool_errors": delta["tool_errors"],
            "failed_tools": sorted(delta["failed_tools"]),
        })
    for name in changed:
        stat = os.stat(name)
        files_state[f"{tool}:{name}"] = [stat.st_size, int(stat.st_mtime)]
    return records, changed, problems


def state_path():
    return factory_home() / "telemetry" / "agents-import-state.json"


def import_agents(tools, days=None):
    state = read_json(state_path()) or {}
    results = {}
    all_records = []
    for tool in tools:
        records, files, problems = import_tool(tool, days, state)
        results[tool] = (records, files, problems)
        all_records += records
    all_records.sort(key=lambda r: r["epoch"])
    if all_records:
        with (telemetry_dir() / "runs.jsonl").open("a") as handle:
            for record in all_records:
                handle.write(json.dumps(record) + "\n")
    write_json(state_path(), state)
    return results


def inspect_tool(tool, days=None):
    reader, patterns = sources()[tool]
    files = find_files(patterns, days)
    out = [f"{tool}: {len(files)} file(s) found"]
    out += [f"  pattern {p}" for p in patterns]
    if not files:
        return "\n".join(out)
    try:
        sessions = reader(files[-20:])
    except UnsupportedFile as error:
        return "\n".join(out + [f"  cannot read: {error}"])
    tokens = {}
    for s in sessions.values():
        for model, usage in s.models.items():
            tokens[model] = tokens.get(model, 0) + usage[0] + usage[1]
    out.append(f"  last {min(20, len(files))} file(s): {len(sessions)} session(s), models: " +
               (", ".join(f"{m} ({t} tokens)" for m, t in sorted(tokens.items(), key=lambda x: -x[1])) or "none recognized"))
    if not tokens and files:
        sample = files[-1]
        keys = {}
        try:
            for data in _lines(sample) if not sample.endswith((".db", ".json")) else []:
                k = ",".join(sorted(data.keys()))[:100]
                keys[k] = keys.get(k, 0) + 1
        except UnsupportedFile:
            pass
        out.append("  nothing recognized; line shapes of the newest file (keys only, no content):")
        out += [f"    {v:>5}  {k}" for k, v in sorted(keys.items(), key=lambda x: -x[1])[:8]]
    return "\n".join(out)


# ---------------------------------------------------------------- estimated cost

PRICES_HEADER = """# API-equivalent prices for the coding agents' usage, in USD per 1 million tokens.
# Used by factory stats for sessions whose agent does not report a cost itself (Claude Code, Codex, Grok Build).
# Pi and OpenCode report their own cost, which is used as is.
# On a flat subscription this is what the same work would cost on the API, not what you pay.
# Copy the rates from each provider's pricing page; the factory never hardcodes prices.
#
# Format:   model = input, output, cached_input
# The model may use * as a wildcard, for example: claude-sonnet-* = 3, 15, 0.3
# First matching line wins.
input_includes_cache = no
"""


def prices_path():
    return factory_home() / "prices.conf"


def estimate(record, rules):
    """Cost of one usage record: the agent's own figure when it has one, else the price file. (cost, missing models)."""
    if record.get("reported_cost"):
        return record["reported_cost"], set()
    from .copilot import price_for
    total, missing = 0.0, set()
    for model, usage in (record.get("by_model") or {}).items():
        price = price_for(model, rules)
        if not price:
            if usage[0] or usage[1]:
                missing.add(model)
            continue
        total += (usage[0] * price[0] + usage[1] * price[1] + usage[2] * price[2] + usage[3] * price[0]) / 1_000_000
    return total, missing


def init_prices(records):
    path = prices_path()
    from .copilot import load_prices, price_for
    models = sorted({m for r in records if r.get("kind") == "usage" and not r.get("reported_cost") for m in (r.get("by_model") or {})})
    if path.exists():
        rules, _, _ = load_prices(path)
        missing = [m for m in models if not price_for(m, rules)]
        if missing:
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\n# Models seen since the last time (fill in their rates)\n")
                handle.writelines(f"# {m} = input, output, cached_input\n" for m in missing)
        return path, missing
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [PRICES_HEADER, "# Models seen in your agents' sessions (fill in their rates and remove the #):"]
    lines += [f"# {m} = input, output, cached_input" for m in models] or ["# (none yet: run factory import all first)"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path, models


# ---------------------------------------------------------------- command

def cmd_import_agents(args):
    tools = list(TOOLS) if args.source == "all" else [args.source]
    if args.init_prices:
        from .common import read_jsonl
        target, models = init_prices(read_jsonl(telemetry_dir() / "runs.jsonl"))
        print(f"Prices file: {target}")
        print("Models to fill in: " + (", ".join(models) if models else "none"))
        return
    if args.inspect:
        print("\n".join(inspect_tool(t, args.days) for t in tools))
        return
    results = import_agents(tools, args.days)
    for tool in tools:
        records, files, problems = results[tool]
        tokens = sum(r["input_tokens"] + r["output_tokens"] for r in records)
        cached = sum(r["cache_read_tokens"] for r in records)
        print(f"{tool:<9} {len(files):>5} changed file(s), {len(records):>4} session update(s), "
              f"{tokens} tokens (+{cached} from cache)")
        for problem in problems[:5]:
            print(f"          skipped {problem}")
    print("See them with: factory stats --all")
