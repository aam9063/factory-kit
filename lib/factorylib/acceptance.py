"""Sealed acceptance checks.

Before a feature is implemented, a separate agent (ideally another model) writes acceptance tests from the task in a
throwaway checkout of the base code. The tests are stored outside the project, in ~/.factory/acceptance, so the
implementer never sees them. It only receives the interface contract they rely on. After the gates, the factory puts
the tests into the feature worktree for one run, removes them again, and reports failures as symptoms (the
SYMPTOM: messages the author wrote), never as the tests themselves.

With acceptance_regression = on, the suites of features already merged run too, so a new feature cannot silently
break an old feature's acceptance criteria.
"""
import hashlib
import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from .common import (
    FactoryError, cv, factory_home, fdir, git, is_on, load_state, log_run, main_root, now, parse_usage, read_conf,
    read_json, run, run_dir, say, slugify, stamp, write_json,
)

CONTRACT_FILE = "FACTORY_CONTRACT.md"
MAX_SYMPTOMS = 8
_git_lock = threading.Lock()  # parallel features add and remove scratch worktrees

AUTHOR_PROMPT = """You are the acceptance author in an automated software factory, running unattended in a throwaway
checkout of the base code. Another agent will implement the task afterwards. It will never see the tests you write:
the factory keeps them sealed, runs them after the implementation and reports failures back only as symptoms.

## Task

{task}

## What to produce

1. Read the code the task touches (targeted searches, not whole-repo reads). Use the project's existing test
   framework, helpers and conventions. The test command is: {command}
2. Write acceptance tests for every acceptance criterion in the task, plus the edge cases it implies (empty and
   invalid input, limits, errors, permissions). Test observable behavior through public interfaces (functions,
   endpoints, CLI, components), never private details or exact wording that the task does not fix.
3. Put every new file inside one folder named {folder}, placed where the test command collects tests.
4. Give every assertion a failure message that starts with SYMPTOM: and reads like a bug report: the input, what
   should happen and what happened. Example: SYMPTOM: apply_discount(40.0, "save10") should return 36.0, got 40.0
   Never mention file names or test names in it.
5. Write {contract} in the root of the checkout: the public interface your tests rely on (module paths, function
   names and signatures, routes and payloads, CLI flags, component props, error types). Only what the tests need.
   The implementer receives this file, not the tests, so it must be precise.
6. Do not modify existing files. Do not commit. You may run the test command: the tests should fail now, because the
   feature does not exist yet.

End your final message with exactly one line: RESULT: DONE, or RESULT: BLOCKED followed by the reason when the task
has nothing that can be tested automatically.
"""


# ---------------------------------------------------------------- storage

def project_key(root):
    root = Path(root).resolve()
    return f"{slugify(root.name)}-{hashlib.sha1(str(root).encode()).hexdigest()[:8]}"


def store(root):
    """Sealed suites live outside the project, so no agent working in a worktree can read them."""
    path = factory_home() / "acceptance" / project_key(root)
    path.mkdir(parents=True, exist_ok=True)
    return path


def suite_dir(root, name):
    return store(root) / slugify(name)


def load_suite(root, name):
    return read_json(suite_dir(root, name) / "meta.json")


def save_suite(root, name, meta):
    folder = suite_dir(root, name)
    folder.mkdir(parents=True, exist_ok=True)
    meta["updated"] = now()
    write_json(folder / "meta.json", meta)


def all_suites(root):
    suites = []
    for meta_file in sorted(store(root).glob("*/meta.json")):
        meta = read_json(meta_file)
        if meta:
            suites.append(meta)
    return suites


def deny_rules(root):
    """Claude Code permission rules that keep agents away from the sealed suites."""
    path = str(store(root).parent)
    return [f"Read(/{path}/**)"]


def folder_name(name):
    return f"acceptance-{slugify(name)}"


# ---------------------------------------------------------------- commands and parsing

