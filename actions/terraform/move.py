#!/usr/bin/env python3
"""The HCP Terraform and GitHub API calls of the state move (actions/terraform).

Stdlib only, so it runs on any runner. Each request prints its method, its
path and its status code, and the IDs it reads. It never prints a request or
a response body, a token, or a value of a state. The HCP token comes from
the environment variable HCP_TOKEN, the GitHub token from GITHUB_TOKEN; never
from an argument. HCP_TOKEN goes only to app.terraform.io and
archivist.terraform.io; a download or a redirect to any other host fails.

    move.py lock --org O --workspaces a,b        lock each workspace
    move.py check-auto-apply --org O --workspaces a,b [--min-terraform-version 1.5.0 --version-workspace a]
    move.py check-locked --org O --workspace W
    move.py version-check --org O --workspace W --baseline-before DATE \
        --evidence local-ci|remote-ci|remote-hand --repo OWNER/REPO \
        --workflow deploy.yaml --job "terraform / Apply X" --out-dir DIR
    move.py download --org O --workspace W --version ID --out FILE \
        [--expect-sha256 HEX]
    move.py run-start --org O --workspace W --upload-dir DIR --plan-json FILE
    move.py run-apply --org O --workspace W --run ID
    move.py run-discard --run ID
    move.py delete-workspaces --org O --workspaces a,b
    move.py key-state --dir ROOT                 is a state in the key?
    move.py push-state --dir ROOT --state FILE --compare-script PATH

--github-output FILE appends the step outputs (IDs and hashes only).
--summary FILE appends markdown (no value). Exit 0: pass. Exit 1: a check
failed. Exit 2: a call or a file failed. Each is a stop.

Tests: python3 -m unittest discover -s tests/terraform-move -v
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HCP_API = "https://app.terraform.io/api/v2"
GITHUB_API = "https://api.github.com"
HCP_TOKEN_HOSTS = {"app.terraform.io", "archivist.terraform.io"}
GITHUB_TOKEN_HOSTS = {"api.github.com"}
EVIDENCE_KINDS = ("local-ci", "remote-ci", "remote-hand")
# The slack between the clock of HCP and the times of a GitHub job.
SLACK = dt.timedelta(minutes=2)
SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")
RUN_DONE = {"applied", "planned_and_finished", "errored", "discarded", "canceled", "force_canceled"}
RUN_PLANNED = {"planned", "cost_estimated", "policy_checked", "policy_override", "post_plan_completed"}
RUN_DISCARDABLE = RUN_PLANNED
RUN_CANCELABLE = {"pending", "plan_queued", "queuing", "planning", "fetching", "fetching_completed",
                  "pre_plan_running", "pre_plan_completed", "post_plan_running"}
# Not uploaded with the configuration of a remote run.
UPLOAD_SKIP_DIRS = {".terraform", ".git"}
UPLOAD_SKIP_SUFFIXES = (".tfstate", ".tfstate.backup", ".tfplan")


class MoveError(Exception):
    """A call or a file failed (exit 2)."""


class CheckFailed(Exception):
    """A check of the move failed (exit 1)."""


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: dict = field(default_factory=dict)

    def json(self) -> dict:
        try:
            return json.loads(self.body or b"{}")
        except ValueError:
            raise MoveError(f"status {self.status}: the body is not JSON") from None

    def location(self) -> str:
        for k, v in self.headers.items():
            if k.lower() == "location":
                return v
        return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # each redirect is checked by hand
        return None


def urllib_transport(method: str, url: str, headers: dict, data: bytes | None) -> Response:
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with opener.open(req, timeout=120) as r:
            return Response(r.status, r.read(), dict(r.headers))
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp else b""
        return Response(e.code, body, dict(e.headers or {}))
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        host = urllib.parse.urlsplit(url).hostname
        raise MoveError(f"{method} {host}: no response ({type(e).__name__})") from None


def shown(url: str) -> str:
    """The host and path of a URL, without its query (a signed URL)."""
    u = urllib.parse.urlsplit(url)
    if u.hostname in ("app.terraform.io", "api.github.com"):
        return u.path
    return f"{u.hostname}/..."


class Client:
    """One API, with its token, its hosts and a log of status codes only."""

    def __init__(self, name, base, token, token_hosts, headers, transport=urllib_transport,
                 log=print, sleep=time.sleep):
        self.name, self.base, self.token = name, base, token
        self.token_hosts, self.headers = token_hosts, headers
        self.transport, self.log, self.sleep = transport, log, sleep

    def call(self, method: str, url: str, body=None, ok=(200,), token=True, data=None,
             content_type=None) -> Response:
        if not url.startswith("https://"):
            url = self.base + url
        host = urllib.parse.urlsplit(url).hostname
        headers = dict(self.headers)
        if token:
            if host not in self.token_hosts:
                raise MoveError(f"{self.name}: refused to send the token to {host}")
            if not self.token:
                raise MoveError(f"{self.name}: no token")
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            data = json.dumps(body).encode()
        if content_type:
            headers["Content-Type"] = content_type
        r = self.transport(method, url, headers, data)
        self.log(f"{self.name} {method} {shown(url)} -> {r.status}")
        if r.status not in ok:
            raise MoveError(f"{self.name} {method} {shown(url)}: status {r.status}")
        return r

    def get(self, url: str, **kw) -> dict:
        return self.call("GET", url, **kw).json()

    def fetch(self, url: str, hops: int = 3) -> bytes:
        """GET a file, following each redirect by hand. The token goes only to
        a token host, and each other host must be one of them too."""
        for _ in range(hops + 1):
            host = urllib.parse.urlsplit(url).hostname
            if host not in self.token_hosts:
                raise MoveError(f"{self.name}: refused a download from {host}")
            r = self.call("GET", url, ok=(200, 301, 302, 303, 307, 308))
            if r.status == 200:
                return r.body
            url = r.location()
            if not url.startswith("https://"):
                raise MoveError(f"{self.name}: a redirect with no https location")
        raise MoveError(f"{self.name}: too many redirects")


def hcp_client(**kw) -> Client:
    return Client("HCP", HCP_API, os.environ.get("HCP_TOKEN", ""), HCP_TOKEN_HOSTS,
                  {"Content-Type": "application/vnd.api+json"}, **kw)


def github_client(**kw) -> Client:
    return Client("GitHub", GITHUB_API, os.environ.get("GITHUB_TOKEN", ""), GITHUB_TOKEN_HOSTS,
                  {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, **kw)


def when(text: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise MoveError("a time is not ISO 8601") from None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def rel_id(obj: dict, name: str) -> str | None:
    data = ((obj.get("relationships") or {}).get(name) or {}).get("data")
    return data.get("id") if isinstance(data, dict) else None


def rel_type(obj: dict, name: str) -> str | None:
    data = ((obj.get("relationships") or {}).get(name) or {}).get("data")
    return data.get("type") if isinstance(data, dict) else None


# --- Workspaces -------------------------------------------------------------

@dataclass
class Workspace:
    id: str
    name: str
    locked: bool
    auto_apply: bool
    terraform_version: str = ""


def workspace(hcp: Client, org: str, name: str) -> Workspace:
    d = hcp.get(f"/organizations/{urllib.parse.quote(org)}/workspaces/{urllib.parse.quote(name)}")["data"]
    a = d.get("attributes") or {}
    ws = Workspace(d["id"], name, bool(a.get("locked")), bool(a.get("auto-apply")),
                   str(a.get("terraform-version") or ""))
    hcp.log(f"workspace {name}: {ws.id}, locked={str(ws.locked).lower()}, auto-apply={str(ws.auto_apply).lower()}")
    return ws


def lock(hcp: Client, org: str, names: list[str], reason: str) -> None:
    for name in names:
        ws = workspace(hcp, org, name)
        if ws.locked:
            continue
        r = hcp.call("POST", f"/workspaces/{ws.id}/actions/lock", body={"reason": reason}, ok=(200, 409))
        if r.status == 409 and not workspace(hcp, org, name).locked:
            raise MoveError(f"workspace {name}: the lock failed")


def check_locked(hcp: Client, org: str, name: str) -> Workspace:
    ws = workspace(hcp, org, name)
    if not ws.locked:
        raise CheckFailed(f"workspace {name} is not locked")
    return ws


def version_tuple(text: str) -> tuple[int, int, int] | None:
    """An exact version X.Y.Z (or X.Y), else None: a constraint, "latest" or a
    pre-release is not an exact version."""
    m = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    return (int(m[1]), int(m[2]), int(m[3] or 0)) if m else None


def check_auto_apply(hcp: Client, org: str, names: list[str], min_version: str = "",
                     version_workspace: str = "") -> None:
    """Auto-apply must be off in each workspace. With min_version, the
    Terraform version of version_workspace must also be an exact version at
    least that high: fails closed on a constraint or a missing version."""
    want = version_tuple(min_version) if min_version else None
    if min_version and want is None:
        raise MoveError("--min-terraform-version is not a version")
    if min_version and version_workspace not in names:
        raise MoveError("--version-workspace is not one of --workspaces")
    on = []
    for n in names:
        ws = workspace(hcp, org, n)
        if ws.auto_apply:
            on.append(n)
        if want is not None and n == version_workspace:
            got = version_tuple(ws.terraform_version)
            if got is None:
                raise CheckFailed(f"workspace {n}: the Terraform version is not an exact version")
            if got < want:
                raise CheckFailed(f"workspace {n}: Terraform {ws.terraform_version} is older than {min_version}")
            hcp.log(f"workspace {n}: Terraform {ws.terraform_version}, at least {min_version}")
    if on:
        raise CheckFailed(f"auto-apply is on in {', '.join(on)}")


def delete_workspaces(hcp: Client, org: str, names: list[str]) -> None:
    for name in names:
        hcp.call("DELETE", f"/organizations/{urllib.parse.quote(org)}/workspaces/{urllib.parse.quote(name)}",
                 ok=(200, 204))


# --- State versions ---------------------------------------------------------

@dataclass
class Version:
    id: str
    serial: int
    created: dt.datetime
    run_id: str | None
    creator: str | None
    creator_type: str | None


def list_versions(hcp: Client, org: str, name: str) -> list[Version]:
    out, page = [], 1
    while page:
        q = urllib.parse.urlencode({"filter[workspace][name]": name, "filter[organization][name]": org,
                                    "page[size]": 100, "page[number]": page})
        doc = hcp.get(f"/state-versions?{q}")
        for d in doc.get("data") or []:
            a = d.get("attributes") or {}
            out.append(Version(d["id"], int(a.get("serial") or 0), when(a.get("created-at")),
                               rel_id(d, "run"), rel_id(d, "created-by"), rel_type(d, "created-by")))
        page = ((doc.get("meta") or {}).get("pagination") or {}).get("next-page")
    out.sort(key=lambda v: (v.created, v.serial))
    return out


def pick(versions: list[Version], before: dt.datetime) -> tuple[Version, Version, list[Version]]:
    """The baseline (the last version made before the date), the latest, and
    each version after the baseline."""
    if not versions:
        raise CheckFailed("the workspace has no state version")
    older = [v for v in versions if v.created < before]
    if not older:
        raise CheckFailed("no kept version is from before the baseline date, so no baseline exists (Q7)")
    baseline = older[-1]
    after = [v for v in versions if (v.created, v.serial) > (baseline.created, baseline.serial)]
    return baseline, versions[-1], after


def creator_labels(versions: list[Version]) -> dict[str | None, str]:
    """A letter for each creator, so the summary shows who is the same and
    who differs without an ID of a person or a team."""
    labels: dict[str | None, str] = {}
    for v in versions:
        if v.creator not in labels:
            labels[v.creator] = chr(ord("A") + len(labels)) if v.creator else "none"
    return labels


# --- Evidence ---------------------------------------------------------------

def deploy_jobs(gh: Client, repo: str, workflow: str, job: str, t: dt.datetime) -> list[dict]:
    """The jobs named job of the runs of workflow on main around time t."""
    lo = (t - dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hi = (t + dt.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"branch": "main", "per_page": 100, "created": f"{lo}..{hi}"})
    runs = gh.get(f"/repos/{repo}/actions/workflows/{urllib.parse.quote(workflow)}/runs?{q}").get("workflow_runs") or []
    found = []
    for run in runs:
        if run.get("head_branch") != "main":
            continue
        jobs = gh.get(f"/repos/{repo}/actions/runs/{int(run['id'])}/jobs?filter=all&per_page=100").get("jobs") or []
        found += [j for j in jobs if j.get("name") == job]
    return found


def matching_job(jobs: list[dict], t: dt.datetime) -> dict | None:
    for j in jobs:
        if j.get("conclusion") != "success" or not j.get("started_at") or not j.get("completed_at"):
            continue
        if when(j["started_at"]) - SLACK <= t <= when(j["completed_at"]) + SLACK:
            return j
    return None


def on_main(gh: Client, repo: str, sha: str) -> bool:
    r = gh.call("GET", f"/repos/{repo}/compare/{sha}...main", ok=(200, 404))
    return r.status == 200 and r.json().get("status") in ("ahead", "identical")


def run_commit(hcp: Client, run_id: str) -> str | None:
    """The commit that the apply comment of a remote CI run names."""
    for c in hcp.get(f"/runs/{run_id}/comments").get("data") or []:
        m = SHA_RE.search(str((c.get("attributes") or {}).get("body") or ""))
        if m:
            return m.group(0)
    return None


def run_by_user(hcp: Client, run_id: str) -> bool:
    d = hcp.get(f"/runs/{run_id}?include=created_by")["data"]
    return rel_type(d, "created-by") == "users"


@dataclass
class Row:
    version: Version
    evidence: str
    ok: bool


def evidence(hcp: Client, gh: Client | None, kind: str, versions: list[Version], repo: str,
             workflow: str, job: str) -> list[Row]:
    rows = []
    for v in versions:
        if kind == "remote-hand":
            if not v.run_id:
                rows.append(Row(v, "no HCP run", False))
            elif not run_by_user(hcp, v.run_id):
                rows.append(Row(v, f"run {v.run_id} not by a user", False))
            else:
                rows.append(Row(v, f"run {v.run_id} by a user: check its plan log", True))
            continue
        if kind == "local-ci" and v.run_id:
            rows.append(Row(v, f"an HCP run ({v.run_id}) in a local execution workspace", False))
            continue
        if kind == "remote-ci":
            if not v.run_id:
                rows.append(Row(v, "no HCP run", False))
                continue
            sha = run_commit(hcp, v.run_id)
            if not sha:
                rows.append(Row(v, f"run {v.run_id}: no commit in its apply comment", False))
                continue
            if not on_main(gh, repo, sha):
                rows.append(Row(v, f"run {v.run_id}: commit {sha[:12]} is not on main", False))
                continue
        j = matching_job(deploy_jobs(gh, repo, workflow, job, v.created), v.created)
        if j is None:
            rows.append(Row(v, "no green apply job on main at its time", False))
            continue
        prefix = f"run {v.run_id}, commit {sha[:12]} on main, " if kind == "remote-ci" else ""
        rows.append(Row(v, f"{prefix}apply job {j.get('id')} of run {j.get('run_id')}", True))
    return rows


def evidence_table(baseline: Version, latest: Version, rows: list[Row], all_versions: list[Version]) -> str:
    labels = creator_labels(all_versions)
    lines = [f"**Version check.** Baseline {baseline.id} (serial {baseline.serial}, "
             f"{baseline.created:%Y-%m-%d %H:%M} UTC), latest {latest.id} (serial {latest.serial}). "
             f"{len(rows)} version(s) after the baseline, "
             f"{sum(not r.ok for r in rows)} with no evidence.", ""]
    if rows:
        lines += ["| Version | Serial | Made (UTC) | Creator | Evidence |", "| --- | --- | --- | --- | --- |"]
        for r in rows:
            v = r.version
            mark = "" if r.ok else "**none:** "
            lines.append(f"| {v.id} | {v.serial} | {v.created:%Y-%m-%d %H:%M:%S} | "
                         f"{labels.get(v.creator, 'none')} ({v.creator_type or 'none'}) | {mark}{r.evidence} |")
    return "\n".join(lines) + "\n"


# --- Downloads --------------------------------------------------------------

def download(hcp: Client, version_id: str, out: Path, workspace_id: str | None = None) -> str:
    """Writes the state of a version to out (mode 600); returns its SHA-256."""
    d = hcp.get(f"/state-versions/{urllib.parse.quote(version_id)}")["data"]
    if workspace_id and rel_id(d, "workspace") != workspace_id:
        raise CheckFailed(f"version {version_id} is not a version of the workspace")
    url = (d.get("attributes") or {}).get("hosted-state-download-url") or ""
    if not url.startswith("https://"):
        raise MoveError(f"version {version_id}: no download URL")
    body = hcp.fetch(url)
    write_private(out, body)
    return hashlib.sha256(body).hexdigest()


def write_private(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(body)


# --- Remote runs (step 0) ---------------------------------------------------

def tarball(directory: Path) -> bytes:
    """A tar.gz of directory, without .terraform, .git, state or plan files."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in sorted(directory.rglob("*")):
            rel = path.relative_to(directory)
            if UPLOAD_SKIP_DIRS & set(rel.parts) or path.name.endswith(UPLOAD_SKIP_SUFFIXES):
                continue
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                continue
            tar.add(path, arcname=str(rel), recursive=False)
    return buf.getvalue()


