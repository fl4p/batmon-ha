"""Offline correctness and operation-count coverage for CPU-path optimizations."""
import itertools
import logging
import math
import random
import statistics
import struct

import pytest

from bmslib.models import jikong
from bmslib.models.jikong import JKBt
from bmslib.models.jk04 import _cell_voltages, decode_jk04_status
from bmslib.models.offgridtec import OffgridtecBt
from bmslib.test.data import jk04_fixtures, jk_fixtures
from bmslib.wire.fields import cell_stats


def _original_cell_stats(values):
    if len(values) < 2:
        return {}
    high = max(range(len(values)), key=lambda i: values[i])
    low = min(range(len(values)), key=lambda i: values[i])
    return dict(min_mv=values[low], max_mv=values[high],
                delta_mv=values[high] - values[low], min_index=low + 1,
                max_index=high + 1, avg_mv=round(sum(values) / len(values)),
                median_mv=statistics.median(values))


def test_cell_stats_differential_ties_boundaries_and_large_packs():
    rng = random.Random(20270101)
    cases = [[], [3300], [3300, 3301], [3301, 3302], [0, 5000, 0, 5000],
             [-0.0, 0.0], [3.25, 3.5, 3.125, 3.25]]
    cases += [list(x) for n in range(2, 7)
              for x in itertools.product((0, 3300, 5000), repeat=n)]
    cases += [[rng.randrange(5001) for _ in range(n)]
              for n in (4, 8, 16, 24, 32, 48, 200) for _ in range(10)]
    for values in cases:
        before = values[:]
        assert cell_stats(values) == _original_cell_stats(values)
        assert values == before  # median must not reorder the caller's list


@pytest.mark.parametrize('values', [[math.nan, 1.0], [1.0, math.nan],
                                   [math.inf, 1.0], [-math.inf, 1.0],
                                   [None, 1], ['bad', 1]])
def test_cell_stats_retains_nonfinite_and_invalid_input_errors(values):
    with pytest.raises(Exception) as original:
        _original_cell_stats(values)
    with pytest.raises(type(original.value)):
        cell_stats(values)


@pytest.mark.parametrize('frame', [jk04_fixtures.B2A16S_CELL_INFO,
                                   jk04_fixtures.B5A24S_CELL_INFO,
                                   jk04_fixtures.B2A24S_CELL_INFO])
@pytest.mark.parametrize('buffer_type', [bytes, bytearray, memoryview])
def test_jk04_bulk_decoding_matches_each_float_bit_for_bit(frame, buffer_type):
    frame = buffer_type(frame)
    decoded = decode_jk04_status(frame)
    assert isinstance(decoded['cell_voltages'], list)
    assert isinstance(decoded['cell_resistances'], list)
    for field, offset in [('cell_voltages', 6), ('cell_resistances', 102)]:
        expected = [struct.unpack_from('<f', frame, offset + 4 * i)[0]
                    for i in range(24)]
        assert decoded[field] == expected
        assert b''.join(struct.pack('<f', v) for v in decoded[field]) == bytes(frame[offset:offset + 96])


@pytest.mark.parametrize('length', [0, 5, 6, 9, 101])
def test_jk04_bulk_decode_rejects_short_cell_block(length):
    with pytest.raises(struct.error):
        _cell_voltages(bytes(length))


def test_jk04_bulk_decode_preserves_nonfinite_and_signed_zero():
    frame = bytearray(300)
    values = [-0.0, 0.0, math.inf, -math.inf, math.nan] + [3.25] * 19
    struct.pack_into('<24f', frame, 6, *values)
    decoded = _cell_voltages(frame)
    assert struct.pack('<24f', *decoded) == bytes(frame[6:102])


def _jk_logger_test_bms(level):
    bms = JKBt('00:11:22:33:44:55', name='perf-cpu')
    bms.logger = logging.Logger('perf-cpu-isolated', level=level)
    return bms


def test_jk_info_logging_skips_notification_hex_formatting(monkeypatch):
    bms = _jk_logger_test_bms(logging.INFO)
    frame = jk_fixtures.NEW11_16S['status_frame']

    def must_not_format(_):
        pytest.fail('DEBUG-disabled notification performed hex formatting')

    monkeypatch.setattr(jikong, 'to_hex_str', must_not_format)
    for offset in range(0, len(frame), 20):
        bms._notification_handler(None, frame[offset:offset + 20])
    assert bytes(bms._resp_table[2][0]) == frame
    assert not bms._buffer


def test_jk_debug_logging_still_formats_each_notification(monkeypatch):
    bms = _jk_logger_test_bms(logging.DEBUG)
    frame = jk_fixtures.NEW11_16S['status_frame']
    formatted = []
    original = jikong.to_hex_str

    def record(data):
        formatted.append(bytes(data))
        return original(data)

    monkeypatch.setattr(jikong, 'to_hex_str', record)
    chunks = [frame[i:i + 20] for i in range(0, len(frame), 20)]
    for chunk in chunks:
        bms._notification_handler(None, chunk)
    assert formatted == chunks
    assert bytes(bms._resp_table[2][0]) == frame


def _ogt_raw():
    raw = bytearray(56)
    raw[0:4] = (13200).to_bytes(4, 'little')
    raw[4:8] = (-927).to_bytes(4, 'little', signed=True)
    raw[14:16] = (90).to_bytes(2, 'little')
    raw[16:18] = (2931).to_bytes(2, 'little')
    raw[22:30] = (3300).to_bytes(2, 'little') * 4
    raw[54:56] = sum(raw[:54]).to_bytes(2, 'big')
    return bytes(raw)


def test_offgridtec_strict_hex_validation_all_byte_values_and_resync(monkeypatch):
    bms = OffgridtecBt('00:11:22:33:44:55', name='perf-cpu')
    text = _ogt_raw().hex().encode('ascii')
    seen = []

    def decode(raw):
        seen.append(raw)
        return {'raw': raw}

    monkeypatch.setattr(bms, '_decode_record', decode)
    # Invalid chars (including all whitespace and non-ASCII) must not enter the
    # binary decoder; a following intact record must still be processed.
    for pos in (0, 1, 55, 111):
        for value in range(256):
            candidate = text[:pos] + bytes([value]) + text[pos + 1:]
            expected_hex = bms._is_ascii_hex(candidate)
            seen.clear()
            bms._buffer = bytearray(b'\xb6' + candidate + b'\xb6' + text)
            bms._process_buffer()
            assert len(seen) == (2 if expected_hex else 1), (pos, value)
            assert seen[-1] == _ogt_raw()
            assert not bms._buffer


@pytest.mark.parametrize('case', ['lower', 'upper'])
def test_offgridtec_hex_case_fragmentation_and_checksum_rejection(case):
    bms = OffgridtecBt('00:11:22:33:44:55', name='perf-cpu')
    raw = _ogt_raw()
    text = getattr(raw.hex(), case)().encode('ascii')
    wire = b'\xb6' + text + b'\x03' * 8
    for offset in range(0, len(wire), 20):
        bms._buffer.extend(wire[offset:offset + 20])
        bms._process_buffer()
    assert bms._last_record['cells'] == [3300] * 4
    assert not bms._buffer
    previous = bms._last_record
    bad = bytearray(raw)
    bad[0] ^= 1
    bms._buffer.extend(b'\xb6' + bad.hex().encode('ascii'))
    bms._process_buffer()
    assert bms._last_record is previous
    assert not bms._buffer
