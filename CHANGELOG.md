# Changelog

Notable changes to this repository, newest first. Each PR adds a Changie
fragment under `.changes/unreleased/`; merging to `main` releases them.

## v1.21.0 - 2026-12-31

### Changed

* Tool updates: golangci-lint-action 10.0.0, actionlint shellcheck 0.12.0, zizmor-action 0.9.2 with zizmor 1.33.1, flate 0.8.3, Renovate 45.56.4 for the config check. The Renovate preset uses the dependencyDashboard form of Renovate 45

## v1.20.0 - 2026-12-30

### Changed

* Renovate presets: Node minors and Dockerfile syntax pins automerge, and packages that pin each other (Node runtime, psycopg, pydantic, httpx2, OpenTelemetry) come as one PR

## v1.19.0 - 2026-12-20

### Added

* A CODEOWNERS file names the owner for the hard tier and the optional paths of the tier file, so that a review ruleset can require his review there (design 0011 of tnwks-coe, section 4.5).

## v1.18.3 - 2026-12-20

### Fixed

* terraform move: push-state compares check_results in the form that the Terraform v4 writer gives a pushed state (no empty list, entries and objects in a fixed order, objects null when there are none, no empty failure_messages), and the expected state of the read-back takes that form. A move whose force push kept the lineage and stopped on that form resumes with the force push alone.

## v1.18.2 - 2026-12-20

### Fixed

* terraform move: push-state compares the key with the checked version in the form that the v4 writer of Terraform gives a pushed state (identity_schema_version 0 on each instance where the file has none, no empty omitempty field, a fixed order of resources and instances), builds the expected state of the read-back in that form, and names the instance fields that differ (names and counts, no values) when a compare stops. A state that an older Terraform wrote now moves, and a stopped move of one resumes with the force push.

## v1.18.1 - 2026-12-20

### Fixed

* terraform move: push-state compares the key with the checked version apart from terraform_version, which Terraform stamps with the version of the pushing CLI on each write, and names the fields that differ (names and counts, no values) when a compare stops. A move whose first push stopped on that stamp resumes with the force push alone.

## v1.18.0 - 2026-12-20

### Added

* The tier file of the merge check (.github/merge-tiers.toml): which changed paths go to the owner and which to the model.

## v1.17.5 - 2026-12-19

### Fixed

* release: with app-client-id set and RELEASE_APP_PRIVATE_KEY empty, a first step fails and names the cause: the calling job must pass the secret by name, also when it is a secret of the environment. The comment on environment said it was not needed.

## v1.17.4 - 2026-12-19

### Fixed

* terraform move: version-check also prints the evidence table to the log, so a stop shows which versions have no evidence without the job summary.

## v1.17.3 - 2026-12-19

### Fixed

* actions/terraform: a move keeps the lineage of the checked version. Terraform writes the first state of an empty key under a new lineage, so push-state now pushes, then force-pushes over the equal state, and resumes a key that holds the version under a minted lineage.

## v1.17.2 - 2026-12-19

### Fixed

* actions/terraform: a move into a key with no object no longer stops. terraform state pull prints an empty state with no lineage for such a key, and held() now counts it as an empty key.

## v1.17.1 - 2026-12-19

### Fixed

