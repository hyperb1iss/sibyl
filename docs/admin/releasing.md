# Release runbook

This page is for the maintainer of Sibyl and for agents that help with a release.

Every release goes through the Release workflow (`.github/workflows/release.yml`), and you start it
twice: first a dry run, then, after the maintainer approves, the real run. The workflow runs every
release check ("gate") on the exact commit it will release, so nobody runs the list by hand. A check
that passes on your own machine helps with debugging and never counts as release evidence.

The commit you start the workflow on is the candidate, recorded as `base_sha`. When the version
number changes, the workflow adds one generated commit on top and tags that one, recorded as
`candidate_sha`. This commit may touch only `VERSION` and the version pins listed by
`tools/release/sync_versions.py --list-targets`. The workflow checks that before it creates a tag.

## What the workflow proves

Each dispatch runs these gates on the candidate:

| Job or step                 | What it proves                                                                                                                         |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Preflight                   | A real cut runs only on `main`, and only on the commit its dry run proved (`expected_sha`). A dry run may rehearse any branch.         |
| Release notes key           | The provider accepts the release notes key and still serves its model. The notes step itself runs only on the real cut.                |
| Image CVE gate              | The `api` and `web` images, built for `amd64` and `arm64`, carry no fixable high or critical advisory.                                 |
| E2E gate                    | The API, CLI and browser end-to-end suites pass against a production-shaped fixture (SurrealDB, API, worker, seeded corpus, frontend). |
| RC gate                     | `moon run :check` passes. It runs in parts, each on a machine of its own.                                                              |
| Nightly Regression evidence | A Nightly Regression run on the candidate finished with every job green. The job finds one, or dispatches one and waits for it.        |
| CI evidence                 | The candidate's own CI run finished green, including the dependency audit, which runs on every commit.                                 |
| Determine version and bump  | The version parses, its tag does not exist, and the bump commit touches only generated pins.                                           |
| Gates on version commit     | The trust gates, the LongMemEval V2 release CI test and the doc claim gate pass with the new version number.                           |
| Release notes               | On the real run, the generated notes pass the public claim gate.                                                                       |
| Validate same-SHA Nightly   | The cited nightly is checked once more, as the last gate before the tag, and must still be the newest verdict on the candidate.        |
| Tag, release, publish       | On the real run only: the tag and version commit are pushed together, a prerelease is created, and `publish.yml` starts.               |

**RC gate.** `:check` covers lint, type checks, and tests of every project, the repository's own
checks, and the Helm chart tests. `.github/workflows/rc-gate.yml` splits it into parts, and a test
checks that no part is missing. The publish workflow runs the same gate on the tag. Everything runs
with `--force`, because moon keeps results between runs and could otherwise replay a pass from
another commit.

**CI evidence.** CI skips jobs whose files did not change, and the release accepts that. The
workflow waits for a CI run that is still going and stops on a failed one. CI cannot be started by
hand, so if the commit has no passing run, the release stops too.

**Nightly evidence.** A green nightly is not always enough. The daily run skips Restore To Scratch,
and GitHub still shows it as a success, so it does not count. Baseline Parity, every part of Live
Graph Regression, and Restore To Scratch must all have succeeded on the candidate. That happens in
the Monday run and in runs started by hand or by the release workflow. If a nightly failed on the
candidate, the release stops. It does not try again until one passes.

## Choose the version

Release versions use one of two forms:

- `X.Y.Z` for a final release
- `X.Y.Z-rc.N` for a release candidate, where `N` starts at 1

Leave out the leading `v`. Other forms, such as `alpha`, `beta`, `preview`, and `pre`, are refused.
The workflow checks the version and that its tag is free, so no local check is needed. Leaving
`version` empty bumps the patch (or the part named by the `bump` input) from `VERSION`.

A release candidate publishes the Python packages, the image tags with its version, the Helm charts,
and a GitHub prerelease with its evidence files. People who do not ask for it by version do not get
it: the Homebrew tap, the AUR, and the `latest` image tag keep the current final release. The
Homebrew formula and the AUR `PKGBUILD` are generated and attached to the release, so you can check
them.

## Check live project state

Right before the real run, look at the open pull requests and issues. This is a judgment the
workflow does not make. Note when you checked, with links, in the release notes or your own log.

```bash
gh pr list --state open --json number,title,url,isDraft,reviewDecision,statusCheckRollup
gh issue list --state open --json number,title,url,labels
```

Resolve every open item that affects security, upgrading, or what is published. Other work can stay
open; name it in the release notes if users should know.

## Dispatch the dry run

