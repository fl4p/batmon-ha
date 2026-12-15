"""

HA mdi: icons https://pictogrammers.com/library/mdi/


"""
import asyncio
import json
import math
import queue
import time
import traceback
from typing import Optional

import paho.mqtt.client as paho

from bmslib.bms import BmsSample, DeviceInfo, MIN_VALUE_EXPIRY
from bmslib.ble.bt import BtBms
from bmslib.models.jk_settings import LABELS, SETTINGS, format_value
from bmslib.util import get_logger
from bmslib.wire.fields import (round_to_n, capitalize_words, is_none_or_nan,
                                balancing_cells_str, sample_desc, meter_desc, cell_stats)  # noqa: F401

logger = get_logger()

# mqtt_json_topics (off by default, #204): besides the per-metric topics, which HA
# discovery reads, publish each group as one JSON object under <device>/json/ for
# consumers that want a whole sample in one message. Under json/ and not at the
# group's own path: a <device>/cell_voltages/# subscriber also matches
# <device>/cell_voltages and would get JSON where it expects numbers.
json_topics = False
_json_warned = set()


def set_json_topics(on: bool):
    global json_topics
    json_topics = bool(on)


def publish_json(client, topic, obj):
    """Publish `obj` as strict JSON (no NaN). An unserialisable value drops the
    message with a warning, once per topic, instead of failing the sample."""
    try:
        data = json.dumps(obj, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError) as e:
        if topic not in _json_warned:
            _json_warned.add(topic)
            logger.warning('mqtt_json_topics: %s not published: %s', topic, e)
        return False
    return mqtt_single_out(client, topic, data)


def _json_num(x):
    """A finite number, else None (JSON null). round_to_n returns the rounded
    value as a string ('53.21'), which goes back to the number it spells."""
    if isinstance(x, str):
        try:
            v = json.loads(x)
        except ValueError:
            return x
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else x
    return None if is_none_or_nan(x) else x


def remove_none_values(fields: dict):
    for k in list(fields.keys()):
        v = fields[k]
        if v is None:
            del fields[k]
        elif isinstance(v, float):
            if math.isnan(v) or not math.isfinite(v):
                del fields[k]
        elif isinstance(v, str):
            if not v:
                del fields[k]


def remove_equal_values(fields: dict, other: dict):
    if not other:
        return
    for k in list(fields.keys()):
        if k in other and fields[k] == other[k]:
            del fields[k]


_last_values = {}
_last_publish_time = 0.


def mqtt_single_out(client: paho.Client, topic, data, retain=False):
    # logger.debug(f'Send data: {data} on topic: {topic}, retain flag: {retain}')
    # print('mqtt: ' + topic, data)
    # return

    if client is None:
        # print('mqtt: ' + topic, data)
        return

    lv = _last_values.get(topic, None)
    if lv and lv[1] == data and (time.monotonic() - lv[0]) < (MIN_VALUE_EXPIRY / 2):
        logger.debug('topic %s data not changed', topic)
        return False

    mqi: paho.MQTTMessageInfo = client.publish(topic, data, retain=retain)
    if mqi.rc != paho.MQTT_ERR_SUCCESS:
        logger.warning('mqtt publish %s failed: %s %s', topic, mqi.rc, mqi)
        return False

    _last_values[topic] = time.monotonic(), data
    global _last_publish_time
    # Wall time, not elapsed: main.py's publish watchdog compares it with time.time().
    _last_publish_time = time.time()


def forget_published(device_topic: str):
    """Make the next mqtt_single_out() of this device's topics publish even an
    unchanged value. After HA discovery the states must go out again: entities HA
    just created have none, and the dedupe above would hold an unchanged value
    back for up to MIN_VALUE_EXPIRY / 2."""
    prefix = device_topic + '/'
    for topic in [t for t in _last_values if t.startswith(prefix)]:
        del _last_values[topic]


def mqtt_last_publish_time():
    global _last_publish_time
    return _last_publish_time


def publish_device_info_values(client, device_topic, device_info):
    """Device info values (settings read on connect) go out with every sample like any state: sent once, they reach
    the broker before HA has the entity and expire after long_expiry."""
    for key, value in (device_info.values.items() if device_info else ()):
        if not is_none_or_nan(value):
            mqtt_single_out(client, f"{device_topic}/{key}", value)


def publish_sample(client, device_topic, sample: BmsSample):
    # j: the <device>/json/sample object. Its keys are the per-metric topic
    # names; switches and alarms are nested objects; ON/OFF is true/false.
    j = {}
    for k, v in sample_desc.items():
        topic = f"{device_topic}/{k}"
        s = round_to_n(getattr(sample, v['field']), v.get('significant_digits', 5))
        if not is_none_or_nan(s):
            mqtt_single_out(client, topic, s)
            j[k] = _json_num(s)

    if sample.switches:
        j['switch'] = {}
        for switch_name, switch_state in sample.switches.items():
            assert isinstance(switch_state, bool)
            topic = f"{device_topic}/switch/{switch_name}"
            mqtt_single_out(client, topic, 'ON' if switch_state else 'OFF')
            j['switch'][switch_name] = switch_state

    if sample.alarms:
        j['alarm'] = {}
        for alarm_name, alarm_state in sample.alarms.items():
            assert isinstance(alarm_state, bool)
            topic = f"{device_topic}/alarm/{alarm_name}"
            mqtt_single_out(client, topic, 'ON' if alarm_state else 'OFF')
            j['alarm'][alarm_name] = alarm_state

    if sample.problem is not None:
        mqtt_single_out(client, f"{device_topic}/problem",
                        'ON' if sample.problem else 'OFF')
        j['problem'] = bool(sample.problem)
    if sample.problem_code is not None:
        mqtt_single_out(client, f"{device_topic}/problem_code", sample.problem_code)
        j['problem_code'] = sample.problem_code

    if sample.balancing_cells is not None:
        mqtt_single_out(client, f"{device_topic}/balancing", 'ON' if sample.balancing_cells else 'OFF')
        mqtt_single_out(client, f"{device_topic}/balancing_cells", balancing_cells_str(sample.balancing_cells))
        j['balancing'] = bool(sample.balancing_cells)
        j['balancing_cells'] = balancing_cells_str(sample.balancing_cells)

    if sample.battery_charging is not None:
        mqtt_single_out(client, f"{device_topic}/battery_charging",
                        'ON' if sample.battery_charging else 'OFF')
        j['battery_charging'] = bool(sample.battery_charging)
    if sample.battery_mode is not None:
        mqtt_single_out(client, f"{device_topic}/battery_mode", sample.battery_mode)
        j['battery_mode'] = sample.battery_mode

    for key, value in sample.extra_values.items():
        if not is_none_or_nan(value):
            mqtt_single_out(client, f"{device_topic}/{key}", value)
            j[key] = value

    if json_topics:
        publish_json(client, f"{device_topic}/json/sample", j)


