"""Simulator: samples validate against the API schema, commands are verified and only ever planned."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

import teraops_sim as sim  # noqa: E402
from teraops.schemas import MetricsSample, ReportData  # noqa: E402
from teraops.services.signing import CommandSigner  # noqa: E402

SEED = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sim, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sim, "CONTROL_FILE", tmp_path / "control.json")


def test_device_set_matches_spec():
    assert [d.name for d in sim.DEVICES] == ["gpu-server", "backup-server", "trading-pc", "notebook-1", "notebook-2"]


def test_gpu_server_mirrors_the_real_host():
    dev = sim.BY_NAME["gpu-server"]
    # GPUs in the host's index order with their usual limits.
    assert [(g.index, g.name.removeprefix("NVIDIA GeForce "), g.limit) for g in dev.gpus] == [
        (0, "GTX 1660 SUPER", 80), (1, "RTX 3070", 110), (2, "GTX 1660 SUPER", 80), (3, "RTX 3070", 110),
        (4, "RTX 3070", 110)]
    sample = sim.metrics_for(dev, time.time(), {})
    assert sample["cpu"]["cores"] == 12
    assert sample["memory"]["total_bytes"] == 32 * 1024**3
    assert {d["mount"]: d["total_bytes"] for d in sample["disks"]} == {"/": 10**12, "/data": 2 * 10**12}
    inventory = sim.report_for(dev)["inventory"]
    assert "i5-10400" in inventory["cpu_model"] and inventory["cpu_cores"] == 6 and inventory["cpu_threads"] == 12


def test_gpu_uuids_are_made_up_stable_and_in_nvidia_format():
    import re

    dev = sim.BY_NAME["gpu-server"]
    uuids = [dev.gpu_uuid(g) for g in dev.gpus]
    assert len(set(uuids)) == 5 and uuids == [dev.gpu_uuid(g) for g in dev.gpus]
    for u in uuids:
        assert re.fullmatch(r"GPU-[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", u)
    assert sim.BY_NAME["trading-pc"].gpu_uuid(sim.BY_NAME["trading-pc"].gpus[0]) not in uuids


def test_gpu_labels_prefilled_by_uuid(monkeypatch):
    import asyncio

    import httpx

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = __import__("json").loads(request.content)
        return httpx.Response(200, json={"data": {"applied": True}})

    monkeypatch.setattr(sim, "SIM_TOKEN", "sim-token")
    dev = sim.BY_NAME["gpu-server"]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await sim.DeviceRunner(dev, http).prefill_gpu_labels("dev_00000000000000000001")

    assert asyncio.run(run()) is True
    assert seen["url"].endswith("/v1/internal/simulator/gpu-labels") and seen["auth"] == "Bearer sim-token"
    labels = seen["body"]["labels"]
    assert labels[dev.gpu_uuid(dev.gpus[3])] == "Tributune worker 1"
    assert labels[dev.gpu_uuid(dev.gpus[0])] == "Teralink STT"
    assert sorted(labels.values()) == sorted(["Teralink STT", "Tributune worker 2", "spare", "Tributune worker 1", "LLM"])


def test_update_items_have_description_version_change_and_source():
    for item in sim.report_for(sim.BY_NAME["gpu-server"])["updates"]["items"]:
        assert item["source"] and item["description"] and "noble" not in item["description"]
        assert item["current_version"] and item["version"] and item["current_version"] != item["version"]
    win = sim.report_for(sim.BY_NAME["trading-pc"])["updates"]["items"]
    assert win[0]["name"].startswith("KB") and win[0]["source"] == "Security Updates"


@pytest.mark.parametrize("dev", sim.DEVICES, ids=lambda d: d.name)
def test_samples_and_reports_are_valid(dev):
    sample = MetricsSample.model_validate(sim.metrics_for(dev, time.time(), {}))
    assert len(sample.gpus) == len(dev.gpus)
    for g in sample.gpus:
        assert g.power_w <= g.power_limit_w + 0.01
    if dev.os == "windows":
        assert sample.cpu.temperature_c is None
    report = ReportData.model_validate(sim.report_for(dev))
    assert report.inventory["simulated"] is True


def test_hot_gpu_control(tmp_path):
    assert sim.main(["hot-gpu", "gpu-server", "2", "87"]) == 0
    sample = sim.metrics_for(sim.BY_NAME["gpu-server"], time.time(), {})
    assert sample["gpus"][2]["temperature_c"] == 87
    assert sim.main(["cool", "gpu-server"]) == 0
    assert sim.metrics_for(sim.BY_NAME["gpu-server"], time.time(), {})["gpus"][2]["temperature_c"] < 80


def test_gpus_mix_idle_and_busy():
    dev = sim.BY_NAME["gpu-server"]
    for t in (0.0, 400.0):  # the bursty GPU is busy at one time and idle at the other
        utils = [g["utilization_percent"] for g in sim.metrics_for(dev, t, {})["gpus"]]
        assert utils[1] > 5 and utils[3] > 5, utils
        assert utils[2] <= 5 and utils[4] <= 5, utils
    bursty = {sim.metrics_for(dev, t, {})["gpus"][0]["utilization_percent"] > 5 for t in range(0, 800, 40)}
    assert bursty == {True, False}
    idle = sim.metrics_for(dev, 0.0, {})["gpus"][2]
    assert idle["power_w"] < 30 and idle["temperature_c"] < 45
    assert sim.metrics_for(sim.BY_NAME["trading-pc"], 0.0, {})["gpus"][0]["utilization_percent"] <= 5


def test_signed_command_verified_once_and_planned():
    signer = CommandSigner(SEED)
    dev = sim.BY_NAME["gpu-server"]
    uuid = dev.gpu_uuid(dev.gpus[2])
    signed = signer.sign(command_id="cmd_1", device_id="dev_1", action="set_power_limit",
                         params={"gpu_uuid": uuid, "watts": 105}, ttl_seconds=120)
    verifier = sim.Verifier(signer.public_key, "dev_1", set())
    body = verifier.verify(signed.payload, signed.signature)
    assert sim.plan(dev, body["action"], body["params"], {}) == [f"nvidia-smi -i {uuid} -pl 105"]
    with pytest.raises(ValueError, match="replayed"):
        verifier.verify(signed.payload, signed.signature)


def test_tampered_wrong_device_and_expired_commands_rejected():
    signer = CommandSigner(SEED)
    signed = signer.sign(command_id="c", device_id="dev_1", action="reboot", params={}, ttl_seconds=120)
    with pytest.raises(ValueError, match="bad signature"):
        sim.Verifier(signer.public_key, "dev_1", set()).verify(signed.payload[:-2] + "AA", signed.signature)
    with pytest.raises(ValueError, match="wrong device"):
        sim.Verifier(signer.public_key, "dev_2", set()).verify(signed.payload, signed.signature)
    old = signer.sign(command_id="c", device_id="dev_1", action="reboot", params={}, ttl_seconds=120,
                      now=time.time() - 600)
    with pytest.raises(ValueError, match="expired"):
        sim.Verifier(signer.public_key, "dev_1", set()).verify(old.payload, old.signature)


def test_plan_enforces_allowlist_and_ranges():
    dev = sim.BY_NAME["gpu-server"]
    with pytest.raises(ValueError, match="out of range"):
        sim.plan(dev, "set_power_limit", {"gpu_uuid": dev.gpu_uuid(dev.gpus[0]), "watts": 300}, {})
    with pytest.raises(ValueError, match="not enabled"):
        sim.plan(sim.BY_NAME["notebook-1"], "shutdown", {}, {})
    steps = sim.plan(dev, "apply_security_updates", {}, {})
    assert "nvidia" not in steps[1] and "openssl" in steps[1]
    assert "linux-image-generic" not in steps[1]  # protected, even though it is not held
    assert len(sim.plan(dev, "reduce_all_gpus", {"percent": 80}, {})) == 5


def test_offline_and_status_commands(capsys):
    assert sim.main(["offline", "notebook-2"]) == 0
    assert sim.control()["offline"] == ["notebook-2"]
    assert sim.main(["online", "notebook-2"]) == 0
    assert sim.control()["offline"] == []
    assert sim.main(["status"]) == 0
    assert "not paired" in capsys.readouterr().out
    assert sim.main(["bogus"]) == 2


def test_physical_disks_mirror_the_hosts_with_made_up_identities():
    t = time.time()
    gpu = sim.metrics_for(sim.BY_NAME["gpu-server"], t, {})
    MetricsSample.model_validate(gpu)  # the API accepts it
    disks = gpu["physical_disks"]
    assert [(d["model"], d["type"], d["transport"], d["size_bytes"], d["mounts"]) for d in disks] == [
        ("Samsung SSD 870 EVO 1TB", "ssd", "sata", 10**12, ["/", "/boot/efi"]),
        ("Samsung SSD 870 EVO 2TB", "ssd", "sata", 2 * 10**12, ["/data"]),
    ]
    assert gpu["disk_monitor"] == {"supported": True}
    assert {u["name"] for u in gpu["disk_top"]} >= {"ollama", "comfyui"}
    assert {c["name"] for c in gpu["container_io"]} == {"ollama", "comfyui", "teraops-prometheus-1"}
    backup = sim.metrics_for(sim.BY_NAME["backup-server"], t, {})
    MetricsSample.model_validate(backup)
    hdd = [d for d in backup["physical_disks"] if d["type"] == "hdd"]
    assert len(hdd) == 1 and hdd[0]["mounts"] == ["/backup"] and hdd[0]["size_bytes"] == 8 * 10**12
    for d in disks + backup["physical_disks"]:
        assert d["serial"].startswith("SIM") and d["wwn"].startswith("5000c0de")
        assert d["smart"]["state"] == "ok" and d["smart"]["passed"] is True
    windows = sim.metrics_for(sim.BY_NAME["trading-pc"], t, {})
    assert windows["physical_disks"] == [] and windows["disk_monitor"] == {"supported": False, "note": "linux_only"}


def test_disk_id_matches_the_agent_derivation():
    # agent/internal/disks StableID("5000c0de0000a001", ...) gives the same value (see disks_test.go).
    assert sim.GPU_SERVER_DISKS[0].disk_id() == "dsk_df211157c0d83138"


def test_backup_hdd_crc_count_rises_slowly(monkeypatch):
    monkeypatch.setattr(sim, "STARTED", 1_800_000_000.0)
    hdd = sim.BACKUP_DISKS[1]
    start = sim.STARTED

    def crc(offset):
        return sim.disk_sample(sim.BY_NAME["backup-server"], hdd, start + offset)["smart"]

    assert crc(90)["udma_crc_errors"] == 3
    after = crc(135)
    assert after["udma_crc_errors"] == 4
    # The SMART read that saw the change is dated when it happened, not at the 10-minute boundary before it.
    assert after["checked_at"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start + 120))
    assert crc(1919)["udma_crc_errors"] == 4
    assert crc(1921)["udma_crc_errors"] == 5
    # Other disks keep their count.
    assert sim.disk_sample(sim.BY_NAME["backup-server"], sim.BACKUP_DISKS[0], start + 4000)["smart"]["udma_crc_errors"] == 0
