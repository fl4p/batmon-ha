"""
Broadcast a compact, authenticated BMS frame in a BLE advertisement (fugu_adv sink).

A charger in radio range reads the frame without a connection, as a fallback for when MQTT is down.
The advert is non-connectable, legacy PDU, manufacturer data with company id 0xFFFF. Frame (24 B, LE):

  off  type  field
  0    u8    magic 0xB7
  1    u8    version 1
  2    u32   counter: sample time, unix s; strictly increasing per key
  6    u16   highest cell voltage, mV (0 = n/a)
  8    i16   battery current, 10 mA, same sign as the MQTT soc/current topic (0x8000 = n/a)
  10   u16   pack voltage, 10 mV (0xFFFF = n/a)
  12   u16   remaining charge, 0.1 Ah (0xFFFF = n/a)
  14   u16   capacity, 0.1 Ah: aged capacity, else nominal (0xFFFF = n/a)
  16   u16   cell spread max - min, mV (0xFFFF = n/a)
  18   i8    temperature 1, degC (-128 = n/a)
  19   i8    temperature 2, degC (-128 = n/a)
  20   4 B   HMAC-SHA256(key, b'\\xff\\xff' + bytes 0..19), first 4 bytes

The advert is set through the kernel's Bluetooth management API (HCI control channel), so it shares the
adapter with bluetoothd and BLE connections. Needs CAP_NET_ADMIN (the add-on has it). Each update re-arms an
advert timeout, so the advert ends on its own when batmon stops without removing it.
"""
import ctypes
import ctypes.util
import hmac
import hashlib
import math
import os
import select
import socket
import struct
import threading
import time
from typing import List, Optional

from bmslib.bms import BmsSample
from bmslib.sampling import BmsSampleSink
from bmslib.util import get_logger

logger = get_logger()

MAGIC = 0xB7
VERSION = 1
COMPANY_ID = 0xFFFF
FRAME_LEN = 24
TAG_LEN = 4


def _u16(v, scale):
    if v is None or not math.isfinite(v):
        return 0xFFFF
    return max(0, min(0xFFFE, round(v * scale)))


def _i8(v):
    if v is None or not math.isfinite(v):
        return -128
    return max(-127, min(127, round(v)))


def encode_frame(key: bytes, counter: int, vcell_max: float, current: float, voltage: float = math.nan,
                 charge: float = math.nan, capacity: float = math.nan, cell_delta: float = math.nan,
                 temperatures: Optional[List[float]] = None) -> bytes:
    """Voltages in V, current in A, charge/capacity in Ah. NaN or None marks a field as missing."""
    t = list(temperatures or [])[:2] + [None, None]
    vc = 0 if vcell_max is None or not math.isfinite(vcell_max) else max(0, min(0xFFFF, round(vcell_max * 1000)))
    i = -0x8000 if current is None or not math.isfinite(current) else max(-0x7FFF, min(0x7FFF, round(current * 100)))
    body = struct.pack('<BBIHhHHHHbb', MAGIC, VERSION, counter & 0xFFFFFFFF, vc, i,
                       _u16(voltage, 100), _u16(charge, 10), _u16(capacity, 10), _u16(cell_delta, 1000),
                       _i8(t[0]), _i8(t[1]))
    return body + frame_tag(key, body)


def frame_tag(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, struct.pack('<H', COMPANY_ID) + body, hashlib.sha256).digest()[:TAG_LEN]


def adv_data(frame: bytes) -> bytes:
    """Manufacturer-data AD structure only (no flags: the advert is not discoverable)."""
    return bytes([len(frame) + 3, 0xFF]) + struct.pack('<H', COMPANY_ID) + frame


def parse_key(s: str) -> bytes:
    k = bytes.fromhex(str(s).strip())
    if not 16 <= len(k) <= 32:
        raise ValueError('fugu_adv key must be 16..32 bytes (32..64 hex digits)')
    return k


# --- kernel mgmt API --------------------------------------------------------------------------------------------

_AF_BLUETOOTH = 31
_BTPROTO_HCI = 1
_HCI_DEV_NONE = 0xFFFF
_HCI_CHANNEL_CONTROL = 3

_OP_READ_ADV_FEATURES = 0x003D
_OP_REMOVE_ADVERTISING = 0x003F
_OP_ADD_EXT_ADV_PARAMS = 0x0054
_OP_ADD_EXT_ADV_DATA = 0x0055
_EV_CMD_COMPLETE = 0x0001
_EV_CMD_STATUS = 0x0002
_PARAM_TIMEOUT = 1 << 13
_PARAM_INTERVALS = 1 << 14


class MgmtError(OSError):
    pass


