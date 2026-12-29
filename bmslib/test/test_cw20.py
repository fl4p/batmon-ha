"""Tests for CW20 BMS plugin."""

import asyncio
import json
import pathlib
from types import SimpleNamespace

from aiobmsble import BMSConfig

from bmslib.ble.bms_ble.plugins import cw20_bms


def load_frames():
    """Load test frames from JSON file."""
    path = pathlib.Path(__file__).parent / "data" / "cw20_bms.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)["frames"]


def test_cw20_decode_frames():
    """Decode known CW20 frames and compare with expected values."""
    dev = SimpleNamespace(address="00:11:22:33:44:55", name="CW20_BLE", details={})
    bms = cw20_bms.BMS(ble_device=dev, config=BMSConfig(keep_alive=True))

    for frame in load_frames():
        raw = bytes.fromhex(frame["hex"])
        bms._notification_handler(None, raw)  # simulate BLE notify
        sample = asyncio.run(bms._update())
        for old_key, expected in frame["expected"].items():
            if old_key == "temperature":
                assert "temperatures" in sample
                assert len(sample["temperatures"]) == 1
                actual = float(sample["temperatures"][0])
            else:
                key = "total_charge_throughput" if old_key == "cycle_capacity" else old_key
                assert key in sample
                actual = sample[key]
            assert abs(actual - expected) < 0.01, f"{old_key}: {actual} != {expected}"
