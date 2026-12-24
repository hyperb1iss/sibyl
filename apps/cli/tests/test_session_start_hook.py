"""The packaged SessionStart hook: its mirror, and the one line about a waiting inbox."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

PACKAGED = Path(__file__).resolve().parents[1] / "src/sibyl_cli/data/hooks/session-start.py"
MIRROR = Path(__file__).resolve().parents[3] / "hooks/session-start.py"


def load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("session_start_hook", PACKAGED)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCheck:
    def __init__(self, output: str = "", returncode: int = 0, hangs: bool = False) -> None:
        self.output, self.returncode, self.hangs, self.killed = output, returncode, hangs, False

    def communicate(self, timeout: float) -> tuple[str, None]:
        assert 0 < timeout <= 7
        if self.hangs:
            raise subprocess.TimeoutExpired("sibyl", timeout)
        return self.output, None

    def kill(self) -> None:
        self.killed = True


def page(count: int, *, hours_ago: float, more: bool = False) -> str:
    oldest = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    messages = [{"id": f"m{i}", "channel": "@ada", "created_at": oldest} for i in range(count)]
    return json.dumps(
        {
            "messages": messages,
            "more": more,
            "web_url": "https://sibyl.acme.test/net?channel=%40ada",
        }
    )


def test_the_packaged_hook_and_its_mirror_are_identical() -> None:
    assert PACKAGED.read_bytes() == MIRROR.read_bytes()


def test_the_hook_reads_and_prints_utf8_whatever_the_locale_says(tmp_path: Path) -> None:
    """Windows gives pipes the ANSI code page, and the CLI writes UTF-8."""
    bundle = {"relevant_entities": [{"id": "m1", "name": "Café menu"}]}
    fake = tmp_path / "sibyl"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"out = {json.dumps(json.dumps(bundle, ensure_ascii=False))}\n"
        "sys.stdout.buffer.write(out.encode('utf-8'))\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    environ = {
        "PATH": str(tmp_path),
        "LC_ALL": "C",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONUTF8": "0",
        "PYTHONIOENCODING": "cp1252",
    }

    result = subprocess.run(
        [sys.executable, str(PACKAGED)], env=environ, capture_output=True, check=True, timeout=30
    )

    assert "→ Café menu (m1)" in result.stdout.decode("utf-8")


def test_the_hook_reads_the_inbox_under_its_own_mark() -> None:
    hook = load_hook()
    assert hook.INBOX_COMMAND[1:5] == ("net", "read", "@me", "--new")
    assert hook.INBOX_COMMAND[5:7] == ("--mark", "session-start")


@pytest.mark.parametrize(
    ("hours_ago", "more", "expected"),
    [
        (0.2, False, "📬 3 new in @ada in the last 12m"),
        (5, True, "📬 3+ new in @ada since 5h ago"),
        (30, False, "📬 3 new in @ada since yesterday"),
        (80, False, "📬 3 new in @ada since 3 days ago"),
    ],
)
def test_new_inbox_messages_make_one_line(hours_ago: float, more: bool, expected: str) -> None:
    hook = load_hook()
    line = hook.inbox_line(
        FakeCheck(page(3, hours_ago=hours_ago, more=more)),
    )
    assert line == (f"{expected} · sibyl net read @me · https://sibyl.acme.test/net?channel=%40ada")


@pytest.mark.parametrize(
    "check",
    [
        None,
        FakeCheck(page(0, hours_ago=1)),
        FakeCheck("not json"),
        FakeCheck(page(2, hours_ago=1), returncode=1),
    ],
)
def test_the_hook_says_nothing_when_the_inbox_is_empty_or_anything_fails(check: object) -> None:
    hook = load_hook()
    assert hook.inbox_line(check) is None


def test_a_slow_inbox_check_is_abandoned_not_waited_on() -> None:
    hook = load_hook()
    check = FakeCheck(hangs=True)
    assert hook.inbox_line(check) is None
    assert check.killed


def test_the_whole_hook_fits_its_budget_when_the_server_is_slow(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A slow health check, a hung bundle and a hung inbox still leave the context printed."""
    from sibyl_cli.setup import get_sibyl_hooks_config

    hook = load_hook()
    registered = get_sibyl_hooks_config()["SessionStart"][0]["hooks"][0]["timeout"]
    assert hook.HOOK_BUDGET_SECONDS <= 7 < registered

    monkeypatch.setattr(hook, "HOOK_BUDGET_SECONDS", 1.5)
    monkeypatch.setattr(hook, "STARTED", time.monotonic())

    def run(args: list[str], *, timeout: float, **_: object) -> SimpleNamespace:
        if args[1] == "health":
            time.sleep(0.6)
            return SimpleNamespace(returncode=0, stdout="ok")
        time.sleep(timeout)
        raise subprocess.TimeoutExpired(args, timeout)

    class Hung(FakeCheck):
        def communicate(self, timeout: float) -> tuple[str, None]:
            time.sleep(timeout)
            raise subprocess.TimeoutExpired("sibyl", timeout)

    monkeypatch.setattr(hook.subprocess, "run", run)
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *args, **kwargs: Hung())

    with pytest.raises(SystemExit) as exited:
        hook.main()

    assert exited.value.code == 0
    assert time.monotonic() - hook.STARTED < 1.5 + 0.3
    assert "Cite material memory" in capsys.readouterr().out


def _record_commands(
    monkeypatch: pytest.MonkeyPatch, hook: ModuleType, *, healthy: bool
) -> list[str]:
    """Run nothing, and note the order in which the hook would have."""
    order: list[str] = []
    imports: list[dict[str, object]] = []

    def run(args: list[str], **_: object) -> SimpleNamespace:
        order.append(args[1])
        return SimpleNamespace(returncode=0 if healthy else 1, stdout="ok" if healthy else "")

    class Started(FakeCheck):
        def communicate(self, timeout: float) -> tuple[str, None]:
            order.append("inbox read")
            return super().communicate(timeout)

    def start(args: list[str], **options: object) -> Started:
        order.append(args[1])
        if args[1] == "ingest":
            imports.append(options)
        return Started(page(0, hours_ago=1))

    monkeypatch.setattr(hook.subprocess, "run", run)
    monkeypatch.setattr(hook.subprocess, "Popen", start)
    with pytest.raises(SystemExit) as exited:
        hook.main()
    assert exited.value.code == 0
    # Checked out here, because the hook swallows whatever its start raises.
    for options in imports:
        assert options["start_new_session"] is True
        assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
    return order


def test_the_memory_sync_starts_only_after_the_session_has_its_context(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Started earlier, it would compete with the session's calls for the same login renewal."""
    hook = load_hook()
    order = _record_commands(monkeypatch, hook, healthy=True)
    assert order[0] == "health"
    assert "inbox read" in order
    assert order.index("ingest") == len(order) - 1
    assert "Cite material memory" in capsys.readouterr().out


def test_the_memory_sync_never_starts_when_the_server_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hook = load_hook()
    assert _record_commands(monkeypatch, hook, healthy=False) == ["health"]
