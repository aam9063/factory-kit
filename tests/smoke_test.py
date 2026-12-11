#!/usr/bin/env python3
"""End-to-end smoke test for the factory automation, using fake runners, a fake gh and a local bare remote.

Run: python3 tests/smoke_test.py
It never touches the network or your real repos. It proves the pipeline logic, not the real CLIs' flags.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
FAKES = KIT / "tests" / "fakes"
FACTORY = str(KIT / "bin" / "factory")
passed, failed = [], []


def check(name, condition, detail=""):
    (passed if condition else failed).append(name)
    print(("  ok    " if condition else "  FAIL  ") + name + ("" if condition else f"  {detail}"))


class Env:
    """One isolated project with a bare remote, a fake gh and fake runners."""

    def __init__(self, label, conf_overrides=None, extra_env=None):
        self.tmp = Path(tempfile.mkdtemp(prefix=f"factory-{label}-"))
        self.remote = self.tmp / "remote.git"
        self.project = self.tmp / "proj"
        self.gh_dir = self.tmp / "gh"
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.tmp / "home"), "PATH": f"{FAKES}:{os.environ['PATH']}",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "FAKE_GH_DIR": str(self.gh_dir), "FAKE_REMOTE": str(self.remote), "FAKE_STATE": str(self.state),
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        (self.tmp / "home").mkdir()
        self.env.update(extra_env or {})
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        self.project.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.project)
        (self.project / "README.md").write_text("demo\n")
        self.git("add", "-A", cwd=self.project)
        self.git("commit", "-q", "-m", "chore: init", cwd=self.project)
        self.factory("init", str(self.project))
        conf = {
            "name": "demo", "integration_branch": "dev",
            "test": 'grep -q good "$(basename "$PWD")".txt || test "$(basename "$PWD")" = proj',
            "gates": "test", "runner_implement": "fake", "runner_review": "fake-review", "max_attempts": "3",
            "ci_wait": "on",
        }
        conf.update(conf_overrides or {})
        self.set_conf(conf)
        (self.project / ".factory" / "runners.conf").write_text(
            f"fake = sh {FAKES}/fake_impl.sh {{prompt_file}}\nfake-review = sh {FAKES}/fake_review.sh {{prompt_file}}\n")
        self.factory("render", str(self.project))
        self.git("add", "-A", cwd=self.project)
        self.git("commit", "-q", "-m", "chore: add factory", cwd=self.project)
        self.git("remote", "add", "origin", str(self.remote), cwd=self.project)
        self.git("branch", "dev", cwd=self.project)
        self.git("push", "-q", "origin", "main", "dev", cwd=self.project, env={"FACTORY_ALLOW_MAIN": "1"})

    def set_conf(self, values):
        path = self.project / "factory.project.conf"
        text = path.read_text()
        for key, value in values.items():
            if re.search(rf"^{key}\s*=", text, re.M):
                text = re.sub(rf"^{key}\s*=.*$", lambda m: f"{key} = {value}", text, count=1, flags=re.M)
            else:
                text += f"{key} = {value}\n"
        path.write_text(text)

    def git(self, *args, cwd=None, env=None):
        e = dict(self.env)
        e.update(env or {})
        return subprocess.run(["git", *args], cwd=cwd or self.project, env=e, capture_output=True, text=True)

    def factory(self, *args, env=None):
        e = dict(self.env)
        e.update(env or {})
        return subprocess.run([sys.executable, FACTORY, *args], cwd=self.project, env=e, capture_output=True, text=True)

    def remote_files(self, branch):
        return self.git("ls-tree", "-r", "--name-only", branch, cwd=self.remote).stdout.split()

    def gh_calls(self):
        path = self.gh_dir / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    def runs(self):
        path = self.project / ".factory" / "runs.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def feature_state(self, name):
        return json.loads((self.project / ".factory" / "features" / f"{name}.json").read_text())

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def scenario(title):
    print(f"\n{title}")


def merges(env):
    return [c for c in env.gh_calls() if c.startswith("pr merge")]


# ------------------------------------------------------------------ scenarios

scenario("A. happy path: go -> gates -> review -> push -> PR -> merge into dev")
e = Env("a")
r = e.factory("go", "alpha", "--prompt", "add alpha", "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
check("feature merged into remote dev", "alpha.txt" in e.remote_files("dev"), str(e.remote_files("dev")))
check("main untouched by the merge", "alpha.txt" not in e.remote_files("main"))
check("PR created against dev", any(c.startswith("pr create") and "--base dev" in c for c in e.gh_calls()), "\n".join(e.gh_calls()))
check("gh pr merge was called once", len(merges(e)) == 1)
check("state is merged", e.feature_state("alpha")["status"] == "merged")
check("worktree removed", not (e.tmp / "proj.worktrees" / "alpha").exists())
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR body has gate table and verdict", "| Gate |" in body and "PASS" in body, body[:300])
e.cleanup()

scenario("B. gate fails first, implementer fixes it from the feedback")
e = Env("b", extra_env={"FAKE_FIRST_CONTENT": "bad"})
r = e.factory("go", "beta", "--prompt", "add beta", "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
check("two implement attempts recorded", len([x for x in e.runs() if x["kind"] == "implement"]) == 2, str(e.runs()))
check("merged after the fix", e.feature_state("beta")["status"] == "merged")
e.cleanup()

scenario("C. reviewer rejects, implementer fixes, second review passes")
e = Env("c", extra_env={"FAKE_REVIEW_PLAN": "FAIL,PASS"})
r = e.factory("go", "gamma", "--prompt", "add gamma", "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
check("two reviews ran", len([x for x in e.runs() if x["kind"] == "review"]) == 2)
check("merged", e.feature_state("gamma")["status"] == "merged")
e.cleanup()

scenario("D. reviewer keeps rejecting: nothing is pushed or merged")
e = Env("d", extra_env={"FAKE_REVIEW_PLAN": "FAIL"})
r = e.factory("go", "delta", "--prompt", "add delta", "--quiet")
check("go exits non-zero", r.returncode != 0)
check("no PR, no merge", not any(c.startswith("pr create") for c in e.gh_calls()))
check("remote dev unchanged", "delta.txt" not in e.remote_files("dev"))
e.cleanup()

scenario("E. RDD flags high risk with high_risk = stop: PR opens, no merge")
e = Env("e", extra_env={"FAKE_RDD": '{"review_due": true, "review_due_reason": "high_risk"}'})
r = e.factory("go", "echo-feature", "--prompt", "touch auth", "--quiet")
check("exit code 2 (needs a human)", r.returncode == 2, r.stdout + r.stderr)
check("PR opened", any(c.startswith("pr create") for c in e.gh_calls()))
check("no merge", not merges(e))
check("state needs-human", e.feature_state("echo-feature")["status"] == "needs-human")
e.cleanup()

scenario("F. high_risk = review: strong reviewer model used, merge allowed on PASS")
e = Env("f", {"high_risk": "review", "model_review_high": "strong"}, {"FAKE_RDD": '{"review_due": true, "review_due_reason": "high_risk"}'})
r = e.factory("go", "foxtrot", "--prompt", "touch auth", "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
check("high-risk review used the strong model", any(x["kind"] == "review" and x.get("model") == "strong" for x in e.runs()), str(e.runs()))
check("merged", e.feature_state("foxtrot")["status"] == "merged")
e.cleanup()

scenario("G. RDD assessment fails (bad output): treated as high risk")
e = Env("g", extra_env={"FAKE_RDD": "not json"})
r = e.factory("go", "golf", "--prompt", "x", "--quiet")
check("needs a human, not merged", r.returncode == 2 and not merges(e), r.stdout + r.stderr)
e.cleanup()

scenario("H. no integration branch: PR targets main and is never merged")
e = Env("h", {"integration_branch": ""})
r = e.factory("go", "hotel", "--prompt", "x", "--base", "main", "--quiet")
check("PR opened against main", any(c.startswith("pr create") and "--base main" in c for c in e.gh_calls()), "\n".join(e.gh_calls()))
check("never merged", not merges(e))
check("main on remote untouched", "hotel.txt" not in e.remote_files("main"))
e.cleanup()

scenario("I. hard guard: GitHub reports the PR targets another branch")
e = Env("i", extra_env={"FAKE_GH_FORCE_BASE": "main"})
r = e.factory("go", "india", "--prompt", "x", "--quiet")
check("not merged", not merges(e) and e.feature_state("india")["status"] == "pr-open", r.stdout + r.stderr)
e.cleanup()

scenario("J. CI fails: the PR is not merged")
e = Env("j", extra_env={"FAKE_GH_CI": "fail"})
r = e.factory("go", "juliet", "--prompt", "x", "--quiet")
check("status ci-failed and no merge", e.feature_state("juliet")["status"] == "ci-failed" and not merges(e), r.stdout + r.stderr)
e.cleanup()

scenario("K. automerge = off: PR opened, not merged")
e = Env("k", {"automerge": "off"})
r = e.factory("go", "kilo", "--prompt", "x", "--quiet")
check("pr-open, exit 0, no merge", r.returncode == 0 and not merges(e) and e.feature_state("kilo")["status"] == "pr-open", r.stdout + r.stderr)
e.cleanup()

scenario("L. agent never pushes, and hooks protect main and dev")
e = Env("l")
e.git("commit", "-q", "--allow-empty", "-m", "chore: local change on main")
r = e.git("push", "origin", "HEAD:main")
check("direct push to main is blocked by the hook", r.returncode != 0 and "blocked" in r.stderr, r.stderr)
e.git("commit", "-q", "--allow-empty", "-m", "chore: advance dev", cwd=e.project)
e.git("push", "-q", "origin", "HEAD:dev")
r = e.git("push", "origin", "HEAD~1:dev")
check("rewinding dev is blocked (non-fast-forward)", r.returncode != 0 and "non-fast-forward" in r.stderr, r.stderr)
r = e.git("commit", "-q", "--allow-empty", "-m", "bad message")
check("commit-msg hook rejects non-conventional messages", r.returncode != 0)
r = e.git("push", "origin", "HEAD:main", env={"FACTORY_ALLOW_MAIN": "1"})
check("human override with FACTORY_ALLOW_MAIN=1 works", r.returncode == 0, r.stderr)
e.cleanup()

scenario("M. queue: two items in parallel, plus issue intake")
e = Env("m")
(e.gh_dir).mkdir(exist_ok=True)
(e.gh_dir / "issues.json").write_text(json.dumps([{"number": 7, "title": "mike", "body": "from an issue"}]))
e.factory("queue", "add", "november", "--prompt", "add november")
e.factory("queue", "add", "oscar")
r = e.factory("queue", "pull")
check("issue pulled into the queue", "Added 1" in r.stdout, r.stdout + r.stderr)
r = e.factory("queue", "run", "--parallel", "2")
check("queue run exits 0", r.returncode == 0, r.stdout + r.stderr)
files = e.remote_files("dev")
check("all three features reached dev", all(f in files for f in ("november.txt", "oscar.txt", "mike.txt")), str(files))
r = e.factory("queue", "list")
check("queue shows items done", r.stdout.count("done") == 3, r.stdout)
check("issue got a comment", any(c.startswith("issue comment 7") for c in e.gh_calls()))
r = e.factory("status")
check("status runs", r.returncode == 0 and "merged" in r.stdout, r.stdout + r.stderr)
r = e.factory("stats")
check("stats runs", r.returncode == 0 and "implement" in r.stdout, r.stdout + r.stderr)
r = e.factory("prune")
check("prune runs", r.returncode == 0, r.stdout + r.stderr)
e.cleanup()

scenario("N. autopilot respects its feature limit")
e = Env("n")
for name in ("p1", "p2", "p3"):
    e.factory("queue", "add", name)
r = e.factory("autopilot", "--max-features", "2", "--once")
files = e.remote_files("dev")
check("autopilot processed exactly 2 features", sum(f in files for f in ("p1.txt", "p2.txt", "p3.txt")) == 2, str(files))
e.cleanup()

scenario("O. sync-all, protect (dry run), runners, check")
e = Env("o")
(e.project / ".factory" / "version").write_text("0.0.1\n")
e.git("add", "-A", cwd=e.project)
e.git("commit", "-q", "-m", "chore: pretend old kit", cwd=e.project)
r = e.factory("sync-all", str(e.tmp), "--commit")
check("sync-all commits on a sync branch", "committed" in r.stdout, r.stdout + r.stderr)
check("version marker updated", (e.project / ".factory" / "version").read_text().strip() == (KIT / "VERSION").read_text().strip())
r = e.factory("protect")
check("protect dry run lists main and dev", "branches/main/protection" in r.stdout and "branches/dev/protection" in r.stdout, r.stdout + r.stderr)
r = e.factory("runners")
check("runners lists the fake runner", "[fake]" in r.stdout, r.stdout)
r = e.factory("check", str(e.project), "--run")
check("check --run exits 0", r.returncode == 0, r.stdout + r.stderr)
e.cleanup()

print(f"\n{len(passed)} passed, {len(failed)} failed")
if failed:
    print("Failed: " + "; ".join(failed))
    sys.exit(1)