def wait_run(hcp: Client, run_id: str, until: set[str], timeout: float = 3600, every: float = 10) -> dict:
    waited = 0.0
    while True:
        d = hcp.get(f"/runs/{run_id}")["data"]
        status = (d.get("attributes") or {}).get("status")
        if status in until or status in RUN_DONE:
            hcp.log(f"run {run_id}: {status}")
            return d
        if waited >= timeout:
            raise MoveError(f"run {run_id}: still {status} after {int(timeout)} s")
        hcp.sleep(every)
        waited += every


def run_start(hcp: Client, org: str, name: str, upload_dir: Path, plan_json: Path, message: str,
              started=lambda run_id: None) -> str:
    """Uploads upload_dir, starts a run that waits for a confirm, and writes
    its plan JSON (mode 600). Returns the run ID; a run that is not planned
    with changes is a stop."""
    ws = workspace(hcp, org, name)
    if ws.locked:
        raise CheckFailed(f"workspace {name} is locked, so no run can start")
    cv = hcp.call("POST", f"/workspaces/{ws.id}/configuration-versions", ok=(201,), body={
        "data": {"type": "configuration-versions", "attributes": {"auto-queue-runs": False}}}).json()["data"]
    upload = (cv.get("attributes") or {}).get("upload-url") or ""
    if urllib.parse.urlsplit(upload).hostname not in HCP_TOKEN_HOSTS:
        raise MoveError("the upload URL is not on an HCP host")
    hcp.call("PUT", upload, token=False, data=tarball(upload_dir), content_type="application/octet-stream")
    for _ in range(60):
        status = (hcp.get(f"/configuration-versions/{cv['id']}")["data"].get("attributes") or {}).get("status")
        if status == "uploaded":
            break
        if status == "errored":
            raise MoveError(f"configuration version {cv['id']}: errored")
        hcp.sleep(5)
    else:
        raise MoveError(f"configuration version {cv['id']}: not uploaded")
    run = hcp.call("POST", "/runs", ok=(201,), body={"data": {
        "type": "runs",
        "attributes": {"message": message, "auto-apply": False},
        "relationships": {"workspace": {"data": {"type": "workspaces", "id": ws.id}},
                          "configuration-version": {"data": {"type": "configuration-versions", "id": cv["id"]}}},
    }}).json()["data"]
    hcp.log(f"run {run['id']}: started")
    started(run["id"])
    d = wait_run(hcp, run["id"], RUN_PLANNED)
    status = (d.get("attributes") or {}).get("status")
    if status not in RUN_PLANNED:
        raise CheckFailed(f"run {run['id']}: {status}, not planned with changes")
    plan_id = rel_id(d, "plan")
    if not plan_id:
        raise MoveError(f"run {run['id']}: no plan")
    write_private(plan_json, hcp.fetch(f"{HCP_API}/plans/{plan_id}/json-output"))
    return run["id"]


