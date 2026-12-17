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