def publish_cell_voltages(client, device_topic, voltages):
    # "highest_voltage": parts[0] / 1000,
    # "highest_cell": parts[1],
    # "lowest_voltage": parts[2] / 1000,
    # "lowest_cell": parts[3],

    if not voltages:
        return

    for i in range(0, len(voltages)):
        topic = f"{device_topic}/cell_voltages/{i + 1}"
        mqtt_single_out(client, topic, voltages[i] / 1000)

    stats = cell_stats(voltages)
    st = {}
    if stats:
        st = dict(min=stats['min_mv'] / 1000, min_index=stats['min_index'], max=stats['max_mv'] / 1000,
                  max_index=stats['max_index'], delta=stats['delta_mv'] / 1000, average=stats['avg_mv'] / 1000,
                  median=stats['median_mv'] / 1000)
        for k, v in st.items():
            mqtt_single_out(client, f"{device_topic}/cell_voltages/{k}", v)

    if json_topics:
        # cells: [V] in cell order (cell 1 first), then the stats as on the per-metric topics
        publish_json(client, f"{device_topic}/json/cell_voltages",
                  dict(cells=[_json_num(v / 1000) for v in voltages],
                       **{k: _json_num(v) for k, v in st.items()}))


def publish_temperatures(client, device_topic, temperatures):
    if not temperatures:
        return
    for i in range(0, len(temperatures)):
        topic = f"{device_topic}/temperatures/{i + 1}"
        if not is_none_or_nan(temperatures[i]):
            mqtt_single_out(client, topic, round_to_n(temperatures[i], 4))

    if json_topics:
        # [°C] in sensor order; a missing reading is null so the positions keep their sensors
        publish_json(client, f"{device_topic}/json/temperatures",
                  [None if is_none_or_nan(t) else _json_num(round_to_n(t, 4)) for t in temperatures])


# An accepted impedance window is published once, not refreshed every cycle, so
# the entity needs an expiry of its own: a day without a new accepted window and
# HA shows it unavailable instead of an old number that looks current.
CELL_RESISTANCE_EXPIRE_S = 24 * 3600


def publish_cell_resistance(client, device_topic, value_mohm: Optional[float], attributes: Optional[dict] = None):
    """value_mohm: the resistance normalised to 25 degC, None when there is none
    (the attributes then say why); attributes: CellResistanceEstimator.attributes()."""
    if attributes is not None:
        mqtt_single_out(client, f"{device_topic}/cell_resistance/attributes", json.dumps(attributes))
    if value_mohm is not None:
        mqtt_single_out(client, f"{device_topic}/cell_resistance", round_to_n(value_mohm, 3))


# Qmax/SoH (bmslib/estimators/qmax.py) is published once per accepted segment -- weeks
# apart at best -- and never refreshed. The entity expires with the estimate
# itself: a year after the newest segment, the age limit of the median. An
# estimate that may no longer go out is withdrawn before that (withdraw_qmax).
QMAX_EXPIRE_S = 365 * 86400

# offset_drift_pct is the drift of the ASSUMED offset offset_assumed_a (a tuning
# constant or the rest reading), not a bound on the error (bmslib/estimators/qmax.py).
# offset_fitted_a: the counting offset measured between full charges and removed
# from the newest segment, None before offset_fit_cycles reached the minimum.
# anchors: what the newest segment ran between ('ocv->top': a rest near empty,
# then a charge termination, doc/SoH.md); top_anchored: how many of the counted
# segments used a top anchor, whose 100 % is full as the charger defines it.
QMAX_ATTRIBUTES = ('segments', 'newest', 'limiting_cell', 'cell_spread_pct', 'min_dsoc', 'offset_assumed_a',
                   'offset_drift_pct', 'offset_fitted_a', 'offset_fit_cycles', 'capacity', 'capacity_source',
                   'plausibility_checked', 'anchors', 'top_anchored')


# A withdrawal is sent again this often for as long as nothing may be published.
# Home Assistant restores an MQTT sensor's last state at its start (until
# expire_after, a year here), so one that missed the withdrawal (it was down, or
# the broker was) shows the old estimate again; an hour later it is gone. Not
# retained: a retained value outlives the estimator in the broker (switched off,
# the BMS removed) and comes back with every restart of Home Assistant.
QMAX_CLEAR_REPEAT_S = 3600


