from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from tools.release.ci_changes import UnmatchedPathsError, classify_changed_paths, main
from tools.tests.conftest import REPO_ROOT

PYTHON_MOON_PROJECTS = (
    "moon.yml",
    "apps/api/moon.yml",
    "apps/cli/moon.yml",
    "apps/e2e/moon.yml",
    "packages/python/sibyl-core/moon.yml",
)
PYTEST_TASK_OPTIONS = "${PYTEST_ADDOPTS} -p sibyl_core.pytest_isolation"


@pytest.mark.parametrize(
    "path",
    [
        "charts/sibyl/values.yaml",
        "VERSION",
        ".github/workflows/publish.yml",
    ],
)
def test_release_surfaces_run_every_release_integrity_gate(path: str) -> None:
    outputs = classify_changed_paths((path,)).outputs()

    assert outputs["run_static"] == "true"
    assert outputs["run_build"] == "true"
    assert outputs["run_tests"] == "true"
    assert outputs["run_trust"] == "true"
    assert outputs["run_e2e"] == "true"
    assert outputs["run_image_scan"] == "true"
    assert outputs["image_scan_matrix"] == '["api","web"]'
    assert outputs["run_release"] == "true"
    assert outputs["run_helm"] == "true"


def test_documentation_only_change_keeps_runtime_jobs_off() -> None:
    outputs = classify_changed_paths(("docs/guide/quick-start.md",)).outputs()

    assert outputs["run_static"] == "true"
    assert outputs["run_build"] == "false"
    assert outputs["run_tests"] == "false"
    # The doc-claim gate checks published claims against receipts.
    assert outputs["run_trust"] == "true"
    assert outputs["run_e2e"] == "false"
    assert outputs["run_image_scan"] == "false"
    assert outputs["run_release"] == "false"
    assert outputs["run_helm"] == "false"


@pytest.mark.parametrize("path", [".prototools", ".python-version"])
def test_toolchain_change_runs_runtime_jobs(path: str) -> None:
    outputs = classify_changed_paths((path,)).outputs()

    assert outputs["run_static"] == "true"
    assert outputs["run_build"] == "true"
    assert outputs["run_tests"] == "true"
    assert outputs["run_trust"] == "true"
    assert outputs["run_e2e"] == "true"


def test_hooks_only_change_keeps_trust_gates_off() -> None:
    outputs = classify_changed_paths(("hooks/pyproject.toml",)).outputs()

    assert outputs["run_static"] == "true"
    assert outputs["run_trust"] == "false"


def test_classifier_fails_closed_with_the_unmatched_path() -> None:
    path = "new-release-surface.toml"

    with pytest.raises(UnmatchedPathsError) as exc_info:
        classify_changed_paths((path,))

    assert exc_info.value.paths == (path,)
    assert path in str(exc_info.value)


def test_classifier_cli_prints_the_unmatched_path(tmp_path, capsys) -> None:
    changed_files = tmp_path / "changed-files"
    github_output = tmp_path / "github-output"
    summary = tmp_path / "summary"
    changed_files.write_bytes(b"new-release-surface.toml\0")

    result = main(
        [
            "--changed-files",
            str(changed_files),
            "--github-output",
            str(github_output),
            "--summary",
            str(summary),
        ]
    )

    assert result == 1
    assert "::error::unmatched CI path: new-release-surface.toml" in capsys.readouterr().err


