"""`sibyl setup <url>`: one command that connects a machine to a server."""

from __future__ import annotations

import errno
import http.server
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import typer
from typer.testing import CliRunner

from sibyl_cli import agent_memories, config_store, connect, doctor, setup, state
from sibyl_cli.main import app

# The server fixture replaces connect.login; one test needs the real one.
connect.__dict__.setdefault("_real_login", connect.login)

SERVER = "https://sibyl.example.com"


class FakeServer:
    """Stands in for the network: health probe, identity, and browser login."""

    def __init__(self, *, version: str = "1.4.1", minimum: str | None = None) -> None:
        self.version = version
        self.minimum = minimum
        self.signed_in: str | None = None
        self.logins: list[str] = []
        self.probes: list[tuple[str, bool]] = []
        self.reachable = True

    def probe(self, server_url: str, *, insecure: bool) -> tuple[str | None, str | None]:
        self.probes.append((server_url, insecure))
        if not self.reachable:
            raise httpx.ConnectError("Connection refused")
        return self.version, self.minimum

    def whoami(self, ctx: config_store.Context) -> str | None:
        return self.signed_in

    def login(self, ctx: config_store.Context) -> None:
        self.logins.append(ctx.name)
        self.signed_in = "ada@example.com"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    # `-C` stores a process-wide override; keep it from leaking between tests.
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", tmp_path / ".claude" / "hooks" / "sibyl")
    monkeypatch.setattr(setup, "CLAUDE_SETTINGS_FILE", tmp_path / ".claude" / "settings.json")
    monkeypatch.setattr(doctor, "CLAUDE_SETTINGS_PATH", tmp_path / ".claude" / "settings.json")
    monkeypatch.setattr(connect.shutil, "which", lambda _name: None)
    return tmp_path


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer()
    monkeypatch.setattr(connect, "probe_server", fake.probe)
    monkeypatch.setattr(connect, "whoami", fake.whoami)
    monkeypatch.setattr(connect, "login", fake.login)
    return fake


def _with_claude_code(home: Path) -> None:
    # Claude Code writes ~/.claude.json on first run.
    (home / ".claude.json").write_text("{}")


def _run(*args: str, input: str | None = None) -> typer.testing.Result:
    return CliRunner().invoke(app, ["setup", *args], input=input)


def _flat(output: str) -> str:
    """Output with Rich's line wrapping undone."""
    return " ".join(output.split())


def _sibyl_session_hooks(home: Path) -> list[dict]:
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    return [
        entry
        for entry in settings["hooks"]["SessionStart"]
        if any("sibyl" in hook["command"] for hook in entry["hooks"])
    ]


def test_setup_connects_signs_in_and_installs_skill_and_hook(
    home: Path, server: FakeServer
) -> None:
    _with_claude_code(home)

    result = _run(f"{SERVER}/", "--yes")

    assert result.exit_code == 0, result.output
    ctx = config_store.get_active_context()
    assert ctx is not None
    assert ctx.name == "sibyl.example.com"
    assert ctx.server_url == SERVER
    assert server.logins == ["sibyl.example.com"]
    for root in (".claude", ".codex", ".agents"):
        assert (home / root / "skills" / "sibyl" / "SKILL.md").exists()
    assert (home / ".claude" / "hooks" / "sibyl" / "session-start.py").exists()
    assert len(_sibyl_session_hooks(home)) == 2  # startup and resume
    assert "ada@example.com" in result.output
    assert "Claude Code SessionStart" in result.output
    # Setup runs from anywhere, and without --all this fails in an unlinked directory.
    assert 'Try it: sibyl context "what\'s in flight" --all' in result.output


def test_setup_rerun_skips_every_finished_step(home: Path, server: FakeServer) -> None:
    _with_claude_code(home)
    assert _run(SERVER, "--yes").exit_code == 0
    settings_before = (home / ".claude" / "settings.json").read_text()

    result = _run(SERVER, "--yes")

    assert result.exit_code == 0, result.output
    assert server.logins == ["sibyl.example.com"]
    assert "sibyl.example.com (active)" in result.output
    assert "already installed" in result.output
    assert "already registered" in result.output
    assert (home / ".claude" / "settings.json").read_text() == settings_before
    assert list((home / ".claude").glob("settings.json.*.bak")) == []
    assert [ctx.name for ctx in config_store.list_contexts()] == ["sibyl.example.com"]


