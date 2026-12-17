"""Turn agent samples and reports into device state and Prometheus series."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..envelope import iso
from ..models import Device
from ..schemas import UPDATE_CATEGORIES, MetricsSample, UpdatesReport
from . import energy
from .remote_write import Series


def sample_to_series(device_id: str, sample: MetricsSample, power_w: float, ts_ms: int) -> list[Series]:
    base = {"device_id": device_id}
    out: list[Series] = []

    def add(name: str, value: float | None, **labels: Any) -> None:
        if value is not None:
            out.append(Series(name, {**base, **{k: str(v) for k, v in labels.items()}}, float(value), ts_ms))

    add("teraops_cpu_usage_percent", sample.cpu.usage_percent)
    add("teraops_cpu_temperature_celsius", sample.cpu.temperature_c)
    add("teraops_cpu_package_power_watts", sample.cpu.package_power_w)
    add("teraops_memory_used_bytes", sample.memory.used_bytes)
    add("teraops_memory_total_bytes", sample.memory.total_bytes)
    add("teraops_memory_used_percent", sample.memory.used_percent)
    for d in sample.disks:
        add("teraops_disk_used_bytes", d.used_bytes, mount=d.mount)
        add("teraops_disk_total_bytes", d.total_bytes, mount=d.mount)
        add("teraops_disk_used_percent", d.used_percent, mount=d.mount)
    add("teraops_network_receive_bytes_per_second", sample.network.rx_bytes_per_s)
    add("teraops_network_transmit_bytes_per_second", sample.network.tx_bytes_per_s)
    for g in sample.gpus:
        labels = {"gpu_uuid": g.uuid, "gpu_index": g.index, "gpu_name": g.name}
        add("teraops_gpu_temperature_celsius", g.temperature_c, **labels)
        add("teraops_gpu_power_watts", g.power_w, **labels)
        add("teraops_gpu_power_limit_watts", g.power_limit_w, **labels)
        add("teraops_gpu_utilization_percent", g.utilization_percent, **labels)
        add("teraops_gpu_memory_used_bytes", g.memory_used_bytes, **labels)
        add("teraops_gpu_memory_total_bytes", g.memory_total_bytes, **labels)
        add("teraops_gpu_fan_percent", g.fan_percent, **labels)
    for s in sample.services:
        add("teraops_service_up", 1.0 if s.up else 0.0, service=s.name)
    add("teraops_device_power_watts", power_w)
    return out


def apply_metrics(device: Device, sample: MetricsSample, received: datetime) -> tuple[dict[str, Any], float]:
    """Store the latest sample on the device; return it with the estimated power."""
    data = sample.model_dump()
    estimate = energy.estimate_watts(data, device.baseline_watts)
    power = energy.device_watts(device, estimate)
    data["power_w"] = power
    data["power_estimate_w"] = estimate
    data["power_source"] = device.power_source or "estimate"
    data["received_at"] = iso(received)
    device.last_metrics = data
    device.last_seen_at = received
    return data, power


def merge_updates(previous: dict[str, Any], report: UpdatesReport, received: datetime) -> dict[str, Any]:
    """Keep first_seen per package so the age of pending security updates is known."""
    first_seen = {i["name"]: i.get("first_seen") for i in (previous or {}).get("items", []) if "name" in i}
    items = []
    for item in report.items:
        entry = item.model_dump()
        entry["first_seen"] = first_seen.get(item.name) or iso(received)
        items.append(entry)
    counts = {c: 0 for c in UPDATE_CATEGORIES}
    for entry in items:
        counts[entry["category"]] += 1
    return {
        "source": report.source,
        "checked_at": iso(received),
        "error": report.error,
        "reboot_required": report.reboot_required,
        "counts": counts,
        "total": len(items),
        "items": items,
    }
