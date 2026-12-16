#!/usr/bin/env python3
"""Check the protection of GitHub environments through the API; fail closed.

    environments.py --repo OWNER/REPO --reviewer LOGIN \
        --environments "external-contributions" --admin-environments "state-admin"

Each environment must exist and have LOGIN as a required reviewer. Each
admin environment must also have no admin bypass and take deployments only
from the branch main (a custom branch policy with the one branch main).
A missing environment, a failed read or a response of another shape is a
stop too: GitHub makes an unprotected environment when a job names one that
does not exist, so a job must never name it before this check passed.

Prints each environment and pass, or the first reason it fails. Never prints
a response body. The token comes from GITHUB_TOKEN (Actions: read).
Exit 0: each passes. Exit 1: one fails. Exit 2: a read failed.

Tests: python3 -m unittest discover -s tests/environment-check -v
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"


class ReadError(Exception):
    pass


def http_get(url: str, token: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ReadError(f"no response ({type(e).__name__})") from None


def read(get, path: str) -> dict | None:
    """The JSON of path, None on 404; a ReadError on each other failure."""
    status, body = get(API + path)
    print(f"GitHub GET {path} -> {status}")
    if status == 404:
        return None
    if status != 200:
        raise ReadError(f"GET {path}: status {status}")
    try:
        doc = json.loads(body)
    except ValueError:
        raise ReadError(f"GET {path}: not JSON") from None
    if not isinstance(doc, dict):
        raise ReadError(f"GET {path}: not an object")
    return doc


def reviewers(env: dict) -> set[str]:
    out = set()
    for rule in env.get("protection_rules") or []:
        if not isinstance(rule, dict) or rule.get("type") != "required_reviewers":
            continue
        for r in rule.get("reviewers") or []:
            who = (r or {}).get("reviewer") or {}
            if (r or {}).get("type") == "User" and isinstance(who.get("login"), str):
                out.add(who["login"].lower())
    return out


def check(get, repo: str, name: str, reviewer: str, admin: bool) -> str | None:
    """None if the environment passes, else the reason it fails."""
    base = f"/repos/{repo}/environments/{urllib.parse.quote(name, safe='')}"
    env = read(get, base)
    if env is None:
        return "does not exist"
    if reviewer.lower() not in reviewers(env):
        return "the owner is not a required reviewer"
    if not admin:
        return None
    if env.get("can_admins_bypass") is not False:
        return "admins can bypass it"
    policy = env.get("deployment_branch_policy")
    if not isinstance(policy, dict) or policy.get("protected_branches") is not False \
            or policy.get("custom_branch_policies") is not True:
        return "it does not take deployments from a custom branch list"
    doc = read(get, f"{base}/deployment-branch-policies?per_page=100")
    if doc is None:
        return "its branch policies can't be read"
    branches = [(p or {}).get("name") for p in doc.get("branch_policies") or []]
    kinds = {(p or {}).get("type", "branch") for p in doc.get("branch_policies") or []}
    if branches != ["main"] or kinds != {"branch"}:
        return "it takes deployments from more than the branch main"
    return None


def names(text: str) -> list[str]:
    return [n.strip() for n in re.split(r"[,\n]", text or "") if n.strip()]


def main(argv: list[str] | None = None, get=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--reviewer", required=True)
    ap.add_argument("--environments", default="")
    ap.add_argument("--admin-environments", default="")
    ap.add_argument("--summary")
    args = ap.parse_args(argv)
    plain, admin = names(args.environments), names(args.admin_environments)
    if not (plain or admin) or not args.reviewer.strip() or not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
        print("::error::environment check: no environment, no reviewer or a bad repository")
        return 2
    if get is None:
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            print("::error::environment check: no GITHUB_TOKEN")
            return 2
        get = lambda url: http_get(url, token)  # noqa: E731
    failed, lines = 0, []
    try:
        for name, strict in [(n, False) for n in plain] + [(n, True) for n in admin]:
            reason = check(get, args.repo, name, args.reviewer.strip(), strict)
            failed += reason is not None
            lines.append(f"- {name}: {'pass' if reason is None else 'fail, ' + reason}")
    except ReadError as e:
        print(f"::error::environment check: {e}")
        lines.append(f"- read failed: {e}")
        failed = -1
    text = "\n".join(lines)
    print(text)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as f:
            verdict = "pass" if failed == 0 else "fail"
            f.write(f"**Environment check: {verdict}.**\n\n{text}\n")
    if failed < 0:
        return 2
    if failed:
        print("::error::environment check: an environment is not protected as this job needs")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