def command(conf, files):
    """The test command for some files. {files} is replaced; otherwise the files are appended."""
    cmd = cv(conf, "acceptance_cmd") or cv(conf, "test_red_cmd") or conf.get("test", "").strip()
    if not cmd:
        return ""
    quoted = " ".join(shlex.quote(f) for f in files)
    return cmd.replace("{files}", quoted) if "{files}" in cmd else f"{cmd} {quoted}"


def symptoms(output, hide=()):
    """Bug-report lines from a failing run. Never the test code, never the sealed file names."""
    found = []
    for line in output.splitlines():
        if "SYMPTOM:" in line:
            text = line.split("SYMPTOM:", 1)[1].strip().strip("'\"").strip()
            if text:
                found.append(text)
    if not found:
        names = re.findall(r"^FAILED \S+::(\S+)", output, re.M)
        names += re.findall(r"^\s*[✕×✗]\s+(.+?)(?:\s+\(\d+\s*m?s\))?\s*$", output, re.M)
        names += re.findall(r"^\s*●\s+(.+?)\s*$", output, re.M)
        found += [f"the acceptance check '{n.replace('_', ' ').strip()}' fails" for n in names]
        errors = re.findall(r"^\s*(?:E\s+)?([A-Za-z_.]*(?:Error|Exception): .+)$", output, re.M)
        found += [e.strip() for e in errors[:3]]
    clean = []
    for item in found:
        if any(h and h in item for h in hide):
            continue
        item = item[:300]
        if item not in clean:
            clean.append(item)
    return clean[:MAX_SYMPTOMS]


# ---------------------------------------------------------------- authoring

def wanted(conf, task):
    mode = cv(conf, "acceptance").lower()
    if mode in ("off", "false", "no", "0"):
        return False
    if mode in ("on", "always", "true", "yes", "1"):
        return True
    # auto: only when the task states criteria an author can test
    return bool(re.search(r"acceptance|criteri|given\b.*\bwhen\b|\bdado\b|should\b|must\b", task, re.I | re.S))


