"""Tests for actions/environment-check/environments.py, with a fake GET.

    python3 -m unittest discover -s tests/environment-check -v
"""
from __future__ import annotations

import contextlib
import copy
import importlib.machinery
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("environments", str(ROOT / "actions/environment-check/environments.py"))
spec = importlib.util.spec_from_loader("environments", loader)
env = importlib.util.module_from_spec(spec)
sys.modules["environments"] = env
loader.exec_module(env)

OWNER = "example-owner"


def protected(admin=True):
    doc = {"name": "x", "can_admins_bypass": not admin,
           "protection_rules": [{"type": "wait_timer", "wait_timer": 0},
                                {"type": "required_reviewers", "reviewers": [
                                    {"type": "User", "reviewer": {"login": "Example-Owner"}},
                                    {"type": "Team", "reviewer": {"slug": "example-team"}}]}],
           "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
    return doc


POLICIES = {"branch_policies": [{"name": "main", "type": "branch"}]}


def fake(envs, policies=None, status=None):
    calls = []

    def get(url):
        calls.append(url)
        if status:
            return status, b""
        name = url.split("/environments/")[1].split("/")[0]
        if "/deployment-branch-policies" in url:
            p = (policies or {}).get(name, POLICIES)
            return (200, json.dumps(p).encode()) if p is not None else (404, b"")
        if name not in envs:
            return 404, b""
        return 200, json.dumps(envs[name]).encode()
    get.calls = calls
    return get


def run(get, plain="external-contributions", admin=""):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = env.main(["--repo", "example/repo", "--reviewer", OWNER, "--environments", plain,
                         "--admin-environments", admin], get=get)
    return code, out.getvalue()


class Plain(unittest.TestCase):
    def test_pass(self):
        code, out = run(fake({"external-contributions": protected(admin=False)}))
        self.assertEqual(code, 0, out)
        self.assertIn("- external-contributions: pass", out)

    def test_missing_environment_fails(self):
        code, out = run(fake({}))
        self.assertEqual(code, 1)
        self.assertIn("does not exist", out)

    def test_no_owner_reviewer_fails(self):
        doc = protected()
        doc["protection_rules"][1]["reviewers"] = [{"type": "User", "reviewer": {"login": "example-other"}}]
        self.assertEqual(run(fake({"external-contributions": doc}))[0], 1)
        doc["protection_rules"] = []
        self.assertEqual(run(fake({"external-contributions": doc}))[0], 1)

    def test_a_team_of_the_same_name_is_not_the_owner(self):
        doc = protected()
        doc["protection_rules"][1]["reviewers"] = [{"type": "Team", "reviewer": {"login": OWNER}}]
        self.assertEqual(run(fake({"external-contributions": doc}))[0], 1)

    def test_failed_reads_fail_closed(self):
        for status in (401, 403, 500):
            code, _ = run(fake({}, status=status))
            self.assertEqual(code, 2, status)

    def test_bad_arguments(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(env.main(["--repo", "example/repo", "--reviewer", OWNER], get=fake({})), 2)
            self.assertEqual(env.main(["--repo", "x", "--reviewer", OWNER, "--environments", "a"], get=fake({})), 2)


class Admin(unittest.TestCase):
    def envs(self, doc=None):
        return {"external-contributions": protected(admin=False), "state-admin": doc or protected()}

    def test_pass(self):
        code, out = run(fake(self.envs()), admin="state-admin")
        self.assertEqual(code, 0, out)
        self.assertIn("- state-admin: pass", out)

    def test_admin_bypass_fails(self):
        doc = protected()
        doc["can_admins_bypass"] = True
        code, out = run(fake(self.envs(doc)), admin="state-admin")
        self.assertEqual(code, 1)
        self.assertIn("admins can bypass it", out)
        del doc["can_admins_bypass"]
        self.assertEqual(run(fake(self.envs(doc)), admin="state-admin")[0], 1)

    def test_branch_policy(self):
        for policy in (None, {"protected_branches": True, "custom_branch_policies": False},
                       {"protected_branches": False, "custom_branch_policies": False}):
            doc = protected()
            doc["deployment_branch_policy"] = policy
            self.assertEqual(run(fake(self.envs(doc)), admin="state-admin")[0], 1, policy)

    def test_branch_list(self):
        for policies in ({"branch_policies": [{"name": "main", "type": "branch"}, {"name": "dev", "type": "branch"}]},
                         {"branch_policies": [{"name": "main", "type": "tag"}]},
                         {"branch_policies": [{"name": "*", "type": "branch"}]},
                         {"branch_policies": []}, None):
            code, _ = run(fake(self.envs(), policies={"state-admin": policies}), admin="state-admin")
            self.assertEqual(code, 1, policies)

    def test_plain_environment_needs_no_branch_policy(self):
        doc = protected(admin=False)
        doc["deployment_branch_policy"] = None
        get = fake({"external-contributions": doc})
        self.assertEqual(run(get)[0], 0)
        self.assertFalse(any("deployment-branch-policies" in u for u in get.calls))


if __name__ == "__main__":
    unittest.main()
