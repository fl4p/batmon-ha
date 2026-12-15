import asyncio
import contextlib
import json
import math
import random
import re
import threading
import time
from collections import defaultdict, deque
from copy import copy
from typing import Optional, List, Dict

import bleak.exc
import paho.mqtt.client

import bmslib.ble.bt
from bmslib.algorithm import create_algorithm
from bmslib.bms import DeviceInfo, BmsSample, MIN_VALUE_EXPIRY
from bmslib.cache.mem import mem_cache_deco
from bmslib.group import BmsGroup, GroupNotReady
from bmslib import mqtt_util
from bmslib.jk_settings_service import NullSettingsPublisher
from bmslib.link_stats import LinkStats
from bmslib.mqtt_util import publish_sample, is_none_or_nan, publish_cell_voltages, publish_temperatures, publish_hass_discovery, \
    subscribe_switches, subscribe_set_soc, mqtt_single_out, publish_cell_resistance, publish_qmax, withdraw_qmax, \
    QMAX_CLEAR_REPEAT_S, MqttSettingsPublisher, hass_device_json, subscribe_jk_settings, publish_soc_gauge_error, \
    publish_soc_count, publish_cell_capacity
from bmslib.pwmath import Integrator, DiffAbsSum, LHQ
from bmslib.util import get_logger, summarize_exc

logger = get_logger(verbose=False)


class SampleExpiredError(Exception):
    pass


# bt_power_cycle_on_error (#392): all samplers share the host controller, so the
# cycle is rate-limited process-wide - three wedged BMS must not cycle the radio
# three times in a row. It also drops every *healthy* connection, which is why it
# is opt-in and only reached after repeated reconnects of one BMS have failed.
BT_POWER_CYCLE_MIN_INTERVAL = 600
BT_POWER_CYCLE_SETTLE = 3  # seconds the controller stays down / gets to come back up
_t_last_bt_power_cycle = 0.0


async def bt_power_cycle(bms_name):
    """Power the bluetooth controller(s) off and on, last-resort recovery for a
    host stack that no longer completes connects (BlueZ answering every attempt
    with 'Operation already in progress', #370).

    Returns True if the cycle was *attempted*, False if it was rate-limited or
    raised. It cannot promise the controller actually came back: bt_power() logs
    and swallows bluetoothctl failures internally, so success here is not
    observable from the return value.

    Goes through bt_power() rather than hciconfig so the ble_stack guards apply:
    with bumble the adapter is owned by bumble itself, and with esphome there is
    no local adapter to cycle. bt_power shells out to bluetoothctl, so it runs in
    a thread - other samplers share this loop.
    """
    global _t_last_bt_power_cycle
    t_now = time.time()
    dt = t_now - _t_last_bt_power_cycle
    if _t_last_bt_power_cycle and dt < BT_POWER_CYCLE_MIN_INTERVAL:
        logger.info('%s: skipping bt power cycle, last one was %.0fs ago (min %ds)',
                    bms_name, dt, BT_POWER_CYCLE_MIN_INTERVAL)
        return False

    # claim the slot before the first await, so two samplers on one loop cannot
    # interleave their way into two cycles
    _t_last_bt_power_cycle = t_now
    logger.warning('%s: still failing after repeated reconnects, power-cycling the '
                   'bluetooth controller(s). This drops all BLE connections.', bms_name)
    powered_off = False
    try:
        await asyncio.to_thread(bmslib.ble.bt.bt_power, False)
        powered_off = True
        await asyncio.sleep(BT_POWER_CYCLE_SETTLE)  # settle before powering back up
        await asyncio.to_thread(bmslib.ble.bt.bt_power, True)
        await asyncio.sleep(BT_POWER_CYCLE_SETTLE)
    except asyncio.CancelledError:
        # main.py cancels the pending fetch loops whenever one of them returns.
        # Being cancelled between off and on would leave the radio down for good,
        # so hand the power-on to a task that outlives this coroutine.
        if powered_off:
            logger.warning('bt power cycle cancelled while the controller was down, '
                           'powering back up')
            asyncio.ensure_future(asyncio.to_thread(bmslib.ble.bt.bt_power, True))
        raise
    except Exception as e:
        logger.error('bt power cycle failed: %s', str(e) or type(e).__name__)
        if powered_off:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(bmslib.ble.bt.bt_power, True)
        return False

    logger.info('bt power cycle attempted (bluetoothctl does not report success)')
    return True


class PeriodicBoolSignal:
    def __init__(self, period):
        self.period = period
        self._last_t = 0
        self.state = True

    def __bool__(self):
        return self.state

    def trigger(self):
        """Fire on the next check; the period restarts from there."""
        self.state = True
        self._last_t = 0

    def set_time(self, t):
        if self._last_t == 0:
            self._last_t = t

        dt = t - self._last_t

        if dt < self.period:
            if self.state:
                self.state = False
        else:
            self._last_t = t
            self.state = True


class BmsSampleSink:
    """ Interface of an arbitrary data sink of battery samples """

    # Whether this sink needs cell voltages on every sample, or is happy to
    # receive whatever the sampler already fetched. Existing sinks keep today's
    # behaviour; the GUI sets it False so enabling the GUI adds no BLE traffic.
    wants_voltages_every_sample = True

    def publish_sample(self, bms_name: str, sample: BmsSample, tags=None):
        raise NotImplementedError()

    def publish_voltages(self, bms_name: str, voltages: List[int]):
        raise NotImplementedError()

    def publish_meters(self, bms_name: str, readings: Dict[str, float]):
        raise NotImplementedError()

    def publish_cell_capacity(self, bms_name: str, result: Optional[dict]):
        """Per-cell capacity estimate (CellCapacityEstimator.result()), on change; MQTT goes by the sampler."""
        pass

    def publish_estimates(self, bms_name: str, estimates: dict):
        """The other estimators' current values (BmsSampler._estimates()), on change; only the GUI shows them."""
        pass


PACK_TEMP_SAVE_S = 300.0  # store_pack_temp_state between shutdowns

# SoC gauge check (BmsSampler._check_gauge): how much BMS SoC history is kept (a rest
# anchor comes out when the rest ends, a cut-off one ~2 min after the cut), how old the
# reading may be at the anchor's time, and from what error on the log warns.
GAUGE_SOC_KEEP_S = 30 * 60.0
GAUGE_SOC_MAX_AGE_S = 120.0
GAUGE_WARN_PP = 10.0
# The charge-limit check (_gauge_full): the highest cell held in CV at the top. On a pack
# whose cells are not balanced at the top it is the only full charge there is: the
# charger stops on that cell, the others never reach the Qmax anchor's every-cell
# floor, so 100 % is where the highest cell is full (as a Victron monitor syncs).
# Full: at GAUGE_FULL_CELL_MV or more, within GAUGE_FULL_BAND_MV, for GAUGE_FULL_HOLD_S
# (no gap over GAUGE_FULL_GAP_S), while charging at GAUGE_FULL_I_MAX_C x capacity or
# less (at 0.06C an LFP cell reads 3.45 V only in its last few %), 15-45 degC known (a
# cold cell reads high early). Once per charge: re-armed below GAUGE_FULL_REARM_MV.
GAUGE_FULL_CELL_MV = 3450.0
GAUGE_FULL_BAND_MV = 25.0
GAUGE_FULL_HOLD_S = 180.0
GAUGE_FULL_GAP_S = 60.0
GAUGE_FULL_I_MAX_C = 0.075
GAUGE_FULL_REARM_MV = 3400.0
GAUGE_FULL_TEMP = (15.0, 45.0)
SOC_COUNT_PUBLISH_S = 30.0
GAUGE_VOLT_PERIOD_S = 10.0  # _gauge_wants_voltages, as qmax's VOLTAGE_PERIOD_S
# The empty end (_gauge_empty): a rest with the lowest cell at GAUGE_EMPTY_CELL_MV or
# less. The OCV curve ends at ~3080 mV (its 0 %), and after a discharge a resting cell
# only recovers upwards, by tens of mV: one still below 2950 mV after
# GAUGE_EMPTY_REST_S has at most a percent or two left. 0 % from there, until a
# deeper discharge says otherwise. Rest: every sample within REST_ABS_FACTOR x qmax's
# rest current, no gap over GAUGE_FULL_GAP_S; at least GAUGE_EMPTY_TEMP_MIN (the
# curve's range starts at 10 degC; a cold cell reads low). Once per discharge:
# re-armed above GAUGE_EMPTY_REARM_MV.
GAUGE_EMPTY_CELL_MV = 2950.0
# 30 min, and the lowest cell at or under it for GAUGE_EMPTY_LOW_S in GAUGE_EMPTY_LOW_READINGS
# readings: after 0.25C a 10 min rest still left 4 %, and single garbled readings
# (1118-1500 mV) on full packs fired (bat-impedance report/empty_limit_check.md: with
# these, p95 2.1 % and at most 3.4 % left, 119 rests on 19 packs).
GAUGE_EMPTY_REST_S = 30 * 60.0
GAUGE_EMPTY_LOW_S = 60.0
GAUGE_EMPTY_LOW_READINGS = 3
GAUGE_EMPTY_TEMP_MIN = 10.0
GAUGE_EMPTY_REARM_MV = 3200.0
# ... or under load: a cell reads its resting voltage less I x R, so at rest it would
# read at most the loaded value plus I x GAUGE_EMPTY_R_MAX_OHM. Empty when that bound
# is GAUGE_EMPTY_CELL_MV or less while the lowest cell stands at GAUGE_EMPTY_LOAD_MV
# or less, discharging at up to GAUGE_EMPTY_LOAD_I_MAX_C, for GAUGE_EMPTY_LOAD_S
# (GAUGE_EMPTY_LOAD_READINGS cell readings). R = GAUGE_EMPTY_R_OHM_AH / capacity: the
# recovery after loads that ended in the bottom knee measured 1.15 Ohm*Ah median, 2.9
# p95, 4.0 max (14 packs, report/empty_limit_check.md). A fixed resistance was ~3x low
# on 100 Ah packs. 2750 mV, so that a load cut at 2.75 V still sets 0 %: 58 fires on 16
# packs, 0.44 % left median, 2.1 % p95, 7.5 % max (a cell still recovering from a heavy
# load, read at a light one); 2600 mV left at most 0.66 % but never fired before such a cut.
GAUGE_EMPTY_LOAD_MV = 2750.0
GAUGE_EMPTY_R_OHM_AH = 2.5
GAUGE_EMPTY_LOAD_I_MAX_C = 0.2
GAUGE_EMPTY_LOAD_S = 30.0
GAUGE_EMPTY_LOAD_READINGS = 3
GAUGE_SAME_CHARGE_S = 3600.0  # a Qmax full-charge anchor this close to a charge limit is the same charge