Dispatch the workflow on `main` with `dry_run` enabled. Anyone with write access may do this,
including an agent, because a dry run publishes nothing. Its only side effect is that it may start a
Nightly Regression run, which cancels an older nightly still running on the same branch. A scheduled
nightly that starts in the meantime waits for it.

```bash
gh workflow run release.yml --ref main -f version=X.Y.Z -f dry_run=true
gh run list --workflow release.yml --limit 1
gh run watch <run-id>
```

Leave `nightly_run_id` empty. The workflow cites a same-SHA nightly that already passed, waits for
one that somebody dispatched, or dispatches Nightly Regression on the candidate and waits for it.
Pass `nightly_run_id` only to cite one specific run. The workflow then validates that run and
refuses it without falling back to a search.

Allow an hour. The first dry run with the RC gate in parts took 40 minutes, 32 of them for the
nightly. Slow or busy runners make it longer, and the workflow waits up to 90 minutes for the
nightly and for CI. A dry run never waits for a real run or cancels one.

You can also dispatch a dry run on another branch to rehearse. It then prints no command for the
real run, which works only on `main`.

Evidence never carries across commits. If `main` moves before the cut, the new head is the
candidate, and it needs its own dry run.

## Read the dry run

Confirm each of these before reading the result as a pass:

- the run's head SHA is the candidate (`gh run view <run-id> --json headSha`)
- the Preflight, Image CVE gate, E2E gate, RC gate, Nightly Regression evidence, CI evidence and
  Release jobs all passed, including every part of the RC gate and all four image scans (`api` and
  `web` on `amd64` and `arm64`)
- the Nightly Regression evidence summary names a run on the candidate with Baseline Parity, every
  part of Live Graph Regression and Restore To Scratch all `success`
- the `Determine version` step reports the expected version change and no existing tag
- the `Run gates on the version commit` step passed
- the step summary says "No version commit, tag, release, or publish was created." and prints the
  real-run command for this exact commit
- the `rc-gate-receipt-<sha>` artifact records `dry_run: true`, a `base_sha` equal to the candidate,
  `success` for every gate, and the cited nightly run, with `doc-claim-receipt.json` beside it

```bash
gh run view <run-id>
gh run download <run-id> --pattern 'rc-gate-receipt-*'
```

A dry run that fails at any step blocks the release. Read the failing job's log, fix the cause on
`main`, and dispatch a new dry run on the new head. Do not start the real cut on the strength of a
partial dry run. The appendix maps each gate to the moon task that reproduces it locally.

A job can also fail because of its machine: a download that got no answer, or a time limit on a slow
runner. If the log shows that and `main` still points at the candidate, repeat only the jobs that
failed, once the run has ended. The same goes for the real run, as long as it has pushed nothing.

```bash
gh run rerun <run-id> --failed
```

## Approval gate

Three state changes need the maintainer's explicit approval, given after the dry run passes and
named individually: the version bump commit on `main`, the version tag, and the publish run. A green
dry run is evidence for the request, not the approval. A single non-dry dispatch performs all three,
so every approval must be in hand before that dispatch. An agent may dispatch the dry run and
present its evidence, but no agent tags, publishes, or pushes to `main` on its own.

## Cut and publish

Dispatch the command the dry run's summary printed. It names the commit the dry run proved:

```bash
gh workflow run release.yml --ref main -f version=X.Y.Z -f dry_run=false -f expected_sha=<sha>
```

The real run refuses to start without `expected_sha`, or when `main` no longer points at it. If
`main` moved after the dry run, the new head needs its own dry run and approval.

Once the real run has started, others can keep merging to `main`. The landing step merges the
version commit into whatever `main` has become. Some merges still stop it, with nothing pushed:
those that touch `tools/release/`, `publish.yml` or `rc-gate.yml`, and those that edit a version pin
or a line next to one.

The real run repeats every gate on the same commit. It uses the same nightly if that is still the
latest result for the commit. Then it changes things, in this order:

1. It creates the version commit, if `VERSION` changes.
2. It pushes that commit to `main` together with the tag. Both arrive or neither does. If others
   merged while the gates ran, the version commit reaches `main` through a merge commit, and the tag
   still names the commit the gates ran on. If the landing refuses, nothing was pushed: start again
   with a dry run on the new head.
3. It creates a GitHub prerelease that is not marked latest.
4. It dispatches `publish.yml` for the tag.
5. The publish workflow runs its own checks on the tagged commit, then scans, signs, and publishes.
6. Its last job attaches the evidence files while the release is still a prerelease. Then it marks a
   final release as full and latest. A release candidate stays a prerelease.

