"""#417: aiobmsble temperatures are published per probe, not only as the mean."""
import math

from aiobmsble import TempSensor, TSKind as T

from bmslib.models.BLE_BMS_wrap import split_temperatures


def test_seplos_issue_417_sample():
    # temperatures from the reporter's log: 4 cells, ambient, MOSFET
    s = dict(temperatures=[
        TempSensor(23.1, T.CELL), TempSensor(22.8, T.CELL), TempSensor(22.9, T.CELL),
        TempSensor(22.6, T.CELL), TempSensor(26.9, T.AMBIENT), TempSensor(23.1, T.MOSFET)])
    temps, mos = split_temperatures(s)
    assert temps == [23.1, 22.8, 22.9, 22.6, 26.9]
    assert all(type(t) is float for t in temps)
    assert mos == 23.1 and type(mos) is float


def test_only_first_mosfet_is_mos_temperature():
    temps, mos = split_temperatures(dict(temperatures=[
        TempSensor(30.0, T.MOSFET), TempSensor(20.0, T.CELL), TempSensor(31.0, T.MOSFET)]))
    assert mos == 30.0
    assert temps == [20.0, 31.0]


def test_generic_probes_keep_their_order():
    temps, mos = split_temperatures(dict(temperatures=[TempSensor(21), TempSensor(22.0)]))
    assert temps == [21.0, 22.0]
    assert math.isnan(mos)


def test_no_temperature_at_all():
    temps, mos = split_temperatures(dict(voltage=13.3))
    assert temps == []
    assert math.isnan(mos)
