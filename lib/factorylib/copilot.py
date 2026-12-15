"""Import GitHub Copilot telemetry (VS Code Copilot Chat and Copilot CLI) into the factory telemetry.

Copilot can write OpenTelemetry signals to a local JSON-lines file (exporterType "file"), so no collector, server
or Docker is needed. This module reads that file, groups spans by trace (one agent interaction), and writes one
record per interaction to ~/.factory/telemetry/runs.jsonl with kind "copilot": model, tokens, time, LLM calls and
tool calls with their errors. It never reads prompt or response content, and Copilot does not capture it by default.

The exact line format of the file exporter is not documented in detail, so the parser accepts the two common
shapes: OTLP JSON (resourceSpans / scopeSpans / spans) and flat span objects (name, attributes, duration).
Run `factory import copilot --inspect` to see what the file contains if nothing is imported.
"""
import fnmatch
import json
import os
import time
from datetime import datetime
from pathlib import Path

from .common import factory_home, read_json, telemetry_dir, write_json

MAX_REMEMBERED = 50_000


def default_file():
    env = os.environ.get("COPILOT_OTEL_FILE_EXPORTER_PATH")
    return Path(env) if env else factory_home() / "copilot" / "otel.jsonl"


# ---------------------------------------------------------------- parsing

def _otlp_value(value):
    if not isinstance(value, dict):
        return value
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in value:
            return value[key]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return value["intValue"]
    if "arrayValue" in value:
        return [_otlp_value(v) for v in value["arrayValue"].get("values", [])]
    return None


def _attributes(raw):
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {item.get("key"): _otlp_value(item.get("value")) for item in raw if isinstance(item, dict)}
    return {}


def _seconds(value, unit):
    """Convert a timestamp or duration to seconds. unit: 'ns', 'us', or 'hr' ([seconds, nanoseconds])."""
    if value is None:
        return None
    if isinstance(value, list) and len(value) == 2:
        return float(value[0]) + float(value[1]) / 1e9
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number / 1e9 if unit == "ns" else number / 1e6


def _span_from_otlp(span):
    start = _seconds(span.get("startTimeUnixNano"), "ns")
    end = _seconds(span.get("endTimeUnixNano"), "ns")
    status = span.get("status") or {}
    return {
        "trace": span.get("traceId"), "id": span.get("spanId"), "parent": span.get("parentSpanId") or None,
        "name": span.get("name", ""), "attrs": _attributes(span.get("attributes")),
        "start": start, "seconds": (end - start) if start and end else None,
        "error": status.get("code") in (2, "STATUS_CODE_ERROR", "ERROR"),
    }


def _span_from_flat(span):
    context = span.get("spanContext") or {}
    start = _seconds(span.get("startTime"), "hr") if isinstance(span.get("startTime"), list) else _seconds(span.get("timestamp"), "us")
    duration = _seconds(span.get("duration"), "hr" if isinstance(span.get("duration"), list) else "us")
    status = span.get("status") or {}
    return {
        "trace": span.get("traceId") or context.get("traceId"),
        "id": span.get("id") or span.get("spanId") or context.get("spanId"),
        "parent": span.get("parentId") or span.get("parentSpanId") or (span.get("parentSpanContext") or {}).get("spanId") or None,
        "name": span.get("name", ""), "attrs": _attributes(span.get("attributes")),
        "start": start, "seconds": duration,
        "error": status.get("code") in (2, "ERROR", "STATUS_CODE_ERROR"),
    }


def parse_line(line):
    """Spans found in one line of the file (metrics and logs are ignored)."""
    try:
        data = json.loads(line)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    if "resourceSpans" in data:
        spans = []
        for resource in data.get("resourceSpans") or []:
            for scope in resource.get("scopeSpans") or resource.get("instrumentationLibrarySpans") or []:
                spans += [_span_from_otlp(s) for s in scope.get("spans") or []]
        return spans
    if "name" in data and ("traceId" in data or "spanContext" in data) and ("duration" in data or "startTime" in data):
        return [_span_from_flat(data)]
    if "spanId" in data and "startTimeUnixNano" in data:
        return [_span_from_otlp(data)]
    return []


# ---------------------------------------------------------------- grouping

def _num(attrs, *keys):
    for key in keys:
        value = attrs.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return 0


def _kind(span):
    operation = str(span["attrs"].get("gen_ai.operation.name", "")).lower()
    name = span["name"].lower()
    if operation == "invoke_agent" or name.startswith("invoke_agent"):
        return "agent"
    if operation in ("chat", "text_completion", "generate_content") or name.startswith("chat"):
        return "llm"
    if operation == "execute_tool" or name.startswith("execute_tool"):
        return "tool"
    return "other"


