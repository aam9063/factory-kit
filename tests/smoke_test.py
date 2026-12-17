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
            "gates": "test", "runner_implement": "fake", "runner_plan": "fake", "runner_orchestrate": "fake",
            "runner_review": "fake-review", "max_attempts": "3",
            "ci_wait": "on", "runner_score": "fake-score", "trust_gate": "off",
            "acceptance_cmd": 'for f in {files}; do sh "$f" || exit 1; done',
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
check("queue stops starting items when the daily budget is spent", "daily budget" in r.stdout and "uniform.txt" not in e.remote_files("dev"), r.stdout)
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

scenario("CC. import agents: Claude Code, Codex, OpenCode, Pi and Grok usage from local logs, no content")
home = None
e = Env("cc")
home = e.tmp / "home"
env_dirs = {"CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": str(home / ".codex"),
            "OPENCODE_DATA_DIR": str(home / ".local/share/opencode"), "PI_CODING_AGENT_DIR": str(home / ".pi/agent"),
            "GROK_HOME": str(home / ".grok")}
e.env.update(env_dirs)
def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
claude = home / ".claude/projects/-work-shop/s1.jsonl"
jl(claude, [
    {"type": "user", "sessionId": "s1", "cwd": "/work/shop", "timestamp": "2026-12-14T10:00:00Z", "message": {"role": "user", "content": "SECRET PROMPT"}},
    {"type": "assistant", "sessionId": "s1", "requestId": "r1", "timestamp": "2026-12-14T10:00:05Z",
     "message": {"model": "claude-sonnet-5-5", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "SECRET"}}],
                 "usage": {"input_tokens": 1, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}}},
    {"type": "assistant", "sessionId": "s1", "requestId": "r1", "timestamp": "2026-12-14T10:00:06Z",
     "message": {"model": "claude-sonnet-5-5", "content": [], "usage": {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200}}},
    {"type": "user", "sessionId": "s1", "timestamp": "2026-12-14T10:00:07Z",
     "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "SECRET OUTPUT"}]}},
])
jl(home / ".codex/sessions/2026/12/14/rollout-2026-12-14T10-00-00-abc.jsonl", [
    {"timestamp": "2026-12-14T11:00:00Z", "type": "session_meta", "payload": {"id": "abc", "cwd": "/work/api"}},
    {"timestamp": "2026-12-14T11:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex", "cwd": "/work/api"}},
    {"timestamp": "2026-12-14T11:00:02Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 300, "cached_input_tokens": 100, "output_tokens": 40, "reasoning_output_tokens": 7}}}},
    {"timestamp": "2026-12-14T11:00:03Z", "type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": "SECRET"}},
    {"timestamp": "2026-12-14T11:00:04Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 600, "cached_input_tokens": 200, "output_tokens": 80, "reasoning_output_tokens": 9}}}},
])
oc = home / ".local/share/opencode/storage/message/ses_1/msg_1.json"
oc.parent.mkdir(parents=True, exist_ok=True)
oc.write_text(json.dumps({"role": "assistant", "sessionID": "ses_1", "modelID": "deepseek-v4-flash", "cost": 0.002,
                          "path": {"cwd": "/work/letra"}, "time": {"created": 1765700000000},
                          "tokens": {"input": 200, "output": 20, "reasoning": 0, "cache": {"read": 50, "write": 0}}}))
import sqlite3 as _sq
db = _sq.connect(str(home / ".local/share/opencode/opencode.db"))
db.execute("CREATE TABLE message (id TEXT, session_id TEXT, data TEXT)")
db.execute("INSERT INTO message VALUES (?,?,?)", ("m2", "ses_2", json.dumps({"role": "assistant", "modelID": "kimi-k3", "cost": 0.01,
           "time": {"created": 1765700100000}, "tokens": {"input": 70, "output": 7, "cache": {"read": 0, "write": 0}}})))
db.commit(); db.close()
pi = home / ".pi/agent/sessions/--work-track--/2026-12-14_p1.jsonl"
jl(pi, [
    {"type": "session", "id": "p1", "cwd": "/work/track", "timestamp": "2026-12-14T12:00:00Z"},
    {"type": "message", "message": {"role": "assistant", "provider": "nan", "model": "deepseek-v4-flash", "timestamp": 1765713600000,
     "usage": {"input": 400, "output": 60, "cacheRead": 300, "cacheWrite": 0, "totalTokens": 760, "cost": {"total": 0.0004}}}},
    {"type": "message", "message": {"role": "toolResult", "toolName": "bash", "isError": True, "content": [{"type": "text", "text": "SECRET"}]}},
])
jl(home / ".grok/sessions/g1/events.jsonl", [
    {"id": "e1", "timestamp": "2026-12-14T13:00:00Z", "response": {"model": "grok-build", "usage": {"prompt_tokens": 90, "completion_tokens": 9}}},
])
r = e.factory("import", "all")
check("import all reads every agent", r.returncode == 0 and all(t in r.stdout for t in ("claude", "codex", "opencode", "pi", "grok")), r.stdout + r.stderr)
tele_path = home / ".factory/telemetry/runs.jsonl"
rows = [json.loads(l) for l in tele_path.read_text().splitlines() if '"kind": "usage"' in l]
by_tool = {}
for row in rows:
    by_tool.setdefault(row["tool"], []).append(row)
c = by_tool.get("claude", [{}])[0]
check("claude: last line per request, cache split, failed tool, project from cwd",
      c.get("input_tokens") == 10 and c.get("output_tokens") == 50 and c.get("cache_read_tokens") == 1000 and c.get("cache_write_tokens") == 200
      and c.get("failed_tools") == ["Bash"] and c.get("project") == "shop", str(c))
x = by_tool.get("codex", [{}])[0]
check("codex: cumulative totals, cached input separated", x.get("input_tokens") == 400 and x.get("cache_read_tokens") == 200
      and x.get("output_tokens") == 80 and x.get("reasoning_tokens") == 9 and x.get("model") == "gpt-5-codex", str(x))
o = by_tool.get("opencode", [])
check("opencode: file storage and SQLite, with its own cost", sorted(r["input_tokens"] for r in o) == [70, 200]
      and abs(sum(r["reported_cost"] for r in o) - 0.012) < 1e-9, str(o))
pr = by_tool.get("pi", [{}])[0]
check("pi: usage, cost and failed tool", pr.get("input_tokens") == 400 and pr.get("reported_cost") == 0.0004 and pr.get("failed_tools") == ["bash"], str(pr))
g = by_tool.get("grok", [{}])[0]
check("grok: best-effort usage block", g.get("input_tokens") == 90 and g.get("output_tokens") == 9, str(g))
check("no content reaches the telemetry", "SECRET" not in tele_path.read_text())
r = e.factory("import", "all")
check("a second import adds nothing", len([l for l in tele_path.read_text().splitlines() if '"kind": "usage"' in l]) == len(rows), r.stdout)
jl(pi, [{"type": "message", "message": {"role": "assistant", "model": "deepseek-v4-flash", "timestamp": 1765713700000,
         "usage": {"input": 100, "output": 10, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0.0001}}}}])
