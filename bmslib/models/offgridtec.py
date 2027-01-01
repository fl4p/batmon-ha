"""Decoder for the legacy Offgridtec OGT-12200 BLE protocol."""

import binascii

from bmslib.bms import BmsSample
from bmslib.ble.bt import BtBms


class OffgridtecBt(BtBms):
    """Decode unsolicited ASCII-hex records sent by legacy OGT batteries.

    Observed GATT layout::

        service 0000ffe0-0000-1000-8000-00805f9b34fb
        notify  0000ffe4-0000-1000-8000-00805f9b34fb

    A wire record starts with binary ``B6`` followed by 112 ASCII-hex
    characters. Those characters encode 54 data bytes and a two-byte,
    big-endian additive checksum. Eight binary ``03`` padding bytes commonly
    separate records, but parsing does not depend on their number.
    """

    UUID_RX = "0000ffe4-0000-1000-8000-00805f9b34fb"
    TIMEOUT = 15

    FRAME_MARKER = 0xB6
    RECORD_LEN = 56
    RECORD_HEX_LEN = RECORD_LEN * 2
    CHECKSUM_DATA_LEN = 54
    MAX_CELLS = 16

    # Raw byte 18 is confirmed as the alarm/status byte. No public Topband
    # protocol document describes its bit positions, so this ordering follows
    # the eight indicators in the vendor app (HV through HTC). Captures with no
    # active alarm contain zero, confirming the polarity but not each bit.
    ALARM_BITS = ("hv", "lv", "occ", "ocd", "ltd", "ltc", "htd", "htc")

    def __init__(self, address, **kwargs):
        super().__init__(address, **kwargs)
        self._buffer = bytearray()
        self._last_record = None

    def _notification_handler(self, sender, data):
        self.logger.debug(
            "%s: FFE4 notify handle=%s len=%d data=%s",
            self.name,
            getattr(sender, "handle", sender),
            len(data),
            bytes(data).hex(" "),
        )
        self._buffer.extend(data)
        self._process_buffer()

    @staticmethod
    def _is_ascii_hex(data: bytes) -> bool:
        return all(
            0x30 <= value <= 0x39
            or 0x41 <= value <= 0x46
            or 0x61 <= value <= 0x66
            for value in data
        )

    def _process_buffer(self):
        """Drain every complete record the buffer holds.

        A 244-byte MTU (normal on BlueZ >= 5.5 and on ESPHome proxies) carries two
        121-byte wire records per notification, so stopping after the first one grew
        the backlog by one record per burst: unbounded memory and a monotonically
        staler reading. Only the newest record resolves the pending fetch.
        """
        newest = None
        while True:
            try:
                start = self._buffer.index(self.FRAME_MARKER)
            except ValueError:
                # B6 is a single-byte marker, so no partial prefix needs to be
                # retained. This also bounds noise received before a record.
                self._buffer.clear()
                break

            if start:
                del self._buffer[:start]

            wire_len = 1 + self.RECORD_HEX_LEN
            if len(self._buffer) < wire_len:
                break

            candidate = bytes(self._buffer[1:wire_len])
            try:
                # Strict hex conversion also validates the characters in C. Unlike
                # bytes.fromhex(), unhexlify rejects embedded ASCII whitespace.
                raw = binascii.unhexlify(candidate)
            except binascii.Error:
                del self._buffer[0]
                continue
            record = self._decode_record(raw)
            if record is None:
                del self._buffer[0]
                continue

            del self._buffer[:wire_len]
            newest = record

        if newest is not None:
            self._last_record = newest
            # The device keeps pushing after a fetch is served. set_result() removes a
            # future that is already done, which would lose the result for a wait_for()
            # that has not looked it up yet, so only resolve one that is still waiting.
            if self._fetch_futures.is_waiting("realtime"):
                self._fetch_futures.set_result("realtime", newest)

    @staticmethod
    def _u16(raw: bytes, offset: int) -> int:
        # byte offset, like _u32/_i32 below
        return int.from_bytes(raw[offset:offset + 2], "little", signed=False)

    @staticmethod
    def _u32(raw: bytes, offset: int) -> int:
        return int.from_bytes(raw[offset:offset + 4], "little", signed=False)

    @staticmethod
    def _i32(raw: bytes, offset: int) -> int:
        return int.from_bytes(raw[offset:offset + 4], "little", signed=True)

    def _decode_record(self, raw: bytes):
        if len(raw) != self.RECORD_LEN:
            return None

        expected_checksum = int.from_bytes(raw[54:56], "big")
        if sum(raw[:self.CHECKSUM_DATA_LEN]) & 0xFFFF != expected_checksum:
            return None

        voltage_mv = self._u32(raw, 0)
        raw_current = self._i32(raw, 4)
        capacity_mah = self._u32(raw, 8)
        cycles = self._u16(raw, 12)
        soc = self._u16(raw, 14)
        temperature = self._u16(raw, 16) / 10.0 - 273.15
        problem_code = raw[18]
        alarms = {
            name: bool(problem_code & (1 << bit))
            for bit, name in enumerate(self.ALARM_BITS)
        }

        if not 0 <= soc <= 100 or not -40 <= temperature <= 100:
            return None

        cell_slots = [self._u16(raw, offset)
                      for offset in range(22, 22 + 2 * self.MAX_CELLS, 2)]
        try:
            cell_count = max(index for index, value in enumerate(cell_slots) if value) + 1
        except ValueError:
            return None

        cells = cell_slots[:cell_count]
        # Only reject what no lithium cell can read. A genuine over- or
        # under-voltage cell, or one dead sense line in a non-trailing slot, must
        # still be published - that is exactly when the alarm bits matter - so the
        # window is not the normal operating range.
        if any(cell > 5000 for cell in cells):
            return None

        # A zero slot inside the pack is a sense line reading nothing, so the sum is
        # short by a whole cell and cannot be compared with the pack voltage - which
        # is measured at the terminals and does not follow it. The checksum still
        # covers integrity, and the record has to reach HA for the alarm bits.
        if all(cells):
            # Pack voltage is measured after the shunt and the MOSFETs, so the cell sum
            # drifts from it under load (0-3 mV at the ~4 A of the captures,
            # proportionally more at high current). This only has to catch a decode
            # that is off by volts, not millivolts.
            #
            # It cannot catch every misframing: a cell region rotated by one slot keeps
            # both the checksum and the sum intact. Records are length-delimited and
            # checksummed on the wire, so that is a property of the cross-check, not an
            # observed failure mode.
            if abs(sum(cells) - voltage_mv) > max(500, voltage_mv * 0.05):
                return None

        app_current = raw_current / 1000.0
        return {
            "voltage": voltage_mv / 1000.0,
            "raw_current": app_current,
            "current": -app_current,  # BatMon: discharge is positive
            # The Topband app labels this stable value as the pack's design
            # capacity. It is not the SoC-dependent remaining charge.
            "capacity": capacity_mah / 1000.0,
            "soc": soc,
            "cycles": cycles,
            "temperature": temperature,
            "problem_code": problem_code,
            "alarms": alarms,
            # These adjacent bytes are exposed for trace diagnostics only.
            # Their individual bit semantics are not documented well enough
            # to publish named states yet.
            "pack_status": raw[19],
            "afe_status": raw[20],
            "status_byte_3": raw[21],
            "cells": cells,
            "cell_slots": cell_slots,
            "checksum": expected_checksum,
        }

    async def connect(self, **kwargs):
        await super().connect(**kwargs)
        self._buffer.clear()
        self._last_record = None
        # Keep the initial subscription in connect(): besides starting the
        # first burst, this makes an incomplete GATT discovery fail before
        # BtBms marks the connection as fully initialized.
        await self.start_notify(self.UUID_RX, self._notification_handler)

    async def disconnect(self):
        try:
            await self.stop_notify(self.UUID_RX)
        finally:
            await super().disconnect()

    async def fetch(self) -> BmsSample:
        with self._fetch_futures.acquire("realtime"):
            # The legacy OGT sends only a short burst after FFE4 is subscribed.
            # BtBms.start_notify() first removes an existing subscription, so
            # refreshing it here also triggers a new burst on a keep-alive link.
            # Acquire the future first because notifications can arrive before
            # start_notify() itself returns.
            await self.start_notify(self.UUID_RX, self._notification_handler)
            record = await self._fetch_futures.wait_for("realtime", self.TIMEOUT)

        self.logger.debug(
            "%s: U=%.3fV I_app=%+.3fA I_batmon=%+.3fA SOC=%d%% "
            "cycles=%d T=%.1fC cells=%s",
            self.name,
            record["voltage"],
            record["raw_current"],
            record["current"],
            record["soc"],
            record["cycles"],
            record["temperature"],
            "/".join(f"{value / 1000:.3f}" for value in record["cells"]),
        )

        return BmsSample(
            voltage=record["voltage"],
            current=record["current"],
            soc=record["soc"],
            capacity=record["capacity"],
            num_cycles=record["cycles"],
            temperatures=[record["temperature"]],
            battery_charging=record["current"] < 0,
            problem_code=record["problem_code"],
            alarms=record["alarms"],
        )

    async def fetch_voltages(self):
        return self._last_record["cells"] if self._last_record else []

    async def fetch_temperatures(self):
        return [self._last_record["temperature"]] if self._last_record else []

    def debug_data(self):
        return self._last_record
