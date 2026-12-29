"""BLE_BMS_wrap.fetch(): the aiobmsble sample -> BmsSample mapping and the errors it lets through."""
import asyncio
import math
import typing

import bleak.exc
import pytest
from aiobmsble import (BMSConnectionError, BMSDataError, BMSMode, BMSTimeoutError, BMSUnsupportedError, TempSensor,
                       TSKind)
from aiobmsble.plugin import BMSValue

from bmslib.models.BLE_BMS_wrap import BMS, native_error

#: every sample key fetch() reads; a key upstream renames drops out of BMSValue and fails the test below
MAPPED_KEYS = ('battery_level', 'battery_health', 'voltage', 'current', 'power', 'cycle_charge', 'design_capacity',
               'cycles', 'balance_current', 'temperatures', 'charge_mosfet', 'discharge_mosfet',
               'problem', 'problem_code', 'runtime', 'battery_charging', 'battery_mode', 'total_charge',
               'cell_voltages', 'cell_count')


class _Driver:
    def __init__(self, result):
        self.result = result

    async def update(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    device_info = update


def _wrap(result):
    bms = BMS("AA:BB:CC:DD:EE:FF", type="fake_bms", name="fake")
    bms.ble_bms = _Driver(result)
    return bms


def test_mapped_keys_exist_upstream():
    common, *own = typing.get_args(BMSValue.__value__)
    assert set(MAPPED_KEYS) <= set(typing.get_args(common.__value__)) | set(own)


def test_sample_mapping():
    bms = _wrap(dict(
        battery_level=80.5, battery_health=97, voltage=26.4, current=5.0, power=132.0, cycle_charge=200.0,
        design_capacity=280, cycle_energy=1234.0, cycles=17, balance_current=0.3,
        temperatures=[TempSensor(21.0, TSKind.CELL), TempSensor(30.0, TSKind.MOSFET)],
        charge_mosfet=True, discharge_mosfet=False, problem=True, problem_code=4, runtime=3600,
        battery_charging=True, battery_mode=BMSMode.BULK, total_charge=5000,
        cell_voltages=[3.3, 3.301], cell_count=2))
    s = asyncio.run(bms.fetch())
    assert (s.soc, s.soh, s.voltage, s.charge, s.capacity) == (80.5, 97, 26.4, 200.0, 280)
    assert (s.current, s.power) == (-5.0, -132.0)  # batmon: discharge positive
    assert math.isnan(s.total_charge_throughput)  # cycle_energy is remaining Wh, not a throughput
    assert (s.num_cycles, s.balance_current) == (17, 0.3)
    assert (s.temperatures, s.mos_temperature) == ([21.0], 30.0)
    assert s.switches == dict(charge=True, discharge=False)
    assert (s.problem, s.problem_code, s.runtime) == (True, 4, 3600)
    assert (s.battery_charging, s.battery_mode, s.total_charge_net) == (True, 'BULK', 5000)
    assert asyncio.run(bms.fetch_voltages()) == [3300, 3301]


def test_meter_without_soc_or_switches():
    s = asyncio.run(_wrap(dict(voltage=12.5)).fetch())
    assert s.voltage == 12.5 and math.isnan(s.soc) and math.isnan(s.current) and s.switches is None


def _caused(exc, cause):
    try:
        raise exc from cause
    except Exception as e:
        return e


@pytest.mark.parametrize('method', ['fetch', 'fetch_device_info'])
def test_bleak_error_comes_back_out(method):
    """sampling and bt.py sort errors by BleakError type and text; aiobmsble hides both in __cause__."""
    cause = bleak.exc.BleakCharacteristicNotFoundError('fff1')
    with pytest.raises(bleak.exc.BleakCharacteristicNotFoundError):
        asyncio.run(getattr(_wrap(_caused(BMSUnsupportedError('x'), cause)), method)())
    cause = bleak.exc.BleakError('[org.bluez.Error.NotPermitted] Notify acquired')
    with pytest.raises(bleak.exc.BleakError, match='Notify acquired'):
        asyncio.run(getattr(_wrap(_caused(BMSConnectionError('x'), cause)), method)())


def test_parse_error_names_its_cause():
    e = native_error(_caused(BMSDataError(), IndexError('index out of range')))
    assert isinstance(e, ValueError) and 'index out of range' in str(e)


def test_a_bare_unsupported_error_is_a_connection_error():
    """aiobmsble 1.0 jikong raises BMSUnsupportedError (a LookupError) without a cause when
    the characteristics are missing; 0.33 raised ConnectionError, which logs one line."""
    e = native_error(BMSUnsupportedError('Failed to detect characteristics'))
    assert isinstance(e, ConnectionError) and 'characteristics' in str(e)


def test_timeout_stays_a_timeout():
    e = BMSTimeoutError()
    assert native_error(e) is e and isinstance(e, TimeoutError)
    with pytest.raises(TimeoutError):
        asyncio.run(_wrap(e).fetch())


def test_pack_only_sample_publishes_every_packs_cells_and_probes():
    """seplos on aiobmsble 1.0: cells and probes exist per pack only (the shape after update())."""
    from aiobmsble.basebms import BaseBMS
    pack = lambda v, t: dict(voltage=4 * v, current=1.0, cell_count=4, cell_voltages=[v] * 4,  # noqa: E731
                             temperatures=[TempSensor(t, TSKind.CELL), TempSensor(t + 5, TSKind.MOSFET)])
    sample = dict(battery_level=50.0, packs=[pack(3.3, 20.0), pack(3.31, 21.0)])
    BaseBMS._add_missing_values(sample)
    assert 'cell_voltages' not in sample and 'temperatures' not in sample  # what upstream hands over
    bms = _wrap(sample)
    s = asyncio.run(bms.fetch())
    assert asyncio.run(bms.fetch_voltages()) == [3300] * 4 + [3310] * 4
    assert (s.temperatures, s.mos_temperature) == ([20.0, 21.0, 26.0], 25.0)
    assert s.voltage == pytest.approx(13.22) and s.current == -2.0


def test_no_cells_reported_is_an_empty_list():
    bms = _wrap(dict(voltage=12.5))
    asyncio.run(bms.fetch())
    assert asyncio.run(bms.fetch_voltages()) == []


def test_error_does_not_chain_to_itself():
    cause = bleak.exc.BleakError('x')
    with pytest.raises(bleak.exc.BleakError) as ei:
        asyncio.run(_wrap(_caused(BMSConnectionError('x'), cause)).fetch())
    assert ei.value.__cause__ is None and ei.value.__context__ is None


def test_cw20_counter_is_the_charge_throughput():
    """Through the real plugin and update(): upstream's derived values must not replace or drop it."""
    from types import SimpleNamespace
    from aiobmsble import BMSConfig
    from bmslib.ble.bms_ble.plugins import cw20_bms
    drv = cw20_bms.BMS(ble_device=SimpleNamespace(address="00:11:22:33:44:55", name="CW20_BLE", details={}),
                       config=BMSConfig(keep_alive=True))
    drv._notification_handler(None, bytearray.fromhex(
        "ff5501020d440df700208d00000b2f000064000000000020003b1c1d3c0000000023"))

    async def _connect():
        pass

    drv._connect = _connect
    bms = BMS("00:11:22:33:44:55", type="cw20_bms", name="cw20")
    bms.ble_bms = drv
    s = asyncio.run(bms.fetch())
    assert s.total_charge_throughput == pytest.approx(8.333) and s.voltage == pytest.approx(339.6)
