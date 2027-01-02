"""Every time in an answer says which zone it is in.

A browser reads a time without one as the local time of whoever looks at it, so
everybody away from UTC sees another moment. This test asks every route and
every tool that the server describes, as somebody without limits. So a new one
is asked without being named here.

An answer has to prove something, too: the test fails for a route that describes
a time (a field that ends in `_at`) and tells none, and for one that crashes, as
Python does when it compares a time that has a zone with one that has none. Runs
on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.

A due date is a day that somebody picked and has no zone, so no request here
sets one. What the server logs is faked here, and `test_routes_logs` is about it.
"""

from __future__ import annotations

import itertools
import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI

from sibyl.ai.llm.config_source import DBSettingsConfigSource
from sibyl.backup_ids import generate_backup_id
from sibyl.persistence.backups_common import BackupStatus
from sibyl.persistence.surreal.backups import create_backup_record, update_backup_record
from sibyl.services.settings import get_settings_service
from sibyl_core.ai.llm import config
from sibyl_core.backends.surreal.records import utcnow
from tests.test_every_read_agrees_store import (
    fields_of,
    read as read,  # noqa: PLC0414
)
from tests.test_every_route_keeps_limits_store import (
    PARTS,
    Caller,
    Requests,
    Stores,
    ask,
    fitting,
    operations,
    send,
    server as server,  # noqa: PLC0414
    signed_in,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414

ADA = Caller(lambda app: signed_in(app, app.ada), set(), set(), "shared", "shared")
# The name of a field, and the zone of the time in it.
TIME = re.compile(
    r"(\w+)\W+\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?![\d:.])(Z|[+-]\d\d:?\d\d)?"
)
# It describes a time that no request here can make it tell: an experiment has to run first.
NO_TIME_TO_TELL = {"POST /memory/eval/experiments/{experiment_id}/consolidate"}
# No jobs run here, and nobody set up a sign-in with GitHub.
CANNOT_ANSWER = {
    "GET /auth/github",
    "GET /backups/jobs/{job_id}",
    "GET /health/ready",
    "GET /jobs/{job_id}",
    "POST /jobs/status",
}


async def do_what_nobody_did_yet(app: SimpleNamespace, token: str) -> str:
    """Give the rest of the world its times, and return the ID of a backup."""
    await app.content.execute_query(
        "UPDATE crawl_sources SET last_crawled_at = time::now() WHERE uuid = $manual;",
        manual=app.manual,
    )
    backup = generate_backup_id(app.id)
    await create_backup_record(
        org_id=UUID(app.id), backup_id=backup, include_graph=True, created_by_user_id=UUID(app.ada)
    )
    await update_backup_record(
        backup, status=BackupStatus.COMPLETED.value, started_at=utcnow(), completed_at=utcnow()
    )
    await ask(app, token, "GET", f"/memory/inspect/{app.captures['shared']}")
    await ask(app, token, "POST", f"/orgs/{app.slug}/invitations", email="iris@example.test")
    await ask(app, token, "POST", "/auth/api-keys", name="A key that ends", expires_days=7)
    return backup


def routes_that_describe_a_time(api: FastAPI) -> set[str]:
    described = api.openapi()
    models = described["components"]["schemas"]
    return {
        f"{method.upper()} {path}"
        for path, methods in described["paths"].items()
        for method, operation in methods.items()
        for answer in operation["responses"].values()
        for body in answer.get("content", {}).values()
        if any(name.endswith("_at") for name in fields_of(body.get("schema"), models))
    }


@pytest.mark.parametrize("part", range(PARTS))
async def test_no_route_or_tool_answers_with_a_time_without_a_zone(
    server: SimpleNamespace, part: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, token = server, await ADA.credential(server)
    # As a server does at its start. This one says when it read a setting.
    monkeypatch.setattr(config, "_config_source", DBSettingsConfigSource(get_settings_service()))
    backup = await do_what_nobody_did_yet(app, token)
    requests, stores = Requests(app, ADA), await Stores(app).open()
    # Another embedding model would close the stores of this test.
    requests.values |= {"backup_id": backup, "expires_days": 7, "settings.embedding_model": None}
    describe_a_time = routes_that_describe_a_time(app.api)
    without_zone, silent, crashed = set(), set(), set()
    for operation in (await operations(app.api, app.tools))[part::PARTS]:
        told = []
        # One with the fields that it needs, and one with every field that has a value.
        for request in itertools.islice(requests.of(operation), 2):
            status, text, _ = await send(app, token, operation, fitting(app, operation, request))
            told += TIME.findall(text)
            if status >= 500 and operation.name not in CANNOT_ANSWER:
                crashed.add(f"{operation.name}: {status} {text[:200]}")
        without_zone |= {f"{operation.name}: {name}" for name, zone in told if not zone}
        if not told and operation.name in describe_a_time:
            silent.add(operation.name)
        if operation.method != "GET":
            await stores.undo()
    assert (without_zone, silent - NO_TIME_TO_TELL, crashed) == (set(), set(), set())
