from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from sagentclaw.agent.tools import default_tool_registry
from sagentclaw.agent.tools.aiops import PrometheusQueryTool, PrometheusRangeQueryTool
from sagentclaw.aiops.incidents import Incident, IncidentStore
from sagentclaw.api import APIDeps, create_app
from sagentclaw.config.schema import AIOpsPrometheusConfig, Settings
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver


def _alertmanager_payload() -> dict[str, Any]:
    return {
        "status": "firing",
        "groupKey": "{}:{alertname=\"HighErrorRate\", service=\"checkout\"}",
        "commonLabels": {
            "alertname": "HighErrorRate",
            "service": "checkout",
            "severity": "critical",
        },
        "commonAnnotations": {
            "summary": "checkout error rate is above SLO",
        },
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighErrorRate",
                    "service": "checkout",
                    "pod": "checkout-7df",
                },
                "annotations": {"description": "5xx ratio > 10%"},
                "startsAt": "2026-06-01T04:00:00Z",
                "generatorURL": "https://prom.example/graph",
                "fingerprint": "abc123",
            }
        ],
    }


def test_alertmanager_payload_normalizes_to_incident() -> None:
    incident = Incident.from_alertmanager(_alertmanager_payload())
    assert incident.source == "alertmanager"
    assert incident.status == "firing"
    assert incident.title == "checkout error rate is above SLO"
    assert incident.severity == "critical"
    assert incident.service == "checkout"
    assert incident.alerts[0].labels["pod"] == "checkout-7df"


def test_incident_store_append_list_get(tmp_path: Path) -> None:
    store = IncidentStore(tmp_path / "incidents.jsonl")
    incident = Incident.from_alertmanager(_alertmanager_payload())
    store.append(incident)

    rows = store.list()
    assert rows[0]["id"] == incident.id
    assert rows[0]["service"] == "checkout"
    assert store.get(incident.id)["severity"] == "critical"  # type: ignore[index]


@pytest.fixture
async def aiops_server(tmp_path: Path, unused_tcp_port):
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    registry.get_or_create("u_alice", display_name="Alice")
    policy = PermissionPolicy(factory, cache_ttl=0.0)
    settings = Settings(
        workspace_root=tmp_path / "ws",
        users_db_path=tmp_path / "users.db",
        aiops={
            "alertmanager_webhook_token": "secret",
            "incident_store_path": tmp_path / "incidents.jsonl",
            "prometheus": {
                "base_url": "https://prom.example",
            },
        },
    )
    deps = APIDeps(
        provider=None,
        model="test",
        tool_registry=default_tool_registry(policy=policy),
        workspace_resolver=WorkspaceResolver(tmp_path / "ws"),
        session_factory=factory,
        user_registry=registry,
        permissions=policy,
        settings=settings,
    )
    api_app = create_app(deps)
    runner = aiohttp.web.AppRunner(api_app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()
    yield f"http://127.0.0.1:{unused_tcp_port}"
    await runner.cleanup()


async def test_alertmanager_webhook_requires_token(aiops_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{aiops_server}/v1/aiops/alertmanager/webhook",
            json=_alertmanager_payload(),
        ) as resp:
            assert resp.status == 401


async def test_alertmanager_webhook_persists_and_lists_incident(aiops_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{aiops_server}/v1/aiops/alertmanager/webhook",
            headers={"X-SAgentClaw-AIOps-Token": "secret"},
            json=_alertmanager_payload(),
        ) as resp:
            assert resp.status == 202
            body = await resp.json()
            incident_id = body["incident"]["id"]
            assert body["incident"]["service"] == "checkout"

        async with session.get(
            f"{aiops_server}/v1/aiops/incidents",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["data"][0]["id"] == incident_id


async def test_prometheus_query_tool_returns_json(monkeypatch) -> None:
    class _FakeResponse:
        text = json.dumps({"status": "success"})

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"status": "success", "data": {"result": []}}

    class _FakeClient:
        def __init__(self, *, timeout: int) -> None:
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url: str, *, params: dict[str, str], headers: dict[str, str]):
            assert url == "https://prom.example/api/v1/query"
            assert params["query"] == "up"
            assert headers["Authorization"] == "Bearer token"
            return _FakeResponse()

    monkeypatch.setattr("sagentclaw.agent.tools.aiops.validate_url_target", lambda *_args, **_kw: (True, ""))
    monkeypatch.setattr("sagentclaw.agent.tools.aiops.httpx.AsyncClient", _FakeClient)

    tool = PrometheusQueryTool(AIOpsPrometheusConfig(
        base_url="https://prom.example",
        bearer_token="token",
    ))
    result = await tool.execute(query="up")
    assert json.loads(result)["status"] == "success"


