"""Commands whose only output is JSON: stdout holds nothing else, and --json is accepted."""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from sibyl_cli.client import SibylClient
from sibyl_cli.main import app

BOT = "11111111-1111-4111-8111-111111111111"
ANSWER = {
    "id": BOT,
    "access_token": "switched",
    "expires_in": 3600,
    "organization": {"id": "org-1", "slug": "acme", "name": "Acme"},
}


@pytest.mark.parametrize("flag", [(), ("--json",), ("-j",)])
@pytest.mark.parametrize(
    "command",
    [
        "org create --name Acme",
        "org switch acme",
        "org members add acme user-1",
        "org members role acme user-1 admin",
        "auth local-signup --email a@example.com --password longenough --name Ada",
        "auth api-key create --name ci",
        "auth api-key revoke key-1",
        f"bot key create {BOT} --name pager",
        f"bot key revoke {BOT} key-1",
    ],
)
def test_stdout_is_json_and_nothing_else(
    command: str, flag: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/replay-identity":
            return httpx.Response(404, json={"detail": "Not Found"})
        return httpx.Response(200, json=ANSWER)

    client = SibylClient(base_url="http://testserver/api", auth_token="token")
    client._client = httpx.AsyncClient(
        base_url=client.base_url, transport=httpx.MockTransport(respond)
    )
    for module in ("org", "auth", "bot"):
        monkeypatch.setattr(f"sibyl_cli.{module}.get_client", lambda: client)

    result = CliRunner().invoke(app, [*command.split(), *flag])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == ANSWER