class BmsSampler:
    """
    Samples a single BMS and schedules publishing the samples to MQTT and arbitrary sinks.
    Also updates meters.
    """

    def __init__(self, bms: bmslib.ble.bt.BtBms,
                 mqtt_client: paho.mqtt.client.Client,
                 dt_max_seconds,
                 expire_after_seconds,
                 invert_current=False,
                 meter_state=None,
                 publish_period=None,
                 sinks: Optional[List[BmsSampleSink]] = None,
                 algorithms: Optional[list] = None,
                 current_calibration_factor=1.0,
                 bms_group: Optional[BmsGroup] = None,
                 bt_power_cycle_on_error=False,
                 reconnect_interval_s: Optional[float] = None,
                 impedance_estimator=False,
                 impedance_state=None,
                 ambient_cache=None,
                 pack_temp_state=None,
                 soh_estimator=False,
                 soh_state=None,
                 soc_count_state=None,
                 design_capacity=None,
                 settings_service=None,
                 cell_capacity_estimator=False,
                 cell_capacity_state=None,
                 ):

        self.bms = bms
        # JK settings read/write (jk_settings option), drained after each fetch
        self.settings_service = settings_service
        self.settings_publisher = None  # set to the MQTT settings publisher; None -> no-op
        self._settings_exclude = None  # settings without own entity, decided on the first tick
        self._settings_subscribed = False
        self.mqtt_topic_prefix = re.sub(r'[^\w_.-/]', '_', bms.name)
        self.mqtt_client = mqtt_client
        self.invert_current = invert_current
        self.expire_after_seconds = expire_after_seconds
        self.device_info: Optional[DeviceInfo] = None
        if mqtt_client is not None and settings_service is not None:
            # it sends the settings discovery itself before the first states (and when the entity
            # set changes); the periodic discovery below repeats it
            self.settings_publisher = MqttSettingsPublisher(
                mqtt_client, self.mqtt_topic_prefix, exclude=self._settings_excluded,
                writable=settings_service.writable, expire_after_seconds=expire_after_seconds,
                device_json=lambda: hass_device_json(self.mqtt_topic_prefix, self.device_info,
                                                     getattr(bms, 'display_name', None)))
        self.num_samples = 0
        self.bms_group = bms_group  # group, virtual, parent
        self.current_calibration_factor = current_calibration_factor

        self.sinks = sinks or []
        self._last_error = None
        self._last_error_type = None

        self.downsampler = Downsampler()

        self.period_pub = PeriodicBoolSignal(period=publish_period or 0)
        self.period_discov = PeriodicBoolSignal(60 * 5)
        self._discovery_seen = 0.  # last mqtt_util.request_discovery() round handled
        self.period_30s = PeriodicBoolSignal(period=30)

        self._t_wd_reset = time.monotonic()  # watchdog
        self._last_time_log = 0

        self._last_power = 0
        self._t_last_power_jump = 0

        self._num_errors = 0
        self._in_call = 0  # 1 while __call__ runs (status())
        self._num_not_found = 0  # consecutive device-not-found, drives the retry backoff
        self._num_error_disconnects = 0  # consecutive error-forced reconnects, drives the power cycle
        self._time_next_retry = 0
        self._last_diag_t = 0
        self.bt_power_cycle_on_error = bt_power_cycle_on_error

        # Periodic reconnect (reconnect_interval_minutes, off by default). With
        # keep_alive a BMS stays on whichever backend/proxy it first connected
        # through: habluetooth only scores backends inside connect(). On a
        # multi-proxy esphome setup that first pick is often not the best one, so
        # optionally drop the link now and then to let connect() choose again.
        # Jittered +/-20% and re-rolled per connect, so a fleet that connected
        # in the same startup window does not reconnect in one burst every cycle.
        self._reconnect_interval_s = reconnect_interval_s if reconnect_interval_s and reconnect_interval_s > 0 else None
        self._t_connected = 0.0
        self._reconnect_due_s = math.inf

        # link diagnostics (connects, link age, RSSI on bluek); published for keep_alive links only
        self.link = LinkStats(bms.name) if not bms.is_virtual else None
        self._link_values: Optional[dict] = None  # last published, for HA discovery

        self.algorithm = None
        if algorithms:
            assert len(algorithms) == 1, "currently only 1 algo supported"
            algorithm = algorithms[0]
            self.algorithm = create_algorithm(algorithm, bms_name=bms.name)

        dx_max = dt_max_seconds / 3600
        self.current_integrator = Integrator(name="total_charge", dx_max=dx_max)
        self.power_integrator = Integrator(name="total_energy", dx_max=dx_max)
        self.power_integrator_discharge = Integrator(name="total_energy_discharge", dx_max=dx_max)
        self.power_integrator_charge = Integrator(name="total_energy_charge", dx_max=dx_max)

        dx_max_diff = 3600 / 3600  # allow larger gabs for already integrated value
        self.cycle_integrator = DiffAbsSum(name="total_cycles", dx_max=dx_max_diff, dy_max=0.1)
        self.charge_integrator = DiffAbsSum(name="total_abs_diff_charge", dx_max=dx_max_diff, dy_max=0.5)
        # TODO normalize dy_max to capacity                                                         ^^^

        self.meters = [self.current_integrator, self.power_integrator, self.power_integrator_discharge,
                       self.power_integrator_charge, self.cycle_integrator, self.charge_integrator]

        for meter in self.meters:
            if meter_state and meter.name in meter_state:
                meter.restore(meter_state[meter.name]['reading'])

        # The per-device `capacity:` option [Ah] or None. The cell resistance
        # estimator falls back to the capacity the BMS reports (there it only
        # bounds the current); the Qmax/SoH estimator never does.
        self._design_capacity = design_capacity

        # Experimental cell-resistance estimator (impedance_estimator, off by
        # default). Only for real packs: a group's current and cell list are
        # aggregates of its members, which are estimated on their own.
        self.impedance = None
        if impedance_estimator and not bms.is_virtual:
            from bmslib.estimators.impedance import CellResistanceEstimator
            self.impedance = CellResistanceEstimator(bms.name)
            logger.info('%s: cell resistance estimator enabled (experimental)', bms.name)
            if impedance_state:
                self.impedance.restore(impedance_state)
        self._impedance_saved = None  # JSON of the last state written, to skip unchanged saves

        # Experimental Qmax/SoH estimator (soh_estimator, off by default), real
        # packs only for the same reason. design_capacity: the per-device
        # `capacity:` option [Ah]; without it nothing is published.
        self.qmax = None
        if soh_estimator and not bms.is_virtual:
            from bmslib.estimators.qmax import QmaxEstimator
            self.qmax = QmaxEstimator(bms.name, design_capacity=design_capacity)
            logger.info('%s: Qmax/SoH estimator enabled (experimental), design capacity %s', bms.name,
                        ('%.1f Ah' % self.qmax.design_capacity) if self.qmax.design_capacity else
                        'not set: nothing is published (set the device\'s capacity: to the nameplate; the '
                        'capacity the BMS reports is never used)')
            if soh_state:
                self.qmax.restore(soh_state)
        self._qmax_saved = None

        # Experimental per-cell capacity estimator (cell_capacity_estimator, off
        # by default), real packs only. Shown in the GUI only.
        self.cellcap = None
        if cell_capacity_estimator and not bms.is_virtual:
            from bmslib.estimators.cell_capacity import CellCapacityEstimator
            self.cellcap = CellCapacityEstimator(bms.name, capacity=design_capacity)
            logger.info('%s: per-cell capacity estimator enabled (experimental)', bms.name)
            if cell_capacity_state:
                self.cellcap.restore(cell_capacity_state)
        self._cellcap_saved = None
        self._cellcap_rev = None
        # SoC gauge check (_check_gauge): anchors up to this time were already compared
        # (restored ones are history); the BMS's SoC of the last minutes, (t, soc)
        self._gauge_seen_t = max((a['t'] for a in self.qmax.anchors), default=None) if self.qmax else None
        self._soc_hist = deque()
        # charge-limit check (_gauge_full): the hold in progress [start, min mV, max mV,
        # last t] and whether this charge may still give one
        self._full_hold: Optional[list] = None
        self._full_armed = True
        self._full_reported_t: Optional[float] = None  # the last charge limit reported
        self._empty_rest: Optional[list] = None  # _gauge_empty: [rest start, last t, low since, low readings]
        self._empty_load: Optional[list] = None  # ... under load: [start, last cell reading t, readings]
        self._empty_armed = True
        self._gauge_cells: Optional[tuple] = None  # the last cell reading seen: t, lowest, highest
        # batmon's own SoC (soc_count.py): set at each gauge check point, counted between
        from bmslib.estimators.soc_count import SocCounter
        self._soc_count = SocCounter(self.qmax.design_capacity) if self.qmax else None
        if self._soc_count is not None and soc_count_state:
            self._soc_count.restore(soc_count_state)
            # a restart in a deep rest or a long charge must not report the same end again
            self._full_armed = self._soc_count.armed.get('full', True)
            self._empty_armed = self._soc_count.armed.get('empty', True)
        self._soc_count_pub = None  # when it was last published
        self._soc_count_saved = None
        # store_qmax_state runs on the loop and on the background thread; a
        # periodic save that took its snapshot before a counter write must not
        # land after the write's own save (rev3 review, F1)
        self._qmax_store_lock = threading.Lock()
        self._counter_write_lock = asyncio.Lock()  # set SOC (MQTT task) and settings writes (sampler task)
        if self.qmax is not None and self.settings_service is not None:
            self.settings_service.counter_write = self.counter_write
        # A withdrawn estimate is kept cleared until a new one goes out: [why,
        # when the last clear went through or None] (_withdraw_qmax)
        self._qmax_clear: Optional[list] = None

        # pack_temp_estimator (off by default): one RC estimator per real pack,
        # all sharing the ambient cache. Runs without MQTT too (mqtt_single_out
        # ignores a None client), so the impedance windows still get the tag.
        self._pack_temp_publisher = None
        self._pack_temp = None  # this iteration's estimate, None when it had no MOS reading
        self._gauge_last = None  # the last SoC gauge check (_check_gauge), for the GUI
        self._estimates_sent = None  # what publish_estimates last sent
        if ambient_cache is not None and not bms.is_virtual:
            from functools import partial
            from bmslib.estimators.pack_temp_publisher import PackTempRCPublisher
            self._pack_temp_publisher = PackTempRCPublisher(
                device_topic=self.mqtt_topic_prefix, ambient=ambient_cache,
                publish_fn=partial(mqtt_single_out, mqtt_client))
            if pack_temp_state:
                ok = self._pack_temp_publisher.estimator.restore(pack_temp_state)
                logger.info('%s: pack temp estimate %s', bms.name, 'restored, warm-up continues' if ok else
                            'state not usable, starts fresh')
        self._pack_temp_saved = None  # time.time() of the last write

        temp_step = getattr(bms, 'TEMPERATURE_STEP', 0)
        temp_smooth = getattr(bms, 'TEMPERATURE_SMOOTH', 10)
        self._lhq_temp = defaultdict(lambda: LHQ(span=temp_smooth, inp_q=temp_step)) if temp_step else None

    def _arm_periodic_reconnect(self):
        self._t_connected = time.monotonic()  # immune to wall-clock steps, like estimate_runtime
        if self._reconnect_interval_s:
            self._reconnect_due_s = self._reconnect_interval_s * random.uniform(0.8, 1.2)

    async def _periodic_reconnect(self):
        """Drop a healthy keep_alive link once its jittered interval elapsed."""
        bms = self.bms
        if not self._reconnect_interval_s or bms.is_virtual or not bms.is_connected:
            return
        if bms.address == 'serial':
            return  # wired: nothing to re-pick
        age = time.monotonic() - self._t_connected
        if age < self._reconnect_due_s:
            return
        logger.info('%s periodic reconnect after %.0f s', bms.name, age)
        self._reconnect_due_s = math.inf  # once per connect, even if the teardown fails
        async with bmslib.ble.bt.ConnectLock:
            await bms.force_disconnect()

    def status(self) -> dict:
        """Read-only health for the GUI, so it never reaches into privates."""
        try:
            dd = self.bms.debug_data()
        except Exception:
            dd = None
        return dict(
            connected=self.bms.is_connected,
            num_samples=self.num_samples,
            # __call__ counts a cycle as failed until it succeeds: one in flight is not an error
            num_errors=max(0, self._num_errors - self._in_call),
            t_next_retry=self._time_next_retry,
            last_error=self._last_error,
            last_error_type=self._last_error_type,
            device_info=self.device_info,
            is_virtual=self.bms.is_virtual,
            debug_data=dd,
            expire_after=self.expire_after_seconds,
        )

    def store_impedance_state(self, final=False):
        """Save the cell-resistance estimator. Periodic saves (final=False) carry
        the compact state and only write when it changed; the final one at
        shutdown carries everything, including the window in progress."""
        if self.impedance is None:
            return
        state = self.impedance.get_state(full=final)
        js = json.dumps(state, sort_keys=True)
        if js == self._impedance_saved:
            return
        from bmslib.store import store_impedance_state
        store_impedance_state(self.bms.name, state)
        self._impedance_saved = js

    def store_pack_temp_state(self, final=False):
        """Save the pack temperature estimate, so a restart continues its warm-up (the cell resistance
        estimator waits PACK_TEMP_WARMUP_S for it)."""
        if self._pack_temp_publisher is None:
            return
        state = self._pack_temp_publisher.estimator.get_state()
        if state['t_pack_c'] is None:
            return
        now = time.time()
        # it changes every sample: write every PACK_TEMP_SAVE_S (restore() bridges up to an hour) and at shutdown
        if not final and self._pack_temp_saved is not None and now - self._pack_temp_saved < PACK_TEMP_SAVE_S:
            return
        from bmslib.store import store_pack_temp_state
        store_pack_temp_state(self.bms.name, state)
        self._pack_temp_saved = now

    def store_qmax_state(self, final=False):
        """Save the Qmax/SoH estimator; same scheme as store_impedance_state.
        Its compact state carries the coulomb counter, so it changes (and is
        written) every 30 s while current flows."""
        if self.qmax is None:
            return
        with self._qmax_store_lock:  # snapshot to commit, as one
            state = self.qmax.get_state(full=final)
            js = json.dumps(state, sort_keys=True)
            if js == self._qmax_saved:
                return
            from bmslib.store import store_qmax_state
            store_qmax_state(self.bms.name, state)
            self._qmax_saved = js

    def store_cellcap_state(self, final=False):
        """Save the per-cell capacity estimator, when it changed."""
        if self.cellcap is None:
            return
        state = self.cellcap.get_state(full=final)
        js = json.dumps(state, sort_keys=True)
        if js == self._cellcap_saved:
            return
        from bmslib.store import store_cellcap_state
        store_cellcap_state(self.bms.name, state)
        self._cellcap_saved = js

    async def counter_write(self, why: str, write, capacity_change: bool = False):
        """Run `write()` (a coroutine function) that moves the BMS's charge
        counter without charge flowing (set SOC, its capacity setting), so that
        the Qmax/SoH estimator never takes a reading from one side of it as
        evidence for the other (QmaxEstimator.counter_write_begin). The reset
        state is saved before the write goes out: a restart after it then
        finds nothing to continue the open segment with. Without that save
        the write is not sent (CounterWriteRefused)."""
        est = self.qmax
        if est is None:
            return await write()
        async with self._counter_write_lock:
            est.counter_write_begin(why, capacity_change=capacity_change)
            try:
                try:
                    self.store_qmax_state()
                except Exception as e:
                    from bmslib.estimators.common import CounterWriteRefused
                    logger.error('%s: %s not sent: the Qmax/SoH state could not be saved first: %s', self.bms.name,
                                 why, summarize_exc(e))
                    raise CounterWriteRefused(str(e)) from e
                return await write()
            finally:
                est.counter_write_end(time.time())

    def get_meter_state(self):
        return {meter.name: dict(reading=meter.get()) for meter in self.meters}

    async def __call__(self):
        self._in_call = 1
        try:
            return await self._call()
        finally:
            self._in_call = 0

    async def _call(self):
        self._num_errors += 1
        t_now = time.time()

        try:
            s = await self._sample_inner()
            if s:
                self._num_errors = 0
                self._last_error = None
                self._last_error_type = None
                self._num_not_found = 0
                self._num_error_disconnects = 0
            return s
        except (bmslib.ble.bt.BleakDeviceNotFoundError, bmslib.ble.bt.BleakNotFoundError) as e:
            # back off on the number of failed *connects*, not on _num_errors: the latter
            # also counts the cycles spent waiting in _sample_inner(), so the wait fed
            # itself and hit the 291 s cap after 3 failures (#391).
            self._num_not_found += 1
            self._last_error_type = type(e).__name__
            self._last_error = 'device not found'
            t_wait = 1.5 ** min(self._num_not_found + 4, 14)
            logger.error("%s device not found, retry in %d seconds (%s)", self.bms, t_wait, str(e) or type(e).__name__)
            self._time_next_retry = time.time() + t_wait
            return None

        except SampleExpiredError as e:
            if self._num_errors < 3:
                logger.warning("%s: expired: %s", self.bms.name, e)
            return None

        except GroupNotReady as e:
            self._last_error_type = 'GroupNotReady'
            self._last_error = str(e)
            log_data = (t_now - self._last_time_log) >= (60 if self.num_samples < 1000 else 300) or self.bms.verbose_log
            if log_data:
                self._last_time_log = t_now
                logger.warning("%s: Group not ready: %s", self.bms.name, e)
            return None

        except Exception as ex:
            self._last_error_type = type(ex).__name__
            self._last_error = summarize_exc(ex)
            # Collapse the multi-page asyncio.wait_for traceback that masks the
            # real cause for connect/notify timeouts (see #367, #324). Full
            # exc_info kept for unexpected types where the trace is informative.
            short_trace_types = (TimeoutError, asyncio.TimeoutError, OSError,
                                 bleak.exc.BleakError)
            if isinstance(ex, bmslib.ble.bt.BleakCharacteristicNotFoundError):
                logger.error('%s error (#%d): %s', self.bms.name, self._num_errors,
                             str(ex) or type(ex).__name__)
            elif isinstance(ex, short_trace_types):
                logger.error('%s error (#%d): %s', self.bms.name, self._num_errors,
                             summarize_exc(ex))
            else:
                logger.error('%s error (#%d): %s', self.bms.name, self._num_errors,
                             str(ex) or str(type(ex)), exc_info=True)

            dd = self.bms.debug_data()
            dd and logger.info("%s bms debug data: %s", self.bms.name, dd)
            self.device_info and logger.info('%s device info: %s', self.bms.name, self.device_info)

            if isinstance(ex, short_trace_types) and (t_now - self._last_diag_t) > 30:
                self._last_diag_t = t_now
                logger.info('%s stack: Bleak %s, %s', self.bms.name,
                            bmslib.ble.bt.bleak_version(),
                            bmslib.ble.bt.bt_stack_version())
                if self.bms.address != 'serial':
                    try:
                        await bmslib.ble.bt.bt_diagnostics(
                            self.bms.address, getattr(self.bms, '_adapter', None),
                            logger, timeout=3.0)
                    except Exception as de:
                        logger.warning('%s bt_diagnostics failed: %s', self.bms.name,
                                       str(de) or type(de).__name__)

            bms = self.bms
            t_interact = max(self._t_wd_reset, self.bms.connect_time)
            if bms.is_connected and time.monotonic() - t_interact > 2 * max(MIN_VALUE_EXPIRY, self.expire_after_seconds):
                logger.warning('%s disconnect because no data has been flowing for some time', bms.name)
                await bms.disconnect()

            if self._num_errors > 20:
                # One saturation round: drop the link if there is one, and count it
                # either way. Keying the count on is_connected made the escalation
                # below unreachable in the case it exists for - a host that answers
                # every connect with 'Operation already in progress' never gets the
                # link up, so is_connected stays False forever (#392).
                if bms.is_connected:
                    logger.warning("disconnecting %s due to too many errors %d", bms, self._num_errors)
                    await bms.disconnect()
                self._num_errors = 0
                self._num_error_disconnects += 1

            # Two saturation rounds (~42 cycles) with no sample in between, on a
            # BLE error rather than a downstream one, so it is not this battery
            # having a bad minute. Optionally cycle the controller (#392). Absent
            # devices cannot get here - BleakDeviceNotFoundError returns through
            # its own backoff above - and any good sample resets the count, so a
            # BMS that recovers never escalates.
            if (self._num_error_disconnects >= 2 and self.bt_power_cycle_on_error
                    and isinstance(ex, short_trace_types)
                    and not bms.is_virtual and bms.address != 'serial'):
                if await bt_power_cycle(bms.name):
                    self._num_error_disconnects = 0  # keep the history if it was skipped

            raise

    @mem_cache_deco(ttl=30)
    async def _fetch_temperatures_cached(self):
        try:
            return await self.bms.fetch_temperatures()
        except:
            return None

    def _filter_temperatures(self, temperatures):
        if not temperatures or self._lhq_temp is None:
            return temperatures
        return [round(self._lhq_temp[i].add(temperatures[i]), 2) for i in range(len(temperatures))]

    async def _sample_inner(self):
        bms = self.bms
        mqtt_client = self.mqtt_client

        await self._periodic_reconnect()

        was_connected = bms.is_connected

        # if not was_connected:
        #    self._num_errors = 0

        t_conn = time.time()

        err = False

        if not was_connected and t_conn < self._time_next_retry:
            logger.debug('retry in %.0f sec', self._time_next_retry - t_conn)
            await asyncio.sleep(4)
            return None

        if not was_connected and not bms.is_virtual:
            logger.debug('connecting bms %s', bms)

        connect_time_before = getattr(bms, 'connect_time', None)

        async with bms:
            if self.link is not None:
                self.link.observe(was_connected, connect_time_before, getattr(bms, 'connect_time', None),
                                  getattr(bms, 'client', None))

            # a successful connect ends the not-found streak. don't wait for a good
            # sample: _sample_inner returns None for a healthy BMS whose fetch_voltages
            # fails (err below), which would carry the old streak forever (#391).
            self._num_not_found = 0

            if not was_connected:
                logger.info('connected bms %s!', bms)
            if math.isinf(self._reconnect_due_s):
                # (re)arm on any fresh link, including one __aenter__ repaired after a
                # connect that raised half-way (was_connected was True then, #391)
                self._arm_periodic_reconnect()

            if self.device_info is None and self.num_samples == 0:
                # try to fetch device info first. if bms.fetch() fails we might have at least some details
                await self._try_fetch_device_info()

            t_fetch = time.time()

            sample = await bms.fetch()
            # the expiry check below is about the fetch, not about the settings writes after it
            t_fetched = time.time()

            if self.settings_service is not None:
                if self._settings_exclude is None:
                    self._settings_exclude = await self._jk_settings_exclude(bms)
                if self.settings_publisher is not None:
                    self.settings_publisher.exclude = self._settings_excluded
                await self.settings_service.tick(bms, self.settings_publisher or NullSettingsPublisher())
                if self.settings_publisher is not None:
                    self.settings_publisher.resend_after_discovery(getattr(bms, 'settings', None))

            t_now = time.time()
            t_hour = t_now * (1 / 3600)

            if sample.timestamp < t_fetched - max(self.expire_after_seconds, MIN_VALUE_EXPIRY):
                raise SampleExpiredError("sample %s expired" % sample.timestamp)
                # logger.warning('%s expired sample', bms.name)
                # return

            sample.num_samples = self.num_samples

            if self.current_calibration_factor and self.current_calibration_factor != 1:
                sample = sample.multiply_current(self.current_calibration_factor)

            # discharging P>0
            self.power_integrator_charge += (t_hour, abs(min(0, sample.power)) * 1e-3)  # kWh
            self.power_integrator_discharge += (t_hour, abs(max(0, sample.power)) * 1e-3)  # kWh

            if (self.sinks or self.bms_group) and not sample.temperatures:
                sample.temperatures = await self._fetch_temperatures_cached()

            sample.temperatures = self._filter_temperatures(sample.temperatures)

            if not math.isnan(sample.mos_temperature) and self._lhq_temp is not None:
                sample.mos_temperature = self._lhq_temp['mos'].add(sample.mos_temperature)

            if self._pack_temp_publisher is not None:
                try:
                    self._pack_temp = self._pack_temp_publisher.update_from_sample(sample)
                except Exception as e:
                    self._pack_temp = None
                    logger.error('%s pack temp estimator: %s', bms.name, summarize_exc(e))

            if self.bms_group:
                # update before invert current
                self.bms_group.update(bms, sample)

            # BmsSample sign (discharge > 0) after calibration, before the
            # user's display preference flips it: the impedance fit needs a
            # sign that does not depend on invert_current.
            current_native = sample.current

            if self.invert_current:
                sample = sample.invert_current()

            # Estimated seconds-to-empty, derived here for every BMS from
            # remaining charge / smoothed discharge current (batmon sign:
            # current > 0). Computed after calibration/invert so it uses the
            # canonical current sign. A BMS that reports its own runtime (e.g.
            # via aiobmsble) keeps it. VirtualGroupBms is duck-typed and not yet
            # a BtBms subclass, so it has no estimator (keeps runtime=nan, as
            # before); it'll get one for free once it inherits BtBms.
            if math.isnan(sample.runtime) and hasattr(bms, 'estimate_runtime'):
                sample.runtime = bms.estimate_runtime(sample)

            self.current_integrator += (t_hour, sample.current)  # Ah
            self.power_integrator += (t_hour, sample.power * 1e-3)  # kWh

            self.cycle_integrator += (t_hour, sample.soc * (0.01 / 2))  # SoC 100->0 is a half cycle
            self.charge_integrator += (t_hour, sample.charge)  # Ah

            if self.algorithm:
                res = self.algorithm.update(sample)
                if res or self.bms.verbose_log:
                    # sample.switches may carry keys BatterySwitches doesn't take
                    # (JK reports balance/float_charge too), so log the dict as-is
                    # instead of splatting it into BatterySwitches(charge, discharge)
                    # — the latter raised TypeError and killed the sample (#234).
                    logger.info('Algo State=%s (bms=%s) -> %s ', self.algorithm.state,
                                sample.switches, res)

                if res:
                    from bmslib.store import store_algorithm_state
                    state = self.algorithm.state
                    if state:
                        store_algorithm_state(bms.name, algorithm_name=self.algorithm.name, state=state.__dict__)

                if res and res.switches:
                    # Apply only the switches the algorithm set. Iterate
                    # BatterySwitches' own fields, NOT sample.switches — the BMS
                    # may report switches res.switches has no key for (JK:
                    # balance/float_charge → KeyError), and set_switch must target
                    # the switch that changed, not always 'charge' (#234).
                    for swk in ('charge', 'discharge'):
                        val = res.switches[swk]
                        if val is not None:
                            logger.info('%s algo set %s switch -> %s', bms.name, swk, val)
                            try:
                                await self.bms.set_switch(swk, val)
                            except Exception as e:
                                # a refused write must not cost the sample
                                logger.error('%s algo set %s switch failed: %s', bms.name, swk, summarize_exc(e))

            if self.num_samples == 0 and sample.switches and mqtt_client:
                logger.info("%s subscribing for %s switch change", bms.name, sample.switches)
                subscribe_switches(mqtt_client, device_topic=self.mqtt_topic_prefix, bms=bms,
                                   switches=sample.switches.keys())
            if self.num_samples == 0 and mqtt_client and getattr(bms, 'supports_set_soc', lambda: False)():
                subscribe_set_soc(mqtt_client, device_topic=self.mqtt_topic_prefix, bms=bms,
                                  counter_write=self.counter_write if self.qmax is not None else None)
            if (mqtt_client and self.settings_service is not None and not self._settings_subscribed
                    and self._settings_exclude is not None and getattr(bms, 'settings', None) is not None):
                subscribe_jk_settings(mqtt_client, self.mqtt_topic_prefix, self.settings_service,
                                      exclude=self._settings_excluded)
                self._settings_subscribed = True

            for sink in self.sinks:
                try:
                    sink.publish_sample(bms.name, sample)
                except Exception as e:
                    logger.error('sink %s publish_sample failed: %s',
                                 type(sink).__name__, summarize_exc(e))

            self.downsampler += sample

            log_data = (t_now - self._last_time_log) >= (60 if self.num_samples < 1000 else 300) or bms.verbose_log
            if log_data:
                self._last_time_log = t_now

            voltages = []

            async def cached_fetch_voltages(optional=False):
                """`optional`: only the impedance estimator wants them this cycle.
                Its failure is not an error of the cycle: before the estimator
                existed nothing fetched voltages then, so it must not push a
                healthy link towards the error disconnect / power cycle. A
                fetch a sink or the publish path needs still counts (it retries
                after a failed optional one)."""
                nonlocal voltages, err
                if voltages:
                    return voltages

                # TODO fetch_voltages at t_fetch interval and down-sampling?
                try:
                    voltages = await bms.fetch_voltages()

                    if self.bms_group:
                        self.bms_group.update_voltages(bms, voltages)
                except Exception as e:
                    if optional:
                        logger.warning("%s error fetching voltage for the resistance estimator: %s", bms.name,
                                       summarize_exc(e))
                    else:
                        logger.error("%s error fetching voltage", bms.name, exc_info=1)
                        err = True
                    voltages = None

                return voltages

            # only sinks that want cell voltages on every sample cause a fetch here;
            # the others get them below if something else fetched them this cycle
            voltage_sinks = [s for s in self.sinks if s.wants_voltages_every_sample]
            if voltage_sinks:
                voltages = await cached_fetch_voltages()
                for sink in voltage_sinks:
                    sink.publish_voltages(bms.name, voltages)

            if self.impedance is not None and self.impedance.enabled:
                # needs this iteration's cell voltages next to its current, so
                # fetch them even when no sink asked for them
                voltages = await cached_fetch_voltages(optional=True)
                await self._feed_impedance(sample, current_native, voltages)

            if self.qmax is not None and self.qmax.enabled:
                # cell voltages are only needed near rest, and at most every
                # 10 s; use them when they were fetched anyway
                if not voltages and (self.qmax.wants_voltages(sample.timestamp, current_native)
                                     or self._gauge_wants_voltages(sample.timestamp)):
                    voltages = await cached_fetch_voltages(optional=True)
                await self._feed_qmax(sample, current_native, voltages)
            elif self.qmax is not None:
                self._withdraw_qmax()  # disabled (also restored disabled): clear what an earlier run published

            if self.cellcap is not None and self.cellcap.enabled:
                if not voltages and self.cellcap.wants_voltages(sample.timestamp, current_native):
                    voltages = await cached_fetch_voltages(optional=True)
                self._feed_cellcap(sample, current_native, voltages)
            elif self.cellcap is not None:
                # disabled, including restored disabled: publish the reason once, so the
                # GUI says why nothing is coming rather than nothing at all. qmax has
                # _withdraw_qmax() for the same job.
                self._publish_cellcap()

            self._publish_estimates()

            PWR_CHG_REG = 120  # regularisation to suppress changes when power is low
            PWR_CHG_HOLD = 4  # time in seconds to keep high frequency sampling after a power jump. this helps capture power transients and noise wave form
            power_chg = (sample.power - self._last_power) / (abs(self._last_power) + PWR_CHG_REG)
            if not bms.is_virtual and abs(power_chg) > 0.15 and abs(sample.power) > abs(self._last_power):
                if bms.verbose_log:
                    logger.info('%s Power jump/noise %.0f %% (prev=%.0f last=%.0f, REG=%.0f)', bms.name,
                                power_chg * 100,
                                self._last_power, sample.power, PWR_CHG_REG)
                self._t_last_power_jump = t_now
            self._last_power = sample.power

            # HA restarted (birth message) or the broker connection was re-established
            due = mqtt_util.discovery_due(self._discovery_seen)
            if due:
                self._discovery_seen = due
                self.period_discov.trigger()

            if self.period_discov or self.period_pub or (t_now - self._t_last_power_jump) < PWR_CHG_HOLD:
                sample = self.downsampler.pop()

                publish_sample(mqtt_client, device_topic=self.mqtt_topic_prefix, sample=sample)
                mqtt_util.publish_device_info_values(mqtt_client, self.mqtt_topic_prefix, self.device_info)
                log_data and logger.info('%s: %s', bms.name, sample)

                voltages = await cached_fetch_voltages()
                publish_cell_voltages(mqtt_client, device_topic=self.mqtt_topic_prefix, voltages=voltages)

                # Publish temperatures every cycle so the HA entity doesn't
                # flicker to "unavailable" (#207). Temps change slowly, so
                # gating them to a 30s tick meant nothing republished them
                # between ticks while expire_after defaults to 20s. Publishing
                # every cycle lets mqtt_single_out's keep-alive republish
                # unchanged values every MIN_VALUE_EXPIRY/2 s, well within
                # expire_after. The separate BMS fetch stays rate-limited by its
                # 30s mem-cache, so this adds no extra BLE traffic.
                if not sample.temperatures:
                    sample.temperatures = await self._fetch_temperatures_cached()
                    sample.temperatures = self._filter_temperatures(sample.temperatures)
                publish_temperatures(mqtt_client, device_topic=self.mqtt_topic_prefix,
                                     temperatures=sample.temperatures)

                if log_data and (voltages or sample.temperatures) and not bms.is_virtual:
                    logger.info('%s volt=[%s] temp=%s', bms.name,
                                ','.join(map(str, voltages)) if voltages else voltages,
                                sample.temperatures)

            if voltages:
                for sink in self.sinks:
                    if sink.wants_voltages_every_sample:
                        continue
                    try:
                        sink.publish_voltages(bms.name, voltages)
                    except Exception as e:
                        logger.error('sink %s publish_voltages failed: %s',
                                     type(sink).__name__, summarize_exc(e))

            if self.period_discov or self.period_30s:
                self.publish_meters()
                await self.update_link()

            # publish home assistant discovery every 60 samples
            if self.period_discov:
                logger.debug("Sending HA discovery for %s (num_samples=%d)", bms.name, self.num_samples)
                if self.device_info is None:
                    await self._try_fetch_device_info()
                publish_hass_discovery(
                    mqtt_client, device_topic=self.mqtt_topic_prefix,
                    expire_after_seconds=self.expire_after_seconds,
                    sample=sample,
                    num_cells=len(voltages) if voltages else 0,
                    temperatures=sample.temperatures,
                    device_info=self.device_info,
                    set_soc=getattr(bms, 'supports_set_soc', lambda: False)(),
                    cell_resistance=self.impedance is not None and self.impedance.enabled,
                    pack_temp_est=self._pack_temp_publisher is not None,
                    soh_est=self.qmax is not None and self.qmax.enabled,
                    display_name=getattr(bms, 'display_name', None),
                    temperature_names=getattr(bms, 'temperature_names', None),
                    link=self._link_values,
                    cell_capacity=self.cellcap is not None and self.cellcap.enabled,
                )

                settings = getattr(bms, 'settings', None)
                settings_discovered = self.settings_publisher is not None and settings is not None
                if settings_discovered:
                    self.settings_publisher.exclude = self._settings_excluded
                    self.settings_publisher.discovery()

                # Every state must go out again after discovery, unchanged or not: entities HA
                # just created have none. With a fast publish period the next cycle does that.
                mqtt_util.forget_published(self.mqtt_topic_prefix)
                if self.period_pub.period > 2:
                    await asyncio.sleep(1)
                    publish_sample(mqtt_client, device_topic=self.mqtt_topic_prefix, sample=sample)
                    mqtt_util.publish_device_info_values(mqtt_client, self.mqtt_topic_prefix, self.device_info)
                if self.cellcap is not None and self.cellcap.enabled:
                    # published on change only: again on the next sample, for entities HA just created (not
                    # now: HA may not have subscribed yet). Off, they are left to expire.
                    self._cellcap_rev = None
                if settings_discovered:
                    # settings states are not retained and only come with a refresh (5 min):
                    # send them again so entities HA just created show a value now
                    self.settings_publisher.states(settings, force=True)

            if self.period_discov or self.period_30s:
                # after the discovery above, so an entity HA just created gets its state now
                self.publish_link()

        self.num_samples += 1
        t_disc = time.time()
        # Elapsed time, not the sample's own (wall) timestamp: the watchdog below
        # asks whether data is still arriving, which a clock correction must not
        # answer differently.
        self._t_wd_reset = time.monotonic()

        self.period_pub.set_time(t_now)
        self.period_30s.set_time(t_now)
        self.period_discov.set_time(t_now)

        dt_conn = t_fetch - t_conn
        dt_fetch = t_disc - t_fetch
        dt_max = max(dt_conn, dt_fetch)
        if bms.verbose_log or (  # or dt_max > 1
                dt_max > 0.01 and random.random() < (0.05 if sample.num_samples < 1e3 else 0.01) * (dt_conn + dt_fetch)
                and not bms.is_virtual and log_data):
            if (dt_conn > 1e-2 or dt_fetch > 1e-2):
                logger.info('%s times: connect=%.2fs fetch=%.2fs', bms, dt_conn, dt_fetch)

        # pass "light" errors to the caller to trigger a re-connect after too many
        return sample if not err else None

    async def _feed_impedance(self, sample: BmsSample, current: float, voltages):
        # sample.temperatures is only filled by drivers whose fetch() reads the
        # probes, or when a sink or a group wanted them (Daly, the wired types:
        # neither, under MQTT alone); the fetch is cached for 30 s
        temps = sample.temperatures or await self._fetch_temperatures_cached() or []
        temps = [t for t in temps if isinstance(t, (int, float)) and -40 < t < 100]
        temp = sorted(temps)[len(temps) // 2] if temps else None  # BMS probes; None if none, never a default
        pt = self._pack_temp_publisher
        since = pt.estimator.state.since_s if pt is not None and self._pack_temp is not None else None
        try:
            est = self.impedance
            r = est.add(sample.timestamp, current, voltages, soc=sample.soc, temp=temp,
                        pack_temp=self._pack_temp, capacity=self._design_capacity or sample.capacity,
                        pack_temp_age=sample.timestamp - since if since is not None else None,
                        mos_temp=sample.mos_temperature)
            attrs = est.take_attributes()
        except Exception as e:
            # an estimator bug must neither kill sampling nor keep publishing
            logger.error('%s: cell resistance estimator failed, disabled: %s', self.bms.name, summarize_exc(e),
                         exc_info=True)
            self.impedance.disable('internal error', persistent=False)
            return
        if r is not None or attrs is not None:
            publish_cell_resistance(self.mqtt_client, device_topic=self.mqtt_topic_prefix, value_mohm=r,
                                    attributes=attrs)

    def _feed_cellcap(self, sample: BmsSample, current: float, voltages):
        est = self.cellcap
        try:
            est.add(sample.timestamp, current, voltages or None, counter=sample.charge)
        except Exception as e:
            # an estimator bug must not kill sampling
            logger.error('%s: cell capacity estimator failed, disabled: %s', self.bms.name, summarize_exc(e),
                         exc_info=True)
            est.disable('internal error', persistent=False)
        self._publish_cellcap()

    def _publish_cellcap(self):
        """Publish the estimator's current result when it has changed: the per-cell
        values, or {'disabled': why} once it is off."""
        est = self.cellcap
        if est.rev != self._cellcap_rev:
            self._cellcap_rev = est.rev
            res = est.result()
            self._publish_cellcap_mqtt(res)
            for sink in self.sinks:
                try:
                    sink.publish_cell_capacity(self.bms.name, res)
                except Exception as e:
                    logger.error('sink %s publish_cell_capacity failed: %s', type(sink).__name__, summarize_exc(e))

    def _publish_cellcap_mqtt(self, res=None):
        try:
            publish_cell_capacity(self.mqtt_client, device_topic=self.mqtt_topic_prefix,
                                  res=self.cellcap.result() if res is None else res, n_cells=self.cellcap.n_cells)
        except Exception as e:
            logger.error('%s: publishing the cell capacity failed: %s', self.bms.name, summarize_exc(e))

    def _estimates(self) -> dict:
        """What the estimators would publish now, for the GUI: read off their state each sample, so a
        restored, withdrawn or disabled estimate shows the same as in Home Assistant."""
        out = {}
        q = self.qmax
        if q is not None and q.enabled:
            r = q.result()
            if r is not None:
                # an unknown scalar is an absent key, never null (doc/GUI.md)
                out['soh'] = {k: r[k] for k in ('qmax', 'soh', 'capacity', 'segments', 'newest_t', 'limiting_cell')
                              if r.get(k) is not None}
        if self._gauge_last is not None and q is not None and q.enabled:
            out['soc_gauge_error'] = self._gauge_last
        imp = self.impedance
        if imp is not None and imp.enabled:
            v = imp.value
            if v is not None:
                from bmslib.estimators.impedance import normalised_r
                out['cell_resistance'] = dict(mohm=round(v, 3),
                                              windows=sum(normalised_r(w) is not None for w in imp.windows))
        if self._pack_temp is not None and math.isfinite(self._pack_temp):
            out['pack_temp'] = dict(c=round(self._pack_temp, 1))
        return out

    def _publish_estimates(self):
        if not self.sinks:
            return
        try:
            est = self._estimates()
        except Exception as e:
            logger.error('%s: reading the estimates failed: %s', self.bms.name, summarize_exc(e), exc_info=True)
            return
        if est == self._estimates_sent:
            return
        self._estimates_sent = est
        for sink in self.sinks:
            try:
                sink.publish_estimates(self.bms.name, est)
            except Exception as e:
                logger.error('sink %s publish_estimates failed: %s', type(sink).__name__, summarize_exc(e))

    async def _qmax_temperature(self, sample: BmsSample):
        """(best cell temperature known or None, whether it is the MOSFET's):
        qmax.best_temperature."""
        from bmslib.estimators.qmax import best_temperature
        if self._pack_temp is not None and math.isfinite(self._pack_temp):
            return best_temperature(self._pack_temp, None, None)
        # sample.temperatures is only filled when a sink or a group wanted it
        temps = sample.temperatures or await self._fetch_temperatures_cached()
        return best_temperature(None, temps, sample.mos_temperature)

    async def _feed_qmax(self, sample: BmsSample, current: float, voltages):
        est = self.qmax
        if est is None:
            return
        temp, temp_mos = None, False
        try:
            temp, temp_mos = await self._qmax_temperature(sample)
            r = est.add_sample(sample, current, voltages, temp, temp_mos)
        except Exception as e:
            # an estimator bug must neither kill sampling nor keep publishing
            logger.error('%s: Qmax/SoH estimator failed, disabled: %s', self.bms.name, summarize_exc(e),
                         exc_info=True)
            est.disable('internal error', persistent=False)
            r = None
        # charge-positive, from the native current: sample.current is after invert_current
        i_chg = -float(current) if current is not None and math.isfinite(current) else None
        cells = [v for v in (voltages or ()) if v is not None and math.isfinite(v) and v > 0]
        if cells:
            self._gauge_cells = (sample.timestamp, min(cells), max(cells))
        self._check_gauge(sample)
        self._gauge_full(sample, i_chg, voltages, temp if not temp_mos else None)
        self._gauge_empty(sample, i_chg, voltages, temp if not temp_mos else None)
        self._count_soc(sample, i_chg)
        if r is not None:
            self._qmax_clear = None  # a new estimate replaces the cleared one
            publish_qmax(self.mqtt_client, device_topic=self.mqtt_topic_prefix, res=r)
        else:
            self._withdraw_qmax()

    def _gauge_wants_voltages(self, t: float) -> bool:
        """Cell voltages for the limit checks every GAUGE_VOLT_PERIOD_S near
        either end (the last reading's lowest cell at GAUGE_EMPTY_REARM_MV or
        less, or highest at GAUGE_FULL_REARM_MV or more), or when none was
        seen yet. qmax fetches them only near rest and while charging, not
        under a discharge, where the load variant needs them."""
        c = self._gauge_cells
        if c is not None and 0 <= t - c[0] < GAUGE_VOLT_PERIOD_S:
            return False
        return c is None or c[1] <= GAUGE_EMPTY_REARM_MV or c[2] >= GAUGE_FULL_REARM_MV

    def _count_soc(self, sample: BmsSample, i_chg: Optional[float]):
        """i_chg: the charge-positive current [A]."""
        sc = self._soc_count
        if sc is None:
            return
        t = sample.timestamp
        if self._soc_count_pub is not None and t < self._soc_count_pub:  # the clock stepped back
            self._soc_count_pub = None
        if self._soc_count_pub is None or t - self._soc_count_pub >= SOC_COUNT_PUBLISH_S:
            res = self.qmax.result() if self.qmax.enabled else None
            if res is not None and res.get('qmax'):
                sc.set_capacity(res['qmax'], 'qmax')
            elif sc.usable() is not None:
                sc.set_capacity(sc.usable(), 'usable')
            else:
                sc.set_capacity(self.qmax.design_capacity, 'option')
        v = sc.add(t, i_chg, sample.charge)
        if v is None or sc.capacity is None or (self._soc_count_pub is not None and t - self._soc_count_pub < SOC_COUNT_PUBLISH_S):
            return
        self._soc_count_pub = t
        publish_soc_count(self.mqtt_client, device_topic=self.mqtt_topic_prefix, soc=v, attributes=dict(
            set_by=sc.anchor and sc.anchor['kind'], set_at=sc.anchor and sc.anchor['t'],
            set_to=sc.anchor and sc.anchor['soc'], capacity=round(sc.capacity, 1), capacity_source=sc.capacity_source,
            usable_capacity=sc.usable(), usable_spans=len(sc.spans)))

    def store_soc_count_state(self, final=False):
        if self._soc_count is None:
            return
        self._soc_count.armed = dict(full=self._full_armed, empty=self._empty_armed)
        state = self._soc_count.get_state()
        js = json.dumps(state, sort_keys=True)
        if js == self._soc_count_saved:
            return
        from bmslib.store import store_soc_count_state
        store_soc_count_state(self.bms.name, state)
        self._soc_count_saved = js

    def _check_gauge(self, sample: BmsSample):
        """Compare the BMS's SoC with every new anchor of the Qmax estimator (a
        guarded full charge = 100 %, or a long rest read off the OCV curve near
        empty; the lowest cell, the one that ends a discharge) and publish the
        difference. No counting and no capacity: a gauge that never resyncs
        shows up at the next anchor (doc/SoC.md). The BMS's SoC is the last one
        at or before the anchor's own time, at most GAUGE_SOC_MAX_AGE_S older;
        none, and the anchor is not compared."""
        est = self.qmax
        if est is None:
            return
        t = sample.timestamp
        if sample.soc is not None and math.isfinite(sample.soc):
            self._soc_hist.append((t, float(sample.soc)))
        while self._soc_hist and self._soc_hist[0][0] < t - GAUGE_SOC_KEEP_S:
            self._soc_hist.popleft()
        for a in list(est.anchors):
            if self._gauge_seen_t is not None and a['t'] <= self._gauge_seen_t:
                continue
            self._gauge_seen_t = a['t']
            before = [x for x in self._soc_hist if x[0] <= a['t']]
            if not before or a['t'] - before[-1][0] > GAUGE_SOC_MAX_AGE_S:
                logger.info('%s: SoC gauge not checked at the %s anchor of %s: no BMS SoC from then',
                            self.bms.name, a['kind'], a['t'])
                continue
            what = 'a full charge' if a['kind'] == 'top' else 'a rest near empty'
            soc = min(a['soc'])
            if a['kind'] == 'top' and self._full_reported_t is not None \
                    and abs(a['t'] - self._full_reported_t) <= GAUGE_SAME_CHARGE_S:
                # the charge limit of the same charge was already reported (also 100 %)
                logger.info('%s: SoC gauge: the full-charge anchor of %s is the charge limit already reported',
                            self.bms.name, a['t'])
            else:
                self._gauge_report(a['kind'], what, a['t'], before[-1][1], soc)
            sc = self._soc_count
            if sc is not None and sc.capacity and a.get('epoch') == est.epoch and 'q' in a:
                # the anchor lies in the past (a rest is known when it ends): count on from it
                # with qmax's own count since (charge-positive, the same samples)
                sc.set(t, soc + 100.0 * (est.q_ah - a['q']) / sc.capacity, a['kind'])

    def _gauge_report(self, kind: str, what: str, t: float, bms_soc: float, soc: float, **extra):
        err = bms_soc - soc
        (logger.warning if abs(err) >= GAUGE_WARN_PP else logger.info)(
            '%s: the BMS reads SoC %.1f %% at %s that says %.1f %% (gauge error %+.1f pp)%s', self.bms.name,
            bms_soc, what, soc, err, '; set SOC can correct it' if abs(err) >= GAUGE_WARN_PP else '')
        self._gauge_last = dict(pp=round(err, 1), anchor=kind, t=t, bms_soc=round(bms_soc, 1), soc=round(soc, 1))
        publish_soc_gauge_error(self.mqtt_client, device_topic=self.mqtt_topic_prefix, error_pp=err,
                                attributes=dict(anchor=kind, anchor_time=t, anchor_soc=round(soc, 1),
                                                bms_soc=round(bms_soc, 1), **extra))

    def _gauge_full(self, sample: BmsSample, i: Optional[float], voltages, temp: Optional[float]):
        """The charge-limit check (GAUGE_FULL_*): the highest cell held full in
        CV is 100 %, whatever the other cells read. i: the charge-positive
        current [A]. Unknown current, capacity, SoC or temperature never count
        as full; they end a hold. Cell voltages come every ~10 s at most (qmax
        wants_voltages), so a sample without them only checks the rest; the
        hold is measured between cell readings (GAUGE_FULL_GAP_S)."""
        t, cap, soc = sample.timestamp, self.qmax.design_capacity, sample.soc
        cells = [v for v in (voltages or ()) if v is not None and math.isfinite(v) and v > 0]
        ok = (self._full_armed and cap and i is not None and 0 < i <= GAUGE_FULL_I_MAX_C * cap
              and temp is not None and GAUGE_FULL_TEMP[0] <= temp <= GAUGE_FULL_TEMP[1]
              and soc is not None and math.isfinite(soc))
        if not cells:
            if not ok:
                self._full_hold = None
            return
        hi = max(cells)
        from bmslib.estimators.qmax import median as _median, TOP_MEDIAN_MIN_MV
        med = _median(cells)
        if hi < GAUGE_FULL_REARM_MV:
            self._full_armed = True  # (below GAUGE_FULL_CELL_MV: not ok anyway)
        ok = ok and hi >= GAUGE_FULL_CELL_MV and med >= TOP_MEDIAN_MIN_MV
        h = self._full_hold
        if not ok or (h is not None and t - h[3] > GAUGE_FULL_GAP_S):
            self._full_hold = h = None
            if not ok:
                return
        if h is None:
            self._full_hold = h = [t, hi, hi, t]
        h[1], h[2], h[3] = min(h[1], hi), max(h[2], hi), t
        if h[2] - h[1] > GAUGE_FULL_BAND_MV:  # still rising (or a spike): the hold starts again
            self._full_hold = h = [t, hi, hi, t]
        if t - h[0] < GAUGE_FULL_HOLD_S:
            return
        self._full_armed, self._full_hold = False, None
        self._full_reported_t = t
        self._limit_set(t, 100.0, 'charge_limit')
        lo = min(cells)
        self._gauge_report('charge_limit', 'the end of a charge (highest cell %.0f mV held, lowest %.0f mV)' % (hi, lo),
                           t, float(soc), 100.0, cell_high_mv=round(hi), cell_low_mv=round(lo),
                           current=round(float(i), 1))

    def _limit_set(self, t: float, soc: float, kind: str):
        sc = self._soc_count
        if sc is None:
            return
        span = sc.set(t, soc, kind, ref=self.qmax.design_capacity)
        if span is not None:
            logger.info('%s: usable capacity: %.1f Ah from the last %s to this %s (median of %d: %.1f Ah)',
                        self.bms.name, span, 'discharge limit' if kind == 'charge_limit' else 'charge limit',
                        kind.replace('_', ' '), len(sc.spans), sc.usable())

    def _gauge_empty(self, sample: BmsSample, i: Optional[float], voltages, temp: Optional[float]):
        """The empty end (GAUGE_EMPTY_*): a rest with the lowest cell below the
        OCV curve's foot is 0 %, whatever the other cells read. i: the
        charge-positive current [A]. Unknown current, SoC or temperature end
        the rest; samples without cell voltages only check those. Under load:
        _gauge_empty_load."""
        self._gauge_empty_load(sample, i, voltages, temp)
        t, soc = sample.timestamp, sample.soc
        est = self.qmax
        from bmslib.estimators.qmax import REST_ABS_FACTOR
        rest = REST_ABS_FACTOR * est.rest_current()
        ok = (self._empty_armed and i is not None and abs(i) <= rest and temp is not None
              and temp >= GAUGE_EMPTY_TEMP_MIN and soc is not None and math.isfinite(soc))
        r = self._empty_rest
        if not ok or (r is not None and t - r[1] > GAUGE_FULL_GAP_S):
            self._empty_rest = r = None
        cells = [v for v in (voltages or ()) if v is not None and math.isfinite(v) and v > 0]
        if cells and min(cells) > GAUGE_EMPTY_REARM_MV:
            self._empty_armed = True
        if not ok:
            return
        if r is None:
            self._empty_rest = r = [t, t, None, 0]
        r[1] = t
        if not cells:
            return
        if min(cells) > GAUGE_EMPTY_CELL_MV:
            r[2], r[3] = None, 0  # one reading above ends the low run (a garbled low one cannot fire alone)
            return
        if r[2] is None:
            r[2] = t
        r[3] += 1
        if t - r[0] < GAUGE_EMPTY_REST_S or t - r[2] < GAUGE_EMPTY_LOW_S or r[3] < GAUGE_EMPTY_LOW_READINGS:
            return
        self._empty_armed, self._empty_rest = False, None
        lo, hi = min(cells), max(cells)
        self._limit_set(t, 0.0, 'discharge_limit')
        self._gauge_report('discharge_limit', 'a rest with the lowest cell empty (%.0f mV, highest %.0f mV)' % (lo, hi),
                           t, float(soc), 0.0, cell_low_mv=round(lo), cell_high_mv=round(hi))

    def _gauge_empty_load(self, sample: BmsSample, i: Optional[float], voltages, temp: Optional[float]):
        """The empty end under load (GAUGE_EMPTY_LOAD_*, GAUGE_EMPTY_R_MAX_OHM).
        Every cell reading must pass; one that does not, a current outside the
        band, an unknown SoC or temperature, or a gap ends it."""
        t, soc, cap = sample.timestamp, sample.soc, self.qmax.design_capacity
        ok = (self._empty_armed and cap and i is not None and -GAUGE_EMPTY_LOAD_I_MAX_C * cap <= i < 0
              and temp is not None and temp >= GAUGE_EMPTY_TEMP_MIN and soc is not None and math.isfinite(soc))
        r = self._empty_load
        cells = [v for v in (voltages or ()) if v is not None and math.isfinite(v) and v > 0]
        if cells and ok:
            lo = min(cells)
            ok = lo <= GAUGE_EMPTY_LOAD_MV and lo + 1000.0 * abs(i) * GAUGE_EMPTY_R_OHM_AH / cap <= GAUGE_EMPTY_CELL_MV
        if not ok or (r is not None and t - r[1] > GAUGE_FULL_GAP_S):
            self._empty_load = None
            return
        if not cells:
            return  # (the current was checked; the hold runs from cell reading to cell reading)
        if r is None:
            self._empty_load = r = [t, t, 0]
        r[1], r[2] = t, r[2] + 1
        if t - r[0] < GAUGE_EMPTY_LOAD_S or r[2] < GAUGE_EMPTY_LOAD_READINGS:
            return
        self._empty_armed, self._empty_load, self._empty_rest = False, None, None
        lo, hi = min(cells), max(cells)
        self._limit_set(t, 0.0, 'discharge_limit')
        self._gauge_report('discharge_limit', 'a load with the lowest cell empty (%.0f mV at %.1f A, highest %.0f mV)'
                           % (lo, -i, hi), t, float(soc), 0.0, cell_low_mv=round(lo), cell_high_mv=round(hi),
                           current=round(float(i), 1))

    def _withdraw_qmax(self):
        """Clear what may no longer be published (the estimator says why, once)
        and keep it cleared: again at the next sample while a publish fails,
        and every QMAX_CLEAR_REPEAT_S until a new estimate goes out, for a Home
        Assistant that missed it (rev9)."""
        why = self.qmax.take_withdrawal() if self.qmax is not None else None
        if why is not None:
            logger.info('%s: Qmax/SoH cleared in Home Assistant: %s', self.bms.name, why)
            self._qmax_clear = [why, None]
        c = self._qmax_clear
        now = time.time()
        if c is None or (c[1] is not None and now - c[1] < QMAX_CLEAR_REPEAT_S):
            return
        if withdraw_qmax(self.mqtt_client, device_topic=self.mqtt_topic_prefix):
            c[1] = now

    def _link_published(self) -> bool:
        bms = self.bms
        return self.link is not None and bool(getattr(bms, 'keep_alive', False))

    async def update_link(self):
        """Read the link diagnostics for publish_link() and the HA discovery.
        Only for keep_alive: without it every sample is its own short
        connection, so the age and count say nothing."""
        if not self._link_published():
            self._link_values = None
            return
        connected = bool(self.bms.is_connected)
        if connected:
            await self.link.poll_conn_info(self.bms.client, getattr(self.bms, 'address', None))
        self._link_values = self.link.values(connected)

    def publish_link(self):
        for k, v in (self._link_values or {}).items():
            mqtt_single_out(self.mqtt_client, f"{self.mqtt_topic_prefix}/{k}", v)

    def publish_meters(self):
        device_topic = self.mqtt_topic_prefix
        j = {}
        for meter in self.meters:
            topic = f"{device_topic}/meter/{meter.name}"
            s = meter.get()
            if is_none_or_nan(s):
                continue  # e.g. a monitor without current sensor (bm6) never feeds the Ah/kWh meters
            mqtt_single_out(self.mqtt_client, topic, round(s, 3))
            j[meter.name] = round(s, 3)
        if mqtt_util.json_topics:
            mqtt_util.publish_json(self.mqtt_client, f"{device_topic}/json/meter", j)

        if self.sinks:
            readings = {m.name: m.get() for m in self.meters}
            for sink in self.sinks:
                try:
                    sink.publish_meters(self.bms.name, readings)
                except NotImplementedError:
                    pass
                except Exception as e:
                    logger.error('sink %s publish_meters failed: %s',
                                 type(sink).__name__, summarize_exc(e))

    async def _jk_settings_exclude(self, bms) -> Optional[frozenset]:
        """Settings that get no entity of their own: on JK-PB the float charge bit is
        already the `float_charge` sample switch. None (retry next sample) when
        that cannot be told yet; the float setting stays out meanwhile."""
        has_float = getattr(bms, 'has_float_charger', None)
        if has_float is None:
            return frozenset()
        try:
            return frozenset({'charging_float_mode'}) if await has_float() else frozenset()
        except Exception as e:
            logger.warning('%s: cannot tell whether the BMS has a float charger: %s', bms.name, summarize_exc(e))
            return None

    @property
    def _settings_excluded(self) -> frozenset:
        if self._settings_exclude is None:
            return frozenset({'charging_float_mode'})  # not known yet: no possible duplicate
        return self._settings_exclude

    async def _try_fetch_device_info(self):
        try:
            di = await self.bms.fetch_device_info()
            if self.device_info is None:
                logger.info('%s device_info=%s', self.bms.name, di)
            self.device_info = di
        except NotImplementedError:
            pass
        except Exception as e:
            logger.warning('%s error fetching device info: %s', self.bms.name, e)


class Downsampler:
    """ Averages multiple BmsSamples """

    def __init__(self):
        self._power = 0
        self._current = 0
        self._voltage = 0
        self._num = 0
        self._last: Optional[BmsSample] = None

    def __iadd__(self, s: BmsSample):
        self._power += s.power
        self._current += s.current
        self._voltage += s.voltage
        self._num += 1
        self._last = s
        return self

    def pop(self):
        if self._num == 0:
            return None

        if self._num == 1:
            return self._last

        n = 1 / self._num
        s = copy(self._last)

        if not math.isnan(s._power):
            s._power = self._power * n
        s.current = self._current * n
        s.voltage = self._voltage * n

        self._power = 0
        self._current = 0
        self._voltage = 0
        self._num = 0
        self._last = None

        return s


async def _sleep_with_stop(delay, should_stop):
    """Leave idle waits promptly so shutdown can disconnect and store state."""
    if should_stop is None:
        await asyncio.sleep(delay)
        return

    deadline = time.monotonic() + delay
    while not should_stop():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # Preserve the scheduling point even for a zero sampling interval.
            await asyncio.sleep(0)
            return
        await asyncio.sleep(min(remaining, 0.5))


async def fetch_loop(fn, period, max_errors, should_stop=None, max_backoff=60):
    """Drive `fn` every `period` seconds, aborting after `max_errors` consecutive failures.

    `num_errors_row` counts *consecutive* failing cycles: it drives the 1.1**n
    error backoff and the max_errors abort, and both only make sense that way.
    It used to be reset by `if await fn(): num_errors_row = 0`, but the serial
    fetch fn in main() returns None on success, so the reset never ran and the
    count grew for the lifetime of the add-on: every error slept the full 60 s
    cap after ~44 lifetime errors, and the watchdog aborted a perfectly healthy
    add-on once it reached 200 (#391).

    `max_backoff` caps the error sleep. 60 s suits the serial loop, where one
    device's failure would stall every other device behind it. A per-device
    loop (concurrent_sampling) can back off much further for a device that is
    never coming back, so its retries stop starving healthy neighbours sharing
    the same proxy (#405).
    """
    num_errors_row = 0
    while not (should_stop and should_stop()):
        try:
            await fn()
            num_errors_row = 0  # a cycle that did not raise is not an error
        except Exception as e:
            num_errors_row += 1
            # The per-sampler logger in BmsSampler.__call__ already logged a
            # collapsed one-line trace via summarize_exc; just record the
            # rolling count here without duplicating the multi-page traceback
            # (see #367). Keep full trace for unexpected non-BLE exception types.
            short_types = (TimeoutError, asyncio.TimeoutError, OSError,
                           bleak.exc.BleakError,
                           bmslib.ble.bt.BleakCharacteristicNotFoundError)
            if isinstance(e, short_types):
                logger.error('Error (num %d, max %d) reading BMS: %s',
                             num_errors_row, max_errors, summarize_exc(e))
            else:
                import traceback
                logger.error('Error (num %d, max %d) reading BMS: %s',
                             num_errors_row, max_errors, e)
                logger.error('Stack: %s', traceback.format_exc())
            if max_errors and num_errors_row > max_errors:
                logger.warning('too many errors, abort')
                break
            # clamp the exponent: 1.1 ** 7448 raises OverflowError and kills the loop
            await _sleep_with_stop(min(1.1 ** min(num_errors_row, 100), max_backoff), should_stop)
        await _sleep_with_stop(period, should_stop)