def withdraw_qmax(client, device_topic) -> bool:
    """Clear Qmax and SoH in Home Assistant: an MQTT sensor takes the payload
    "None" as unknown (homeassistant/components/mqtt/sensor.py, PAYLOAD_NONE).
    Without it a withdrawn estimate stayed for QMAX_EXPIRE_S. False when a
    publish failed (the caller tries again)."""
    ok = [mqtt_single_out(client, f"{device_topic}/qmax_est/attributes", json.dumps({})),
          mqtt_single_out(client, f"{device_topic}/qmax_est", "None"),
          mqtt_single_out(client, f"{device_topic}/soh_est", "None")]
    return all(x is not False for x in ok)  # (False: failed; an unchanged value is not skipped within an hour)


def publish_qmax(client, device_topic, res: dict):
    """res: QmaxEstimator.result(). SoH only when a capacity is known."""
    mqtt_single_out(client, f"{device_topic}/qmax_est/attributes",
                    json.dumps({k: res.get(k) for k in QMAX_ATTRIBUTES}))
    mqtt_single_out(client, f"{device_topic}/qmax_est", round_to_n(res['qmax'], 4))
    if res.get('soh') is not None:
        mqtt_single_out(client, f"{device_topic}/soh_est", round_to_n(res['soh'], 4))


# Last SoC gauge check (sampling.BmsSampler._check_gauge): kept while no new full charge or
# rest comes, which can be weeks; then it expires rather than vouch for an old gauge.
SOC_GAUGE_EXPIRE_S = 30 * 86400


def publish_soc_gauge_error(client, device_topic, error_pp: float, attributes: dict):
    """The BMS's SoC minus the SoC a full charge or a rest near empty says [pp]."""
    mqtt_single_out(client, f"{device_topic}/soc_gauge_error/attributes", json.dumps(attributes))
    mqtt_single_out(client, f"{device_topic}/soc_gauge_error", round(error_pp, 1))


SOC_COUNT_EXPIRE_S = 600  # published every 30 s while known; unknown goes unavailable


def publish_soc_count(client, device_topic, soc: float, attributes: dict):
    """batmon's own SoC (bmslib/estimators/soc_count.py) [%]."""
    mqtt_single_out(client, f"{device_topic}/soc_batmon/attributes", json.dumps(attributes))
    mqtt_single_out(client, f"{device_topic}/soc_batmon", round(soc, 1))


# Per-cell capacity (bmslib/estimators/cell_capacity.py): published when the result changes and again
# after every discovery (5 min), so a value that stops coming (estimator off, add-on stopped) goes
# unavailable instead of staying.
CELL_CAPACITY_EXPIRE_S = 3600


def capacity_limit_text(lim: dict) -> str:
    """The capacity_limit state: CellCapacityEstimator.result()['limit'] as a sentence."""
    if lim['by'] == 'weakest_cell':
        return 'weakest cell %d' % lim['cell']
    if lim['by'] == 'imbalance':
        lo = lim.get('recoverable_min_ah')
        return 'imbalance, %s%.1f Ah recoverable' % ('≥' if lim.get('bound') else '' if lo is None else
                                                     '%.1f–' % lo, lim['recoverable_ah'])
    return 'undecided'


def publish_cell_capacity(client, device_topic, res: Optional[dict], n_cells: Optional[int]):
    """res: CellCapacityEstimator.result() (None or {'disabled': why}: every value unknown); n_cells: how
    many cell_capacity/<n> entities there are. An unknown value goes out as "None", which an MQTT sensor
    takes as unknown."""
    res = res or {}  # {'disabled': why} has none of the keys below either
    counts = {k: res.get(k) for k in ('n_top', 'n_bottom', 'n_cycle')}
    cells = res.get('cells') or []
    tops, bots = res.get('top_ah') or [], res.get('bottom_ah') or []
    for k in range(n_cells or 0):
        c = cells[k] if k < len(cells) else None
        attrs = {x: c.get(x) for x in ('sigma', 'bound', 'soh', 'soh_sigma')} if c else {}
        attrs.update(top_lead=tops[k] if k < len(tops) else None, bottom_lag=bots[k] if k < len(bots) else None)
        mqtt_single_out(client, f"{device_topic}/cell_capacity/{k + 1}/attributes", json.dumps(attrs))
        mqtt_single_out(client, f"{device_topic}/cell_capacity/{k + 1}", round(c['ah'], 1) if c else "None")
    imb = res.get('imbalance')
    mqtt_single_out(client, f"{device_topic}/cell_imbalance/attributes", json.dumps(dict(
        imb or {}, top_leads=[None if x is None else x['v'] for x in tops], **counts)))
    mqtt_single_out(client, f"{device_topic}/cell_imbalance", imb['ah'] if imb else "None")
    lim = res.get('limit')
    mqtt_single_out(client, f"{device_topic}/capacity_limit/attributes", json.dumps(dict(
        lim or {}, pack_ah=res.get('pack_ah'), **counts)))
    mqtt_single_out(client, f"{device_topic}/capacity_limit", capacity_limit_text(lim) if lim else "None")


LINK_EXPIRE_S = 120  # 4 publish periods of BmsSampler.publish_link; more if samples are further apart
LINK_DESC = {
    'link/connects': dict(name="Link connects", state_class="total_increasing", icon="connection"),
    'link/age': dict(name="Link age", device_class="duration", unit="s", state_class="measurement"),
    'link/rssi': dict(name="Link RSSI", device_class="signal_strength", unit="dBm", state_class="measurement"),
    'link/tx_power': dict(name="Link TX power", device_class="signal_strength", unit="dBm",
                          state_class="measurement", icon="antenna"),
}


