"""Prometheus remote_write client: protobuf encoding by hand (four small messages) and snappy framing.

WriteRequest { repeated TimeSeries timeseries = 1; }
TimeSeries   { repeated Label labels = 1; repeated Sample samples = 2; }
Label        { string name = 1; string value = 2; }
Sample       { double value = 1; int64 timestamp = 2; }
"""

from __future__ import annotations

import asyncio
import logging
import math
import struct
import time
from dataclasses import dataclass, field

import cramjam
import httpx

log = logging.getLogger("teraops.remote_write")


@dataclass
class Series:
    name: str
    labels: dict[str, str]
    value: float
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def all_labels(self) -> list[tuple[str, str]]:
        merged = {"__name__": self.name, **{k: str(v) for k, v in self.labels.items() if v is not None}}
        return sorted(merged.items())


def _varint(value: int) -> bytes:
    out = bytearray()
    value &= (1 << 64) - 1
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_bytes(number: int, data: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(data)) + data


def encode_write_request(series: list[Series]) -> bytes:
    # Group samples of the same series (Prometheus wants samples ordered by time within a series).
    grouped: dict[tuple[tuple[str, str], ...], list[tuple[int, float]]] = {}
    for s in series:
        if s.value is None or (isinstance(s.value, float) and math.isnan(s.value)):
            continue
        grouped.setdefault(tuple(s.all_labels()), []).append((s.timestamp_ms, float(s.value)))
    out = bytearray()
    for labels, samples in grouped.items():
        ts = bytearray()
        for name, value in labels:
            ts += _field_bytes(1, _field_bytes(1, name.encode()) + _field_bytes(2, value.encode()))
        for timestamp, value in sorted(samples):
            sample = b"\x09" + struct.pack("<d", value) + b"\x10" + _varint(timestamp)
            ts += _field_bytes(2, sample)
        out += _field_bytes(1, bytes(ts))
    return bytes(out)


def compress(data: bytes) -> bytes:
    return bytes(cramjam.snappy.compress_raw(data))


class RemoteWriter:
    """Buffers series and pushes them to Prometheus every few seconds."""

    def __init__(self, prometheus_url: str, client: httpx.AsyncClient | None = None, max_buffer: int = 200_000):
        self.url = prometheus_url.rstrip("/") + "/api/v1/write"
        self.client = client or httpx.AsyncClient(timeout=10)
        self.buffer: list[Series] = []
        self.max_buffer = max_buffer
        self.lock = asyncio.Lock()
        self.failures = 0

    async def write(self, series: list[Series]) -> None:
        async with self.lock:
            self.buffer.extend(series)
            if len(self.buffer) > self.max_buffer:  # Prometheus down for long: keep the newest
                self.buffer = self.buffer[-self.max_buffer :]

    async def flush(self) -> int:
        async with self.lock:
            batch, self.buffer = self.buffer, []
        if not batch:
            return 0
        sent = 0
        for start in range(0, len(batch), 5000):
            chunk = batch[start : start + 5000]
            try:
                resp = await self.client.post(
                    self.url,
                    content=compress(encode_write_request(chunk)),
                    headers={
                        "Content-Encoding": "snappy",
                        "Content-Type": "application/x-protobuf",
                        "X-Prometheus-Remote-Write-Version": "0.1.0",
                    },
                )
            except httpx.HTTPError as exc:
                self.failures += 1
                log.warning("remote_write failed: %s", type(exc).__name__)
                await self.write(batch[start:])
                return sent
            if resp.status_code >= 500:
                self.failures += 1
                await self.write(batch[start:])
                return sent
            if resp.status_code >= 400:
                # 400 means bad or out-of-order samples: drop them rather than retry forever.
                log.warning("remote_write rejected %d samples: %s", len(chunk), resp.text[:200])
            sent += len(chunk)
        return sent

    async def run(self, interval: float = 5.0) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.flush()
            except Exception:  # pragma: no cover - keep the loop alive
                log.exception("remote_write loop error")


class MemoryWriter:
    """Test double: keeps everything written."""

    def __init__(self) -> None:
        self.series: list[Series] = []

    async def write(self, series: list[Series]) -> None:
        self.series.extend(series)

    async def flush(self) -> int:
        return 0

    def find(self, name: str, **labels: str) -> list[Series]:
        return [s for s in self.series if s.name == name and all(s.labels.get(k) == v for k, v in labels.items())]
