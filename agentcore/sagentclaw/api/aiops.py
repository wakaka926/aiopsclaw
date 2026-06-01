"""AIOps HTTP APIs for incident intake and retrieval."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from sagentclaw.agent.tools.aiops import PrometheusQueryTool
from sagentclaw.aiops.incidents import Incident
from sagentclaw.api import error_json, require_user


def _incident_store(request: web.Request):
    store = request.app.get("aiops_incident_store")
    if store is None:
        raise web.HTTPServiceUnavailable(
            text='{"error":{"message":"AIOps incident store is not configured","type":"server_error","code":503}}',
            content_type="application/json",
        )
    return store


def _check_webhook_token(request: web.Request) -> web.Response | None:
    settings = request.app["deps"].settings
    expected = ""
    if settings is not None:
        expected = settings.aiops.alertmanager_webhook_token
    if not expected:
        return None
    actual = request.headers.get("X-SAgentClaw-AIOps-Token", "")
    if actual != expected:
        return error_json(401, "invalid AIOps webhook token")
    return None


async def handle_alertmanager_webhook(request: web.Request) -> web.Response:
    """Receive an Alertmanager webhook and persist a normalized incident."""
    token_error = _check_webhook_token(request)
    if token_error is not None:
        return token_error
    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")
    if not isinstance(body, dict):
        return error_json(400, "JSON body must be an object")

    incident = Incident.from_alertmanager(body)
    _incident_store(request).append(incident)
    return web.json_response({
        "accepted": True,
        "incident": incident.to_dict(),
        "next_action": (
            "Open a chat session and ask the AIOps RCA skill to investigate this incident id, "
            "or query /v1/aiops/incidents/{id} for the normalized payload."
        ),
    }, status=202)


async def handle_list_incidents(request: web.Request) -> web.Response:
    require_user(request)
    raw_limit = request.query.get("limit", "50")
    try:
        limit = min(max(int(raw_limit), 1), 200)
    except ValueError:
        return error_json(400, "limit must be an integer")
    return web.json_response({
        "object": "list",
        "data": _incident_store(request).list(limit=limit),
    })


async def handle_get_incident(request: web.Request) -> web.Response:
    require_user(request)
    incident = _incident_store(request).get(request.match_info["incident_id"])
    if incident is None:
        return error_json(404, "incident not found", "not_found")
    return web.json_response(incident)


def _latest_numeric_value(payload: dict[str, Any]) -> float | None:
    results = payload.get("data", {}).get("result")
    if not isinstance(results, list) or not results:
        return None
    values: list[float] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        raw_value = item.get("value")
        if isinstance(raw_value, list) and len(raw_value) >= 2:
            try:
                values.append(float(raw_value[1]))
            except (TypeError, ValueError):
                continue
    if not values:
        return None
    return sum(values)


def _vector_results(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results = payload.get("data", {}).get("result")
    return results if isinstance(results, list) else []


def _result_value(item: dict[str, Any]) -> float | None:
    raw_value = item.get("value")
    if isinstance(raw_value, list) and len(raw_value) >= 2:
        try:
            return float(raw_value[1])
        except (TypeError, ValueError):
            return None
    return None


def _format_percent(value: float | None) -> str:
    if value is None:
        return "No data"
    return f"{value * 100:.2f}%"


def _format_seconds(value: float | None) -> str:
    if value is None:
        return "No data"
    if value < 1:
        return f"{value * 1000:.0f}ms"
    return f"{value:.2f}s"


def _format_bytes(value: float | None) -> str:
    if value is None:
        return "No data"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    current = float(value)
    for unit in units:
        if abs(current) < 1024 or unit == units[-1]:
            return f"{current:.1f} {unit}"
        current /= 1024
    return f"{current:.1f} TiB"


def _service_regex(service: str) -> str:
    if service in {"", "__all__", "all", "*"}:
        return ""
    escaped = service.replace("\\", "\\\\").replace('"', '\\"')
    return f".*{escaped}.*"


def _host_from_instance(instance: str) -> str:
    return instance.rsplit(":", 1)[0] if ":" in instance else instance


def _selector(metric: str, service_regex: str, labels: list[str], extra: str = "") -> str:
    if not service_regex:
        return f"{metric}{{{extra}}}" if extra else metric
    selectors = []
    for label in labels:
        body = f'{label}=~"{service_regex}"'
        if extra:
            body = f"{body},{extra}"
        selectors.append(f'{metric}{{{body}}}')
    return " or ".join(selectors)


async def _run_prometheus_query(tool: PrometheusQueryTool, query: str) -> dict[str, Any]:
    raw = await tool.execute(query=query)
    if raw.startswith("Error:"):
        return {"ok": False, "query": query, "error": raw}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "query": query, "error": "Prometheus returned invalid JSON"}
    return {
        "ok": True,
        "query": query,
        "response": payload,
        "value": _latest_numeric_value(payload),
    }


async def handle_prometheus_evidence(request: web.Request) -> web.Response:
    """Return a small Prometheus evidence bundle for the selected service."""
    require_user(request)
    deps = request.app["deps"]
    settings = deps.settings
    if settings is None or not settings.aiops.prometheus.base_url:
        return error_json(503, "prometheus.base_url is not configured", "server_error")

    service = (request.query.get("service") or "__all__").strip()
    if not service:
        service = "__all__"
    window = (request.query.get("window") or "5m").strip()
    if not window.replace("m", "").replace("h", "").isdigit():
        return error_json(400, "window must look like 5m or 1h")

    service_match = _service_regex(service)
    http_selector = _selector(
        "http_requests_total",
        service_match,
        ["service", "job", "app", "name"],
    )
    http_5xx_selector = _selector(
        "http_requests_total",
        service_match,
        ["service", "job", "app", "name"],
        'status=~"5.."',
    )
    latency_selector = _selector(
        "http_request_duration_seconds_bucket",
        service_match,
        ["service", "job", "app", "name"],
    )
    queries = {
        "5xx rate": (
            f"sum(rate(({http_5xx_selector})[{window}])) "
            f"/ clamp_min(sum(rate(({http_selector})[{window}])), 1)"
        ),
        "P99 latency": (
            "histogram_quantile(0.99, "
            f"sum(rate(({latency_selector})[{window}])) by (le))"
        ),
        "CPU usage": (
            "sum(rate(("
            + _selector(
                "container_cpu_usage_seconds_total",
                service_match,
                ["name", "container", "pod", "job", "container_label_com_docker_compose_service"],
                'id!="/"',
            )
            + f")[{window}]))"
        ),
        "Service up": (
            "avg("
            + _selector("up", service_match, ["job", "instance"])
            + ")"
        ),
    }

    tool = PrometheusQueryTool(settings.aiops.prometheus)
    rows = []
    for label, query in queries.items():
        result = await _run_prometheus_query(tool, query)
        value = result.get("value")
        formatted = str(value if value is not None else "No data")
        state = "neutral"
        if label == "5xx rate":
            formatted = _format_percent(value)
            state = "bad" if value is not None and value >= 0.01 else "good"
        elif label == "P99 latency":
            formatted = _format_seconds(value)
            state = "warn" if value is not None and value >= 1 else "good"
        elif label == "CPU usage":
            formatted = "No data" if value is None else f"{value:.3f} cores"
            state = "warn" if value is not None and value >= 1 else "neutral"
        elif label == "Service up":
            formatted = "No data" if value is None else f"{value:.0%}"
            state = "bad" if value is not None and value < 1 else "good"
        rows.append({
            "label": label,
            "value": formatted,
            "raw_value": value,
            "state": state,
            "query": query,
            "ok": result["ok"],
            "error": result.get("error", ""),
        })

    return web.json_response({
        "service": "全部服务" if service in {"__all__", "all", "*"} else service,
        "window": window,
        "data": rows,
    })


async def handle_prometheus_resources(request: web.Request) -> web.Response:
    """Return service-oriented CPU/GPU/memory/storage posture from Prometheus."""
    require_user(request)
    deps = request.app["deps"]
    settings = deps.settings
    if settings is None or not settings.aiops.prometheus.base_url:
        return error_json(503, "prometheus.base_url is not configured", "server_error")

    service = (request.query.get("service") or "__all__").strip()
    if not service:
        service = "__all__"
    window = (request.query.get("window") or "5m").strip()
    if not window.replace("m", "").replace("h", "").isdigit():
        return error_json(400, "window must look like 5m or 1h")

    service_match = _service_regex(service)
    container_filter = 'job="191-container",id!="/"'
    if service_match:
        container_filter = f'{container_filter},name=~"{service_match}"'
    storage_query = (
        f'sum(kubelet_volume_stats_used_bytes{{persistentvolumeclaim=~"{service_match}"}}) '
        f'/ clamp_min(sum(kubelet_volume_stats_capacity_bytes{{persistentvolumeclaim=~"{service_match}"}}), 1)'
        if service_match
        else (
            '1 - (sum(node_filesystem_avail_bytes{job=~"191-node|prometheus.scrape.node_exporter",'
            'fstype!~"tmpfs|overlay|squashfs",mountpoint!~"/run.*|/var/lib/docker.*"}) '
            '/ clamp_min(sum(node_filesystem_size_bytes{job=~"191-node|prometheus.scrape.node_exporter",'
            'fstype!~"tmpfs|overlay|squashfs",mountpoint!~"/run.*|/var/lib/docker.*"}), 1))'
        )
    )
    queries = {
        "CPU": {
            "unit": "cores",
            "query": f"sum(rate(container_cpu_usage_seconds_total{{{container_filter}}}[{window}]))",
        },
        "Memory": {
            "unit": "bytes",
            "query": f"sum(container_memory_working_set_bytes{{{container_filter}}})",
        },
        "Storage": {
            "unit": "percent",
            "query": storage_query,
        },
        "Pod Restarts": {
            "unit": "count",
            "query": (
                'sum(increase(container_oom_events_total{job="191-container"}[1h]))'
                if not service_match
                else f'sum(increase(container_oom_events_total{{job="191-container",name=~"{service_match}"}}[1h]))'
            ),
        },
    }

    tool = PrometheusQueryTool(settings.aiops.prometheus)
    cards = []
    for label, spec in queries.items():
        result = await _run_prometheus_query(tool, spec["query"])
        value = result.get("value")
        unit = spec["unit"]
        formatted = "No data"
        state = "neutral"
        risk = "No matching Prometheus series"
        if value is not None:
            if unit == "bytes":
                formatted = _format_bytes(value)
                state = "warn" if value > 8 * 1024 * 1024 * 1024 else "good"
                risk = "High memory footprint" if state == "warn" else "Normal"
            elif unit == "percent":
                formatted = _format_percent(value)
                state = "bad" if value >= 0.9 else "warn" if value >= 0.75 else "good"
                risk = "Capacity risk" if state == "bad" else "Watch" if state == "warn" else "Normal"
            elif unit == "cores":
                formatted = f"{value:.3f} cores"
                state = "warn" if value >= 1 else "good"
                risk = "CPU saturation possible" if state == "warn" else "Normal"
            else:
                formatted = f"{value:.0f}"
                state = "warn" if value > 0 else "good"
                risk = "Recent restarts detected" if state == "warn" else "Normal"
        cards.append({
            "label": label,
            "value": formatted,
            "raw_value": value,
            "state": state,
            "risk": risk,
            "query": spec["query"],
            "ok": result["ok"],
            "error": result.get("error", ""),
        })

    return web.json_response({
        "service": "全部服务" if service in {"__all__", "all", "*"} else service,
        "window": window,
        "data": cards,
    })


async def handle_prometheus_servers(request: web.Request) -> web.Response:
    """Discover monitored servers from Prometheus targets."""
    require_user(request)
    deps = request.app["deps"]
    settings = deps.settings
    if settings is None or not settings.aiops.prometheus.base_url:
        return error_json(503, "prometheus.base_url is not configured", "server_error")

    tool = PrometheusQueryTool(settings.aiops.prometheus)
    result = await _run_prometheus_query(tool, 'up{job=~".*(node|container|gpu|cadvisor|dcgm).*|191-.*"}')
    response = result.get("response")
    servers: dict[str, dict[str, Any]] = {}
    if isinstance(response, dict):
        for item in _vector_results(response):
            metric = item.get("metric") if isinstance(item, dict) and isinstance(item.get("metric"), dict) else {}
            instance = str(metric.get("instance") or "")
            job = str(metric.get("job") or "")
            if not instance:
                continue
            host = _host_from_instance(instance)
            if host == "127.0.0.1":
                host = "192.168.3.191"
            server = servers.setdefault(host, {"host": host, "name": host, "instances": [], "roles": []})
            if instance not in server["instances"]:
                server["instances"].append(instance)
            role = "gpu" if "gpu" in job or "dcgm" in job else "container" if "container" in job or "cadvisor" in job else "node"
            if role not in server["roles"]:
                server["roles"].append(role)

    return web.json_response({"data": sorted(servers.values(), key=lambda item: item["host"])})


async def handle_prometheus_server_status(request: web.Request) -> web.Response:
    """Return host-level resource posture for one server."""
    require_user(request)
    deps = request.app["deps"]
    settings = deps.settings
    if settings is None or not settings.aiops.prometheus.base_url:
        return error_json(503, "prometheus.base_url is not configured", "server_error")

    host = (request.query.get("host") or "").strip()
    if not host:
        return error_json(400, "host query parameter is required")
    window = (request.query.get("window") or "5m").strip()
    if not window.replace("m", "").replace("h", "").isdigit():
        return error_json(400, "window must look like 5m or 1h")
    escaped_host = host.replace("\\", "\\\\").replace('"', '\\"')
    instance_match = f"{escaped_host}:.*"
    queries = {
        "CPU": {
            "unit": "percent",
            "query": f'1 - avg(rate(node_cpu_seconds_total{{instance=~"{instance_match}",mode="idle"}}[{window}]))',
        },
        "Memory": {
            "unit": "percent",
            "query": f'1 - (sum(node_memory_MemAvailable_bytes{{instance=~"{instance_match}"}}) / clamp_min(sum(node_memory_MemTotal_bytes{{instance=~"{instance_match}"}}), 1))',
        },
        "Storage": {
            "unit": "percent",
            "query": f'1 - (sum(node_filesystem_avail_bytes{{instance=~"{instance_match}",fstype!~"tmpfs|overlay|squashfs",mountpoint!~"/run.*|/var/lib/docker.*"}}) / clamp_min(sum(node_filesystem_size_bytes{{instance=~"{instance_match}",fstype!~"tmpfs|overlay|squashfs",mountpoint!~"/run.*|/var/lib/docker.*"}}), 1))',
        },
        "Load1": {"unit": "number", "query": f'avg(node_load1{{instance=~"{instance_match}"}})'},
        "Containers": {"unit": "count", "query": f'count(container_last_seen{{instance=~"{instance_match}",name!=""}})'},
    }

    tool = PrometheusQueryTool(settings.aiops.prometheus)
    rows = []
    for label, spec in queries.items():
        result = await _run_prometheus_query(tool, spec["query"])
        value = result.get("value")
        formatted = "No data"
        state = "neutral"
        risk = "No matching Prometheus series"
        if value is not None:
            if spec["unit"] == "percent":
                formatted = _format_percent(value)
                state = "bad" if value >= 0.9 else "warn" if value >= 0.75 else "good"
                risk = "Capacity risk" if state == "bad" else "Watch" if state == "warn" else "Normal"
            elif spec["unit"] == "count":
                formatted = f"{value:.0f}"
                state = "good"
                risk = "Normal"
            else:
                formatted = f"{value:.2f}"
                state = "warn" if value >= 8 else "good"
                risk = "Watch" if state == "warn" else "Normal"
        rows.append({
            "label": label,
            "value": formatted,
            "raw_value": value,
            "state": state,
            "risk": risk,
            "query": spec["query"],
            "ok": result["ok"],
            "error": result.get("error", ""),
        })
    return web.json_response({"host": host, "data": rows})


async def handle_prometheus_gpus(request: web.Request) -> web.Response:
    """Return per-GPU posture from DCGM exporter metrics."""
    require_user(request)
    deps = request.app["deps"]
    settings = deps.settings
    if settings is None or not settings.aiops.prometheus.base_url:
        return error_json(503, "prometheus.base_url is not configured", "server_error")

    host = (request.query.get("host") or "").strip()
    gpu_filter = 'job=~"191-gpu|prometheus.scrape.dcgm"'
    if host:
        escaped_host = host.replace("\\", "\\\\").replace('"', '\\"')
        gpu_filter = f'{gpu_filter},instance=~"{escaped_host}:.*"'
    queries = {
        "util": (
            f"max by (gpu,device,modelName,UUID) (DCGM_FI_DEV_GPU_UTIL{{{gpu_filter}}})"
        ),
        "util_peak": (
            f"max by (gpu,device,modelName,UUID) "
            f"(max_over_time(DCGM_FI_DEV_GPU_UTIL{{{gpu_filter}}}[5m]))"
        ),
        "memory_used": (
            f"max by (gpu,device,modelName,UUID) (DCGM_FI_DEV_FB_USED{{{gpu_filter}}})"
        ),
        "memory_free": (
            f"max by (gpu,device,modelName,UUID) (DCGM_FI_DEV_FB_FREE{{{gpu_filter}}})"
        ),
        "temperature": (
            f"max by (gpu,device,modelName,UUID) (DCGM_FI_DEV_GPU_TEMP{{{gpu_filter}}})"
        ),
        "power": (
            f"max by (gpu,device,modelName,UUID) (DCGM_FI_DEV_POWER_USAGE{{{gpu_filter}}})"
        ),
    }

    tool = PrometheusQueryTool(settings.aiops.prometheus)
    query_results: dict[str, dict[str, Any]] = {}
    for name, query in queries.items():
        query_results[name] = await _run_prometheus_query(tool, query)

    cards: dict[str, dict[str, Any]] = {}
    for metric_name, result in query_results.items():
        response = result.get("response")
        if not isinstance(response, dict):
            continue
        for item in _vector_results(response):
            if not isinstance(item, dict):
                continue
            metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
            gpu_id = str(metric.get("gpu") or metric.get("device") or metric.get("UUID") or "")
            if not gpu_id:
                continue
            card = cards.setdefault(gpu_id, {
                "gpu": gpu_id,
                "device": str(metric.get("device") or f"gpu{gpu_id}"),
                "model": str(metric.get("modelName") or "GPU"),
                "uuid": str(metric.get("UUID") or ""),
                "util": None,
                "util_peak": None,
                "memory_used_mb": None,
                "memory_total_mb": None,
                "temperature": None,
                "power_watts": None,
            })
            value = _result_value(item)
            if metric_name == "util":
                card["util"] = value
            elif metric_name == "util_peak":
                card["util_peak"] = value
            elif metric_name == "memory_used":
                card["memory_used_mb"] = value
            elif metric_name == "memory_free":
                if value is not None:
                    used = card.get("memory_used_mb")
                    card["memory_total_mb"] = (used or 0) + value
            elif metric_name == "temperature":
                card["temperature"] = value
            elif metric_name == "power":
                card["power_watts"] = value

    rows = []
    for gpu_id in sorted(cards, key=lambda value: int(value) if value.isdigit() else value):
        card = cards[gpu_id]
        util = card["util"]
        util_peak = card["util_peak"]
        used = card["memory_used_mb"]
        total = card["memory_total_mb"]
        memory_ratio = (used / total) if used is not None and total else None
        state = "good"
        risk = "Normal"
        util_for_risk = max(v for v in [util, util_peak] if v is not None) if (
            util is not None or util_peak is not None
        ) else None
        if (util_for_risk is not None and util_for_risk >= 90) or (
            memory_ratio is not None and memory_ratio >= 0.9
        ):
            state = "bad"
            risk = "Capacity risk"
        elif (util_for_risk is not None and util_for_risk >= 75) or (
            memory_ratio is not None and memory_ratio >= 0.75
        ):
            state = "warn"
            risk = "Watch"
        rows.append({
            **card,
            "util_text": "No data" if util is None else f"{util:.0f}%",
            "util_peak_text": "No data" if util_peak is None else f"{util_peak:.0f}%",
            "memory_text": (
                "No data"
                if used is None
                else f"{used / 1024:.1f} GiB"
                if not total
                else f"{used / 1024:.1f}/{total / 1024:.1f} GiB"
            ),
            "memory_percent_text": (
                "No data" if memory_ratio is None else f"{memory_ratio * 100:.0f}%"
            ),
            "memory_ratio": memory_ratio,
            "temperature_text": "No data" if card["temperature"] is None else f"{card['temperature']:.0f}°C",
            "power_text": "No data" if card["power_watts"] is None else f"{card['power_watts']:.0f} W",
            "state": state,
            "risk": risk,
        })

    return web.json_response({
        "count": len(rows),
        "data": rows,
    })


def register_routes(app: web.Application) -> None:
    app.router.add_post("/v1/aiops/alertmanager/webhook", handle_alertmanager_webhook)
    app.router.add_get("/v1/aiops/incidents", handle_list_incidents)
    app.router.add_get("/v1/aiops/incidents/{incident_id}", handle_get_incident)
    app.router.add_get("/v1/aiops/prometheus/evidence", handle_prometheus_evidence)
    app.router.add_get("/v1/aiops/prometheus/resources", handle_prometheus_resources)
    app.router.add_get("/v1/aiops/prometheus/servers", handle_prometheus_servers)
    app.router.add_get("/v1/aiops/prometheus/server-status", handle_prometheus_server_status)
    app.router.add_get("/v1/aiops/prometheus/gpus", handle_prometheus_gpus)
