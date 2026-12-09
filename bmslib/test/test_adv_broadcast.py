import hashlib
import hmac
import math
import struct
import time

from bmslib.adv_broadcast import FuguAdvSink, adv_data, encode_frame, parse_key, FRAME_LEN
from bmslib.bms import BmsSample

KEY = bytes(range(16))


def test_frame_layout_and_tag():
    f = encode_frame(KEY, 1765200000, 3.412, -12.345, 26.78, 123.4, 280., 0.012, [21.6, -5.4])
    assert len(f) == FRAME_LEN
    magic, ver, ctr, vc, i, vp, ch, cap, d, t1, t2 = struct.unpack_from('<BBIHhHHHHbb', f)
    assert (magic, ver, ctr) == (0xB7, 1, 1765200000)
    assert (vc, i, vp, ch, cap, d, t1, t2) == (3412, -1234, 2678, 1234, 2800, 12, 22, -5)
    assert f[20:] == hmac.new(KEY, b'\xff\xff' + f[:20], hashlib.sha256).digest()[:4]


def test_missing_fields_and_clamps():
    f = encode_frame(KEY, 1, math.nan, None, math.nan, -1., 1e9, None, [math.nan])
    _, _, _, vc, i, vp, ch, cap, d, t1, t2 = struct.unpack_from('<BBIHhHHHHbb', f)
    assert (vc, i, vp, d, t1, t2) == (0, -0x8000, 0xFFFF, 0xFFFF, -128, -128)
    assert (ch, cap) == (0, 0xFFFE)
    _, _, _, _, i, *_ = struct.unpack_from('<BBIHhHHHHbb', encode_frame(KEY, 1, 3.3, 1e6))
    assert i == 0x7FFF


def test_adv_data_fits_legacy_advert():
    ad = adv_data(encode_frame(KEY, 1, 3.3, 1.))
    assert len(ad) <= 31 - 3 and ad[0] == len(ad) - 1 and ad[1:4] == b'\xff\xff\xff'


def test_parse_key():
    assert parse_key(KEY.hex()) == KEY
    for bad in ('abcd', '00' * 33):
        try:
            parse_key(bad)
            assert False
        except ValueError:
            pass


class FakeAdv:
    def __init__(self):
        self.data, self.removed = [], 0

    def set_data(self, ad):
        self.data.append(ad)

    def remove(self):
        self.removed += 1

    def close(self):
        self.remove()


def _until(cond, t=2.):
    end = time.monotonic() + t
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_sink_counter_and_bms_filter():
    adv = FakeAdv()
    sink = FuguAdvSink('pack', KEY.hex(), advertiser=adv)
    s = BmsSample(26.5, 10., charge=100., capacity=280., temperatures=[20.], timestamp=1000.4)
    sink.publish_sample('other', s)
    sink.publish_voltages('other', [3300, 3310])
    assert adv.data == []
    sink.publish_sample('pack', s)
    sink.publish_voltages('pack', [3300, 3315, 3290])
    _until(lambda: len(adv.data) == 1)
    sink.publish_sample('pack', s)  # same second: skipped, the counter stays the sample time
    sink.publish_voltages('pack', [3300, 3315, 3290])
    sink.publish_sample('pack', BmsSample(26.5, 10., timestamp=1001.2))
    sink.publish_voltages('pack', [3300, 3315, 3290])
    _until(lambda: len(adv.data) == 2)
    sink.publish_voltages('pack', [3300, 3315, 3290])  # no new sample: nothing sent
    time.sleep(0.1)
    assert len(adv.data) == 2
    c = [struct.unpack_from('<I', d, 6)[0] for d in adv.data]
    assert c == [1000, 1001]
    vc, i = struct.unpack_from('<Hh', adv.data[0], 10)
    assert (vc, i) == (3315, 1000)
    sink.close()
    assert adv.removed == 1


def test_zero_cell_voltage_is_not_available():
    for v in (0., -0.4, 0.0004):
        assert struct.unpack_from('<H', encode_frame(KEY, 1, v, 1.), 6)[0] == 0


class SlowAdv(FakeAdv):
    def set_data(self, ad):
        time.sleep(1.)
        super().set_data(ad)


def test_slow_mgmt_does_not_block_sampling_and_advert_expires():
    adv = SlowAdv()
    sink = FuguAdvSink('pack', KEY.hex(), advertiser=adv, expire_s=0.4)
    t0 = time.monotonic()
    for ts in (1000., 1001., 1002.):
        sink.publish_sample('pack', BmsSample(26.5, 10., timestamp=ts))
        sink.publish_voltages('pack', [3300, 3310])
    assert time.monotonic() - t0 < 0.2
    _until(lambda: adv.data, 3.)
    _until(lambda: adv.removed == 1, 3.)  # no sample for expire_s
    assert struct.unpack_from('<I', adv.data[-1], 6)[0] == 1002  # coalesced to the newest
    sink.close()