* Dependency updates: feat(github-action): update actions/create-github-app-token action to v3.5.0 (#68)

## v1.17.0 - 2026-12-18

### Added

* release.yaml: input environment, the environment of the release job. A caller whose RELEASE_APP_PRIVATE_KEY is a secret of an environment that deploys from main only sets it, so a workflow of another branch can not read the key. self-release.yaml uses the environment release.

## v1.16.1 - 2026-12-18

### Fixed

* Dependency updates: chore(deps): update ruff to 0.17.8 (#67)

## v1.16.0 - 2026-12-17

### Added

* required-checks.yaml: one check run of a dedicated GitHub App on the head of a pull request, from the jobs of the required checks of the caller, with the App's key from an environment of the default branch only; mode shadow posts "<check-name> (shadow)", neutral. privacy-pr.yaml: input checks-app posts privacy / pr (or privacy / pr (shadow)) as a check run of that App too.

## v1.15.0 - 2026-12-16

### Added

* actions/terraform: the modes of the state move (move-check, move-write, local-apply, remote-run, remote-confirm, remote-discard, workspace-delete) and the admin modes (admin-check, admin-apply) with the plan-hash output, a minimum Terraform version check of the remote run's workspace, the move check that passes only no-ops and moves, the HCP token only in the HCP API steps, and a last step that removes the state files, the binary plan, the plan JSON and the logs; and actions/environment-check, which fails closed unless each environment has the reviewer, and each admin environment no admin bypass and main only.

## v1.14.1 - 2026-12-16

### Fixed

* The header comment of bin/privacy-check gives its whole-word example with synthetic words (the term foo does not match foobar), as app-repo-template's copy does, so the comment itself holds no real term.

## v1.14.0 - 2026-12-15

### Added

* `actions/terraform`: the inputs `replace` and `gate-command` and the output `imports`. The summary counts the imports, a gate command checks the saved plan before any apply, and a plan that only imports applies.

## v1.13.3 - 2026-12-11

### Fixed

* Dependency updates: chore(deps): update ruff to 0.17.7 (#60)

## v1.13.2 - 2026-12-10

### Fixed

* Dependency updates: feat(github-release): update golangci/golangci-lint to v2.16.0 (#59)

## v1.13.1 - 2026-12-07

### Fixed

* image.yaml, privacy-text.yaml, privacy.yaml and privacy-pr.yaml run the checker as bash bin/privacy-check (the interpreter its shebang names), so a bin/privacy-check without the exec bit, as the GitHub API writes a new file, no longer fails with permission denied

## v1.13.0 - 2026-12-07

### Changed

* privacy-pr.yaml (new): the privacy check of a pull request with PRIVACY_TERMS, on workflow_run of the caller's Privacy workflow, from the default branch: the head of a same-repository PR checked out by its SHA as data only, the checker and allow file of the default branch, and the commit status privacy / pr on the head (pending, then success or failure; failure when the trigger run did not succeed or the base is not the default branch). GitHub restricts pull_request_target on public repositories by default, so the Privacy workflow of a caller with the environment runs on pull_request with no secret and only triggers it. This repo's own privacy check does the same (Self: Privacy on pull_request and push, Self: Privacy (PR) on workflow_run).

## v1.12.1 - 2026-12-07

### Fixed

* privacy.yaml: when the checker and the allow file of the default branch check a branch, a bin/privacy-check that is a symlink in that tree (app-repo-template points it into template/bin) is followed one level inside the repository. git show printed the link target instead, and the run failed with exit 127 on every PR of the template that is not the owner's

## v1.12.0 - 2026-12-07

### Added

* privacy.yaml, image.yaml and privacy-text.yaml: an environment input, the environment that holds PRIVACY_TERMS (deployable from the default branch and v* tags only). privacy.yaml on pull_request_target checks out the head of the PR as data only and runs the checker and allow file of the default branch, and skips a PR from a fork; image.yaml uses the environment only on a run of main or a v* tag that is not pull_request. This repo's own privacy check runs on pull_request_target with the environment privacy (a fork PR on pull_request), and its comment check drops the two review events.

## v1.11.5 - 2026-12-06

### Fixed

* Dependency updates: fix(github-action): update astral-sh/setup-uv action to v10.4.2 (#53)

## v1.11.4 - 2026-12-06

### Fixed

* Dependency updates: feat(github-release): update miniscruff/changie to v1.27.0 (#52)

## v1.11.3 - 2026-12-05

### Fixed

* Dependency updates: fix(github-action): update astral-sh/setup-uv action to v10.4.1 (#51)

## v1.11.2 - 2026-12-02

### Fixed

* Dependency updates: feat(github-action): update actions/setup-node action to v7.2.0 (#49)

## v1.11.1 - 2026-12-01

### Fixed

* actions/setup-flate: flate-guard runs flate again when its output names a chart or source fetch that failed with 429, 5xx or 6xx and none that failed with another 4xx, up to FETCH_TRIES times (default 3) after FETCH_BACKOFF seconds (default 10 then 30), and prints only the last run's output. A 4xx fails at once. tests/flate-guard/guard-test.sh tests it with a fake flate

## v1.11.0 - 2026-12-01

### Changed

* self-release.yaml passes app-client-id (the variable RELEASE_APP_CLIENT_ID) and the secret RELEASE_APP_PRIVATE_KEY: with a ruleset on main, the release GitHub App, a bypass actor of it, pushes the release commit and tag. With the variable empty, GITHUB_TOKEN pushes, as before

## v1.10.2 - 2026-11-30

### Security

* bin/privacy-check fails on AI attribution in commit messages, a commit range, the PR title and body, and `--text`: a Claude or Anthropic co-author trailer (also in the form a GitHub squash merge writes), a "generated with" line for the tool, its claude-code link, or the noreply address of the vendor. Files are not checked for it, and a human co-author passes. The same script as app-repo-template; tests in tests/privacy.

## v1.10.1 - 2026-11-23

### Fixed

* Dependency updates: feat(github-action): update astral-sh/setup-uv action to v10.4.0 (#42)

## v1.10.0 - 2026-11-21

### Changed

* privacy.yaml and secret-scan.yaml: when the PR author or the actor of the event is not the repository owner or Renovate, the checks read their files from the default branch. The privacy check runs bin/privacy-check and .github/privacy-allow of the default branch and fails a new privacy:allow marker. The secret scan reads the config and the ignore files of the default branch and fails a new allow marker. The privacy check now reads the PR body of each author but Renovate, a GitHub App's too, and a push of a new branch checks (and scans) each commit it adds to the default branch. For such an author or actor, a PR to a base that is not the default branch fails, a missing default branch fails, a marker counts in any commit of the branch, not only in its tree, no config file of the branch stays in the folder of the scan, and an attributes file of the branch can not show a file as binary to the marker search or to the scan. Tests: tests/privacy/test_workflow_steps.py.

## v1.9.8 - 2026-11-20

### Fixed

* Dependency updates: chore(deps): update ruff to 0.17.6 (#38)

## v1.9.7 - 2026-11-19

### Fixed

* Dependency updates: feat(github-action): update actions/create-github-app-token action to v3.4.0 (#37)

## v1.9.6 - 2026-11-17

### Fixed

* Dependency updates: feat(github-action): update actions/setup-go action to v7.1.0 (#36)

## v1.9.5 - 2026-11-14

### Security

* privacy-text.yaml checks only text whose author is the repository owner, a member or a collaborator; anyone else's text is left to a person. A check that can't run fails the run and deletes nothing. self-test.yaml runs the bin/privacy-check tests.

## v1.9.4 - 2026-11-14

### Security

* bin/privacy-check reads the denylist in two forms: the plain list, and one opaque line that `bin/privacy-check --encode` makes from it. A value that reads as neither stops the check with exit 2. Hits print as "hit: <where>" with every term in it replaced by "[term]", case is ignored outside ASCII too whatever the locale, paths print as they are rather than as escapes, no term number and no count, and a failed search stops the check instead of passing it. Tests in tests/privacy.

## v1.9.3 - 2026-11-14

### Fixed

* release.yaml finishes a half-made release by itself. Every run tags, builds and publishes what the two newest versions on main still lack, so a run that died after its commit push (a rejected tag push, an API error) needs no hand work: the next run, a re-run or a dispatch on main finishes it. The tag push retries with a backoff and never moves a tag, the build is dispatched only when the tag has no run of it, the GitHub Release comes last, and the API calls use curl instead of the gh CLI. auto-fragment counts bot commits from the last release commit instead of the last tag, so a release whose tag is missing does not ship them twice. build-workflow must be a workflow file name or a numeric workflow id (a display name now fails), and the job needs curl and python3 instead of gh

## v1.9.2 - 2026-11-13

### Fixed

* Dependency updates: fix(github-release): update betterleaks/betterleaks to v1.10.1 (#30)

## v1.9.1 - 2026-11-13

### Fixed

* Dependency updates: chore(deps): update ruff to 0.17.5 (#29)

## v1.9.0 - 2026-11-12

### Changed

* secret-scan and actionlint run their release binaries instead of a container, and privacy-text calls the API with curl instead of the gh CLI, so they run on a self-hosted runner with no Docker and no gh. actionlint has a new input, shellcheck-version

## v1.8.1 - 2026-11-08

### Fixed

* Dependency updates: chore(deps): update zizmor to 1.32.0 (#20)

## v1.8.0 - 2026-11-08

### Added

* Composite actions in actions/: setup-flate (flate and the flate-guard hang guard), sticky-comment, terraform (plan/apply with redacted logs) and workflow-conformance; and a reusable zizmor.yaml workflow. Each has a self-test job.

## v1.7.0 - 2026-11-08

### Added

* `image.yaml`: `attest: true` attaches a mode=max SLSA provenance and an SBOM to the pushed image (off by default for now). PR builds read the Actions cache but no longer write it

## v1.6.0 - 2026-11-08

### Added

* `python.yaml`: `uv: true` sets Python up with uv (an activated .venv, `uv sync --locked` when there is a uv.lock, uv's cache) instead of setup-python. Off by default

## v1.5.0 - 2026-11-08

### Added

* Every reusable workflow takes `runs-on` (default `ubuntu-latest`) and `timeout-minutes` (a per-workflow default) inputs, so no job runs for the 6-hour default any more. Self-lint runs zizmor and checks that every job has a timeout

## v1.4.3 - 2026-11-08

### Fixed

* Dependency updates: feat(github-action): update docker/login-action action to v4.8.0 (#15)

## v1.4.2 - 2026-11-06

### Fixed

* Dependency updates: chore(deps): update ruff to 0.17.4 (#11)

## v1.4.1 - 2026-11-05

### Fixed

* Dependency updates: feat(github-release): update betterleaks/betterleaks to v1.10.0 (#10)

## v1.4.0 - 2026-11-05

### Added

* changelog.yaml: input exempt-paths, for paths a PR may change without a fragment.
* release.yaml: input app-client-id and secret RELEASE_APP_PRIVATE_KEY, so a GitHub App can push the release to a main behind a ruleset GITHUB_TOKEN can't bypass.

## v1.3.0 - 2026-11-03

### Changed

* renovate/default.json5: app-repo-template update PRs open and automerge at any time instead of the weekly window, so template releases reach app repos the same day.

## v1.2.1 - 2026-11-03

### Fixed

* actionlint.yaml: the header comment says how to run the same check locally (task lint). No behavior change.

## v1.2.0 - 2026-11-03

### Added

* node.yaml: Node checks for npm app repos (e.g. Angular). npm ci, then the package's lint, prettier --check, test and build scripts, each switchable, with node-version or node-version-file. renovate/node.json5: npm labels and scopes, lock file maintenance, the Angular packages and the Node runtime as groups, and automerge for patch/digest and non-0.x minors.

## v1.1.0 - 2026-11-03

### Added

* release.yaml: auto-fragment, auto-fragment-kind and ship-paths inputs. With auto-fragment set, a release with no pending fragment still happens when a renovate[bot] or dependabot[bot] commit since the last tag changed ship-paths (default: everything but docs and template-managed repo tooling). renovate/default.json5: app-repo-template (copier) PRs automerge once every check is green, every update type. This repo releases a patch by itself when a Renovate merge changes a reusable workflow or a preset.

## v1.0.2 - 2026-11-03

### Fixed

* renovate/default.json5: no digest pinning for versions in # renovate: comments. The regex has no digest to replace, so the "pin image postgres" update failed its branch (postgres-version in image.yaml, POSTGRES_VERSION in the rendered Taskfile).

## v1.0.1 - 2026-11-03

### Fixed

* release.yaml: a fragment-kind that is not a kind in the caller's .changie.yaml now fails before anything is written, naming the input, instead of later in changie batch. image.yaml: the header's Postgres and build-arg notes are wrapped as separate paragraphs.

## v1.0.0 - 2026-11-03

### Added

* First release: the reusable workflows (Go, Python, image, privacy, privacy-text, secret scan, actionlint, changelog, labeler, sync-labels, release) and the Renovate presets (default, go, python), moved from iT3E/app-template v0.2.1 with the same names, inputs and jobs. release.yaml gains fragment-kind and fragment-body.
