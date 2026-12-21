"""Builders for agent samples used across tests."""

from __future__ import annotations

GPU_UUIDS = [f"GPU-00000000-0000-0000-0000-00000000000{i}" for i in range(5)]


def gpu(index: int, temperature: float = 60.0, power: float = 100.0, limit: float = 110.0) -> dict:
    return {
        "uuid": GPU_UUIDS[index],
        "index": index,
        "name": "NVIDIA GeForce RTX 3070",
        "temperature_c": temperature,
        "power_w": power,
        "power_limit_w": limit,
        "power_limit_min_w": 100.0,
        "power_limit_max_w": 240.0,
        "power_default_w": 220.0,
        "utilization_percent": 97.0,
        "memory_used_bytes": 6 * 1024**3,
        "memory_total_bytes": 8 * 1024**3,
        "fan_percent": 55.0,
    }


def sample(gpus: int = 2, gpu_temp: float = 60.0, cpu_power: float | None = 35.0) -> dict:
    return {
        "cpu": {"usage_percent": 23.5, "temperature_c": 51.0, "package_power_w": cpu_power, "cores": 16},
        "memory": {"total_bytes": 64 * 1024**3, "used_bytes": 20 * 1024**3, "used_percent": 31.25},
        "disks": [{"mount": "/", "total_bytes": 1000, "used_bytes": 500, "used_percent": 50.0}],
        "network": {"rx_bytes_per_s": 1200.0, "tx_bytes_per_s": 800.0},
        "gpus": [gpu(i, temperature=gpu_temp) for i in range(gpus)],
        "services": [{"name": "ollama", "up": True}],
        "uptime_seconds": 3600,
    }


def hello(actions=None, dry_run: bool = True) -> dict:
    return {
        "type": "hello",
        "agent_version": "0.1.0",
        "os": "linux",
        "hostname": "gpu-host",
        "capabilities": {
            "actions": actions if actions is not None else ["set_power_limit", "reduce_all_gpus", "reboot",
                                                             "restart_service"],
            "services": [{"name": "ollama", "kind": "docker"}],
            "dry_run": dry_run,
        },
    }


# Made-up disk ids and serials (the agent hashes WWN or model + serial into the id).
DISK_IDS = ["dsk_00000000000000a1", "dsk_00000000000000b2", "dsk_00000000000000c3"]


def smart(**overrides) -> dict:
    base = {
        "state": "ok", "checked_at": "2026-12-21T10:00:00Z", "collected_at": "2026-12-21T10:00:00Z", "passed": True,
        "power_on_hours": 8123, "reallocated_sectors": 0, "pending_sectors": 0, "offline_uncorrectable": 0,
        "udma_crc_errors": 0, "temperature_c": 34.0,
    }
    return {**base, **overrides}


def physical_disk(index: int = 0, **overrides) -> dict:
    disks = [
        {"id": DISK_IDS[0], "id_source": "wwn", "name": "sda", "model": "Samsung SSD 870 EVO 1TB",
         "serial": "TESTSERIAL0001", "wwn": "5002538f40000001", "size_bytes": 1_000_204_886_016, "type": "ssd",
         "transport": "sata", "mounts": ["/", "/boot/efi"], "temperature_c": 34.0, "temperature_source": "drivetemp",
         "io": {"read_bytes_per_s": 2_097_152.0, "write_bytes_per_s": 3_145_728.0, "read_iops": 20.0,
                "write_iops": 30.0, "busy_percent": 10.0, "latency_ms": 1.6},
         "smart": smart()},
        {"id": DISK_IDS[1], "id_source": "serial", "name": "sdb", "model": "Samsung SSD 870 EVO 2TB",
         "serial": "TESTSERIAL0002", "wwn": "", "size_bytes": 2_000_398_934_016, "type": "ssd", "transport": "sata",
         "mounts": ["/data"], "temperature_c": 36.0, "temperature_source": "drivetemp",
         "io": {"read_bytes_per_s": 0.0, "write_bytes_per_s": 0.0, "read_iops": 0.0, "write_iops": 0.0,
                "busy_percent": 0.0, "latency_ms": None},
         "smart": smart(power_on_hours=4000, temperature_c=36.0)},
        {"id": DISK_IDS[2], "id_source": "wwn", "name": "nvme0n1", "model": "Samsung SSD 980 PRO 1TB",
         "serial": "TESTSERIAL0003", "wwn": "0025385a11b2c3d4", "size_bytes": 1_000_204_886_016, "type": "nvme",
         "transport": "nvme", "mounts": [], "temperature_c": 41.0, "temperature_source": "nvme", "io": None,
         "smart": {"state": "ok", "checked_at": "2026-12-21T10:00:00Z", "collected_at": "2026-12-21T10:00:00Z",
                   "passed": True, "critical_warning": 0, "media_errors": 0, "percentage_used": 3,
                   "power_on_hours": 6120, "unsafe_shutdowns": 27, "temperature_c": 41.0}},
    ]
    return {**disks[index], **overrides}


def disk_sample(disks: list[dict] | None = None, **kw) -> dict:
    """A metrics sample from a 0.2.0 agent with physical disks, top users and container I/O."""
    s = sample(**kw)
    s["physical_disks"] = disks if disks is not None else [physical_disk(0), physical_disk(1)]
    s["disk_top"] = [
        {"kind": "process", "name": "rsync", "pid": 4242, "read_bytes_per_s": 10_485_760.0, "write_bytes_per_s": 0.0},
        {"kind": "container", "name": "teraops-postgres-1", "processes": 2, "read_bytes_per_s": 1_048_576.0,
         "write_bytes_per_s": 3_145_728.0},
    ]
    s["container_io"] = [{"name": "teraops-postgres-1", "read_bytes_per_s": 1_048_576.0, "write_bytes_per_s": 3_145_728.0}]
    s["disk_monitor"] = {"supported": True}
    return s
