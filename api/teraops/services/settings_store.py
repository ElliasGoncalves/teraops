"""Application settings stored in the database, with defaults and validation."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Setting


class Tariff(BaseModel):
    currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    # Effective all-in price per kWh. Used unless both supply and delivery are set.
    effective_per_kwh: float = Field(default=0.252, ge=0, le=10)
    supply_per_kwh: float | None = Field(default=None, ge=0, le=10)
    delivery_per_kwh: float | None = Field(default=None, ge=0, le=10)

    def rate(self) -> float:
        if self.supply_per_kwh is not None and self.delivery_per_kwh is not None:
            return round(self.supply_per_kwh + self.delivery_per_kwh, 6)
        return self.effective_per_kwh


class Thresholds(BaseModel):
    gpu_temp_warning: float = Field(default=80, ge=40, le=110)
    gpu_temp_critical: float = Field(default=85, ge=40, le=120)
    cpu_temp_warning: float = Field(default=90, ge=40, le=120)
    disk_used_percent: float = Field(default=85, ge=50, le=99)
    memory_used_percent: float = Field(default=90, ge=50, le=99)

    @model_validator(mode="after")
    def _ordered(self) -> "Thresholds":
        if self.gpu_temp_critical <= self.gpu_temp_warning:
            raise ValueError("gpu_temp_critical must be above gpu_temp_warning")
        return self


class General(BaseModel):
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str) -> str:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(value)
        except Exception:  # ZoneInfoNotFoundError is a KeyError, which pydantic would not wrap
            raise ValueError("unknown time zone") from None
        return value


SECTIONS: dict[str, type[BaseModel]] = {"tariff": Tariff, "thresholds": Thresholds, "general": General}


async def get_section(db: AsyncSession, name: str) -> BaseModel:
    model = SECTIONS[name]
    row = await db.get(Setting, name)
    if row is None:
        return model()
    try:
        return model.model_validate(row.value)
    except Exception:
        return model()


async def set_section(db: AsyncSession, name: str, values: dict[str, Any]) -> BaseModel:
    model = SECTIONS[name]
    current = (await get_section(db, name)).model_dump()
    current.update(values)
    validated = model.model_validate(current)
    row = await db.get(Setting, name)
    if row is None:
        db.add(Setting(key=name, value=validated.model_dump()))
    else:
        row.value = validated.model_dump()
    return validated