def test_setup_refuses_a_cli_below_the_server_floor(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.minimum = "99.0.0"
    monkeypatch.setattr(connect, "upgrade_command", lambda: "brew upgrade hyperb1iss/tap/sibyl")

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "needs sibyl 99.0.0+" in result.output
    assert "brew upgrade hyperb1iss/tap/sibyl" in result.output
    assert config_store.list_contexts() == []
    assert server.logins == []


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("/opt/homebrew/Cellar/sibyl/1.4.1/libexec", "brew upgrade hyperb1iss/tap/sibyl"),
        ("/home/linuxbrew/.linuxbrew/Cellar/sibyl/1.4.1/libexec", "brew upgrade"),
        ("/home/ada/.local/share/uv/tools/sibyl-dev", "uv tool install --upgrade sibyl-dev"),
    ],
)
def test_upgrade_command_matches_how_the_cli_was_installed(
    monkeypatch: pytest.MonkeyPatch, prefix: str, expected: str
) -> None:
    monkeypatch.setattr(connect.sys, "prefix", prefix)

    assert connect.upgrade_command().startswith(expected)


def test_setup_without_a_tty_runs_without_prompting(home: Path, server: FakeServer) -> None:
    result = _run(SERVER)

    assert result.exit_code == 0, result.output
    assert "Continue?" not in result.output
    assert server.logins == ["sibyl.example.com"]


def test_interactive_setup_asks_once_and_honors_no(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connect, "interactive", lambda: True)

    declined = _run(SERVER, input="n\n")

    assert declined.exit_code == 1
    assert declined.output.count("Continue?") == 1
    assert config_store.list_contexts() == []
    assert server.logins == []

    accepted = _run(SERVER, input="\n")

    assert accepted.exit_code == 0, accepted.output
    assert accepted.output.count("Continue?") == 1
    assert "SessionStart hook" in accepted.output


def test_setup_reuses_the_context_already_pointing_at_the_server(
    home: Path, server: FakeServer
) -> None:
    config_store.create_context("local", server_url="http://localhost:3334", set_active=True)
    config_store.create_context("team", server_url=f"{SERVER}/")
    server.signed_in = "ada@example.com"

    result = _run(SERVER, "--yes")

    assert result.exit_code == 0, result.output
    assert "team (now active)" in result.output
    assert config_store.get_active_context_name() == "team"
    assert sorted(ctx.name for ctx in config_store.list_contexts()) == ["local", "team"]
    assert server.logins == []


def test_setup_will_not_repoint_a_context_named_for_another_server(
    home: Path, server: FakeServer
) -> None:
    config_store.create_context("sibyl.example.com", server_url="https://elsewhere.example.com")

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "--context <name>" in result.output
    ctx = config_store.get_context("sibyl.example.com")
    assert ctx is not None
    assert ctx.server_url == "https://elsewhere.example.com"


def test_setup_refreshes_a_hook_script_from_an_earlier_version(
    home: Path, server: FakeServer
) -> None:
    _with_claude_code(home)
    assert _run(SERVER, "--yes").exit_code == 0
    script = home / ".claude" / "hooks" / "sibyl" / "session-start.py"
    settings = home / ".claude" / "settings.json"
    shipped, registered = script.read_text(), settings.read_text()
    assert "--sync" in shipped
    script.write_text("# an earlier version, which does not sync")

    result = _run(SERVER, "--yes")

    assert result.exit_code == 0, result.output
    assert "updated to this version" in _flat(result.output)
    assert script.read_text() == shipped
    assert settings.read_text() == registered
    assert "already registered" in _flat(_run(SERVER, "--yes").output)


def test_setup_leaves_a_hook_linked_to_a_checkout_alone(
    home: Path, server: FakeServer, tmp_path: Path
) -> None:
    _with_claude_code(home)
    assert _run(SERVER, "--yes").exit_code == 0
    script = home / ".claude" / "hooks" / "sibyl" / "session-start.py"
    checkout = tmp_path / "session-start.py"
    checkout.write_text("# work in progress")
    script.unlink()
    script.symlink_to(checkout)

    result = _run(SERVER, "--yes")

    assert "already registered" in _flat(result.output)
    assert script.is_symlink()
    assert checkout.read_text() == "# work in progress"


