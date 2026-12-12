"""Links from the CLI into the web app.

The web app is served from the same origin as the API in every deployment
behind one ingress, so its base is the context's server URL with any ``/api``
path dropped. The local development stack is the exception: its API listens
on ``localhost:3334`` and the web app on ``localhost:3337``.
"""

from __future__ import annotations

import os
from urllib.parse import urlencode, urlsplit, urlunsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
LOCAL_API_PORT = 3334
LOCAL_WEB_PORT = 3337


def _local_port(name: str, default: int) -> int:
    value = os.getenv(name, "").strip().lstrip("0")
    if not value.isdecimal() or len(value) > 5:
        return default
    port = int(value)
    return port if 0 < port <= 65535 else default


def web_base(server_url: str) -> str:
    """The web app's base URL for a server or API URL."""
    parts = urlsplit(server_url.strip().rstrip("/"))
    path = parts.path.rstrip("/")
    if path.endswith("/api"):
        path = path[: -len("/api")]
    netloc = parts.netloc
    local_api = _local_port("SIBYL_SERVER_PORT", LOCAL_API_PORT)
    if parts.hostname in LOCAL_HOSTS and parts.port == local_api:
        host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
        web_port = _local_port("SIBYL_WEB_PORT", LOCAL_WEB_PORT)
        netloc = f"{host}:{web_port}"
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def net_url(server_url: str, channel: str | None = None, thread: str | None = None) -> str:
    """The web Net page, opened on a channel and thread when given."""
    query = {key: value for key, value in (("channel", channel), ("thread", thread)) if value}
    page = f"{web_base(server_url)}/net"
    return f"{page}?{urlencode(query)}" if query else page


__all__ = ["net_url", "web_base"]
