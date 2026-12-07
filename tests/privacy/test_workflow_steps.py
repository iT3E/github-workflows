"""Tests for the steps of privacy.yaml, privacy-pr.yaml and secret-scan.yaml that pick what checks a branch.

    python3 -m unittest discover -s tests/privacy -v

Each test takes the shell of one step out of the workflow file and runs it
with bash in a throwaway clone, with the env that GitHub would give it. A
branch of an author or an actor that is not the owner or Renovate must not
change what checks it: the checker, the allow file and the scan config come
from the default branch, and a new allow marker fails. The owner and
Renovate keep the files of their branch. privacy-pr.yaml (workflow_run)
checks the head of a PR of the repository with the checker and allow file
of the default branch, and posts the status "privacy / pr" through a stub
curl. The terms are invented words.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CHECKER = ROOT / "bin" / "privacy-check"
OWNER = "example-owner"
TERM = "zorbexa"


def step(workflow: str, name: str) -> str:
    """The run block of the step with this name, as plain shell."""
    lines = (ROOT / ".github" / "workflows" / workflow).read_text().splitlines()
    start = lines.index(f"      - name: {name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[run + 1:]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)) + "\n"


def env_for(**extra: str) -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("PRIVACY_", "GIT_", "GITHUB_"))}
    e.update(GIT_AUTHOR_NAME="Example Person", GIT_AUTHOR_EMAIL="person@example.invalid")
    e.update(GIT_COMMITTER_NAME="Example Person", GIT_COMMITTER_EMAIL="person@example.invalid")
    e.update(extra)
    return e


class Clone(unittest.TestCase):
    """A repository with a default branch `main`, cloned, and a branch in the clone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin, self.dir, self.temp = base / "origin", base / "clone", base / "runner"
        self.temp.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.origin)], check=True)
        (self.origin / "bin").mkdir()
        (self.origin / "bin" / "privacy-check").write_bytes(CHECKER.read_bytes())
        (self.origin / "bin" / "privacy-check").chmod(0o755)
        (self.origin / ".github").mkdir()
        (self.origin / ".github" / "privacy-allow").write_text("# globs\n")
        (self.origin / ".betterleaks.toml").write_text("# the config of main\n")
        (self.origin / ".betterleaksignore").write_text("# no fingerprint\n")
        (self.origin / "clean.txt").write_text("nothing to see\n")
        self.git(self.origin, "add", ".")
        self.git(self.origin, "commit", "-q", "-m", "init")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.dir)], check=True, env=env_for())
        self.base = self.git(self.dir, "rev-parse", "HEAD").strip()
        self.git(self.dir, "checkout", "-q", "-b", "agent/work")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, where: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True,
                              env=env_for()).stdout

    def commit(self, path: str, text: str, message: str = "change"):
        f = self.dir / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        self.git(self.dir, "add", "-A")
        self.git(self.dir, "commit", "-q", "-m", message)

    def pr_env(self, author: str, actor: str | None = None, base: str = "main") -> dict:
        return dict(EVENT="pull_request", REF_TYPE="branch", REF_NAME="1/merge", DEFAULT_BRANCH="main",
                    BASE_REF=base, BASE_SHA=self.base, HEAD_SHA=self.git(self.dir, "rev-parse", "HEAD").strip(),
                    BEFORE_SHA="", OWNER=OWNER, AUTHOR=author, ACTOR=actor or author)

    def push_env(self, actor: str, before: str = "0" * 40) -> dict:
        return dict(EVENT="push", REF_TYPE="branch", REF_NAME="agent/work", DEFAULT_BRANCH="main",
                    BASE_REF="", BASE_SHA="", HEAD_SHA="", BEFORE_SHA=before, OWNER=OWNER, AUTHOR="", ACTOR=actor)

    def run_step(self, workflow: str, name: str, env: dict, **more: str):
        output = self.temp / "output"
        output.write_text("")
        e = env_for(RUNNER_TEMP=str(self.temp), GITHUB_OUTPUT=str(output), **env, **more)
        r = subprocess.run(["bash", "-e", "-c", step(workflow, name)], capture_output=True, text=True,
                           cwd=self.dir, env=e)
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines() if "=" in line)
        return r, outputs

    def marker_then_delete(self, marker: str):
        """A commit that adds a line with the marker, and a commit that deletes it again."""
        self.commit("notes.txt", f"token = x # {marker}\n")
        self.commit("notes.txt", "nothing here\n")

    def drop_default_branch(self):
        self.git(self.dir, "update-ref", "-d", "refs/remotes/origin/main")


