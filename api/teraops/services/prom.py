"""Prometheus HTTP API client for history queries. Only fixed PromQL templates are ever sent."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from ..envelope import ApiError

DEVICE_ID = re.compile(r"^dev_[0-9a-f]{20}$")
DISK_ID = re.compile(r"^dsk_[0-9a-f]{16}$")

RANGES = {
    # range: (seconds, step seconds)
    "1h": (3600, 30),
    "24h": (86400, 300),
    "7d": (7 * 86400, 1800),
    "30d": (30 * 86400, 7200),
}

# metric key -> (PromQL template, unit). {d} is the validated device id; {k} is "" or a validated
# `,disk_id="dsk_..."` filter for the per-disk templates.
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
    "disk_temperature": ('teraops_disk_temperature_celsius{{device_id="{d}"{k}}}', "celsius"),
    "disk_throughput": (
        'label_replace(teraops_disk_read_bytes_per_second{{device_id="{d}"{k}}}, "direction", "read", "", "")'
        ' or label_replace(teraops_disk_write_bytes_per_second{{device_id="{d}"{k}}}, "direction", "write", "", "")',
        "bytes_per_second",
    ),
    "disk_iops": (
        'label_replace(teraops_disk_read_iops{{device_id="{d}"{k}}}, "direction", "read", "", "")'
        ' or label_replace(teraops_disk_write_iops{{device_id="{d}"{k}}}, "direction", "write", "", "")',
        "iops",
    ),
    "disk_busy": ('teraops_disk_busy_percent{{device_id="{d}"{k}}}', "percent"),
    "container_disk_io": (
        'label_replace(teraops_container_disk_read_bytes_per_second{{device_id="{d}"}}, "direction", "read", "", "")'
        ' or label_replace(teraops_container_disk_write_bytes_per_second{{device_id="{d}"}}, "direction", "write", "", "")',
        "bytes_per_second",
    ),
    "hashrate": ('teraops_rig_hashrate_hs{{device_id="{d}"}}', "hashes_per_second"),
}

KEEP_LABELS = ("gpu_uuid", "gpu_index", "gpu_name", "mount", "service", "algo", "disk_id", "direction", "container")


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

    async def query(self, query: str) -> list[dict[str, Any]]:
        """Instant query."""
        try:
            resp = await self.client.get(f"{self.base_url}/api/v1/query", params={"query": query})
        except httpx.HTTPError:
            raise ApiError("SERVICE_UNAVAILABLE", "Metrics store unavailable") from None
        if resp.status_code != 200:
            raise ApiError("BAD_GATEWAY", "Metrics query failed")
        body = resp.json()
        if body.get("status") != "success":
            raise ApiError("BAD_GATEWAY", "Metrics query failed")
        return body["data"]["result"]


GPU_ACTIVITY_WINDOW = 60


async def gpu_max_utilization(prom: PromClient, device_id: str) -> dict[str, float]:
    """Highest utilization of each GPU (by UUID) over the last minute."""
    if not DEVICE_ID.match(device_id):
        raise ApiError("RESOURCE_NOT_FOUND")
    result = await prom.query(
        f'max_over_time(teraops_gpu_utilization_percent{{device_id="{device_id}"}}[{GPU_ACTIVITY_WINDOW}s])'
    )
    out: dict[str, float] = {}
    for item in result:
        uuid = item.get("metric", {}).get("gpu_uuid")
        value = item.get("value") or []
        if uuid and len(value) == 2:
            out[uuid] = round(float(value[1]), 1)
    return out


async def device_history(
    prom: PromClient, device_id: str, metric: str, range_key: str, disk: str | None = None
) -> dict[str, Any]:
    if not DEVICE_ID.match(device_id):
        raise ApiError("RESOURCE_NOT_FOUND")
    if metric not in TEMPLATES:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "metric", "issue": "unknown_metric"}])
    if range_key not in RANGES:
        raise ApiError("VALIDATION_ERROR", details=[{"field": "range", "issue": "unknown_range"}])
    if disk is not None and not DISK_ID.match(disk):
        raise ApiError("VALIDATION_ERROR", details=[{"field": "disk", "issue": "invalid_disk_id"}])
    template, unit = TEMPLATES[metric]
    seconds, step = RANGES[range_key]
    end = time.time()
    k = f',disk_id="{disk}"' if disk else ""
    result = await prom.query_range(template.format(d=device_id, k=k), end - seconds, end, step)
    series = []
    for item in result:
        labels = {k: v for k, v in item.get("metric", {}).items() if k in KEEP_LABELS}
        points = [[int(float(ts)), round(float(val), 3)] for ts, val in item.get("values", [])]
        series.append({"labels": labels, "points": points})
    series.sort(key=lambda s: tuple(s["labels"].get(k, "") for k in ("gpu_index", "mount", "disk_id", "container", "direction")))
    return {"metric": metric, "range": range_key, "step": step, "unit": unit, "series": series}