def summarize(trace_id, spans):
    """One telemetry record for one trace (one agent interaction or one standalone model call)."""
    llm = [s for s in spans if _kind(s) == "llm"]
    tools = [s for s in spans if _kind(s) == "tool"]
    agents = [s for s in spans if _kind(s) == "agent"]
    if not llm and not agents:
        return None
    root = agents[0] if agents else min(spans, key=lambda s: s["start"] or 0)
    starts = [s["start"] for s in spans if s["start"]]
    ends = [s["start"] + s["seconds"] for s in spans if s["start"] and s["seconds"]]
    seconds = root["seconds"] or ((max(ends) - min(starts)) if starts and ends else 0)
    models, by_model = {}, {}
    for s in llm:
        model = s["attrs"].get("gen_ai.response.model") or s["attrs"].get("gen_ai.request.model") or "unknown"
        models[model] = models.get(model, 0) + 1
        usage = by_model.setdefault(model, [0, 0, 0])
        usage[0] += int(_num(s["attrs"], "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"))
        usage[1] += int(_num(s["attrs"], "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens"))
        usage[2] += int(_num(s["attrs"], "gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cache_read_input_tokens"))
    tokens_in = sum(_num(s["attrs"], "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens") for s in llm)
    tokens_out = sum(_num(s["attrs"], "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens") for s in llm)
    cache_read = sum(_num(s["attrs"], "gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cache_read_input_tokens") for s in llm)
    failed = sorted({str(s["attrs"].get("gen_ai.tool.name") or s["name"].replace("execute_tool", "").strip() or "tool")
                     for s in tools if s["error"]})
    start = min(starts) if starts else time.time()
    return {
        "ts": datetime.fromtimestamp(start).astimezone().isoformat(timespec="seconds"),
        "epoch": round(start, 1), "project": "copilot", "kind": "copilot", "runner": "copilot",
        "model": max(models, key=models.get) if models else "unknown", "trace": trace_id,
        "agent": root["attrs"].get("gen_ai.agent.name") or ("agent" if agents else "chat"),
        "conversation": root["attrs"].get("gen_ai.conversation.id"),
        "seconds": round(seconds or 0, 1), "llm_calls": len(llm), "tool_calls": len(tools),
        "tool_errors": sum(1 for s in tools if s["error"]), "failed_tools": failed,
        "input_tokens": int(tokens_in), "output_tokens": int(tokens_out), "cache_read_tokens": int(cache_read),
        "tokens": int(tokens_in + tokens_out) or None, "cost": None, "by_model": by_model,
        "error": any(s["error"] for s in llm + agents),
    }


def import_file(path, settle_seconds=120, now=None):
    """Import complete traces from the file. Returns (new records, traces skipped as already imported)."""
    path = Path(path)
    if not path.exists():
        return [], 0
    traces = {}
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            for span in parse_line(line):
                if span["trace"]:
                    traces.setdefault(span["trace"], []).append(span)
    state_path = factory_home() / "copilot" / "import-state.json"
    state = read_json(state_path) or {}
    seen = set(state.get("traces", []))
    now = now or time.time()
    records, skipped = [], 0
    for trace_id, spans in traces.items():
        if trace_id in seen:
            skipped += 1
            continue
        has_root = any(not s["parent"] for s in spans)
        last = max((s["start"] or 0) + (s["seconds"] or 0) for s in spans)
        if not has_root and now - last < settle_seconds:
            continue  # the interaction may still be running: import it next time
        record = summarize(trace_id, spans)
        seen.add(trace_id)
        if record:
            records.append(record)
    records.sort(key=lambda r: r["epoch"])
    if records:
        with (telemetry_dir() / "runs.jsonl").open("a") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(state_path, {"traces": sorted(seen)[-MAX_REMEMBERED:], "file": str(path), "last_import": now})
    return records, skipped


# ---------------------------------------------------------------- AI Credits estimate

PRICES_HEADER = """# Copilot AI Credits estimate: prices per model, in USD per 1 million tokens.
# Since June 2026 Copilot bills GitHub AI Credits by tokens (input, output, cached) at the published rate of
# each model. Copy the rates from GitHub's Copilot billing documentation and keep them up to date: the factory
# never hardcodes prices because they change.
#
# Format:   model = input, output, cached_input
# The model may use * as a wildcard, for example: claude-sonnet-* = 3, 15, 0.3
# First matching line wins. Lines starting with # are comments.
#
# Monthly AI Credits included in your plan, in USD (for "this month: X of Y").
allowance = 0
# Whether the input tokens Copilot reports already include the cached ones (OpenTelemetry GenAI convention: yes).
input_includes_cache = yes
"""


def prices_path():
    return factory_home() / "copilot" / "prices.conf"