def run_apply(hcp: Client, org: str, name: str, run_id: str) -> None:
    """Confirms a run, waits for its apply, and checks that the current state
    version of the workspace comes from that run."""
    hcp.call("POST", f"/runs/{run_id}/actions/apply", ok=(202,), body={"comment": "state move, step 0"})
    d = wait_run(hcp, run_id, {"applied"})
    if (d.get("attributes") or {}).get("status") != "applied":
        raise CheckFailed(f"run {run_id}: not applied")
    ws = workspace(hcp, org, name)
    sv = hcp.get(f"/workspaces/{ws.id}/current-state-version")["data"]
    if rel_id(sv, "run") != run_id:
        raise CheckFailed(f"the current state version {sv.get('id')} does not come from run {run_id}")
    hcp.log(f"state version {sv.get('id')} comes from run {run_id}")


def run_discard(hcp: Client, run_id: str) -> None:
    status = (hcp.get(f"/runs/{run_id}")["data"].get("attributes") or {}).get("status")
    if status in RUN_DISCARDABLE:
        hcp.call("POST", f"/runs/{run_id}/actions/discard", ok=(202,), body={"comment": "state move: not approved"})
    elif status in RUN_CANCELABLE:
        hcp.call("POST", f"/runs/{run_id}/actions/cancel", ok=(202,), body={"comment": "state move: not approved"})
    else:
        hcp.log(f"run {run_id}: {status}, nothing to discard")