e.factory("import", "pi")
new_rows = [json.loads(l) for l in tele_path.read_text().splitlines() if '"tool": "pi"' in l]
check("a growing session imports only the delta", len(new_rows) == 2 and new_rows[-1]["input_tokens"] == 100 and new_rows[-1]["reported_cost"] == 0.0001, str(new_rows))
r = e.factory("import", "all", "--init-prices")
prices = home / ".factory/prices.conf"
check("init-prices lists models without their own cost", "# claude-sonnet-5-5 = input" in prices.read_text()
      and "# gpt-5-codex = input" in prices.read_text() and "deepseek" not in prices.read_text().split("remove the #")[1], prices.read_text())
prices.write_text(prices.read_text() + "claude-sonnet-* = 3, 15, 0.3\ngpt-5-* = 1, 10, 0.1\ngrok-* = 2, 10\n")
r = e.factory("stats", "--all")
check("stats shows usage per tool, top projects and failing tools", "Agent usage (imported from session logs)" in r.stdout
      and "top projects:" in r.stdout and "Bash 1" in r.stdout and "no price for" not in r.stdout, r.stdout)
r = e.factory("import", "claude", "--inspect")
check("inspect reports files and models", "1 file(s) found" in r.stdout and "claude-sonnet-5-5" in r.stdout, r.stdout)
e.cleanup()

scenario("DD. brief to backlog to board: epics, stories, dependencies, GitHub issues, all done by the orchestrator")
e = Env("dd")
(e.project / "docs").mkdir(exist_ok=True)
(e.project / "docs" / "brief.md").write_text("Build a tool for athletics coaches: login, weekly report, profile.\n")
r = e.factory("brief", "docs/brief.md")
check("brief writes the backlog and lists the stories", r.returncode == 0 and (e.project / "odd/backlog.md").exists()
      and "S4" in r.stdout and "factory backlog approve" in r.stdout, r.stdout + r.stderr)
r = e.factory("brief", "docs/brief.md")
check("brief refuses to overwrite without --force", r.returncode != 0 and "--force" in (r.stdout + r.stderr))
bl = e.project / "odd/backlog.md"
bl.write_text(bl.read_text() + "- Which units, km or miles?\n")
r = e.factory("backlog", "approve")
check("open questions block the approval", r.returncode != 0 and "km or miles" in r.stdout, r.stdout + r.stderr)
bl.write_text(bl.read_text().replace("- Which units, km or miles?\n", ""))
r = e.factory("backlog", "approve", "--github")
items = [json.loads(p.read_text()) for p in sorted((e.project / ".factory/queue").glob("*.json"))]
check("approve queues 4 stories with dependencies", r.returncode == 0 and [i["feature"] for i in items] == ["setup", "login", "reports", "profile"]
      and items[3]["after"] == ["login"] and items[0]["epic"] == "E1", r.stdout + r.stderr + str(items))
issues = json.loads((e.gh_dir / "created_issues.json").read_text())
check("approve --github creates epic and story issues", len(issues) == 6 and sum("epic" in i["labels"] for i in issues) == 2
      and sum("status:todo" in i["labels"] for i in issues) == 4, str(issues))
r = e.factory("board")
check("board before running: setup To do, the rest Blocked", "## To do (1)" in r.stdout and "## Blocked (3)" in r.stdout, r.stdout)
r = e.factory("queue", "run", "--parallel", "2")
heads = [p["head"] for p in json.loads((e.gh_dir / "prs.json").read_text())]
check("dependency order respected", r.returncode == 0 and heads[0] == "feat/setup" and heads[-1] == "feat/profile"
      and heads.index("feat/login") < heads.index("feat/profile"), r.stdout + str(heads))
r = e.factory("board")
check("board after running: 4 Done", "## Done (4)" in r.stdout, r.stdout)
html_board = (e.project / ".factory/board.html").read_text()
check("HTML kanban written with columns and stories", "In review" in html_board and "profile" in html_board and 'http-equiv="refresh"' in html_board)
issues = json.loads((e.gh_dir / "created_issues.json").read_text())
stories = [i for i in issues if "story" in i["labels"]]
check("story issues moved to Done and closed", all(i["state"] == "closed" and "status:done" in i["labels"] and "status:todo" not in i["labels"] for i in stories), str(stories))
e.cleanup()

scenario("EE. trust gate with a backlog: dependents wait for your merge, then continue on their own")
e = Env("ee", {"trust_gate": "on", "trust_min_deliveries": "99"})
(e.project / "docs").mkdir(exist_ok=True)
(e.project / "docs" / "brief.md").write_text("brief\n")
e.factory("brief", "docs/brief.md")
e.factory("backlog", "approve")
r = e.factory("queue", "run", "--parallel", "2")
check("only setup runs, the rest wait for it", "waiting" in r.stdout and len(json.loads((e.gh_dir / "prs.json").read_text())) == 1, r.stdout)
r = e.factory("board")
check("board: setup In review, 3 Blocked", "## In review (1)" in r.stdout and "## Blocked (3)" in r.stdout, r.stdout)
url = json.loads((e.gh_dir / "prs.json").read_text())[0]["url"]
subprocess.run([str(FAKES / "gh"), "pr", "merge", url], env=e.env, check=True, capture_output=True)
r = e.factory("queue", "run", "--parallel", "2")
heads = [p["head"] for p in json.loads((e.gh_dir / "prs.json").read_text())]
check("after your merge, login and reports start, profile keeps waiting", sorted(heads[1:]) == ["feat/login", "feat/reports"], r.stdout + str(heads))
r = e.factory("board")
check("board: 1 Done, 2 In review, 1 Blocked", "## Done (1)" in r.stdout and "## In review (2)" in r.stdout and "## Blocked (1)" in r.stdout, r.stdout)
e.cleanup()

TASK = "Add the feature.\n\nAcceptance criteria:\n- it is accepted\n"


def acc_store(env):
    root = env.tmp / "home" / ".factory" / "acceptance"
    return next(root.iterdir()) if root.exists() and any(root.iterdir()) else None


scenario("FF. sealed acceptance: authored first, hidden from the implementer, symptoms back, merged suite kept")
e = Env("ff", extra_env={"FAKE_ACC_LAZY": "1"})
r = e.factory("go", "foxa", "--prompt", TASK, "--quiet")
check("go exits 0", r.returncode == 0, r.stdout + r.stderr)
acc = [x for x in e.runs() if x["kind"] == "acceptance"]
check("first acceptance run failed, second passed", [x["own"] for x in acc] == ["fail", "pass"], str(acc))
runs_dir = e.project / ".factory" / "runs" / "foxa"
prompts = sorted(runs_dir.glob("*-implement.prompt.md"))
first, second = prompts[0].read_text(), prompts[-1].read_text()
check("implementer got the contract, never the test", "Interface contract (fixed)" in first and "grep -qx" not in first + second
      and "check.sh" not in first + second, first[-600:])
