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
            "ci_wait": "on", "runner_score": "fake-score", "trust_gate": "off",
        }
        conf.update(conf_overrides or {})
        self.set_conf(conf)
        (self.project / ".factory" / "runners.conf").write_text(
            f"fake = sh {FAKES}/fake_impl.sh {{prompt_file}}\nfake-review = sh {FAKES}/fake_review.sh {{prompt_file}}\n"
            f"fake-score = sh {FAKES}/fake_score.sh {{prompt_file}}\n"
            f"fake-verify = sh {FAKES}/fake_verify.sh {{prompt_file}}\n")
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
check("small low-risk plan continued on its own", "auto (small, low risk)" in body and any(x["kind"] == "plan" for x in e.runs()), body[:600])
check("plan document reached dev", "odd/tasks/alpha.md" in e.remote_files("dev"))
check("delivery record and two scores logged", any(x["kind"] == "feature" and x["merged"] for x in e.runs())
      and len([x for x in e.runs() if x["kind"] == "score"]) == 2, str(e.runs()))
check("central telemetry written", (e.tmp / "home" / ".factory" / "telemetry" / "runs.jsonl").exists())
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


scenario("P. plan = auto with a large plan: stops for approval, then approve --run delivers it")
e = Env("p", extra_env={"FAKE_PLAN_SIZE": "large"})
r = e.factory("go", "papa", "--prompt", "big feature", "--quiet")
check("go exits 2 at plan-review", r.returncode == 2 and e.feature_state("papa")["status"] == "plan-review", r.stdout + r.stderr)
check("nothing implemented or opened yet", not any(x["kind"] == "implement" for x in e.runs()) and not e.gh_calls())
r = e.factory("approve", "papa", "--run", "--quiet")
check("approve --run merges it", r.returncode == 0 and e.feature_state("papa")["status"] == "merged", r.stdout + r.stderr)
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR records the human approval", "approved by human" in body, body[:800])
check("planner ran only once", len([x for x in e.runs() if x["kind"] == "plan"]) == 1)
e.cleanup()

