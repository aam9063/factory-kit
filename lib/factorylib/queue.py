"""Task queue, GitHub issue intake, autopilot loop and run statistics."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .common import FactoryError, cv, fdir, has, main_root, now, read_conf, run, slugify
from . import work


def queue_dir(root):
    path = fdir(root) / "queue"
    path.mkdir(exist_ok=True)
    return path


def list_items(root):
    folder = fdir(root) / "queue"
    if not folder.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]


def save_item(root, item):
    item["updated"] = now()
    (queue_dir(root) / f"{item['id']}.json").write_text(json.dumps(item, indent=2) + "\n")


def add_item(root, title, prompt, runner=None, model=None, issue=None):
    existing = list_items(root)
    if issue is not None and any(i.get("issue") == issue for i in existing):
        return None
    number = 1 + max([int(i["id"].split("-")[0]) for i in existing] or [0])
    item = {
        "id": f"{number:03d}-{slugify(title)[:40]}", "title": title, "prompt": prompt, "runner": runner, "model": model,
        "issue": issue, "status": "queued", "feature": slugify(title), "created": now(), "result": "",
    }
    save_item(root, item)
    return item


def stop_requested(root):
    return (fdir(root) / "STOP").exists()


def comment_issue(root, item, text):
    if item.get("issue") and has("gh"):
        run(["gh", "issue", "comment", str(item["issue"]), "--body", text], cwd=root)


def run_queue(root, conf, parallel=1, limit=None, quiet=True):
    pending = [i for i in list_items(root) if i["status"] == "queued"]
    if limit is not None:
        pending = pending[:limit]
    if not pending:
        print("Queue is empty.")
        return []
    lock = threading.Lock()
    results = []

    def worker(item):
        if stop_requested(root):
            return item
        item["status"] = "running"
        save_item(root, item)
        print(f"start   {item['id']}", flush=True)
        try:
            outcome = work.deliver(
                root, conf, item["feature"], item["prompt"], runner=item.get("runner"), model=item.get("model"),
                quiet=quiet, lock=lock, title=item["title"], issue=item.get("issue"),
            )
        except FactoryError as error:
            outcome = {"status": "error", "message": str(error), "pr_url": None}
        except Exception as error:  # keep one bad item from killing the whole queue
            outcome = {"status": "error", "message": f"{type(error).__name__}: {error}", "pr_url": None}
        status = outcome["status"]
        item["status"] = "done" if status in work.EXIT_OK else ("blocked" if status in work.EXIT_HUMAN else "failed")
        item["result"] = status + (f" {outcome['pr_url']}" if outcome.get("pr_url") else "")
        item["message"] = (outcome.get("message") or "")[:1500]
        save_item(root, item)
        print(f"{item['status']:<7} {item['id']}  {item['result']}", flush=True)
        comment_issue(root, item, f"factory: {status}" + (f" {outcome['pr_url']}" if outcome.get("pr_url") else ""))
        return item

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        for done in pool.map(worker, pending):
            results.append(done)
    return results


def pull_issues(root, label, limit):
    if not has("gh"):
        raise FactoryError("gh is required to read issues")
    res = run(["gh", "issue", "list", "--label", label, "--state", "open", "--limit", str(limit), "--json", "number,title,body"], cwd=root)
    if res.returncode != 0:
        raise FactoryError("gh issue list failed: " + res.stderr.strip())
    added = 0
    for issue in json.loads(res.stdout or "[]"):
        prompt = f"{issue['title']}\n\n{issue.get('body') or ''}".strip()
        if add_item(root, issue["title"], prompt, issue=issue["number"]):
            added += 1
    return added


def cmd_queue(args):
    root = main_root(args.project)
    conf = read_conf(root)
    if args.action == "add":
        if not args.title:
            raise FactoryError("usage: factory queue add \"title\" [--prompt TEXT | --prompt-file FILE]")
        prompt = work.read_task(args) if (args.prompt or args.prompt_file) else args.title
        item = add_item(root, args.title, prompt, runner=args.runner, model=args.model)
        print(f"Queued {item['id']}")
    elif args.action == "list":
        items = list_items(root)
        if not items:
            print("Queue is empty.")
        for item in items:
            print(f"{item['id']:<34} {item['status']:<8} {item.get('result', '')}")
    elif args.action == "pull":
        print(f"Added {pull_issues(root, args.label, args.limit)} issue(s) from label '{args.label}'.")
    elif args.action == "run":
        results = run_queue(root, conf, parallel=args.parallel, limit=args.limit)
        bad = [r for r in results if r["status"] == "failed"]
        raise SystemExit(1 if bad else 0)
    elif args.action == "clear":
        removed = 0
        for item in list_items(root):
            if item["status"] in ("done", "failed", "blocked"):
                (queue_dir(root) / f"{item['id']}.json").unlink()
                removed += 1
        print(f"Removed {removed} finished item(s).")


def cmd_autopilot(args):
    root = main_root(args.project)
    conf = read_conf(root)
    stop_file = fdir(root) / "STOP"
    if stop_file.exists():
        stop_file.unlink()
    print(f"autopilot: up to {args.max_features} feature(s) in total. Create {stop_file} to stop it.", flush=True)
    processed = 0
    while processed < args.max_features:
        if stop_requested(root):
            print("autopilot: STOP file found, stopping.")
            break
        if args.pull_issues:
            added = pull_issues(root, args.label, 20)
            if added:
                print(f"autopilot: pulled {added} issue(s)", flush=True)
        queued = [i for i in list_items(root) if i["status"] == "queued"]
        if queued:
            batch = min(len(queued), args.max_features - processed)
            run_queue(root, conf, parallel=args.parallel, limit=batch)
            processed += batch
        elif args.once:
            print("autopilot: nothing queued.")
            break
        if args.once:
            break
        if processed >= args.max_features:
            break
        time.sleep(args.interval)
    print(f"autopilot: finished after {processed} feature(s).")


def cmd_stats(args):
    root = main_root(args.project)
    path = fdir(root) / "runs.jsonl"
    if not path.exists():
        print("No runs recorded yet.")
        return
    groups = {}
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record["kind"] not in ("implement", "review"):
            continue
        key = (record["kind"], record.get("runner", ""), record.get("model") or "default")
        g = groups.setdefault(key, {"runs": 0, "ok": 0, "seconds": 0.0})
        g["runs"] += 1
        g["seconds"] += record.get("seconds", 0)
        if record["kind"] == "implement":
            g["ok"] += 1 if record.get("rc") == 0 and record.get("result") != "BLOCKED" and record.get("ahead", 0) > 0 else 0
        else:
            g["ok"] += 1 if record.get("verdict") == "PASS" else 0
    print(f"{'kind':<10} {'runner':<14} {'model':<22} {'runs':>5} {'ok':>5} {'avg s':>8}")
    for (kind, runner, model), g in sorted(groups.items()):
        print(f"{kind:<10} {runner:<14} {model:<22} {g['runs']:>5} {g['ok']:>5} {g['seconds'] / g['runs']:>8.1f}")
    print("\nok = implement runs that exited cleanly with commits, review runs with verdict PASS.")