def hass_device_json(device_topic, device_info: DeviceInfo = None, display_name=None) -> dict:
    """The HA `device` block shared by all entities of one BMS."""
    return {
        "identifiers": [(device_info and device_info.sn) or device_topic],
        "manufacturer": (device_info and device_info.mnf) or None,
        "name": f"{display_name or device_info.name} ({device_topic})"
        if (display_name or (device_info and device_info.name)) else device_topic,
        "model": (device_info and device_info.model) or None,
        "sw_version": (device_info and device_info.sw_version) or None,
        "hw_version": (device_info and device_info.hw_version) or None,
    }


def publish_hass_discovery(client, device_topic, expire_after_seconds: int, sample: BmsSample, num_cells,
                           temperatures,
                           device_info: DeviceInfo = None, set_soc=False, cell_resistance=False,
                           pack_temp_est=False, soh_est=False, display_name=None, temperature_names=None,
                           link: Optional[dict] = None, cell_capacity=False):
    discovery_msg = {}

    # HA discovery node_id must match [a-zA-Z0-9_-] (no slashes), so flatten
    # any '/' in the alias. State topics below keep the original slashes.
    node_id = device_topic.replace('/', '_')

    device_json = hass_device_json(device_topic, device_info, display_name)

    def _hass_discovery(k, device_class, unit, state_class=None, icon=None, name=None, long_expiry=False,
                        precision=None, expire_after=None, json_attributes_topic=None, entity_category=None):
        dm = {
            "unique_id": f"{device_topic}__{k.replace('/', '_')}",
            "name": name or capitalize_words(k.replace('/', ' ')),
            "device_class": device_class or None,
            "state_class": state_class or None,
            "unit_of_measurement": unit,
            "native_unit_of_measurement": unit,
            "suggested_unit_of_measurement": unit,
            "suggested_display_precision": precision,
            # "json_attributes_topic": f"{device_topic}/{k}",
            "state_topic": f"{device_topic}/{k}",
            "expire_after": expire_after or (max(expire_after_seconds, 3600 * 2) if long_expiry else expire_after_seconds),
            "device": device_json,
            "json_attributes_topic": json_attributes_topic,
            "entity_category": entity_category,
        }
        if icon:
            dm['icon'] = 'mdi:' + icon
        remove_none_values(dm)
        remove_none_values(dm['device'])
        discovery_msg[f"homeassistant/sensor/{node_id}/_{k.replace('/', '_')}/config"] = dm

    for k, d in sample_desc.items():
        if not is_none_or_nan(getattr(sample, d["field"])):
            _hass_discovery(k, d["device_class"],
                            state_class=d["state_class"],
                            unit=d["unit_of_measurement"],
                            icon=d.get('icon', None),
                            name=capitalize_words(d["field"]),
                            precision=d.get("precision", None)
                            )

    def _extra_discovery(key, value, desc):
        if is_none_or_nan(value):
            return
        _hass_discovery(
            key,
            desc.get("device_class"),
            desc.get("unit", ""),
            state_class=desc.get("state_class"),
            icon=desc.get("icon"),
            name=desc.get("name", capitalize_words(key.split('/')[-1].replace('_', ' '))),
            long_expiry=desc.get("long_expiry", True),
            precision=desc.get("precision"),
            entity_category=desc.get("entity_category"),
        )

    for key, value in sample.extra_values.items():
        _extra_discovery(key, value, sample.extra_desc.get(key, {}))
    if device_info:
        for key, value in device_info.values.items():
            _extra_discovery(key, value, device_info.value_desc.get(key, {}))

    for i in range(0, num_cells):
        k = 'cell_voltages/%d' % (i + 1)
        n = 'Cell Volt %0*d' % (1 + int(math.log10(num_cells)), i + 1)
        _hass_discovery(k, "voltage", state_class="measurement", name=n, unit="V", precision=3)

    if num_cells > 1:
        statistic_fields = ["min", "max", "average", "median", "delta"]
        for f in statistic_fields:
            k = 'cell_voltages/%s' % f
            _hass_discovery(k, name="Cell Volt %s" % f, device_class="voltage", state_class="measurement",
                            unit="V", precision=3)

        for f in ["min_index", "max_index"]:
            k = 'cell_voltages/%s' % f
            _hass_discovery(k, name="Cell Index %s" % f[:3], device_class=None, unit="")

    for i in range(0, len(temperatures or [])):
        k = 'temperatures/%d' % (i + 1)
        if not is_none_or_nan(temperatures[i]):
            custom_name = temperature_names[i] if i < len(temperature_names or []) else None
            _hass_discovery(k, "temperature", state_class="measurement", unit="°C", precision=1,
                            name=custom_name)

    for name, m in meter_desc.items():
        _hass_discovery('meter/%s' % name, **m, long_expiry=True, precision=2)

    if cell_resistance:
        # experimental, see bmslib/estimators/impedance.py: median per-cell resistance,
        # normalised to 25 degC [mOhm]; the attributes say how
        _hass_discovery('cell_resistance', None, "mΩ", state_class="measurement", icon="resistor",
                        name="Cell Resistance", precision=2, expire_after=CELL_RESISTANCE_EXPIRE_S,
                        json_attributes_topic=f"{device_topic}/cell_resistance/attributes")

    if soh_est:
        # experimental, see bmslib/estimators/qmax.py: capacity of the limiting cell [Ah], and
        # that against the design capacity (only published when one is known)
        _hass_discovery('qmax_est', None, "Ah", state_class="measurement", icon="battery-heart-variant",
                        name="Qmax (est.)", precision=1, expire_after=QMAX_EXPIRE_S,
                        json_attributes_topic=f"{device_topic}/qmax_est/attributes")
        _hass_discovery('soh_est', None, "%", state_class="measurement", icon="battery-heart-variant",
                        name="SoH (est.)", precision=1, expire_after=QMAX_EXPIRE_S)
        # the BMS's SoC against each full charge / rest near empty the estimator finds (doc/SoC.md)
        _hass_discovery('soc_gauge_error', None, "%", state_class="measurement", icon="gauge",
                        name="SoC gauge error", precision=1, expire_after=SOC_GAUGE_EXPIRE_S,
                        entity_category="diagnostic",
                        json_attributes_topic=f"{device_topic}/soc_gauge_error/attributes")
        _hass_discovery('soc_batmon', "battery", "%", state_class="measurement",
                        name="SoC (batmon)", precision=1, expire_after=SOC_COUNT_EXPIRE_S,
                        json_attributes_topic=f"{device_topic}/soc_batmon/attributes")

    if cell_capacity:
        # experimental, see bmslib/estimators/cell_capacity.py: each cell's capacity [Ah], how far the
        # cell furthest behind is from full when the first is, and whether balancing would gain capacity
        cc_expire = CELL_CAPACITY_EXPIRE_S if expire_after_seconds else None  # expire_values_after: 0 turns it off
        for i in range(0, num_cells):
            k = 'cell_capacity/%d' % (i + 1)
            _hass_discovery(k, None, "Ah", state_class="measurement", icon="battery-heart-variant",
                            name='Cell Capacity %0*d' % (1 + int(math.log10(num_cells)), i + 1), precision=1,
                            expire_after=cc_expire, entity_category="diagnostic",
                            json_attributes_topic=f"{device_topic}/{k}/attributes")
        _hass_discovery('cell_imbalance', None, "Ah", state_class="measurement", icon="scale-balance",
                        name="Cell imbalance (top)", precision=1, expire_after=cc_expire,
                        json_attributes_topic=f"{device_topic}/cell_imbalance/attributes")
        _hass_discovery('capacity_limit', None, None, icon="battery-alert-variant-outline",
                        name="Capacity limited by", expire_after=cc_expire,
                        json_attributes_topic=f"{device_topic}/capacity_limit/attributes")

    # keep_alive link diagnostics (bmslib/link_stats.py), published every 30 s. The age and
    # RSSI expire while the link is down instead of showing the last link's values.
    for k, desc in LINK_DESC.items():
        if link and link.get(k) is not None:
            _hass_discovery(k, desc.get('device_class'), desc.get('unit'), state_class=desc['state_class'],
                            icon=desc.get('icon'), name=desc['name'],
                            # expire_values_after: 0 turns expiry off for these too
                            expire_after=max(LINK_EXPIRE_S, expire_after_seconds) if expire_after_seconds else None,
                            entity_category="diagnostic")

    if pack_temp_est:
        # pack_temp_estimator: RC estimate of the cell temperature from MOS + ambient
        # (bmslib/estimators/pack_temp_publisher.py publishes the state on this topic)
        _hass_discovery('pack_temp_est', "temperature", "°C", state_class="measurement",
                        name="Pack Temp (RC est.)", precision=1)

    if sample.problem is not None:
        discovery_msg[f"homeassistant/binary_sensor/{node_id}/problem/config"] = {
            "unique_id": f"{device_topic}__problem",
            "name": "problem",
            "device_class": "problem",
            "entity_category": "diagnostic",
            "state_topic": f"{device_topic}/problem",
            "expire_after": expire_after_seconds,
            "device": device_json,
        }
    if sample.problem_code is not None:
        discovery_msg[f"homeassistant/sensor/{node_id}/problem_code/config"] = {
            "unique_id": f"{device_topic}__problem_code",
            "name": "problem code",
            "entity_category": "diagnostic",
            "state_topic": f"{device_topic}/problem_code",
            "expire_after": expire_after_seconds,
            "device": device_json,
            "icon": "mdi:alert-circle-outline",
        }

    if sample.alarms:
        for alarm_name in sample.alarms:
            discovery_msg[f"homeassistant/binary_sensor/{node_id}/alarm_{alarm_name}/config"] = {
                "unique_id": f"{device_topic}__alarm_{alarm_name}",
                "name": alarm_name.upper(),
                "device_class": "problem",
                "entity_category": "diagnostic",
                "state_topic": f"{device_topic}/alarm/{alarm_name}",
                "expire_after": expire_after_seconds,
                "device": device_json,
            }

    if sample.balancing_cells is not None:
        discovery_msg[f"homeassistant/binary_sensor/{node_id}/balancing/config"] = {
            "unique_id": f"{device_topic}__balancing",
            "name": "balancing",
            "entity_category": "diagnostic",
            "state_topic": f"{device_topic}/balancing",
            "expire_after": expire_after_seconds,
            "device": device_json,
            "icon": "mdi:scale-balance",
        }
        discovery_msg[f"homeassistant/sensor/{node_id}/balancing_cells/config"] = {
            "unique_id": f"{device_topic}__balancing_cells",
            "name": "balancing cells",
            "entity_category": "diagnostic",
            "state_topic": f"{device_topic}/balancing_cells",
            "expire_after": expire_after_seconds,
            "device": device_json,
            "icon": "mdi:scale-balance",
        }

    if sample.battery_charging is not None:
        discovery_msg[f"homeassistant/binary_sensor/{node_id}/battery_charging/config"] = {
            "unique_id": f"{device_topic}__battery_charging",
            "name": "battery charging",
            "device_class": "battery_charging",
            "state_topic": f"{device_topic}/battery_charging",
            "expire_after": expire_after_seconds,
            "device": device_json,
        }
    if sample.battery_mode is not None:
        discovery_msg[f"homeassistant/sensor/{node_id}/battery_mode/config"] = {
            "unique_id": f"{device_topic}__battery_mode",
            "name": "battery mode",
            "device_class": "enum",
            "options": ["UNKNOWN", "BULK", "ABSORPTION", "FLOAT"],
            "state_topic": f"{device_topic}/battery_mode",
            "expire_after": expire_after_seconds,
            "device": device_json,
            "icon": "mdi:battery-charging-medium",
        }

    switches = (sample.switches and sample.switches.keys())
    if switches:
        for switch_name in switches:
            discovery_msg[f"homeassistant/switch/{node_id}/{switch_name}/config"] = {
                "unique_id": f"{device_topic}__switch_{switch_name}",
                "name": f"{switch_name}",
                "device_class": 'outlet',
                # "json_attributes_topic": f"{device_topic}/{switch_name}",
                "state_topic": f"{device_topic}/switch/{switch_name}",
                "expire_after": expire_after_seconds,
                "device": device_json,
                "command_topic": f"homeassistant/switch/{node_id}/{switch_name}/set",
            }

            discovery_msg[f"homeassistant/binary_sensor/{node_id}/{switch_name}/config"] = {
                "unique_id": f"{device_topic}__switch_{switch_name}",
                "name": f"{switch_name} switch",
                "device_class": 'power',
                # "json_attributes_topic": f"{device_topic}/{switch_name}",
                "expire_after": expire_after_seconds,
                "device": device_json,
                "state_topic": f"{device_topic}/switch/{switch_name}",
                "command_topic": f"homeassistant/switch/{node_id}/{switch_name}/set",
            }

    if set_soc:
        # HA `number` that writes the BMS' SOC gauge (Daly, #144). State follows the reported SOC.
        discovery_msg[f"homeassistant/number/{node_id}/set_soc/config"] = {
            "unique_id": f"{device_topic}__set_soc",
            "name": "set SOC",
            "entity_category": "config",
            "icon": "mdi:battery-sync",
            "unit_of_measurement": "%",
            "min": 0, "max": 100, "step": 1, "mode": "box",
            "state_topic": f"{device_topic}/soc/soc_percent",
            "command_topic": f"homeassistant/number/{node_id}/set_soc/set",
            "device": device_json,
        }

    for topic, data in discovery_msg.items():
        j = json.dumps(data)
        logger.debug('discovery msg %s: %s', topic, j)
        mqtt_single_out(client, topic, j)


