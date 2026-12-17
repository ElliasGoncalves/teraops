"""Registry of connected agents (one WebSocket per device)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Protocol

log = logging.getLogger("teraops.hub")


class Sender(Protocol):
    async def send_text(self, data: str) -> None: ...

    async def close(self, code: int = 1000, reason: str | None = None) -> None: ...


class Hub:
    def __init__(self) -> None:
        self._conns: dict[str, Sender] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def register(self, device_id: str, ws: Sender) -> Sender | None:
        """Register a connection; return the previous one (the caller closes it)."""
        previous = self._conns.get(device_id)
        self._conns[device_id] = ws
        self._locks.setdefault(device_id, asyncio.Lock())
        return previous if previous is not ws else None

    def unregister(self, device_id: str, ws: Sender) -> None:
        if self._conns.get(device_id) is ws:
            del self._conns[device_id]

    def is_connected(self, device_id: str) -> bool:
        return device_id in self._conns

    def connected_ids(self) -> list[str]:
        return list(self._conns)

    async def send(self, device_id: str, message: dict[str, Any]) -> bool:
        ws = self._conns.get(device_id)
        if ws is None:
            return False
        try:
            async with self._locks[device_id]:
                await ws.send_text(json.dumps(message, separators=(",", ":")))
            return True
        except Exception as exc:
            log.warning("send to %s failed: %s", device_id, type(exc).__name__)
            self.unregister(device_id, ws)
            return False

    async def disconnect(self, device_id: str, code: int = 4403, reason: str = "removed") -> None:
        ws = self._conns.pop(device_id, None)
        if ws is not None:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass
