"""Energy: power estimation per device, kWh integration and cost.

Power per device = GPU power (measured by nvidia-smi) + CPU package power (RAPL where available)
+ a configurable baseline (motherboard, fans, disks, PSU losses). A smart plug reading can replace the
estimate per device through the PowerSource interface.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Device, EnergyDaily

# Default baseline watts by device type; editable per device.
DEFAULT_BASELINE_WATTS = {"server": 60.0, "desktop": 50.0, "notebook": 15.0, "rig": 40.0}
# Samples further apart than this are treated as a gap (device was off or offline): only this much is counted.
MAX_GAP_SECONDS = 60.0


def estimate_watts(sample: dict[str, Any], baseline_watts: float) -> float:
    """GPU power (measured) + CPU package power (RAPL, when available) + configured baseline."""
    gpu = sum(float(g.get("power_w") or 0) for g in sample.get("gpus", []))
    cpu = float((sample.get("cpu") or {}).get("package_power_w") or 0)
    return round(gpu + cpu + float(baseline_watts or 0), 1)


# --- Power sources ---


class PowerSource(Protocol):
    """Where a device's power reading comes from."""

    kind: str

    def watts(self, device: Device, estimated: float) -> float | None: ...


class EstimatePowerSource:
    kind = "estimate"

    def watts(self, device: Device, estimated: float) -> float | None:
        return estimated


class MockSmartPlugPowerSource:
    """Placeholder for a metering smart plug (for example a Shelly or Tasmota plug on the LAN).

    A real implementation polls the plug's local HTTP API on its own schedule and caches the last reading.
    This mock returns the configured `mock_watts`, or the estimate when not configured.
    """

    kind = "smart_plug"

    def watts(self, device: Device, estimated: float) -> float | None:
        config = device.power_source_config or {}
        value = config.get("mock_watts")
        return float(value) if value is not None else estimated


POWER_SOURCES: dict[str, PowerSource] = {"estimate": EstimatePowerSource(), "smart_plug": MockSmartPlugPowerSource()}


def device_watts(device: Device, estimated: float) -> float:
    source = POWER_SOURCES.get(device.power_source or "estimate", POWER_SOURCES["estimate"])
    value = source.watts(device, estimated)
    return estimated if value is None else value


# --- Integration ---


def integrate_wh(prev_watts: float, watts: float, seconds: float) -> float:
    """Trapezoidal integration of two power readings over an interval (capped at MAX_GAP_SECONDS)."""
    if seconds <= 0:
        return 0.0
    seconds = min(seconds, MAX_GAP_SECONDS)
    return (prev_watts + watts) / 2.0 * seconds / 3600.0


class EnergyMeter:
    """Accumulates kWh per device and local day, from consecutive power readings."""

    def __init__(self, timezone: str = "UTC") -> None:
        self.timezone = timezone
        self._last: dict[str, tuple[datetime, float]] = {}

    def day_of(self, ts: datetime) -> str:
        return ts.astimezone(ZoneInfo(self.timezone)).strftime("%Y-%m-%d")

    async def accumulate(self, db: AsyncSession, device: Device, watts: float, ts: datetime) -> float:
        """Add the energy since the previous reading; return the Wh added."""
        prev = self._last.get(device.id)
        self._last[device.id] = (ts, watts)
        if prev is None:
            return 0.0
        prev_ts, prev_watts = prev
        seconds = (ts - prev_ts).total_seconds()
        wh = integrate_wh(prev_watts, watts, seconds)
        if wh <= 0:
            return 0.0
        day = self.day_of(prev_ts)  # an interval belongs to the day it started in
        row = await db.scalar(select(EnergyDaily).where(EnergyDaily.device_id == device.id, EnergyDaily.day == day))
        if row is None:
            row = EnergyDaily(device_id=device.id, day=day, kwh=0.0, seconds=0.0)
            db.add(row)
        row.kwh = (row.kwh or 0.0) + wh / 1000.0
        row.seconds = (row.seconds or 0.0) + min(seconds, MAX_GAP_SECONDS)
        return wh

    def forget(self, device_id: str) -> None:
        self._last.pop(device_id, None)


# --- Reporting ---


@dataclass
class Period:
    today: str
    month_prefix: str
    day_of_month: int
    days_in_month: int
    fraction_of_today: float


def period_for(now: datetime, timezone: str) -> Period:
    local = now.astimezone(ZoneInfo(timezone))
    seconds_today = local.hour * 3600 + local.minute * 60 + local.second
    return Period(
        today=local.strftime("%Y-%m-%d"),
        month_prefix=local.strftime("%Y-%m-"),
        day_of_month=local.day,
        days_in_month=calendar.monthrange(local.year, local.month)[1],
        fraction_of_today=seconds_today / 86400.0,
    )


# Less measured time than this gives no projection ("not enough data").
MIN_PROJECTION_SECONDS = 3600.0


def hours_left_in_month(now: datetime, timezone: str) -> float:
    """Real hours from now to local midnight starting the next month (DST-aware: computed in UTC)."""
    tz = ZoneInfo(timezone)
    local = now.astimezone(tz)
    year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
    end = datetime(year, month, 1, tzinfo=tz)
    return max(0.0, (end.astimezone(UTC) - now.astimezone(UTC)).total_seconds() / 3600.0)


def project_month(month_kwh: float, measured_seconds: float, hours_left: float) -> float | None:
    """Energy so far this month + average power over the measured time x hours left in the month.

    Only measured time counts, so days without data (device off, TeraOps not running yet) do not dilute the
    average. Returns None when less than an hour has been measured.
    """
    if measured_seconds < MIN_PROJECTION_SECONDS:
        return None
    average_kw = month_kwh / (measured_seconds / 3600.0)
    return month_kwh + average_kw * hours_left
