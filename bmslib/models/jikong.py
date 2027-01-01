"""
 JK, jikong

Manual
https://github.com/NEEY-electronic/JK/blob/JK-BMS/JKBMS%20INSTRUCTION.pdf

https://github.com/jblance/mpp-solar/blob/master/mppsolar/protocols/jk02.py
https://github.com/jblance/jkbms
https://github.com/sshoecraft/jktool/blob/main/jk_info.c
https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp
https://github.com/PurpleAlien/jk-bms_grafana


fix connection abort:
- https://github.com/hbldh/bleak/issues/631 (use bluetoothctl !)
- https://github.com/hbldh/bleak/issues/666

"""
import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import List, Callable, Dict, Optional, Tuple

from bmslib.bms import BmsSample, DeviceInfo
from bmslib.ble.bt import BtBms, enumerate_services
from bmslib.models.jk_settings import SETTINGS, decode_settings, encode_setting, format_changes
from bmslib.util import to_hex_str


@dataclass
class WriteResult:
    """Outcome of JKBt.write_setting: `ok` only if the settings frame read back
    after the write holds the requested value and no other setting changed."""
    ok: bool
    name: str
    before: object
    requested: object
    after: object
    reason: str = ''
    # other settings that changed with the write: {name: (before, after)}
    others: dict = field(default_factory=dict)


def calc_crc(message_bytes):
    return sum(message_bytes) & 0xFF


def read_str(buf, offset, encoding='utf-8'):
    # errors='replace': some JK firmwares put non-UTF8 bytes in the device-info
    # block (#349: 0xbf), which must not crash the sampling loop over a version string.
    return buf[offset:buf.index(0x00, offset)].decode(encoding=encoding, errors='replace')


def _jk_command(address, value: list = ()):
    n = len(value)
    assert n <= 13, "val %s too long" % value
    frame = bytes([0xAA, 0x55, 0x90, 0xEB, address, n])
    frame += bytes(value)
    frame += bytes([0] * (13 - n))
    frame += bytes([calc_crc(frame)])
    return frame


MIN_RESPONSE_SIZE = 300

HEADER = bytes([0x55, 0xAA, 0xEB, 0x90])
FRAME_SIZE = MIN_RESPONSE_SIZE  # a JK response frame is exactly 300 B, CRC in the last one

# Response types the BMS actually sends: 0x01 settings, 0x02 status, 0x03 device info.
# calc_crc is an 8-bit sum, so a HEADER-looking sequence in junk has a ~1/256 chance
# of its 300-byte window passing the checksum. Accepting such a window would silently
# swallow the real frame behind it, so also require a known type byte.
RESPONSE_TYPES = frozenset((0x01, 0x02, 0x03))


def feed_frames(buf: bytearray, chunk: bytes) -> Tuple[List[bytes], int, List[bytes]]:
    """Accumulate ``chunk`` into ``buf`` and return
    ``(complete frames, discarded junk bytes, corrupt frames)``.
    Returned frames are CRC-checked and removed from ``buf``.

    The JK BLE endpoint is a UART bridge: notify packets carry a raw byte stream
    and do *not* respect frame boundaries. One packet can hold the tail of one
    frame and the head of the next (#377: a 384 B buffer = frame 0x01 + the first
    84 B of frame 0x03), and some firmwares splice non-protocol junk into the
    stream (an 'AT\\r\\n' flood, #370, or an echo of the host command frame).
    So we resync on HEADER and consume frame-by-frame instead of assuming that
    a notify packet starts a frame and that the buffer holds at most one.
    """
    buf.extend(chunk)
    frames: List[bytes] = []
    corrupt: List[bytes] = []
    dropped = 0
    keep = len(HEADER) - 1  # a header may straddle two notify packets

    while True:
        if len(buf) < len(HEADER):
            break

        idx = buf.find(HEADER)
        if idx < 0:
            dropped += len(buf) - keep
            del buf[:-keep]
            break
        if idx > 0:
            dropped += idx
            del buf[:idx]

        if len(buf) < FRAME_SIZE:
            break  # header-aligned but incomplete, wait for more packets

        frame = bytes(buf[:FRAME_SIZE])
        if (calc_crc(frame[:-1]) == frame[-1] and frame[4] in RESPONSE_TYPES
                and frame.find(HEADER, 1) < 0):
            del buf[:FRAME_SIZE]
            frames.append(frame)
            continue

        # Either a bad CRC (a real frame arrived corrupt), a header-shaped
        # sequence in junk whose window happened to pass the 8-bit sum, or a
        # frame with a notify packet dropped mid-way (#391): the window then
        # ends with the head of the *next* frame, header included, and passes
        # the sum once in 256. Neither is fixable by more data, and consuming
        # FRAME_SIZE here would eat the real frame behind it. Resync on the
        # next header instead.
        corrupt.append(frame)
        nxt = buf.find(HEADER, len(HEADER))
        if nxt < 0:
            del buf[:-keep]
            break
        del buf[:nxt]

    return frames, dropped, corrupt