# ------------------------------------------------------------------ JK settings (jk_settings option)

# Settings states come with the settings refresh (JkSettingsService.refresh_period,
# 5 min) and after a change, not with every sample: the read-only sensors need a
# longer expiry than the sample values.
SETTINGS_EXPIRE_MIN_S = 2 * 3600
# HA rejects sensor states longer than 255 characters
_HA_STATE_MAX_LEN = 255
# settings states are sent again this long after a settings discovery (see resend_after_discovery)
SETTINGS_RESEND_AFTER_DISCOVERY_S = 2.0


def _settings_command_topic(node_id, name):
    component = 'switch' if SETTINGS[name].kind == 'switch' else 'number'
    return f"homeassistant/{component}/{node_id}/{name}/set"


def _readable_settings(exclude=()):
    return [s for s in SETTINGS.values() if s.read is not None and s.name not in exclude]


def publish_jk_settings_discovery(client, device_topic, device_json, writable, expire_after_seconds: int,
                                  exclude=(), removals=True):
    """HA entities for the JK settings that can be read from the settings frame: writable
    ones as config `number`/`switch`, the rest as diagnostic `sensor`/`binary_sensor`;
    plus the `settings_last_change` sensor. `exclude`: names to leave out (JK-PB float
    switch, already exposed as the `float_charge` sample switch). `removals`: also send the
    empty configs that remove each setting's entity under the other component."""
    node_id = device_topic.replace('/', '_')
    device_json = dict(device_json)
    remove_none_values(device_json)
    discovery_msg = {}
    remove_msg = {}

    for s in _readable_settings(exclude):
        is_switch = s.kind == 'switch'
        dm = {
            "unique_id": f"{device_topic}__setting_{s.name}",
            "name": LABELS.get(s.name, s.name),
            "state_topic": f"{device_topic}/settings/{s.name}",
            "device": device_json,
        }
        if is_switch:
            dm.update(payload_on="ON", payload_off="OFF")
        else:
            dm["unit_of_measurement"] = s.unit
        writable_components = ('switch', 'number')
        read_only_components = ('binary_sensor', 'sensor')
        if s.name in writable:
            component = writable_components[0 if is_switch else 1]
            other = read_only_components[0 if is_switch else 1]
            dm["entity_category"] = "config"
            dm["command_topic"] = _settings_command_topic(node_id, s.name)
            if not is_switch:
                dm.update(mode="box", min=s.min, max=s.max, step=s.step)
        else:
            component = read_only_components[0 if is_switch else 1]
            other = writable_components[0 if is_switch else 1]
            dm["entity_category"] = "diagnostic"
            dm["expire_after"] = max(expire_after_seconds, SETTINGS_EXPIRE_MIN_S)
        remove_none_values(dm)
        # same unique_id under the other component when `settings_write` changed: an empty config
        # makes HA remove that (now stale) entity; sent before the new config
        remove_msg[f"homeassistant/{other}/{node_id}/setting_{s.name}/config"] = ''
        discovery_msg[f"homeassistant/{component}/{node_id}/setting_{s.name}/config"] = dm

    discovery_msg[f"homeassistant/sensor/{node_id}/settings_last_change/config"] = {
        "unique_id": f"{device_topic}__settings_last_change",
        "name": "Settings last change",
        "entity_category": "diagnostic",
        "icon": "mdi:cog-transfer",
        "state_topic": f"{device_topic}/settings/last_change",
        "device": device_json,
    }

    for topic, data in (remove_msg.items() if removals else ()):
        mqtt_single_out(client, topic, data)
    for topic, data in discovery_msg.items():
        mqtt_single_out(client, topic, json.dumps(data))