def prepare(root, conf, state, task, quiet=False, retry=False):
    """Write the sealed suite for a feature once. Returns the suite meta, or None when there is none.

    retry: write it again when the last attempt failed for a reason outside the author (runner broken or unavailable)."""
    from . import work

    name = state["name"]
    existing = load_suite(root, name)
    if existing and existing.get("status") in ("active", "merged"):
        return existing
    retryable = ("failed", "unavailable") if retry else ()
    if existing and existing.get("status") in ("vacuous", "dropped", "blocked", "failed", "unavailable") \
            and existing.get("status") not in retryable:
        return None
    if not wanted(conf, task):
        return None
    probe_cmd = command(conf, ["{files}"])
    if not probe_cmd:
        save_suite(root, name, {"name": name, "status": "failed", "note": "no test command configured"})
        return None
    bref = work.base_ref(root, conf, state["base"])
    scratch = work.worktrees_root(root, conf) / f".acc-{name}"
    with _git_lock:
        if scratch.exists():
            git("worktree", "remove", "--force", str(scratch), cwd=root)
        added = git("worktree", "add", "--detach", str(scratch), bref, cwd=root)
    if added.returncode != 0:
        say(f"  [{name}] acceptance skipped: {added.stderr.strip()}", quiet)
        return None
    try:
        setup_cmd = cv(conf, "setup")
        if setup_cmd and run(setup_cmd, cwd=scratch).returncode != 0:
            save_suite(root, name, {"name": name, "status": "failed", "note": "setup failed in the scratch checkout"})
            return None
        folder = run_dir(root, name)
        label = stamp()
        prompt_file = folder / f"{label}-acceptance.prompt.md"
        prompt_file.write_text(AUTHOR_PROMPT.format(task=task.strip(), folder=folder_name(name), contract=CONTRACT_FILE,
                                                    command=probe_cmd.replace("'{files}'", "{files}")))
        runner, model, _ = work.resolve(root, conf, "acceptance")
        say(f"  [{name}] acceptance author with runner '{runner}'" + (f", model {model}" if model else ""), quiet)
        code, output, seconds, timed_out = work.run_logged(work.build_command(root, conf, runner, model, prompt_file),
                                                           scratch, folder / f"{label}-acceptance.log",
                                                           int(cv(conf, "timeout")), quiet)
        text, cost, tokens = parse_usage(output)
        result = work.parse_result(text)
        log_run(root, {"kind": "acceptance-author", "feature": name, "runner": runner, "model": model, "rc": code,
                       "seconds": seconds, "result": result, "cost": cost, "tokens": tokens})
        down = work.unavailable(text) if result is None and not timed_out else ""
        if down:
            save_suite(root, name, {"name": name, "status": "unavailable", "note": down,
                                    "author": {"runner": runner, "model": model}})
            say(f"  [{name}] the acceptance author runner '{runner}' is unavailable: {down}", False)
            return None
        if code != 0 or result == "BLOCKED":
            why = "timed out" if timed_out else ("author reported BLOCKED" if result == "BLOCKED" else f"runner exited {code}")
            save_suite(root, name, {"name": name, "status": "blocked" if result == "BLOCKED" else "failed", "note": why,
                                    "author": {"runner": runner, "model": model}})
            if result == "BLOCKED":
                say(f"  [{name}] no sealed acceptance suite ({why}). Continuing with the gates only.", quiet)
            else:  # a broken author is a factory problem: never silent, whatever quiet says
                say(f"  [{name}] WARNING: the acceptance author failed ({why}, runner '{runner}'). There is NO sealed "
                    f"acceptance suite for this feature. Check the runner: factory runners", False)
            return None
        # Collect what the author created. Edits to existing files are discarded.
        rows = git("status", "--porcelain", "--untracked-files=all", cwd=scratch).stdout.splitlines()
        new_files = [r[3:] for r in rows if r.startswith("??")]
        contract = ""
        if CONTRACT_FILE in new_files:
            contract = (scratch / CONTRACT_FILE).read_text(errors="replace")[:12000]
            new_files.remove(CONTRACT_FILE)
        tag = folder_name(name)
        tests = [f for f in new_files if tag in Path(f).parts]
        if not tests:
            save_suite(root, name, {"name": name, "status": "failed", "note": f"the author wrote no files inside a '{tag}' folder"})
            say(f"  [{name}] no sealed acceptance suite (no test files). Continuing with the gates only.", quiet)
            return None
        target = suite_dir(root, name) / "files"
        if target.exists():
            shutil.rmtree(target)
        for rel in tests:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(scratch / rel, dest)
        # The suite must fail on the base code, otherwise it proves nothing about this feature.
        try:
            res = run(command(conf, tests), cwd=scratch, timeout=int(cv(conf, "timeout")))
            base_rc = res.returncode
        except subprocess.TimeoutExpired:
            base_rc = 124
        meta = {"name": name, "files": tests, "contract": contract, "created": now(), "base_rc": base_rc,
                "author": {"runner": runner, "model": model}, "branch": state["branch"],
                "base_sha": git("rev-parse", "HEAD", cwd=scratch).stdout.strip() or None}
        if base_rc == 0:
            meta.update(status="vacuous", note="the suite already passes on the base code, so it proves nothing")
            save_suite(root, name, meta)
            say(f"  [{name}] acceptance suite discarded: it already passes on the base code.", quiet)
            return None
        meta.update(status="active", note=f"{len(tests)} sealed file(s), failing on the base code as expected")
        save_suite(root, name, meta)
        say(f"  [{name}] sealed acceptance suite ready ({len(tests)} file(s))", quiet)
        return meta
    finally:
        with _git_lock:
            git("worktree", "remove", "--force", str(scratch), cwd=root)
            git("worktree", "prune", cwd=root)


# ---------------------------------------------------------------- running

def _manifest(root, name):
    return fdir(root) / f"acceptance-injected-{slugify(name)}.json"