class MgmtAdvertiser:
    """One non-connectable advertising instance on controller `index` (hciN)."""

    def __init__(self, index: int, interval_ms: float = 100, timeout_s: int = 60, instance: Optional[int] = None):
        self.index = index
        self.interval = max(160, min(0xFFFFFF, round(interval_ms / 0.625)))  # non-connectable: >= 100 ms
        self.timeout_s = timeout_s
        self.instance = instance
        self._sock = None
        self._active = False

    def _open(self):
        s = socket.socket(_AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC, _BTPROTO_HCI)
        # CPython's bind() takes no HCI channel: bind with libc
        libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
        addr = struct.pack('<HHH', _AF_BLUETOOTH, _HCI_DEV_NONE, _HCI_CHANNEL_CONTROL)
        if libc.bind(s.fileno(), ctypes.c_char_p(addr), len(addr)) != 0:
            e = ctypes.get_errno()
            s.close()
            raise MgmtError(e, 'mgmt bind: ' + os.strerror(e))
        self._sock = s

    def _cmd(self, op: int, params: bytes = b'', timeout=3.0) -> bytes:
        if self._sock is None:
            self._open()
        # the channel also carries every mgmt event (Device Found while anything scans): drop what queued up
        for _ in range(256):
            if not select.select([self._sock], [], [], 0)[0]:
                break
            self._sock.recv(1024)
        self._sock.send(struct.pack('<HHH', op, self.index, len(params)) + params)
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self._sock], [], [], left)[0]:
                raise MgmtError(0, 'mgmt op 0x%04x: no reply' % op)
            pkt = self._sock.recv(1024)
            if len(pkt) < 9 or (pkt[0] == _EV_CMD_COMPLETE and len(pkt) < 10):
                continue
            ev, idx, _ = struct.unpack_from('<HHH', pkt)
            rop, status = struct.unpack_from('<HB', pkt, 6)
            if ev not in (_EV_CMD_COMPLETE, _EV_CMD_STATUS) or rop != op or idx != self.index:
                continue  # events and replies to other clients share the channel
            if status:
                raise MgmtError(status, 'mgmt op 0x%04x on hci%d: status 0x%02x' % (op, self.index, status))
            return pkt[9:]

    def _pick_instance(self) -> int:
        r = self._cmd(_OP_READ_ADV_FEATURES)
        if len(r) < 8:
            raise MgmtError(0, 'hci%d: short adv features reply' % self.index)
        max_inst, n = r[6], r[7]
        used = set(r[8:8 + n])
        # from the top: bluetoothd allocates from 1 upwards
        for i in range(max_inst, 0, -1):
            if i not in used:
                return i
        raise MgmtError(0, 'hci%d: no free advertising instance (%d in use)' % (self.index, n))

    def set_data(self, ad: bytes):
        """Start the advert with `ad`, or replace its data; either re-arms the timeout."""
        if self.instance is None:
            self.instance = self._pick_instance()
        try:
            # params on an existing instance update it and restart its timeout
            self._cmd(_OP_ADD_EXT_ADV_PARAMS, struct.pack('<BIHHIIb', self.instance, _PARAM_INTERVALS | _PARAM_TIMEOUT,
                                                          0, self.timeout_s, self.interval, self.interval, 127))
            self._active = True
            self._cmd(_OP_ADD_EXT_ADV_DATA, struct.pack('<BBB', self.instance, len(ad), 0) + ad)
        except OSError:
            self.remove()
            raise

    def remove(self):
        if self._active:
            self._active = False
            try:
                self._cmd(_OP_REMOVE_ADVERTISING, bytes([self.instance]))
            except OSError as e:
                logger.debug('fugu_adv: remove advert: %s', e)

    def close(self):
        self.remove()
        if self._sock:
            self._sock.close()
            self._sock = None


# --- sink -------------------------------------------------------------------------------------------------------

class FuguAdvSink(BmsSampleSink):
    """Advertises each sample of one BMS (with its cell voltages) as a frame, see the module doc."""
    wants_voltages_every_sample = True

    def __init__(self, bms: str, key, adapter=0, interval_ms=100, expire_s=60, advertiser=None):
        self.bms = bms
        self.key = parse_key(key)
        self.expire_s = float(expire_s)
        if advertiser is None:
            a = str(adapter)
            advertiser = MgmtAdvertiser(int(a[3:] if a.startswith('hci') else a), interval_ms, int(expire_s))
        self.adv = advertiser
        self._sample: Optional[BmsSample] = None
        self._counter = 0
        self._frame: Optional[bytes] = None  # newest frame for the worker
        self._wake = threading.Event()
        self._stop = False
        # the worker owns the mgmt socket: its replies can take seconds, the sampling loop must not wait for them
        self._thread = threading.Thread(target=self._worker, name='fugu_adv', daemon=True)
        self._thread.start()

    def publish_sample(self, bms_name: str, sample: BmsSample, tags=None):
        if bms_name == self.bms:
            self._sample = sample

    def publish_meters(self, bms_name, readings):
        pass

    def publish_voltages(self, bms_name: str, voltages: List[int]):
        s = self._sample
        if bms_name != self.bms or s is None or not voltages:
            return
        self._sample = None
        ts = int(s.timestamp or time.time())
        if ts <= self._counter:
            return  # the counter is the sample time: one frame per second at most
        self._counter = ts
        cap = s.aged_capacity if math.isfinite(s.aged_capacity) else s.capacity
        self._frame = encode_frame(self.key, self._counter, max(voltages) / 1000, s.current, s.voltage, s.charge,
                                   cap, (max(voltages) - min(voltages)) / 1000, s.temperatures)
        self._wake.set()

    def close(self, timeout=10.):
        self._stop = True
        self._wake.set()
        self._thread.join(timeout)

    def _worker(self):
        last = 0.  # monotonic time of the last frame sent, 0 = no advert
        err_t = -1e9
        while not self._stop:
            self._wake.wait(min(5., self.expire_s / 4))
            self._wake.clear()
            frame, self._frame = self._frame, None
            try:
                if frame is not None:
                    self.adv.set_data(adv_data(frame))
                    last = time.monotonic()
                elif last and time.monotonic() - last > self.expire_s:
                    # a BMS link loss stops the samples: drop the advert so no charger takes old values as current
                    last = 0.
                    self.adv.remove()
                    logger.info('fugu_adv: no sample for %.0f s, advert removed', self.expire_s)
            except Exception as e:  # keep the worker alive
                if time.monotonic() - err_t > 300:
                    err_t = time.monotonic()
                    logger.warning('fugu_adv: %s', e)
        try:
            self.adv.close()
        except Exception as e:
            logger.debug('fugu_adv: close: %s', e)
