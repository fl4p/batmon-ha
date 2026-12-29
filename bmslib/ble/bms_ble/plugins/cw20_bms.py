"""Module to support ATORCH CW20 Smart Shunt (BLE)."""

from collections.abc import Mapping
from typing import Any, ClassVar, Final, cast, override

from aiobmsble import BMSSample, BMSInfo, TempSensor
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, GattDef, MatcherPattern
from bleak.backends.characteristic import BleakGATTCharacteristic


#: the meter's Ah counter. Not an aiobmsble sample key (upstream has no charge
#: throughput); BLE_BMS_wrap publishes it as batmon's total_charge_throughput.
THROUGHPUT: Final = cast(BMSValue, "total_charge_throughput")


class BMS(BaseBMS):
    """ATORCH CW20 Smart Shunt class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "ATORCH", "model": "CW20 DC Meter"}
    GATT: ClassVar[GattDef] = GattDef(services=("ffe0",), rx="ffe1", tx="ffe2")

    HEAD: Final[bytes] = bytes([0xFF, 0x55])  # frame header
    # фактична довжина кадру може різнитись; візьмемо мінімум,
    # але не будемо відсікати довші
    MIN_FRAME_LEN: Final[int] = 28

    # Макет А: "zero-padded" (3-байтові voltage/current/capacity + 4-байт energy)
    _FIELDS_A: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 4, 3, False, lambda x: x / 10.0),  # 0.1 V
        BMSDp("current", 7, 3, True, lambda x: x / 1000.0),  # 0.001 A (signed)
        BMSDp(THROUGHPUT, 10, 3, False, lambda x: x / 1000.0),  # 0.001 Ah
        BMSDp("temperatures", 24, 2, False, lambda x: [TempSensor(float(x))]),  # °C
    )
    _ENERGY_A: Final[tuple[int, int, float]] = (13, 4, 100.0)  # 0.01 kWh

    # Макет B: "compact"
    # Напруга/струм = 2 байти; ємність = 3 байти; енергія = 4 байти, починаючи з offset 11
    _FIELDS_B: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 4, 2, False, lambda x: x / 10.0),  # 0.1 V
        BMSDp("current", 6, 2, True, lambda x: x / 1000.0),  # 0.001 A (signed)
        BMSDp(THROUGHPUT, 8, 3, False, lambda x: x / 1000.0),  # 0.001 Ah
        BMSDp("temperatures", 24, 2, False, lambda x: [TempSensor(float(x))]),  # °C
    )
    _ENERGY_B: Final[tuple[int, int, float]] = (11, 4, 100.0)  # 0.01 kWh (big-endian)

    @override
    def _init_state(self) -> None:
        """CW20 keeps all state in the BaseBMS receive buffer and event."""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Provide matcher for advertisement."""
        return (
            {
                "local_name": "CW20*",
                "service_uuid": BMS.GATT.services[0],
                "connectable": True,
            },
        )

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Return CW20 device information."""
        return {"manufacturer": "ATORCH", "model": "CW20 DC Meter"}

    @staticmethod
    @override
    def _raw_values() -> frozenset[BMSValue]:
        """Values computed here from voltage and current."""
        return frozenset({"power", "battery_charging"})

    @override
    def _notification_handler(
        self, _sender: BleakGATTCharacteristic, data: bytearray
    ) -> None:
        """Handle notify data from CW20."""
        if not data or not data.startswith(BMS.HEAD):
            self._log.debug("Invalid header")
            return
        if len(data) < BMS.MIN_FRAME_LEN:
            self._log.debug("Frame too short: %s", len(data))
            return
        self._frame.clear()
        self._frame.extend(data)
        self._msg_event.set()

    @staticmethod
    def _within_physical_limits(sample: Mapping[str, Any]) -> bool:
        """Basic sanity checks to choose between layouts."""
        v = sample.get("voltage")
        i = sample.get("current")
        c = sample.get(THROUGHPUT)
        e = sample.get("energy")
        return (
            isinstance(v, (int, float))
            and 0.1 <= v <= 1000.0
            and (i is None or isinstance(i, (int, float)) and -1000.0 <= i <= 1000.0)
            and (c is None or isinstance(c, (int, float)) and 0.0 <= c <= 1e6)
            and (e is None or isinstance(e, (int, float)) and 0.0 <= e <= 1e6)
        )

    @staticmethod
    def _decode_layout(
        fields: tuple[BMSDp[BMSValue], ...],
        energy: tuple[int, int, float],
        frame: bytes,
    ) -> BMSSample:
        """Decode a layout; energy is outside BMSSample/BMSValue in aiobmsble 1.0."""
        sample: dict[str, Any] = dict(BMS._decode_data(fields, frame))
        pos, size, scale = energy
        if pos + size <= len(frame):
            sample["energy"] = int.from_bytes(frame[pos : pos + size], "big") / scale
        return cast(BMSSample, sample)

    @override
    async def _update(self) -> BMSSample:
        """Parse stored frame into a sample."""
        frame = bytes(self._frame)
        if not frame:
            return {}

        # спершу пробуємо макет B (2b V/I, 3b capacity, 4b energy)
        sample = BMS._decode_layout(BMS._FIELDS_B, BMS._ENERGY_B, frame)
        if not BMS._within_physical_limits(sample):
            # fallback на макет A
            sample = BMS._decode_layout(BMS._FIELDS_A, BMS._ENERGY_A, frame)

        v = sample.get("voltage")
        i = sample.get("current")
        if isinstance(v, (int, float)) and isinstance(i, (int, float)):
            # CW20 показує потужність цілими ватами — округлимо, щоб збігтись з тестом
            sample["power"] = round(v * i, 0)
            sample["battery_charging"] = i > 0

        return sample