check("feedback is a symptom", "foxa.txt should contain a line accepted" in second and "Sealed acceptance checks failed" in second, second[-800:])
check("sealed files never reach the remote", not any("acceptance-" in f for f in e.remote_files("dev")), str(e.remote_files("dev")))
store = acc_store(e)
meta = json.loads((store / "foxa" / "meta.json").read_text())
check("suite stored outside the project and marked merged", meta["status"] == "merged" and meta["base_rc"] != 0, str(meta))
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR body reports the acceptance result", "Sealed acceptance checks: own suite pass" in body, body[:1500])
check("implement call denies reading the sealed store", "acceptance" in (runs_dir.parent.parent / "runs.jsonl").read_text())
lessons_rows = (e.project / ".factory" / "lessons.jsonl").read_text()
check("the fix recorded a lesson", "acceptance criterion" in lessons_rows and '"source": "acceptance"' in lessons_rows, lessons_rows)
r = e.factory("lessons")
check("factory lessons lists it", "acceptance criterion" in r.stdout, r.stdout)
r = e.factory("acceptance", "list")
check("factory acceptance list shows the suite", "foxa" in r.stdout and "merged" in r.stdout, r.stdout + r.stderr)

# regression: a later feature breaks foxa; the merged suite catches it and the implementer restores it
r = e.factory("go", "foxb", "--prompt", "x", "--quiet", env={"FAKE_BREAK": "foxa", "FAKE_ACC_LAZY": "0"})
check("regression run caught the break and the fix merged", r.returncode == 0, r.stdout + r.stderr)
reg = [x for x in e.runs() if x["kind"] == "acceptance" and x["feature"] == "foxb"]
check("regression failed once, then passed", [x["regression"] for x in reg] == ["fail", "pass"], str(reg))
second = sorted((e.project / ".factory/runs/foxb").glob("*-implement.prompt.md"))[-1].read_text()
check("later prompts carry the lessons block", "Lessons from rejections in this project" in second, second[-900:])
e.cleanup()

scenario("GG. vacuous suite (passes on the base code) is discarded; BLOCKED author means gates only")
e = Env("gg", extra_env={"FAKE_ACC": "vacuous"})
r = e.factory("go", "golfa", "--prompt", TASK, "--quiet")
meta = json.loads((acc_store(e) / "golfa" / "meta.json").read_text())
check("vacuous suite discarded, delivery continues", r.returncode == 0 and meta["status"] == "vacuous", r.stdout + str(meta))
r = e.factory("go", "golfb", "--prompt", TASK, "--quiet", env={"FAKE_ACC_BLOCK": "1"})
meta = json.loads((acc_store(e) / "golfb" / "meta.json").read_text())
check("blocked author: no suite, still merged", r.returncode == 0 and meta["status"] == "blocked", r.stdout + str(meta))
e.cleanup()

scenario("HH. conflict with work merged meanwhile: the implementer resolves it, no review cycle spent")
e = Env("hh", {"max_review_cycles": "1"}, {"FAKE_SHARED": "1"})
e.factory("feature", "hotb")
r = e.factory("go", "hota", "--prompt", "x", "--quiet")
check("first feature merged", r.returncode == 0, r.stdout + r.stderr)
r = e.factory("go", "hotb", "--prompt", "x", "--quiet")
check("second feature merged after resolving the conflict", r.returncode == 0 and e.feature_state("hotb")["status"] == "merged", r.stdout + r.stderr)
check("one conflict recorded", len([x for x in e.runs() if x["kind"] == "conflict"]) == 1, str(e.runs()))
shared = e.git("show", "dev:shared.txt", cwd=e.remote).stdout
check("both changes kept, no markers", "hota" in shared and "hotb" in shared and "<<<<" not in shared, shared)
check("no lesson recorded for a conflict", "never be recorded" not in ((e.project / ".factory/lessons.jsonl").read_text()
      if (e.project / ".factory/lessons.jsonl").exists() else ""))
e.cleanup()

scenario("II. risky paths wait for you; CI failure goes back to the implementer; review posted on the PR")
e = Env("ii", {"risky_paths": "risky*"})
r = e.factory("go", "risky-one", "--prompt", "x", "--quiet")
check("risky change: PR opened, not merged, exit 2", r.returncode == 2 and not merges(e) and e.feature_state("risky-one")["status"] == "needs-human", r.stdout + r.stderr)
body = json.loads((e.gh_dir / "prs.json").read_text())[0]["body"]
check("PR lists the risky file", "risky-one.txt (waits for you)" in body, body[:1500])
check("review posted as a PR comment", any(c.startswith("pr comment") for c in e.gh_calls()) and "Factory review: PASS" in (e.gh_dir / "comments.log").read_text())
e.cleanup()
e = Env("ii2", extra_env={"FAKE_GH_CI": "fail_once"})
r = e.factory("go", "india-ci", "--prompt", "x", "--quiet")
check("CI failure fixed and merged", r.returncode == 0 and e.feature_state("india-ci")["status"] == "merged", r.stdout + r.stderr)
prompt = sorted((e.project / ".factory/runs/india-ci").glob("*-implement.prompt.md"))[-1].read_text()
check("the failed CI log reached the implementer", "expected 3 rows, got 2" in prompt and "CI failed" in prompt, prompt[-800:])
e.cleanup()

scenario("JJ. plan_approval = agent: a medium low-risk plan is approved by the reviewer, high risk still waits")
e = Env("jj", {"plan_approval": "agent"}, {"FAKE_PLAN_SIZE": "medium"})
r = e.factory("go", "julia", "--prompt", "x", "--quiet")
check("approved by the agent and merged", r.returncode == 0 and e.feature_state("julia")["plan_approved"].startswith("agent"), r.stdout + r.stderr)
r = e.factory("go", "julib", "--prompt", "x", "--quiet", env={"FAKE_PLAN_RISK": "high"})
check("high-risk plan still stops for you", r.returncode == 2 and e.feature_state("julib")["status"] == "plan-review", r.stdout + r.stderr)
e.cleanup()

scenario("KK. bench: base SHA recorded on every delivery")
e = Env("kk")
for feat in ("kilo", "kappa"):
    r = e.factory("go", feat, "--prompt", TASK, "--quiet")
    check(f"{feat} delivered with a sealed suite", r.returncode == 0, r.stdout + r.stderr)
