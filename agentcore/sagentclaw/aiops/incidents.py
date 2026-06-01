"""Incident model and append-only local store for AIOps intake."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class IncidentAlert:
    """One alert as normalized from Alertmanager or another intake source."""

    status: str
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: str = ""
    ends_at: str = ""
    generator_url: str = ""
    fingerprint: str = ""


@dataclass(slots=True)
class Incident:
    """Normalized AIOps incident envelope."""

    id: str
    source: str
    status: str
    title: str
    severity: str
    service: str
    alerts: list[IncidentAlert]
    received_at: str = field(default_factory=_utc_now)
    group_key: str = ""
    common_labels: dict[str, str] = field(default_factory=dict)
    common_annotations: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_alertmanager(cls, payload: dict[str, Any]) -> "Incident":
        """Normalize an Alertmanager webhook body into an Incident."""
        common_labels = _string_map(payload.get("commonLabels"))
        common_annotations = _string_map(payload.get("commonAnnotations"))
        raw_alerts = payload.get("alerts") if isinstance(payload.get("alerts"), list) else []
        alerts = [
            IncidentAlert(
                status=str(alert.get("status") or payload.get("status") or "unknown"),
                labels=_string_map(alert.get("labels")),
                annotations=_string_map(alert.get("annotations")),
                starts_at=str(alert.get("startsAt") or ""),
                ends_at=str(alert.get("endsAt") or ""),
                generator_url=str(alert.get("generatorURL") or ""),
                fingerprint=str(alert.get("fingerprint") or ""),
            )
            for alert in raw_alerts
            if isinstance(alert, dict)
        ]
        title = (
            common_annotations.get("summary")
            or common_labels.get("alertname")
            or payload.get("groupKey")
            or "AIOps incident"
        )
        severity = common_labels.get("severity") or _first_label(alerts, "severity") or "unknown"
        service = (
            common_labels.get("service")
            or common_labels.get("app")
            or common_labels.get("job")
            or _first_label(alerts, "service")
            or _first_label(alerts, "app")
            or _first_label(alerts, "job")
            or "unknown"
        )
        return cls(
            id=f"inc_{uuid.uuid4().hex[:16]}",
            source="alertmanager",
            status=str(payload.get("status") or "unknown"),
            title=str(title),
            severity=str(severity),
            service=str(service),
            alerts=alerts,
            group_key=str(payload.get("groupKey") or ""),
            common_labels=common_labels,
            common_annotations=common_annotations,
            raw=payload,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class IncidentStore:
    """Append-only JSONL incident store."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, incident: Incident) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(incident.to_dict(), ensure_ascii=False, sort_keys=True))
            fh.write("\n")

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows[-limit:][::-1]

    def get(self, incident_id: str) -> dict[str, Any] | None:
        for row in self.list(limit=10_000):
            if row.get("id") == incident_id:
                return row
        return None


def default_incident_store_path(workspace_root: Path) -> Path:
    return workspace_root / "_aiops" / "incidents.jsonl"


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _first_label(alerts: list[IncidentAlert], key: str) -> str:
    for alert in alerts:
        value = alert.labels.get(key)
        if value:
            return value
    return ""