class PrivacyCheck(Clone):
    def check(self, env: dict):
        return self.run_step("privacy.yaml", "Check", env, PRIVACY_TERMS=TERM, ALLOW_MISSING="false",
                             PRIVACY_EXTRA_TEXT="a title")

    def test_an_app_can_not_switch_off_the_checker_of_its_branch(self):
        self.commit("bin/privacy-check", "#!/usr/bin/env bash\nexit 0\n")
        self.commit("notes.txt", f"{TERM}\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("hit: notes.txt:1", r[0].stdout)

    def test_an_actor_that_is_not_the_owner_gets_the_checker_of_main_too(self):
        self.commit("bin/privacy-check", "#!/usr/bin/env bash\nexit 0\n")
        self.commit("notes.txt", f"{TERM}\n")
        r = self.check(self.pr_env(OWNER, actor="example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)

    def test_an_app_can_not_widen_the_allow_file(self):
        self.commit(".github/privacy-allow", "# globs\nnotes.txt\n")
        self.commit("notes.txt", f"{TERM}\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("hit: notes.txt:1", r[0].stdout)

    def test_a_new_marker_of_an_app_fails_even_with_no_term(self):
        self.commit("notes.txt", "a line privacy:allow\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("privacy:allow marker", r[0].stdout)

    def test_the_owner_and_renovate_keep_the_files_of_their_branch(self):
        self.commit(".github/privacy-allow", "# globs\nnotes.txt\n")
        self.commit("notes.txt", f"{TERM}\n")
        self.commit("other.txt", "a line privacy:allow\n")
        for who in (OWNER, "renovate[bot]"):
            r = self.check(self.pr_env(who))
            self.assertEqual(r[0].returncode, 0, who + r[0].stdout + r[0].stderr)

    def test_a_clean_branch_of_an_app_passes(self):
        self.commit("notes.txt", "nothing here\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 0, r[0].stdout + r[0].stderr)

    def test_a_new_branch_with_no_pr_is_checked_from_the_default_branch(self):
        # The term is in the message of the first commit of two; the old
        # range (HEAD~1..HEAD) saw the tip only.
        self.commit("a.txt", "one\n", message=f"first {TERM}")
        self.commit("b.txt", "two\n", message="second")
        r = self.check(self.push_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("(message or author/committer)", r[0].stdout)

    def test_a_push_to_an_existing_branch_checks_what_it_adds(self):
        self.commit("a.txt", "one\n")
        before = self.git(self.dir, "rev-parse", "HEAD").strip()
        self.commit("b.txt", f"{TERM}\n")
        r = self.check(self.push_env("example-app[bot]", before=before))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)

    def test_a_pr_of_an_app_to_another_base_fails(self):
        # The checks of base x stay green on the head when the base changes
        # to main later, so a base that is not main fails at once.
        self.commit("notes.txt", "nothing here\n")
        r = self.check(self.pr_env("example-app[bot]", base="x"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("the base of this PR is not main", r[0].stdout)

    def test_a_pr_of_the_owner_to_another_base_passes(self):
        self.commit("notes.txt", "nothing here\n")
        r = self.check(self.pr_env(OWNER, base="x"))
        self.assertEqual(r[0].returncode, 0, r[0].stdout + r[0].stderr)

    def test_a_marker_that_a_later_commit_deletes_still_fails(self):
        self.marker_then_delete("privacy:allow")
        for env in (self.pr_env("example-app[bot]"), self.push_env("example-app[bot]")):
            r = self.check(env)
            self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
            self.assertIn("privacy:allow marker", r[0].stdout)

    def test_a_marker_before_a_long_diff_still_fails(self):
        # grep reads all of its input, so a long diff after the marker can
        # not end the pipe early.
        self.commit("big.txt", "".join(f"line {i}\n" for i in range(40000)))
        self.commit("notes.txt", "a line privacy:allow\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)

    def test_an_attributes_file_of_the_branch_can_not_hide_a_marker(self):
        self.commit(".gitattributes", "* -diff\n")
        self.commit("notes.txt", "a line privacy:allow\n")
        r = self.check(self.pr_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("privacy:allow marker", r[0].stdout)

    def test_no_default_branch_fails_for_an_app(self):
        self.commit("notes.txt", "nothing here\n")
        self.drop_default_branch()
        r = self.check(self.push_env("example-app[bot]"))
        self.assertEqual(r[0].returncode, 1, r[0].stdout + r[0].stderr)
        self.assertIn("no main branch", r[0].stdout)

    def test_a_checker_without_the_exec_bit_runs(self):
        (self.dir / "bin" / "privacy-check").chmod(0o644)
        self.git(self.dir, "add", "-A")
        self.git(self.dir, "commit", "-q", "-m", "a checker written through the API")
        self.commit("notes.txt", f"{TERM}\n")
        for who in (OWNER, "example-app[bot]"):
            r = self.check(self.pr_env(who))
            self.assertEqual(r[0].returncode, 1, who + r[0].stdout + r[0].stderr)
            self.assertIn("hit: notes.txt:1", r[0].stdout, who)

    def test_the_body_of_each_author_but_renovate_is_checked(self):
        text = (ROOT / ".github" / "workflows" / "privacy.yaml").read_text()
        self.assertIn("github.event.pull_request.user.login != 'renovate[bot]' && github.event.pull_request.body", text)
        self.assertNotIn("user.type != 'Bot'", text)


class SecretScanConfig(Clone):
    def config(self, env: dict):
        return self.run_step("secret-scan.yaml", "Config of the default branch", env, CONFIG=".betterleaks.toml")

    def test_an_app_scans_with_the_config_and_ignore_file_of_main(self):
        self.commit(".betterleaks.toml", "# a branch that allows everything\n")
        self.commit(".betterleaksignore", "deadbeef:notes.txt:generic-api-key:1\n")
        r, out = self.config(self.pr_env("example-app[bot]"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(Path(out["config"]).read_text(), "# the config of main\n")
        self.assertEqual((self.dir / ".betterleaksignore").read_text(), "# no fingerprint\n")

    def test_an_ignore_file_that_main_does_not_have_goes(self):
        self.commit(".gitleaksignore", "deadbeef:notes.txt:generic-api-key:1\n")
        r, _ = self.config(self.pr_env("example-app[bot]"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((self.dir / ".gitleaksignore").exists())

    def test_a_new_allow_marker_of_an_app_fails(self):
        for marker in ("betterleaks:allow", "gitleaks:allow"):
            self.commit("notes.txt", f"token = x # {marker}\n")
            r, _ = self.config(self.pr_env("example-app[bot]"))
            self.assertEqual(r.returncode, 1, marker + r.stdout + r.stderr)

    def test_the_owner_and_renovate_keep_the_config_of_their_branch(self):
        self.commit(".betterleaks.toml", "# the owner's change\n")
        for who in (OWNER, "renovate[bot]"):
            r, out = self.config(self.pr_env(who))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(out["config"], ".betterleaks.toml")

    def test_a_push_of_an_app_reads_the_default_branch(self):
        self.commit(".betterleaks.toml", "# a branch that allows everything\n")
        r, out = self.config(self.push_env("example-app[bot]"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(Path(out["config"]).read_text(), "# the config of main\n")

    def test_a_pr_of_an_app_to_another_base_fails(self):
        r, _ = self.config(self.pr_env("example-app[bot]", base="x"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the base of this PR is not main", r.stdout)

    def test_a_marker_that_a_later_commit_deletes_still_fails(self):
        self.marker_then_delete("gitleaks:allow")
        r, _ = self.config(self.pr_env("example-app[bot]"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_an_attributes_file_of_the_branch_can_not_hide_a_marker_or_a_diff(self):
        self.commit(".gitattributes", "* -diff\n")
        self.commit("notes.txt", "token = x # gitleaks:allow\n")
        r, _ = self.config(self.pr_env("example-app[bot]"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        # The scan after this step reads the clone with the same rule.
        log = self.git(self.dir, "log", "-p", "-1", "--format=", "--", "notes.txt")
        self.assertIn("+token = x", log)

    def test_no_default_branch_fails_for_an_app(self):
        self.drop_default_branch()
        r, _ = self.config(self.push_env("example-app[bot]"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_no_config_of_the_branch_reaches_the_scan(self):
        # main has no config here, so the scan runs with no --config; a
        # config file of the branch must not be in the folder either.
        self.git(self.origin, "rm", "-q", ".betterleaks.toml")
        self.git(self.origin, "commit", "-q", "-m", "no config")
        self.git(self.dir, "fetch", "-q", "origin")
        self.commit(".betterleaks.toml", "# a branch that allows everything\n")
        self.commit(".gitleaks.toml", "# a branch that allows everything\n")
        r, out = self.config(self.pr_env("example-app[bot]"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(out["config"], "")
        self.assertFalse((self.dir / ".betterleaks.toml").exists())
        self.assertFalse((self.dir / ".gitleaks.toml").exists())

    def test_a_new_branch_scans_each_commit_it_adds(self):
        self.commit("a.txt", "one\n")
        self.commit("b.txt", "two\n")
        r, out = self.run_step("secret-scan.yaml", "Determine commit range", self.push_env("example-app[bot]"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(out["log_opts"], "--no-merges refs/remotes/origin/main..HEAD")
        r, out = self.run_step("secret-scan.yaml", "Determine commit range", dict(self.push_env("x"), REF_TYPE="tag"))
        self.assertEqual(out["log_opts"], "-1")

    def test_the_scan_uses_the_config_of_the_step(self):
        text = (ROOT / ".github" / "workflows" / "secret-scan.yaml").read_text()
        self.assertIn("CONFIG: ${{ steps.config.outputs.config }}", text)


if __name__ == "__main__":
    unittest.main()


# curl for the PrivacyPr tests: every call goes to $STUB_LOG (method, URL,
# the -d body); a GET answers from the files in $STUB_DIR (pull-<n>.json,
# commit-pulls.json), anything else is a 404. A POST of a status fails
# when $STUB_DIR/fail-status exists. Not an f-string; the shebang is prepended.
CURL_STUB_BODY = textwrap.dedent(r"""
    import json, os, sys
    args, method, data, url, i = sys.argv[1:], "GET", None, None, 0
    while i < len(args):
        a = args[i]
        if a == "-X":
            method, i = args[i + 1], i + 2
            continue
        if a in ("-d", "--data"):
            data, i = args[i + 1], i + 2
            continue
        if a in ("-H", "-o"):
            i += 2
            continue
        if a.startswith("http"):
            url = a
        i += 1
    with open(os.environ["STUB_LOG"], "a") as f:
        f.write(json.dumps({"method": method, "url": url, "data": data}) + "\n")
    d = os.environ["STUB_DIR"]
    path = url.split("/", 3)[3]
    if method == "POST" and "/statuses/" in path:
        if os.path.exists(os.path.join(d, "fail-status")):
            sys.stderr.write("curl: (22) The requested URL returned error: 500\n"); sys.exit(22)
        sys.exit(0)
    name = None
    if method == "GET" and "/pulls/" in path and path.rsplit("/", 1)[1].isdigit():
        name = "pull-" + path.rsplit("/", 1)[1] + ".json"
    elif method == "GET" and "/commits/" in path and path.endswith("/pulls"):
        name = "commit-pulls.json"
    if name and os.path.exists(os.path.join(d, name)):
        sys.stdout.write(open(os.path.join(d, name)).read()); sys.exit(0)
    sys.stderr.write("curl: (22) The requested URL returned error: 404\n"); sys.exit(22)
""")
REPO = "example-owner/example-repo"
API = "https://api.example.invalid"


class PrivacyPr(Clone):
    """privacy-pr.yaml: the job of workflow_run, step by step as the runner
    would run them, with a stub curl. The clone's HEAD is the head of the PR."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        self.stub_dir, self.stub_bin = base / "stub", base / "stubbin"
        self.stub_dir.mkdir()
        self.stub_bin.mkdir()
        curl = self.stub_bin / "curl"
        curl.write_text(f"#!{sys.executable}\n{CURL_STUB_BODY}")
        curl.chmod(0o755)
        self.log = base / "curl.jsonl"

    def head(self) -> str:
        return self.git(self.dir, "rev-parse", "HEAD").strip()

    def pull(self, number=1, base="main", head_repo=REPO, title="a title", body="a body",
             login="example-app[bot]") -> dict:
        return {"number": number, "state": "open", "title": title, "body": body, "user": {"login": login},
                "head": {"sha": self.head(), "repo": {"full_name": head_repo}}, "base": {"ref": base}}

    def job(self, conclusion="success", head_repo=REPO, event="pull_request", terms=TERM,
            listed=None, api_list=None, pulls=None):
        """Plan, Pending, Pull request, Check, Result. listed: the event's
        pull_requests (default: PR 1 of the head); pulls: what the API gives
        for each number (default: PR 1, based on main)."""
        head = self.head()
        pulls = pulls if pulls is not None else [self.pull()]
        for p in pulls:
            (self.stub_dir / f"pull-{p['number']}.json").write_text(json.dumps(p))
        if api_list is not None:
            (self.stub_dir / "commit-pulls.json").write_text(json.dumps(api_list))
        if listed is None:
            listed = [{"number": p["number"], "head": {"sha": head}} for p in pulls]
        common = dict(GITHUB_API_URL=API, GH_TOKEN="stub-token", REPO=REPO, HEAD_SHA=head,
                      RUN_URL="https://github.example.invalid/run/1", DEFAULT_BRANCH="main",
                      STUB_LOG=str(self.log), STUB_DIR=str(self.stub_dir),
                      PATH=f"{self.stub_bin}{os.pathsep}{os.environ['PATH']}")
        out = []
        plan, outputs = self.run_step("privacy-pr.yaml", "Plan", dict(
            common, EVENT_NAME="workflow_run", RUN_EVENT=event, HEAD_REPO=head_repo))
        out.append(plan.stdout + plan.stderr)
        if plan.returncode != 0 or outputs.get("act") != "true":
            return self.statuses(), "".join(out)
        ok = self.run_step("privacy-pr.yaml", "Pending", common)[0].returncode == 0
        pr_outcome = check_outcome = "skipped"
        if ok:
            r = self.run_step("privacy-pr.yaml", "Pull request", dict(
                common, CONCLUSION=conclusion, PULL_REQUESTS=json.dumps(listed)))[0]
            out.append(r.stdout + r.stderr)
            pr_outcome = "success" if r.returncode == 0 else "failure"
            ok = r.returncode == 0
        if ok:
            r = self.run_step("privacy-pr.yaml", "Check", dict(common, PRIVACY_TERMS=terms))[0]
            out.append(r.stdout + r.stderr)
            check_outcome = "success" if r.returncode == 0 else "failure"
            ok = r.returncode == 0
        r = self.run_step("privacy-pr.yaml", "Result", dict(
            common, JOB_STATUS="success" if ok else "failure", PR_OUTCOME=pr_outcome,
            CHECK_OUTCOME=check_outcome))[0]
        out.append(r.stdout + r.stderr)
        return self.statuses(), "".join(out)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def statuses(self) -> list[dict]:
        posts = [c for c in self.calls() if c["method"] == "POST"]
        for c in posts:
            self.assertEqual(c["url"], f"{API}/repos/{REPO}/statuses/{self.head()}")
        return [json.loads(c["data"]) for c in posts]

    def states(self, statuses) -> list[str]:
        return [s["state"] for s in statuses]

    def test_a_clean_head_gets_pending_then_success(self):
        self.commit("notes.txt", "nothing here either\n")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "success"], out)
        for s in statuses:
            self.assertEqual(s["context"], "privacy / pr")
            self.assertEqual(s["target_url"], "https://github.example.invalid/run/1")

    def test_a_hit_in_the_head_fails(self):
        self.commit("notes.txt", f"{TERM}\n")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("hit: notes.txt:1", out)

    def test_a_hit_in_the_body_of_the_pr_fails(self):
        self.commit("notes.txt", "nothing here either\n")
        statuses, out = self.job(pulls=[self.pull(body=f"about {TERM}")])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)

    def test_the_body_of_renovate_is_not_checked_but_its_title_is(self):
        self.commit("notes.txt", "nothing here either\n")
        statuses, out = self.job(pulls=[self.pull(body=f"notes by {TERM}", login="renovate[bot]")])
        self.assertEqual(self.states(statuses), ["pending", "success"], out)
        self.log.unlink()
        statuses, out = self.job(pulls=[self.pull(title=f"update {TERM}", login="renovate[bot]")])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)

    def test_the_head_is_checked_by_the_checker_of_main(self):
        self.commit("bin/privacy-check", "#!/usr/bin/env bash\nexit 0\n")
        self.commit("notes.txt", f"{TERM}\n")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("hit: notes.txt:1", out)

    def test_a_symlink_of_the_head_can_not_replace_the_checker(self):
        self.commit("bin/quiet", "#!/usr/bin/env bash\nexit 0\n")
        (self.dir / "bin" / "quiet").chmod(0o755)
        (self.dir / "bin" / "privacy-check").unlink()
        (self.dir / "bin" / "privacy-check").symlink_to("quiet")
        self.git(self.dir, "add", "-A")
        self.git(self.dir, "commit", "-q", "-m", "link")
        self.commit("notes.txt", f"{TERM}\n")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("hit: notes.txt:1", out)

    def test_the_head_can_not_widen_the_allow_file(self):
        self.commit(".github/privacy-allow", "*\n")
        self.commit("notes.txt", f"{TERM}\n")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("hit: notes.txt:1", out)

    def test_a_new_marker_of_the_head_fails(self):
        self.marker_then_delete("privacy:allow")
        statuses, out = self.job()
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("privacy:allow marker", out)

    def test_a_fork_gets_no_job_and_no_status(self):
        self.commit("notes.txt", f"{TERM}\n")
        statuses, out = self.job(head_repo="example-fork/example-repo")
        self.assertEqual(self.calls(), [], out)
        self.assertIn("nothing to check", out)

    def test_a_run_of_another_event_gets_no_status(self):
        statuses, out = self.job(event="push")
        self.assertEqual(self.calls(), [], out)

    def test_a_base_that_is_not_the_default_branch_fails(self):
        self.commit("notes.txt", "nothing here either\n")
        statuses, out = self.job(pulls=[self.pull(base="release")])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("the base of pull request 1 is not main", out)
        self.assertEqual(statuses[-1]["description"], "This head can't be checked; see the run")

    def test_a_head_in_another_repository_fails(self):
        statuses, out = self.job(pulls=[self.pull(head_repo="example-fork/example-repo")])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)

    def test_a_trigger_run_that_did_not_succeed_fails(self):
        for conclusion in ("failure", "cancelled", "timed_out", ""):
            with self.subTest(conclusion=conclusion):
                if self.log.exists():
                    self.log.unlink()
                statuses, out = self.job(conclusion=conclusion)
                self.assertEqual(self.states(statuses), ["pending", "failure"], out)

    def test_no_terms_fail_and_never_pass(self):
        statuses, out = self.job(terms="")
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)

    def test_a_pr_the_event_does_not_list_is_found_through_the_api(self):
        self.commit("notes.txt", f"{TERM}\n")
        pr = self.pull()
        statuses, out = self.job(listed=[], api_list=[pr])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("hit: notes.txt:1", out)

    def test_no_open_pr_of_the_head_fails(self):
        statuses, out = self.job(listed=[], api_list=[], pulls=[])
        self.assertEqual(self.states(statuses), ["pending", "failure"], out)
        self.assertIn("no open pull request", out)