class MqttSettingsPublisher:
    """The JkSettingsService publish protocol (states, last_change) on MQTT.

    With `writable` set, it also owns the settings HA discovery: sent before the first states and
    again whenever the entity set (`exclude`, `writable`) changed, so HA never gets states for
    entities it does not know yet (they would show "unavailable" until the next refresh).
    `device_json`: callable returning the HA device block (default: from the device topic)."""

    def __init__(self, client, device_topic, exclude=(), writable=None, expire_after_seconds=0, device_json=None):
        self.client = client
        self.device_topic = device_topic
        self.exclude = frozenset(exclude)
        self.writable = None if writable is None else frozenset(writable)
        self.expire_after_seconds = expire_after_seconds
        self.device_json = device_json
        self._discovered = None  # (exclude, writable) of the last discovery
        self._force_states = False  # next states() goes past the dedup (after a discovery)
        self._resend_at = None  # monotonic deadline for the one-time re-send after a discovery

    def discovery(self):
        """Publish the settings discovery now; the next states() is forced."""
        if self.writable is None:
            return
        dj = self.device_json() if self.device_json else hass_device_json(self.device_topic)
        entity_set = (frozenset(self.exclude), self.writable)
        # removals only when the entity set is new or changed, not with every periodic discovery
        publish_jk_settings_discovery(self.client, self.device_topic, dj, self.writable,
                                      self.expire_after_seconds, exclude=self.exclude,
                                      removals=self._discovered != entity_set)
        self._discovered = entity_set
        self._force_states = True
        self._resend_at = time.monotonic() + SETTINGS_RESEND_AFTER_DISCOVERY_S

    def resend_after_discovery(self, settings: dict):
        """Called every sample: states sent right behind the configs can reach the broker before
        HA subscribed to the new entities' state topics (not retained, so lost); send them once
        more a moment after each discovery."""
        if self._resend_at is None or not settings or time.monotonic() < self._resend_at:
            return
        self._resend_at = None
        self.states(settings, force=True)

    def _ensure_discovery(self):
        if self.writable is not None and self._discovered != (frozenset(self.exclude), self.writable):
            self.discovery()

    def states(self, settings: dict, force=False):
        """Numbers plain (2.65), switches ON/OFF, not retained. Unchanged values are
        deduplicated like other states unless `force` or right after a discovery."""
        self._ensure_discovery()
        if self._force_states:
            force, self._force_states = True, False
        for name, value in (settings or {}).items():
            if name in self.exclude or value is None:
                continue
            topic = f"{self.device_topic}/settings/{name}"
            if force:
                _last_values.pop(topic, None)
            mqtt_single_out(self.client, topic, format_value(name, value))

    def last_change(self, text: str):
        # always published: the same text twice (e.g. a repeated rejection) is two events
        self._ensure_discovery()  # the last-change sensor is part of the settings discovery
        topic = f"{self.device_topic}/settings/last_change"
        text = str(text)
        if len(text) > _HA_STATE_MAX_LEN:
            text = text[:_HA_STATE_MAX_LEN - 3] + '...'
        _last_values.pop(topic, None)
        mqtt_single_out(self.client, topic, text)