def load_prices(path=None):
    """(list of (pattern, input, output, cached)), allowance, input_includes_cache). Empty when no file."""
    path = Path(path) if path else prices_path()
    rules, allowance, includes = [], 0.0, True
    if not path.exists():
        return rules, allowance, includes
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip() if not raw.strip().startswith("#") else ""
        if not line or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "allowance":
            allowance = float(value or 0)
        elif key == "input_includes_cache":
            includes = value.lower() in ("yes", "on", "true", "1")
        else:
            parts = [p.strip() for p in value.split(",") if p.strip()]
            try:
                numbers = [float(p) for p in parts[:3]]
            except ValueError:
                continue
            if len(numbers) >= 2:  # without a cached rate, cached input is priced as normal input
                rules.append((key, numbers[0], numbers[1], numbers[2] if len(numbers) == 3 else numbers[0]))
    return rules, allowance, includes


def price_for(model, rules):
    for pattern, inp, out, cached in rules:
        if fnmatch.fnmatchcase(model, pattern) or model == pattern:
            return inp, out, cached
    return None


def estimate(record, rules, includes_cache=True):
    """Estimated credits (USD) of one copilot record, and the models without a price."""
    usage = record.get("by_model") or {record.get("model") or "unknown": [
        record.get("input_tokens", 0), record.get("output_tokens", 0), record.get("cache_read_tokens", 0)]}
    total, missing = 0.0, set()
    for model, (inp, out, cached) in usage.items():
        price = price_for(model, rules)
        if not price:
            if inp or out:
                missing.add(model)
            continue
        fresh = max(inp - cached, 0) if includes_cache else inp
        total += (fresh * price[0] + cached * price[2] + out * price[1]) / 1_000_000
    return total, missing


def init_prices(records):
    path = prices_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    models = sorted({m for r in records if r.get("kind") == "copilot" for m in (r.get("by_model") or {r.get("model"): 0})})
    if path.exists():
        rules, _, _ = load_prices()
        missing = [m for m in models if m and not price_for(m, rules)]
        if missing:
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\n# Models seen since the last time (fill in their rates)\n")
                handle.writelines(f"# {m} = input, output, cached_input\n" for m in missing)
        return path, missing
    lines = [PRICES_HEADER, "", "# Models seen in your Copilot telemetry (fill in their rates and remove the #):"]
    lines += [f"# {m} = input, output, cached_input" for m in models if m] or ["# (none yet: run factory import copilot first)"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path, models


# ---------------------------------------------------------------- commands

def settings_snippet(path):
    return "\n".join([
        "// VS Code settings.json (Copilot Chat): write telemetry to a local file, no server needed",
        '"github.copilot.chat.otel.enabled": true,',
        '"github.copilot.chat.otel.exporterType": "file",',
        f'"github.copilot.chat.otel.outfile": {json.dumps(str(path))},',
        '"github.copilot.chat.otel.captureContent": false',
        "",
        "// Copilot CLI: set this environment variable before running copilot",
        f"COPILOT_OTEL_FILE_EXPORTER_PATH={path}",
    ])


def inspect(path, limit=5):
    path = Path(path)
    if not path.exists():
        return f"{path} does not exist yet. Use Copilot Chat after enabling the settings, then try again."
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out = [f"{path}: {len(lines)} line(s)"]
    shapes = {}
    for line in lines:
        try:
            data = json.loads(line)
            key = ",".join(sorted(data.keys()))[:120] if isinstance(data, dict) else type(data).__name__
        except ValueError:
            key = "not JSON"
        shapes[key] = shapes.get(key, 0) + 1
    out.append("Line shapes (top-level keys):")
    out += [f"  {count:>6}  {shape}" for shape, count in sorted(shapes.items(), key=lambda x: -x[1])[:limit]]
    spans = [s for line in lines for s in parse_line(line)]
    out.append(f"Spans recognized: {len(spans)}")
    names = {}
    for s in spans:
        names[s["name"]] = names.get(s["name"], 0) + 1
    out += [f"  {count:>6}  {name}" for name, count in sorted(names.items(), key=lambda x: -x[1])[:limit * 2]]
    if not spans:
        out.append("No spans recognized. Send these shapes (not the file: it may contain internal data) to update the parser.")
    return "\n".join(out)


def cmd_import_copilot(args):
    path = Path(args.file).expanduser() if args.file else default_file()
    if args.print_settings:
        path.parent.mkdir(parents=True, exist_ok=True)
        print(settings_snippet(path.resolve()))
        return
    if args.inspect:
        print(inspect(path))
        return
    if args.init_prices:
        from .common import read_jsonl
        target, models = init_prices(read_jsonl(telemetry_dir() / "runs.jsonl"))
        print(f"Prices file: {target}")
        print("Models to fill in: " + (", ".join(models) if models else "none"))
        return
    records, skipped = import_file(path)
    if not path.exists():
        print(f"{path} does not exist yet. Run: factory import copilot --print-settings")
        return
    tokens = sum(r["input_tokens"] + r["output_tokens"] for r in records)
    print(f"Imported {len(records)} Copilot interaction(s), {tokens} tokens. {skipped} already imported.")
    if records:
        print("See them with: factory stats --all")
    if args.truncate and path.exists():
        path.write_text("")
        print(f"{path} emptied.")
