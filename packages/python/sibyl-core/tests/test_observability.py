from __future__ import annotations

from sibyl_core.observability import TelemetryRegistry, safe_label


def test_api_request_metrics_include_summary_and_prometheus_output() -> None:
    registry = TelemetryRegistry(started_at=1.0)

    registry.record_api_request(
        method="get",
        route="/api/tasks/{task_id}",
        status_code=200,
        duration_ms=12.5,
    )
    registry.record_api_request(
        method="post",
        route="/api/tasks",
        status_code=503,
        duration_ms=25.0,
    )

    snapshot = registry.snapshot()
    api_summary = snapshot["summaries"]["api"]

    assert api_summary["count"] == 2
    assert api_summary["errors"] == 1
    assert api_summary["p95_ms"] > 0

    prometheus = registry.prometheus_text()
    assert "sibyl_api_requests_total" in prometheus
    assert 'route="/api/tasks/{task_id}"' in prometheus
    assert "sibyl_api_request_duration_ms{" in prometheus
    assert 'quantile="0.5"' in prometheus
    assert prometheus.count("# TYPE sibyl_api_requests_total counter") == 1


def test_an_answer_that_blames_the_request_is_not_a_failure() -> None:
    registry = TelemetryRegistry()
    for status_code in (200, 401, 404, 409, 422, 429, 503):
        registry.record_api_request(
            method="get", route="/api/tasks", status_code=status_code, duration_ms=1.0
        )
    registry.record_search_operation(surface="search", status="refused", duration_ms=1.0)
    registry.record_search_operation(surface="search", status="error", duration_ms=1.0)

    snapshot = registry.snapshot()

    assert snapshot["summaries"]["api"]["count"] == 7
    assert snapshot["summaries"]["api"]["errors"] == 1
    assert snapshot["summaries"]["search"]["errors"] == 1
    assert snapshot["trends"][-1]["error_rate"] == round(1 / 7, 4)


def test_surreal_query_metrics_do_not_expose_query_text_or_params() -> None:
    registry = TelemetryRegistry()

    registry.record_surreal_query(
        client="graph",
        database="graph",
        statement="select",
        query_hash="abc123",
        elapsed_ms=900.0,
        status="ok",
        slow=True,
    )

    payload = str(registry.snapshot())

    assert "abc123" in payload
    assert "SELECT" not in payload
    assert "secret" not in payload
    assert registry.snapshot()["summaries"]["surreal"]["slow"] == 1


def test_safe_label_bounds_cardinality_shape() -> None:
    assert (
        safe_label(" /api/memory/raw?token=secret value ") == "/api/memory/raw_token_secret_value"
    )
    assert len(safe_label("x" * 500)) == 120
