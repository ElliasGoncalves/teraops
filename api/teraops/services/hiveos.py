"""HiveOS rigs, read-only, through the HiveOS API v2.

Only GET requests are made: TeraOps never changes anything on HiveOS. Without HIVEOS_API_TOKEN and HIVEOS_FARM_ID
the poller is disabled, or runs on built-in mock rigs when the simulator is enabled.

HiveOS reports hashrates in kH/s; they are stored in H/s.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from ..config import Settings
from ..db import now
from ..envelope import iso, new_id
from ..models import Device
from . import energy
from .remote_write import Series

log = logging.getLogger("teraops.hiveos")

KHS_TO_HS = 1000.0
MAX_RIGS = 200


@dataclass
class RigGpu:
    index: int
    name: str = ""
    temperature_c: float | None = None
    power_w: float | None = None
    fan_percent: float | None = None
    hashrate_hs: float | None = None


@dataclass
class RigStats:
    worker_id: str
    name: str
    online: bool
    hashrate_hs: float | None = None
    algo: str = ""
    miner: str = ""
    gpus: list[RigGpu] = field(default_factory=list)


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_worker(worker: dict[str, Any]) -> RigStats | None:
    """Normalize one HiveOS v2 worker object. Unknown or missing fields become None."""
    if not isinstance(worker, dict) or worker.get("id") is None:
        return None
    stats = worker.get("stats") if isinstance(worker.get("stats"), dict) else {}
    info_by_bus: dict[Any, dict[str, Any]] = {}
    for info in worker.get("gpu_info") or []:
        if isinstance(info, dict):
            info_by_bus[info.get("bus_number", info.get("bus_num"))] = info
    gpus: list[RigGpu] = []
    for position, g in enumerate(worker.get("gpu_stats") or []):
        if not isinstance(g, dict):
            continue
        info = info_by_bus.get(g.get("bus_num"), {})
        index = info.get("index", position)
        khs = _num(g.get("hash"))
        gpus.append(RigGpu(
            index=int(index) if isinstance(index, int) else position,
            name=str(info.get("model") or info.get("short_name") or "")[:80],
            temperature_c=_num(g.get("temp")),
            power_w=_num(g.get("power")),
            fan_percent=_num(g.get("fan")),
            hashrate_hs=khs * KHS_TO_HS if khs is not None else None,
        ))
    hashrates = ((worker.get("miners_summary") or {}).get("hashrates") or []) if isinstance(worker.get("miners_summary"), dict) else []
    hashrates = [h for h in hashrates if isinstance(h, dict)]
    total_khs = sum(_num(h.get("hash")) or 0.0 for h in hashrates)
    first = hashrates[0] if hashrates else {}
    if not hashrates and gpus:
        total_khs = sum((g.hashrate_hs or 0.0) for g in gpus) / KHS_TO_HS
    return RigStats(
        worker_id=str(worker["id"])[:40],
        name=str(worker.get("name") or f"rig-{worker['id']}")[:64],
        online=bool(stats.get("online")),
        hashrate_hs=total_khs * KHS_TO_HS if (hashrates or gpus) else None,
        algo=str(first.get("algo") or "")[:40],
        miner=str(first.get("miner") or "")[:40],
        gpus=gpus,
    )


class HiveClient:
    """Minimal read-only HiveOS API v2 client."""

    def __init__(self, api_url: str, token: str, farm_id: str, http: httpx.AsyncClient | None = None):
        self.api_url = api_url.rstrip("/")
        self.farm_id = farm_id
        self._token = token
        self.http = http or httpx.AsyncClient(timeout=15)

    async def fetch_rigs(self) -> list[RigStats]:
        resp = await self.http.get(
            f"{self.api_url}/farms/{self.farm_id}/workers",
            headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"},
        )
        if resp.status_code != 200:
            raise HiveError(f"HiveOS API returned HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            raise HiveError("HiveOS API returned invalid JSON") from None
        items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise HiveError("HiveOS API response has no worker list")
        return [r for r in (parse_worker(w) for w in items[:MAX_RIGS]) if r is not None]


class HiveError(Exception):
    pass


class MockHiveClient:
    """Two simulated rigs with slowly varying numbers. `offline` takes rig names to report offline."""

    farm_id = "mock"
    RIGS = {
        "1001": ("rig-1", "NVIDIA GeForce RTX 3060 Ti", 6, 120.0, 60_000_000.0, "etchash", "lolminer"),
        "1002": ("rig-2", "NVIDIA GeForce RTX 3070", 4, 115.0, 62_000_000.0, "etchash", "t-rex"),
    }

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self.offline: set[str] = set()

    async def fetch_rigs(self) -> list[RigStats]:
        t = self.clock()
        rigs = []
        for worker_id, (name, model, count, watts, per_gpu_hs, algo, miner) in self.RIGS.items():
            online = name not in self.offline
            gpus = []
            for i in range(count):
                wave = math.sin(t / 300.0 + i + int(worker_id))
                gpus.append(RigGpu(
                    index=i, name=model,
                    temperature_c=round(58 + 4 * wave, 1) if online else None,
                    power_w=round(watts + 3 * wave, 1) if online else None,
                    fan_percent=round(60 + 5 * wave) if online else None,
                    hashrate_hs=round(per_gpu_hs * (1 + 0.01 * wave)) if online else None,
                ))
            total = sum(g.hashrate_hs or 0 for g in gpus)
            rigs.append(RigStats(worker_id=worker_id, name=name, online=online,
                                 hashrate_hs=total if online else 0.0, algo=algo, miner=miner, gpus=gpus))
        return rigs


class HivePoller:
    def __init__(self, client: HiveClient | MockHiveClient | None, mode: str, interval: int = 60):
        self.client = client
        self.mode = mode  # live, mock, disabled
        self.interval = max(30, interval)
        self.last_poll_at: datetime | None = None
        self.last_error: str | None = None
        self.rig_count = 0

    @property
    def configured(self) -> bool:
        return self.mode == "live"

    @classmethod
    def from_settings(cls, settings: Settings) -> HivePoller:
        if settings.hiveos_api_token and settings.hiveos_farm_id:
            client = HiveClient(settings.hiveos_api_url, settings.hiveos_api_token, settings.hiveos_farm_id)
            return cls(client, "live", settings.hiveos_poll_seconds)
        if settings.simulator_enabled:
            return cls(MockHiveClient(), "mock", settings.hiveos_poll_seconds)
        return cls(None, "disabled")

    async def poll(self, app: FastAPI) -> int:
        """Fetch rigs, upsert their devices, write metrics. Returns the number of rigs seen."""
        if self.client is None:
            return 0
        try:
            rigs = await self.client.fetch_rigs()
        except (HiveError, httpx.HTTPError) as exc:
            self.last_error = str(exc) if isinstance(exc, HiveError) else f"HiveOS API unreachable ({type(exc).__name__})"
            log.warning("HiveOS poll failed: %s", self.last_error)
            return 0
        received = now()
        ts_ms = int(received.timestamp() * 1000)
        series: list[Series] = []
        simulated = self.mode == "mock"
        async with app.state.db.sessionmaker() as db:
            for rig in rigs:
                external_id = f"hiveos:{self.client.farm_id}:{rig.worker_id}"
                device = await db.scalar(select(Device).where(Device.external_id == external_id))
                if device is None:
                    device = Device(
                        id=new_id("dev"), name=rig.name, device_type="rig", os="hiveos", hostname="",
                        source="hiveos", external_id=external_id, simulated=simulated,
                        baseline_watts=energy.DEFAULT_BASELINE_WATTS["rig"], power_source="estimate",
                        tags=["hiveos"], capabilities={"actions": []}, inventory={}, updates={}, last_metrics={},
                    )
                    db.add(device)
                metrics, power = rig_metrics(device, rig, received)
                device.last_metrics = metrics
                device.last_seen_at = received
                if rig.online:
                    await app.state.energy.accumulate(db, device, power, received)
                    series.extend(rig_series(device.id, rig, power, ts_ms))
                else:
                    app.state.energy.forget(device.id)
            await db.commit()
        await app.state.writer.write(series)
        self.last_poll_at = received
        self.last_error = None
        self.rig_count = len(rigs)
        return len(rigs)


def rig_metrics(device: Device, rig: RigStats, received: datetime) -> tuple[dict[str, Any], float]:
    gpus = [{
        "uuid": f"hiveos-{rig.worker_id}-{g.index}",
        "index": g.index,
        "name": g.name,
        "temperature_c": g.temperature_c,
        "power_w": g.power_w,
        "fan_percent": g.fan_percent,
        "hashrate_hs": g.hashrate_hs,
    } for g in rig.gpus]
    estimate = energy.estimate_watts({"gpus": gpus}, device.baseline_watts) if rig.online else 0.0
    power = energy.device_watts(device, estimate) if rig.online else 0.0
    return {
        "rig": {"online": rig.online, "hashrate_hs": rig.hashrate_hs, "algo": rig.algo, "miner": rig.miner},
        "gpus": gpus,
        "power_w": power,
        "power_estimate_w": estimate,
        "power_source": device.power_source or "estimate",
        "received_at": iso(received),
    }, power


def rig_series(device_id: str, rig: RigStats, power: float, ts_ms: int) -> list[Series]:
    out = [Series("teraops_device_power_watts", {"device_id": device_id}, power, ts_ms)]
    if rig.hashrate_hs is not None:
        out.append(Series("teraops_rig_hashrate_hs", {"device_id": device_id}, rig.hashrate_hs, ts_ms))
    for g in rig.gpus:
        labels = {"device_id": device_id, "gpu_uuid": f"hiveos-{rig.worker_id}-{g.index}", "gpu_index": str(g.index),
                  "gpu_name": g.name}
        for name, value in (("teraops_gpu_temperature_celsius", g.temperature_c),
                            ("teraops_gpu_power_watts", g.power_w),
                            ("teraops_gpu_fan_percent", g.fan_percent)):
            if value is not None:
                out.append(Series(name, labels, value, ts_ms))
    return out


async def run(app: FastAPI) -> None:
    poller: HivePoller = app.state.hiveos
    while True:
        try:
            await poller.poll(app)
        except Exception:
            log.exception("HiveOS poll crashed")
        await asyncio.sleep(poller.interval)
