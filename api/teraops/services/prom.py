"""Prometheus HTTP API client for history queries. Only fixed PromQL templates are ever sent."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from ..envelope import ApiError

DEVICE_ID = re.compile(r"^dev_[0-9a-f]{20}$")

RANGES = {
    # range: (seconds, step seconds)
    "1h": (3600, 30),
    "24h": (86400, 300),
    "7d": (7 * 86400, 1800),
    "30d": (30 * 86400, 7200),
}

# metric key -> (PromQL template, unit). {d} is the validated device id.
TEMPLATES: dict[str, tuple[str, str]] = {
    "cpu": ('teraops_cpu_usage_percent{{device_id="{d}"}}', "percent"),
    "cpu_temperature": ('teraops_cpu_temperature_celsius{{device_id="{d}"}}', "celsius"),
    "memory": ('teraops_memory_used_percent{{device_id="{d}"}}', "percent"),
    "disk": ('teraops_disk_used_percent{{device_id="{d}"}}', "percent"),
    "network_rx": ('teraops_network_receive_bytes_per_second{{device_id="{d}"}}', "bytes_per_second"),
    "network_tx": ('teraops_network_transmit_bytes_per_second{{device_id="{d}"}}', "bytes_per_second"),
    "gpu_temperature": ('teraops_gpu_temperature_celsius{{device_id="{d}"}}', "celsius"),
    "gpu_power": ('teraops_gpu_power_watts{{device_id="{d}"}}', "watts"),
    "gpu_utilization": ('teraops_gpu_utilization_percent{{device_id="{d}"}}', "percent"),
    "gpu_vram": (
        '100 * teraops_gpu_memory_used_bytes{{device_id="{d}"}} / teraops_gpu_memory_total_bytes{{device_id="{d}"}}',
        "percent",
    ),
    "power": ('teraops_device_power_watts{{device_id="{d}"}}', "watts"),
    "hashrate": ('teraops_rig_hashrate_hs{{device_id="{d}"}}', "hashes_per_second"),
}

KEEP_LABELS = ("gpu_uuid", "gpu_index", "gpu_name", "mount", "service", "algo")


class PromClient:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.AsyncClient(timeout=15)

    async def query_range(self, query: str, start: float, end: float, step: int) -> list[dict[str, Any]]:
        try:
            resp = await self.client.get(
                f"{self.base_url}/api/v1/query_range",
                params={"query": query, "start": f"{start:.0f}", "end": f"{end:.0f}", "step": str(step)},
            )
        except httpx.HTTPError:
            raise ApiError("SERVICE_UNAVAILABLE", "Metrics store unavailable") from None
        if resp.status_code != 200:
            raise ApiError("BAD_GATEWAY", "Metrics query failed")
        body = resp.json()
        if body.get("status") != "success":
            raise ApiError("BAD_GATEWAY", "Metrics query failed")
        return body["data"]["result"]


async def device_history(prom: PromClient, device_id: str, metric: str, range_key: str) -> dict[str, Any]:
    if not DEVICE_ID.match(device_id):
        raise ApiError("RESOURCE_NOT_FOUND")
    if metric not in TEMPLATES:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "metric", "issue": "unknown_metric"}])
    if range_key not in RANGES:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "range", "issue": "unknown_range"}])
    template, unit = TEMPLATES[metric]
    seconds, step = RANGES[range_key]
    end = time.time()
    result = await prom.query_range(template.format(d=device_id), end - seconds, end, step)
    series = []
    for item in result:
        labels = {k: v for k, v in item.get("metric", {}).items() if k in KEEP_LABELS}
        points = [[int(float(ts)), round(float(val), 3)] for ts, val in item.get("values", [])]
        series.append({"labels": labels, "points": points})
    series.sort(key=lambda s: (s["labels"].get("gpu_index", ""), s["labels"].get("mount", "")))
    return {"metric": metric, "range": range_key, "step": step, "unit": unit, "series": series}
