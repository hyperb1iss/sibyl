from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Iterable
from functools import cache
from shutil import which
from typing import Any, cast

import pytest
import yaml
from packaging.requirements import Requirement
from tools.release.aur_pkgbuild import arch_depends
from tools.release.aur_pkgbuild import render_pkgbuild as render_aur_pkgbuild
from tools.release.homebrew_formula import (
    PackageArtifact,
    cli_requirements,
    pep440_version,
    render_formula,
)
from tools.release.release_notes import RELEASE_NOTES_SURFACE, validate_release_notes_claims
from tools.release.version import parse_release_version
from tools.tests.conftest import REPO_ROOT

RELEASE_TEST_DEPS = {
    "root:autonomy-gate-test",
    "root:reflection-quality-gate-test",
    "root:auth-session-gate-test",
    "root:overview-perf-gate-test",
}
PYTHON_RELEASE_PACKAGES = {
    "uv build --package sibyl-core --out-dir dist/",
    "uv build --package sibyl-dev --out-dir dist/",
    "uv build --package sibyld --out-dir dist/",
}
# Jobs that begin a publish path and must not start before the RC gate.
# Checked structurally rather than by counting a literal, because a job may
# legitimately depend on the gate plus something else, which a string count
# reads as the gate having been removed.
PUBLISH_ENTRYPOINTS_REQUIRING_RC_GATE = ("python", "docker-build")
RELEASE_WORKFLOW_REQUIRED_FRAGMENTS = (
    "No version commit, tag, release, or publish was created.",
    "uses: ./.github/workflows/rc-gate.yml",
    # Neither gate runs in any CI job, so the release is the only place they
    # are proven on the candidate.
    "moon run bench-longmemeval-v2-release-ci-test --force",
    "moon run doc-claim-gate --force",
    "doc-claim-receipt.json",
    "nightly_run_id",
    # Same-SHA nightly evidence lives in tools/release/nightly_evidence.py,
    # whose tests pin the rules. The workflow resolves it in a gate job and
    # verifies the chosen run again right before the tag.
    "python3 -m tools.release.nightly_evidence resolve",
    "python3 -m tools.release.nightly_evidence verify",
    "python3 -m tools.release.ci_evidence",
    "NIGHTLY_RUN_ID: ${{ inputs.nightly_run_id }}",
    "NIGHTLY_RUN_ID: ${{ needs.nightly-evidence.outputs.run_id }}",
    "CANDIDATE_SHA: ${{ steps.base.outputs.sha }}",
    # The workflow cuts the version itself. What replaced the precommitted-RC
    # rule is a proof rather than a refusal: the bump may only touch the pins
    # sync_versions.py generates, so the code Nightly validated at the base
    # SHA is the code being tagged. These fragments hold that proof in place.
    "--list-targets",
    "A version bump may only touch generated pins.",
    "The committed bump differs from the base by non-pin files.",
    "git status --porcelain",
    "rc-gate-receipt-${{ steps.candidate.outputs.sha }}",
    'python -m tools.release.version "$VERSION"',
    "steps.version.outputs.needs_version_commit == 'true'",
    "from: ${{ steps.version.outputs.previous_tag }}",
    "Generate AI release notes",
    "provider: anthropic",
    "version: v2.1.0",
    "model: claude-opus-5",
    "secrets.ANTHROPIC_API_KEY",
    "Prepare release notes",
    "tools.release.release_notes",
    "release-notes-claim-receipt.json",
    "steps.ai_release_notes.outputs.content",
    "Git-Iris generated empty release notes",
    "[^[:space:]]",
    'echo "::error::Git-Iris generated empty release notes; refusing to create a release."\n'
    "            exit 1",
    # The release object is born as a pre-release that is not "latest".
    # Publish promotes it once distribution actually succeeded, which
    # test_release_is_promoted_only_after_publish_succeeds pins end to end.
    "prerelease: true",
    "make_latest: false",
    "uses: ./.github/workflows/image-cve-gate.yml",
    "RELEASE_NOTES_CONTENT",
    "printf '%s\\n' \"$RELEASE_NOTES_CONTENT\"",
)
RELEASE_WORKFLOW_FORBIDDEN_FRAGMENTS = (
    'git commit -m "🔖',
    "chore(release): prepare v${{ steps.version.outputs.version }}",
    "Update version",
    "Commit version bump",
    "Build and checks passed. Ready to release.",
    "continue-on-error: true",
    "provider: openai",
    "secrets.OPENAI_API_KEY",
    "deterministic git log fallback",
    "AI-generated release notes were unavailable",
    'git rev-parse --verify --quiet "$PREVIOUS_TAG^{commit}"',
    "git log --no-merges --pretty=format:'- %s (%h)'",
    "is_prerelease",
    "cat << 'EOF' >> $GITHUB_STEP_SUMMARY",
    # The inline conclusion-only nightly check accepted a daily scheduled run
    # whose Restore To Scratch job was skipped.
    "--status success",
    'run.get("workflowName")',
    "if: ${{ !inputs.dry_run || inputs.nightly_run_id != '' }}",
)