_switch_callbacks = {}
_message_queue = queue.Queue()

# Topics we only READ (e.g. ambient temperatures for the pack-temp estimator).
# Unlike _switch_callbacks these are plain functions, called directly on the
# paho network thread: the callee must be thread-safe and must not block.
_state_callbacks = {}

# Command topics handled by a plain function on the paho network thread (JK
# settings: JkSettingsService.enqueue is thread-safe and does not block). Like
# _switch_callbacks they are re-subscribed by resubscribe_commands().
_command_callbacks = {}
_retained_warned = set()  # command topics we already warned about a retained message on


def register_state_topic(topic: str, callback):
    """Route messages on `topic` to `callback(payload: str)`. Takes effect for the
    broker at the next subscribe_state_topics() -- call that from on_connect, so
    the subscription survives a broker restart (clean session). Exact topics
    only: dispatch is a dict lookup on the message topic."""
    if '+' in topic or '#' in topic:
        raise ValueError('wildcards are not supported in a state topic: %r' % topic)
    _state_callbacks[topic] = callback


def subscribe_state_topics(mqtt_client: paho.Client):
    for topic in _state_callbacks:
        logger.debug("subscribe %s", topic)
        mqtt_client.subscribe(topic, qos=0)


async def mqtt_process_action_queue():
    while not _message_queue.empty():
        callback, arg = _message_queue.get(block=False)
        try:
            await callback(arg)
        except Exception as e:
            logger.error('exception in action callback: %s', e)
            logger.error('Stack: %s', traceback.format_exc())
            await asyncio.sleep(1)