store = acc_store(e)
kilo_meta = json.loads((store / "kilo" / "meta.json").read_text())
kilo_state = e.feature_state("kilo")
check("feature state records the base SHA", re.fullmatch(r"[0-9a-f]{40}", kilo_state.get("base_sha", "")), str(kilo_state))
check("sealed suite meta records the same base SHA", kilo_meta.get("base_sha") and kilo_meta.get("base_sha") == kilo_state.get("base_sha"), str(kilo_meta))
rec = [x for x in e.runs() if x["kind"] == "feature" and x["feature"] == "kilo"]
check("delivery record carries the base SHA", rec and rec[-1].get("base_sha") and rec[-1].get("base_sha") == kilo_state.get("base_sha"), str(rec))
kappa_base = e.feature_state("kappa").get("base_sha", "")
check("the second feature starts from a later base", kappa_base and kappa_base != kilo_state.get("base_sha")
      and e.git("merge-base", "--is-ancestor", kilo_state.get("base_sha", "x"), kappa_base).returncode == 0)

scenario("LL. bench: candidates, new suite, tasks from past deliveries")
# kappa was delivered before base SHAs were recorded: the SHA must come back from its merge commit
kappa_meta_file = store / "kappa" / "meta.json"
kappa_meta = json.loads(kappa_meta_file.read_text())
kappa_meta.pop("base_sha", None)
kappa_meta_file.write_text(json.dumps(kappa_meta))
kappa_state_file = e.project / ".factory" / "features" / "kappa.json"
kappa_state = json.loads(kappa_state_file.read_text())
kappa_state.pop("base_sha", None)
kappa_state_file.write_text(json.dumps(kappa_state))
r = e.factory("bench", "candidates")
check("candidates lists both delivered features", r.returncode == 0 and "kilo" in r.stdout and "kappa" in r.stdout, r.stdout + r.stderr)
r = e.factory("bench", "new", "impl")
suite_dir = e.project / ".factory" / "bench" / "impl"
check("bench new writes suite.conf and a tasks folder", r.returncode == 0 and (suite_dir / "suite.conf").exists()
      and (suite_dir / "tasks").is_dir(), r.stdout + r.stderr)
r = e.factory("bench", "new", "impl")
check("bench new refuses to overwrite a suite", r.returncode != 0 and "exists" in r.stderr, r.stdout + r.stderr)
r = e.factory("bench", "add", "impl", "kilo", "kappa")
check("bench add exits 0", r.returncode == 0, r.stdout + r.stderr)


def front(path):
    text = path.read_text()
    head, body = text.split("\n---\n", 1)
    return dict(l.split(": ", 1) for l in head.splitlines()[1:] if ": " in l), body


kilo_task, kilo_body = front(suite_dir / "tasks" / "kilo.md")
kappa_task, _ = front(suite_dir / "tasks" / "kappa.md")
check("task pins the base SHA of the delivery", kilo_task.get("base_sha") == kilo_state["base_sha"], str(kilo_task))
check("old delivery: base SHA recovered from the merge commit", kappa_task.get("base_sha") == kappa_base, f"{kappa_task} vs {kappa_base}")
check("task names its sealed suite and keeps the prompt", kilo_task.get("acceptance") == "kilo" and "it is accepted" in kilo_body, str(kilo_task))
plan_files = e.git("diff-tree", "--no-commit-id", "--name-only", "-r", kilo_task.get("plan_sha", "HEAD")).stdout.split()
check("plan SHA is the commit that holds only the approved plan", kilo_task.get("plan_doc") == "odd/tasks/kilo.md"
      and plan_files == ["odd/tasks/kilo.md"], f"{kilo_task} {plan_files}")
conf_text = (suite_dir / "suite.conf").read_text()
check("suite.conf lists the new tasks", re.search(r"^tasks = kilo, kappa$", conf_text, re.M), conf_text)
r = e.factory("bench", "add", "impl", "nope")
check("bench add rejects a feature without a sealed suite", r.returncode != 0 and "nope" in r.stderr, r.stdout + r.stderr)

scenario("MM. bench run: isolated trials graded by the sealed suites, reviewers measured against them")
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write(f"fake-lazy = FAKE_ACC_LAZY=1 sh {FAKES}/fake_impl.sh {{prompt_file}}\n"
                 f"fake-tamper = sh {FAKES}/fake_tamper_review.sh {{prompt_file}}\n")
with (suite_dir / "suite.conf").open("a") as handle:
    handle.write("config: good | runner_implement=fake\n"
                 "config: lazy | runner_implement=fake-lazy | max_attempts=1\n"
                 "reviewer: tamper | runner_review=fake-tamper\n"
                 "reviewer: yes | runner_review=fake-review\n")
e.git("add", "-A")
e.git("commit", "-q", "-m", "test: bench suite")
central = e.tmp / "home" / ".factory" / "telemetry" / "runs.jsonl"
before = {
    "runs": len(e.runs()), "central": len(central.read_text().splitlines()),
    "lessons": (e.project / ".factory" / "lessons.jsonl").read_text() if (e.project / ".factory" / "lessons.jsonl").exists() else "",
    "states": sorted(p.name for p in (e.project / ".factory" / "features").glob("*.json")),
    "dev": e.git("rev-parse", "dev", cwd=e.remote).stdout, "main": e.git("rev-parse", "main", cwd=e.remote).stdout,
    "local": e.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").stdout, "gh": len(e.gh_calls()),
}
e.set_conf({"bench_trials": "2"})
r = e.factory("bench", "run", "impl", "--dry-run")
check("an empty trials line falls back to bench_trials", "x 2 = 8 trial(s)" in r.stdout, r.stdout + r.stderr)
e.set_conf({"bench_trials": "1"})
r = e.factory("bench", "run", "impl", "--dry-run")
check("dry run prints the 4-trial matrix and runs nothing", r.returncode == 0 and "4 trial(s)" in r.stdout
      and not (e.tmp / "home" / ".factory" / "bench").exists(), r.stdout + r.stderr)
r = e.factory("bench", "run", "impl", "--quiet")
check("bench run exits 0", r.returncode == 0, r.stdout + r.stderr)
bench_home = e.tmp / "home" / ".factory" / "bench"
runs_found = sorted(bench_home.glob("*/impl/*/results.json"))
results = json.loads(runs_found[-1].read_text()) if runs_found else {"trials": []}
trials = {(t["task"], t["config"]): t for t in results["trials"]}
check("four trials recorded", len(trials) == 4, str(list(trials)))
good = [trials.get((t, "good"), {}) for t in ("kilo", "kappa")]
lazy = [trials.get((t, "lazy"), {}) for t in ("kilo", "kappa")]
check("good config solves both tasks on the first try", all(t.get("solved") and t.get("attempts") == 1 for t in good), str(good))
check("lazy config with one attempt solves none", all(t.get("solved") is False and t.get("acceptance") == "fail" for t in lazy), str(lazy))
check("trials started from the pinned base", all(t.get("base_sha") == kilo_state["base_sha"] for t in (trials.get(("kilo", "good"), {}), trials.get(("kilo", "lazy"), {}))))
check("the reused plan reached the implementer", all(t.get("plan") == "reused" for t in good + lazy), str(good))
yes = [rv for t in trials.values() for rv in t.get("reviews", []) if rv["reviewer"] == "yes"]
check("approving reviewer: agrees on solved trials, false approvals on failed ones",
      sorted((rv["agree"], rv["verdict"]) for rv in yes) == [(False, "PASS"), (False, "PASS"), (True, "PASS"), (True, "PASS")], str(yes))