def test_setup_without_claude_code_skips_the_hook(home: Path, server: FakeServer) -> None:
    first = _run(SERVER, "--yes")
    # The skill install creates ~/.claude, which must not read as Claude Code.
    rerun = _run(SERVER, "--yes")

    for result in (first, rerun):
        assert result.exit_code == 0, result.output
        assert "Claude Code not found" in result.output
    assert not (home / ".claude" / "settings.json").exists()


def test_setup_no_hooks_leaves_claude_settings_alone(home: Path, server: FakeServer) -> None:
    _with_claude_code(home)

    result = _run(SERVER, "--yes", "--no-hooks")

    assert result.exit_code == 0, result.output
    assert not (home / ".claude" / "settings.json").exists()


def test_setup_never_rewrites_unreadable_claude_settings(home: Path, server: FakeServer) -> None:
    settings_file = home / ".claude" / "settings.json"
    settings_file.parent.mkdir()
    settings_file.write_text("{ not json")

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "not valid Claude settings; left unchanged" in _flat(result.output)
    assert settings_file.read_text() == "{ not json"


@pytest.mark.parametrize(
    "content",
    [
        '{"hooks": []}',
        '{"hooks": null}',
        '{"hooks": {"SessionStart": {"matcher": "startup"}}}',
        '{"hooks": {"SessionStart": ["not an object"]}}',
        '["not", "an", "object"]',
    ],
)
def test_setup_reports_misshapen_claude_settings_without_touching_them(
    home: Path, server: FakeServer, content: str
) -> None:
    settings_file = home / ".claude" / "settings.json"
    settings_file.parent.mkdir()
    settings_file.write_text(content)

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "not valid Claude settings; left unchanged" in _flat(result.output)
    assert str(settings_file) in result.output.replace("\n", "")
    assert settings_file.read_text() == content
    assert list(settings_file.parent.glob("settings.json.*.bak")) == []


@pytest.mark.parametrize(
    "url",
    ["http://sibyl.example.com", "http://localtest.me:13693", "http://10.0.0.5:3334"],
)
def test_plain_http_to_another_machine_is_refused_before_anything_runs(
    home: Path, server: FakeServer, url: str
) -> None:
    result = _run(url, "--yes")

    assert result.exit_code == 1
    assert "--insecure" in result.output
    assert server.probes == []
    assert server.logins == []
    assert config_store.list_contexts() == []


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:3334",
        "http://127.0.0.1:3334",
        "http://127.8.0.1:9000",
        "http://[::1]:3334",
    ],
)
def test_plain_http_to_this_machine_is_allowed(home: Path, server: FakeServer, url: str) -> None:
    result = _run(url, "--yes")

    assert result.exit_code == 0, result.output
    assert server.probes == [(url, False)]


def test_plain_http_to_another_machine_is_allowed_with_insecure(
    home: Path, server: FakeServer
) -> None:
    result = _run("http://sibyl.lan:3334", "--yes", "--insecure")

    assert result.exit_code == 0, result.output
    assert server.probes == [("http://sibyl.lan:3334", True)]


def test_a_secure_context_never_inherits_insecure_from_a_sibling(
    home: Path, server: FakeServer
) -> None:
    config_store.create_context("local", server_url="https://sibyl.local", set_active=True)
    config_store.create_context("lab", server_url="https://sibyl.local", insecure=True)
    server.signed_in = "ada@example.com"

    result = _run("https://sibyl.local", "--yes")

    assert result.exit_code == 0, result.output
    assert server.probes == [("https://sibyl.local", False)]
    secure = config_store.get_context("local")
    assert secure is not None
    assert secure.insecure is False
    assert "skips TLS verification" not in result.output


def test_a_context_that_already_skips_verification_keeps_doing_so(
    home: Path, server: FakeServer
) -> None:
    config_store.create_context("lab", server_url="https://sibyl.local", insecure=True)
    server.signed_in = "ada@example.com"

    result = _run("https://sibyl.local", "--yes")

    assert result.exit_code == 0, result.output
    assert server.probes == [("https://sibyl.local", True)]


