from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from sibyl.api import access_log
from sibyl.api.app import create_api_app
from sibyl.api.routes.entity_mutations import create_entity
from sibyl.api.schemas import EntityCreate
from sibyl_core.models.entities import EntityType
from sibyl_core.observability import TelemetryRegistry


def test_http_exception_envelope_redacts_cross_tenant_ids() -> None:
    app = create_api_app()
    tenant_id = "a8b50c88-4b37-4101-a346-07fdc9719cf1"

    @app.get("/_test/project-denied")
    async def project_denied() -> None:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "project_access_denied",
                "message": "Requires contributor access to project",
                "details": {
                    "project_id": tenant_id,
                    "required_role": "contributor",
                    "actual_role": "viewer",
                    "token": "secret-token",
                },
            },
        )

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get(
        "/_test/project-denied",
        headers={"X-Request-ID": "req_cross_tenant"},
    )

    assert response.status_code == 403
    assert response.headers["X-Request-ID"] == "req_cross_tenant"
    body = response.json()
    assert body["error"] == "project_access_denied"
    assert body["request_id"] == "req_cross_tenant"
    assert body["details"] == {"expected": "contributor", "actual": "viewer"}
    assert tenant_id not in response.text
    assert "secret-token" not in response.text


@pytest.mark.parametrize("encoding", ["json", "data"])
@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("/auth/local/signup", {"email": "ada@example.com", "password": "hunter2-2"}, "name"),
        ("/auth/local/login", {"password": "hunter2-hunter2"}, "email"),
        ("/auth/device", {"interval": "soon"}, "interval"),
        ("/auth/device/token", {}, "device_code"),
    ],
)
def test_auth_routes_answer_a_bad_field_with_422(
    path: str, body: dict[str, str], field: str, encoding: str
) -> None:
    client = TestClient(create_api_app(), raise_server_exceptions=False)
    with (
        patch("sibyl.api.routes.auth._require_jwt_secret", return_value="secret"),
        patch("sibyl.api.routes.auth.require_local_auth_allowed", AsyncMock()),
    ):
        response = client.post(path, **{encoding: body})

    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"
    assert response.json()["details"]["field"] == f"body.{field}"
    assert "hunter2" not in response.text


def test_http_exception_envelope_keeps_the_exception_headers() -> None:
    app = create_api_app()

    @app.get("/_test/past-the-end")
    async def past_the_end() -> None:
        raise HTTPException(
            status_code=416,
            detail="Requested range is not satisfiable",
            headers={"Content-Range": "bytes */3006"},
        )

    response = TestClient(app, raise_server_exceptions=False).get("/_test/past-the-end")

    assert response.status_code == 416
    assert response.headers["Content-Range"] == "bytes */3006"
    assert response.json()["message"] == "Requested range is not satisfiable"


def test_an_unhandled_exception_is_logged_and_counted_as_a_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_api_app()
    registry = TelemetryRegistry()
    monkeypatch.setattr(access_log, "telemetry_registry", lambda: registry)

    @app.get("/_test/boom/{item}")
    async def boom(item: str) -> None:
        raise RuntimeError(item)

    with capture_logs() as logs:
        response = TestClient(app, raise_server_exceptions=False).get("/_test/boom/7")

    assert response.status_code == 500
    (line,) = [entry for entry in logs if entry["event"] == "request"]
    assert (line["path"], line["status"]) == ("/_test/boom/7", 500)
    (counted,) = [
        metric["labels"]
        for metric in registry.snapshot()["metrics"]
        if metric["name"] == "sibyl_api_requests_total"
    ]
    assert (counted["route"], counted["status"]) == ("/_test/boom/{item}", "500")


def test_unhandled_exception_envelope_hides_raw_details() -> None:
    app = create_api_app()
    raw_path = "/home/service/private/path"

    @app.get("/_test/boom")
    async def boom() -> None:
        sql = "SEL" + "ECT token FROM"
        raise RuntimeError(f"{sql} {raw_path}")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/_test/boom", headers={"X-Request-ID": "req_boom"})

    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "internal_error"
    assert body["request_id"] == "req_boom"
    assert "SELECT" not in response.text
    assert raw_path not in response.text


@pytest.mark.asyncio
async def test_create_entity_duplicate_uses_constraint_envelope() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    ctx = SimpleNamespace(user=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222")))
    request = MagicMock()
    request.headers = {}
    request.cookies = {}
    entity = EntityCreate(
        name="Existing",
        content="same name",
        entity_type=EntityType.EPISODE,
    )
    add_result = SimpleNamespace(
        success=False, id=None, message="Failed: taken", failure="name_taken"
    )

    with (
        patch("sibyl_core.tools.core.add", AsyncMock(return_value=add_result)),
        pytest.raises(HTTPException) as exc,
    ):
        await create_entity(
            request=request,
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["error"] == "constraint_violation"
    assert exc.value.detail["message"] == "duplicate entity name in scope"
    assert exc.value.detail["details"] == {
        "field": "name",
        "entity_type": "episode",
    }


@pytest.mark.asyncio
async def test_create_entity_forwards_skip_conflicts() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    ctx = SimpleNamespace(user=SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000222")))
    request = MagicMock()
    request.headers = {}
    request.cookies = {}
    entity = EntityCreate(
        name="Fast",
        content="latency-sensitive capture",
        entity_type=EntityType.PATTERN,
        skip_conflicts=True,
    )
    add = AsyncMock(return_value=SimpleNamespace(success=True, id="pattern_123"))

    with (
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.api.routes.entity_mutations.broadcast_event", AsyncMock()),
    ):
        response = await create_entity(
            request=request,
            entity=entity,
            org=org,
            ctx=ctx,
            content_session=None,
            sync=False,
        )

    assert response.id == "pattern_123"
    assert add.await_args.kwargs["skip_conflicts"] is True