tamper = [rv for t in trials.values() for rv in t.get("reviews", []) if rv["reviewer"] == "tamper"]
check("a reviewer that commits is caught and undone", tamper and all(rv["tampered"] for rv in tamper), str(tamper))
later_prompts = list(runs_found[-1].parent.glob("trials/*/*-review.prompt.md"))
check("the next reviewer never saw the tampered commit", later_prompts and not any("tamper.txt" in p.read_text() for p in later_prompts), str(later_prompts))
check("final diffs saved per trial", len(list(runs_found[-1].parent.glob("trials/*/final.diff"))) == 4)
impl_prompt = next(runs_found[-1].parent.glob("trials/kilo-good-1/*-implement.prompt.md")).read_text()
check("trial prompt: original task, approved plan and the sealed contract, no lessons or board",
      "it is accepted" in impl_prompt and "## Approved plan" in impl_prompt and "Interface contract (fixed)" in impl_prompt
      and "Lessons from rejections" not in impl_prompt and "shared board" not in impl_prompt, impl_prompt[-1500:])
trial_log = [json.loads(l) for l in (runs_found[-1].parent / "runs.jsonl").read_text().splitlines()]
check("trial telemetry kept in the results folder", any(x["kind"] == "implement" and x["feature"] == "kilo-lazy-1" for x in trial_log)
      and any(x["kind"] == "acceptance" and x["own"] == "fail" for x in trial_log), str(trial_log[:3]))
plan_in_trial = next(runs_found[-1].parent.glob("trials/kilo-good-1/final.diff")).read_text()
check("the reused plan is the delivery's own plan document", "odd/tasks/kilo-good-1.md" in plan_in_trial and "S1: the file exists" in plan_in_trial)
check("project telemetry untouched", len(e.runs()) == before["runs"], f"{len(e.runs())} vs {before['runs']}")
check("central telemetry untouched", len(central.read_text().splitlines()) == before["central"])
check("lessons untouched", ((e.project / ".factory" / "lessons.jsonl").read_text() if (e.project / ".factory" / "lessons.jsonl").exists() else "") == before["lessons"])
check("no bench feature states in the project", sorted(p.name for p in (e.project / ".factory" / "features").glob("*.json")) == before["states"])
check("remote dev and main untouched", e.git("rev-parse", "dev", cwd=e.remote).stdout == before["dev"]
      and e.git("rev-parse", "main", cwd=e.remote).stdout == before["main"])
check("no bench branches left and local branches unchanged",
      e.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads").stdout == before["local"], e.git("branch", "-a").stdout)
check("no worktrees left", len(e.git("worktree", "list").stdout.splitlines()) == 1, e.git("worktree", "list").stdout)
check("gh never called", len(e.gh_calls()) == before["gh"])
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write(f"fake-slow = sleep 1; sh {FAKES}/fake_impl.sh {{prompt_file}}\n")
with (suite_dir / "suite.conf").open("a") as handle:
    handle.write("config: slow | runner_implement=fake-slow\n")
e.set_conf({"bench_max_minutes": "0.01"})
r = e.factory("bench", "run", "impl", "--config", "slow", "--quiet")
latest = sorted(bench_home.glob("*/impl/*/results.json"))
budget_run = json.loads(latest[-1].read_text())
check("bench budget stops before the next trial", r.returncode == 0 and len(budget_run["trials"]) == 1
      and "1 trial(s) not run" in (budget_run.get("stopped") or ""), json.dumps(budget_run)[:600])
check("each run gets its own results folder", len(latest) == 2, str(latest))
e.set_conf({"bench_max_minutes": "120"})
r = e.factory("bench", "run", "impl", "--config", "nope")
check("unknown --config is rejected", r.returncode != 0 and "nope" in r.stderr, r.stdout + r.stderr)

scenario("NN. bench report and scoring")
first_run = runs_found[-1].parent
report_md = (first_run / "report.md").read_text() if (first_run / "report.md").exists() else ""
check("bench run writes report.md", report_md.startswith("# Bench: impl"), report_md[:300])
r = e.factory("bench", "report", "impl", "--run", first_run.name)
rows = {l.split("|")[1].strip(): [c.strip() for c in l.split("|")[2:-1]] for l in r.stdout.splitlines() if l.startswith("| ")}
check("implementer table: good 2/2 on the first try, lazy 0/2", rows.get("good", [""])[0].startswith("2/2")
      and rows.get("good", ["", ""])[1] == "2/2" and rows.get("lazy", [""])[0].startswith("0/2"), r.stdout)
check("reviewer table: the approver agrees half the time with two false approvals",
      rows.get("yes", [""])[:4] == ["4", "50%", "2", "0"], r.stdout)
check("reviewer table: the tamperer is flagged", rows.get("tamper", [""] * 6)[5] == "4", r.stdout)
check("per-task table names every cell", "| kilo |" in r.stdout and "| kappa |" in r.stdout and "not solved" in r.stdout, r.stdout)
r = e.factory("bench", "report", "impl")
check("report defaults to the latest run", r.returncode == 0 and "| slow |" in r.stdout and "Stopped early" in r.stdout, r.stdout)
runs_before = len(e.runs())
r = e.factory("bench", "run", "impl", "--config", "good", "--score", "--quiet", env={"FAKE_EFF": "mostly_efficient"})
scored = json.loads(sorted(bench_home.glob("*/impl/*/results.json"))[-1].read_text())
check("--score grades every trial into the bench results", r.returncode == 0 and all(
    t.get("scores", {}).get("efficiency") == 0.8 and "test-quality" in t.get("scores", {}) for t in scored["trials"]), json.dumps(scored["trials"])[:800])
check("report shows the scorer columns", "efficiency" in r.stdout and "0.80" in r.stdout, r.stdout[-1500:])
check("scoring stays out of project telemetry", len(e.runs()) == runs_before)
r = e.factory("bench", "report", "nosuite")
check("report on an unknown suite fails clearly", r.returncode != 0 and "nosuite" in r.stderr, r.stderr)
e.cleanup()

scenario("OO. model routing: every role gets its own model, never the Claude CLI default by accident")
e = Env("oo", {"runner_implement": "fake", "model_implement": "deepseek-v4-flash", "runner_plan": "claude",
               "runner_orchestrate": "claude", "runner_review": "claude-review", "runner_score": "claude-review",
               "plan": "auto", "scoring": "on"})
claude_log = e.tmp / "claude-calls.log"
cenv = {"PATH": f"{FAKES}/claude-bin:{e.env['PATH']}", "FAKE_CLAUDE_LOG": str(claude_log)}


def role_table(stdout):
    found = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] in ("plan", "orchestrate", "implement", "fix", "acceptance", "review",
                                            "review_high", "verify", "score"):
            found[parts[0]] = (parts[1], parts[2], " ".join(parts[3:]))
    return found


