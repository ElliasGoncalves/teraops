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
    gpus = sim.BY_NAME["gpu-server"].gpus
    assert [g.name.split()[-2] + " " + g.name.split()[-1] for g in gpus] == ["1660 SUPER"] * 2 + ["RTX 3070"] * 3
    assert [g.limit for g in gpus] == [80, 80, 110, 110, 110]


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
    assert len(sim.plan(dev, "reduce_all_gpus", {"percent": 80}, {})) == 5


def test_offline_and_status_commands(capsys):
    assert sim.main(["offline", "notebook-2"]) == 0
    assert sim.control()["offline"] == ["notebook-2"]
    assert sim.main(["online", "notebook-2"]) == 0
    assert sim.control()["offline"] == []
    assert sim.main(["status"]) == 0
    assert "not paired" in capsys.readouterr().out
    assert sim.main(["bogus"]) == 2
