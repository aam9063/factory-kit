"""Task queue, GitHub issue intake, autopilot loop and run statistics."""
import json
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .common import FactoryError, all_states, fdir, has, main_root, now, read_conf, read_json, run, slugify, write_json
from . import work


def queue_dir(root):
    path = fdir(root) / "queue"
    path.mkdir(exist_ok=True)
    return path


def list_items(root):
    folder = fdir(root) / "queue"
    if not folder.exists():
        return []
    items = (read_json(p) for p in sorted(folder.glob("*.json")))
    return [item for item in items if item]


def save_item(root, item, render=True):
    item["updated"] = now()
    write_json(queue_dir(root) / f"{item['id']}.json", item)
    if render:
        try:
            from .backlog import render_board
            render_board(root)
        except Exception:  # the board is a view: never let it break the queue
            pass


def add_item(root, title, prompt, runner=None, model=None, issue=None, feature=None, after=None, extra=None):
    existing = list_items(root)
    if issue is not None and any(i.get("issue") == issue for i in existing):
        return None
    feature = slugify(feature or title)
    number = 1 + max([int(i["id"].split("-")[0]) for i in existing] or [0])
    item = {
        "id": f"{number:03d}-{feature[:40]}", "title": title, "prompt": prompt, "runner": runner, "model": model,
        "issue": issue, "status": "queued", "feature": feature, "after": [slugify(a) for a in after or []],
        "created": now(), "result": "", **(extra or {}),
    }
    save_item(root, item)
    return item


def reconcile(root):
    """Bring queue items in line with the features they deliver.

    factory go, approve --run and ship change a feature without touching its queue item. Without this, a later
    queue run would deliver a shipped feature again, or a story would stay blocked after its plan was approved."""
    states = {s["name"]: s for s in all_states(root)}
    changed = []
    for item in list_items(root):
        state = states.get(item["feature"])
        if item["status"] == "running" or not state:
            continue
        status = state.get("status")
        new = None
        if status in work.EXIT_OK and item["status"] != "done":
            new = "done"
        elif status == "approved" and item["status"] in ("blocked", "failed"):
            new = "queued"  # plan approved without --run: the queue may deliver it now
        elif status == "plan-review" and item["status"] == "queued":
            new = "blocked"
        if new:
            item["status"] = new
            item["result"] = status + (f" {state['pr_url']}" if state.get("pr_url") else "")
            item["message"] = f"updated from the feature state ({status})"
            save_item(root, item, render=False)
            changed.append(item)
    return changed


def waiting_for(item, states):
    """Dependencies of a queue item that are not merged into the integration branch yet."""
    return [d for d in item.get("after") or [] if (states.get(d) or {}).get("status") != "merged"]


def stop_requested(root):
    return (fdir(root) / "STOP").exists()


def comment_issue(root, item, text):
    if item.get("issue") and has("gh"):
        run(["gh", "issue", "comment", str(item["issue"]), "--body", text], cwd=root)


def run_queue(root, conf, parallel=1, limit=None, quiet=True):
    """Deliver queued items in order, as soon as their dependencies are merged, up to `parallel` at a time."""
    try:
        from .backlog import refresh
        refresh(root, conf)
    except Exception:
        pass
    if not [i for i in list_items(root) if i["status"] == "queued"]:
        print("Queue is empty.")
        return []
    lock = threading.Lock()
    results, running, started = [], {}, 0
    down = {}  # a runner out of quota fails every item the same way: stop starting new ones

    def worker(item):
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
        if status == "runner-unavailable":
            down["why"] = outcome.get("message", "")
        item["status"] = "done" if status in work.EXIT_OK else ("blocked" if status in work.EXIT_HUMAN else "failed")
        item["result"] = status + (f" {outcome['pr_url']}" if outcome.get("pr_url") else "")
        item["message"] = (outcome.get("message") or "")[:1500]
        save_item(root, item)
        print(f"{item['status']:<7} {item['id']}  {item['result']}", flush=True)
        comment_issue(root, item, f"factory: {status}" + (f" {outcome['pr_url']}" if outcome.get("pr_url") else ""))
        return item

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        while True:
            can_start = not stop_requested(root) and (limit is None or started < limit)
            if can_start and down:
                print(f"stop    a runner is unavailable, no new items start: {down['why'][:300]}", flush=True)
                can_start = False
            if can_start:
                over = work.budget_problem(root, conf)
                if over:
                    print(f"stop    {over}", flush=True)
                    can_start = False
            if can_start:
                states = {s["name"]: s for s in all_states(root)}
                busy = {i["feature"] for i in running.values()}
                for item in [i for i in list_items(root) if i["status"] == "queued"]:
                    if len(running) >= max(1, parallel) or (limit is not None and started >= limit):
                        break
                    if item["feature"] in busy or waiting_for(item, states):
                        continue
                    item["status"] = "running"
                    save_item(root, item)
                    running[pool.submit(worker, item)] = item
                    busy.add(item["feature"])
                    started += 1
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                running.pop(future)
                results.append(future.result())
                try:
                    from .backlog import refresh
                    refresh(root, conf)
                except Exception:
                    pass
    states = {s["name"]: s for s in all_states(root)}
    for item in [i for i in list_items(root) if i["status"] == "queued"]:
        deps = waiting_for(item, states)
        if deps:
            print(f"waiting {item['id']}  needs {', '.join(deps)} merged first", flush=True)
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
        after = [a.strip() for a in (args.after or "").split(",") if a.strip()]
        item = add_item(root, args.title, prompt, runner=args.runner, model=args.model, after=after)
        print(f"Queued {item['id']}")
    elif args.action == "list":
        reconcile(root)
        items = list_items(root)
        if not items:
            print("Queue is empty.")
        states = {s["name"]: s for s in all_states(root)}
        for item in items:
            deps = waiting_for(item, states) if item["status"] == "queued" else []
            extra = f"waiting for {', '.join(deps)}" if deps else item.get("result", "")
            print(f"{item['id']:<34} {item['status']:<8} {extra}")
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
        over = work.budget_problem(root, conf)
        if over:
            print(f"autopilot: {over}, stopping.")
            break
        if args.pull_issues:
            added = pull_issues(root, args.label, 20)
            if added:
                print(f"autopilot: pulled {added} issue(s)", flush=True)
        queued = [i for i in list_items(root) if i["status"] == "queued"]
        started = run_queue(root, conf, parallel=args.parallel, limit=args.max_features - processed) if queued else []
        processed += len(started)
        if not started and args.once:
            print("autopilot: nothing ready to start." if queued else "autopilot: nothing queued.")
            break
        if not started and queued:
            print(f"autopilot: {len(queued)} item(s) waiting for dependencies or your review; checking again in {args.interval} s.", flush=True)
        if args.once:
            break
        if processed >= args.max_features:
            break
        time.sleep(args.interval)
    print(f"autopilot: finished after {processed} feature(s).")