async def test_prometheus_range_query_tool_returns_windowed_json(monkeypatch) -> None:
    class _FakeResponse:
        text = json.dumps({"status": "success"})

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    class _FakeClient:
        def __init__(self, *, timeout: int) -> None:
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url: str, *, params: dict[str, str], headers: dict[str, str]):
            assert url == "https://prom.example/api/v1/query_range"
            assert params == {
                "query": "rate(http_requests_total[5m])",
                "start": "2026-06-01T04:00:00+00:00",
                "end": "2026-06-01T04:30:00+00:00",
                "step": "60",
            }
            assert headers["Authorization"] == "Bearer token"
            return _FakeResponse()

    monkeypatch.setattr("sagentclaw.agent.tools.aiops.validate_url_target", lambda *_args, **_kw: (True, ""))
    monkeypatch.setattr("sagentclaw.agent.tools.aiops.httpx.AsyncClient", _FakeClient)

    tool = PrometheusRangeQueryTool(AIOpsPrometheusConfig(
        base_url="https://prom.example",
        bearer_token="token",
    ))
    result = await tool.execute(
        query="rate(http_requests_total[5m])",
        start="2026-06-01T04:00:00+00:00",
        end="2026-06-01T04:30:00+00:00",
        step_seconds=60,
    )
    payload = json.loads(result)
    assert payload["query"] == "rate(http_requests_total[5m])"
    assert payload["response"]["data"]["resultType"] == "matrix"


async def test_prometheus_private_endpoint_requires_explicit_allowed_cidr(monkeypatch) -> None:
    async def _unexpected_get(*_args, **_kw):
        raise AssertionError("HTTP request should not be sent for blocked private endpoint")

    class _FakeClient:
        def __init__(self, *, timeout: int) -> None:
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        get = _unexpected_get

    monkeypatch.setattr("sagentclaw.agent.tools.aiops.httpx.AsyncClient", _FakeClient)

    blocked_tool = PrometheusQueryTool(AIOpsPrometheusConfig(base_url="http://192.168.3.7:9090"))
    blocked_result = await blocked_tool.execute(query="up")
    assert "Prometheus URL rejected by SSRF guard" in blocked_result

    class _AllowedResponse:
        text = json.dumps({"status": "success"})

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"status": "success", "data": {"result": []}}

    async def _allowed_get(self, url: str, *, params: dict[str, str], headers: dict[str, str]):
        assert url == "http://192.168.3.7:9090/api/v1/query"
        return _AllowedResponse()

    _FakeClient.get = _allowed_get
    allowed_tool = PrometheusQueryTool(AIOpsPrometheusConfig(
        base_url="http://192.168.3.7:9090",
        allowed_cidrs=["192.168.3.7/32"],
    ))
    allowed_result = await allowed_tool.execute(query="up")
    assert json.loads(allowed_result)["status"] == "success"


async def test_prometheus_evidence_api_returns_metric_cards(aiops_server: str, monkeypatch) -> None:
    async def _fake_execute(self, *, query: str, **_kw):
        value = "0.02" if "5.." in query else "1"
        return json.dumps({
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {}, "value": [1780293775.102, value]}],
            },
        })

    monkeypatch.setattr("sagentclaw.agent.tools.aiops.PrometheusQueryTool.execute", _fake_execute)

    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{aiops_server}/v1/aiops/prometheus/evidence?service=checkout",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["service"] == "checkout"
            assert body["data"][0]["label"] == "5xx rate"
            assert body["data"][0]["value"] == "2.00%"


async def test_prometheus_resources_api_returns_resource_cards(aiops_server: str, monkeypatch) -> None:
    async def _fake_execute(self, *, query: str, **_kw):
        if "memory" in query.lower() or "FB_USED" in query:
            value = str(512 * 1024 * 1024)
        elif "GPU_UTIL" in query or "volume" in query:
            value = "0.42"
        else:
            value = "1"
        return json.dumps({
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {}, "value": [1780293775.102, value]}],
            },
        })

    monkeypatch.setattr("sagentclaw.agent.tools.aiops.PrometheusQueryTool.execute", _fake_execute)

    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{aiops_server}/v1/aiops/prometheus/resources?service=checkout",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            labels = [row["label"] for row in body["data"]]
            assert "CPU" in labels
            assert "Memory" in labels
            assert "GPU" in labels
            assert "Storage" in labels