class JKBt(BtBms):
    SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
    CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"

    TIMEOUT = 12
    REARM_TIMEOUT = 3  # wait for 0x02 after re-sending 0x96 on a stalled stream, see fetch()

    SOC_NOT_FULL_YET = 99.0  # when the gauge reaches 100% but no OV yet
    TEMPERATURE_STEP = 0.1
    TEMPERATURE_SMOOTH = 30

    # Throttle window for non-protocol junk on the notify characteristic. Some
    # firmwares (e.g. JK-PB inverters, #370) flood 'AT\r\n' on the shared UART;
    # logging one ERROR + full buffer per packet rolls the log over before the
    # real disconnect is captured and hammers I/O. Collapse to one line / window.
    JUNK_LOG_PERIOD = 30

    # Settings writes (write_setting). The BMS silently drops a write that arrives while it is
    # still answering a 0x96 settings query, although it acknowledges it (AA 55 90 EB C8 01 01);
    # seen on a JK-B2A8S30P fw 15.26: a write 1 s after the query applied, an immediate one not.
    WRITE_SETTLE_S = 1.0  # min. seconds between the last 0x96 query and a settings write
    READBACK_DELAY_S = 1.0  # seconds between the write and the read-back query

    def __init__(self, address, keep_alive=True, **kwargs):
        super().__init__(address, keep_alive=keep_alive, **kwargs)
        if kwargs.get('pin'):
            self.logger.warning('JK usually does not use a pairing PIN')
        self._buffer = bytearray()
        self._junk_count = 0
        self._junk_log_t = 0.0
        self._resp_table: Dict[int, Tuple[bytearray, float]] = {}
        self.num_cells = None
        self._callbacks: Dict[int, List[Callable[[bytes], None]]] = defaultdict(List)
        self.char_handle_notify = None
        self.char_handle_write = None
        self.is_new_11fw_32s = None  # https://github.com/syssi/esphome-jk-bms/blob/main/esp32-ble-example.yaml#L6
        # True only when the JK02_32S protocol is known, not guessed: the firmware version parsed
        # as major >= 11, or the type is forced to 32s (JKBt_32s). is_new_11fw_32s alone is not
        # enough, _decode_sample falls back to True when detection failed, and a JK02_24S BMS
        # gives other meanings to the same registers (e.g. 0x21 is voltage calibration there).
        self.settings_protocol_confirmed = False
        # completed connect() calls. Every new link goes through connect() (BtBms.__aenter__, also
        # after the sampler's periodic reconnect or a half-done connect), and it is only counted
        # once the link answered; the settings service re-reads the settings when it changes.
        self.connect_count = 0
        self._has_float_charger = None # used for the `float_charge` switch
        self.settings: Optional[dict] = None  # decoded 0x01 settings frame, see refresh_settings()
        self.settings_raw: Optional[bytes] = None
        # time.monotonic() of the last 0x96 settings query: set when it is sent and again when answered
        self._settings_query_t: Optional[float] = None
        # serialises register writes: set_switch/set_soc come from the MQTT action loop and must
        # not land inside a write_setting (its settle window, or its read-back, where e.g. a
        # float_charge toggle would read as "also changed" and lock settings writes)
        self._write_lock = asyncio.Lock()
        # bumped by every switch/SOC write; self.settings is only a valid write baseline while
        # _settings_gen (the count when it was decoded) still equals it
        self._switch_gen = 0
        self._settings_gen = -1

    def _notification_handler(self, _sender, data):
        data = bytes(data)
        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug("bms msg(%d) (buf%d): %s\n", len(data), len(self._buffer), to_hex_str(data))

        # Supersedes the #373 IndexError guard: feed_frames only ever indexes a
        # complete FRAME_SIZE window, so a short buffer can no longer overrun.
        frames, dropped, corrupt = feed_frames(self._buffer, data)

        # feed_frames consumes or trims on every iteration, so it must return with
        # less than one frame still buffered: either a header-aligned partial frame
        # or the <= 3 byte straddle reserve. More than that means the resync logic
        # stopped consuming, and keeping the buffer would stall decoding forever -
        # resync, and make the bug visible instead of growing quietly.
        # Do NOT key this on `dropped` (#392): junk is already deleted by the time
        # it is counted, so what is left over is the partial frame we still need,
        # and dropping it turns a recoverable split frame into a lost one (#377).
        if len(self._buffer) >= FRAME_SIZE:
            self.logger.error("%s framing invariant broken, %d byte(s) buffered after "
                              "parsing (>= one %d B frame), resyncing - please report",
                              self.name, len(self._buffer), FRAME_SIZE)
            self._buffer.clear()

        for frame in corrupt:
            # A real frame that arrived corrupted - rare, keep visible.
            self.logger.error("%s crc check failed, discarding frame 0x%02x: %s...",
                              self.name, frame[4], to_hex_str(frame[:32]))

        if dropped:
            # Non-protocol junk on the notify char, e.g. a JK-PB inverter flooding
            # 'AT\r\n' on the shared UART (#370). Throttle so a flood cannot roll
            # the log over before the real disconnect is captured.
            now = time.time()
            self._junk_count += dropped
            if now - self._junk_log_t >= self.JUNK_LOG_PERIOD:
                self.logger.warning(
                    "%s discarded %d junk byte(s) between frames in %.0fs "
                    "(e.g. JK-PB AT-flood #370); last %d bytes: %.40s",
                    self.name, self._junk_count,
                    (now - self._junk_log_t) if self._junk_log_t else 0,
                    len(data), to_hex_str(data))
                self._junk_log_t = now
                self._junk_count = 0

        for frame in frames:
            self._junk_count = 0
            self._decode_msg(bytearray(frame))

    def _status_frame_implausible(self, buf: bytearray) -> Optional[str]:
        """Physical sanity check on a 0x02 status frame; returns the reason or None.

        calc_crc is an 8-bit sum, so a frame spliced from two status frames after a
        dropped notify packet (a busy ESPHome proxy, #391) still passes the checksum
        once in 256. Every field after the splice is then read at the wrong offset,
        e.g. 1,216,000 V and 130 GW published to HA. The layout must be known.
        """
        from bmslib.models.jk04 import looks_like_jk04_status
        if looks_like_jk04_status(buf):
            # an old JK active balancer: its frames never decode as JK02, see models/jk04.py
            return 'float32 cell voltages, this is a JK04 device, set `type: jk04`'
        if self.is_new_11fw_32s is None:
            return None
        offset = 32 if self.is_new_11fw_32s else 0
        slots = 32 if self.is_new_11fw_32s else 24
        cells = [int.from_bytes(buf[6 + 2 * i:8 + 2 * i], 'little') for i in range(slots)]
        live = [mv for mv in cells if mv]
        if any(not 500 <= mv <= 5000 for mv in live):
            return 'cell voltage out of range: %s' % live
        if self.num_cells and len(live) > self.num_cells:
            return '%d cell voltages for a %d cell pack' % (len(live), self.num_cells)
        voltage = int.from_bytes(buf[118 + offset:122 + offset], 'little') * 1e-3
        cell_sum = sum(live) * 1e-3
        # a cell reading 0 (broken sense wire) must not drop the whole pack from HA
        if abs(voltage - cell_sum) > 0.15 * cell_sum + 1.0:
            return 'pack %.2f V vs cell sum %.2f V' % (voltage, cell_sum)
        current = int.from_bytes(buf[126 + offset:130 + offset], 'little', signed=True) * 1e-3
        if abs(current) > 2000:
            return 'current %.0f A' % current
        # fields behind the splice: the next frame's cell voltages land here
        for i in (130, 132):
            t = int.from_bytes(buf[i + offset:i + offset + 2], 'little', signed=True)
            if t != -2000 and not -500 <= t <= 1500:
                return 'temperature %.1f C' % (t / 10)
        if buf[141 + offset] > 100:
            return 'SOC %d %%' % buf[141 + offset]
        return None

    def _decode_msg(self, buf: bytearray):
        resp_type = buf[4]
        self.logger.debug('got response %d (len%d)', resp_type, len(buf))
        if resp_type == 0x02:
            why = self._status_frame_implausible(buf)
            if why:
                # a JK04 unit streams these every second; say it once, not per frame
                jk04 = why.startswith('float32 cell voltages')
                log = self.logger.debug if jk04 and getattr(self, '_jk04_hint_logged', False) else self.logger.error
                log("%s implausible status frame, discarding (%s): %s...", self.name, why, to_hex_str(buf[:32]))
                if jk04:
                    self._jk04_hint_logged = True
                return
        self._resp_table[resp_type] = buf, time.time()
        if self._fetch_futures.is_waiting(resp_type):
            # a second streamed frame before the waiter runs (a slow proxy write, #391)
            # must not make set_result delete the resolved future
            self._fetch_futures.set_result(resp_type, buf[:])
        callbacks = self._callbacks.get(resp_type, None)
        if callbacks:
            for cb in callbacks:
                cb(buf)

    async def _ensure_services_discovered(self, timeout=4):
        # JK v19 firmware (e.g. 19.24, #346/#306/#310) sometimes returns from
        # connect() with client.services == [] — discovery silently failed, or
        # BlueZ handed back a stale empty cache. get_service() then raises the
        # cryptic "service ffe0 not found (have [])". Wait a beat (covers a
        # late-resolving discovery on bleak 2.x), force a re-discovery on older
        # bleak builds that still expose get_services(), then surface a clear
        # error with the workaround.
        deadline = time.monotonic() + timeout
        while True:
            if list(self.client.services):
                return
            get_svc = getattr(self.client, 'get_services', None)
            if get_svc is not None:
                try:
                    await get_svc()
                except Exception as e:
                    self.logger.debug("%s get_services() retry failed: %s", self.name, e)
                if list(self.client.services):
                    return
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "%s: GATT service discovery returned no services for %s. "
                    "Known JK v19 firmware issue / stale BlueZ cache. "
                    "Try `bluetoothctl remove %s` (or restart the bluetooth service), "
                    "then reconnect. If the BMS still won't connect, flashing JK firmware "
                    "19.05 or 19.10 has worked for others (see issue #306)."
                    % (self.name, self.address, self.address)
                )
            await asyncio.sleep(0.5)

    async def connect(self, timeout=20):
        """
        Connecting JK with bluetooth appears to require a prior bluetooth scan and discovery, otherwise the connectiong fails with
        `[org.bluez.Error.Failed] Software caused connection abort`. Maybe the scan triggers some wake up?
        :param timeout:`
        :return:
        """

        try:
            await super().connect(timeout=timeout / 2)
        except Exception as e:
            self.logger.debug("%s normal connect failed (%s), connecting with scanner (adapter: %s)", self.name,
                             str(e) or type(e), self._adapter or 'default')
            await self._connect_with_scanner(timeout=timeout)

        await self._ensure_services_discovered(timeout=4)

        service = self.get_service(self.SERVICE_UUID)
        self.char_handle_write = (self.find_char(self.CHAR_UUID, 'write', service=service) or
                                  self.find_char(self.CHAR_UUID, 'write-without-response', service=service))

        if self.char_handle_write is None:
            self.logger.warning("%s Write Characteristic %s not found, enum services:", self.name, self.CHAR_UUID)
            await enumerate_services(self.client, self.logger)

        if self.char_handle_write and hasattr(self.char_handle_write,
                                              'handle') and self.char_handle_write.handle == 0x03:
            # from https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp#L197C17-L197C17
            self.char_handle_notify = self.find_char(0x05, 'notify')

        if not self.char_handle_notify:
            # there might be 2 chars with same uuid (weird?), one for notify/read and one for write
            # https://github.com/fl4p/batmon-ha/issues/83
            self.char_handle_notify = self.find_char(self.CHAR_UUID, 'notify')

        self.logger.debug('char_handle_notify=%s, char_handle_write=%s', self.char_handle_notify,
                          self.char_handle_write)

        await self.start_notify(self.char_handle_notify, self._notification_handler)

        await self._q(cmd=0x97, resp=0x03)  # device info
        await self._q(cmd=0x96, resp=(0x02, 0x01))  # device state (resp 0x01 & 0x02)
        # after these 2 commands the bms will continuously send 0x02-type messages

        buf, _ = self._resp_table[0x01]
        self.num_cells = self._cells_from_settings_checked(buf)
        self.connect_count += 1

    def _cells_from_settings_checked(self, buf) -> int:
        n = self._num_cells_from_settings(buf)
        if not 0 < n <= 32 and buf[114] in (0, 1) and 0 < buf[34] <= 24:
            # JK04 keeps its cell count at byte 34 and the balancer switch at 114 (0 = off)
            raise ValueError("num_cells unexpected %s; if this is an old JK active balancer (JK-B2A16S, "
                             "JK-B2A24S, JK-B5A24S), set `type: jk04`" % n)
        # JK02_32S (e.g. JK-BD6A32S) carries up to 32 cells (#432)
        assert 0 < n <= 32, "num_cells unexpected %s" % n
        return n

    def _num_cells_from_settings(self, buf) -> int:
        return buf[114]

    async def disconnect(self):
        try:
            await self.client.stop_notify(self.char_handle_notify)
        except Exception as e:
            # link already gone (#391): still run the base disconnect
            self.logger.debug('%s stop_notify failed: %s', self.name, e)
        await super().disconnect()

    async def _q(self, cmd, resp, timeout=None):
        timeout = timeout or self.TIMEOUT
        await asyncio.sleep(.1)
        with await self._fetch_futures.acquire_timeout(resp, timeout=self.TIMEOUT / 2):
            frame = _jk_command(cmd, [])
            self.logger.debug("write %s", frame)
            if cmd == 0x96:
                # also when the answer never comes (timeout): the BMS may be busy with it anyway
                self._settings_query_t = time.monotonic()
            await self.client.write_gatt_char(self.char_handle_write, data=frame)
            res = await self._fetch_futures.wait_for(resp, timeout)
            if cmd == 0x96:
                self._settings_query_t = time.monotonic()
            return res

    async def _write(self, address, value):
        frame = _jk_command(address, value)
        self.logger.debug("write> %s", frame)
        await self.client.write_gatt_char(self.char_handle_write, data=frame)

    async def _settle_after_query(self):
        """A write arriving while the BMS still answers a 0x96 query is acked but dropped
        (see WRITE_SETTLE_S): wait until the last query is that long ago."""
        if self._settings_query_t is not None:
            wait = self.WRITE_SETTLE_S - (time.monotonic() - self._settings_query_t)
            if wait > 0:
                await asyncio.sleep(wait)

    async def fetch_device_info(self):
        # https://github.com/jblance/mpp-solar/blob/master/mppsolar/protocols/jkabstractprotocol.py
        # https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp#L1152
        buf, _ = self._resp_table[0x03]
        psk = read_str(buf, 6 + 16 + 8 + 16 + 40 + 11)
        if psk and self._has_float_charger is None:
            self.logger.info("PSK = '%s' (Note that anyone within BLE range can read this!)", psk)

        di = DeviceInfo(mnf="JK",
                        model=read_str(buf, 6),
                        hw_version=read_str(buf, 6 + 16),
                        sw_version=read_str(buf, 6 + 16 + 8),
                        name=read_str(buf, 6 + 16 + 8 + 16),
                        sn=read_str(buf, 6 + 16 + 8 + 16 + 40),
                        )
        self._has_float_charger = ('PB2A16S' in di.model) or ('PB1A16S' in di.model)
        return di

    async def has_float_charger(self):
        if self._has_float_charger is None:
            await self.fetch_device_info()
        return self._has_float_charger

    def _decode_sample(self, buf: bytearray, t_buf: float, has_float_charger: bool) -> BmsSample:
        buf_set, t_set = self._resp_table[0x01]

        offset = 0
        if self.is_new_11fw_32s is None:
            self.is_new_11fw_32s = True

        if self.is_new_11fw_32s:
            offset = 32
            self.logger.debug('New 11.x firmware, offset=%s', offset)

        i16 = lambda i: int.from_bytes(buf[i:(i + 2)], byteorder='little', signed=True)
        u32 = lambda i: int.from_bytes(buf[i:(i + 4)], byteorder='little', signed=False)
        f32u = lambda i: u32(i) * 1e-3
        f32s = lambda i: int.from_bytes(buf[i:(i + 4)], byteorder='little', signed=True) * 1e-3

        temp = lambda x: float('nan') if x == -2000 else (x / 10)

        temperatures = [temp(i16(130 + offset)), temp(i16(132 + offset))]
        if self.is_new_11fw_32s and len(buf) > 262 + offset:
            # T3, T4, T5 at 254/256/258, each shown by the JK app only while its bit (3, 4, 5) of byte 294 is set
            # (JK BMS 6.4.07 OneFragmentViewModel; doc/dev/JK_PROTOCOL.md). Absent probes below a present one stay
            # in the list as nan, so a probe keeps its number.
            present = [buf[262 + offset] >> b & 1 for b in (3, 4, 5)]
            last = max((k for k in range(3) if present[k]), default=-1)
            temperatures += [temp(i16(222 + 2 * k + offset)) if present[k] else float('nan') for k in range(last + 1)]

        # SOH and BMS-internal aged capacity only meaningful on 11.x firmware.
        # On legacy 24s firmware, offset 146 just mirrors the nominal capacity
        # and there's no SOH byte, so leave both fields nan.
        soh = float('nan')
        aged_capacity = float('nan')
        if self.is_new_11fw_32s:
            soh = float(buf[158 + offset])  # SOH at 158+offset = 190, 1 byte, %
            aged_capacity = f32u(146 + offset)  # BMS-computed effective Ah

        charge_remaining = f32u(142 + offset)  # "remaining capacity"
        # SOC byte at 141 is 1% resolution. Recover sub-1% precision by
        # recomputing charge_remaining / aged_capacity — both are BMS-internal
        # values, so the ratio reproduces the BMS-displayed SOC at full
        # precision (#369). Pass as float so BmsSample doesn't override it
        # against the user-configured capacity from the settings frame, which
        # would mis-scale SOC on aged 11.x packs (#365).
        if aged_capacity > 0 and charge_remaining > 0:
            soc = round(charge_remaining / aged_capacity * 100, 2)
        else:
            soc = int(buf[141 + offset])  # int → BmsSample recomputes for legacy

        return BmsSample(
            voltage=f32u(118 + offset),
            current=-f32s(126 + offset),
            soc=soc,

            total_charge_throughput=f32u(154 + offset),  # lifetime ∫|I|dt, Ah
            # capacity: user-configured pack capacity from the settings frame.
            # The cell-info frame at offset 146+offset is an internal BMS-aged
            # value that diverges from the configured Ah on 11.x firmware (#365).
            capacity=int.from_bytes(buf_set[130:134], byteorder='little', signed=False) * 1e-3,
            charge=charge_remaining,
            soh=soh,
            aged_capacity=aged_capacity,

            temperatures=temperatures,
            mos_temperature=i16((112 if self.is_new_11fw_32s else 134) + offset) / 10,
            balance_current=i16(138 + offset) / 1000,

            # 146 charge_full (see above)
            num_cycles=u32(150 + offset),
            switches=dict(
                charge=bool(buf_set[118]),
                discharge=bool(buf_set[122]),
                balance=bool(buf_set[126]),
                **(dict(float_charge=bool(buf_set[283] & 2)) if has_float_charger else {}),
            ),
            #  #buf[166 + offset]),  charge FET state
            # buf[167 + offset]), discharge FET state
            uptime=float(u32(162 + offset)),  # seconds
            timestamp=t_buf,
        )

    async def fetch(self, wait=True) -> BmsSample:

        """
        Decode JK02
        references
        * https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp#L360
        * https://github.com/jblance/mpp-solar/blob/master/mppsolar/protocols/jk02.py
        """

        if wait:
            try:
                with await self._fetch_futures.acquire_timeout(0x02, timeout=self.TIMEOUT / 2):
                    await self._fetch_futures.wait_for(0x02, self.TIMEOUT)
            except asyncio.TimeoutError:
                # The 0x02 stream can stop on a live link: a JK-B2A20S20P sw 19.31 stops it
                # ~18,050 s into every connection and floods 'AT\r\n' instead (#391), as if
                # re-initialising its BLE module. Try one fresh 0x96 query, unproven to help
                # there. Its wait is short: 0x96 is answered within ~1 s, and a long one would
                # stall serial sampling of the other BMSs past expire_after. If it times out,
                # the sampler's no-data watchdog reconnects as before.
                if not self.is_connected:
                    raise
                self.logger.warning('%s no status frame for %d s, re-sending the 0x96 query',
                                    self.name, self.TIMEOUT)
                await self._q(cmd=0x96, resp=0x02, timeout=self.REARM_TIMEOUT)

        if 0x01 not in self._resp_table:
            await self._q(cmd=0x96, resp=0x01)  # query settings

        if self.is_new_11fw_32s is None:
            di = None
            try:
                di = await self.fetch_device_info()
                self.is_new_11fw_32s = int(di.sw_version.split('.')[0]) >= 11
                self.settings_protocol_confirmed = self.is_new_11fw_32s
                self.logger.info('%s SW ver %s detected frame ver: %s', self, di.sw_version,
                                 "32s (fw>=11)" if self.is_new_11fw_32s else "24s (fw<11)")
            except Exception as e:
                self.logger.info("Unrecognized SW version %s", di)

        buf, t_buf = self._resp_table[0x02]
        has_float_charger = await self.has_float_charger()
        return self._decode_sample(buf, t_buf, has_float_charger=has_float_charger)

    async def subscribe(self, callback: Callable[[BmsSample], None]):
        self._callbacks[0x02].append(lambda buf: callback(
            self._decode_sample(buf, t_buf=time.time(), has_float_charger=bool(self._has_float_charger))))

    async def fetch_voltages(self):
        """
        :return: list of cell voltages in mV
        """
        if self.num_cells is None:
            raise Exception("num_cells not set")
        buf, t_buf = self._resp_table[0x02]
        voltages = [int.from_bytes(buf[(6 + i * 2):(6 + i * 2 + 2)], byteorder='little') for i in
                    range(self.num_cells)]
        return voltages

    async def set_switch(self, switch: str, state: bool):
        # from https://github.com/syssi/esphome-jk-bms/blob/4079c22eaa40786ffa0cabd45d0d98326a1fdd29/components/jk_bms_ble/switch/__init__.py
        addresses = dict(
            charge=0x1D,
            discharge=0x1E,
            balance=0x1F
        )

        if await self.has_float_charger():
            addresses['float_charge'] = 0x30

        async with self._write_lock:
            await self._settle_after_query()
            self._switch_gen += 1
            await self._write(addresses[switch], [0x1 if state else 0x0, 0, 0, 0])
            await asyncio.sleep(.2)  # wait a bit before triggering settings fetch
        self._resp_table.pop(0x01, None)  # invalidate settings frame which stores switch states

    def supports_set_soc(self) -> bool:
        # register 0x6E exists in the JK02_32S protocol only (fw >= 11), see syssi/esphome-jk-bms
        # components/jk_bms_ble/number/__init__.py CONF_SOC_CALIBRATION (#144)
        return bool(self.is_new_11fw_32s)

    async def set_soc(self, soc: float):
        if not self.is_new_11fw_32s:
            raise NotImplementedError("JK SOC calibration needs the 32s protocol (firmware >= 11)")
        if not (0 <= soc <= 100):
            raise ValueError("soc must be within 0..100, got %r" % (soc,))
        async with self._write_lock:
            await self._settle_after_query()
            self._switch_gen += 1
            await self._write(0x6E, [int(round(soc))])  # 1-byte register, percent
            await asyncio.sleep(.2)
        self._resp_table.pop(0x01, None)  # settings frame is stale now

    def supports_settings(self) -> bool:
        # the register table in jk_settings is the JK02_32S one (firmware >= 11); only when
        # that protocol was detected or forced, never on the fallback guess (see __init__)
        return self.settings_protocol_confirmed is True

    async def refresh_settings(self) -> dict:
        """Request a fresh 0x01 settings frame and decode it."""
        self._resp_table.pop(0x01, None)
        buf = await self._q(cmd=0x96, resp=0x01)
        raw = bytes(buf)
        settings = decode_settings(raw)
        self.settings_raw = raw
        self.settings = settings
        self._settings_gen = self._switch_gen
        return settings

    def settings_from_recent_frame(self, max_age_s: float) -> Optional[dict]:
        """Decode the 0x01 frame connect()/fetch() already received if it is at most
        `max_age_s` old, sparing a 0x96 query (without keep_alive every sample connects
        and gets one). None when there is no such frame."""
        entry = self._resp_table.get(0x01)
        if entry is None or time.time() - entry[1] > max_age_s:
            return None
        raw = bytes(entry[0])
        settings = decode_settings(raw)
        self.settings_raw = raw
        self.settings = settings
        self._settings_gen = self._switch_gen
        return settings

    async def write_setting(self, name: str, value) -> WriteResult:
        """Write one setting, then read the whole settings frame back to verify it.

        No cross-setting consistency checks here (validate_change is the caller's job);
        encode_setting checks range and step and raises SettingError. BLE errors propagate.
        The write fails (ok=False) when the target does not read back as requested, or
        when any other setting changed with it (the register meant something else).
        """
        register, data = encode_setting(name, value)
        async with self._write_lock:
            return await self._write_setting_locked(name, value, register, data)

    async def _write_setting_locked(self, name, value, register, data) -> WriteResult:
        # a switch write since the last read (e.g. float_charge, which is also a bit in the
        # settings frame) would read back as "also changed": take the baseline again
        if self.settings is None or self._settings_gen != self._switch_gen:
            await self.refresh_settings()
        before_all = dict(self.settings)
        before = before_all.get(name)

        await self._settle_after_query()
        await self._write(register, data)
        await asyncio.sleep(self.READBACK_DELAY_S)  # give the BMS time to apply before reading back
        after_all = await self.refresh_settings()
        after = after_all.get(name)

        s = SETTINGS[name]
        if after is None:
            ok = False
        elif s.kind == 'switch':
            ok = bool(after) == bool(value)
        else:
            ok = abs(after - value) <= s.step / 2
        reasons = [] if ok else ['read-back %s != requested %s' % (after, value)]

        others = {n: (before_all.get(n), v) for n, v in after_all.items()
                  if n != name and before_all.get(n) != v}
        if others:
            ok = False
            reasons.append('also changed: ' + format_changes(others))
        reason = '; '.join(reasons)
        if not ok:
            self.logger.warning('%s write %s=%s not applied as requested: %s', self.name, name, value, reason)
        return WriteResult(ok=ok, name=name, before=before, requested=value, after=after, reason=reason,
                           others=others)

    def debug_data(self):
        return dict(resp=self._resp_table, char_w=self.char_handle_write, char_r=self.char_handle_notify)


class JKBt_24s(JKBt):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.is_new_11fw_32s = False


class JKBt_32s(JKBt):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.is_new_11fw_32s = True
        self.settings_protocol_confirmed = True  # the user forced the 32s type