r = e.factory("runners", env=cenv)
roles = role_table(r.stdout)
check("runners shows the resolved model of every role", len(roles) == 9, r.stdout)
check("plan: Claude with Opus (kit default), not the implementer's model", roles.get("plan", ())[:2] == ("claude", "claude-opus-5-5"), str(roles))
check("implement: the project's runner and model", roles.get("implement", ())[:3] == ("fake", "deepseek-v4-flash", "project"), str(roles))
check("review: Haiku, high-risk review: Sonnet", roles.get("review", ())[1:2] == ("claude-haiku-5-5",)
      and roles.get("review_high", ())[1:2] == ("claude-sonnet-5-5",), str(roles))
check("score and verify: Haiku", roles.get("score", ())[1:2] == ("claude-haiku-5-5",) and roles.get("verify", ())[1:2] == ("claude-haiku-5-5",), str(roles))
check("fix and acceptance follow the implementer's runner and model", roles.get("fix", ())[:2] == ("fake", "deepseek-v4-flash")
      and roles.get("acceptance", ())[:2] == ("fake", "deepseek-v4-flash"), str(roles))
r = e.factory("go", "alpha", "--prompt", "add alpha", "--quiet", env=cenv)
check("delivery with Claude planner, reviewer and scorer exits 0", r.returncode == 0, r.stdout + r.stderr)
calls = claude_log.read_text().split("\n") if claude_log.exists() else []
check("the Claude CLI was never left on its default model", calls and not any("cli-default" in c for c in calls), str(calls))
check("Claude calls: plan on Opus, review and scores on Haiku",
      "plan claude-opus-5-5" in calls and "review claude-haiku-5-5" in calls and "score claude-haiku-5-5" in calls, str(calls))
by_kind = {}
for x in e.runs():
    by_kind.setdefault(x["kind"], set()).add((x.get("runner"), x.get("model")))
check("telemetry records the model each role really used",
      by_kind.get("plan") == {("claude", "claude-opus-5-5")} and by_kind.get("implement") == {("fake", "deepseek-v4-flash")}
      and by_kind.get("review") == {("claude-review", "claude-haiku-5-5")} and by_kind.get("score") == {("claude-review", "claude-haiku-5-5")},
      str(by_kind))
e.set_conf({"model_review": "default", "runner_fix": "claude"})
(e.project / ".factory" / "models.conf").write_text("review_high.claude = claude-opus-5-5\nplan.claude =\n")
r = e.factory("runners", env=cenv)
roles = role_table(r.stdout)
check("model_review = default means the tool's own default, on purpose", roles.get("review", ())[1:] == ("(cli", "default) tool default")
      or roles.get("review", ())[2] == "tool default", str(roles))
check("a project models.conf overrides the kit", roles.get("review_high", ())[1] == "claude-opus-5-5", str(roles))
check("a Claude planner never inherits a non-Claude implementer model", roles.get("plan", ())[1] != "deepseek-v4-flash", str(roles))
check("runner_fix = claude: quick fixes on Haiku", roles.get("fix", ())[:2] == ("claude", "claude-haiku-5-5"), str(roles))
r = e.factory("check", str(e.project), env=cenv)
check("check warns when a Claude role runs on the CLI default", "review runs claude on the CLI's default model" in r.stdout, r.stdout)
check("check warns for the planner left without a model too", "plan runs claude on the CLI's default model" in r.stdout, r.stdout)

scenario("PP. no scoring for a delivery that never implemented anything")
e = Env("pp", {"plan": "auto", "runner_plan": "nope-planner", "scoring": "on"})
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write("nope-planner = sh -c 'exit 1' {prompt_file}\n")
r = e.factory("go", "beta", "--prompt", "add beta", "--quiet")
kinds = [x["kind"] for x in e.runs()]
check("planning failed", r.returncode != 0 and "plan" in kinds, r.stdout + r.stderr)
check("no scorer ran on it", "score" not in kinds, str(kinds))
e.cleanup()

scenario("QQ. Windows-proofing: undecodable output, POSIX shell, a broken acceptance author is never silent")
e = Env("qq")
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write(f"fake-bytes = printf '\\235 caf\\303\\251 \\342\\200\\235\\n'; sh {FAKES}/fake_impl.sh {{prompt_file}}\n"
                 "broken = sh -c 'exit 1' {prompt_file}\n")
e.set_conf({"runner_implement": "fake-bytes"})
r = e.factory("go", "qbytes", "--prompt", "add qbytes", "--quiet")
check("output with bytes that are not UTF-8 does not crash the run", r.returncode == 0 and "Traceback" not in r.stderr, r.stdout + r.stderr)
e.set_conf({"runner_implement": "fake"})
probe = e.tmp / "probe.md"
probe.write_text("expanded-prompt")
code = ("import os, shutil, sys; sys.path.insert(0, sys.argv[1]); from factorylib import common; common.WINDOWS = True; "
        "os.environ.pop('FACTORY_SHELL', None); args, shell = common.shell_command('echo $(cat ' + sys.argv[2] + ')'); "
        "print(shell, os.path.basename(args[0])); print(common.run('echo $(cat ' + sys.argv[2] + ')').stdout.strip())")
r = subprocess.run([sys.executable, "-c", code, str(KIT / "lib"), str(probe)], capture_output=True, text=True, env=e.env)
check("on Windows commands go through bash, so $(cat file) is expanded", r.stdout.split("\n")[:2] == ["False bash", "expanded-prompt"], r.stdout + r.stderr)
r = e.factory("runners")
check("factory runners names the shell", "Commands run through: /bin/sh" in r.stdout, r.stdout[:300])
e.set_conf({"acceptance": "auto", "runner_acceptance": "broken"})
r = e.factory("go", "qauto", "--prompt", TASK)
check("acceptance auto: a broken author warns loudly and the delivery goes on", r.returncode == 0
      and "WARNING: the acceptance author failed" in r.stdout, r.stdout[-1500:] + r.stderr)
body = next((c for c in e.gh_calls() if "pr create" in c and "qauto" in c), "")
bodies = sorted((e.project / ".factory" / "runs" / "qauto").glob("*-pr-body.md"))
check("the PR says the sealed suite is NOT AVAILABLE", bodies and "**NOT AVAILABLE**" in bodies[-1].read_text(), body)
e.set_conf({"acceptance": "on"})
r = e.factory("go", "qon", "--prompt", TASK, "--quiet")
check("acceptance on: a broken author stops the delivery", r.returncode != 0 and e.feature_state("qon")["status"] == "acceptance-failed",
      r.stdout + r.stderr)
check("no PR was opened for it", not any("feat/qon" in c and "pr create" in c for c in e.gh_calls()))
e.set_conf({"runner_acceptance": "fake"})
r = e.factory("go", "qon", "--quiet")
check("once the runner works, go resumes and writes the suite", r.returncode == 0 and (acc_store(e) / "qon" / "meta.json").exists()
      and json.loads((acc_store(e) / "qon" / "meta.json").read_text())["status"] in ("active", "merged"), r.stdout + r.stderr)