# --- The key of the root (terraform in the root, after its init) -------------

def pull(directory: Path) -> bytes:
    """The state in the backend of the root. Never printed."""
    r = subprocess.run(["terraform", "state", "pull"], cwd=directory, capture_output=True)
    if r.returncode != 0:
        raise MoveError(f"terraform state pull: exit {r.returncode}")
    return r.stdout


def held(state: bytes) -> bool:
    """True if a pulled state holds a resource or an output. An empty pull, or
    the empty state that terraform state pull prints for a key with no object
    (no lineage, serial 0), is an empty key. A written state with neither is a
    stop: nothing should have written it, and a push over it would mix 2
    lineages."""
    if not state.strip():
        return False
    try:
        doc = json.loads(state)
    except ValueError:
        raise MoveError("the key holds no readable state") from None
    if not isinstance(doc, dict):
        raise MoveError("the key holds no readable state")
    if doc.get("resources") or doc.get("outputs"):
        return True
    # No object in the key: terraform state pull still prints a state, the
    # empty one of statefile.New, with no lineage and serial 0. Terraform
    # mints a lineage on each write, so a state with no lineage was never
    # written.
    if not doc.get("lineage") and not doc.get("serial"):
        return False
    raise CheckFailed("the key holds a state with no resource and no output")