def test_every_tracked_repository_path_has_a_ci_owner() -> None:
    git = shutil.which("git")
    assert git is not None
    result = subprocess.run(  # noqa: S603
        [git, "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    paths = tuple(
        path.decode("utf-8", errors="surrogateescape")
        for path in result.stdout.split(b"\0")
        if path
    )

    classify_changed_paths(paths)


def test_ci_runs_release_and_helm_contract_jobs() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "tools/release/ci_changes.py" in workflow
    assert "moon run release-workflow-test" in workflow
    # Helm comes from an exact release of the setup action, whichever one
    # Dependabot last moved the workflow to; naming it fails every such bump.
    assert re.search(r"uses: azure/setup-helm@v\d+\.\d+\.\d+\n", workflow)
    assert "moon run helm-test" in workflow
    assert "moon run e2e:test-browser" in workflow
    assert "profile: defaults" in workflow
    assert "profile: production-redis" in workflow
    assert "profile: s3-receipts" in workflow


# Gates that PR CI already runs through another job on the same change sets:
# Static Checks runs the inventory lint and typecheck, Test Suite runs the
# bench gate. Everything else in the RC bundle belongs in trust-gates.
TRUST_GATES_COVERED_ELSEWHERE = {
    "~:inventory-lint",
    "~:inventory-typecheck",
    "~:bench-gate-test",
}
# The bundle itself, pinned so a gate cannot leave it without editing this
# test. Add here when adding to trust-gates; never trim without saying why.
TRUST_GATES = frozenset(
    {
        "~:release-workflow-test",
        "~:sync-versions-check",
        "~:inventory-check",
        "~:inventory-test",
        "~:dev-script-test",
        "~:vector-index-bench-test",
        "~:multi-user-perf-test",
        "~:chaos-test",
        "~:storage-access-check",
        "~:storage-access-test",
        "~:baseline-test",
        "~:showcase-test",
        "~:memory-trust-gate-test",
        "~:usage-loop-gate-test",
        "~:trust-control-gate-test",
        "~:context-quality-gate-test",
        "~:workspace-trust-gate-test",
        "~:autonomy-gate-test",
        "~:reflection-quality-gate-test",
        "~:forgetting-gate-test",
        "~:write-path-integrity-gate-test",
        "~:team-scope-gate-test",
        "~:auth-session-gate-test",
        "~:overview-perf-gate-test",
        "~:synthesis-gate-test",
        "~:adapter-ingest-gate-test",
        "~:large-corpus-rehearsal-test",
        "~:okf-export-gate-test",
        "~:doc-claim-gate-test",
        "~:docs-truth-test",
        "~:backup-restore-gate-test",
        "~:enterprise-readiness-evidence-test",
    }
)


def test_trust_gates_carry_every_root_gate_in_the_rc_bundle() -> None:
    tasks = yaml.safe_load((REPO_ROOT / "moon.yml").read_text(encoding="utf-8"))["tasks"]
    root_check_deps = {dep for dep in tasks["check"]["deps"] if dep.startswith("~:")}
    trust_gates = set(tasks["trust-gates"]["deps"])

    assert "~:trust-gates" in root_check_deps
    assert trust_gates == TRUST_GATES
    assert trust_gates.isdisjoint(TRUST_GATES_COVERED_ELSEWHERE)
    assert root_check_deps - {"~:trust-gates"} == TRUST_GATES_COVERED_ELSEWHERE
    assert "command" not in tasks["trust-gates"]
    for dep in trust_gates:
        assert dep.removeprefix("~:") in tasks, dep
    # The root test task keeps its own gate list; every gate there is in the bundle.
    root_test_gates = {dep for dep in tasks["test"]["deps"] if dep.startswith("~:")}
    assert root_test_gates <= trust_gates | TRUST_GATES_COVERED_ELSEWHERE


def test_ci_runs_trust_gates_on_pull_requests_without_the_task_cache() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["trust-gates"]

    assert job["if"] == "needs.changes.outputs.run_trust == 'true'"
    assert job["needs"] == "changes"
    assert "run_trust" in workflow["jobs"]["changes"]["outputs"]
    run_steps = [step["run"] for step in job["steps"] if "moon run" in step.get("run", "")]
    assert run_steps
    for script in run_steps:
        for line in script.splitlines():
            if "moon run" in line:
                assert line.strip().endswith("--force"), line
    assert "moon run trust-gates --force" in run_steps[0]
    assert "moon run doc-claim-gate-test sync-versions-check --force" in run_steps[0]
    moon_cache_steps = [
        step
        for step in job["steps"]
        if "actions/cache@" in step.get("uses", "")
        and ".moon/cache" in str(step.get("with", {}).get("path", ""))
    ]
    assert not moon_cache_steps


def _static_moon_runs(tmp_path: Path, changed_path: str) -> list[str]:
    """Run the Static Checks script for a change to one path, with a recording moon."""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    step = next(
        step
        for step in workflow["jobs"]["static"]["steps"]
        if step.get("name") == "Run static checks"
    )
    outputs = classify_changed_paths((changed_path,)).outputs()
    assert outputs["run_static"] == "true"
    env = {
        name: outputs[expression.split("outputs.")[1].split()[0]]
        for name, expression in step["env"].items()
    }
    moon = tmp_path / "moon"
    moon.write_text('#!/bin/sh\necho "$*" >> "$CALLS"\n', encoding="utf-8")
    moon.chmod(0o755)
    calls = tmp_path / "calls"
    bash = shutil.which("bash")
    assert bash is not None
    subprocess.run(  # noqa: S603
        [bash, "-c", step["run"]],
        check=True,
        env={**env, "PATH": f"{tmp_path}:/usr/bin:/bin", "CALLS": str(calls)},
    )
    return calls.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("path", "lint"),
    [
        ("docs/guide/quick-start.md", "docs:lint"),
        ("README.md", "docs:lint"),
        ("hooks/session-start.py", "hooks:lint"),
        ("skills/sibyl/SKILL.md", "skills:lint"),
        ("infra/ansible/roles/sibyl/defaults/main.yml", "infra:lint"),
    ],
)
def test_change_that_skips_the_suites_still_runs_the_tests_that_read_it(
    tmp_path: Path, path: str, lint: str
) -> None:
    assert classify_changed_paths((path,)).outputs()["run_tests"] == "false"

    runs = _static_moon_runs(tmp_path, path)

    # Forced, because a file a task forgets to list would replay an old pass.
    assert runs[1] == "run docs-truth-test inventory-test cli:packaged-data-test --force"
    assert any(lint in run for run in runs[2:]), runs