@cache
def _tasks_named(task_id: str) -> dict[str, dict[str, Any]]:
    """Every project's task with this ID, by project."""
    moon = which("moon")
    assert moon is not None

    result = subprocess.run(  # noqa: S603
        [moon, "query", "tasks", "--id", f"^{task_id}$"],
        cwd=REPO_ROOT,
        env={**os.environ, "MOON_COLOR": "false"},
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    tasks = cast(dict[str, dict[str, Any]], json.loads(result.stdout)["tasks"])
    return {project: found[task_id] for project, found in tasks.items() if task_id in found}


def _root_task(task_id: str) -> dict[str, Any]:
    return _tasks_named(task_id)["root"]


def _is_aggregate(task: dict[str, Any]) -> bool:
    """A task that only fans out to other tasks, like check or trust-gates."""
    return task.get("command", "") in ("", "noop") and bool(task.get("deps"))


def _dep_targets(task_id: str) -> set[str]:
    """Every target a root task runs, following root aggregates it depends on."""
    targets: set[str] = set()
    pending = [task_id]
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for dep in _root_task(current)["deps"]:
            target = dep["target"]
            targets.add(target)
            project, _, dep_id = target.partition(":")
            if project == "root" and dep_id not in seen and _is_aggregate(_root_task(dep_id)):
                pending.append(dep_id)
    return targets


def _assert_fragments_present(content: str, fragments: tuple[str, ...]) -> None:
    assert [fragment for fragment in fragments if fragment not in content] == []


def _assert_fragments_absent(content: str, fragments: tuple[str, ...]) -> None:
    assert [fragment for fragment in fragments if fragment in content] == []


RELEASE_GATE_JOBS = ("image-cve-gate", "e2e-gate", "rc-gate", "nightly-evidence", "ci-evidence")
DRY_RUN_GUARD = "${{ !inputs.dry_run }}"
# The steps that stand up and tear down the production-shaped E2E fixture.
# The release copy must run exactly what CI's E2E job runs.
E2E_FIXTURE_STEPS = (
    "Install system dependencies",
    "Install Node dependencies",
    "Build frontend for E2E",
    "Start backend server",
    "Start background job worker",
    "Seed deterministic baseline fixture",
    "Replay committed baseline corpus",
    "Start frontend server",
    "Collect diagnostics on failure",
)
# Every gate docs/admin/releasing.md once asked a human to run by hand before
# a cut, and where the Release workflow now proves it on the candidate. Gates
# inside the :check closure run in the forced parts of rc-gate. The rest run as
# forced commands in a named release job, because no CI job runs them on
# every commit: the path classifier skips E2E for docs-only merges, and no
# CI job runs the last two.
MANUAL_GATES_IN_CHECK = {
    "root:sync-versions-check",
    "root:release-workflow-test",
    "root:bench-gate-test",
    "root:inventory-lint",
    "root:inventory-typecheck",
    "root:doc-claim-gate-test",
    # Also holds the Helm contract tests (helm-test is its -k helm subset).
    "root:inventory-test",
}
MANUAL_GATES_IN_RELEASE_JOBS = {
    "moon run bench-longmemeval-v2-release-ci-test --force": "release",
    "moon run doc-claim-gate --force": "release",
    "moon run e2e:test --force -- --ignore=tests/browser": "e2e-gate",
    "moon run e2e:test-browser --force": "e2e-gate",
}


def _load_workflow(name: str) -> dict[str, Any]:
    path = REPO_ROOT / ".github/workflows" / name
    return cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")))


def _release_jobs() -> dict[str, Any]:
    return cast(dict[str, Any], _load_workflow("release.yml")["jobs"])


def _job_needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _upstream_jobs(jobs: dict[str, Any], name: str) -> set[str]:
    upstream: set[str] = set()
    pending = _job_needs(jobs[name])
    while pending:
        job = pending.pop()
        if job not in upstream:
            upstream.add(job)
            pending.extend(_job_needs(jobs[job]))
    return upstream


def _steps_by_name(job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["name"]: step for step in job["steps"] if "name" in step}


def _step_names(job: dict[str, Any]) -> list[str]:
    return [step.get("name", "") for step in job["steps"]]


def _requirement_by_name(dependencies: list[str], name: str) -> Requirement:
    requirements = [Requirement(dependency) for dependency in dependencies]
    matches = [requirement for requirement in requirements if requirement.name == name]
    assert len(matches) == 1
    return matches[0]


def test_root_check_covers_release_test_matrix() -> None:
    deps = _dep_targets("check")

    assert deps >= RELEASE_TEST_DEPS
    assert "root:release-workflow-test" in deps


def test_root_test_covers_release_test_matrix() -> None:
    deps = _dep_targets("test")

    assert deps >= RELEASE_TEST_DEPS
    assert "root:release-workflow-test" in deps


def test_release_workflow_validates_before_tag_or_publish() -> None:
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    candidate_index = workflow.index("Record candidate SHA")
    version_gates_index = workflow.index("Run gates on the version commit")
    nightly_index = workflow.index("Validate same-SHA Nightly Regression")
    assert candidate_index < workflow.index('git tag -a "v${{ steps.version.outputs.version }}"')
    assert candidate_index < workflow.index("gh workflow run publish.yml")
    assert version_gates_index < workflow.index(
        'git tag -a "v${{ steps.version.outputs.version }}"'
    )
    assert version_gates_index < workflow.index("gh workflow run publish.yml")
    assert nightly_index < workflow.index('git tag -a "v${{ steps.version.outputs.version }}"')
    assert nightly_index < workflow.index("gh workflow run publish.yml")
    _assert_fragments_present(workflow, RELEASE_WORKFLOW_REQUIRED_FRAGMENTS)
    _assert_fragments_absent(workflow, RELEASE_WORKFLOW_FORBIDDEN_FRAGMENTS)


def test_release_job_waits_for_every_gate_job() -> None:
    jobs = _release_jobs()

    assert set(_job_needs(jobs["release"])) == set(RELEASE_GATE_JOBS)
    for name in RELEASE_GATE_JOBS:
        assert _job_needs(jobs[name]) == ["preflight"], name


def test_real_cut_refuses_any_ref_but_main() -> None:
    # A real cut pushes its version commit to the ref it runs on and tags it,
    # so a non-dry dispatch from a feature branch would publish that branch.
    preflight = _release_jobs()["preflight"]
    guard = _steps_by_name(preflight)["△ Refuse a real cut outside main"]

    assert guard["if"] == "${{ !inputs.dry_run && github.ref != 'refs/heads/main' }}"
    assert "exit 1" in guard["run"]
    assert preflight["permissions"] == {}


def test_dry_run_proves_the_release_notes_key() -> None:
    # The release notes step runs only on a real cut, so without this probe a
    # dead key or a retired model surfaces after every gate has passed.
    jobs = _release_jobs()
    probe = _steps_by_name(jobs["preflight"])["△ Verify the release notes key"]
    notes = _steps_by_name(jobs["release"])["◈ Generate AI release notes"]

    assert "if" not in probe
    assert probe["env"] == {
        "ANTHROPIC_API_KEY": notes["with"]["api-key"],
        "RELEASE_NOTES_MODEL": notes["with"]["model"],
    }
    assert "https://api.anthropic.com/v1/models/$RELEASE_NOTES_MODEL" in probe["run"]
    assert probe["run"].count("exit 1") == len(("empty", "refused"))


def test_real_cut_releases_only_the_commit_its_dry_run_proved() -> None:
    # gh workflow run --ref main takes main's head at dispatch time, so the
    # approval is pinned to a SHA and a moved main is refused, not released.
    workflow = _load_workflow("release.yml")
    # PyYAML reads the bare `on:` key as the boolean True.
    inputs = cast("dict[Any, Any]", workflow)[True]["workflow_dispatch"]["inputs"]
    pin = _steps_by_name(workflow["jobs"]["preflight"])["△ Pin the approved commit"]

    assert inputs["expected_sha"]["default"] == ""
    assert pin["env"] == {
        "DRY_RUN": "${{ inputs.dry_run }}",
        "EXPECTED_SHA": "${{ inputs.expected_sha }}",
    }
    assert '[[ "$DRY_RUN" != "true" && -z "$EXPECTED_SHA" ]]' in pin["run"]
    assert '[[ -n "$EXPECTED_SHA" && "$EXPECTED_SHA" != "$GITHUB_SHA" ]]' in pin["run"]
    assert pin["run"].count("exit 1") == len(("missing", "mismatched"))

    summary = _steps_by_name(workflow["jobs"]["release"])["► Summary"]["run"]
    assert "-f dry_run=false -f expected_sha=${{ steps.base.outputs.sha }}" in summary
    # The printed command dispatches on main, so only a dry run of main prints it.
    assert '[[ "$GITHUB_REF" == "refs/heads/main" ]]' in summary


def test_dry_run_never_changes_remote_release_state() -> None:
    jobs = _release_jobs()
    remote_effects: list[str] = []
    for step in jobs["release"]["steps"]:
        script = str(step.get("run", ""))
        uses = str(step.get("uses", ""))
        if (
            "git push" in script
            or "git tag -a" in script
            or "tools.release.land_release" in script
            or "gh workflow run publish.yml" in script
            or uses.startswith("softprops/action-gh-release")
        ):
            remote_effects.append(step["name"])
            assert step.get("if") == DRY_RUN_GUARD, step["name"]

    assert remote_effects == [
        "◆ Create and push tag",
        "◆ Create GitHub Release",
        "◇ Trigger publish",
    ]
    for name, job in jobs.items():
        if name == "release":
            continue
        for step in job.get("steps", []):
            script = str(step.get("run", ""))
            assert "git push" not in script, name
            assert "git tag -a" not in script, name
            assert "land_release" not in script, name
            assert "gh workflow run publish" not in script, name


def test_release_lands_on_a_moved_main_through_the_guarded_merge() -> None:
    # Other work merges to main during the gate window. A bare push of the
    # release commit as main's head was rejected then, losing the whole cut.
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    land = _steps_by_name(_release_jobs()["release"])["◆ Create and push tag"]

    assert land["id"] == "land"
    assert land["env"]["BASE_SHA"] == "${{ steps.base.outputs.sha }}"
    script = land["run"]
    assert script.index("git tag -a") < script.index("python3 -m tools.release.land_release")
    assert "--guard tools/release/" in script
    # Trigger publish runs publish.yml from main's head, not from the tag, and
    # with it every workflow that a job of it calls.
    assert "gh workflow run publish.yml -f tag=" in workflow
    assert "--guard .github/workflows/publish.yml" in script
    called = {
        job["uses"] for job in _load_workflow("publish.yml")["jobs"].values() if "uses" in job
    }
    assert called == {"./.github/workflows/rc-gate.yml"}
    for path in called:
        assert f"--guard {path.removeprefix('./')} " in script
    assert '--github-output "$GITHUB_OUTPUT"' in script
    assert "git push origin HEAD:" not in workflow
    summary = _steps_by_name(_release_jobs()["release"])["► Summary"]["run"]
    assert "${{ steps.land.outputs.mode }}" in summary


def test_ci_on_main_never_cancels_a_release_candidates_evidence() -> None:
    # The release cites the CI run on its exact commit. In one shared group a
    # later merge cancels it, running or pending, and the cut has no evidence.
    concurrency = _load_workflow("ci.yml")["concurrency"]

    assert concurrency["group"] == (
        "${{ github.workflow }}-"
        "${{ github.event_name == 'pull_request' && github.ref || github.sha }}"
    )
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_dry_runs_never_share_the_real_cut_concurrency_group() -> None:
    # In one shared group a dry run, as the newest pending run, would cancel a
    # real cut that was waiting its turn.
    concurrency = _load_workflow("release.yml")["concurrency"]

    assert concurrency["group"] == (
        "${{ inputs.dry_run && format('release-dry-run-{0}', github.run_id) || 'release' }}"
    )
    assert concurrency["cancel-in-progress"] is False


def test_only_the_release_job_can_write() -> None:
    workflow = _load_workflow("release.yml")
    jobs = workflow["jobs"]

    assert workflow["permissions"] == {"contents": "read"}
    assert jobs["release"]["permissions"] == {"actions": "write", "contents": "write"}
    assert jobs["e2e-gate"]["permissions"] == {"contents": "read"}
    # Dispatching Nightly Regression needs actions: write and nothing more.
    assert jobs["nightly-evidence"]["permissions"] == {"actions": "write", "contents": "read"}
    assert jobs["ci-evidence"]["permissions"] == {"actions": "read", "contents": "read"}


def test_every_release_checkout_is_the_dispatched_commit() -> None:
    for name in ("e2e-gate", "nightly-evidence", "ci-evidence", "release"):
        checkouts = [
            step
            for step in _release_jobs()[name]["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        assert len(checkouts) == 1, name
        assert checkouts[0]["with"]["ref"] == "${{ github.sha }}", name

    base = _steps_by_name(_release_jobs()["release"])["△ Record validated base SHA"]["run"]
    assert '"$base_sha" != "$GITHUB_SHA"' in base


def test_release_e2e_gate_mirrors_the_ci_fixture() -> None:
    ci = _load_workflow("ci.yml")
    ci_job = ci["jobs"]["e2e"]
    release_job = _release_jobs()["e2e-gate"]
    ci_steps = _steps_by_name(ci_job)
    release_steps = _steps_by_name(release_job)

    release_env = {**_load_workflow("release.yml")["env"], **release_job["env"]}
    assert release_env == {**ci["env"], **ci_job["env"]}
    # ci.yml runs steps as bash with pipefail; the copy must fail the same way.
    assert release_job["defaults"] == ci["defaults"]
    for name in E2E_FIXTURE_STEPS:
        assert release_steps[name].get("run") == ci_steps[name].get("run"), name
        assert release_steps[name].get("if") == ci_steps[name].get("if"), name
    fixture_order = [name for name in _step_names(release_job) if name in E2E_FIXTURE_STEPS]
    assert fixture_order == [name for name in _step_names(ci_job) if name in E2E_FIXTURE_STEPS]

    surreal = "./.github/actions/start-surrealdb"
    assert [step.get("uses") for step in release_job["steps"]].count(surreal) == 1
    assert [step.get("uses") for step in ci_job["steps"]].count(surreal) == 1

    # The suites are CI's, forced. No moon output cache is restored, so a pass
    # recorded on another commit can never replay here.
    release_tests = release_steps["Run e2e tests"]
    ci_tests = ci_steps["Run e2e tests"]
    assert release_tests["env"] == ci_tests["env"]
    assert release_tests["run"].replace(" --force", "") == ci_tests["run"]
    assert release_tests["run"].count(" --force") == len(("e2e:test", "e2e:test-browser"))
    assert not [
        step
        for step in release_job["steps"]
        if ".moon/cache" in str(step.get("with", {}).get("path", ""))
    ]


def _checks_run_by(targets: Iterable[str]) -> set[str]:
    """Follow each target through the tasks that only fan out, to what runs."""
    runs: set[str] = set()
    pending = list(targets)
    seen: set[str] = set()
    while pending:
        target = pending.pop()
        if target in seen:
            continue
        seen.add(target)
        project, _, task_id = target.rpartition(":")
        task = _tasks_named(task_id)[project or "root"]
        if _is_aggregate(task):
            pending.extend(dep["target"] for dep in task["deps"])
        else:
            runs.add(f"{project or 'root'}:{task_id}")
    return runs


def _rc_gate_parts() -> list[dict[str, str]]:
    job = _load_workflow("rc-gate.yml")["jobs"]["check"]
    return cast(list[dict[str, str]], job["strategy"]["matrix"]["include"])


def _moon_targets(command: str) -> list[str]:
    options, _, _ = command.partition(" -- ")
    assert options.startswith("moon run ")
    return [word for word in options.split()[2:] if not word.startswith("--")]


def test_rc_gate_parts_together_run_everything_in_check() -> None:
    in_parts = _checks_run_by(
        target for part in _rc_gate_parts() for target in _moon_targets(part["command"])
    )

    assert in_parts == _checks_run_by(f"{project}:check" for project in _tasks_named("check"))


def test_rc_gate_shards_together_run_every_test() -> None:
    shards: dict[str, list[str]] = {}
    for part in _rc_gate_parts():
        # Only a sharded part may leave tests out, and moon passes what
        # follows `--` on to pytest.
        _, _, arguments = part["command"].partition(" -- ")
        if "shard" not in part:
            assert arguments == "", part
            continue
        assert arguments == '-p sibyl_core.pytest_shard --shard "$SHARD" $PARALLEL', part
        (target,) = _moon_targets(part["command"])
        assert part["part"] == f"{target.partition(':')[0]} {part['shard']}"
        shards.setdefault(target, []).append(part["shard"])

    assert set(shards) == {"api:test", "core:test"}
    for slices in shards.values():
        assert slices == [f"{index}/{len(slices)}" for index in range(1, len(slices) + 1)]


def test_rc_gate_forces_every_part_on_the_ref_its_caller_names() -> None:
    job = _load_workflow("rc-gate.yml")["jobs"]["check"]
    steps = _steps_by_name(job)
    release = _release_jobs()["rc-gate"]
    publish = _load_workflow("publish.yml")["jobs"]["rc-gate"]

    # No cache is restored either, so a pass from another commit cannot replay.
    assert all(" --force" in part["command"] for part in _rc_gate_parts())
    assert not [step for step in job["steps"] if "cache@" in str(step.get("uses", ""))]
    assert steps["◇ Run ${{ matrix.part }}"]["run"] == "${{ matrix.command }}"
    assert steps["◇ Run ${{ matrix.part }}"]["env"]["SHARD"] == "${{ matrix.shard }}"
    # These say how the tests are spread over a runner, and leave none out.
    assert job["env"] == {"PARALLEL": "-n logical --dist worksteal"}
    assert job["strategy"]["fail-fast"] is False

    assert steps["◆ Checkout"]["with"]["ref"] == "${{ inputs.ref }}"
    assert release["uses"] == publish["uses"] == "./.github/workflows/rc-gate.yml"
    assert release["with"] == {"ref": "${{ github.sha }}"}
    assert publish["with"] == {"ref": "${{ inputs.tag }}"}
    for caller in (release, publish):
        assert caller["permissions"] == {"contents": "read"}
        assert "if" not in caller


def test_gates_on_the_version_commit_are_forced() -> None:
    release = _release_jobs()["release"]
    names = _step_names(release)

    script = _steps_by_name(release)["◇ Run gates on the version commit"]["run"]
    moon_lines = [line.strip() for line in script.splitlines() if "moon run " in line]
    assert moon_lines == [
        "moon run trust-gates --force",
        "moon run bench-longmemeval-v2-release-ci-test --force",
        "moon run doc-claim-gate --force",
    ]
    # doc-claim-gate rewrites a tracked receipt, so it must run after the
    # version commit exists or the pin-only proof would see a smuggled file.
    assert names.index("◇ Validate the bump changed only pins") < names.index(
        "◇ Run gates on the version commit"
    )


def test_release_checks_install_the_helm_that_ci_pins() -> None:
    # The Helm contracts inside :check skip themselves without a helm binary.
    ci_helm = next(
        step
        for step in _load_workflow("ci.yml")["jobs"]["helm"]["steps"]
        if str(step.get("uses", "")).startswith("azure/setup-helm@")
    )
    for job, gates in (
        (_release_jobs()["release"], "◇ Run gates on the version commit"),
        (_load_workflow("rc-gate.yml")["jobs"]["check"], "◇ Run ${{ matrix.part }}"),
    ):
        helm = _steps_by_name(job)["◇ Setup Helm"]
        assert helm["uses"] == ci_helm["uses"]
        assert helm["with"]["version"] == ci_helm["with"]["version"]
        assert _step_names(job).index("◇ Setup Helm") < _step_names(job).index(gates)


def test_every_former_manual_release_gate_is_proven_by_the_workflow() -> None:
    assert _dep_targets("check") >= MANUAL_GATES_IN_CHECK

    inventory = _root_task("inventory-test")
    helm = _root_task("helm-test")
    assert "tools/tests/test_runtime_surface.py" in inventory["args"]
    assert "tools/tests/test_runtime_surface.py" in helm["args"]

    jobs = _release_jobs()
    for command, job_name in MANUAL_GATES_IN_RELEASE_JOBS.items():
        scripts = "\n".join(str(step.get("run", "")) for step in jobs[job_name]["steps"])
        assert command in scripts, (command, job_name)


def test_nightly_evidence_job_resolves_on_the_dispatched_commit() -> None:
    job = _release_jobs()["nightly-evidence"]
    step = _steps_by_name(job)["◇ Find or dispatch same-SHA Nightly Regression"]
    script = step["run"]

    assert '--sha "$GITHUB_SHA"' in script
    assert '--ref "$GITHUB_REF"' in script
    assert '--run-id "$NIGHTLY_RUN_ID"' in script
    assert step["env"]["NIGHTLY_RUN_ID"] == "${{ inputs.nightly_run_id }}"
    assert job["outputs"]["run_id"] == "${{ steps.nightly.outputs.run_id }}"
    assert job["outputs"]["source"] == "${{ steps.nightly.outputs.source }}"

    # A part of the nightly can wait for a machine as long as it runs. The script
    # allows for both and gives up before the job timeout, so a stuck nightly
    # fails with a message instead of a kill.
    match = re.search(r"--timeout-minutes (\d+)", script)
    assert match is not None
    script_timeout = int(match.group(1))
    nightly_jobs = _load_workflow("nightly-regression.yml")["jobs"].values()
    assert script_timeout >= 2 * max(int(nightly["timeout-minutes"]) for nightly in nightly_jobs)
    assert script_timeout < int(job["timeout-minutes"])


def test_release_receipt_records_every_gate() -> None:
    steps = _steps_by_name(_release_jobs()["release"])
    receipt = steps["◇ Record RC gate receipt"]

    assert receipt["if"] == "always()"
    for key in (
        "base_sha",
        "candidate_sha",
        "dry_run",
        "image_cve_gate_result",
        "e2e_gate_result",
        "ci_run_url",
        "rc_gate_result",
        "version_gates_commands",
        "version_gates_conclusion",
        "nightly_run_id",
        "nightly_url",
        "nightly_event",
        "nightly_source",
        "nightly_conclusion",
    ):
        assert f'"{key}"' in receipt["run"], key
    assert (
        "cp benchmarks/results/ai-memory/doc-claim-receipt.json"
        in (steps["◇ Run gates on the version commit"]["run"])
    )
    assert steps["► Upload RC gate receipt"]["with"]["path"] == ".moon/cache/release/*.json"


def test_nightly_regression_uploads_candidate_sha_receipts() -> None:
    workflow = (REPO_ROOT / ".github/workflows/nightly-regression.yml").read_text(encoding="utf-8")

    assert "baseline-parity-receipt-${{ github.sha }}" in workflow
    assert "live-graph-receipt-${{ matrix.part }}-${{ github.sha }}" in workflow
    assert "restore-to-scratch-receipt-${{ github.sha }}" in workflow
    assert "backup-restore-gate-receipt-${{ github.sha }}" in workflow
    assert "candidate_sha=${GITHUB_SHA}" in workflow
    assert "run_id=${GITHUB_RUN_ID}" in workflow
    assert '- cron: "0 10 * * 1"' in workflow
    assert "Run backup restore-to-scratch gate" in workflow
    assert "moon run backup-restore-gate" in workflow


def test_nightly_live_parts_together_run_every_live_test() -> None:
    job = _load_workflow("nightly-regression.yml")["jobs"]["live-graph"]
    parts = job["strategy"]["matrix"]["include"]
    shards: dict[str, list[str]] = {}
    for entry in parts:
        shards.setdefault(entry["project"], []).append(entry["shard"])

    assert set(shards) == {"api", "core"}
    for slices in shards.values():
        assert slices == [f"{index}/{len(slices)}" for index in range(1, len(slices) + 1)]
    # Each part uploads a receipt under its own name.
    assert len({entry["part"] for entry in parts}) == len(parts)
    step = _steps_by_name(job)["Run live graph regression suite"]
    assert step["run"] == "moon run ${{ matrix.project }}:test-live"
    assert step["env"]["PYTEST_ADDOPTS"] == (
        "-p sibyl_core.pytest_shard --shard ${{ matrix.shard }}"
    )


def test_nightly_live_tests_have_at_least_as_many_parts_as_in_ci() -> None:
    # Both run the live tests, and the nightly runs them on both engines. The
    # 1.8.0 dry run failed because only ci.yml had been split further.
    nightly = _load_workflow("nightly-regression.yml")["jobs"]["live-graph"]
    in_ci = _load_workflow("ci.yml")["jobs"]["live-ingestion"]
    parts = Counter(entry["project"] for entry in nightly["strategy"]["matrix"]["include"])
    for task, count in Counter(
        entry["task"] for entry in in_ci["strategy"]["matrix"]["include"] if entry["shard"] != "1/1"
    ).items():
        assert parts[task.removesuffix(":test-live")] >= count > 1, task


def _publish_workflow() -> str:
    return (REPO_ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")


def test_image_cve_gate_is_shared_by_every_caller() -> None:
    # Two HIGH advisories reached v1.2.1 because the only image scan ran in
    # publish, after release had already created the tag and the release
    # object. The gate now runs in three places, and the whole value of that
    # depends on the three asking the same question, so the configuration
    # lives in one composite action and every caller delegates to it.
    action = (REPO_ROOT / ".github/actions/trivy-image-gate/action.yml").read_text(encoding="utf-8")

    # An exact Trivy action release, whichever one Dependabot last moved the
    # gate to; a version literal here fails every such bump.
    assert re.search(r"uses: aquasecurity/trivy-action@v\d+\.\d+\.\d+\n", action)
    assert "format: cyclonedx" in action
    assert "severity: HIGH,CRITICAL" in action
    assert 'exit-code: "1"' in action
    assert "vuln-type: os,library" in action
    assert "ignore-unfixed: true" in action
    # Every Trivy step scans for vulnerabilities only. Left unset, Trivy also
    # runs its secret scanner, and the gate then fails on sample credentials
    # in third-party packages rather than on an advisory.
    trivy_steps = action.count("uses: aquasecurity/trivy-action@")
    assert trivy_steps
    assert action.count("scanners: vuln") == trivy_steps
    # Trivy reads a .trivyignore from the working directory unless told
    # otherwise, so the suppression file is named explicitly. Without this an
    # untracked file could silence every gate with nobody accountable.
    assert "trivyignores: .trivyignore" in action
    assert (REPO_ROOT / ".trivyignore").is_file()

    reusable = (REPO_ROOT / ".github/workflows/image-cve-gate.yml").read_text(encoding="utf-8")

    assert "uses: ./.github/actions/trivy-image-gate" in reusable
    assert "workflow_call:" in reusable
    # Built into the local daemon, never pushed, so the gate needs no registry
    # credentials and is safe to run on a pull request from a fork.
    assert "load: true" in reusable
    assert "push: false" in reusable
    assert "fromJSON(inputs.images)" in reusable
    assert "fromJSON(inputs.platforms)" in reusable

    release = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    # The release job may not begin until the gate is green, which is the
    # single property that stops a scan verdict from postdating a release.
    assert "uses: ./.github/workflows/image-cve-gate.yml" in release
    assert "image-cve-gate" in _job_needs(_release_jobs()["release"])
    # Publish ships both architectures, so the pre-tag gate covers both.
    assert 'platforms: \'["amd64", "arm64"]\'' in release
    assert 'images: \'["api", "web"]\'' in release

    ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "uses: ./.github/workflows/image-cve-gate.yml" in ci
    assert "images: ${{ needs.changes.outputs.image_scan_matrix }}" in ci
    # Adding a suppression must run the scan it would suppress.
    assert ".trivyignore" in ci


def test_ci_e2e_build_is_materialized_and_frontend_readiness_fails_closed() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["e2e"]["steps"]
    steps_by_name = {step.get("name"): step for step in steps}

    web_tasks = yaml.safe_load((REPO_ROOT / "apps/web/moon.yml").read_text(encoding="utf-8"))
    assert web_tasks["tasks"]["build"]["options"]["cache"] is False

    build_script = steps_by_name["Build frontend for E2E"]["run"]
    assert "moon run web:build" in build_script
    assert "test -f apps/web/.next/BUILD_ID" in build_script

    start_script = steps_by_name["Start frontend server"]["run"]
    assert "web_pid=$!" in start_script
    assert 'kill -0 "$web_pid"' in start_script
    assert "cat /tmp/sibyl-web.log\n    exit 1" in start_script
    assert start_script.rstrip().endswith("curl -fsS http://localhost:3337 > /dev/null")


def test_release_is_promoted_only_after_publish_succeeds() -> None:
    # A release object created before distribution is a claim the pipeline has
    # not yet earned. Release creates the version as a pre-release that is not
    # "latest"; only the final publish job, which runs after the images are
    # scanned, signed and pushed and every package has shipped, promotes it.
    release = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    assert "prerelease: true" in release
    assert "make_latest: false" in release

    publish = _publish_workflow()

    assert "needs: [python, homebrew, aur, docker-sign, helm-publish]" in publish

    # Order is the property, not coexistence. action-gh-release updates
    # release metadata before it uploads assets, and its post-upload finalize
    # step returns immediately for a non-draft release, so a single call that
    # both promotes and uploads promotes first. A failed upload would then
    # leave a full, latest release with assets missing. Promotion therefore
    # has to be its own final step that carries no files at all.
    steps = cast(
        "list[dict[str, Any]]",
        yaml.safe_load(publish)["jobs"]["release"]["steps"],
    )
    gh_release_steps = [
        (index, step)
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("softprops/action-gh-release")
    ]
    # Exactly two: one that attaches evidence, one that promotes. A third
    # would mean another release mutation nobody accounted for.
    expected_release_mutations = 2
    assert len(gh_release_steps) == expected_release_mutations

    (upload_index, upload_step), (promote_index, promote_step) = gh_release_steps
    upload_with = upload_step.get("with", {})
    promote_with = promote_step.get("with", {})

    # The step carrying assets must leave the pre-release status untouched.
    assert upload_with.get("files")
    assert upload_with.get("prerelease") is True
    assert upload_with.get("make_latest") is False

    # The promoting step must carry nothing that can fail after the flip.
    assert "files" not in promote_with
    assert promote_with.get("prerelease") is False
    assert promote_with.get("make_latest") is True
    assert promote_index > upload_index

    # Nothing may run after promotion, so a late failure cannot strand a
    # release that already presents itself as current.
    assert promote_index == len(steps) - 1


def test_published_images_can_name_their_own_version() -> None:
    # A published API image reported version 0.0.0 and commit "unknown" in
    # production: the Dockerfile copied VERSION into the builder stage only,
    # and the build passed no build-args at all. Clients compare their
    # version against the server's to detect drift, so an image that cannot
    # name itself makes that check meaningless.
    workflow = _publish_workflow()
    build_args = yaml.safe_load(workflow)["jobs"]["docker-build"]["steps"]
    build_step = next(step for step in build_args if step.get("id") == "build")
    declared = build_step["with"]["build-args"]

    assert "SIBYL_VERSION=${{ steps.version.outputs.version }}" in declared
    assert "SIBYL_GIT_COMMIT=${{ steps.version.outputs.commit }}" in declared
    # github.sha is the triggering commit, not necessarily the checked-out
    # tag, so it must not stand in for the built commit.
    assert "SIBYL_GIT_COMMIT=${{ github.sha }}" not in declared

    dockerfile = (REPO_ROOT / "apps/api/Dockerfile").read_text(encoding="utf-8")
    runtime_stage = dockerfile.split("AS runtime", 1)[1]
    assert "COPY --chown=sibyl:sibyl VERSION /app/VERSION" in runtime_stage
    for arg in ("SIBYL_VERSION", "SIBYL_GIT_COMMIT", "SIBYL_GIT_DIRTY"):
        assert f"ARG {arg}" in runtime_stage, f"{arg} must be declared in the runtime stage"
        assert f"{arg}=${{{arg}}}" in runtime_stage, f"{arg} must be promoted to ENV"


def test_publish_workflow_gates_direct_dispatches_before_artifacts() -> None:
    workflow = _publish_workflow()

    assert "rc-gate:" in workflow
    assert "homebrew:" in workflow
    assert "aur:" in workflow
    assert "moon run python-package-build" in workflow
    jobs = yaml.safe_load(workflow)["jobs"]
    for job_name in PUBLISH_ENTRYPOINTS_REQUIRING_RC_GATE:
        needs = jobs[job_name]["needs"]
        needs = [needs] if isinstance(needs, str) else needs
        assert "rc-gate" in needs, f"{job_name} must not start before the RC gate"

    # Nothing may be published before it has been scanned. The scan used to
    # run after the merge had already pushed a public, immutable tag, which
    # is how a high-severity advisory reached two tagged releases while only
    # withholding signing and the chart.
    assert "docker-build" in jobs["docker-security"]["needs"]
    assert "docker-security" in jobs["docker-merge"]["needs"]
    assert "docker-merge" in jobs["docker-sign"]["needs"]
    assert "docker-security" in jobs["python"]["needs"]

    assert workflow.index("rc-gate:") < workflow.index("moon run python-package-build")
    assert workflow.index("rc-gate:") < workflow.index("Docker: ${{ matrix.image }}")
    assert "id-token: write" in workflow
    assert "uv tool install sibyld" not in workflow


def test_publish_workflow_uploads_python_homebrew_and_aur_artifacts() -> None:
    workflow = _publish_workflow()

    assert "Upload Python distribution artifacts" in workflow
    assert "sibyl-python-${{ inputs.tag }}" in workflow
    assert "path: dist/*" in workflow
    assert "tools/release/homebrew_formula.py" in workflow
    assert "tools/release/aur_pkgbuild.py" in workflow
    assert "hyperb1iss/homebrew-tap" in workflow
    assert "HOMEBREW_TAP_TOKEN" in workflow
    assert all(
        fragment in workflow
        for fragment in (
            "Upload Homebrew formula artifact",
            "Verify Homebrew tap token",
            "::error::HOMEBREW_TAP_TOKEN is not configured",
            "exit 1",
        )
    )
    assert "gh api repos/hyperb1iss/homebrew-tap --jq '.permissions.push // false'" in workflow
    assert "HOMEBREW_TAP_TOKEN cannot authenticate" in workflow
    assert "HOMEBREW_TAP_TOKEN cannot push to hyperb1iss/homebrew-tap" in workflow
    assert "persist-credentials: true" in workflow
    # The AUR deploy action is held to a full commit, whichever one Dependabot
    # last moved the workflow to; naming the commit here fails every such bump.
    assert re.search(r"uses: KSXGitHub/github-actions-deploy-aur@[0-9a-f]{40}\b", workflow)
    assert all(
        fragment in workflow
        for fragment in (
            "Check AUR package version",
            "https://aur.archlinux.org/rpc/?v=5&type=info&arg[]=sibyl",
            "steps.aur_state.outputs.publish == 'true'",
            "Upload AUR PKGBUILD artifact",
            "sibyl-aur-${{ steps.version.outputs.version }}",
        )
    )
    assert "# v4.2.0" in workflow
    assert "AUR_SSH_KEY" in workflow
    assert workflow.index("gh-action-pypi-publish") < workflow.index("homebrew_formula.py")
    assert workflow.index("gh-action-pypi-publish") < workflow.index("aur_pkgbuild.py")


def test_release_candidate_moves_no_channel_default() -> None:
    # A candidate is installable by version on every channel and is nobody's
    # current release. With one path for every version, a candidate replaced
    # the tap formula, the latest image tag and the release marked latest.
    workflow = cast("dict[str, Any]", yaml.safe_load(_publish_workflow()))
    jobs = workflow["jobs"]
    held = "env.RELEASE_CANDIDATE != 'true'"
    shell_gate = 'if [[ "$RELEASE_CANDIDATE" != "true" ]]; then'

    # A final tag has no hyphen, so a suffix nobody planned for (rc1, beta.1)
    # is held back like a candidate instead of being published as current.
    assert workflow["env"]["RELEASE_CANDIDATE"] == "${{ contains(inputs.tag, '-') }}"

    for job, step, condition in (
        ("homebrew", "► Commit tap update", f"${{{{ {held} }}}}"),
        (
            "aur",
            "► Publish to AUR",
            f"${{{{ steps.aur_state.outputs.publish == 'true' && {held} }}}}",
        ),
        ("release", "◆ Promote release to latest", f"${{{{ {held} }}}}"),
    ):
        assert _steps_by_name(jobs[job])[step]["if"] == condition, step

    # The formula and the PKGBUILD are release evidence for a candidate too,
    # so their jobs run and only the pushes are held back.
    assert jobs["homebrew"]["if"] == "${{ !inputs.dry_run }}"
    assert jobs["aur"]["if"] == "${{ !inputs.dry_run }}"

    merge = _steps_by_name(jobs["docker-merge"])["► Create manifest list"]["run"]
    assert 'tags=(-t "${repo}:${VERSION}")' in merge
    assert f'{shell_gate}\n    tags+=(-t "${{repo}}:latest")\n  fi' in merge
    assert merge.count(":latest") == 1

    body = _steps_by_name(jobs["release"])["◇ Prepare release body"]["run"]
    gate = body.index(shell_gate)
    tap = body.index("brew install hyperb1iss/tap/sibyl")
    aur = body.index("paru -S sibyl")
    # The gate has to be shell, not text inside a heredoc: the heredoc before
    # it is closed, and the one it guards closes right before its `fi`.
    assert body[:gate].endswith("EOF\n")
    assert gate < tap < aur < body.index("EOF\nfi\n", aur)


def test_publish_workflow_keeps_install_instructions_current() -> None:
    workflow = _publish_workflow()

    assert "install.sh | sh -s -- --version ${{ steps.version.outputs.version }}" in workflow
    assert (
        "install.sh | sh -s -- --remote --version ${{ steps.version.outputs.version }}" in workflow
    )
    assert "paru -S sibyl" in workflow


def test_publish_workflow_attaches_docker_and_release_evidence() -> None:
    workflow = _publish_workflow()

    assert "needs: [python, homebrew, aur, docker-sign, helm-publish]" in workflow
    assert "docker-security:" in workflow
    assert "fail-fast: false" in workflow
    assert "docker-sign:" in workflow
    # The Trivy configuration itself moved into the shared composite action,
    # so publish is checked for delegating to it rather than for inlining it.
    # test_image_cve_gate_is_shared_by_every_caller owns the configuration.
    assert "uses: ./.github/actions/trivy-image-gate" in workflow
    # Signing must use a released installer, whichever one Dependabot last
    # moved the workflow to; a version literal here fails every such bump.
    assert re.search(r"uses: sigstore/cosign-installer@v\d+\.\d+\.\d+\n", workflow)
    assert "cosign sign --yes" in workflow
    assert "Upload Cosign receipt" in workflow
    assert "Download Python distributions" in workflow
    assert "Download Homebrew formula" in workflow
    assert "Download AUR PKGBUILD" in workflow
    assert "Download image evidence" in workflow
    assert "Prepare release evidence assets" in workflow
    assert "pattern: sibyl-*-${{ steps.version.outputs.version }}-*" in workflow
    assert "find release-evidence/images -type f" in workflow
    assert "release-evidence/python" in workflow
    assert "release-evidence/homebrew" in workflow
    assert "release-evidence/aur" in workflow
    assert "sibyl-homebrew-${version}.rb" in workflow
    assert "sibyl-${version}-PKGBUILD" in workflow
    assert "sibyl-${version}-checksums.txt" in workflow
    assert "Prepare release body" in workflow
    assert "body_path: release-body.md" in workflow
    assert "append_body:" not in workflow
    assert "release-assets/*" in workflow
    assert "fail_on_unmatched_files: true" in workflow


def test_publish_workflow_dual_publishes_identical_signed_images() -> None:
    workflow = _publish_workflow()

    assert "registry-preflight:" in workflow
    assert "DOCKERHUB_USERNAME" in workflow
    assert "DOCKERHUB_TOKEN" in workflow
    assert "hub.docker.com/v2/repositories/${DOCKERHUB_NAMESPACE}/sibyl-${image}" in workflow
    assert "needs: [rc-gate, registry-preflight]" in workflow
    assert "GHCR_REPO" in workflow
    assert "DOCKERHUB_REPO" in workflow
    assert 'type=image,"name=${{ env.GHCR_REGISTRY }}' in workflow
    assert 'test "$ghcr_digest" = "$dockerhub_digest"' in workflow
    assert workflow.count('cosign sign --yes "$ghcr_ref"') == 1
    assert workflow.count('cosign sign --yes "$dockerhub_ref"') == 1
    assert '"schema_version": "sibyl-cosign-receipt-v2"' in workflow
    assert '"signed_images": [' in workflow
    assert workflow.count("Upload Cosign receipt") == 1


def test_publish_workflow_packages_and_publishes_immutable_helm_charts() -> None:
    workflow = _publish_workflow()

    assert "helm-package:" in workflow
    assert "helm-publish:" in workflow
    # An exact release of the setup action, not a floating tag and not a
    # version named here, which would fail every Dependabot bump of it.
    assert re.search(r"uses: azure/setup-helm@v\d+\.\d+\.\d+\n", workflow)
    assert "version: v3.20.2" in workflow
    assert "helm dependency list charts/surrealdb" in workflow
    assert "helm package charts/sibyl" in workflow
    assert "helm package charts/surrealdb" in workflow
    assert "Refusing to replace immutable chart" in workflow
    assert "same_chart_contents" in workflow
    assert "helm repo index new-packages" in workflow
    assert "--merge helm-repo/index.yaml" in workflow
    assert "https://raw.githubusercontent.com/hyperb1iss/sibyl/gh-pages" in workflow
    assert "git -C helm-repo push origin HEAD:gh-pages" in workflow
    assert "sibyl-helm-${{ inputs.tag }}" in workflow
    assert "Download Helm charts" in workflow
    assert "-name '*.tgz'" in workflow


def test_helm_publication_waits_only_on_the_chart_and_its_images() -> None:
    # An expired Homebrew tap token once failed the tap job, and because Helm
    # waited on every channel, it held back charts whose package and images
    # had already shipped. A chart needs its package and the signed images it
    # names; the other channels gate promotion, not Helm.
    jobs = cast("dict[str, Any]", yaml.safe_load(_publish_workflow())["jobs"])

    assert set(_job_needs(jobs["helm-publish"])) == {"helm-package", "docker-sign"}

    upstream = _upstream_jobs(jobs, "helm-publish")
    # The chart never names an image the RC gate and the scan have not passed.
    assert {"rc-gate", "docker-security", "docker-sign"} <= upstream
    assert upstream.isdisjoint({"python", "homebrew", "aur"})

    # Promotion is still the one job that waits on every channel.
    assert {"python", "homebrew", "aur", "docker-sign", "helm-publish"} <= set(
        _job_needs(jobs["release"])
    )


def test_publish_workflow_summary_links_all_package_channels() -> None:
    workflow = _publish_workflow()

    assert "[sibyld](https://pypi.org/project/sibyld/" in workflow
    assert "[sibyl](https://aur.archlinux.org/packages/sibyl)" in workflow


def test_install_script_defaults_to_server_ui_story() -> None:
    installer = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")

    assert 'MODE="${SIBYL_INSTALL_MODE:-server}"' in installer
    assert "set -- up" in installer
    assert 'install_tool "sibyl-dev" "sibyl" "Sibyl CLI"' in installer
    assert 'install_tool "sibyld" "sibyld" "Sibyl local daemon"' in installer
    assert "sibyl skill install --quiet" in installer
    assert "--remote|remote|--cli|cli" in installer
    assert "sibyl local setup" not in installer
    assert "uv tool upgrade" not in installer


def test_release_version_parser_normalizes_every_supported_form() -> None:
    cases = {
        "1.0.0": "1.0.0",
        "1.0.0-rc.1": "1.0.0rc1",
        "0.0.1": "0.0.1",
        "12.34.56-rc.789": "12.34.56rc789",
    }

    assert {version: pep440_version(version) for version in cases} == cases
    assert {version: parse_release_version(version).tag for version in cases} == {
        version: f"v{version}" for version in cases
    }
    task = _root_task("release-version-validate")
    assert task["args"] == ["run", "python", "-m", "tools.release.version"]


@pytest.mark.parametrize(
    "version",
    [
        "v1.0.0",
        "1.0",
        "1.0.0-alpha.1",
        "1.0.0-beta.1",
        "1.0.0-preview.1",
        "1.0.0-rc.0",
        "1.0.0-rc.01",
        "01.0.0",
        "1.0.0+build",
    ],
)
def test_release_version_parser_rejects_unsupported_forms_before_mutation(
    version: str,
) -> None:
    with pytest.raises(ValueError, match=r"expected X.Y.Z"):
        parse_release_version(version)


def test_release_notes_pass_through_the_public_claim_gate() -> None:
    receipt, failures = validate_release_notes_claims(
        "## Changes\n\nFix authenticated browser navigation.\n"
    )

    assert failures == []
    assert receipt["fixture"] == "generated-release-notes-claim-gate-v1"
    assert RELEASE_NOTES_SURFACE in receipt["docs"]


def test_release_notes_reject_a_forbidden_benchmark_claim() -> None:
    receipt, failures = validate_release_notes_claims("Sibyl publishes a LongMemEval-V2 score.\n")

    assert failures
    assert receipt["unsupported_claims"] == [
        {
            "path": RELEASE_NOTES_SURFACE,
            "phrase": "Sibyl publishes a LongMemEval-V2 score",
            "reason": (
                "V2 is approval-bound until the official web and enterprise runs are pinned"
            ),
        }
    ]


def test_release_notes_reject_the_withdrawn_longmemeval_headline() -> None:
    receipt, failures = validate_release_notes_claims(
        "Retrieval holds at 96.96% R@5 and 98.90% R@10 on LongMemEval-S.\n"
    )

    assert failures
    assert [claim["phrase"] for claim in receipt["unsupported_claims"]] == ["96.96%", "98.90%"]
    assert all(claim["path"] == RELEASE_NOTES_SURFACE for claim in receipt["unsupported_claims"])
    assert all("withdrawn" in claim["reason"] for claim in receipt["unsupported_claims"])


def test_python_packages_pin_sibyl_core_to_current_release() -> None:
    version = pep440_version((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip())
    package_dependencies = {
        "apps/cli/pyproject.toml": set(),
        "apps/api/pyproject.toml": {"bedrock", "embeddings", "graph", "llm", "s3"},
    }

    for path, extras in package_dependencies.items():
        pyproject = tomllib.loads((REPO_ROOT / path).read_text(encoding="utf-8"))
        requirement = _requirement_by_name(pyproject["project"]["dependencies"], "sibyl-core")

        assert requirement.extras == extras
        assert str(requirement.specifier) == f"=={version}"


def test_python_package_build_verifies_cli_bundle_data() -> None:
    task = _root_task("python-package-build")
    input_paths = {cast(str, entry.get("file") or entry.get("glob")) for entry in task["inputs"]}
    script = task["script"]

    assert "set -euo pipefail" in script
    assert "apps/cli/src/sibyl_cli/data/**/*" in input_paths
    assert "sibyl_cli/data/skills/sibyl/SKILL.md" in script
    for pack in ("contract", "core", "migration", "net"):
        assert f"sibyl_cli/data/skill-packs/{pack}.md" in script
    assert "Requires-Dist" in script
    assert "sibyl_dev-*.whl" in script
    assert "sibyld-*.whl" in script
    assert "must declare exactly one sibyl-core dependency" in script
    assert "pep440_version" in script
    assert "expected_requirements" in script
    assert '"sibyld-*.whl": (' in script
    assert '{"bedrock", "embeddings", "graph", "llm", "s3"}' in script
    assert "expected_core" in script


def test_python_package_build_covers_cli_core_and_daemon() -> None:
    task = _root_task("python-package-build")
    script = task["script"]

    for package_command in PYTHON_RELEASE_PACKAGES:
        assert package_command in script


REQUIREMENTS = (
    "rich==15.0.0 \\\n"
    "    --hash=sha256:" + "d" * 64 + " \\\n"
    "    --hash=sha256:" + "e" * 64 + "\n"
    "typer==0.27.2 \\\n"
    "    --hash=sha256:" + "f" * 64 + "\n"
    "colorama==0.4.6 ; sys_platform == 'win32' \\\n"
    "    --hash=sha256:" + "1" * 64 + "\n"
)

HOMEBREW_ARTIFACTS = {
    "sibyl-dev": PackageArtifact(
        name="sibyl-dev",
        url="https://files.pythonhosted.org/sibyl_dev-1.0.0rc1.tar.gz",
        sha256="a" * 64,
    ),
    "sibyl-core": PackageArtifact(
        name="sibyl-core",
        url="https://files.pythonhosted.org/sibyl_core-1.0.0rc1.tar.gz",
        sha256="c" * 64,
    ),
}


def test_homebrew_formula_installs_the_cli_with_pinned_hashed_dependencies() -> None:
    formula = render_formula(
        release_version="1.0.0-rc.1",
        artifacts=HOMEBREW_ARTIFACTS,
        requirements=REQUIREMENTS,
    )

    assert "class Sibyl < Formula" in formula
    assert 'version "1.0.0-rc.1"' in formula
    # An rc wheel reports the release spelling, so the formula's own test must
    # look for that and not for PyPI's normalized 1.0.0rc1.
    assert 'assert_match version.to_s, shell_output("#{bin}/sibyl --version")' in formula
    assert "PYTHON_PACKAGE_VERSION" not in formula
    assert 'resource "sibyl-core"' in formula
    assert 'bin.install_symlink libexec/"bin/sibyl"' in formula
    # Homebrew's pip_install passes --no-deps, so every third-party pin has to
    # be installed by the formula itself, hash-checked, from wheels.
    assert "REQUIREMENTS = <<~'EOS'" in formula
    assert "    typer==0.27.2 \\\n" in formula
    assert "--hash=sha256:" + "f" * 64 in formula
    for flag in (
        '"--require-hashes"',
        '"--no-deps"',
        '"--only-binary=:all:"',
        # Without it, pins already in brewed Python's shared site-packages are
        # skipped and the keg depends on files other formulae change.
        '"--ignore-installed"',
    ):
        assert flag in formula
    assert "OS.mac? && Hardware::CPU.intel?" in formula
    assert formula.index('(buildpath/"requirements.txt").write REQUIREMENTS') < formula.index(
        'resource("sibyl-core").stage'
    )
    # The daemon is a container image, not a Homebrew install.
    assert "sibyld" not in formula


@pytest.mark.parametrize(
    ("requirements", "problem"),
    [
        ("", "no CLI requirements"),
        ("typer>=0.27 \\\n    --hash=sha256:" + "f" * 64 + "\n", "not pinned"),
        ("typer==0.27.2\n", "no hash"),
        ("sibyl-core==1.0.0 \\\n    --hash=sha256:" + "f" * 64 + "\n", "Sibyl's own"),
    ],
)
def test_homebrew_formula_refuses_requirements_pip_could_not_install(
    requirements: str, problem: str
) -> None:
    with pytest.raises(RuntimeError, match=problem):
        render_formula(
            release_version="1.0.0",
            artifacts=HOMEBREW_ARTIFACTS,
            requirements=requirements,
        )


def test_homebrew_cli_requirements_come_from_the_lock() -> None:
    requirements = cli_requirements()
    names = {
        line.split("==", 1)[0]
        for line in requirements.splitlines()
        if line and not line.startswith((" ", "#"))
    }
    assert {"typer", "rich", "httpx", "pydantic", "websockets"} <= names
    assert not names & {"sibyl-dev", "sibyl-core", "sibyld"}


def test_publish_and_pr_workflows_install_the_formula_before_it_ships() -> None:
    publish = (REPO_ROOT / ".github/workflows/publish.yml").read_text()
    verify = "tools/release/verify_homebrew_formula.sh homebrew-formula/Formula/sibyl.rb"
    homebrew_job = publish[publish.index("  homebrew:") : publish.index("  aur:")]
    assert "astral-sh/setup-uv@" in homebrew_job
    assert homebrew_job.index("homebrew_formula.py") < homebrew_job.index(verify)
    assert homebrew_job.index(verify) < homebrew_job.index("Checkout Homebrew tap")
    assert homebrew_job.index("Upload Homebrew formula artifact") < homebrew_job.index(verify)

    pr = (REPO_ROOT / ".github/workflows/homebrew-formula.yml").read_text()
    for path in ("tools/release/homebrew_formula.py", "uv.lock", "apps/cli/pyproject.toml"):
        assert f'"{path}"' in pr
    assert verify in pr
    assert (REPO_ROOT / "tools/release/verify_homebrew_formula.sh").stat().st_mode & 0o111


def test_aur_pkgbuild_renders_cli_package() -> None:
    artifacts = {
        "sibyl-dev": PackageArtifact(
            name="sibyl-dev",
            url="https://files.pythonhosted.org/packages/sibyl_dev-1.0.0rc1.tar.gz",
            sha256="a" * 64,
        ),
        "sibyl-core": PackageArtifact(
            name="sibyl-core",
            url="https://files.pythonhosted.org/packages/sibyl_core-1.0.0rc1.tar.gz",
            sha256="b" * 64,
        ),
    }

    pkgbuild = render_aur_pkgbuild(
        python_version=pep440_version("1.0.0-rc.1"),
        artifacts=artifacts,
    )

    assert "pkgname=sibyl" in pkgbuild
    assert "pkgver=1.0.0rc1" in pkgbuild
    assert "provides=('sibyl-cli')" in pkgbuild
    assert "depends=(" in pkgbuild
    assert "'docker'" in pkgbuild
    assert "'docker-compose'" in pkgbuild
    assert "'python-typer'" in pkgbuild
    assert "'python-pydantic-settings'" in pkgbuild
    assert "optdepends=(" not in pkgbuild
    assert (
        '"sibyl-dev-${pkgver}.tar.gz::https://files.pythonhosted.org/packages/sibyl_dev-1.0.0rc1.tar.gz"'
        in pkgbuild
    )
    assert (
        '"sibyl-core-${pkgver}.tar.gz::https://files.pythonhosted.org/packages/sibyl_core-1.0.0rc1.tar.gz"'
        in pkgbuild
    )
    assert "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'" in pkgbuild
    assert 'python -m build --wheel --no-isolation "sibyl_core-${pkgver}"' in pkgbuild
    assert 'python -m installer --destdir="${pkgdir}" "sibyl_dev-${pkgver}"/dist/*.whl' in pkgbuild


def test_aur_pkgbuild_depends_on_what_the_packages_declare() -> None:
    artifact = PackageArtifact(name="sibyl", url="https://example.test/sibyl.tar.gz", sha256="a")
    pkgbuild = render_aur_pkgbuild(
        python_version="1.0.0", artifacts={"sibyl-dev": artifact, "sibyl-core": artifact}
    )
    match = re.search(r"^depends=\((.*?)^\)", pkgbuild, re.DOTALL | re.MULTILINE)
    assert match is not None
    depends = re.findall(r"'([^']+)'", match.group(1))

    # `sibyl` imports packaging before it reads its arguments, and no other
    # Arch package in the list brings it along.
    assert "python-packaging" in depends
    assert {"python-cryptography", "python-snowballstemmer", "python-yaml"} <= set(depends)
    assert not {"python-dotenv", "python-passlib", "python-sibyl-core"} & set(depends)
    assert {"docker", "docker-compose", "python>=3.13"} <= set(depends)
    assert len(depends) == len(set(depends))


def test_aur_pkgbuild_refuses_a_dependency_without_an_arch_name() -> None:
    assert arch_depends(["PyYAML>=6", "sibyl_core==1.0.0"]) == ["python-yaml"]
    with pytest.raises(ValueError, match=r"Arch package for left-pad"):
        arch_depends(["httpx[http2]>=0.27", "left_pad>=1"])
