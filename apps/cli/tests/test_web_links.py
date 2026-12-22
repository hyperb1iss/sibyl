"""Local viewer links follow the daemon's numeric port."""

import pytest

from sibyl_cli.web_links import net_url, web_base


@pytest.mark.parametrize("override", ["03334", "invalid", "0", "-1", "65536"])
def test_local_api_port_override(override: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIBYL_SERVER_PORT", override)
    monkeypatch.delenv("SIBYL_WEB_PORT", raising=False)
    server = "http://localhost:3334/api"
    assert web_base(server) == "http://localhost:3337"
    assert net_url(server) == "http://localhost:3337/net"


def test_custom_ports_only_rewrite_matching_local_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIBYL_SERVER_PORT", "013434")
    monkeypatch.setenv("SIBYL_WEB_PORT", "13437")
    assert web_base("http://[::1]:13434/api") == "http://[::1]:13437"
    assert web_base("http://localhost:3334/api") == "http://localhost:3334"
    assert web_base("https://example.test:13434/api") == "https://example.test:13434"