scenario("Q. red check: tautological tests are rejected, real tests pass")
e = Env("q", {"test_red_cmd": "sh {files}"}, {"FAKE_TESTS": "tauto"})
r = e.factory("go", "quebec", "--prompt", "add quebec with tests", "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
reds = [x for x in e.runs() if x["kind"] == "red"]
check("first red check failed (green on base), second passed (red)", [x["status"] for x in reds] == ["green-on-base", "red"], str(reds))
check("two implement attempts", len([x for x in e.runs() if x["kind"] == "implement"]) == 2)
check("no leftover base worktree", not any(p.name.startswith(".red-") for p in (e.tmp / "proj.worktrees").iterdir()))
e.cleanup()

scenario("R. red check with test_red_missing = fail: no tests means no delivery")
e = Env("r", {"test_red_missing": "fail", "max_attempts": "2"})
r = e.factory("go", "romeo", "--prompt", "x", "--quiet")
check("fails without a PR", r.returncode == 1 and not e.gh_calls() and e.feature_state("romeo")["status"] == "failed", r.stdout + r.stderr)
e.cleanup()

scenario("S. scorers, forced score, cost and stats")
e = Env("s", extra_env={"FAKE_EFF": "highly_inefficient"})
e.factory("go", "sierra", "--prompt", "x", "--quiet")
scores = [x for x in e.runs() if x["kind"] == "score"]
eff = [x for x in scores if x["scorer"] == "efficiency"]
check("efficiency scored 0.2 and failing", eff and eff[0]["score"] == 0.2 and eff[0]["passed"] is False, str(scores))
check("test-quality passing", any(x["scorer"] == "test-quality" and x["passed"] for x in scores))
r = e.factory("score", "sierra", "--scorers", "efficiency")
check("factory score runs on demand", r.returncode == 0 and "highly_inefficient" in r.stdout, r.stdout + r.stderr)
r = e.factory("stats")
check("stats shows deliveries, cost per merged PR and scorers", "per merged PR" in r.stdout and "$" in r.stdout and "efficiency" in r.stdout, r.stdout)
r = e.factory("stats", "--all", "--days", "1")
check("stats --all reads the central telemetry", r.returncode == 0 and "all projects" in r.stdout, r.stdout + r.stderr)
e.set_conf({"scoring": "off"})
e.factory("go", "sierra-two", "--prompt", "x", "--quiet")
check("scoring = off records no scores", not any(x["kind"] == "score" and x["feature"] == "sierra-two" for x in e.runs()))
e.cleanup()

scenario("T. budgets: feature cost limit stops the fix loop, daily limit stops the next feature")
e = Env("t", {"max_feature_cost": "0.04"}, {"FAKE_FIRST_CONTENT": "bad"})
r = e.factory("go", "tango", "--prompt", "x", "--quiet")
check("over-budget after one paid attempt", r.returncode == 2 and e.feature_state("tango")["status"] == "over-budget"
      and len([x for x in e.runs() if x["kind"] == "implement"]) == 1, r.stdout + r.stderr)
e.set_conf({"max_feature_cost": "0", "daily_cost": "0.01"})
r = e.factory("go", "tango-two", "--prompt", "x", "--quiet")
check("daily budget blocks a new feature", r.returncode == 2 and "daily budget" in r.stdout, r.stdout + r.stderr)
e.factory("queue", "add", "uniform")
r = e.factory("queue", "run")
check("queue skips items when the daily budget is spent", "skip" in r.stdout and "uniform.txt" not in e.remote_files("dev"), r.stdout)
e.cleanup()

scenario("U. improve: needs enough failures, opens a PR on the kit, never merges")
e = Env("u", extra_env={"FAKE_EFF": "highly_inefficient", "FAKE_TQ": "untested"})
for name in ("u1", "u2"):
    e.factory("go", name, "--prompt", "x", "--quiet")
r = e.factory("improve", "--min-failures", "5")
check("below the threshold it does nothing", "nothing to do" in r.stdout, r.stdout + r.stderr)
kit, kit_remote = e.tmp / "kit", e.tmp / "kit-remote.git"
e.git("init", "-q", "--bare", "-b", "main", str(kit_remote), cwd=e.tmp)
kit.mkdir()
e.git("init", "-q", "-b", "main", cwd=kit)
(kit / "README.md").write_text("kit\n")
e.git("add", "-A", cwd=kit)
e.git("commit", "-q", "-m", "chore: kit", cwd=kit)
e.git("remote", "add", "origin", str(kit_remote), cwd=kit)
e.git("push", "-q", "origin", "main", cwd=kit)
(e.tmp / "home" / ".factory" / "runners.conf").write_text(f"fake = sh {FAKES}/fake_impl.sh {{prompt_file}}\n")
r = e.factory("improve", "--min-failures", "4", "--dry-run")
check("dry run writes the evidence prompt", "prompt written" in r.stdout and "4 failing" in r.stdout, r.stdout + r.stderr)
before = len(merges(e))
r = e.factory("improve", "--min-failures", "4", "--kit", str(kit), "--runner", "fake", "--gate", "true")
check("improve opens a PR against the kit main", r.returncode == 0 and any(c.startswith("pr create --base main --head improve/") for c in e.gh_calls()), r.stdout + r.stderr)
check("improve never merges", len(merges(e)) == before)
check("improvement branch pushed to the kit remote", "improve/" in e.git("branch", "-a", cwd=kit_remote).stdout)
r = e.factory("improve", "--min-failures", "1", "--dry-run")
check("processed failures are not reused", "0 failing" in r.stdout, r.stdout)
e.cleanup()

scenario("V. shared board: parallel features see each other's files, overlaps and notes")
e = Env("v", extra_env={"FAKE_SHARED": "1", "FAKE_NOTE": "added shared.txt helper"})
e.factory("feature", "victor")
r = e.factory("run", "victor", "--prompt", "add victor", "--quiet")
check("victor implemented", r.returncode == 0, r.stdout + r.stderr)
e.factory("feature", "whiskey")
e.factory("run", "whiskey", "--prompt", "add whiskey", "--quiet")
prompts = sorted((e.project / ".factory" / "runs" / "whiskey").glob("*-implement.prompt.md"))
text = prompts[-1].read_text() if prompts else ""
check("whiskey's prompt shows victor, its files and its note",
      "### victor" in text and "shared.txt" in text and "added shared.txt helper from victor" in text, text[-1500:])
r = e.factory("board")
check("factory board reports the overlap", "overlaps victor: shared.txt" in r.stdout, r.stdout)
r = e.factory("ship", "whiskey", "--no-merge")
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR body lists the overlap", "victor (shared.txt)" in body, body[-900:])
e.factory("ship", "victor")
e.factory("go", "xray", "--prompt", "add xray", "--quiet")
prompts = sorted((e.project / ".factory" / "runs" / "xray").glob("*-implement.prompt.md"))
text = prompts[0].read_text() if prompts else ""
check("a later feature sees the merged feature's notes", "Recently merged into dev" in text and "from victor" in text, text[-1500:])
e.set_conf({"board": "off"})
e.factory("go", "yankee", "--prompt", "add yankee", "--quiet")
prompts = sorted((e.project / ".factory" / "runs" / "yankee").glob("*-implement.prompt.md"))
check("board = off leaves prompts without the board", prompts and "Board notes" not in prompts[0].read_text())
e.cleanup()

scenario("W. trust gate: PRs stay open until the factory has earned automerge")
e = Env("w", {"trust_gate": "on", "trust_min_deliveries": "2", "trust_window": "3"})
r = e.factory("go", "w1", "--prompt", "x", "--quiet")
check("first delivery opens a PR but does not merge", r.returncode == 0 and e.feature_state("w1")["status"] == "pr-open"
      and "trust gate" in e.feature_state("w1")["note"] and not merges(e), r.stdout + r.stderr)
r = e.factory("trust")
check("factory trust says not yet", "NOT YET" in r.stdout, r.stdout)
e.factory("go", "w2", "--prompt", "x", "--quiet")
r = e.factory("trust")
check("two first-pass deliveries earn trust", "TRUSTED" in r.stdout, r.stdout)
r = e.factory("go", "w3", "--prompt", "x", "--quiet")
check("then the factory merges on its own", e.feature_state("w3")["status"] == "merged" and "w3.txt" in e.remote_files("dev"), r.stdout + r.stderr)
e.cleanup()

scenario("X. verify command: a runtime failure goes back to the implementer")
e = Env("x", {"verify": '! grep -q bug "$(basename "$PWD")".txt'}, {"FAKE_FIRST_CONTENT": "good bug"})
r = e.factory("go", "xenon", "--prompt", "x", "--quiet")
verifies = [x for x in e.runs() if x["kind"] == "verify"]
check("first verify failed, second passed, merged", [x["rc"] == 0 for x in verifies] == [False, True]
      and e.feature_state("xenon")["status"] == "merged", r.stdout + r.stderr + str(verifies))
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR body reports the verification", "Runtime verification: passed" in body, body[-900:])
e.cleanup()

scenario("Y. verify agent: uses the app, its FAIL is feedback, its leftovers are cleaned")
e = Env("y", {"verify_agent": "on", "runner_verify": "fake-verify", "verify_start": "npm start"}, {"FAKE_FIRST_CONTENT": "good bug"})
r = e.factory("go", "yoyo", "--prompt", "x", "--quiet")
verdicts = [x.get("verdict") for x in e.runs() if x["kind"] == "verify"]
check("agent verdicts FAIL then PASS, merged", verdicts == ["FAIL", "PASS"] and e.feature_state("yoyo")["status"] == "merged", r.stdout + r.stderr + str(verdicts))
check("verifier leftovers did not reach dev", "stray-from-verifier.tmp" not in e.remote_files("dev"))
e.cleanup()

scenario("Z. prose budget: factory prose and factory check measure the instructions")
e = Env("z", {"prose_budget": "50"})
skill = e.project / ".claude" / "skills" / "angular-forms" / "SKILL.md"
skill.parent.mkdir(parents=True)
skill.write_text("---\nname: angular-forms\ndescription: How to build reactive forms in this repo.\n---\n" + "Long body. " * 200)
r = e.factory("prose")
check("factory prose lists AGENTS.md and the skill", "AGENTS.md" in r.stdout and "angular-forms" in r.stdout and "Over budget" in r.stdout, r.stdout + r.stderr)
r = e.factory("check")
check("factory check warns over budget", "tokens per conversation (budget 50)" in r.stdout and "factory prose" in r.stdout, r.stdout[-1500:])
e.cleanup()

scenario("AA. improve --project: a PR into dev for the project's own setup, never merged")
e = Env("aa", extra_env={"FAKE_EFF": "highly_inefficient"})
for name in ("aa1", "aa2"):
    e.factory("go", name, "--prompt", "x", "--quiet")
r = e.factory("improve", "--project", "--min-failures", "3")
check("below the threshold it does nothing", "nothing to do" in r.stdout, r.stdout + r.stderr)
before = len(merges(e))
r = e.factory("improve", "--project", "--min-failures", "2", "--quiet")
check("opens a PR into dev and does not merge", "pr-open" in r.stdout and len(merges(e)) == before
      and any(c.startswith("pr create --base dev --head feat/factory-improve-") for c in e.gh_calls()), r.stdout + r.stderr)
r = e.factory("improve", "--project", "--min-failures", "1", "--dry-run")
check("processed failures are not reused", "0 failing" in r.stdout, r.stdout)
e.cleanup()

scenario("BB. import copilot: OpenTelemetry file from VS Code becomes telemetry, without content")
e = Env("bb")
otel = e.tmp / "home" / ".factory" / "copilot" / "otel.jsonl"
otel.parent.mkdir(parents=True, exist_ok=True)
def attr(k, v):
    return {"key": k, "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}}
t0 = 1_765_000_000 * 10**9
otlp = {"resourceSpans": [{"scopeSpans": [{"spans": [
    {"traceId": "t1", "spanId": "a", "name": "invoke_agent copilot", "startTimeUnixNano": str(t0), "endTimeUnixNano": str(t0 + 9 * 10**9),
     "attributes": [attr("gen_ai.operation.name", "invoke_agent"), attr("gen_ai.agent.name", "copilot")]},
    {"traceId": "t1", "spanId": "b", "parentSpanId": "a", "name": "chat gpt-5-mini", "startTimeUnixNano": str(t0), "endTimeUnixNano": str(t0 + 3 * 10**9),
     "attributes": [attr("gen_ai.operation.name", "chat"), attr("gen_ai.response.model", "gpt-5-mini"),
                    attr("gen_ai.usage.input_tokens", 1200), attr("gen_ai.usage.output_tokens", 300), attr("gen_ai.usage.cache_read.input_tokens", 600)]},
    {"traceId": "t1", "spanId": "c", "parentSpanId": "a", "name": "execute_tool runTests", "startTimeUnixNano": str(t0 + 4 * 10**9),
     "endTimeUnixNano": str(t0 + 5 * 10**9), "status": {"code": 2}, "attributes": [attr("gen_ai.operation.name", "execute_tool"), attr("gen_ai.tool.name", "runTests")]},
]}]}]}
flat = {"traceId": "t2", "id": "x", "name": "chat claude-sonnet", "timestamp": 1_765_000_100 * 10**6, "duration": 2_000_000,
        "attributes": {"gen_ai.operation.name": "chat", "gen_ai.request.model": "claude-sonnet", "gen_ai.usage.input_tokens": 500, "gen_ai.usage.output_tokens": 50}}
otel.write_text(json.dumps(otlp) + "\n" + json.dumps(flat) + "\n" + json.dumps({"resourceMetrics": []}) + "\n")
r = e.factory("import", "copilot")
check("imports both span shapes", r.returncode == 0 and "Imported 2 Copilot interaction(s)" in r.stdout, r.stdout + r.stderr)
tele = [json.loads(l) for l in (e.tmp / "home" / ".factory" / "telemetry" / "runs.jsonl").read_text().splitlines()]
rec = [x for x in tele if x.get("kind") == "copilot" and x["trace"] == "t1"]
check("agent interaction summarized: model, tokens, failed tool", rec and rec[0]["model"] == "gpt-5-mini" and rec[0]["input_tokens"] == 1200
      and rec[0]["tool_errors"] == 1 and rec[0]["failed_tools"] == ["runTests"] and rec[0]["seconds"] == 9.0, str(rec))
r = e.factory("import", "copilot")
check("a second import adds nothing", "Imported 0" in r.stdout and "2 already imported" in r.stdout, r.stdout)
r = e.factory("stats", "--all")
check("stats --all shows the Copilot section", "Copilot (imported)" in r.stdout and "gpt-5-mini" in r.stdout and "failing tools: runTests 1" in r.stdout, r.stdout)
r = e.factory("import", "copilot", "--print-settings")
check("print-settings gives the file exporter settings", '"github.copilot.chat.otel.exporterType": "file"' in r.stdout and "COPILOT_OTEL_FILE_EXPORTER_PATH" in r.stdout, r.stdout)
r = e.factory("import", "copilot", "--inspect")
check("inspect shows shapes and span names", "Spans recognized: 4" in r.stdout and "execute_tool runTests" in r.stdout, r.stdout)
r = e.factory("stats", "--all")
check("without prices, stats asks for them", "factory import copilot --init-prices" in r.stdout, r.stdout)
r = e.factory("import", "copilot", "--init-prices")
prices = e.tmp / "home" / ".factory" / "copilot" / "prices.conf"
check("init-prices lists the models seen", r.returncode == 0 and "# gpt-5-mini = input" in prices.read_text() and "claude-sonnet" in r.stdout, r.stdout + r.stderr)
prices.write_text(prices.read_text() + "allowance = 10\ngpt-5-* = 1, 8, 0.1\nclaude-sonnet = 3, 15\n")
r = e.factory("stats", "--all")
# gpt-5-mini: (1200-600)*1 + 600*0.1 + 300*8 = 3060 per 1M = 0.00306 ; claude: 500*3 + 50*15 = 2250 per 1M = 0.00225
check("credits estimated with the allowance", "AI Credits (estimate): ~$0.01 in this period" in r.stdout and "of $10.00 included" in r.stdout, r.stdout)
sys.path.insert(0, str(KIT / "lib"))
from factorylib.copilot import estimate as _est
value, missing = _est({"by_model": {"gpt-5-mini": [1200, 300, 600], "other": [10, 10, 0]}}, [("gpt-5-*", 1, 8, 0.1)], True)
check("estimate math: cached input at the cached rate, unknown models reported", abs(value - 0.00306) < 1e-9 and missing == {"other"}, str((value, missing)))
e.cleanup()

print(f"\n{len(passed)} passed, {len(failed)} failed")
if failed:
    print("Failed: " + "; ".join(failed))
    sys.exit(1)
