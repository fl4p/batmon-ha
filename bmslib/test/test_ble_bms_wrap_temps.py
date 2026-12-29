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


def test_pace_master_publishes_the_pack_probes_not_the_summary():
    """aiobmsble 1.0 pace on a master: the 6 probes are in packs[0], the top level has
    only CELL_MAX/CELL_MIN. 2.38 (aiobmsble 0.27) published the probes."""
    from bmslib.models.BLE_BMS_wrap import join_packs
    s = dict(temperatures=[TempSensor(25.0, T.CELL_MAX), TempSensor(24.0, T.CELL_MIN)], packs=[dict(
        temperatures=[TempSensor(24.0, T.CELL), TempSensor(24.5, T.CELL), TempSensor(25.0, T.CELL),
                      TempSensor(24.2, T.CELL), TempSensor(30.0, T.MOSFET), TempSensor(21.0, T.AMBIENT)])])
    join_packs(s)
    assert split_temperatures(s) == ([24.0, 24.5, 25.0, 24.2, 21.0], 30.0)


def test_own_top_level_probes_stay():
    """lithionics: the top level is the main battery, the packs are module details."""
    from bmslib.models.BLE_BMS_wrap import join_packs
    s = dict(temperatures=[TempSensor(20.0)], packs=[dict(temperatures=[TempSensor(19.0), TempSensor(18.0)])])
    join_packs(s)
    assert split_temperatures(s)[0] == [20.0]


def test_a_summary_without_pack_probes_stays():
    from bmslib.models.BLE_BMS_wrap import join_packs
    s = dict(temperatures=[TempSensor(25.0, T.CELL_MAX), TempSensor(24.0, T.CELL_MIN)], packs=[dict(cell_voltages=[3.3])])
    join_packs(s)
    assert split_temperatures(s)[0] == [25.0, 24.0]


def test_ant_unconnected_probes_are_nan():
    """ant24 (ANT-BLE20PHUB, 2 probe inputs, none connected) on aiobmsble 1.0.0."""
    from bmslib.models.BLE_BMS_wrap import NO_PROBE_TEMP
    s = dict(temperatures=[TempSensor(-40.0), TempSensor(-40.0), TempSensor(14.0, T.MOSFET),
                           TempSensor(16.0, T.BALANCER)])
    temps, mos = split_temperatures(s, NO_PROBE_TEMP['ant_bms'])
    assert math.isnan(temps[0]) and math.isnan(temps[1]) and temps[2:] == [16.0]
    assert mos == 14.0


def test_minus_40_stays_without_a_no_probe_value():
    # other types, and a MOSFET or balancer probe that really reads -40
    assert split_temperatures(dict(temperatures=[TempSensor(-40.0)]))[0] == [-40.0]
    temps, mos = split_temperatures(dict(temperatures=[TempSensor(-40.0, T.MOSFET), TempSensor(-40.0, T.BALANCER)]), -40.0)
    assert (temps, mos) == ([-40.0], -40.0)


def test_ant_type_is_the_one_the_wrapper_is_built_with():
    from bmslib.models import get_bms_model_class
    from bmslib.models.BLE_BMS_wrap import NO_PROBE_TEMP
    for name in NO_PROBE_TEMP:
        assert get_bms_model_class(name[:-4] + '_ble').keywords['type'] == name