If anything fails before that last step, the release stays a prerelease, and nobody is offered it as
the current version. **Do not create or replace the tag by hand while either workflow is running.**

## Verify the published release

Record the tag commit and compare it with the `candidate_sha` in the real run's receipt:

```bash
git fetch --tags origin
git rev-list -n 1 vX.Y.Z
gh release view vX.Y.Z --json url,isPrerelease,isDraft,tagName,targetCommitish
```

Check every published channel from the publish summary:

- the three Python packages and their checksums
- both container registries and their matching digests
- Cosign signatures and uploaded signature receipt
- Homebrew formula and AUR package
- immutable Helm chart archives and repository index
- GitHub release assets and final release body

A final release is complete only when the GitHub object is no longer a prerelease and every listed
artifact points at the recorded version. A release candidate is complete as a prerelease: its
versioned artifacts point at the recorded version, while the Homebrew tap, the AUR and the `latest`
image tag still name the last final release.

## Keep the receipts

The `rc-gate-receipt-<sha>` artifact of the real run holds the base and candidate SHAs, every gate
result, the cited Nightly Regression and CI runs, the release notes claim receipt and the doc claim
receipt. Store it together with:

- the release tag and tag commit
- image scan results, image digests, and Cosign receipt
- Python, Homebrew, AUR, and Helm package evidence
- live pull request and issue preflight time and links
- deferred work with issue links

Also record whether benchmark work passed, failed, or stayed inconclusive. An unfinished benchmark
does not hold up the release, but then the release must not claim a benchmark score.

## Check release claims

The workflow checks the generated release notes for claims without evidence before it creates the
release. A benchmark number may appear only when the benchmark manifest marks its result as citable
and the doc claim gate passes. A planned run, output on your own machine, or an older score is not
evidence.

If the check fails, correct the claim or its evidence. Do not weaken the check, or reword a refused
claim to get past it.

## Stop and rollback points

Before the cut, record the last known-good version on every channel: its tag and tag commit, GitHub
release, both image registries, PyPI packages, Homebrew formula, AUR package, Helm charts, and the
release and publish run IDs. A rollback needs named targets, not a search.

**Before the tag is pushed,** cancel the workflow and fix the problem. Nothing is public yet. The
same is true after a failed landing: read its error, then use the same version again once a dry run
on the new head passes.

**After the tag or any package is public,** do not move the tag or replace a published file. Mark a
broken GitHub release as a prerelease, pause remaining channels where possible, and fix forward with
a new patch version. Use package yanks or registry-specific withdrawal controls only for a confirmed
security or integrity problem, and record the reason in the incident and replacement release.

**To roll back a running server,** deploy the last known-good image and chart versions again. If the
new release changed stored data, restore it from a verified backup as well. Before you let people
write again, note which backup you used, when writes stopped, and whether later changes were entered
again.

## Appendix: reproduce a failing gate locally

Use these only to debug a gate the workflow failed. A local pass is not release evidence, and the
fix still has to land on `main` and pass a new dry run. Pass `--force` so moon runs the task instead
of replaying a cached result.

| Failing gate                | Reproduce with                                                                                       |
| --------------------------- | ---------------------------------------------------------------------------------------------------- |
| RC gate                     | `moon run :check --force`, or the failing project task, such as `moon run core:test --force`         |
| Gates on version commit     | `moon run trust-gates --force`, and the two gates below                                              |
| LongMemEval V2 release CI   | `moon run bench-longmemeval-v2-release-ci-test --force`                                              |
| Doc claim gate              | `moon run doc-claim-gate --force`                                                                    |
| Helm contracts              | `moon run helm-test --force`, with Helm 3 on `PATH` (the tests skip without it)                      |
| Version or pin sync         | `moon run release-version-validate -- X.Y.Z` and `moon run sync-versions-check`                      |
| Workflow contract           | `moon run release-workflow-test --force`                                                             |
| E2E gate                    | Start the fixture the `e2e-gate` job starts, then run its two forced `moon run e2e:*` commands       |
| Nightly Regression evidence | `python3 -m tools.release.nightly_evidence verify --repo hyperb1iss/sibyl --sha <sha> --run-id <id>` |
| CI evidence                 | `python3 -m tools.release.ci_evidence --repo hyperb1iss/sibyl --sha <sha>`                           |

The E2E fixture is SurrealDB (the `start-surrealdb` action), `sibyld serve` and `sibyld worker` in
`apps/api`, `moon run baseline-seed` and `moon run baseline-replay-runtime`, and a production build
of `apps/web` served with `pnpm start`. The `e2e-gate` job in the workflow lists the exact commands
and environment.