# The fields that Terraform writes itself on each push: the lineage of the
# first state of a key (minted), the serial, and terraform_version, the version
# of the CLI that pushes (statefile.New). A version that another Terraform
# release wrote comes back from the key with the version of the push.
STAMPED = ("lineage", "serial", "terraform_version")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$")


def _docs(a: bytes, b: bytes) -> tuple[dict, dict] | None:
    try:
        x, y = json.loads(a), json.loads(b)
    except ValueError:
        return None
    if not isinstance(x, dict) or not isinstance(y, dict):
        return None
    return x, y


# The fields of an instance that the v4 writer of Terraform (writeStateV4)
# leaves out when they are empty (omitempty), and identity_schema_version,
# which it always writes, 0 when the state it read had none. Terraform reads a
# pushed state into its model and writes it back with that writer, so a state
# that another release wrote comes back from the key in the form of the
# pushing CLI: each instance can gain "identity_schema_version": 0 and lose an
# empty field. A compare puts both states in that form (terraform_form); a
# field with a value is compared as it is.
OMITEMPTY = ("index_key", "status", "deposed", "attributes_flat", "sensitive_attributes",
             "identity", "private", "dependencies", "create_before_destroy")


def _empty(field: str, value) -> bool:
    if field == "index_key":
        return value is None
    return value is None or value == "" or value is False or value == [] or value == {}


def _rkey(r) -> str:
    return json.dumps([r.get(f) for f in ("module", "mode", "type", "name")]) if isinstance(r, dict) else "?" + json.dumps(r, sort_keys=True)


def _ikey(i) -> str:
    return json.dumps([i.get("index_key"), i.get("deposed")], sort_keys=True) if isinstance(i, dict) else "?" + json.dumps(i, sort_keys=True)


def _instance_form(i):
    if not isinstance(i, dict):
        return i
    i = {k: v for k, v in i.items() if not (k in OMITEMPTY and _empty(k, v))}
    i.setdefault("identity_schema_version", 0)
    return i


def _resource_form(r):
    if not isinstance(r, dict) or not isinstance(r.get("instances"), list):
        return r
    return {**r, "instances": sorted((_instance_form(i) for i in r["instances"]), key=_ikey)}


def _check_form(cr):
    """check_results as the v4 writer of Terraform writes them
    (encodeCheckResultsV4): none for an empty list, the entries in a fixed
    order (the writer takes them from a Go map, in no fixed order), the objects
    of an entry in a fixed order, null for none, and no empty
    failure_messages."""
    if cr is None or cr == []:
        return None
    if not isinstance(cr, list):
        return cr
    out = []
    for e in cr:
        if not isinstance(e, dict):
            out.append(e)
            continue
        e = dict(e)
        objs = e.get("objects")
        if objs == [] or objs is None:
            e["objects"] = None
        elif isinstance(objs, list):
            fo = []
            for ob in objs:
                if isinstance(ob, dict) and ob.get("failure_messages") in (None, []):
                    ob = {k: v for k, v in ob.items() if k != "failure_messages"}
                fo.append(ob)
            e["objects"] = sorted(fo, key=lambda ob: json.dumps(ob, sort_keys=True))
        out.append(e)
    return sorted(out, key=lambda e: json.dumps(e, sort_keys=True))


