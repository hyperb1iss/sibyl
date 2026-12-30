from __future__ import annotations

import os
import sys
from importlib import import_module
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from sibyl.cli.main import app
from sibyl.jobs.worker import WorkerSettings
from sibyl_core.backends.surreal.url_schemes import surreal_engine_url

runner = CliRunner()
cli_main = import_module("sibyl.cli.main")


@pytest.fixture
def restored_global_settings():
    """Undo an in-place settings reload so later tests keep their own config."""
    api_settings = import_module("sibyl.config").settings
    core_settings = import_module("sibyl_core.config").core_config
    api_snapshot = dict(api_settings.__dict__)
    core_snapshot = dict(core_settings.__dict__)
    try:
        yield
    finally:
        api_settings.__dict__.clear()
        api_settings.__dict__.update(api_snapshot)
        core_settings.__dict__.clear()
        core_settings.__dict__.update(core_snapshot)


def _clear_embedded_runtime_env(monkeypatch) -> None:
    for key in (
        "SIBYL_STORE",
        "SIBYL_AUTH_STORE",
        "SIBYL_COORDINATION_BACKEND",
        "SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER",
        "SIBYL_SURREAL_URL",
    ):
        if key not in os.environ:
            monkeypatch.setenv(key, "")
        monkeypatch.delenv(key, raising=False)


def test_top_level_version_uses_package_metadata(monkeypatch) -> None:
    monkeypatch.setattr("sibyl.cli.common.pkg_version", lambda package_name: "9.9.9")

    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == "sibyld 9.9.9"


def test_version_command_uses_package_metadata(monkeypatch) -> None:
    monkeypatch.setattr("sibyl.cli.common.pkg_version", lambda package_name: "9.9.9")

    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert "Version 9.9.9" in result.output


def test_worker_command_exits_cleanly_in_local_mode(monkeypatch) -> None:
    monkeypatch.setattr("sibyl.config.settings.store", "surreal")
    monkeypatch.setattr("sibyl.config.settings.auth_store", "surreal")
    monkeypatch.setattr("sibyl.config.settings.coordination_backend", "auto")

    result = runner.invoke(app, ["worker"])

    assert result.exit_code == 0
    assert "runs background jobs in-process under" in result.output


def test_worker_command_keeps_arq_path_in_redis_mode(monkeypatch) -> None:
    run_worker = MagicMock()

    monkeypatch.setattr("sibyl.config.settings.store", "surreal")
    monkeypatch.setattr("sibyl.config.settings.coordination_backend", "redis")
    monkeypatch.setattr("arq.run_worker", run_worker)

    result = runner.invoke(app, ["worker", "--burst"])

    assert result.exit_code == 0
    run_worker.assert_called_once_with(WorkerSettings, burst=True, ctx={"burst": True})


def test_worker_container_refuses_to_idle_beside_a_local_api(monkeypatch) -> None:
    """--profile redis without SIBYL_COORDINATION_BACKEND=redis: fail loudly."""
    run_worker = MagicMock()
    monkeypatch.setattr("sibyl.config.settings.store", "surreal")
    monkeypatch.setattr("sibyl.config.settings.coordination_backend", "local")
    monkeypatch.setattr("arq.run_worker", run_worker)

    result = runner.invoke(app, ["worker", "--require-redis"])

    assert result.exit_code == 1
    assert "SIBYL_COORDINATION_BACKEND=redis" in " ".join(result.output.split())
    run_worker.assert_not_called()


def test_worker_container_runs_under_redis_coordination(monkeypatch) -> None:
    run_worker = MagicMock()
    monkeypatch.setattr("sibyl.config.settings.store", "surreal")
    monkeypatch.setattr("sibyl.config.settings.coordination_backend", "redis")
    monkeypatch.setattr("arq.run_worker", run_worker)

    result = runner.invoke(app, ["worker", "--require-redis", "--burst"])

    assert result.exit_code == 0
    run_worker.assert_called_once()


@pytest.mark.parametrize(
    ("backend", "heartbeat", "exit_code"),
    [("redis", True, 0), ("redis", False, 1), ("local", True, 1)],
)
def test_worker_check_reports_the_heartbeat(
    monkeypatch, backend: str, heartbeat: bool, exit_code: int
) -> None:
    cli_main = sys.modules["sibyl.cli.main"]
    run_worker = MagicMock()
    monkeypatch.setattr("sibyl.config.settings.coordination_backend", backend)
    monkeypatch.setattr(cli_main, "_worker_heartbeat_live", lambda: heartbeat)
    monkeypatch.setattr("arq.run_worker", run_worker)

    result = runner.invoke(app, ["worker", "--check"])

    assert result.exit_code == exit_code
    run_worker.assert_not_called()


