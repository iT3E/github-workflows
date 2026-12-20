"""Tests for actions/terraform/move.py, against a fake transport: no network,
example values only.

    python3 -m unittest discover -s tests/terraform-move -v
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("move", str(ROOT / "actions/terraform/move.py"))
spec = importlib.util.spec_from_loader("move", loader)
move = importlib.util.module_from_spec(spec)
sys.modules["move"] = move
loader.exec_module(move)

TOKEN = "example-hcp-token-value"
GH_TOKEN = "example-github-token-value"
STATE = b'{"version": 4, "serial": 9, "outputs": {"x": {"value": "example-state-value"}}}'
SECRET_BODY = "example-body-value"
SHA = "a" * 40


def ws(locked=True, auto=False, wid="ws-example1", version=None):
    attrs = {"locked": locked, "auto-apply": auto}
    if version is not None:
        attrs["terraform-version"] = version
    return {"data": {"id": wid, "attributes": attrs}}


def sv(vid, serial, created, run=None, creator="user-example1", ctype="users", wid="ws-example1"):
    rel = {"workspace": {"data": {"id": wid, "type": "workspaces"}}}
    rel["run"] = {"data": {"id": run, "type": "runs"} if run else None}
    rel["created-by"] = {"data": {"id": creator, "type": ctype} if creator else None}
    return {"id": vid, "attributes": {"serial": serial, "created-at": created,
                                      "hosted-state-download-url": f"https://archivist.terraform.io/v1/object/{vid}?sig=x"},
            "relationships": rel}


class Fake:
    """Routes (method, regex of the URL) to responses, in order."""

    def __init__(self, routes):
        self.routes = [(m, re.compile(r), list(rs) if isinstance(rs, list) else [rs]) for m, r, rs in routes]
        self.calls = []

    def __call__(self, method, url, headers, data):
        self.calls.append((method, url, dict(headers), data))
        for m, r, rs in self.routes:
            if m == method and r.search(url):
                resp = rs.pop(0) if len(rs) > 1 else rs[0]
                if isinstance(resp, move.Response):
                    return resp
                status, body = resp
                return move.Response(status, body if isinstance(body, bytes) else json.dumps(body).encode(),
                                     {"Location": body} if status in (301, 302, 307) else {})
        raise AssertionError(f"no route for {method} {url}")


def clients(routes, gh_routes=()):
    logs = []
    hcp = move.Client("HCP", move.HCP_API, TOKEN, move.HCP_TOKEN_HOSTS, {}, transport=Fake(routes),
                      log=logs.append, sleep=lambda s: None)
    gh = move.Client("GitHub", move.GITHUB_API, GH_TOKEN, move.GITHUB_TOKEN_HOSTS, {}, transport=Fake(gh_routes),
                     log=logs.append, sleep=lambda s: None)
    return hcp, gh, logs


def run_main(argv, hcp, gh=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = move.main(argv, hcp=hcp, gh=gh)
    return code, out.getvalue() + err.getvalue()


VERSIONS = {"data": [
    sv("sv-new2", 12, "2026-12-10T10:00:30Z"),
    sv("sv-old1", 10, "2026-11-20T10:00:00Z"),
    sv("sv-new1", 11, "2026-12-01T09:00:30Z"),
    sv("sv-old0", 9, "2026-10-01T10:00:00Z"),
], "meta": {"pagination": {"next-page": None}}}


def job(jid, start, end, concl="success", name="terraform / Apply Healthchecks", run=7):
    return {"id": jid, "run_id": run, "name": name, "conclusion": concl, "started_at": start, "completed_at": end}


GH_JOBS = [
    ("GET", r"/actions/workflows/deploy\.yaml/runs", (200, {"workflow_runs": [{"id": 7, "head_branch": "main"}]})),
    ("GET", r"/actions/runs/7/jobs", (200, {"jobs": [
        job(1, "2026-12-01T08:59:00Z", "2026-12-01T09:01:00Z"),
        job(2, "2026-12-10T09:59:00Z", "2026-12-10T10:01:00Z"),
        job(3, "2026-12-10T09:59:00Z", "2026-12-10T10:01:00Z", name="terraform / Apply Other"),
    ]})),
]


class Baseline(unittest.TestCase):
    def test_pick(self):
        hcp, _, _ = clients([("GET", r"/state-versions\?", (200, VERSIONS))])
        vs = move.list_versions(hcp, "example-org", "example-ws")
        self.assertEqual([v.id for v in vs], ["sv-old0", "sv-old1", "sv-new1", "sv-new2"])
        b, latest, after = move.pick(vs, move.when("2026-11-26T00:00:00Z"))
        self.assertEqual((b.id, latest.id, [v.id for v in after]), ("sv-old1", "sv-new2", ["sv-new1", "sv-new2"]))

    def test_pagination(self):
        p1 = {"data": [sv("sv-a", 1, "2026-10-01T00:00:00Z")], "meta": {"pagination": {"next-page": 2}}}
        p2 = {"data": [sv("sv-b", 2, "2026-12-01T00:00:00Z")], "meta": {"pagination": {"next-page": None}}}
        hcp, _, _ = clients([("GET", r"page%5Bnumber%5D=1", (200, p1)), ("GET", r"page%5Bnumber%5D=2", (200, p2))])
        self.assertEqual([v.id for v in move.list_versions(hcp, "o", "w")], ["sv-a", "sv-b"])

    def test_no_baseline_is_a_stop(self):
        vs = [move.Version("sv-a", 1, move.when("2026-12-01T00:00:00Z"), None, None, None)]
        with self.assertRaises(move.CheckFailed):
            move.pick(vs, move.when("2026-11-26T00:00:00Z"))
        with self.assertRaises(move.CheckFailed):
            move.pick([], move.when("2026-11-26T00:00:00Z"))

    def test_baseline_is_latest(self):
        vs = [move.Version("sv-a", 1, move.when("2026-10-01T00:00:00Z"), None, None, None)]
        b, latest, after = move.pick(vs, move.when("2026-11-26T00:00:00Z"))
        self.assertEqual((b.id, latest.id, after), ("sv-a", "sv-a", []))


class Evidence(unittest.TestCase):
    def versions(self, **kw):
        return [move.Version("sv-new1", 11, move.when("2026-12-01T09:00:30Z"), kw.get("run"), "user-x", "users"),
                move.Version("sv-new2", 12, move.when("2026-12-10T10:00:30Z"), kw.get("run"), "user-x", "users")]

    def test_local_ci_matches_green_jobs(self):
        hcp, gh, _ = clients([], GH_JOBS)
        rows = move.evidence(hcp, gh, "local-ci", self.versions(), "o/r", "deploy.yaml", "terraform / Apply Healthchecks")
        self.assertEqual([r.ok for r in rows], [True, True])
        self.assertIn("apply job 1 of run 7", rows[0].evidence)

    def test_local_ci_without_a_job_fails(self):
        routes = [GH_JOBS[0], ("GET", r"/actions/runs/7/jobs", (200, {"jobs": [
            job(1, "2026-12-01T08:59:00Z", "2026-12-01T09:01:00Z", concl="failure")]}))]
        hcp, gh, _ = clients([], routes)
        rows = move.evidence(hcp, gh, "local-ci", self.versions(), "o/r", "deploy.yaml", "terraform / Apply Healthchecks")
        self.assertEqual([r.ok for r in rows], [False, False])

    def test_local_ci_with_an_hcp_run_fails(self):
        hcp, gh, _ = clients([], GH_JOBS)
        rows = move.evidence(hcp, gh, "local-ci", self.versions(run="run-x1"), "o/r", "deploy.yaml", "j")
        self.assertFalse(any(r.ok for r in rows))

    def test_remote_ci(self):
        comments = (200, {"data": [{"attributes": {"body": f"Apply Run from GitHub Actions CI {SHA}"}}]})
        gh_routes = [("GET", r"/compare/", (200, {"status": "ahead"}))] + GH_JOBS
        hcp, gh, _ = clients([("GET", r"/runs/run-x1/comments", comments)], gh_routes)
        rows = move.evidence(hcp, gh, "remote-ci", self.versions(run="run-x1"), "o/r", "deploy.yaml",
                             "terraform / Apply Healthchecks")
        self.assertTrue(all(r.ok for r in rows), [r.evidence for r in rows])
        self.assertIn("commit aaaaaaaaaaaa on main", rows[0].evidence)

    def test_remote_ci_commit_not_on_main(self):
        comments = (200, {"data": [{"attributes": {"body": f"Apply Run from GitHub Actions CI {SHA}"}}]})
        for compare in ((200, {"status": "diverged"}), (404, {})):
            hcp, gh, _ = clients([("GET", r"/comments", comments)], [("GET", r"/compare/", compare)] + GH_JOBS)
            rows = move.evidence(hcp, gh, "remote-ci", self.versions(run="run-x1"), "o/r", "deploy.yaml", "j")
            self.assertFalse(any(r.ok for r in rows))

    def test_remote_ci_without_a_commit(self):
        hcp, gh, _ = clients([("GET", r"/comments", (200, {"data": [{"attributes": {"body": "by hand"}}]}))])
        rows = move.evidence(hcp, gh, "remote-ci", self.versions(run="run-x1"), "o/r", "deploy.yaml", "j")
        self.assertFalse(any(r.ok for r in rows))

    def test_remote_hand(self):
        user = (200, {"data": {"id": "run-x1", "relationships": {"created-by": {"data": {"type": "users", "id": "u"}}}}})
        team = (200, {"data": {"id": "run-x1", "relationships": {"created-by": {"data": {"type": "teams", "id": "t"}}}}})
        hcp, _, _ = clients([("GET", r"/runs/run-x1\?include", [user, team])])
        rows = move.evidence(hcp, None, "remote-hand", self.versions(run="run-x1"), "o/r", "", "")
        self.assertEqual([r.ok for r in rows], [True, False])
        hcp, _, _ = clients([])
        self.assertFalse(any(r.ok for r in move.evidence(hcp, None, "remote-hand", self.versions(), "o/r", "", "")))

    def test_table_names_no_creator_id(self):
        vs = self.versions()
        rows = [move.Row(vs[0], "ok", True), move.Row(vs[1], "no green apply job", False)]
        text = move.evidence_table(vs[0], vs[1], rows, vs)
        self.assertNotIn("user-x", text)
        self.assertIn("| A (users) |", text)
        self.assertIn("1 with no evidence", text)
        self.assertIn("**none:** no green apply job", text)


class Download(unittest.TestCase):
    def test_download_and_hash(self):
        hcp, _, logs = clients([
            ("GET", r"/state-versions/sv-1$", (200, {"data": sv("sv-1", 1, "2026-12-01T00:00:00Z")})),
            ("GET", r"archivist\.terraform\.io/v1/object/sv-1", (200, STATE)),
        ])
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "s.tfstate"
            sha = move.download(hcp, "sv-1", out, "ws-example1")
            self.assertEqual(sha, hashlib.sha256(STATE).hexdigest())
            self.assertEqual(out.read_bytes(), STATE)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        self.assertTrue(any("archivist.terraform.io/..." in line for line in logs))
        self.assertFalse(any("sig=" in line for line in logs))

    def test_version_of_another_workspace_is_a_stop(self):
        hcp, _, _ = clients([("GET", r"/state-versions/sv-1$", (200, {"data": sv("sv-1", 1, "2026-12-01T00:00:00Z", wid="ws-other")}))])
        with tempfile.TemporaryDirectory() as d, self.assertRaises(move.CheckFailed):
            move.download(hcp, "sv-1", Path(d) / "s", "ws-example1")

    def test_token_never_leaves_hcp(self):
        doc = sv("sv-1", 1, "2026-12-01T00:00:00Z")
        doc["attributes"]["hosted-state-download-url"] = "https://example.invalid/state"
        fake = Fake([("GET", r"/state-versions/sv-1$", (200, {"data": doc}))])
        hcp = move.Client("HCP", move.HCP_API, TOKEN, move.HCP_TOKEN_HOSTS, {}, transport=fake, log=lambda s: None)
        with tempfile.TemporaryDirectory() as d, self.assertRaises(move.MoveError):
            move.download(hcp, "sv-1", Path(d) / "s")
        self.assertTrue(all("example.invalid" not in url for _, url, _, _ in fake.calls))

    def test_redirect_to_another_host_is_refused(self):
        fake = Fake([
            ("GET", r"/state-versions/sv-1$", (200, {"data": sv("sv-1", 1, "2026-12-01T00:00:00Z")})),
            ("GET", r"archivist", (307, "https://example.invalid/x")),
        ])
        hcp = move.Client("HCP", move.HCP_API, TOKEN, move.HCP_TOKEN_HOSTS, {}, transport=fake, log=lambda s: None)
        with tempfile.TemporaryDirectory() as d, self.assertRaises(move.MoveError):
            move.download(hcp, "sv-1", Path(d) / "s")

    def test_cli_sha_mismatch_deletes_the_file(self):
        hcp, _, _ = clients([
            ("GET", r"/organizations/o/workspaces/w$", (200, ws())),
            ("GET", r"/state-versions/sv-1$", (200, {"data": sv("sv-1", 1, "2026-12-01T00:00:00Z")})),
            ("GET", r"archivist", (200, STATE)),
        ])
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "s.tfstate"
            code, text = run_main(["download", "--org", "o", "--workspace", "w", "--version", "sv-1", "--out", str(out),
                                   "--expect-sha256", "0" * 64], hcp)
            self.assertEqual(code, 1)
            self.assertFalse(out.exists())
            gout = Path(d) / "gho"
            code, text = run_main(["download", "--org", "o", "--workspace", "w", "--version", "sv-1", "--out", str(out),
                                   "--expect-sha256", hashlib.sha256(STATE).hexdigest(), "--github-output", str(gout)], hcp)
            self.assertEqual(code, 0, text)
            self.assertIn(f"sha256={hashlib.sha256(STATE).hexdigest()}", gout.read_text())


class Workspaces(unittest.TestCase):
    def test_lock_each(self):
        hcp, _, _ = clients([
            ("GET", r"/workspaces/a$", (200, ws(locked=False, wid="ws-a"))),
            ("GET", r"/workspaces/b$", (200, ws(locked=True, wid="ws-b"))),
            ("POST", r"/workspaces/ws-a/actions/lock", (200, {})),
        ])
        move.lock(hcp, "o", ["a", "b"], "r")
        posts = [u for m, u, _, _ in hcp.transport.calls if m == "POST"]
        self.assertEqual(len(posts), 1)

    def test_lock_conflict_rechecks(self):
        hcp, _, _ = clients([
            ("GET", r"/workspaces/a$", [(200, ws(locked=False)), (200, ws(locked=False))]),
            ("POST", r"/actions/lock", (409, {})),
        ])
        with self.assertRaises(move.MoveError):
            move.lock(hcp, "o", ["a"], "r")

    def test_auto_apply_and_lock_checks(self):
        hcp, _, _ = clients([("GET", r"/workspaces/a$", (200, ws(auto=True))), ("GET", r"/workspaces/b$", (200, ws(locked=False)))])
        with self.assertRaises(move.CheckFailed):
            move.check_auto_apply(hcp, "o", ["a"])
        with self.assertRaises(move.CheckFailed):
            move.check_locked(hcp, "o", "b")
        code, _ = run_main(["check-locked", "--org", "o", "--workspace", "b"], hcp)
        self.assertEqual(code, 1)

    def test_min_terraform_version(self):
        for version, ok in (("1.5.0", True), ("1.11.4", True), ("1.4.7", False), ("~> 1.5", False),
                            ("latest", False), ("", False)):
            with self.subTest(version=version):
                hcp, _, _ = clients([("GET", r"/workspaces/a$", (200, ws(version=version))),
                                     ("GET", r"/workspaces/b$", (200, ws()))])
                if ok:
                    move.check_auto_apply(hcp, "o", ["a", "b"], "1.5.0", "a")
                else:
                    with self.assertRaises(move.CheckFailed):
                        move.check_auto_apply(hcp, "o", ["a", "b"], "1.5.0", "a")

    def test_min_terraform_version_cli(self):
        hcp, _, _ = clients([("GET", r"/workspaces/a$", (200, ws(version="1.4.0")))])
        code, text = run_main(["check-auto-apply", "--org", "o", "--workspaces", "a",
                               "--min-terraform-version", "1.5.0", "--version-workspace", "a"], hcp)
        self.assertEqual(code, 1)
        self.assertIn("older than 1.5.0", text)
        hcp, _, _ = clients([("GET", r"/workspaces/a$", (200, ws(version="1.6.0")))])
        code, _ = run_main(["check-auto-apply", "--org", "o", "--workspaces", "a",
                            "--min-terraform-version", "1.5.0", "--version-workspace", "b"], hcp)
        self.assertEqual(code, 2)

    def test_delete(self):
        hcp, _, _ = clients([("DELETE", r"/workspaces/", (204, b""))])
        move.delete_workspaces(hcp, "o", ["a", "b"])
        self.assertEqual(len(hcp.transport.calls), 2)

    def test_a_failed_call_is_exit_2(self):
        hcp, _, _ = clients([("GET", r"/workspaces/", (500, {"errors": [SECRET_BODY]}))])
        code, text = run_main(["check-auto-apply", "--org", "o", "--workspaces", "a"], hcp)
        self.assertEqual(code, 2)
        self.assertNotIn(SECRET_BODY, text)


class Runs(unittest.TestCase):
    def routes(self, planned="planned", applied="applied", sv_run="run-r1"):
        return [
            ("GET", r"/organizations/o/workspaces/w$", (200, ws(locked=False))),
            ("POST", r"/configuration-versions$", (201, {"data": {"id": "cv-1", "attributes": {
                "upload-url": "https://archivist.terraform.io/v1/object/up?sig=x"}}})),
            ("PUT", r"archivist.terraform.io/v1/object/up", (200, b"")),
            ("GET", r"/configuration-versions/cv-1", [(200, {"data": {"attributes": {"status": "pending"}}}),
                                                       (200, {"data": {"attributes": {"status": "uploaded"}}})]),
            ("POST", r"/runs$", (201, {"data": {"id": "run-r1"}})),
            ("GET", r"/runs/run-r1$", [(200, {"data": {"attributes": {"status": "planning"}}}),
                                        (200, {"data": {"attributes": {"status": planned},
                                                        "relationships": {"plan": {"data": {"id": "plan-1"}}}}}),
                                        (200, {"data": {"attributes": {"status": applied}}})]),
            ("GET", r"/plans/plan-1/json-output", (307, "https://archivist.terraform.io/v1/object/plan?sig=y")),
            ("GET", r"archivist.terraform.io/v1/object/plan", (200, b'{"format_version": "1.2"}')),
            ("POST", r"/runs/run-r1/actions/apply", (202, {})),
            ("POST", r"/runs/run-r1/actions/discard", (202, {})),
            ("GET", r"/current-state-version", (200, {"data": {"id": "sv-9", "relationships": {"run": {"data": {"id": sv_run}}}}})),
        ]

    def test_start_uploads_and_writes_the_plan(self):
        hcp, _, logs = clients(self.routes())
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "tf"
            (root / "environments/x/.terraform").mkdir(parents=True)
            (root / "environments/x/main.tf").write_text("# example\n")
            (root / "environments/x/.terraform/junk").write_text("x")
            (root / "environments/x/terraform.tfstate").write_text("x")
            pj = Path(d) / "plan.json"
            run_id = move.run_start(hcp, "o", "w", root, pj, "m")
            self.assertEqual(run_id, "run-r1")
            self.assertEqual(pj.read_text(), '{"format_version": "1.2"}')
            put = [c for c in hcp.transport.calls if c[0] == "PUT"][0]
            self.assertNotIn("Authorization", put[2])
            names = tarfile.open(fileobj=io.BytesIO(put[3]), mode="r:gz").getnames()
            self.assertIn("environments/x/main.tf", names)
            self.assertFalse(any(".terraform" in n or n.endswith(".tfstate") for n in names))
            plan_get = [c for c in hcp.transport.calls if "object/plan" in c[1]][0]
            self.assertIn("Authorization", plan_get[2])

    def test_a_run_with_no_changes_is_discarded_by_the_cli(self):
        hcp, _, _ = clients(self.routes(planned="planned_and_finished"))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tf").mkdir()
            gout = Path(d) / "out"
            code, _ = run_main(["run-start", "--org", "o", "--workspace", "w", "--upload-dir", str(Path(d) / "tf"),
                                "--plan-json", str(Path(d) / "p.json"), "--github-output", str(gout)], hcp)
            self.assertEqual(code, 1)
            self.assertIn("run-id=run-r1", gout.read_text())

    def test_apply_checks_the_state_version(self):
        hcp, _, _ = clients(self.routes())
        hcp.transport.routes[5] = ("GET", re.compile(r"/runs/run-r1$"), [(200, {"data": {"attributes": {"status": "applied"}}})])
        move.run_apply(hcp, "o", "w", "run-r1")
        hcp, _, _ = clients(self.routes(sv_run="run-other"))
        hcp.transport.routes[5] = ("GET", re.compile(r"/runs/run-r1$"), [(200, {"data": {"attributes": {"status": "applied"}}})])
        with self.assertRaises(move.CheckFailed):
            move.run_apply(hcp, "o", "w", "run-r1")

    def test_discard(self):
        for status, action in (("planned", "discard"), ("planning", "cancel"), ("applied", None)):
            hcp, _, _ = clients([("GET", r"/runs/run-r1$", (200, {"data": {"attributes": {"status": status}}})),
                                 ("POST", r"/actions/", (202, {}))])
            move.run_discard(hcp, "run-r1")
            posts = [u for m, u, _, _ in hcp.transport.calls if m == "POST"]
            self.assertEqual([p.rsplit("/", 1)[1] for p in posts], [action] if action else [])


class VersionCheck(unittest.TestCase):
    def test_cli(self):
        routes = [
            ("GET", r"/organizations/o/workspaces/w$", (200, ws())),
            ("GET", r"/state-versions\?", (200, VERSIONS)),
            ("GET", r"/state-versions/sv-(old1|new2)$", (200, {"data": sv("sv-x", 1, "2026-12-01T00:00:00Z")})),
            ("GET", r"archivist", (200, STATE)),
        ]
        hcp, gh, logs = clients(routes, GH_JOBS)
        with tempfile.TemporaryDirectory() as d:
            gout, summ = Path(d) / "out", Path(d) / "sum"
            code, text = run_main(["version-check", "--org", "o", "--workspace", "w", "--baseline-before", "2026-11-26",
                                   "--evidence", "local-ci", "--repo", "o/r", "--job", "terraform / Apply Healthchecks",
                                   "--out-dir", d, "--github-output", str(gout), "--summary", str(summ)], hcp, gh)
            self.assertEqual(code, 0, text)
            got = gout.read_text()
            self.assertIn("baseline-id=sv-old1\nversion-id=sv-new2\n", got)
            self.assertIn("versions-after-baseline=2", got)
            self.assertTrue((Path(d) / "baseline.tfstate").exists() and (Path(d) / "latest.tfstate").exists())
            self.assertIn("2 version(s) after the baseline, 0 with no evidence", summ.read_text())
            for blob in (text, summ.read_text(), "\n".join(logs)):
                self.assertNotIn("example-state-value", blob)
                self.assertNotIn(TOKEN, blob)
                self.assertNotIn(GH_TOKEN, blob)

    def test_unlocked_workspace_is_a_stop_unless_step_0(self):
        routes = [("GET", r"/workspaces/w$", (200, ws(locked=False))), ("GET", r"/state-versions\?", (200, VERSIONS))]
        hcp, gh, _ = clients(routes, [])
        with tempfile.TemporaryDirectory() as d:
            args = ["version-check", "--org", "o", "--workspace", "w", "--baseline-before", "2026-11-26",
                    "--evidence", "remote-hand", "--repo", "o/r", "--out-dir", d]
            self.assertEqual(run_main(args, hcp, gh)[0], 1)

    def test_no_evidence_downloads_nothing(self):
        routes = [("GET", r"/workspaces/w$", (200, ws())), ("GET", r"/state-versions\?", (200, VERSIONS))]
        hcp, gh, _ = clients(routes, [GH_JOBS[0], ("GET", r"/jobs", (200, {"jobs": []}))])
        with tempfile.TemporaryDirectory() as d:
            summ = Path(d) / "sum"
            code, out = run_main(["version-check", "--org", "o", "--workspace", "w", "--baseline-before", "2026-11-26",
                                "--evidence", "local-ci", "--repo", "o/r", "--job", "j", "--out-dir", d,
                                "--summary", str(summ)], hcp, gh)
            self.assertEqual(code, 1)
            self.assertFalse((Path(d) / "latest.tfstate").exists())
            self.assertIn("with no evidence", out)
            self.assertIn("**none:** no green apply job on main at its time", out)
            self.assertIn("**State move: stop.**", summ.read_text())


class Tokens(unittest.TestCase):
    def test_headers(self):
        hcp, _, logs = clients([("GET", r"/workspaces/a$", (200, ws()))])
        move.workspace(hcp, "o", "a")
        self.assertEqual(hcp.transport.calls[0][2]["Authorization"], f"Bearer {TOKEN}")
        self.assertFalse(any(TOKEN in line for line in logs))

    def test_no_token_is_an_error(self):
        hcp = move.Client("HCP", move.HCP_API, "", move.HCP_TOKEN_HOSTS, {}, transport=Fake([]), log=lambda s: None)
        with self.assertRaises(move.MoveError):
            move.workspace(hcp, "o", "a")

    def test_token_from_the_environment_only(self):
        os.environ["HCP_TOKEN"] = TOKEN
        try:
            self.assertEqual(move.hcp_client().token, TOKEN)
        finally:
            del os.environ["HCP_TOKEN"]


FAKE_TERRAFORM = '''#!/usr/bin/env python3
import json, os, sys
key = os.environ["FAKE_KEY"]
if sys.argv[1:3] == ["state", "pull"]:
    if os.path.exists(key):
        sys.stdout.write(open(key).read())
    else:
        # As Terraform 1.17 does for a key with no object: the empty state.
        sys.stdout.write('{"version": 4, "terraform_version": "1.17.1", "serial": 0, "lineage": "", '
                         '"outputs": {}, "resources": [], "check_results": null}')
    sys.exit(0)
if sys.argv[1:3] == ["state", "push"]:
    if os.environ.get("FAKE_PUSH_FAIL"):
        sys.exit(1)
    force = "-force" in sys.argv
    doc = json.load(open(sys.argv[-1]))
    if os.environ.get("FAKE_TF_VERSION"):
        # As Terraform does on each write: the version of the CLI.
        doc["terraform_version"] = os.environ["FAKE_TF_VERSION"]
    if os.environ.get("FAKE_FIRST_CHANGE") and not force:
        doc["check_results"] = [{"x": "example-c"}]
    if os.environ.get("FAKE_REWRITE"):
        # As the v4 writer of Terraform 1.12 and later does: identity_schema_version
        # on each instance, and no empty omitempty field.
        for r in doc.get("resources", []):
            for i in r.get("instances", []) if isinstance(r, dict) else []:
                i.setdefault("identity_schema_version", 0)
                if i.get("dependencies") == []:
                    del i["dependencies"]
    if os.environ.get("FAKE_PUSH_CHANGE") and force:
        doc = json.loads(json.dumps(doc).replace("example-a", "example-b"))
    if os.path.exists(key):
        old = json.load(open(key))
        if not force and old.get("lineage") != doc.get("lineage"):
            sys.exit(1)
        doc["serial"] = doc.get("serial", 0) + 1 if force else max(doc.get("serial", 0), old.get("serial", 0)) + 1
    else:
        # As Terraform 1.17 does: the first state of an empty key gets a new lineage.
        doc["lineage"], doc["serial"] = "minted", 1
    open(key, "w").write(json.dumps(doc))
    sys.exit(0)
sys.exit(3)
'''
FAKE_COMPARE = '''import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
a.pop("serial", None); b.pop("serial", None)
print("State compare: names only.")
sys.exit(0 if a == b else 1)
'''


class Key(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        base = Path(self.d.name)
        (base / "bin").mkdir()
        (base / "bin/terraform").write_text(FAKE_TERRAFORM)
        (base / "bin/terraform").chmod(0o755)
        (base / "compare").write_text(FAKE_COMPARE)
        self.key = base / "key.json"
        self.state = base / "state.tfstate"
        self.state.write_text(json.dumps({"version": 4, "serial": 3, "lineage": "l-src", "resources": [{"x": "example-a"}], "outputs": {}}))
        self.env = dict(os.environ, PATH=f"{base / 'bin'}:{os.environ['PATH']}", FAKE_KEY=str(self.key))
        self.old = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        self.base = base

    def push(self):
        return run_main(["push-state", "--dir", str(self.base), "--state", str(self.state),
                         "--compare-script", str(self.base / "compare")], None)

    def test_push_into_an_empty_key(self):
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("reads back equal", out)
        self.assertNotIn("example-a", out)
        self.assertFalse(any(p.name.endswith(".readback") for p in self.base.iterdir()))
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_a_key_with_the_version_under_a_minted_lineage_gets_the_force_push(self):
        """A move that stopped after the first push: the key holds the version
        under the lineage Terraform minted."""
        self.key.write_text(json.dumps({**json.loads(self.state.read_text()), "lineage": "minted", "serial": 1}))
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("under another lineage", out)
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_a_key_with_a_state_is_a_stop(self):
        self.key.write_text(json.dumps({"version": 4, "resources": [{"x": "example-c"}]}))
        code, out = self.push()
        self.assertEqual(code, 1)
        self.assertIn("not empty", out)
        self.assertIn("example-c", self.key.read_text())

    def test_an_empty_state_in_the_key_is_a_stop(self):
        """A state that Terraform wrote has a lineage, even with no resource."""
        self.key.write_text(json.dumps({"version": 4, "serial": 1, "lineage": "l-1", "resources": [], "outputs": {}}))
        code, out = self.push()
        self.assertEqual(code, 1)
        self.assertIn("no resource and no output", out)

    def test_held(self):
        """The empty state that terraform state pull prints for a key with no
        object (no lineage, serial 0) is an empty key, as is an empty pull."""
        self.assertFalse(move.held(b""))
        self.assertFalse(move.held(json.dumps({"version": 4, "serial": 0, "lineage": "", "outputs": {},
                                               "resources": [], "check_results": None}).encode()))
        self.assertTrue(move.held(json.dumps({"version": 4, "lineage": "l-1", "serial": 3,
                                              "resources": [{"x": 1}]}).encode()))
        for doc in ({"version": 4, "serial": 1, "lineage": "", "resources": []},
                    {"version": 4, "serial": 0, "lineage": "l-1", "resources": []}):
            with self.assertRaises(move.CheckFailed):
                move.held(json.dumps(doc).encode())

    def test_a_failed_push_and_a_bad_read_back(self):
        os.environ["FAKE_PUSH_FAIL"] = "1"
        self.assertEqual(self.push()[0], 2)
        del os.environ["FAKE_PUSH_FAIL"]
        os.environ["FAKE_PUSH_CHANGE"] = "1"
        code, out = self.push()
        self.assertEqual(code, 1)
        self.assertIn("differs", out)

    def test_a_version_of_another_terraform_moves_with_the_stamp_of_the_push(self):
        """Terraform stamps the version of the CLI on each push (statefile.New)."""
        self.state.write_text(json.dumps({**json.loads(self.state.read_text()), "terraform_version": "1.9.8"}))
        os.environ["FAKE_TF_VERSION"] = "1.17.1"
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("1.9.8 in the checked version, 1.17.1 in the key", out)
        key = json.loads(self.key.read_text())
        self.assertEqual((key["lineage"], key["terraform_version"]), ("l-src", "1.17.1"))
        self.assertFalse(any(p.name.endswith((".readback", ".expected")) for p in self.base.iterdir()))

    def test_a_stopped_move_of_another_terraform_resumes_with_the_force_push(self):
        self.state.write_text(json.dumps({**json.loads(self.state.read_text()), "terraform_version": "1.9.8"}))
        self.key.write_text(json.dumps({**json.loads(self.state.read_text()), "lineage": "minted", "serial": 1,
                                        "terraform_version": "1.17.1"}))
        os.environ["FAKE_TF_VERSION"] = "1.17.1"
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("under another lineage", out)
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_a_first_push_that_changes_a_field_names_it(self):
        os.environ["FAKE_FIRST_CHANGE"] = "1"
        code, out = self.push()
        self.assertEqual(code, 1, out)
        self.assertIn("fields that differ: check_results", out)
        self.assertNotIn("example-c", out)

    def test_differing_fields_counts_resources_by_address(self):
        a = json.dumps({"version": 4, "resources": [{"type": "t", "name": "a", "i": 1}, {"type": "t", "name": "b"}]}).encode()
        b = json.dumps({"version": 4, "resources": [{"type": "t", "name": "a", "i": 2}, {"type": "t", "name": "b"}]}).encode()
        self.assertEqual(move.differing_fields(a, b), " (fields that differ: resources (1 of 2 entries: i))")
        self.assertEqual(move.differing_fields(a, a), "")

    OLD_FORM = {"version": 4, "serial": 3, "lineage": "l-src", "terraform_version": "1.9.8", "outputs": {},
                "resources": [{"mode": "managed", "type": "t", "name": "a", "provider": "p",
                               "instances": [{"index_key": 0, "schema_version": 0, "attributes": {"v": "example-a"},
                                              "sensitive_attributes": [], "dependencies": []}]}]}

    def old_form(self):
        self.state.write_text(json.dumps(self.OLD_FORM))
        os.environ["FAKE_REWRITE"] = "1"
        os.environ["FAKE_TF_VERSION"] = "1.17.1"

    def test_a_first_push_in_the_form_of_the_pushing_terraform_reads_back_equal(self):
        self.old_form()
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("1 instance(s) in the form", out)
        self.assertIn("reads back equal", out)
        self.assertNotIn("example-a", out)
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_a_key_in_the_form_of_the_pushing_terraform_gets_the_force_push(self):
        """The prod/aws case: a first push wrote the version under a minted
        lineage, in the form of Terraform 1.17."""
        self.old_form()
        key = json.loads(json.dumps(self.OLD_FORM))
        inst = key["resources"][0]["instances"][0]
        inst["identity_schema_version"] = 0
        del inst["dependencies"]
        self.key.write_text(json.dumps({**key, "lineage": "minted", "serial": 1, "terraform_version": "1.17.1"}))
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("under another lineage", out)
        self.assertIn("reads back equal", out)
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_a_key_with_another_value_in_an_instance_is_a_stop_that_names_the_field(self):
        self.old_form()
        key = json.loads(json.dumps(self.OLD_FORM).replace("example-a", "example-b"))
        self.key.write_text(json.dumps({**key, "lineage": "minted", "serial": 1}))
        code, out = self.push()
        self.assertEqual(code, 1)
        self.assertIn("resources (1 of 1 entries: instances.attributes)", out)
        self.assertNotIn("example-b", out)
        self.assertNotIn("example-a", out)
        self.assertIn("example-b", self.key.read_text())

    def test_terraform_form(self):
        def st(**inst):
            return json.dumps({"version": 4, "resources": [{"type": "t", "name": "a", "instances": [inst]}]}).encode()
        self.assertTrue(move.same_but_lineage(st(schema_version=0), st(schema_version=0, identity_schema_version=0)))
        self.assertFalse(move.same_but_lineage(st(schema_version=0), st(schema_version=0, identity_schema_version=1)))
        self.assertTrue(move.same_but_lineage(st(dependencies=[], private=""), st()))
        self.assertFalse(move.same_but_lineage(st(dependencies=["x"]), st()))
        self.assertFalse(move.same_but_lineage(st(index_key=0), st()))
        self.assertTrue(move.same_but_lineage(st(index_key=0, create_before_destroy=False), st(index_key=0)))
        self.assertEqual(move.differing_fields(st(dependencies=["x"]), st()),
                         " (fields that differ: resources (1 of 1 entries: instances.dependencies))")
        self.assertEqual(move.differing_fields(st(index_key=0), st(index_key=1)),
                         " (fields that differ: resources (1 of 1 entries: instances))")

    CHECKS = [{"object_kind": "resource", "config_addr": "t.b", "status": "pass",
               "objects": [{"object_addr": "t.b", "status": "pass"}]},
              {"object_kind": "resource", "config_addr": "t.a", "status": "unknown", "objects": []}]

    def test_check_results_in_the_form_of_the_writer(self):
        def st(cr):
            return json.dumps({"version": 4, "resources": [], "check_results": cr}).encode()
        written = [dict(self.CHECKS[1], objects=None), self.CHECKS[0]]
        self.assertTrue(move.same_but_lineage(st(self.CHECKS), st(written)))
        self.assertTrue(move.same_but_lineage(st([]), st(None)))
        changed = [dict(self.CHECKS[0], status="fail"), self.CHECKS[1]]
        self.assertFalse(move.same_but_lineage(st(self.CHECKS), st(changed)))
        self.assertEqual(move.differing_fields(st(self.CHECKS), st(changed)), " (fields that differ: check_results)")

    def test_a_key_with_the_version_under_its_lineage_in_the_writer_form_reads_back_equal(self):
        """The prod/unifi case: the force push kept the lineage, and the key
        holds check_results in the order and form of the writer."""
        src = {**self.OLD_FORM, "check_results": self.CHECKS}
        self.state.write_text(json.dumps(src))
        os.environ["FAKE_TF_VERSION"] = "1.17.1"
        key = json.loads(json.dumps(src))
        key["check_results"] = [dict(self.CHECKS[1], objects=None), self.CHECKS[0]]
        key["terraform_version"] = "1.17.1"
        self.key.write_text(json.dumps({**key, "serial": 5}))
        code, out = self.push()
        self.assertEqual(code, 0, out)
        self.assertIn("under its lineage", out)
        self.assertIn("reads back equal", out)
        self.assertEqual(json.loads(self.key.read_text())["lineage"], "l-src")

    def test_key_state(self):
        gout = self.base / "gho"
        self.assertEqual(run_main(["key-state", "--dir", str(self.base), "--github-output", str(gout)], None)[0], 0)
        self.key.write_text(json.dumps({"version": 4, "resources": [{"x": 1}]}))
        self.assertEqual(run_main(["key-state", "--dir", str(self.base), "--github-output", str(gout)], None)[0], 0)
        self.assertEqual(gout.read_text(), "in-key=false\nin-key=true\n")


if __name__ == "__main__":
    unittest.main()