def terraform_form(doc: dict) -> dict:
    """A state as the v4 writer of Terraform writes it, the stamped fields
    aside: no empty omitempty field, identity_schema_version on each instance,
    the resources and instances in a fixed order, and check_results in the
    form of the writer (_check_form)."""
    out = {k: v for k, v in doc.items() if k not in STAMPED}
    if "check_results" in out:
        out["check_results"] = _check_form(out["check_results"])
    if isinstance(out.get("resources"), list):
        out["resources"] = sorted((_resource_form(r) for r in out["resources"]), key=_rkey)
    return out


def same_but_lineage(a: bytes, b: bytes) -> bool:
    """True if 2 states are equal in each field but the ones Terraform stamps
    on a push (STAMPED), in the form of the v4 writer (terraform_form). Never
    prints either."""
    docs = _docs(a, b)
    if docs is None:
        return False
    x, y = docs
    return terraform_form(x) == terraform_form(y)


def _resource_fields(rx, ry) -> set[str]:
    """The names of the fields in which 2 entries of resources differ: the
    fields of the resource, and of its instances by index key."""
    if not (isinstance(rx, dict) and isinstance(ry, dict)):
        return {"entry"}
    names = {k for k in set(rx) | set(ry) if k != "instances" and rx.get(k) != ry.get(k)}
    ix, iy = rx.get("instances"), ry.get("instances")
    if isinstance(ix, list) and isinstance(iy, list):
        mx, my = {_ikey(i): i for i in ix}, {_ikey(i): i for i in iy}
        if set(mx) != set(my):
            names.add("instances")
        for k in set(mx) & set(my):
            a_, b_ = mx[k], my[k]
            if isinstance(a_, dict) and isinstance(b_, dict):
                names |= {"instances." + f for f in set(a_) | set(b_) if a_.get(f) != b_.get(f)}
            elif a_ != b_:
                names.add("instances")
    elif ix != iy:
        names.add("instances")
    return names


def differing_fields(a: bytes, b: bytes) -> str:
    """The names of the top-level fields in which 2 states differ, the stamped
    ones aside and in the form of the v4 writer, and for resources the count
    of entries that differ and the names of the fields that differ in them.
    Names and counts only, never a value."""
    docs = _docs(a, b)
    if docs is None:
        return " (one of the 2 is not a readable state)"
    x, y = (terraform_form(d) for d in docs)
    names = sorted(k for k in set(x) | set(y) if x.get(k) != y.get(k))
    if not names:
        return ""
    parts = []
    for k in names:
        if k == "resources" and isinstance(x.get(k), list) and isinstance(y.get(k), list):
            rx = {_rkey(r): r for r in x[k]}
            ry = {_rkey(r): r for r in y[k]}
            diff = [a_ for a_ in set(rx) | set(ry) if rx.get(a_) != ry.get(a_)]
            fields = set()
            for a_ in diff:
                fields |= _resource_fields(rx[a_], ry[a_]) if a_ in rx and a_ in ry else {"entry"}
            parts.append(f"resources ({len(diff)} of {max(len(rx), len(ry))} entries: {', '.join(sorted(fields))})")
        else:
            parts.append(k)
    return " (fields that differ: " + "; ".join(parts) + ")"


def _align(x: dict, y: dict) -> int:
    """Gives the instances of x the form of their match in y where the 2 are
    equal in the form of the v4 writer: an empty omitempty field as y has it
    (or left out), and identity_schema_version 0 where x has none. Changes no
    field with a value. Returns the count of instances it changed."""
    rx, ry = x.get("resources"), y.get("resources")
    if not (isinstance(rx, list) and isinstance(ry, list)):
        return 0
    by = {_rkey(r): r for r in ry}
    n = 0
    for r in rx:
        m = by.get(_rkey(r))
        if not (isinstance(r, dict) and isinstance(m, dict)):
            continue
        if not (isinstance(r.get("instances"), list) and isinstance(m.get("instances"), list)):
            continue
        im = {_ikey(i): i for i in m["instances"]}
        for i in r["instances"]:
            j = im.get(_ikey(i))
            if not (isinstance(i, dict) and isinstance(j, dict)):
                continue
            before = dict(i)
            for f in OMITEMPTY:
                if _empty(f, i.get(f)) and _empty(f, j.get(f)):
                    i.pop(f, None)
                    if f in j:
                        i[f] = j[f]
            if "identity_schema_version" not in i and j.get("identity_schema_version") == 0:
                i["identity_schema_version"] = 0
            n += i != before
    return n