def test_change_to_the_docs_builds_the_site_before_the_merge() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    builds = [
        step for step in workflow["jobs"]["static"]["steps"] if "docs:build" in step.get("run", "")
    ]

    # A step of its own, because the static checks stop early for a change that
    # touches code as well, and such a change broke the site on main.
    assert [step["if"] for step in builds] == ["needs.changes.outputs.docs_changed == 'true'"]
    for path in ("docs/guide/mcp.md", "docs/.vitepress/config.mts"):
        outputs = classify_changed_paths((path, "apps/api/src/sibyl/main.py")).outputs()
        assert (outputs["docs_changed"], outputs["run_static"]) == ("true", "true")


@pytest.mark.parametrize(
    ("path", "job"),
    [
        ("docs/admin/backup-restore.md", "run_helm"),
        ("hooks/moon.yml", "run_trust"),
        ("infra/moon.yml", "run_trust"),
        (".devcontainer/devcontainer.json", "run_trust"),
    ],
)
def test_a_file_that_a_later_job_reads_starts_that_job(path: str, job: str) -> None:
    assert classify_changed_paths((path,)).outputs()[job] == "true"
    assert classify_changed_paths(("docs/index.md",)).outputs()["run_helm"] == "false"


def test_infra_change_checks_the_versions_the_collection_carries(tmp_path: Path) -> None:
    assert any(
        "root:sync-versions-check" in run
        for run in _static_moon_runs(tmp_path, "infra/ansible/galaxy.yml")
    )


@pytest.mark.parametrize("path", ["apps/api/pyproject.toml", "uv.lock", "hooks/uv.lock"])
def test_lockfiles_are_checked_before_uv_can_update_them(tmp_path: Path, path: str) -> None:
    assert _static_moon_runs(tmp_path, path)[0] == "run lock-check"


@pytest.mark.parametrize("stale", [None, ".", "nested"])
def test_lock_check_finds_a_stale_lockfile_in_any_folder(tmp_path: Path, stale: str | None) -> None:
    task = yaml.safe_load((REPO_ROOT / "moon.yml").read_text(encoding="utf-8"))["tasks"][
        "lock-check"
    ]
    env = {**os.environ, "UV_OFFLINE": "1", "UV_PYTHON": sys.executable}
    env.pop("VIRTUAL_ENV", None)

    def run(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S602
            command, shell=True, cwd=tmp_path, env=env, check=False, capture_output=True, text=True
        )

    for folder in (".", "nested"):
        project = tmp_path / folder
        project.mkdir(exist_ok=True)
        (project / "pyproject.toml").write_text(
            f'[project]\nname = "{project.name}"\nversion = "1"\nrequires-python = ">=3.13"\n'
        )
        assert run(f"uv lock --directory {folder}").returncode == 0
    assert run("git init -q && git add .").returncode == 0
    if stale is not None:
        pyproject = tmp_path / stale / "pyproject.toml"
        pyproject.write_text(pyproject.read_text().replace(">=3.13", ">=3.12"))

    result = run(task["script"])

    assert (result.returncode == 0) is (stale is None), result.stderr