e.cleanup()

scenario("RR. setup that touches tracked files, precise planning errors, broken worktrees cost no attempt")
e = Env("rr", {"plan": "auto", "setup": "echo '<!-- touched by setup -->' >> AGENTS.md"})
r = e.factory("go", "rsetup", "--prompt", "add rsetup")
check("a setup that rewrites a tracked file does not fail planning", r.returncode == 0, r.stdout[-1200:] + r.stderr)
check("it is restored with a warning that names the file", "WARNING: setup" in r.stdout and "AGENTS.md" in r.stdout
      and "npm ci" in r.stdout, r.stdout[:1500])
check("the touched file never reaches the remote", "touched by setup" not in e.git("show", "dev:AGENTS.md", cwd=e.remote).stdout)
check("telemetry records the restore", any(x["kind"] == "setup" and x["feature"] == "rsetup" for x in e.runs()))
e.set_conf({"setup": ""})
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write("plan-nocommit = sh -c 'mkdir -p odd/tasks; echo plan > odd/tasks/$(basename $PWD).md; "
                 "echo PLAN_SIZE: small; echo PLAN_RISK: low' {prompt_file}\n"
                 "plan-none = sh -c 'echo nothing' {prompt_file}\n"
                 f"plan-junk = sh -c 'sh {FAKES}/fake_impl.sh \"$1\"; echo junk > junk.txt' sh {{prompt_file}}\n")
e.set_conf({"runner_plan": "plan-nocommit"})
r = e.factory("go", "rnocommit", "--prompt", "add rnocommit", "--quiet")
check("planning error says the plan was not committed", r.returncode != 0 and "was written but not committed"
      in e.feature_state("rnocommit")["note"], e.feature_state("rnocommit").get("note"))
e.set_conf({"runner_plan": "plan-none"})
r = e.factory("go", "rnone", "--prompt", "add rnone", "--quiet")
check("planning error says the plan was never written", "did not write odd/tasks/rnone.md" in e.feature_state("rnone")["note"],
      e.feature_state("rnone").get("note"))
e.set_conf({"runner_plan": "plan-junk"})
r = e.factory("go", "rjunk", "--prompt", "add rjunk", "--quiet")
check("leftovers outside the plan are discarded, the delivery goes on", r.returncode == 0
      and "junk.txt" not in e.remote_files("dev"), r.stdout + r.stderr)
e.set_conf({"runner_plan": "fake", "plan": "off"})
r = e.factory("feature", "rbroken")
wt = Path(e.feature_state("rbroken")["worktree"])
e.git("checkout", "-q", "--detach", cwd=wt)
before = len([x for x in e.runs() if x["kind"] == "implement"])
r = e.factory("run", "rbroken", "--prompt", "add rbroken", "--quiet")
state = e.feature_state("rbroken")
check("a broken worktree stops before the agent runs", r.returncode != 0 and state["status"] == "worktree-broken"
      and "detached" in state["note"] and len([x for x in e.runs() if x["kind"] == "implement"]) == before, str(state))
e.cleanup()

scenario("SS. a runner out of quota is runner-unavailable, never needs-human, and go resumes where it stopped")
e = Env("ss", {"plan": "off"})
with (e.project / ".factory" / "runners.conf").open("a") as handle:
    handle.write(f"quota = sh {FAKES}/fake_quota.sh {{prompt_file}}\n")
e.set_conf({"runner_review": "quota"})
r = e.factory("go", "squota", "--prompt", "add squota", "--quiet", env={"FAKE_QUOTA_RC": "0"})
state = e.feature_state("squota")
check("review out of quota: runner-unavailable, not needs-human", r.returncode != 0 and state["status"] == "runner-unavailable"
      and "5-hour limit" in state["note"] and "factory go squota" in state["note"], str(state.get("note")))
check("no PR was opened as if it had been reviewed", not any("pr create" in c and "feat/squota" in c for c in e.gh_calls()))
impl_before = len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "squota"])
e.set_conf({"runner_review": "fake-review"})
r = e.factory("go", "squota", "--quiet")
check("go resumes at the review, without implementing again", r.returncode == 0 and impl_before == 1
      and len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "squota"]) == 1, r.stdout + r.stderr)
check("and opens the PR once reviewed", any("pr create" in c and "feat/squota" in c for c in e.gh_calls()))
e.set_conf({"verify_agent": "on", "runner_verify": "quota", "verify_start": "npm run dev"})
r = e.factory("go", "sverify", "--prompt", "add sverify", "--quiet")
check("verifier out of quota: runner-unavailable, not fed back to the implementer", e.feature_state("sverify")["status"] == "runner-unavailable"
      and len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "sverify"]) == 1, e.feature_state("sverify").get("note"))
e.set_conf({"verify_agent": "off", "runner_score": "quota", "scoring": "on"})
r = e.factory("go", "sscore", "--prompt", "add sscore", "--quiet")
scores = [x for x in e.runs() if x["kind"] == "score" and x["feature"] == "sscore"]
check("scorer out of quota: recorded as unavailable, the next scorers are not called", len(scores) == 1
      and scores[0].get("unavailable") and "5-hour" in scores[0]["unavailable"], str(scores))
e.set_conf({"runner_score": "fake-score", "plan": "auto", "runner_plan": "quota"})
r = e.factory("go", "splan", "--prompt", "add splan", "--quiet")
check("planner out of quota: runner-unavailable", e.feature_state("splan")["status"] == "runner-unavailable", e.feature_state("splan").get("note"))
e.set_conf({"plan": "off", "acceptance": "auto", "runner_acceptance": "quota"})
r = e.factory("go", "sacc", "--prompt", TASK, "--quiet")
check("acceptance author out of quota: runner-unavailable, suite marked unavailable", e.feature_state("sacc")["status"] == "runner-unavailable"
      and json.loads((acc_store(e) / "sacc" / "meta.json").read_text())["status"] == "unavailable", e.feature_state("sacc").get("note"))
e.set_conf({"runner_acceptance": "fake"})
r = e.factory("go", "sacc", "--quiet")
check("and go writes the suite once the runner is back", r.returncode == 0
      and json.loads((acc_store(e) / "sacc" / "meta.json").read_text())["status"] in ("active", "merged"), r.stdout + r.stderr)
e.set_conf({"acceptance": "off", "runner_review": "quota"})
for name in ("sq1", "sq2"):
    e.factory("queue", "add", name, "--prompt", f"add {name}")
r = e.factory("queue", "run", env={"FAKE_QUOTA_RC": "0"})
items = {i["feature"]: i for i in (json.loads(p.read_text()) for p in (e.project / ".factory" / "queue").glob("*.json"))}
check("queue stops starting items once a runner is unavailable", "a runner is unavailable" in r.stdout
      and items["sq1"]["status"] == "blocked" and items["sq2"]["status"] == "queued", r.stdout + str({k: v["status"] for k, v in items.items()}))