def stamped_copy(state: Path, src: bytes, got: bytes) -> Path:
    """The checked version in the form of the key, for the compare of the
    read-back: the terraform_version of the key (each push stamps the version
    of the CLI), and each instance in the form of the v4 writer where it is
    equal to its match in the key (_align). Every other field is compared as
    it is. Prints the 2 versions and a count, no state value."""
    docs = _docs(src, got)
    if docs is None:
        return state
    x, y = docs
    a, b = x.get("terraform_version"), y.get("terraform_version")
    if a != b:
        if not all(isinstance(v, str) and VERSION_RE.match(v) for v in (a, b)):
            raise CheckFailed("the terraform_version of the key or of the checked version is not a version")
        print(f"terraform_version: {a} in the checked version, {b} in the key (the version of the push)")
        x["terraform_version"] = b
    n = _align(x, y)
    if "check_results" in x and x.get("check_results") != y.get("check_results") \
            and _check_form(x.get("check_results")) == _check_form(y.get("check_results")):
        x["check_results"] = y.get("check_results")
        n_checks = True
        print("check_results in the form of the Terraform that pushed (order, empty entries)")
    else:
        n_checks = False
    if n:
        print(f"{n} instance(s) in the form of the Terraform that pushed (empty fields, identity_schema_version)")
    if a == b and not n and not n_checks:
        return state
    out = state.with_name(state.name + ".expected")
    write_private(out, json.dumps(x).encode())
    return out


def push(directory: Path, state: Path, force: bool = False) -> None:
    args = ["terraform", "state", "push", "-lock-timeout=5m"] + (["-force"] if force else []) + [str(state)]
    r = subprocess.run(args, cwd=directory, capture_output=True)
    if r.returncode != 0:
        raise MoveError(f"terraform state push{' -force' if force else ''}: exit {r.returncode}")


def push_state(directory: Path, state: Path, compare: Path) -> None:
    """Pushes state into the empty key of the root with its own lineage, reads
    it back and compares the 2 by hash (the serial aside). Each fault is a stop.

    Terraform writes the first state of an empty key under a lineage it mints
    (remote.State.PersistState reads the empty key again and finds no
    lineage), so a plain push loses the lineage of the version. Once the key
    holds a state, a push with -force keeps the lineage of the file. So the
    move pushes twice: a plain push, then a force push over a state equal to
    the version in each field but the lineage and the serial. A key that
    already holds such a state (a move that stopped after the first push)
    gets only the force push. Any other state in the key is a stop."""
    src = state.read_bytes()
    current = pull(directory)
    if held(current):
        if not same_but_lineage(src, current):
            raise CheckFailed("the key of the root is not empty" + differing_fields(src, current))
        if _docs(src, current) and json.loads(src).get("lineage") == json.loads(current).get("lineage"):
            print("the key holds the checked version under its lineage, in the form of the Terraform that pushed: the force push writes it again")
        else:
            print("the key holds the checked version under another lineage: the force push sets its own")
    else:
        push(directory, state)
        first = pull(directory)
        if not same_but_lineage(src, first):
            raise CheckFailed("the first push did not write the checked version into the key" + differing_fields(src, first))
    push(directory, state, force=True)
    back = state.with_name(state.name + ".readback")
    try:
        got = pull(directory)
        write_private(back, got)
        expect = stamped_copy(state, src, got)
        c = subprocess.run([sys.executable, "-I", str(compare), str(expect), str(back)], capture_output=True, text=True)
        print(c.stdout, end="")
        if c.returncode != 0:
            raise CheckFailed(f"the state read back from the key differs from the pushed one (compare exit {c.returncode})")
    finally:
        back.unlink(missing_ok=True)
        state.with_name(state.name + ".expected").unlink(missing_ok=True)
    print("the state is in its key, and reads back equal")


# --- CLI ----------------------------------------------------------------------

def append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


def names(text: str) -> list[str]:
    out = [n.strip() for n in re.split(r"[,\n]", text or "") if n.strip()]
    if not out:
        raise MoveError("no workspace named")
    return out