def subscribe_switches(mqtt_client: paho.Client, device_topic, bms: BtBms, switches):
    async def set_switch(switch_name: str, state: bool):
        assert isinstance(state, bool)
        logger.info('Set %s %s switch %s', bms.name, switch_name, state)
        ok = await bms.set_switch(switch_name, state)
        topic = f"{device_topic}/switch/{switch_name}"
        # A driver returns False when the BMS refused the write. Don't echo the
        # requested state then; the next sample publishes the real register.
        if ok is not False:
            mqtt_single_out(mqtt_client, topic, 'ON' if state else 'OFF')

    node_id = device_topic.replace('/', '_')
    for switch_name in switches:
        state_topic = f"homeassistant/switch/{node_id}/{switch_name}/set"
        logger.debug("subscribe %s", state_topic)
        mqtt_client.subscribe(state_topic, qos=2)
        _switch_callbacks[state_topic] = \
            lambda msg, sn=switch_name: set_switch(sn, msg.lower() == "on")


def subscribe_set_soc(mqtt_client: paho.Client, device_topic, bms: BtBms, counter_write=None):
    """counter_write: BmsSampler.counter_write when the Qmax/SoH estimator runs
    (the write moves the BMS's charge counter, which it takes as evidence)."""
    async def set_soc(payload: str):
        soc = float(payload)
        logger.info('Set %s SOC gauge to %.1f%%', bms.name, soc)
        if counter_write is None:
            await bms.set_soc(soc)
        else:
            await counter_write('set SOC to %.1f%%' % soc, lambda: bms.set_soc(soc))

    node_id = device_topic.replace('/', '_')
    topic = f"homeassistant/number/{node_id}/set_soc/set"
    logger.debug("subscribe %s", topic)
    mqtt_client.subscribe(topic, qos=2)
    _switch_callbacks[topic] = set_soc


def subscribe_jk_settings(mqtt_client: paho.Client, device_topic, service, exclude=()):
    """Route the command topics of the writable settings to `service.enqueue(name, payload)`."""
    node_id = device_topic.replace('/', '_')
    for s in _readable_settings(exclude):
        if s.name not in service.writable:
            continue
        topic = _settings_command_topic(node_id, s.name)
        _command_callbacks[topic] = lambda payload, n=s.name: service.enqueue(n, payload)
        logger.debug("subscribe %s", topic)
        mqtt_client.subscribe(topic, qos=2)


def resubscribe_commands(mqtt_client: paho.Client):
    """Subscribe every registered command topic again (switches, set SOC, JK settings).
    Call from on_connect: after a broker restart (clean session) the subscriptions
    made on the first sample are gone."""
    # dict.copy() is atomic under the GIL; iterating the live dicts on the paho thread raced
    # with the first sample filling them (RuntimeError: dictionary changed size)
    for topic in list(_switch_callbacks.copy()) + list(_command_callbacks.copy()):
        logger.debug("re-subscribe %s", topic)
        mqtt_client.subscribe(topic, qos=2)


# ------------------------------------------------------------------ re-announce discovery
# Discovery configs are not retained, so after an HA or broker restart HA knows no batmon
# entity until the next periodic round (5 min). HA publishes its birth message
# ('online' on homeassistant/status) when it starts, and a broker restart drops our
# session: both request a discovery round, which every sampler picks up on its next
# sample (the round also resends the states, see forget_published).
HA_STATUS_TOPIC = 'homeassistant/status'
HA_BIRTH_DELAY = 5  # s: let HA finish subscribing to the discovery topics first
_discovery_requested_at = 0.0  # time.monotonic() at which the requested round is due, 0 = none yet


def request_discovery(delay: float = 0.):
    """Ask every sampler for a discovery round, due `delay` seconds from now. A request
    still pending is kept: moving it earlier (a reconnect right after HA's birth) would
    run the round before HA subscribed, and moving it later (births in a row) could
    postpone it for good. Either way the pending round covers the new request."""
    global _discovery_requested_at
    now = time.monotonic()
    if _discovery_requested_at > now:
        return
    _discovery_requested_at = now + delay


def discovery_due(last_seen: float) -> float:
    """The due time of a requested discovery round newer than `last_seen` that is due now, else 0."""
    t = _discovery_requested_at
    return t if last_seen < t <= time.monotonic() else 0.


def subscribe_ha_status(client):
    client.subscribe(HA_STATUS_TOPIC)


def mqtt_message_handler(client, userdata, message: paho.MQTTMessage):
    # runs on paho's network thread: an exception here would end that thread,
    # and a state topic carries whatever the user pointed it at
    try:
        payload = message.payload.decode("utf-8")
    except UnicodeDecodeError:
        logger.warning('ignoring a non-UTF-8 message on %s', message.topic)
        return
    if message.topic == HA_STATUS_TOPIC:
        if payload == 'online':
            logger.info('Home Assistant came online, re-sending discovery in %ds', HA_BIRTH_DELAY)
            request_discovery(HA_BIRTH_DELAY)
        return
    state_cb = _state_callbacks.get(message.topic)
    if state_cb is not None:
        logger.debug("received state %s: %s", message.topic, payload)
        try:
            state_cb(payload)
        except Exception as e:
            logger.warning('state callback for %s failed: %s', message.topic, e)
        return
    logger.info("received msg %s: %s", message.topic, payload)
    command_cb = _command_callbacks.get(message.topic)
    if command_cb is not None:
        if getattr(message, 'retain', False):
            # a retained command is delivered again on every (re)subscribe and would undo
            # whatever was changed since (e.g. in the JK app): settings writes must be live
            if message.topic not in _retained_warned:
                _retained_warned.add(message.topic)
                logger.warning('ignoring retained settings command on %s (payload %s); publish settings '
                               'commands without retain and clear the retained message', message.topic, payload)
            return
        try:
            command_cb(payload)
        except Exception as e:
            logger.error('command callback for %s failed: %s', message.topic, e)
        return
    callback = _switch_callbacks.get(message.topic, None)
    if callback:
        _message_queue.put((callback, payload))
    else:
        logger.warning("No callback for topic %s (payload %s)", message.topic, payload)