def test_serve_with_reload_enables_dev_diagnostics(monkeypatch) -> None:
    cli_main = sys.modules["sibyl.cli.main"]
    process = MagicMock()
    process.wait.return_value = 0
    popen = MagicMock(return_value=process)

    monkeypatch.setattr("subprocess.Popen", popen)

    cli_main._serve_with_reload("localhost", 3334)

    kwargs = popen.call_args.kwargs
    env = kwargs["env"]
    args = popen.call_args.args[0]
    assert env["PYTHONFAULTHANDLER"] == "1"
    assert env["SIBYL_DEV_DIAGNOSTICS"] == "1"
    assert "sibyl.main:create_dev_app" in args
    assert "--factory" in args
    assert "--timeout-graceful-shutdown" in args
    watched = [args[i + 1] for i, arg in enumerate(args) if arg == "--reload-dir"]
    assert len(watched) == 2
    assert watched[0].endswith("apps/api/src")
    assert watched[1].endswith("packages/python/sibyl-core/src")


def test_configure_embedded_environment(monkeypatch, tmp_path, restored_global_settings) -> None:
    _clear_embedded_runtime_env(monkeypatch)

    data_dir = cli_main._configure_embedded_environment(tmp_path / "surreal")

    assert data_dir == tmp_path / "surreal"
    assert os.environ["SIBYL_STORE"] == "surreal"
    assert os.environ["SIBYL_AUTH_STORE"] == "surreal"
    assert os.environ["SIBYL_COORDINATION_BACKEND"] == "local"
    assert os.environ["SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER"] == "1"
    assert os.environ["SIBYL_SURREAL_URL"] == f"surrealkv://{data_dir}"


def test_configure_embedded_environment_refreshes_global_settings(
    monkeypatch, tmp_path, restored_global_settings
) -> None:
    _clear_embedded_runtime_env(monkeypatch)
    monkeypatch.setattr("sibyl.config.settings.surreal_url", "")
    monkeypatch.setattr("sibyl_core.config.core_config.surreal_url", "")
    monkeypatch.setattr("sibyl_core.config.core_config.surreal_data_dir", "")

    data_dir = cli_main._configure_embedded_environment(tmp_path / "surreal")

    assert os.environ["SIBYL_SURREAL_URL"] == f"surrealkv://{data_dir}"
    assert f"surrealkv://{data_dir}" == import_module("sibyl.config").settings.resolved_surreal_url
    # The graph client reads the core config, which was built at import time,
    # before the embedded environment existed. Left stale, the graph would run
    # on memory:// and vanish on every daemon restart.
    assert (
        f"surrealkv://{data_dir}"
        == import_module("sibyl_core.config").settings.resolved_surreal_url
    )


def test_embedded_graph_clients_open_the_daemon_store(
    monkeypatch, tmp_path, restored_global_settings
) -> None:
    _clear_embedded_runtime_env(monkeypatch)
    monkeypatch.setattr("sibyl_core.config.core_config.surreal_url", "")
    monkeypatch.setattr("sibyl_core.config.core_config.surreal_data_dir", "")
    graph_client = import_module("sibyl_core.services.graph_client")
    auth = import_module("sibyl.persistence.surreal.auth")

    data_dir = cli_main._configure_embedded_environment(tmp_path / "surreal")

    expected = surreal_engine_url(f"surrealkv://{data_dir}")
    assert graph_client._new_graph_client("org-1")._url == expected
    assert auth.build_surreal_auth_client()._url == expected


def test_serve_still_starts_from_a_service_file_an_older_client_wrote(monkeypatch) -> None:
    run = MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", run)

    result = runner.invoke(
        app,
        ["serve", "--host", "127.0.0.1", "--port", "4444", "--transport", "streamable-http"],
    )

    assert result.exit_code == 0, result.output
    run.assert_called_once_with(host="127.0.0.1", port=4444)


@pytest.mark.parametrize("transport", ["stdio", "sse"])
def test_serve_refuses_a_transport_that_cannot_serve_the_tools(monkeypatch, transport) -> None:
    run = MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", run)

    result = runner.invoke(app, ["serve", "-t", transport])

    assert result.exit_code == 1
    assert "streamable HTTP only" in result.output
    run.assert_not_called()