e.cleanup()

scenario("TT. the queue follows the features; ship resolves conflicts with work merged outside the delivery")


def queue_items(env):
    return {i["feature"]: i for i in (json.loads(p.read_text()) for p in (env.project / ".factory" / "queue").glob("*.json"))}


e = Env("tt", {"plan": "auto"}, {"FAKE_PLAN_SIZE": "medium"})
for name in ("tqa", "tqb", "tqc"):
    e.factory("queue", "add", name, "--prompt", f"add {name}")
r = e.factory("go", "tqc", "--prompt", "add tqc", "--quiet", env={"FAKE_PLAN_SIZE": "small"})
check("a queued feature delivered by hand", r.returncode == 0, r.stdout + r.stderr)
check("its queue item is done at once", queue_items(e)["tqc"]["status"] == "done", str(queue_items(e)["tqc"]))
r = e.factory("queue", "run")
items = queue_items(e)
check("queue run: medium plans wait for approval", items["tqa"]["status"] == "blocked" and items["tqb"]["status"] == "blocked", r.stdout)
check("the hand-delivered feature was not delivered again", len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "tqc"]) == 1)
r = e.factory("approve", "tqa", "--run", "--quiet")
check("approve --run delivers and the item is done", r.returncode == 0 and queue_items(e)["tqa"]["status"] == "done", str(queue_items(e)["tqa"]))
e.factory("approve", "tqb")
check("approve without --run puts the item back in the queue", queue_items(e)["tqb"]["status"] == "queued", str(queue_items(e)["tqb"]))
r = e.factory("queue", "run")
check("and the next queue run delivers it", queue_items(e)["tqb"]["status"] == "done", r.stdout)
e.cleanup()

e = Env("tt2", {"max_review_cycles": "1"}, {"FAKE_SHARED": "1"})
r = e.factory("go", "tua", "--prompt", "x", "--no-merge", "--quiet")
check("first feature: PR open, waiting for a human", r.returncode == 0 and e.feature_state("tua")["status"] == "pr-open", r.stdout + r.stderr)
r = e.factory("go", "tub", "--prompt", "x", "--quiet")
check("a second feature touching the same file merges first", r.returncode == 0 and e.feature_state("tub")["status"] == "merged")
impl = len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "tua"])
r = e.factory("ship", "tua")
check("ship resolves the conflict instead of stopping", r.returncode == 0 and e.feature_state("tua")["status"] == "merged", r.stdout[-1500:] + r.stderr)
check("through one fix run", len([x for x in e.runs() if x["kind"] == "implement" and x["feature"] == "tua"]) == impl + 1
      and len([x for x in e.runs() if x["kind"] == "conflict" and x["feature"] == "tua"]) == 1)
shared = e.git("show", "dev:shared.txt", cwd=e.remote).stdout
check("both changes kept, no markers", "tua" in shared and "tub" in shared and "<<<<" not in shared, shared)
e.factory("go", "tuc", "--prompt", "x", "--no-merge", "--quiet")
e.factory("go", "tud", "--prompt", "x", "--quiet")
r = e.factory("ship", "tuc", "--no-resolve")
check("ship --no-resolve still stops at the conflict", e.feature_state("tuc")["status"] == "blocked-conflict", r.stdout + r.stderr)
e.cleanup()

scenario("UU. PR titles name the story; settled questions do not block a backlog")
e = Env("uu")
e.factory("queue", "add", "Coaches log in", "--prompt", "Epic E2: Coaching\nCoaches manage athletes.\n\nUser story S2: log in")
e.factory("go", "uplain", "--prompt", "add uplain", "--quiet")
e.factory("queue", "run")
titles = [p["title"] for p in json.loads((e.gh_dir / "prs.json").read_text())]
check("a story PR is titled by its story, not its epic", "feat(coaches-log-in): Coaches log in" in titles
      and not any(t.startswith("feat: Epic") for t in titles), str(titles))
check("an ad hoc delivery keeps its prompt as title", "feat: add uplain" in titles, str(titles))
backlog_text = """# Backlog

A task manager.

## E1 Tasks
Manage tasks.

### S1 create-task: Create a task | size S | risk low | after: -
As a user, I want to add a task.
Acceptance:
- the task appears

## Open questions
- [x] Storage: localStorage, no backend
- Settled: one list only
- ~~Dark theme?~~ yes, S5

## Settled questions
- Language: JavaScript

## Notes
- Keep the bundle small
"""
code = ("import sys, json; sys.path.insert(0, sys.argv[1]); from factorylib.backlog import parse; "
        "r = parse(sys.stdin.read()); print(json.dumps({'q': r['questions'], 'e': r['errors'], 'n': len(r['stories'])}))")
out = json.loads(subprocess.run([sys.executable, "-c", code, str(KIT / "lib")], input=backlog_text, capture_output=True, text=True).stdout)
check("settled questions and extra sections do not block approval", out == {"q": [], "e": [], "n": 1}, str(out))
out = json.loads(subprocess.run([sys.executable, "-c", code, str(KIT / "lib")], input=backlog_text.replace("- Settled: one list only",
      "- Which colour for done tasks?"), capture_output=True, text=True).stdout)
check("a real open question still blocks", out["q"] == ["Which colour for done tasks?"], str(out))
e.cleanup()

scenario("VV. edge cases: a runner given per call, test output that looks like an HTTP error")
code = """
import json, sys
sys.path.insert(0, sys.argv[1])
from factorylib import work, common
conf = {"runner_implement": "claude", "model_implement": "claude-opus-5-5"}
out = {
  "given_pi": work.resolve(sys.argv[2], conf, "implement", runner="pi")[1],
  "configured": work.resolve(sys.argv[2], conf, "implement")[1],
  "quota": common.unavailable("work\\nYou've hit your 5-hour limit - resets 2:50pm"),
  "api": common.unavailable("API Error: 429 rate_limit_error"),
  "test_output": common.unavailable("FAIL login.test.js\\n  expected status 401 to equal 200\\n  returns 401 for a bad password\\n1 failed"),
}
print(json.dumps(out))
"""
e = Env("vv")
r = subprocess.run([sys.executable, "-c", code, str(KIT / "lib"), str(e.project)], capture_output=True, text=True, env=e.env)
out = json.loads(r.stdout or "{}")
check("--runner pi never receives the project's Claude model", out.get("given_pi") == "" and out.get("configured") == "claude-opus-5-5", str(out) + r.stderr)
check("quota and API errors are recognised", out.get("quota") and out.get("api"), str(out))
check("test output with 401 is not mistaken for an unavailable runner", out.get("test_output") == "", str(out))
e.cleanup()

print(f"\n{len(passed)} passed, {len(failed)} failed")
if failed:
    print("Failed: " + "; ".join(failed))
    sys.exit(1)