def sweep(root, name, worktree):
    """Remove sealed files left behind by an interrupted run."""
    manifest = _manifest(root, name)
    data = read_json(manifest)
    if not data:
        return
    for rel in data.get("dirs", []):
        shutil.rmtree(Path(worktree) / rel, ignore_errors=True)
    for rel in data.get("files", []):
        try:
            (Path(worktree) / rel).unlink()
        except OSError:
            pass
    manifest.unlink(missing_ok=True)


def _top_dirs(files, tag):
    dirs = set()
    for rel in files:
        parts = Path(rel).parts
        if tag in parts:
            dirs.add(str(Path(*parts[: parts.index(tag) + 1])))
    return sorted(dirs)


def _run_suites(root, conf, state, suites, quiet):
    """Inject the suites, run them once, remove them. Returns (ok, output, files)."""
    worktree = Path(state["worktree"])
    files, dirs, blocked = [], [], []
    for meta in suites:
        source = suite_dir(root, meta["name"]) / "files"
        for rel in meta.get("files", []):
            if (worktree / rel).exists():
                blocked.append(rel)
                continue
            files.append(rel)
        dirs += _top_dirs(meta.get("files", []), folder_name(meta["name"]))
    dirs = [d for d in sorted(set(dirs)) if not (worktree / d).exists()]
    if not files:
        return True, "", []
    write_json(_manifest(root, state["name"]), {"dirs": dirs, "files": files})
    try:
        for meta in suites:
            source = suite_dir(root, meta["name"]) / "files"
            for rel in meta.get("files", []):
                if rel in files:
                    (worktree / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source / rel, worktree / rel)
        try:
            res = run(command(conf, files), cwd=worktree, timeout=int(cv(conf, "timeout")))
            return res.returncode == 0, res.stdout + res.stderr, files
        except subprocess.TimeoutExpired:
            return False, "SYMPTOM: the acceptance run did not finish in time (an endless loop or a hang?)", files
    finally:
        sweep(root, state["name"], worktree)
        # whatever the run wrote next to the sealed files (caches, snapshots) goes too
        for rel in dirs:
            shutil.rmtree(worktree / rel, ignore_errors=True)


def merged_suites(root, conf, exclude):
    if not is_on(conf, "acceptance_regression"):
        return []
    limit = int(cv(conf, "acceptance_regression_max") or 20)
    suites = [s for s in all_suites(root) if s.get("status") == "merged" and s.get("name") != exclude]
    suites.sort(key=lambda s: s.get("merged_at", ""), reverse=True)
    return suites[:limit]


def suite_of(state):
    """The sealed suite that grades this work: its own, or the replayed delivery's in a benchmark trial."""
    return state.get("acceptance_suite") or state["name"]


def check(root, conf, state, quiet=False):
    """Run the feature's sealed suite and the regression suites. None when there is nothing to run."""
    own = load_suite(root, suite_of(state))
    usable = ("active", "merged") if state.get("bench") else ("active",)
    own = own if own and own.get("status") in usable else None
    regression = merged_suites(root, conf, suite_of(state))
    if not own and not regression:
        return None
    sweep(root, state["name"], state["worktree"])
    hide = [folder_name(s["name"]) for s in ([own] if own else []) + regression] + ["acceptance-"]
    result = {"ok": True, "own": None, "regression": None, "symptoms": [], "regression_symptoms": []}
    if own:
        say(f"  [{state['name']}] sealed acceptance checks ({len(own['files'])} file(s))", quiet)
        ok, out, _ = _run_suites(root, conf, state, [own], quiet)
        result["own"] = "pass" if ok else "fail"
        if not ok:
            result["ok"] = False
            result["symptoms"] = symptoms(out, hide) or ["the acceptance checks fail, but gave no readable symptom "
                                                          "(maybe the contract's module or route does not exist)"]
            (run_dir(root, state["name"]) / f"{stamp()}-acceptance-run.log").write_text(out)
    if regression:
        say(f"  [{state['name']}] regression: acceptance suites of {len(regression)} merged feature(s)", quiet)
        ok, out, _ = _run_suites(root, conf, state, regression, quiet)
        result["regression"] = "pass" if ok else "fail"
        if not ok:
            result["ok"] = False
            result["regression_symptoms"] = symptoms(out, hide) or ["an already delivered feature no longer meets its acceptance criteria"]
            (run_dir(root, state["name"]) / f"{stamp()}-regression-run.log").write_text(out)
    log_run(root, {"kind": "acceptance", "feature": state["name"], "ok": result["ok"], "own": result["own"],
                   "regression": result["regression"], "symptoms": len(result["symptoms"]) + len(result["regression_symptoms"])})
    return result


