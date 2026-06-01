---
name: aiops-rca
description: Diagnose production incidents with intent parsing, evidence collection, and root-cause analysis.
always: false
---

# AIOps RCA

Use this skill when the user asks to investigate an alert, incident, outage, SLO burn, latency spike, error-rate increase, Kubernetes failure, or production abnormality.

## Operating Loop

1. Classify the intent and incident type: availability, latency, error rate, saturation, Kubernetes workload, dependency, deployment, network, storage, or unknown.
2. Identify the affected service, environment, cluster, namespace, workload, and time window from the incident payload or user message.
3. Collect evidence before forming a conclusion. Prefer read-only tools.
4. Correlate evidence across metrics, logs, Kubernetes events, topology, and recent changes when tools are available.
5. Separate confirmed facts from hypotheses. Do not claim root cause without evidence.
6. Recommend reversible, low-risk actions first. Ask for approval before any mutating action.

## Evidence Sources

- `prometheus_query` for current or point-in-time metric evidence.
- `prometheus_range_query` for trends, spikes, rate changes, and time-window diagnosis.
- Kubernetes, log, CMDB, CI/CD, ITSM, and cloud MCP tools when configured.
- Workspace incident records returned from `/v1/aiops/incidents`.

## Conversational Metric Diagnosis

When the user asks about metrics in natural language, convert the question into one or more PromQL queries and explain what you queried.

Prefer `prometheus_range_query` when the user says:

- "recently", "last N minutes", "during the incident", "trend", "spike", "increase", "drop", "P95", "P99", "error rate", "latency", "CPU", "memory", "saturation".

Use `prometheus_query` only for current snapshots or when the user asks for a single value.

Common PromQL patterns:

- Error rate by service:
  `sum(rate(http_requests_total{service="<service>",status=~"5.."}[5m])) / clamp_min(sum(rate(http_requests_total{service="<service>"}[5m])), 1)`
- Request rate by service:
  `sum(rate(http_requests_total{service="<service>"}[5m]))`
- P95 latency by service:
  `histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{service="<service>"}[5m])) by (le))`
- Container CPU by pod:
  `sum(rate(container_cpu_usage_seconds_total{pod=~"<pod>.*",container!="POD",container!=""}[5m])) by (pod)`
- Container memory by pod:
  `sum(container_memory_working_set_bytes{pod=~"<pod>.*",container!="POD",container!=""}) by (pod)`
- Pod restart count:
  `sum(increase(kube_pod_container_status_restarts_total{pod=~"<pod>.*"}[30m])) by (pod)`

If labels differ in the user's Prometheus, inspect available series with a broad query such as:

`count by (__name__)({__name__=~".*request.*|.*http.*|.*duration.*|.*latency.*"})`

Do not invent exact label names as facts. Say when a query assumes labels like `service`, `pod`, `status`, or standard histogram names.

For every metric answer, include:

- Time window and step.
- Query or query intent.
- Observed trend: rising, falling, flat, spiky, missing data, or inconclusive.
- Operational interpretation.
- Next evidence to collect if metric evidence is insufficient.

## Report Format

Return a concise incident report with:

- Incident summary
- Impact scope
- Timeline
- Evidence
- Most likely root cause
- Ruled-out causes
- Recommended next actions
- Automation safety notes

When evidence is incomplete, say exactly what data is missing and which connector or query would close the gap.