def main(argv: list[str] | None = None, hcp: Client | None = None, gh: Client | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("lock", "check-auto-apply", "delete-workspaces"):
        p = sub.add_parser(cmd)
        p.add_argument("--org", required=True)
        p.add_argument("--workspaces", required=True)
        if cmd == "check-auto-apply":
            p.add_argument("--min-terraform-version", default="")
            p.add_argument("--version-workspace", default="")
    p = sub.add_parser("check-locked")
    p.add_argument("--org", required=True)
    p.add_argument("--workspace", required=True)
    p = sub.add_parser("version-check")
    for a in ("--org", "--workspace", "--baseline-before", "--repo", "--out-dir"):
        p.add_argument(a, required=True)
    p.add_argument("--evidence", required=True, choices=EVIDENCE_KINDS)
    p.add_argument("--workflow", default="deploy.yaml")
    p.add_argument("--job", default="")
    p.add_argument("--no-lock-check", action="store_true",
                   help="step 0: the workspace of the remote run stays unlocked")
    p = sub.add_parser("download")
    for a in ("--org", "--workspace", "--version", "--out"):
        p.add_argument(a, required=True)
    p.add_argument("--expect-sha256", default="")
    p = sub.add_parser("run-start")
    for a in ("--org", "--workspace", "--upload-dir", "--plan-json"):
        p.add_argument(a, required=True)
    p.add_argument("--message", default="state move")
    p = sub.add_parser("run-apply")
    for a in ("--org", "--workspace", "--run"):
        p.add_argument(a, required=True)
    p = sub.add_parser("key-state")
    p.add_argument("--dir", required=True)
    p = sub.add_parser("push-state")
    for a in ("--dir", "--state", "--compare-script"):
        p.add_argument(a, required=True)
    p = sub.add_parser("run-discard")
    p.add_argument("--run", required=True)
    for p in sub.choices.values():
        p.add_argument("--github-output")
        p.add_argument("--summary")
    args = ap.parse_args(argv)
    if args.cmd in ("key-state", "push-state"):
        try:
            if args.cmd == "key-state":
                inkey = held(pull(Path(args.dir)))
                print(f"state in its key: {str(inkey).lower()}")
                append(args.github_output, f"in-key={str(inkey).lower()}\n")
            else:
                push_state(Path(args.dir), Path(args.state), Path(args.compare_script))
        except CheckFailed as e:
            print(f"::error::state move: {e}")
            append(args.summary, f"**State move: stop.** {e}\n")
            return 1
        except MoveError as e:
            print(f"::error::state move: {e}")
            append(args.summary, f"**State move: stop.** {e}\n")
            return 2
        return 0
    hcp = hcp or hcp_client()
    out = args.github_output
    try:
        if args.cmd == "lock":
            lock(hcp, args.org, names(args.workspaces), "state move of effort 0018")
        elif args.cmd == "check-auto-apply":
            check_auto_apply(hcp, args.org, names(args.workspaces), args.min_terraform_version,
                             args.version_workspace)
        elif args.cmd == "delete-workspaces":
            delete_workspaces(hcp, args.org, names(args.workspaces))
        elif args.cmd == "check-locked":
            check_locked(hcp, args.org, args.workspace)
        elif args.cmd == "version-check":
            version_check(hcp, gh, args)
        elif args.cmd == "download":
            ws = workspace(hcp, args.org, args.workspace)
            sha = download(hcp, args.version, Path(args.out), ws.id)
            if args.expect_sha256 and sha != args.expect_sha256.lower():
                Path(args.out).unlink(missing_ok=True)
                raise CheckFailed(f"version {args.version}: its SHA-256 differs from the checked one")
            print(f"version {args.version}: SHA-256 {sha}")
            append(out, f"version-id={args.version}\nsha256={sha}\n")
        elif args.cmd == "run-start":
            started: list[str] = []

            def keep(run_id: str) -> None:
                started.append(run_id)
                append(out, f"run-id={run_id}\n")

            try:
                run_id = run_start(hcp, args.org, args.workspace, Path(args.upload_dir), Path(args.plan_json),
                                   args.message, keep)
            except Exception:
                # A run that started and then failed a check never waits for
                # a confirm: it is discarded here, by its ID.
                if started:
                    try:
                        run_discard(hcp, started[0])
                    except MoveError as e2:
                        print(f"::error::state move: the discard failed: {e2}")
                raise
            append(args.summary, f"**Remote run** {run_id}: planned, waiting for the approval.\n")
        elif args.cmd == "run-apply":
            run_apply(hcp, args.org, args.workspace, args.run)
        elif args.cmd == "run-discard":
            run_discard(hcp, args.run)
    except CheckFailed as e:
        print(f"::error::state move: {e}")
        append(args.summary, f"**State move: stop.** {e}\n")
        return 1
    except (MoveError, KeyError, TypeError, ValueError) as e:
        text = str(e) if isinstance(e, MoveError) else f"an unexpected response ({type(e).__name__})"
        print(f"::error::state move: {text}")
        append(args.summary, f"**State move: stop.** {text}\n")
        return 2
    return 0


def version_check(hcp: Client, gh: Client | None, args) -> None:
    """Lists the versions, picks the baseline and the latest, matches the
    evidence of each version after the baseline, and downloads the baseline
    and the latest to out-dir for the compare. A version with no evidence is
    a stop, after the summary shows each one."""
    ws = workspace(hcp, args.org, args.workspace) if args.no_lock_check else check_locked(hcp, args.org, args.workspace)
    versions = list_versions(hcp, args.org, args.workspace)
    baseline, latest, after = pick(versions, when(args.baseline_before))
    if args.evidence != "remote-hand" and not args.job:
        raise MoveError("--job is needed for this kind of evidence")
    gh = gh or (github_client() if args.evidence != "remote-hand" else None)
    rows = evidence(hcp, gh, args.evidence, after, args.repo, args.workflow, args.job)
    table = evidence_table(baseline, latest, rows, versions)
    append(args.summary, table)
    # The log gets the table too: the job summary is not in the logs API.
    print(table, end="")
    out_dir = Path(args.out_dir)
    if any(not r.ok for r in rows):
        raise CheckFailed(f"{sum(not r.ok for r in rows)} version(s) after the baseline have no evidence")
    download(hcp, baseline.id, out_dir / "baseline.tfstate", ws.id)
    sha = download(hcp, latest.id, out_dir / "latest.tfstate", ws.id)
    print(f"trusted version {latest.id}: SHA-256 {sha}")
    append(args.github_output, f"baseline-id={baseline.id}\nversion-id={latest.id}\nsha256={sha}\n"
                               f"versions-after-baseline={len(after)}\n")


if __name__ == "__main__":
    sys.exit(main())