def feedback(result):
    parts = []
    if result["symptoms"]:
        parts.append("Sealed acceptance checks failed. You cannot see these tests; fix the behavior, not a test. "
                     "Follow the interface contract exactly. Symptoms:\n" + "\n".join(f"- {s}" for s in result["symptoms"]))
    if result["regression_symptoms"]:
        parts.append("Your change breaks features that were already delivered (their sealed acceptance checks now fail). "
                     "Keep their behavior. Symptoms:\n" + "\n".join(f"- {s}" for s in result["regression_symptoms"]))
    return "\n\n".join(parts)


def contract_text(root, name, allow_merged=False):
    meta = load_suite(root, name)
    usable = ("active", "merged") if allow_merged else ("active",)
    if not meta or meta.get("status") not in usable or not meta.get("contract"):
        return ""
    return ("## Interface contract (fixed)\n\nSealed acceptance checks that you cannot see will run after the gates. "
            "They rely on this public interface. Implement it exactly, and meet every criterion of the task, edge cases "
            "included.\n\n" + meta["contract"].strip())


def mark_merged(root, name):
    meta = load_suite(root, name)
    if meta and meta.get("status") == "active":
        meta.update(status="merged", merged_at=now())
        save_suite(root, name, meta)


# ---------------------------------------------------------------- command

def cmd_acceptance(args):
    root = main_root(args.project)
    action = args.action
    if action == "list":
        suites = all_suites(root)
        if not suites:
            print("No sealed acceptance suites yet.")
        for s in suites:
            print(f"{s['name']:<32} {s.get('status', '?'):<9} {len(s.get('files', []))} file(s)  {s.get('note', '')[:70]}")
        print(f"\nStored in {store(root)} (outside the project, never visible to the implementer).")
        return
    if not args.name:
        raise FactoryError(f"give the feature name: factory acceptance {action} NAME")
    name = slugify(args.name)
    meta = load_suite(root, name)
    if action == "show":
        if not meta:
            raise FactoryError(f"no acceptance suite for '{name}'")
        print(f"{name}: {meta.get('status')}  {meta.get('note', '')}")
        print(f"files ({suite_dir(root, name) / 'files'}):")
        for rel in meta.get("files", []):
            print(f"  {rel}")
        if meta.get("contract"):
            print("\nContract:\n\n" + meta["contract"].strip())
        return
    if action == "drop":
        if not meta:
            raise FactoryError(f"no acceptance suite for '{name}'")
        meta.update(status="dropped", note="dropped by you")
        save_suite(root, name, meta)
        print(f"Suite for '{name}' dropped. Resume the feature with: factory go {name}")
        return
    if action == "regen":
        if suite_dir(root, name).exists():
            shutil.rmtree(suite_dir(root, name))
        state = load_state(root, name)
        if not state:
            print(f"Suite for '{name}' removed. It is written again when the feature is delivered.")
            return
        conf = read_conf(root)
        meta = prepare(root, conf, state, state.get("task") or state.get("title", ""), quiet=False)
        print(f"Suite for '{name}': {meta['status'] if meta else 'not written'}.")
        return
    raise FactoryError(f"unknown action '{action}'")
