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
import json
import logging
import math
import os
import random
import sys
import time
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
VERSION = "sim-0.1.0"
CLOCK_SKEW = 30
GIB = 1024**3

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
class SimDevice:
    name: str
    device_type: str
    os: str
    cores: int
    ram_gib: int
    disks: list[tuple[str, int, float]]  # mount, size GiB, used fraction
    gpus: list[SimGpu] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    services: list[tuple[str, str]] = field(default_factory=list)
    updates: list[dict[str, Any]] = field(default_factory=list)
    base_load: float = 20.0
    rapl: bool = False

    def gpu_uuid(self, gpu: SimGpu) -> str:
        return f"GPU-sim-{self.name}-{gpu.index}"


def _1660s(i: int) -> SimGpu:
    return SimGpu(i, "NVIDIA GeForce GTX 1660 SUPER", 80, 70, 125, 125, 6)


def _3070(i: int) -> SimGpu:
    return SimGpu(i, "NVIDIA GeForce RTX 3070", 110, 100, 240, 220, 8)


def _apt(name: str, category: str, current: str, candidate: str, source: str, description: str,
         held: bool = False) -> dict[str, Any]:
    return {"name": name, "category": category, "version": candidate, "current_version": current, "source": source,
            "description": description, "held": held}


# Shaped like the agent's report: one-line package description, installed -> candidate, repository pocket.
APT_UPDATES = [
    _apt("openssl", "security", "3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "noble-updates,noble-security",
         "Secure Sockets Layer toolkit - cryptographic utility"),
    _apt("libssl3t64", "security", "3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "noble-updates,noble-security",
         "Secure Sockets Layer toolkit - shared libraries"),
    _apt("sudo", "security", "1.9.15p5-3ubuntu5", "1.9.15p5-3ubuntu5.1", "noble-updates,noble-security",
         "Provide limited super user privileges to specific users"),
    _apt("nvidia-driver-550", "driver", "550.127.05-0ubuntu1", "550.144.03-0ubuntu1", "noble-updates",
         "NVIDIA driver metapackage", held=True),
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

DEVICES = [
    SimDevice("gpu-server", "server", "linux", 32, 128, [("/", 500, 0.41), ("/data", 4000, 0.63)],
              gpus=[_1660s(0), _1660s(1), _3070(2), _3070(3), _3070(4)],
              actions=["set_power_limit", "reduce_all_gpus", "restart_service", "reboot", "shutdown",
                       "apply_security_updates"],
              services=[("ollama", "docker"), ("comfyui", "docker"), ("nvidia-persistenced", "systemd")],
              updates=APT_UPDATES, base_load=45, rapl=True),
    SimDevice("backup-server", "server", "linux", 8, 32, [("/", 250, 0.22), ("/backup", 8000, 0.81)],
              actions=["restart_service", "reboot", "apply_security_updates"],
              services=[("restic-backup", "systemd"), ("smbd", "systemd")],
              updates=APT_UPDATES[:3] + APT_UPDATES[4:], base_load=8, rapl=True),
    SimDevice("trading-pc", "desktop", "windows", 16, 64, [("C:", 1000, 0.48), ("D:", 2000, 0.35)],
              gpus=[SimGpu(0, "NVIDIA GeForce RTX 3060", 170, 100, 212, 170, 12)],
              actions=["set_power_limit", "reduce_all_gpus"], updates=WIN_UPDATES, base_load=18),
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


def metrics_for(dev: SimDevice, t: float, limits: dict[int, float]) -> dict[str, Any]:
    ctl = control()
    hot = (ctl.get("hot_gpu") or {}).get(dev.name) or {}
    wave = math.sin(t / 240.0 + len(dev.name))
    cpu = max(1.0, min(99.0, dev.base_load + 8 * wave + random.uniform(-3, 3)))
    used_ram = dev.ram_gib * GIB * (0.35 + 0.1 * (1 + wave) / 2)
    gpus = []
    for g in dev.gpus:
        limit = limits.get(g.index, g.limit)
        util = max(0.0, min(100.0, 93 + 4 * math.sin(t / 60 + g.index) + random.uniform(-2, 2)))
        power = min(limit, limit * (0.92 + 0.06 * util / 100) + random.uniform(-1.5, 1.5))
        temp = 52 + 14 * power / g.max_limit + 3 * math.sin(t / 180 + g.index) + random.uniform(-0.5, 0.5)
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
        "disks": [{"mount": m, "total_bytes": size * GIB, "used_bytes": int(size * GIB * used),
                   "used_percent": round(used * 100, 1)} for m, size, used in dev.disks],
        "network": {"rx_bytes_per_s": round(abs(2e6 * wave) + random.uniform(0, 3e5)),
                    "tx_bytes_per_s": round(abs(6e5 * wave) + random.uniform(0, 1e5))},
        "gpus": gpus,
        "services": [{"name": n, "up": True} for n, _ in dev.services],
        "uptime_seconds": int(t) % (40 * 86400),
    }


def report_for(dev: SimDevice) -> dict[str, Any]:
    source = "apt" if dev.os == "linux" else "windows_update"
    return {
        "inventory": {
            "simulated": True,
            "os_name": "Ubuntu 24.04.3 LTS" if dev.os == "linux" else "Windows 11 Pro 25H2",
            "kernel": "6.8.0-90-generic" if dev.os == "linux" else "10.0.26200",
            "cpu_model": "Simulated CPU", "cpu_cores": dev.cores, "memory_total_bytes": dev.ram_gib * GIB,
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
        pkgs = " ".join(u["name"] for u in dev.updates if u["category"] == "security" and not u.get("held"))
        return ["apt-get update -q", f"apt-get install --only-upgrade -y -q {pkgs}"]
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
            sender = asyncio.create_task(self.metrics_loop(ws))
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

    async def metrics_loop(self, ws) -> None:
        while True:
            if self.dev.name in (control().get("offline") or []):
                await ws.close()
                return
            await ws.send(json.dumps({"type": "metrics", "data": metrics_for(self.dev, time.time(), self.limits)}))
            await asyncio.sleep(METRICS_INTERVAL)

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
                          "message": "Simulated device: dry-run, nothing executed. would run: " + "; ".join(steps),
                          "details": {"steps": [f"would run: {s}" for s in steps]}}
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