def test_one_dependabot_entry_updates_every_lockfile() -> None:
    """With an entry each, a pull request leaves the other lockfiles out of date."""
    config = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    entries = [entry for entry in config["updates"] if entry["package-ecosystem"] == "uv"]
    files = subprocess.run(
        ["git", "ls-files", "*uv.lock"],  # noqa: S607
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()

    folders = {f"/{Path(file).parent}".removesuffix(".") for file in files}
    assert [set(entry["directories"]) for entry in entries] == [folders]


def test_ci_runs_darwin_authority_on_the_supported_host() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["darwin-eval-authority"]

    assert job["runs-on"] == "macos-26"
    assert any(
        step.get("run") == "moon run bench-gate-test --force" for step in job.get("steps", [])
    )
    cache_inputs = [
        step.get("with", {}) for step in job["steps"] if "actions/cache@" in step.get("uses", "")
    ]
    assert cache_inputs
    for inputs in cache_inputs:
        assert "macos-26-${{ runner.arch }}" in inputs["key"]
        assert "macos-26-${{ runner.arch }}" in inputs["restore-keys"]


@pytest.mark.parametrize("project_file", PYTHON_MOON_PROJECTS)
def test_parallel_pytest_tasks_load_temp_root_isolation(project_file: str) -> None:
    project = yaml.safe_load((REPO_ROOT / project_file).read_text(encoding="utf-8"))

    assert project["env"]["PYTEST_ADDOPTS"] == PYTEST_TASK_OPTIONS


def test_e2e_ci_tasks_are_finite_tasks() -> None:
    config = yaml.safe_load((REPO_ROOT / "apps/e2e/moon.yml").read_text(encoding="utf-8"))

    for task_name in (
        "test",
        "test-api",
        "test-perf",
        "test-browser",
        "playwright-install",
        "format",
    ):
        task = config["tasks"][task_name]
        options = task.get("options", {})

        assert task.get("preset") is None
        assert options.get("runInCI", True) is True
        assert options.get("persistent", False) is False


def test_test_suites_use_independent_runners_and_miss_none() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["test-suites"]
    assert job["needs"] == "changes"
    assert job["if"] == "needs.changes.outputs.run_tests == 'true'"
    assert job["strategy"]["fail-fast"] is False
    suites = job["strategy"]["matrix"]["include"]
    api = 'moon run api:test-cov -- -p sibyl_core.pytest_shard --shard "$SHARD" $PARALLEL'
    assert {(entry["suite"], entry.get("shard")): entry["command"] for entry in suites} == {
        **{("api", f"{part}/8"): api for part in range(1, 9)},
        ("cli", None): "moon run cli:test-cov",
        ("core", "1/2"): "moon run core:test-cov",
        ("core", "2/2"): "moon run core:test-cov",
        ("web", None): "moon run web:test-cov",
        ("eval", None): "moon run bench-gate && moon run bench-gate-test",
    }
    assert len(suites) == 13  # noqa: PLR2004 - a duplicate entry would hide in the dict
    run = next(step for step in job["steps"] if step.get("name") == "Run test suite")
    assert run["run"] == "${{ matrix.command }}"
    assert run["env"] == {
        "MOON_OUTPUT_STYLE": "stream",
        "PYTHONUNBUFFERED": "1",
        "SHARD": "${{ matrix.shard }}",
    }


def test_suite_shards_cover_every_slice_and_get_distinct_names() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["test-suites"]
    shards: dict[str, list[str]] = {}
    for entry in job["strategy"]["matrix"]["include"]:
        if "shard" in entry:
            shards.setdefault(entry["suite"], []).append(entry["shard"])
    assert set(shards) == {"api", "core"}
    for slices in shards.values():
        assert slices == [f"{index}/{len(slices)}" for index in range(1, len(slices) + 1)]
    assert job["name"] == (
        "Test Suite (${{ matrix.shard && format('{0} {1}', matrix.suite, matrix.shard)"
        " || matrix.suite }})"
    )


def test_live_parts_together_run_every_live_test() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["live-ingestion"]
    shards: dict[tuple[str, str], list[str]] = {}
    for entry in job["strategy"]["matrix"]["include"]:
        shards.setdefault((entry["task"], entry["select"]), []).append(entry["shard"])
    split = "raw_repair_writes_stay_flat"
    # The test suites run what has the embedded engine in its ID.
    live_only = "not [embedded and not -embedded"
    assert set(shards) == {
        ("api:test-live", split),
        ("api:test-live", f"not {split} and {live_only}"),
        ("core:test-live", live_only),
    }
    for slices in shards.values():
        assert slices == [f"{index}/{len(slices)}" for index in range(1, len(slices) + 1)]
    run = next(step for step in job["steps"] if step.get("name") == "Run live ingestion primitives")
    assert run["run"] == "moon run ${{ matrix.task }}"
    options = run["env"]["PYTEST_ADDOPTS"]
    assert "-p sibyl_core.pytest_shard --shard ${{ matrix.shard }}" in options
    assert '-k "${{ matrix.select }}"' in options
    live_tests = (REPO_ROOT / "apps/api/tests/test_surreal_live_runtime.py").read_text()
    assert f"def test_live_{split}" in live_tests


@pytest.mark.parametrize("project", ["apps/api", "packages/python/sibyl-core"])
def test_live_task_picks_up_every_file_that_can_run_live(project: str) -> None:
    script = yaml.safe_load((REPO_ROOT / project / "moon.yml").read_text())["tasks"]["test-live"][
        "script"
    ]
    pattern = re.search(r"grep -rlE '([^']+)'", script)
    assert pattern is not None
    tests = REPO_ROOT / project / "tests"
    selected = {
        path for path in tests.rglob("test_*.py") if re.search(pattern[1], path.read_text())
    }
    live = re.compile(r"os\.(environ|getenv)[^\n]*SIBYL_(LIVE|ARCHIVE_TEST)_(SURREAL|REDIS)_")
    readers = {path for path in tests.rglob("*.py") if live.search(path.read_text())}
    # A test reaches the server that conftest.py reads through a fixture, and one
    # that another helper reads by importing it.
    shared = {path for path in readers if not path.name.startswith("test_")}
    for path in shared:
        name = "live_namespace" if path.name == "conftest.py" else path.stem
        assert path.stem == name or f"def {name}(" in path.read_text()
        assert name in pattern[1].split("|")
    assert readers - shared
    assert readers - shared <= selected


@pytest.mark.parametrize("workflow", ["ci.yml", "nightly-regression.yml"])
def test_live_jobs_give_archive_tests_a_server(workflow: str) -> None:
    jobs = yaml.safe_load((REPO_ROOT / ".github/workflows" / workflow).read_text())["jobs"]
    live = [
        job
        for job in jobs.values()
        if any("test-live" in str(step.get("run")) for step in job.get("steps", []))
    ]
    assert live
    for job in live:
        for suffix in ("URL", "USERNAME", "PASSWORD"):
            assert (
                job["env"][f"SIBYL_ARCHIVE_TEST_SURREAL_{suffix}"]
                == job["env"][f"SIBYL_SURREAL_{suffix}"]
            )


@pytest.mark.parametrize(
    "path", sorted((REPO_ROOT / ".github/workflows").glob("*.yml")), ids=lambda path: path.name
)
def test_a_step_for_one_part_of_a_matrix_names_a_part_that_exists(path: Path) -> None:
    """A step whose part was renamed is skipped, and the job still passes."""
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the key "on" as true.
    called = (workflow[True] if isinstance(workflow[True], dict) else {}).get("workflow_call") or {}
    for name, job in workflow["jobs"].items():
        matrix = (job.get("strategy") or {}).get("matrix")
        if not isinstance(matrix, dict):
            continue
        # A caller chooses these parts, and the default lists all of them.
        for key, parts in matrix.items():
            if asked := re.fullmatch(r"\$\{\{ fromJSON\(inputs\.(\w+)\) \}\}", str(parts)):
                matrix[key] = json.loads(called["inputs"][asked[1]]["default"])
        for step in job.get("steps", []):
            wanted = re.findall(r"matrix\.(\w+) == '([^']*)'", str(step.get("if", "")))
            for key, value in wanted:
                listed = [str(item) for item in matrix.get(key, [])]
                listed += [str(entry.get(key)) for entry in matrix.get("include", [])]
                assert value in listed, (name, step.get("name"), value)


def test_core_diagnostics_preserve_test_policy_and_other_suites() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["test-suites"]
    assert job["timeout-minutes"] == 30  # noqa: PLR2004
    regular = next(step for step in job["steps"] if step.get("name") == "Run test suite")
    assert regular["if"] == "matrix.suite != 'core'"
    assert regular["run"] == "${{ matrix.command }}"
    profile = next(step for step in job["steps"] if step.get("name") == "Profile core test suite")
    setup = next(
        step for step in job["steps"] if step.get("name") == "Install core diagnostic tools"
    )
    assert setup["if"] == "matrix.suite == 'core'"
    assert setup["run"] == "sudo apt-get update && sudo apt-get install -y procps time"
    assert profile["if"] == "matrix.suite == 'core'"
    assert profile["env"] == {
        "MOON_OUTPUT_STYLE": "stream",
        "PYTHONUNBUFFERED": "1",
        "CORE_SHARD": "${{ matrix.shard }}",
    }
    assert "/usr/bin/time -v ${{ matrix.command }} --" in profile["run"]
    assert '-p sibyl_core.pytest_shard --shard "$CORE_SHARD" $PARALLEL' in profile["run"]
    assert job["env"]["PARALLEL"] == (
        "-n logical --dist worksteal "
        "--durations=40 --durations-min=0.05 -o faulthandler_timeout=120"
    )


@pytest.mark.parametrize("test_exit", [0, 7])
def test_core_diagnostics_stop_sampler_and_preserve_test_exit(tmp_path, test_exit) -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["test-suites"]
    profile = next(step for step in job["steps"] if step.get("name") == "Profile core test suite")
    sampler = tmp_path / "vmstat"
    sampler.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, signal\n"
        "def stop(*_):\n"
        "    pathlib.Path('sampler-stopped').touch()\n"
        "    raise SystemExit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "pathlib.Path('sampler-ready').touch()\n"
        "while True: signal.pause()\n"
    )
    sampler.chmod(0o755)
    test_command = tmp_path / "run-test"
    test_command.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys, time\n"
        "deadline = time.monotonic() + 5\n"
        "while not pathlib.Path('sampler-ready').exists():\n"
        "    if time.monotonic() >= deadline: raise SystemExit(99)\n"
        "    time.sleep(0.01)\n"
        f"sys.exit({test_exit})\n"
    )
    test_command.chmod(0o755)
    # macOS has BSD time; exercise the actual cleanup script with shell timing.
    script = profile["run"].replace("/usr/bin/time -v", "time")
    script = script.replace("${{ matrix.command }}", str(test_command))
    completed = subprocess.run(  # noqa: S603 - execute the checked-in workflow cleanup
        ["/bin/bash", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env={"PATH": str(tmp_path), **profile["env"]},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == test_exit, completed.stderr.decode()
    assert (tmp_path / "sampler-stopped").exists()


@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped"])
def test_stable_package_check_requires_all_suites(result: str) -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    job = workflow["jobs"]["tests"]
    assert job["name"] == "Package Tests"
    assert job["needs"] == ["changes", "test-suites"]
    assert job["if"] == "always() && needs.changes.outputs.run_tests == 'true'"
    step = job["steps"][0]
    assert step["env"]["SUITE_RESULT"] == "${{ needs.test-suites.result }}"
    completed = subprocess.run(  # noqa: S603 - execute the checked-in workflow gate
        ["/bin/bash", "-c", step["run"]],
        env={"SUITE_RESULT": result},
        check=False,
    )
    assert (completed.returncode == 0) is (result == "success")
