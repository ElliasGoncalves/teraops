"""Remote-write encoding, history queries (fixed templates only) and command signing."""

from __future__ import annotations

import struct

import cramjam
import httpx
import pytest

from teraops.envelope import ApiError
from teraops.services.prom import PromClient, device_history
from teraops.services.remote_write import RemoteWriter, Series, encode_write_request
from teraops.services.signing import CommandSigner, verify

from .conftest import TEST_SIGNING_KEY


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes):
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 2:
            length, pos = _varint(buf, pos)
            yield number, buf[pos : pos + length]
            pos += length
        elif wire == 1:
            yield number, buf[pos : pos + 8]
            pos += 8
        elif wire == 0:
            value, pos = _varint(buf, pos)
            yield number, value
        else:  # pragma: no cover
            raise ValueError(wire)


def decode(data: bytes) -> list[dict]:
    out = []
    for _, ts in _fields(data):
        labels, samples = {}, []
        for num, val in _fields(ts):
            if num == 1:
                kv = dict(_fields(val))
                labels[kv[1].decode()] = kv[2].decode()
            else:
                s = dict(_fields(val))
                samples.append((s[2], struct.unpack("<d", s[1])[0]))
        out.append({"labels": labels, "samples": samples})
    return out


def test_encode_write_request_roundtrip():
    series = [
        Series("teraops_gpu_temperature_celsius", {"device_id": "dev_1", "gpu_index": "0"}, 71.5, 2000),
        Series("teraops_gpu_temperature_celsius", {"device_id": "dev_1", "gpu_index": "0"}, 70.0, 1000),
        Series("teraops_cpu_usage_percent", {"device_id": "dev_1"}, 12.0, 1000),
        Series("teraops_cpu_usage_percent", {"device_id": "dev_1"}, float("nan"), 3000),
    ]
    decoded = decode(encode_write_request(series))
    assert len(decoded) == 2
    gpu = next(d for d in decoded if d["labels"]["__name__"] == "teraops_gpu_temperature_celsius")
    assert list(gpu["labels"]) == sorted(gpu["labels"])  # labels sorted by name
    assert gpu["samples"] == [(1000, 70.0), (2000, 71.5)]  # samples sorted by time
    cpu = next(d for d in decoded if d["labels"]["__name__"] == "teraops_cpu_usage_percent")
    assert cpu["samples"] == [(1000, 12.0)]  # NaN dropped


async def test_remote_writer_posts_snappy_protobuf_and_retries():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503 if len(calls) == 1 else 204)

    writer = RemoteWriter("http://prom:9090", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await writer.write([Series("teraops_device_up", {"device_id": "dev_1"}, 1.0, 1000)])
    assert await writer.flush() == 0  # 503: kept for retry
    assert len(writer.buffer) == 1
    assert await writer.flush() == 1
    req = calls[-1]
    assert req.url.path == "/api/v1/write"
    assert req.headers["content-encoding"] == "snappy"
    assert req.headers["x-prometheus-remote-write-version"] == "0.1.0"
    decoded = decode(bytes(cramjam.snappy.decompress_raw(req.content)))
    assert decoded[0]["labels"]["__name__"] == "teraops_device_up"


def prom_with(result: list, seen: list) -> PromClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})

    return PromClient("http://prom:9090", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_history_uses_fixed_template():
    seen: list = []
    result = [{"metric": {"__name__": "x", "device_id": "dev_0123456789abcdef0123", "gpu_index": "1",
                          "gpu_uuid": "GPU-1", "secret_label": "drop"}, "values": [[1700000000, "71.25"]]}]
    data = await device_history(prom_with(result, seen), "dev_0123456789abcdef0123", "gpu_temperature", "24h")
    assert seen[0]["query"] == 'teraops_gpu_temperature_celsius{device_id="dev_0123456789abcdef0123"}'
    assert seen[0]["step"] == "300"
    assert data["series"][0]["labels"] == {"gpu_index": "1", "gpu_uuid": "GPU-1"}
    assert data["series"][0]["points"] == [[1700000000, 71.25]]
    assert data["unit"] == "celsius"


@pytest.mark.parametrize(
    "device_id,metric,range_key",
    [
        ('dev_x"} or vector(1) #', "cpu", "1h"),  # injection attempt in the id
        ("dev_0123456789abcdef0123", "up{}", "1h"),  # arbitrary metric
        ("dev_0123456789abcdef0123", "cpu", "1y"),  # unknown range
    ],
)
async def test_history_rejects_anything_outside_templates(device_id, metric, range_key):
    seen: list = []
    with pytest.raises(ApiError):
        await device_history(prom_with([], seen), device_id, metric, range_key)
    assert seen == []


async def test_history_prometheus_down():
    def handler(request):
        raise httpx.ConnectError("down")

    prom = PromClient("http://prom:9090", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ApiError) as info:
        await device_history(prom, "dev_0123456789abcdef0123", "cpu", "1h")
    assert info.value.code == "SERVICE_UNAVAILABLE"


def test_signer_produces_verifiable_expiring_commands():
    signer = CommandSigner(TEST_SIGNING_KEY)
    signed = signer.sign(command_id="cmd_1", device_id="dev_1", action="reboot", params={}, ttl_seconds=120,
                         now=1_700_000_000)
    body = verify(signer.public_key, signed.payload, signed.signature)
    assert body == signed.body
    assert body["expires_at"] == 1_700_000_120 and body["v"] == 1
    other = signer.sign(command_id="cmd_2", device_id="dev_1", action="reboot", params={}, ttl_seconds=120)
    assert other.body["nonce"] != body["nonce"]
    with pytest.raises(Exception):
        verify(signer.public_key, other.payload, signed.signature)


def test_signer_rejects_bad_key():
    with pytest.raises(ValueError):
        CommandSigner("c2hvcnQ")