def test_a_failed_device_login_leaves_the_previous_context_active(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_store.create_context("prod", server_url="https://prod.example.com", set_active=True)
    # Run the real login against a server whose device endpoint is not implemented.
    monkeypatch.setattr(connect, "login", connect.__dict__["_real_login"])

    def device_501(url: str, **kwargs: object) -> httpx.Response:
        return httpx.Response(501, json={"detail": "nope"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", device_501)

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "sign-in did not complete" in result.output
    assert config_store.get_active_context_name() == "prod"
    assert [ctx.name for ctx in config_store.list_contexts()] == ["prod"]


def test_a_failed_login_does_not_switch_to_an_existing_context(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_store.create_context("prod", server_url="https://prod.example.com", set_active=True)
    config_store.create_context("team", server_url=SERVER)
    monkeypatch.setattr(connect, "login", lambda _ctx: None)

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert config_store.get_active_context_name() == "prod"
    assert config_store.get_context("team") is not None


def test_setup_without_a_url_uses_the_active_context(home: Path, server: FakeServer) -> None:
    config_store.create_context("team", server_url=SERVER, set_active=True)
    server.signed_in = "ada@example.com"

    result = _run("--yes")

    assert result.exit_code == 0, result.output
    assert SERVER in result.output
    assert "team (active)" in result.output


def test_setup_without_a_url_or_context_sets_up_the_local_server(
    home: Path, server: FakeServer
) -> None:
    result = _run("--yes")

    assert result.exit_code == 0, result.output
    assert server.probes == [("http://localhost:3334", False)]
    assert "local (created, active)" in result.output


def test_unreachable_default_server_says_to_pass_a_url(home: Path, server: FakeServer) -> None:
    server.reachable = False

    result = _run("--yes")

    assert result.exit_code == 1
    assert "unreachable" in result.output
    assert "sibyl setup https://your-sibyl-host" in result.output
    assert config_store.list_contexts() == []


def test_a_second_local_server_gets_a_port_named_context(home: Path, server: FakeServer) -> None:
    config_store.create_context("local", server_url="http://localhost:3337", set_active=True)

    result = _run("http://localhost:3334", "--yes")

    assert result.exit_code == 0, result.output
    assert "local-3334 (created, active)" in result.output
    local = config_store.get_context("local")
    assert local is not None
    assert local.server_url == "http://localhost:3337"


def test_insecure_flag_reaches_the_probe_and_the_context(home: Path, server: FakeServer) -> None:
    result = _run("https://sibyl.local", "--yes", "--insecure")

    assert result.exit_code == 0, result.output
    assert server.probes == [("https://sibyl.local", True)]
    ctx = config_store.get_context("sibyl.local")
    assert ctx is not None
    assert ctx.insecure is True


def test_setup_warns_when_a_pinned_context_still_wins(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_store.create_context("prod", server_url="https://prod.example.com", set_active=True)
    monkeypatch.setattr(config_store, "resolve_context_from_cwd", lambda: "prod")

    result = _run(SERVER, "--yes")

    assert result.exit_code == 0, result.output
    assert "sibyl.example.com (created, active)" in result.output
    assert "selects context 'prod'" in result.output


def test_failed_sign_in_reports_incomplete_setup(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connect, "login", lambda _ctx: None)

    result = _run(SERVER, "--yes")

    assert result.exit_code == 1
    assert "sign-in did not complete" in result.output
    assert "Try it" not in result.output


def test_login_waits_for_the_browser_under_the_context_credential_scope(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(connect, "_login_auto", lambda **kwargs: calls.append(kwargs))
    ctx = config_store.create_context("team", server_url=SERVER, org_slug="acme")

    connect.login(ctx)

    assert calls == [
        {
            "api_url": f"{SERVER}/api",
            "no_browser": False,
            "timeout_seconds": 600,
            "email": None,
            "password": None,
            "insecure": False,
            "credential_scope_name": "context:team:org:acme",
        }
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://sibyl.example.com/", SERVER),
        ("sibyl.example.com", SERVER),
        ("https://sibyl.example.com/api/", SERVER),
        ("http://localhost:3334", "http://localhost:3334"),
    ],
)
def test_normalize_server_url_accepts_what_people_paste(raw: str, expected: str) -> None:
    assert connect.normalize_server_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://sibyl.example.com",
        "https://sibyl.example.com/$(printf QUOTING_PROBE)",
        "https://sibyl.example.com/`id`",
        "https://user:secret@sibyl.example.com",
        "https://sibyl.example.com:99999",
    ],
)
def test_normalize_server_url_rejects_anything_but_an_http_url(raw: str) -> None:
    with pytest.raises(typer.BadParameter):
        connect.normalize_server_url(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "https://sibyl.example.com/team+blue",
        "https://sibyl.example.com/team:v1",
        "https://sibyl.example.com/a;b",
        "https://[2001:db8::5]:8443/team",
    ],
)
def test_normalize_server_url_keeps_legal_proxy_paths(raw: str) -> None:
    assert connect.normalize_server_url(raw) == raw


def test_an_invalid_url_is_refused_before_any_request(home: Path, server: FakeServer) -> None:
    result = _run("https://sibyl.example.com/$(printf QUOTING_PROBE)", "--yes")

    assert result.exit_code != 0
    assert server.probes == []
    assert config_store.list_contexts() == []


def test_setup_without_a_url_honors_the_context_flag(home: Path, server: FakeServer) -> None:
    config_store.create_context("local", server_url="http://localhost:3334", set_active=True)
    config_store.create_context("team", server_url=SERVER)
    server.signed_in = "ada@example.com"

    result = CliRunner().invoke(app, ["-C", "team", "setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert f"Sibyl setup {SERVER}" in result.output
    assert "team (active)" in result.output


def test_probe_reads_version_and_floor_from_the_public_health_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        requests.append(url)
        return httpx.Response(
            200,
            json={"status": "healthy", "version": "1.4.1"},
            headers={"X-Sibyl-Version": "1.4.1", "X-Sibyl-Min-Client": "1.4.0"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(connect.httpx, "get", fake_get)

    assert connect.probe_server(SERVER, insecure=False) == ("1.4.1", "1.4.0")
    assert requests == [f"{SERVER}/api/health"]


def test_whoami_treats_a_rejected_login_as_signed_out(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = config_store.create_context("team", server_url=SERVER)

    async def rejected(self: object, path: str, **kwargs: object) -> dict:
        raise connect.SibylClientError("Unauthorized", status_code=401)

    monkeypatch.setattr(connect.SibylClient, "get", rejected)

    assert connect.whoami(ctx) is None


class _RecordingServer:
    """A real Sibyl stand-in on loopback that records every Authorization header."""

    def __init__(self, accepted_token: str | None = None) -> None:
        self.accepted_token = accepted_token
        self.requests: list[tuple[str, str, str | None]] = []
        recorder = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return None

            def _record(self) -> None:
                recorder.requests.append(
                    (self.command, self.path, self.headers.get("Authorization"))
                )

            def _json(self, status: int, body: dict) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Sibyl-Version", "1.4.1")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                self._record()
                if self.path.startswith("/api/health"):
                    self._json(200, {"status": "healthy", "version": "1.4.1"})
                elif self.path.startswith("/api/auth/me"):
                    token = recorder.accepted_token
                    if token and self.headers.get("Authorization") == f"Bearer {token}":
                        self._json(200, {"user": {"email": "robot@example.com"}})
                    else:
                        self._json(401, {"detail": "Not authenticated"})
                else:
                    self._json(404, {"detail": "not found"})

            def do_POST(self) -> None:
                self._record()
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                # No device flow here, so sign-in fails without a browser.
                self._json(501, {"detail": "not implemented"})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _RecordingServer:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def authorizations(self) -> list[str]:
        return [auth for _, _, auth in self.requests if auth]


@pytest.fixture
def no_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)


def test_an_automation_token_for_another_server_never_reaches_the_target(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_proxies: None
) -> None:
    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "prod-token-for-another-server")

    with _RecordingServer() as target:
        result = _run(target.url, "--yes")

    assert result.exit_code == 1
    assert target.requests, "setup never talked to the target"
    assert all("prod-token" not in auth for auth in target.authorizations())
    assert "was not sent here" in _flat(result.output)
    # The shell's variable is left as it was.
    assert os.environ["SIBYL_AUTH_TOKEN"] == "prod-token-for-another-server"


def test_a_token_paired_with_another_server_never_reaches_the_target(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_proxies: None
) -> None:
    monkeypatch.setenv("SIBYL_API_URL", "https://prod.example.com/api")
    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "prod-token-for-another-server")

    with _RecordingServer() as target:
        _run(target.url, "--yes")

    assert target.requests
    assert all("prod-token" not in auth for auth in target.authorizations())


def test_a_token_paired_with_this_server_is_used(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_proxies: None
) -> None:
    with _RecordingServer(accepted_token="robot-token") as target:
        monkeypatch.setenv("SIBYL_API_URL", f"{target.url}/api")
        monkeypatch.setenv("SIBYL_AUTH_TOKEN", "robot-token")
        result = _run(target.url, "--yes", "--no-hooks")

    assert result.exit_code == 0, result.output
    assert "robot@example.com" in result.output
    assert "Bearer robot-token" in target.authorizations()
    assert not any(method == "POST" for method, _, _ in target.requests)


def test_a_stored_login_for_another_context_is_never_sent(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_proxies: None
) -> None:
    from sibyl_cli.auth_store import credential_scope, set_tokens

    config_store.create_context("prod", server_url="https://prod.example.com", set_active=True)
    set_tokens(
        "https://prod.example.com/api",
        "prod-stored",
        credential_scope=credential_scope("prod", None),
    )

    with _RecordingServer() as target:
        _run(target.url, "--yes")

    assert all("prod-stored" not in auth for auth in target.authorizations())


def _with_agent_memory(home: Path) -> None:
    memory = home / ".claude" / "projects" / "-work-acme" / "memory"
    memory.mkdir(parents=True)
    (memory / "note.md").write_text("---\nname: a-note\nmetadata:\n  type: project\n---\n\nbody\n")


def _imported_job() -> agent_memories.MemoryImport:
    memory = agent_memories.AgentMemory(
        agent=agent_memories.CLAUDE_CODE,
        file=Path("note.md"),
        relative="projects/-work-acme/memory/note.md",
        repo=None,
        memory_type="project",
        kind="note",
        title="A note",
        content="body",
    )
    item = agent_memories.PlannedImport(
        memory=memory,
        project_id=None,
        scope="private",
        source_id=memory.source_id("user-1", None),
        outcome="created",
    )
    return agent_memories.MemoryImport(
        discovery=agent_memories.Discovery(memories=[memory]),
        plan=agent_memories.ImportPlan(imports=[item]),
        account="ada in org-1",
    )


def test_setup_for_agents_only_counts_agent_memories(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_agent_memory(home)

    async def refuse(**_kwargs: object) -> None:
        raise AssertionError("setup --yes must not import on its own")

    monkeypatch.setattr(connect.ingest, "run_memory_import", refuse)

    result = _run(SERVER, "--yes")

    assert result.exit_code == 0, result.output
    assert "1 found from your coding agents" in _flat(result.output)
    assert "sibyl ingest memories" in _flat(result.output)


def test_setup_import_memories_imports_into_the_new_context(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_agent_memory(home)
    calls: list[dict[str, object]] = []

    async def fake_import(**kwargs: object) -> agent_memories.MemoryImport:
        calls.append(kwargs)
        return _imported_job()

    monkeypatch.setattr(connect.ingest, "run_memory_import", fake_import)

    result = _run(SERVER, "--yes", "--import-memories")

    assert result.exit_code == 0, result.output
    [context] = [call["context"] for call in calls]
    assert isinstance(context, config_store.Context)
    assert (context.name, context.server_url) == ("sibyl.example.com", SERVER)
    stored = config_store.get_context("sibyl.example.com")
    assert stored is not None
    assert stored.syncs_agent_memories_as("ada in org-1")
    assert calls[0]["share"] is False
    assert "1 imported, 0 already there" in _flat(result.output)


def test_setup_reports_a_sync_setting_it_cannot_save_and_still_succeeds(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_agent_memory(home)
    monkeypatch.setattr(
        connect.ingest, "run_memory_import", AsyncMock(return_value=_imported_job())
    )
    refuse = Mock(side_effect=PermissionError(errno.EACCES, "Permission denied"))
    monkeypatch.setattr(config_store, "set_agent_memory_sync", refuse)

    result = _run(SERVER, "--yes", "--import-memories")

    assert result.exit_code == 0, result.output
    output = _flat(result.output)
    assert "1 imported, 0 already there; cannot keep them in sync: Permission denied" in output
    assert "kept in sync as" not in output


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (config_store.delete_context, "cannot keep them in sync"),
        (
            lambda name: config_store.update_context(name, server_url="https://other.example.com"),
            "not kept in sync: sibyl.example.com points elsewhere now",
        ),
    ],
    ids=["deleted", "retargeted"],
)
def test_setup_survives_a_context_that_changes_during_the_import(
    home: Path,
    server: FakeServer,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[str], object],
    said: str,
) -> None:
    _with_agent_memory(home)

    async def change_meanwhile(**kwargs: Any) -> agent_memories.MemoryImport:
        change(kwargs["context"].name)
        return _imported_job()

    monkeypatch.setattr(connect.ingest, "run_memory_import", change_meanwhile)

    result = _run(SERVER, "--yes", "--import-memories")

    assert result.exit_code == 0, result.output
    output = _flat(result.output)
    assert "1 imported, 0 already there" in output
    assert said in output
    assert "kept in sync as" not in output


@pytest.mark.parametrize(
    "change", [{"server_url": "https://other.example.com"}, {"org_slug": "another"}]
)
def test_setup_imports_nothing_into_a_destination_it_did_not_ask_about(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch, change: dict[str, str]
) -> None:
    _with_agent_memory(home)
    monkeypatch.setattr(connect, "interactive", lambda: True)
    confirm = typer.confirm

    def retarget_then_agree(question: str, **kwargs: Any) -> bool:
        if "memories" not in question:
            return confirm(question, **kwargs)
        config_store.update_context("sibyl.example.com", **change)
        return True

    monkeypatch.setattr(connect.typer, "confirm", retarget_then_agree)
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(connect.ingest, "get_client", lambda _name: client)

    result = _run(SERVER, input="\n")

    assert result.exit_code == 0, result.output
    assert "points somewhere else now; nothing was imported" in _flat(result.output)
    assert [call for call in client.method_calls if call[0][:2] != "__"] == []
    context = config_store.get_context("sibyl.example.com")
    assert context is not None
    assert not context.syncs_agent_memories


def test_two_hook_refreshes_at_once_leave_a_whole_script(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = setup.get_package_data_dir()
    assert data is not None
    copy = setup.shutil.copy2
    targets: list[Path] = []

    def fail_during_another_run(source: Path, target: Path) -> None:
        targets.append(Path(target))
        copy(source, target)
        if len(targets) == 1:
            with pytest.raises(OSError, match="No space left"):
                setup.install_hooks_copy(data)
        else:
            Path(target).write_text("# half a scr")
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(setup.shutil, "copy2", fail_during_another_run)

    assert setup.install_hooks_copy(data)

    assert len(set(targets)) == 2
    script = setup.CLAUDE_HOOKS_DIR / "session-start.py"
    assert script.read_bytes() == (data / "hooks" / "session-start.py").read_bytes()
    assert script.stat().st_mode & 0o777 == 0o755
    assert [file.name for file in setup.CLAUDE_HOOKS_DIR.iterdir()] == ["session-start.py"]


def test_a_failed_hook_refresh_keeps_the_working_hook(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home / ".claude.json").write_text("{}")
    assert _run(SERVER, "--yes").exit_code == 0
    script = setup.CLAUDE_HOOKS_DIR / "session-start.py"
    script.write_text("# an older version that works")

    def disk_full(_source: Path, target: Path) -> None:
        Path(target).write_text("# half a scr")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(setup.shutil, "copy2", disk_full)

    result = _run(SERVER, "--yes")

    assert isinstance(result.exception, SystemExit)
    assert "No space left on device" in _flat(result.output)
    assert script.read_text() == "# an older version that works"
    assert [file.name for file in setup.CLAUDE_HOOKS_DIR.iterdir()] == ["session-start.py"]


def test_setup_no_import_memories_never_looks(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_agent_memory(home)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("--no-import-memories must not scan for memories")

    monkeypatch.setattr(connect.agent_memories, "discover", refuse)

    result = _run(SERVER, "--yes", "--no-import-memories")

    assert result.exit_code == 0, result.output
    assert "Memories" not in result.output


def test_interactive_setup_can_decline_the_memory_import(
    home: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_agent_memory(home)
    monkeypatch.setattr(connect, "interactive", lambda: True)

    async def refuse(**_kwargs: object) -> None:
        raise AssertionError("a declined import must not run")

    monkeypatch.setattr(connect.ingest, "run_memory_import", refuse)

    result = _run(SERVER, input="\nn\n")

    assert result.exit_code == 0, result.output
    assert "Import 1 memories" in _flat(result.output)
    assert "skipped; import them with: sibyl ingest memories" in _flat(result.output)
