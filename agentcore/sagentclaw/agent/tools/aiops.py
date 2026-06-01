"""AIOps observability tools."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin

import httpx

from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import IntegerSchema, StringSchema, tool_parameters_schema
from sagentclaw.config.schema import AIOpsPrometheusConfig
from sagentclaw.security.network import validate_url_target


def _prometheus_headers(config: AIOpsPrometheusConfig) -> dict[str, str]:
    headers = {}
    if config.bearer_token:
        headers["Authorization"] = f"Bearer {config.bearer_token}"
    return headers


def _prometheus_endpoint(base_url: str, api_path: str) -> str:
    return urljoin(f"{base_url.strip().rstrip('/')}/", api_path)


def _validate_prometheus_endpoint(endpoint: str, config: AIOpsPrometheusConfig) -> str | None:
    ok, reason = validate_url_target(endpoint, allowed_cidrs=config.allowed_cidrs)
    if not ok:
        return f"Error: Prometheus URL rejected by SSRF guard: {reason}"
    return None


@tool_parameters(
    tool_parameters_schema(
        query=StringSchema("PromQL expression to execute."),
        time=StringSchema("Optional RFC3339 or Unix timestamp evaluation time.", nullable=True),
        timeout=IntegerSchema(
            30,
            description="HTTP timeout in seconds for this query.",
            minimum=1,
            maximum=120,
        ),
        required=["query"],
    )
)
class PrometheusQueryTool(Tool):
    """Run read-only instant PromQL queries against Prometheus."""

    name = "prometheus_query"
    description = (
        "Run a read-only Prometheus instant query. Use it to collect metric evidence "
        "for AIOps incident diagnosis. Returns the Prometheus API JSON response."
    )

    def __init__(self, config: AIOpsPrometheusConfig | None = None) -> None:
        self.config = config or AIOpsPrometheusConfig()

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        *,
        query: str,
        time: str | None = None,
        timeout: int | None = None,
        **_kw: Any,
    ) -> str:
        base_url = self.config.base_url.strip().rstrip("/")
        if not base_url:
            return "Error: prometheus.base_url is not configured"

        endpoint = _prometheus_endpoint(base_url, "api/v1/query")
        endpoint_error = _validate_prometheus_endpoint(endpoint, self.config)
        if endpoint_error:
            return endpoint_error

        params: dict[str, str] = {"query": query}
        if time:
            params["time"] = time
        try:
            async with httpx.AsyncClient(timeout=timeout or self.config.timeout) as client:
                resp = await client.get(
                    endpoint,
                    params=params,
                    headers=_prometheus_headers(self.config),
                )
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            return f"Error: Prometheus query failed: {type(exc).__name__}: {exc}"

        try:
            payload = resp.json()
        except ValueError:
            return f"Error: Prometheus returned non-JSON response: {resp.text[:500]}"
        return json.dumps(payload, ensure_ascii=False)[:16_000]


@tool_parameters(
    tool_parameters_schema(
        query=StringSchema("PromQL expression to execute over a time range."),
        window_minutes=IntegerSchema(
            30,
            description="Lookback window in minutes when start/end are not supplied.",
            minimum=1,
            maximum=10080,
        ),
        step_seconds=IntegerSchema(
            60,
            description="Query resolution step in seconds.",
            minimum=5,
            maximum=3600,
        ),
        start=StringSchema(
            "Optional RFC3339 or Unix timestamp range start. Overrides window_minutes.",
            nullable=True,
        ),
        end=StringSchema(
            "Optional RFC3339 or Unix timestamp range end. Defaults to now.",
            nullable=True,
        ),
        timeout=IntegerSchema(
            30,
            description="HTTP timeout in seconds for this query.",
            minimum=1,
            maximum=120,
        ),
        required=["query"],
    )
)
class PrometheusRangeQueryTool(Tool):
    """Run read-only PromQL range queries for conversational metric diagnosis."""

    name = "prometheus_range_query"
    description = (
        "Run a read-only Prometheus range query over a time window. Use it when the user "
        "asks about trends, spikes, P95/P99 latency, error-rate changes, saturation, or "
        "anything phrased as 'recently', 'last N minutes', or 'during the incident'. "
        "Returns the Prometheus API JSON response plus the effective time window."
    )

    def __init__(self, config: AIOpsPrometheusConfig | None = None) -> None:
        self.config = config or AIOpsPrometheusConfig()

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        *,
        query: str,
        window_minutes: int = 30,
        step_seconds: int = 60,
        start: str | None = None,
        end: str | None = None,
        timeout: int | None = None,
        **_kw: Any,
    ) -> str:
        base_url = self.config.base_url.strip().rstrip("/")
        if not base_url:
            return "Error: prometheus.base_url is not configured"

        effective_end = end or datetime.now(UTC).isoformat()
        effective_start = start or (
            datetime.fromisoformat(effective_end.replace("Z", "+00:00"))
            - timedelta(minutes=window_minutes)
        ).isoformat()

        endpoint = _prometheus_endpoint(base_url, "api/v1/query_range")
        endpoint_error = _validate_prometheus_endpoint(endpoint, self.config)
        if endpoint_error:
            return endpoint_error

        params: dict[str, str] = {
            "query": query,
            "start": effective_start,
            "end": effective_end,
            "step": str(step_seconds),
        }
        try:
            async with httpx.AsyncClient(timeout=timeout or self.config.timeout) as client:
                resp = await client.get(
                    endpoint,
                    params=params,
                    headers=_prometheus_headers(self.config),
                )
                resp.raise_for_status()
        except ValueError as exc:
            return f"Error: invalid time range for Prometheus query: {exc}"
        except httpx.HTTPError as exc:
            return f"Error: Prometheus range query failed: {type(exc).__name__}: {exc}"

        try:
            payload = resp.json()
        except ValueError:
            return f"Error: Prometheus returned non-JSON response: {resp.text[:500]}"
        result = {
            "query": query,
            "start": effective_start,
            "end": effective_end,
            "step_seconds": step_seconds,
            "response": payload,
        }
        return json.dumps(result, ensure_ascii=False)[:24_000]
