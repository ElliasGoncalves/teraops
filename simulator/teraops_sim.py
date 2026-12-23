"""TeraOps dev simulator: fake devices that speak the real agent protocol.

Every device it creates is flagged simulated (the pairing codes come from the simulator-only endpoint) and
every command is answered in dry-run: nothing is ever executed. Dev and test use only.

    python teraops_sim.py run                      start all devices (the container default)
    python teraops_sim.py hot-gpu gpu-server 2 87  pin a GPU temperature (to trigger alerts)
    python teraops_sim.py cool gpu-server          clear pinned temperatures
    python teraops_sim.py offline notebook-2       disconnect a device
    python teraops_sim.py online notebook-2        reconnect it
    python teraops_sim.py status                   show local state (no secrets)
    python teraops_sim.py reset                    forget all pairings (devices pair again on next run)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import random
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import websockets
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

API_URL = os.environ.get("TERAOPS_API_URL", "http://api:8000").rstrip("/")
SIM_TOKEN = os.environ.get("SIMULATOR_TOKEN", "")
DATA = Path(os.environ.get("SIM_DATA_DIR", "/data"))
STATE_FILE = DATA / "state.json"
CONTROL_FILE = DATA / "control.json"
METRICS_INTERVAL = float(os.environ.get("SIM_METRICS_INTERVAL", "15"))
VERSION = "sim-0.2.0"
CLOCK_SKEW = 30
GIB = 1024**3
GB = 1000**3  # disk sizes are sold in decimal units: a "1 TB" SSD is 10^12 bytes

log = logging.getLogger("teraops-sim")


# --- Device definitions ---


@dataclass
class SimGpu:
    index: int
    name: str
    limit: float
    min_limit: float
    max_limit: float
    default_limit: float
    vram_gib: int


@dataclass
class SimDisk:
    """A physical disk with made-up identity: serials and WWNs here never belong to real hardware."""

    model: str
    serial: str
    wwn: str
    size_gb: int
    disk_type: str  # hdd, ssd, nvme
    transport: str  # sata, nvme, usb
    mounts: list[str]
    name: str
    temp: float  # typical temperature (°C)
    power_on_hours: int
    reallocated: int = 0
    crc_start: int = 0
    crc_rising: bool = False  # +1 two minutes after start, then every 30 minutes: exercises the CRC alert
    io_scale: float = 1.0

    def disk_id(self) -> str:
        # Same derivation as the agent (see agent/internal/disks): sha256 over "wwn:<hex>", first 8 bytes.
        return "dsk_" + hashlib.sha256(f"wwn:{self.wwn}".encode()).hexdigest()[:16]


@dataclass
class SimDevice:
    name: str
    device_type: str
    os: str
    cores: int  # logical CPUs (threads), as the agent reports them
    ram_gib: int
    disks: list[tuple[str, int, float]]  # mount, size in GB (decimal), used fraction
    gpus: list[SimGpu] = field(default_factory=list)
    cpu_model: str = "Simulated CPU"
    physical_cores: int | None = None
    # Service label per GPU index, pre-filled once through the simulator-only API (stored by GPU UUID).
    gpu_labels: dict[int, str] = field(default_factory=dict)
    # What each GPU is doing: "busy" (the default), "idle", or "bursty" (busy for about 6 minutes, then idle).
    gpu_activity: dict[int, str] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)
    services: list[tuple[str, str]] = field(default_factory=list)
    updates: list[dict[str, Any]] = field(default_factory=list)
    base_load: float = 20.0
    rapl: bool = False
    physical_disks: list[SimDisk] = field(default_factory=list)
    # Who does the disk I/O: (kind, name, typical read MB/s, typical write MB/s).
    disk_users: list[tuple[str, str, float, float]] = field(default_factory=list)

    def gpu_uuid(self, gpu: SimGpu) -> str:
        # Made-up but stable, in the nvidia-smi format; derived from the device name and slot, never a real card.
        return "GPU-" + str(uuid.uuid5(SIM_UUID_NAMESPACE, f"{self.name}/{gpu.index}"))


SIM_UUID_NAMESPACE = uuid.UUID("5e1d0000-7e7a-4000-8000-000000000000")


def _1660s(i: int, limit: float = 80) -> SimGpu:
    return SimGpu(i, "NVIDIA GeForce GTX 1660 SUPER", limit, 70, 125, 125, 6)


def _3070(i: int, limit: float = 110) -> SimGpu:
    return SimGpu(i, "NVIDIA GeForce RTX 3070", limit, 100, 240, 220, 8)


def _apt(name: str, category: str, current: str, candidate: str, source: str, description: str,
         held: bool = False, protected: bool = False) -> dict[str, Any]:
    return {"name": name, "category": category, "version": candidate, "current_version": current, "source": source,
            "description": description, "held": held, "protected": protected}


# Shaped like the agent's report: one-line package description, installed -> candidate, repository pocket.
APT_UPDATES = [
    _apt("openssl", "security", "3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "noble-updates,noble-security",
         "Secure Sockets Layer toolkit - cryptographic utility"),
    _apt("libssl3t64", "security", "3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "noble-updates,noble-security",
         "Secure Sockets Layer toolkit - shared libraries"),
    _apt("sudo", "security", "1.9.15p5-3ubuntu5", "1.9.15p5-3ubuntu5.1", "noble-updates,noble-security",
         "Provide limited super user privileges to specific users"),
    _apt("nvidia-driver-550", "driver", "550.127.05-0ubuntu1", "550.144.03-0ubuntu1", "noble-updates",
         "NVIDIA driver metapackage", held=True, protected=True),
    _apt("linux-image-generic", "security", "6.8.0-50.51", "6.8.0-51.52", "noble-updates,noble-security",
         "Generic Linux kernel image", protected=True),
    _apt("docker-ce", "other", "5:28.0.4-1~ubuntu.24.04~noble", "5:28.1.1-1~ubuntu.24.04~noble", "noble",
         "Docker: the open-source application container engine"),
    _apt("htop", "other", "3.3.0-4build1", "3.3.0-5", "noble-updates", "interactive processes viewer"),
]
# Shaped like the agent's Windows report: KB as the name, the Windows Update title, the update category.
WIN_UPDATES = [
    {"name": "KB5070001", "category": "security", "version": "", "source": "Security Updates",
     "description": "2026-12 Cumulative Update for Windows 11 Version 25H2 for x64-based Systems (KB5070001)"},
    {"name": "KB2267602", "category": "security", "version": "", "source": "Definition Updates",
     "description": "Security Intelligence Update for Microsoft Defender Antivirus - KB2267602 (Version 1.441.120.0)"},
    {"name": "NVIDIA - Display - 32.0.15.7283", "category": "driver", "version": "", "source": "Drivers",
     "description": "NVIDIA - Display - 32.0.15.7283"},
]

GPU_SERVER_DISKS = [
    SimDisk("Samsung SSD 870 EVO 1TB", "SIM0SSD0000001", "5000c0de0000a001", 1000, "ssd", "sata", ["/", "/boot/efi"],
            "sda", 34, 9120),
    SimDisk("Samsung SSD 870 EVO 2TB", "SIM0SSD0000002", "5000c0de0000a002", 2000, "ssd", "sata", ["/data"],
            "sdb", 36, 7410, io_scale=2.5),
]
BACKUP_DISKS = [
    SimDisk("Crucial MX500 250GB", "SIM0SSD0000003", "5000c0de0000b001", 250, "ssd", "sata", ["/"], "sda", 31, 21010),
    SimDisk("WDC WD80EFZZ-68BTXN0", "SIM0HDD0000004", "5000c0de0000b002", 8000, "hdd", "sata", ["/backup"], "sdb",
            39, 26300, crc_start=3, crc_rising=True, io_scale=4.0),
]

DEVICES = [
    # Mirrors the real GPU server so screenshots are faithful: i5-10400 (6 cores / 12 threads), 32 GB RAM,
    # / on a 1 TB SSD, /data on a 2 TB SSD, GPUs in the host's index order with their usual power limits.
    SimDevice("gpu-server", "server", "linux", 12, 32, [("/", 1000, 0.38), ("/data", 2000, 0.57)],
              gpus=[_1660s(0), _3070(1), _1660s(2), _3070(3), _3070(4)],
              cpu_model="Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz", physical_cores=6,
              gpu_labels={0: "Teralink STT", 1: "Tributune worker 2", 2: "spare", 3: "Tributune worker 1", 4: "LLM"},
              gpu_activity={0: "bursty", 2: "idle", 4: "idle"},
              actions=["set_power_limit", "reduce_all_gpus", "restart_service", "reboot", "shutdown",
                       "apply_security_updates"],
              services=[("ollama", "docker"), ("comfyui", "docker"), ("nvidia-persistenced", "systemd")],
              updates=APT_UPDATES, base_load=35, rapl=True, physical_disks=GPU_SERVER_DISKS,
              disk_users=[("container", "ollama", 6.0, 0.2), ("container", "comfyui", 2.5, 1.2),
                          ("container", "teraops-prometheus-1", 0.1, 0.9), ("process", "rsync", 0.0, 0.0)]),
    SimDevice("backup-server", "server", "linux", 8, 32, [("/", 250, 0.22), ("/backup", 8000, 0.81)],
              actions=["restart_service", "reboot", "apply_security_updates"],
              services=[("restic-backup", "systemd"), ("smbd", "systemd")],
              updates=APT_UPDATES[:3] + APT_UPDATES[4:], base_load=8, rapl=True, physical_disks=BACKUP_DISKS,
              disk_users=[("process", "restic", 38.0, 1.5), ("process", "smbd", 3.0, 6.0),
                          ("process", "journald", 0.0, 0.1)]),
    SimDevice("trading-pc", "desktop", "windows", 16, 64, [("C:", 1000, 0.48), ("D:", 2000, 0.35)],
              gpus=[SimGpu(0, "NVIDIA GeForce RTX 3060", 170, 100, 212, 170, 12)],
              gpu_activity={0: "idle"}, actions=["set_power_limit", "reduce_all_gpus"], updates=WIN_UPDATES,
              base_load=18),
    SimDevice("notebook-1", "notebook", "windows", 8, 16, [("C:", 512, 0.57)], updates=WIN_UPDATES[:2],
              base_load=12),
    SimDevice("notebook-2", "notebook", "windows", 12, 32, [("C:", 1000, 0.33)], updates=WIN_UPDATES[1:2],
              base_load=9),
]
BY_NAME = {d.name: d for d in DEVICES}


# --- Local files ---


def _load(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def control() -> dict[str, Any]:
    return _load(CONTROL_FILE)


# --- Samples ---


STARTED = time.time()
SMART_INTERVAL = 600  # the agent reads SMART every 10 minutes


# The first CRC step comes after the device has paired and reported the lower value, so the alert sees a rise.
CRC_FIRST = 120


def crc_count(disk: SimDisk, t: float) -> int:
    if not disk.crc_rising:
        return disk.crc_start
    elapsed = t - STARTED
    return disk.crc_start + (1 if elapsed >= CRC_FIRST else 0) + int(max(0.0, elapsed - CRC_FIRST) // 1800)


def smart_checked_at(disk: SimDisk, t: float) -> float:
    """Time of the SMART read the sample reflects: every 10 minutes, plus when the CRC count changed."""
    checked = STARTED + ((t - STARTED) // SMART_INTERVAL) * SMART_INTERVAL
    elapsed = t - STARTED
    if disk.crc_rising and elapsed >= CRC_FIRST:
        last_change = STARTED + CRC_FIRST + (max(0.0, elapsed - CRC_FIRST) // 1800) * 1800
        checked = max(checked, last_change)
    return checked


def disk_sample(dev: SimDevice, disk: SimDisk, t: float) -> dict[str, Any]:
    wave = math.sin(t / 300.0 + disk.size_gb)
    busy = max(0.0, min(100.0, (12 + 10 * wave) * disk.io_scale / 2 + random.uniform(0, 3)))
    read = max(0.0, (4 + 3 * wave) * disk.io_scale * 1e6 + random.uniform(0, 3e5))
    write = max(0.0, (2 + 2 * math.cos(t / 200.0)) * disk.io_scale * 1e6 + random.uniform(0, 2e5))
    checked = smart_checked_at(disk, t)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(checked))
    temp = round(disk.temp + 2 * wave + random.uniform(-0.3, 0.3), 1)
    smart = {"state": "ok", "checked_at": stamp, "collected_at": stamp, "passed": True,
             "power_on_hours": disk.power_on_hours + int((t - STARTED) // 3600),
             "reallocated_sectors": disk.reallocated, "pending_sectors": 0, "offline_uncorrectable": 0,
             "udma_crc_errors": crc_count(disk, t), "temperature_c": temp}
    return {
        "id": disk.disk_id(), "id_source": "wwn", "name": disk.name, "model": disk.model, "serial": disk.serial,
        "wwn": disk.wwn, "size_bytes": disk.size_gb * GB, "type": disk.disk_type, "transport": disk.transport,
        "mounts": disk.mounts, "temperature_c": temp, "temperature_source": "drivetemp",
        "io": {"read_bytes_per_s": round(read), "write_bytes_per_s": round(write),
               "read_iops": round(read / 65536, 1), "write_iops": round(write / 32768, 1),
               "busy_percent": round(busy, 1), "latency_ms": round(0.4 + busy / 40 * (8 if disk.disk_type == "hdd" else 1), 2)},
        "smart": smart,
    }


def disk_users_for(dev: SimDevice, t: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    users, containers = [], []
    for i, (kind, name, read_mb, write_mb) in enumerate(dev.disk_users):
        f = 0.6 + 0.4 * (1 + math.sin(t / 120.0 + i)) / 2
        read, write = round(read_mb * 1e6 * f), round(write_mb * 1e6 * f)
        if kind == "container":
            containers.append({"name": name, "read_bytes_per_s": read, "write_bytes_per_s": write})
        if read + write > 0:
            entry = {"kind": kind, "name": name, "read_bytes_per_s": read, "write_bytes_per_s": write}
            if kind == "process":
                entry["pid"] = 1000 + 37 * i
            else:
                entry["processes"] = 1 + i % 3
            users.append(entry)
    users.sort(key=lambda u: -(u["read_bytes_per_s"] + u["write_bytes_per_s"]))
    return users[:10], containers


def gpu_busy(dev: SimDevice, gpu: SimGpu, t: float) -> bool:
    activity = dev.gpu_activity.get(gpu.index, "busy")
    if activity == "bursty":
        return math.sin(t / 120 + gpu.index) > 0
    return activity == "busy"


def metrics_for(dev: SimDevice, t: float, limits: dict[int, float]) -> dict[str, Any]:
    ctl = control()
    hot = (ctl.get("hot_gpu") or {}).get(dev.name) or {}
    wave = math.sin(t / 240.0 + len(dev.name))
    cpu = max(1.0, min(99.0, dev.base_load + 8 * wave + random.uniform(-3, 3)))
    used_ram = dev.ram_gib * GIB * (0.35 + 0.1 * (1 + wave) / 2)
    gpus = []
    for g in dev.gpus:
        limit = limits.get(g.index, g.limit)
        if gpu_busy(dev, g, t):
            util = max(0.0, min(100.0, 93 + 4 * math.sin(t / 60 + g.index) + random.uniform(-2, 2)))
            power = min(limit, limit * (0.92 + 0.06 * util / 100) + random.uniform(-1.5, 1.5))
            temp = 52 + 14 * power / g.max_limit + 3 * math.sin(t / 180 + g.index) + random.uniform(-0.5, 0.5)
        else:
            # Idle: a few percent at most, a light draw and a cool card.
            util = round(random.uniform(0, 3), 1)
            power = g.default_limit * 0.07 + random.uniform(-1, 1)
            temp = 38 + 2 * math.sin(t / 180 + g.index) + random.uniform(-0.5, 0.5)
        if str(g.index) in hot:
            temp = float(hot[str(g.index)])
        gpus.append({
            "uuid": dev.gpu_uuid(g), "index": g.index, "name": g.name,
            "temperature_c": round(temp, 1), "power_w": round(power, 1), "power_limit_w": limit,
            "power_limit_min_w": g.min_limit, "power_limit_max_w": g.max_limit, "power_default_w": g.default_limit,
            "utilization_percent": round(util, 1), "memory_used_bytes": int(g.vram_gib * GIB * 0.72),
            "memory_total_bytes": g.vram_gib * GIB, "fan_percent": round(45 + 30 * power / g.max_limit),
        })
    return {
        "cpu": {
            "usage_percent": round(cpu, 1),
            "temperature_c": round(42 + cpu * 0.3 + random.uniform(-1, 1), 1) if dev.os == "linux" else None,
            "package_power_w": round(25 + cpu * 1.1, 1) if dev.rapl else None,
            "cores": dev.cores,
            "load1": round(dev.cores * cpu / 100, 2),
        },
        "memory": {"total_bytes": dev.ram_gib * GIB, "used_bytes": int(used_ram),
                   "used_percent": round(100 * used_ram / (dev.ram_gib * GIB), 1)},
        "disks": [{"mount": m, "total_bytes": size * GB, "used_bytes": int(size * GB * used),
                   "used_percent": round(used * 100, 1)} for m, size, used in dev.disks],
        "network": {"rx_bytes_per_s": round(abs(2e6 * wave) + random.uniform(0, 3e5)),
                    "tx_bytes_per_s": round(abs(6e5 * wave) + random.uniform(0, 1e5))},
        "gpus": gpus,
        "services": [{"name": n, "up": True} for n, _ in dev.services],
        "uptime_seconds": int(t) % (40 * 86400),
        **disk_fields(dev, t),
    }


def disk_fields(dev: SimDevice, t: float) -> dict[str, Any]:
    if dev.os != "linux":
        return {"physical_disks": [], "disk_top": [], "container_io": [],
                "disk_monitor": {"supported": False, "note": "linux_only"}}
    top, containers = disk_users_for(dev, t)
    return {"physical_disks": [disk_sample(dev, d, t) for d in dev.physical_disks], "disk_top": top,
            "container_io": containers, "disk_monitor": {"supported": True}}


def report_for(dev: SimDevice) -> dict[str, Any]:
    source = "apt" if dev.os == "linux" else "windows_update"
    return {
        "inventory": {
            "simulated": True,
            "os_name": "Ubuntu 24.04.3 LTS" if dev.os == "linux" else "Windows 11 Pro 25H2",
            "kernel": "6.8.0-90-generic" if dev.os == "linux" else "10.0.26200",
            "cpu_model": dev.cpu_model, "cpu_cores": dev.physical_cores or dev.cores, "cpu_threads": dev.cores,
            "memory_total_bytes": dev.ram_gib * GIB,
            "gpus": [{"index": g.index, "name": g.name, "uuid": dev.gpu_uuid(g), "driver_version": "550.144.03",
                      "vram_bytes": g.vram_gib * GIB} for g in dev.gpus],
        },
        "updates": {"source": source, "items": dev.updates, "reboot_required": False, "error": None},
    }


# --- Commands (always dry-run) ---


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class Verifier:
    def __init__(self, public_key_b64: str, device_id: str, seen: set[str]):
        self.key = Ed25519PublicKey.from_public_bytes(b64url_decode(public_key_b64))
        self.device_id = device_id
        self.seen = seen

    def verify(self, payload: str, signature: str) -> dict[str, Any]:
        raw = b64url_decode(payload)
        try:
            self.key.verify(b64url_decode(signature), raw)
        except InvalidSignature:
            raise ValueError("bad signature") from None
        body = json.loads(raw)
        if body.get("v") != 1 or body.get("device_id") != self.device_id:
            raise ValueError("wrong device or version")
        now = time.time()
        if body["issued_at"] > now + CLOCK_SKEW or body["expires_at"] < now - CLOCK_SKEW:
            raise ValueError("expired")
        if body["nonce"] in self.seen:
            raise ValueError("replayed")
        self.seen.add(body["nonce"])
        return body


def plan(dev: SimDevice, action: str, params: dict[str, Any], limits: dict[int, float]) -> list[str]:
    if action not in dev.actions:
        raise ValueError(f"action {action} is not enabled")
    if action in ("shutdown", "reboot"):
        return ["systemctl poweroff" if action == "shutdown" else "systemctl reboot"] if dev.os == "linux" else \
            [f"shutdown.exe /{'s' if action == 'shutdown' else 'r'} /t 30"]
    if action == "restart_service":
        services = dict(dev.services)
        name = params.get("name")
        if name not in services:
            raise ValueError("unknown service")
        return [f"docker restart {name}" if services[name] == "docker" else f"systemctl restart {name}"]
    if action == "set_power_limit":
        gpu = next((g for g in dev.gpus if dev.gpu_uuid(g) == params.get("gpu_uuid")), None)
        if gpu is None:
            raise ValueError("unknown GPU")
        watts = int(params.get("watts", 0))
        if not gpu.min_limit <= watts <= gpu.max_limit:
            raise ValueError("power limit out of range")
        return [f"nvidia-smi -i {params['gpu_uuid']} -pl {watts}"]
    if action == "reduce_all_gpus":
        percent = int(params.get("percent", 0))
        return [f"nvidia-smi -i {dev.gpu_uuid(g)} -pl {max(g.min_limit, round(g.default_limit * percent / 100))}"
                for g in dev.gpus]
    if action == "apply_security_updates":
        pkgs = " ".join(u["name"] for u in dev.updates
                        if u["category"] == "security" and not u.get("held") and not u.get("protected"))
        env = "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l LC_ALL=C"
        return [f"{env} apt-get update -q", f"{env} apt-get install --only-upgrade -y -q {pkgs}"]
    raise ValueError("unknown action")


# --- Device loop ---


class DeviceRunner:
    def __init__(self, dev: SimDevice, http: httpx.AsyncClient):
        self.dev = dev
        self.http = http
        self.limits: dict[int, float] = {}
        self.seen: set[str] = set()

    def state(self) -> dict[str, Any]:
        return (_load(STATE_FILE).get("devices") or {}).get(self.dev.name) or {}

    def set_state(self, value: dict[str, Any] | None) -> None:
        data = _load(STATE_FILE)
        devices = data.setdefault("devices", {})
        if value is None:
            devices.pop(self.dev.name, None)
        else:
            devices[self.dev.name] = value
        _save(STATE_FILE, data)

    async def pair(self) -> dict[str, Any]:
        r = await self.http.post(f"{API_URL}/v1/internal/simulator/pairing-codes",
                                 headers={"Authorization": f"Bearer {SIM_TOKEN}"},
                                 json={"name": self.dev.name, "device_type": self.dev.device_type})
        r.raise_for_status()
        code = r.json()["data"]["code"]
        r = await self.http.post(f"{API_URL}/v1/agent/pair", json={
            "code": code, "hostname": f"{self.dev.name}.sim", "os": self.dev.os, "agent_version": VERSION})
        r.raise_for_status()
        data = r.json()["data"]
        state = {"device_id": data["device_id"], "token": data["device_token"],
                 "server_public_key": data["server_public_key"]}
        self.set_state(state)
        log.info("%s paired as %s", self.dev.name, data["device_id"])
        return state

    async def run(self) -> None:
        delay = 2.0
        while True:
            if self.state().get("removed"):
                await asyncio.sleep(30)
                continue
            if self.dev.name in (control().get("offline") or []):
                await asyncio.sleep(5)
                continue
            try:
                state = self.state() or await self.pair()
                await self.session(state)
                delay = 2.0
            except websockets.exceptions.InvalidStatus as exc:
                status = exc.response.status_code
                log.warning("%s: connection refused (HTTP %s)", self.dev.name, status)
                if status == 403 and self.state().get("device_id"):
                    log.warning("%s: token no longer valid (device removed); not pairing again", self.dev.name)
                    self.set_state({"removed": True})
            except (OSError, httpx.HTTPError, websockets.exceptions.WebSocketException) as exc:
                log.warning("%s: %s", self.dev.name, type(exc).__name__)
            await asyncio.sleep(delay + random.uniform(0, 1))
            delay = min(delay * 2, 60)

    async def session(self, state: dict[str, Any]) -> None:
        url = API_URL.replace("http", "ws", 1) + "/v1/agent/ws"
        verifier = Verifier(state["server_public_key"], state["device_id"], self.seen)
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {state['token']}"},
                                      max_size=1024 * 1024) as ws:
            await ws.send(json.dumps({"type": "hello", "agent_version": VERSION, "os": self.dev.os,
                                      "hostname": f"{self.dev.name}.sim", "capabilities": {
                                          "actions": self.dev.actions, "dry_run": True,
                                          "services": [{"name": n, "kind": k} for n, k in self.dev.services]}}))
            await ws.send(json.dumps({"type": "report", "data": report_for(self.dev)}))
            sender = asyncio.create_task(self.metrics_loop(ws, state["device_id"]))
            try:
                async for text in ws:
                    await self.handle(ws, json.loads(text), verifier)
            except websockets.exceptions.ConnectionClosed:
                pass
            finally:
                sender.cancel()
            code = ws.close_code
            if code in (4401, 4403):
                log.warning("%s was removed on the server; it will not pair again (run 'reset' to allow it)",
                            self.dev.name)
                self.set_state({"removed": True})

    async def metrics_loop(self, ws, device_id: str) -> None:
        labelled = False
        while True:
            if self.dev.name in (control().get("offline") or []):
                await ws.close()
                return
            await ws.send(json.dumps({"type": "metrics", "data": metrics_for(self.dev, time.time(), self.limits)}))
            if not labelled and self.dev.gpu_labels:
                await asyncio.sleep(2)  # the API stores the GPUs from the first sample before labels can refer to them
                labelled = await self.prefill_gpu_labels(device_id)
            await asyncio.sleep(METRICS_INTERVAL)

    async def prefill_gpu_labels(self, device_id: str) -> bool:
        """Pre-fill GPU service labels once. The API ignores this when the admin has set labels already."""
        labels = {self.dev.gpu_uuid(g): self.dev.gpu_labels[g.index] for g in self.dev.gpus
                  if g.index in self.dev.gpu_labels}
        try:
            r = await self.http.post(f"{API_URL}/v1/internal/simulator/gpu-labels",
                                     headers={"Authorization": f"Bearer {SIM_TOKEN}"},
                                     json={"device_id": device_id, "labels": labels})
        except httpx.HTTPError as exc:
            log.warning("%s: GPU labels not set (%s)", self.dev.name, type(exc).__name__)
            return False
        if r.status_code != 200:
            log.warning("%s: GPU labels not set (HTTP %s)", self.dev.name, r.status_code)
            return r.status_code == 404  # device gone or not simulated: do not retry
        return True

    async def handle(self, ws, msg: dict[str, Any], verifier: Verifier) -> None:
        kind = msg.get("type")
        if kind == "request_report":
            await ws.send(json.dumps({"type": "report", "data": report_for(self.dev)}))
        elif kind == "command":
            try:
                body = verifier.verify(msg["payload"], msg["signature"])
            except (ValueError, KeyError) as exc:
                log.warning("%s rejected a command: %s", self.dev.name, exc)
                return
            try:
                steps = plan(self.dev, body["action"], body.get("params") or {}, self.limits)
                result = {"status": "succeeded", "dry_run": True,
                          "message": "would run: " + " ; ".join(steps),
                          "details": {"steps": [f"would run: {s}" for s in steps], "simulated": True}}
                if body["action"] == "apply_security_updates":  # like the agent's pre-flight (D-65)
                    checks = "checks passed: kernel and NVIDIA packages held (simulated)"
                    result["message"] += "\n" + checks
                    result["details"]["checks"] = checks
            except ValueError as exc:
                result = {"status": "rejected", "dry_run": True, "message": str(exc), "details": {}}
            log.info("%s: %s -> %s", self.dev.name, body["action"], result["status"])
            await ws.send(json.dumps({"type": "result", "command_id": body["id"], **result}))


async def run_all() -> None:
    if not SIM_TOKEN:
        sys.exit("SIMULATOR_TOKEN is not set")
    async with httpx.AsyncClient(timeout=15) as http:
        await asyncio.gather(*(DeviceRunner(d, http).run() for d in DEVICES))


# --- CLI ---


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cmd = argv[0] if argv else "run"
    if cmd == "run":
        asyncio.run(run_all())
        return 0
    ctl = control()
    if cmd == "hot-gpu" and len(argv) == 4 and argv[1] in BY_NAME:
        ctl.setdefault("hot_gpu", {}).setdefault(argv[1], {})[str(int(argv[2]))] = float(argv[3])
    elif cmd == "cool" and len(argv) == 2:
        (ctl.get("hot_gpu") or {}).pop(argv[1], None)
    elif cmd in ("offline", "online") and len(argv) == 2 and argv[1] in BY_NAME:
        offline = set(ctl.get("offline") or [])
        offline.add(argv[1]) if cmd == "offline" else offline.discard(argv[1])
        ctl["offline"] = sorted(offline)
    elif cmd == "status":
        devices = _load(STATE_FILE).get("devices") or {}
        for name in BY_NAME:
            s = devices.get(name) or {}
            print(f"{name:14} {'removed' if s.get('removed') else s.get('device_id', 'not paired')}")
        print("control:", json.dumps(ctl))
        return 0
    elif cmd == "reset":
        _save(STATE_FILE, {"devices": {}})
        print("Pairings forgotten.")
        return 0
    else:
        print(__doc__)
        return 2
    _save(CONTROL_FILE, ctl)
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
