import asyncio
import atexit
import json
import math
import os
import random
import signal
import sys
import threading
import time
from importlib.metadata import PackageNotFoundError
from typing import List, Dict

import paho.mqtt.client
from paho.mqtt.enums import CallbackAPIVersion


def _early_select_ble_stack():
    """Install the ESPHome-Proxy bleak shim before bmslib.ble.bt imports bleak.

    Returns the list of configured proxies (possibly empty) if the shim was
    installed; None otherwise. Reads options.json directly to avoid pulling
    in bmslib modules that themselves import bleak.
    """
    import json
    opt = None
    for path in ('/data/options.json', 'options.json'):
        try:
            with open(path) as f:
                opt = json.load(f)
                break
        except Exception:
            continue
    if not opt or opt.get('ble_stack') != 'esphome':
        return None
    from bmslib.ble.esphome_proxy import install_bleak_shim
    if not install_bleak_shim():
        return None
    return opt.get('bluetooth_proxies') or []


_esphome_proxies = _early_select_ble_stack()

import bmslib.ble.bt
import bmslib.mqtt_util
from bmslib.bms import MIN_VALUE_EXPIRY
from bmslib.group import BmsGroup, VirtualGroupBms, resolve_member_ref
from bmslib.models import construct_bms, is_serial_device
from bmslib.mqtt_util import mqtt_last_publish_time, mqtt_message_handler, mqtt_process_action_queue
from bmslib.sampling import BmsSampler, fetch_loop as _fetch_loop
from bmslib.store import ConfigError, load_user_config
from bmslib.util import get_logger, exit_process

logger = get_logger(verbose=False)

try:
    user_config = load_user_config()
except ConfigError as e:
    # A broken config is the user's to fix, so print what is wrong and stop.
    # A traceback here only buries the one line that matters (#414).
    for line in str(e).splitlines():
        logger.error('%s', line)
    sys.exit(1)

shutdown = False
t_last_store = 0
mqtt_configured = False


async def fetch_loop(fn, period, max_errors, max_backoff=60):
    # the loop itself lives in bmslib.sampling so it is testable (main.py runs asyncio.run at import)
    await _fetch_loop(fn, period=period, max_errors=max_errors, should_stop=lambda: shutdown,
                      max_backoff=max_backoff)

    logger.debug("fetch_loop %s ends", fn)
    if isinstance(fn, BmsSampler):
        logger.info('Disconnecting %s', fn.bms)
        await fn.bms.disconnect()


_store_lock = threading.Lock()  # the watchdog thread and the main shutdown path may both store


def store_states(samplers: list[BmsSampler], final=False):
    with _store_lock:
        meter_states = {s.bms.name: s.get_meter_state() for s in samplers}
        from bmslib.store import store_meter_states
        store_meter_states(meter_states)
        for s in samplers:
            try:
                s.store_impedance_state(final=final)
            except Exception as e:
                logger.error('%s: error storing cell resistance state: %s', s.bms.name, e)
            try:
                s.store_pack_temp_state(final=final)
            except Exception as e:
                logger.error('%s: error storing pack temperature state: %s', s.bms.name, e)
            try:
                s.store_qmax_state(final=final)
            except Exception as e:
                logger.error('%s: error storing Qmax/SoH state: %s', s.bms.name, e)
            try:
                s.store_soc_count_state(final=final)
            except Exception as e:
                logger.error('%s: error storing the SoC count: %s', s.bms.name, e)
            try:
                s.store_cellcap_state(final=final)
            except Exception as e:
                logger.error('%s: error storing cell capacity state: %s', s.bms.name, e)


def _runtime_kind():
    """How batmon is running, for the GUI system document."""
    if os.environ.get('SUPERVISOR_TOKEN'):
        return 'addon'
    return 'standalone'


def bg_checks(sampler_list, timeout, t_start):
    global shutdown

    now = time.time()

    if timeout and mqtt_configured:
        # compute time since last successful publish
        pdt = now - (mqtt_last_publish_time() or t_start)
        if pdt > timeout:
            if mqtt_last_publish_time():
                logger.error("Watchdog: MQTT message publish timeout (last %.0fs ago), exit", pdt)
            else:
                logger.error("MQTT never published a message after %.0fs, exit", timeout)
            shutdown = True
            # background_thread kills the process 10 s from now; the main loop may not reach
            # its own final store in time (an in-flight read or a hung disconnect, #391).
            # Store here: both background_loop and background_thread call this.
            try:
                store_states(sampler_list, final=True)
            except Exception as e:
                logger.error('Error storing final states: %s', e)
            return False

    global t_last_store
    # store persistent states (metering) every 30s
    if now - (t_last_store or t_start) > 30:
        t_last_store = now
        try:
            store_states(sampler_list)
        except Exception as e:
            logger.error('Error storing states: %s', e)

    return True


def background_thread(timeout: float, sampler_list: List[BmsSampler]):
    t_start = time.time()
    while not shutdown:
        if not bg_checks(sampler_list, timeout, t_start):
            break
        time.sleep(4)
    logger.debug("Background thread ends. shutdown=%s", shutdown)
    time.sleep(10)
    logger.info("Process still alive, suicide")
    exit_process(True, True)


async def background_loop(timeout: float, sampler_list: List[BmsSampler]):
    global shutdown

    t_start = time.time()

    if timeout:
        logger.debug("mqtt watchdog loop started with timeout %.1fs", timeout)

    while not shutdown:

        await mqtt_process_action_queue()
        if not bg_checks(sampler_list, timeout, t_start):
            break

        await asyncio.sleep(.1)


async def main():
    global shutdown, mqtt_configured

    pair_only = len(sys.argv) > 1 and sys.argv[1] == "pair-only"
    if pair_only:
        logger.info('Started in pair-only mode (bleak %s)', bmslib.ble.bt.bleak_version())
        psks = set(
            dev.get('pin') for dev in user_config.get('devices', []) if dev.get('pin') and dev['address'][0] != '#')
        if not psks:
            logger.info('No PSK, nothing to pair')
            sys.exit(0)

    bms_list: list[bmslib.ble.bt.BtBms] = []

    if _esphome_proxies is not None:
        # ble_stack=esphome: bring up habluetooth + connect each configured
        # proxy. Must run before any BMS connect, since the wrappers refuse
        # connections until at least one scanner is registered.
        from bmslib.ble.esphome_proxy import start_proxies
        await start_proxies(_esphome_proxies)

    if user_config.get('bt_power_cycle'):
        try:
            logger.info('Power cycle bluetooth hardware')
            bmslib.ble.bt.bt_power(False)
            await asyncio.sleep(1)
            bmslib.ble.bt.bt_power(True)
            await asyncio.sleep(2)
        except Exception as e:
            logger.warning("Error power cycling BT: %s", e)

    try:
        if len(sys.argv) > 1 and sys.argv[1] == "skip-discovery":
            raise Exception("skip-discovery")
        if bmslib.ble.bt.scanner_is_proxy():
            # every BleakScanner is the same proxy scanner here, so one scan per
            # adapter would print the identical device list N times and read as
            # proof that the BMS are on separate proxies (#391)
            from bmslib.ble.esphome_proxy import proxy_sources
            logger.info('Scanning via esphome-proxy (proxies=%s)', proxy_sources())
            pinned = sorted({str(dev.get('adapter')) for dev in user_config.get('devices', [])
                             if dev.get('adapter') and not is_serial_device(dev)})
            if pinned:
                logger.warning('adapter=%s has no effect with ble_stack=esphome: the proxy for '
                               'each connection is picked by signal strength, not by config',
                               ', '.join(pinned))
            bl_ctrls = {None}
        else:
            for a in bmslib.ble.bt.bt_adapters_info():
                logger.info('Adapter %s  %s  %s', a['name'], a['mac'], a['bus'])
            bl_ctrls = set(bmslib.ble.bt.bt_controllers_hci() or [None])
            # normalize so a device referenced by controller MAC dedupes against its hciN
            bl_ctrls |= {bmslib.ble.bt.normalize_adapter(dev.get('adapter'))
                         for dev in user_config.get('devices', [])
                         if dev.get('adapter') and not is_serial_device(dev)}
        g = asyncio.gather(*[bmslib.ble.bt.bt_discovery(logger, timeout=5, adapter=a) for a in bl_ctrls])
        ble_devices = (await asyncio.wait_for(g, 30))[0]
    except Exception as e:
        ble_devices = []
        logger.error('Error discovering devices: %s', e)

    verbose_log = user_config.get('verbose_log', False)
    if verbose_log:
        logger.info('Verbose logging enabled')
        import logging
        logger.setLevel(logging.DEBUG)

    ver = '?'
    with open(os.path.dirname(__file__) + '/config.yaml') as f:
        for line in f:
            if line.strip().startswith('version:'):
                ver = line.strip().split(':')[1].strip().strip('"')
                break
    try:
        from importlib.metadata import version
        aiobmsble_ver = version('aiobmsble')
    except PackageNotFoundError:
        aiobmsble_ver = '<not-found>'
    logger.info('Batmon ver %s, aiobmsble ver %s, Bleak ver %s, BtBackend ver %s', ver, aiobmsble_ver,
                bmslib.ble.bt.bleak_version(),
                bmslib.ble.bt.bt_stack_version())

    if pair_only:
        # Bond by address, before any model is constructed. Pairing is a
        # property of the device, not of the BMS protocol, and going through the
        # models would tie it to what this venv can import: venv_bleak_pairing
        # (the only one whose bleak has a PIN agent) deliberately has no
        # aiobmsble, so every `_ble` type -- `felicity` among them -- is an
        # "Unknown device type" here and would never be reached (#415).
        from bmslib.ble.pairing import FAILED, bond_with_pin
        for dev in user_config.get('devices', []):
            pin = dev.get('pin')
            addr = str(dev.get('address') or '')
            if not pin or not addr or addr[0] == '#' or is_serial_device(dev):
                continue
            # `address:` may be a device NAME (README), and BlueZ only knows
            # MACs -- resolve it the same way construct_bms() does, or the bond
            # would fail as "not visible to BlueZ" for a device that is right
            # there in the discovery list.
            addr = next((d.address for d in ble_devices
                         if (d.name or '').strip() == addr.strip()), addr)
            res = await bond_with_pin(bmslib.ble.bt.normalize_ble_address(addr), pin,
                                      adapter=bmslib.ble.bt.normalize_adapter(dev.get('adapter')),
                                      name=dev.get('alias') or addr)
            if res == FAILED:
                # keep going: one pack that refuses to bond must not stop the
                # others, and addon_main.sh aborts the add-on on a non-zero exit
                logger.warning('%s: not bonded, it may not answer', dev.get('alias') or addr)

    if user_config.get('ble_request_timeout') is not None:
        # Process-wide: aiobmsble reads its retry budget off the BaseBMS class,
        # so this cannot be per-device (#415). Applied before any device is
        # constructed, and reported so the log says what is actually in force.
        try:
            from bmslib.models.BLE_BMS_wrap import apply_request_timeout
            eff = apply_request_timeout(user_config['ble_request_timeout'])
        except ImportError as e:
            eff = None
            if not pair_only:
                # venv_bleak_pairing deliberately has no aiobmsble, so this is
                # expected in the pre-step and only worth saying in the real run
                logger.warning('ble_request_timeout needs aiobmsble (%s)', e)
        if eff:
            logger.info('aiobmsble request timeout %.2fs per write mode for every _ble '
                        'device (%d attempts waiting %s)', eff['total'], eff['attempts'],
                        ', '.join('%.2fs' % w for w in eff['waits']))

    names = set()
    dev_args: Dict[str, dict] = {}

    devices = user_config.get('devices', [])
    unresolved_auto: Dict[str, str] = {}  # ref -> label of `type: auto` devices left out
    if any(str(d.get('type') or '').strip().lower() == 'auto' for d in devices):
        # before construction: each `type: auto` becomes the type its device
        # answered, or is skipped (doc in bmslib/ble/auto_detect.py). The pair-only
        # pre-step doesn't probe, it only needs to know which devices are left out.
        from bmslib.ble.auto_detect import resolve_auto_devices
        devices, unresolved_auto = await resolve_auto_devices(
            devices, bmslib.ble.bt.discovered_adverts, ble_devices, detect_now=not pair_only)

    for dev in devices:

        bms = construct_bms(dev, verbose_log, ble_devices)

        if bms is None:
            logger.info("Skip %s", dev.get('address') or str(dev))
            continue

        name = bms.name
        assert name not in names, "duplicate name %s" % name

        bms_list.append(bms)
        names.add(name)
        dev_args[name] = dev

    bms_by_name: dict[str, bmslib.ble.bt.BtBms] = {bms.address: bms for bms in bms_list if not bms.is_virtual}
    bms_by_name.update({bms.name: bms for bms in bms_list})
    groups_by_bms: dict[str, BmsGroup] = {}
    disabled_groups = []

    for bms in bms_list:
        if 'keep_alive' in user_config:
            bms.set_keep_alive(user_config['keep_alive'])

        if isinstance(bms, VirtualGroupBms):
            group_bms = bms
            missing = [r for r in bms.get_member_refs() if resolve_member_ref(bms_by_name, r) is None
                       and resolve_member_ref(unresolved_auto, r) is not None]
            if missing:
                # a member whose `type: auto` was not detected: drop the group (a
                # partial group would publish a wrong battery), start everything else
                logger.error('group %s disabled: member(s) %s have `type: auto` and were not detected',
                             group_bms.name, ', '.join(m.strip() for m in missing))
                disabled_groups.append(group_bms)
                continue
            for member_ref in bms.get_member_refs():
                member = resolve_member_ref(bms_by_name, member_ref)
                if member is None:
                    logger.warning('Please choose one of these names: %s', set(bms_by_name.keys()))
                    raise Exception("unknown bms '%s' in group %s" % (member_ref, group_bms))

                if getattr(member, 'is_virtual', False):
                    raise Exception(
                        "group %s contains group %s: nested groups are not supported (topology is one level deep)"
                        % (group_bms, member)
                    )

                member_name = member.name
                if member_name in groups_by_bms:
                    raise Exception("can't add bms %s to multiple groups %s %s", member_name,
                                    groups_by_bms[member_name], group_bms)

                groups_by_bms[member_name] = group_bms.group
                bms.add_member(member)

    for group_bms in disabled_groups:
        bms_list.remove(group_bms)
        bms_by_name.pop(group_bms.name, None)

    # import env vars from addon_main.sh
    for k, en in dict(mqtt_broker='MQTT_HOST', mqtt_port='MQTT_PORT', mqtt_user='MQTT_USER',
                      mqtt_password='MQTT_PASSWORD').items():
        if not user_config.get(k) and os.environ.get(en):
            user_config[k] = os.environ[en]

    # pack_temp_estimator (off by default): the ambient topics are registered
    # before the broker connection, so on_connect subscribes them -- on the first
    # connect and again after every reconnect.
    from bmslib.estimators.pack_temp_publisher import ambient_cache_from_config
    ambient_cache = ambient_cache_from_config(user_config, bmslib.mqtt_util.register_state_topic, log=logger)

    bmslib.mqtt_util.set_json_topics(user_config.get('mqtt_json_topics', False))

    if user_config.get('mqtt_broker'):
        port_idx = user_config.mqtt_broker.rfind(':')
        if port_idx > 0:
            user_config.mqtt_port = user_config.get('mqtt_port', int(user_config.mqtt_broker[(port_idx + 1):]))
            user_config.mqtt_broker = user_config.mqtt_broker[:port_idx]
        mqtt_port = int(user_config.get('mqtt_port', None) or 1883)
        logger.info('connecting mqtt %s@%s:%s', user_config.get('mqtt_user'), user_config.mqtt_broker, mqtt_port)
        mqtt_client = paho.mqtt.client.Client(CallbackAPIVersion.VERSION2)
        mqtt_configured = True
        mqtt_client.enable_logger(logger)
        if user_config.get('mqtt_user', None):
            mqtt_client.username_pw_set(user_config.mqtt_user, user_config.get('mqtt_password'))

        mqtt_client.on_message = mqtt_message_handler

        # A refused CONNACK (wrong user/password, ACL) used to be invisible: the
        # TCP connect succeeds, every publish then fails with MQTT_ERR_NO_CONN
        # and the watchdog exits after 300 s without ever naming the cause (#269).
        mqtt_connected = threading.Event()

        def _on_connect(client, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                logger.error("MQTT broker %s refused the connection: %s. Check mqtt_user/mqtt_password "
                             "(for the Mosquitto add-on this is a HA user, see README)",
                             user_config.mqtt_broker, reason_code)
            else:
                logger.info("mqtt connected to %s", user_config.mqtt_broker)
                mqtt_connected.set()
                bmslib.mqtt_util.subscribe_state_topics(client)
                # switches, set SOC and JK settings commands (no-op before the first sample)
                bmslib.mqtt_util.resubscribe_commands(client)
                # HA's birth message, and a discovery round now: after a broker restart HA
                # has lost the (non-retained) discovery configs too
                bmslib.mqtt_util.subscribe_ha_status(client)
                bmslib.mqtt_util.request_discovery()

        def _on_disconnect(client, userdata, flags, reason_code, properties):
            # a refused CONNACK is followed by a disconnect too; only report
            # the loss of a session that was actually established
            if reason_code.is_failure and mqtt_connected.is_set():
                logger.warning("mqtt disconnected: %s (reconnecting)", reason_code)
            mqtt_connected.clear()

        mqtt_client.on_connect = _on_connect
        mqtt_client.on_disconnect = _on_disconnect

        try:
            mqtt_client.connect(user_config.mqtt_broker, port=mqtt_port)
            mqtt_client.loop_start()
            # Let the CONNACK land before the first sample is published;
            # otherwise the very first batch fails with MQTT_ERR_NO_CONN.
            for _ in range(50):
                if mqtt_connected.is_set():
                    break
                await asyncio.sleep(0.1)
            else:
                logger.warning("mqtt not connected after 5 s, publishes will fail until the broker accepts")
        except Exception as ex:
            logger.error('mqtt connection error %s', ex)
    else:
        mqtt_client = None

    from bmslib.store import load_meter_states
    try:
        meter_states = load_meter_states()
        logger.debug('meter states: %s', json.dumps(meter_states))
    except FileNotFoundError:
        logger.info("Initialize meter states file")
        meter_states = {}
    except Exception as e:
        logger.warning('Failed to load meter states: %s', e)
        meter_states = {}

    sample_period = float(user_config.get('sample_period', 1.0))
    publish_period = float(user_config.get('publish_period', sample_period))
    expire_values_after = float(user_config.get('expire_values_after', MIN_VALUE_EXPIRY))
    ic = user_config.get('invert_current', False)

    sinks = []
    if user_config.get('influxdb_host', None):
        try:
            from bmslib.sinks import InfluxDBSink
            sinks.append(InfluxDBSink(**{k[9:]: v for k, v in user_config.items() if k.startswith('influxdb_')}))
        except Exception as e:
            logger.warning('Failed to load influxdb sink: %s', e)

    if user_config.get('fugu_adv_key'):
        try:
            from bmslib.adv_broadcast import FuguAdvSink
            adv_names = [b.name for b in bms_list]
            bms_name = user_config.get('fugu_adv_bms') or (adv_names[0] if len(adv_names) == 1 else None)
            if bms_name not in adv_names:
                raise ValueError('fugu_adv_bms must name one of the devices: %s' % ', '.join(adv_names))
            sinks.append(FuguAdvSink(bms_name, user_config['fugu_adv_key'],
                                     adapter=user_config.get('fugu_adv_adapter') or 0,
                                     interval_ms=float(user_config.get('fugu_adv_interval_ms') or 100)))
            logger.info('fugu_adv: broadcasting %s on %s', bms_name, user_config.get('fugu_adv_adapter') or 'hci0')
        except Exception as e:
            logger.error('fugu_adv sink disabled: %s', e)

    if user_config.get("telemetry") == False:
        logger.debug(
            "Anonymous telemetry is OFF. If enabled, batmon sends battery "
            "samples plus anonymized identifiers (hashed device address, random "
            "user id, hashed disk id) to help improve the new Impedance / SoH algorithm - no MAC "
            "address, no location, no personal data. Enable with "
            "'telemetry: true' in the addon options."
        )
    else:
        try:
            from bmslib.sinks import TelemetrySink
            tele = TelemetrySink(bms_by_name=bms_by_name)
            sinks.append(tele)
            logger.info("Anonymous telemetry is ON (%s, hashed ids, no MAC). "
                        "Set 'telemetry: false' to opt out, see doc/Telemetry.md (#379)", tele.url)
        except:
            pass
            #logger.info("failed to init telemetry", exc_info=True)

    # GUI state sink. Lazily imported and guarded: a broken GUI must degrade to
    # "no GUI", never to a dead add-on (same shape as the InfluxDB sink above).
    gui_state = None
    # Off by default under HA: the GUI is unfinished and the ingress panel is disabled (#425).
    if user_config.get('gui', os.environ.get('SUPERVISOR_TOKEN') is None):
        try:
            from bmslib.gui.state import GuiState, GuiStateSink
            gui_state = GuiState(app_version=ver, runtime=_runtime_kind())
            sinks.append(GuiStateSink(gui_state))
        except Exception as e:
            logger.warning('GUI state disabled: %s', e)

    from bmslib.store import load_cellcap_state, load_impedance_state, load_pack_temp_state, load_qmax_state, \
        load_soc_count_state, root_dir as store_root_dir
    from bmslib.jk_settings_service import build_settings_service

    def design_capacity(name):
        """The per-device `capacity:` option [Ah], None when unset or unusable."""
        c = dev_args[name].get('capacity')
        if c in (None, ''):
            return None
        try:
            c = float(c)
        except (TypeError, ValueError):
            c = math.nan
        if not (math.isfinite(c) and c > 0):
            logger.warning('%s: ignoring capacity=%r, expected the design capacity in Ah', name,
                           dev_args[name].get('capacity'))
            return None
        return c

    sampler_list = [BmsSampler(
        bms, mqtt_client=mqtt_client,
        dt_max_seconds=max(60. * 10, sample_period * 2),
        expire_after_seconds=expire_values_after and max(expire_values_after, int(sample_period * 2 + .5),
                                                         int(publish_period * 2 + .5)),
        invert_current=ic,
        meter_state=meter_states.get(bms.name),
        publish_period=publish_period,
        algorithms=dev_args[bms.name].get('algorithm') and dev_args[bms.name].get('algorithm', '').split(";"),
        current_calibration_factor=float(dev_args[bms.name].get('current_calibration', 1.0)),
        bms_group=groups_by_bms.get(bms.name),
        sinks=sinks,
        bt_power_cycle_on_error=user_config.get('bt_power_cycle_on_error', False),
        reconnect_interval_s=float(user_config.get('reconnect_interval_minutes') or 0) * 60 or None,  # <=0 -> off
        impedance_estimator=bool(user_config.get('impedance_estimator', False)),
        impedance_state=user_config.get('impedance_estimator') and load_impedance_state(bms.name),
        ambient_cache=ambient_cache,
        pack_temp_state=ambient_cache is not None and load_pack_temp_state(bms.name),
        soh_estimator=bool(user_config.get('soh_estimator', False)),
        soh_state=user_config.get('soh_estimator') and load_qmax_state(bms.name),
        soc_count_state=user_config.get('soh_estimator') and load_soc_count_state(bms.name),
        design_capacity=design_capacity(bms.name),
        settings_service=build_settings_service(bms, user_config, dev_args[bms.name], store_root_dir or '.'),
        cell_capacity_estimator=bool(user_config.get('cell_capacity_estimator', False)),
        cell_capacity_state=user_config.get('cell_capacity_estimator') and load_cellcap_state(bms.name),
    ) for bms in bms_list]

    # move groups to the end
    sampler_list = sorted(sampler_list, key=lambda s: s.bms.is_virtual)

    gui_server = None
    if gui_state is not None:
        try:
            samplers_by_name = {s_.bms.name: s_ for s_ in sampler_list}
            for bms in bms_list:
                if getattr(bms, 'is_virtual', False):
                    gui_state.register_node(
                        bms.name, kind='group',
                        group_kind=getattr(type(bms), 'KIND', 'parallel'),
                        members=list(bms.get_member_names()),
                        meta=dict(driver_type=dev_args[bms.name].get('type'),
                                  address_kind='virtual',
                                  note=dev_args[bms.name].get('note')))
                else:
                    dev = dev_args[bms.name]
                    gui_state.register_node(
                        bms.name, kind='pack',
                        meta=dict(driver=bms.slug, driver_type=dev.get('type'),
                                  address=bms.address,
                                  address_kind='serial' if bms.address == 'serial' else 'ble',
                                  note=dev.get('note')))
            gui_state.set_status_source(
                lambda nid: samplers_by_name[nid].status() if nid in samplers_by_name else None)

            from bmslib.gui.server import GuiServer
            gui_server = GuiServer(
                gui_state,
                port=int(os.environ.get('INGRESS_PORT') or user_config.get('gui_port', 8099) or 8099),
                push_period=float(user_config.get('gui_push_period', 0) or publish_period),
                allow_direct=bool(user_config.get('gui_allow_direct',
                                                  os.environ.get('SUPERVISOR_TOKEN') is None)),
            )
            await gui_server.start()
            logger.info('GUI on %s (direct access %s)', gui_server.url,
                        'allowed' if gui_server.allow_direct else 'refused, ingress only')
        except Exception as e:
            logger.warning('GUI server disabled (%s). batmon runs normally without it.', e,
                           exc_info=True)
            gui_server = None

    parallel_fetch = user_config.get('concurrent_sampling', False)

    logger.info('Fetching %d BMS + %d virtual %s, period=%.2fs, keep_alive=%s',
                sum(not bms.is_virtual for bms in bms_list),
                sum(bms.is_virtual for bms in bms_list),
                'concurrently' if parallel_fetch else 'serially', sample_period, user_config.get('keep_alive', False))

    watchdog_en = user_config.get('watchdog', False)
    max_errors = 200 if watchdog_en else 0

    wd_timeout = max(5 * 60., sample_period * 4) if watchdog_en else 0
    asyncio.create_task(background_loop(
        timeout=wd_timeout,
        sampler_list=sampler_list
    ))

    # add another daemon thread, asyncio can dead-lock with bleak TODO bug?
    threading.Thread(target=lambda: background_thread(wd_timeout, sampler_list), daemon=True).start()

    tasks = list(sampler_list)

    # before we start the loops connect to each bms in random order
    tasks_shuffle = list(tasks)
    random.shuffle(tasks_shuffle)
    for t in tasks_shuffle:
        if isinstance(t, BmsSampler) and t.bms.is_virtual:
            continue
        try:
            await t()
        except:
            pass

    if pair_only:
        sys.exit(0)

    if parallel_fetch:
        # parallel_fetch now uses a loop for each BMS, so they don't delay each other

        # this outer while loop recovers from a cancelled task. this happens when a device disconnects (bleak bug?)
        while not shutdown:
            # per-device loops: a dead device may back off up to 10 min without delaying the others (#405)
            loops = [asyncio.create_task(fetch_loop(fn, period=sample_period, max_errors=max_errors, max_backoff=600))
                     for fn in tasks]
            done, pending = await asyncio.wait(loops, return_when='FIRST_COMPLETED')

            logger.debug('Done= %s, Pending=%s', done, pending)
            for task in loops:
                logger.debug('Task %s is done=%s', task, task.done())
                task.done() or task.cancel()

    else:
        async def fn():
            random.shuffle(tasks)
            exceptions = []
            for t in tasks:
                try:
                    await t()
                except Exception as ex:
                    exceptions.append(ex)
            if exceptions:
                logger.error('%d exceptions occurred fetching BMSs', len(exceptions))
                raise exceptions[0]

        await fetch_loop(fn, period=sample_period, max_errors=max_errors)
        for t in tasks:
            if isinstance(t, BmsSampler):
                try:
                    await t.bms.disconnect()
                except Exception as e:
                    # an already dropped link must not skip store_states(final=True) below (#391)
                    logger.info('Disconnecting %s failed: %s', t.bms, e)

    logger.debug('All fetch loops ended. shutdown is already %s', shutdown)

    shutdown = True

    store_states(sampler_list, final=True)

    for sink in sinks:
        try:
            sink.close()
        except:
            pass

    if gui_server is not None:
        try:
            await gui_server.stop()
        except Exception:
            pass

    for bms in bms_list:
        try:
            logger.info("Disconnecting %s", bms)
            await bms.disconnect()
            # await asyncio.sleep(2)
        except:
            pass

    if _esphome_proxies is not None:
        from bmslib.ble.esphome_proxy import stop_proxies
        await stop_proxies()

    if _t_stop_requested is not None:
        logger.info('stopped %.1f s after the stop signal', time.monotonic() - _t_stop_requested)


_t_stop_requested = None  # time.monotonic() of the first SIGTERM/SIGINT


def on_exit(*args, **kwargs):
    global shutdown, _t_stop_requested
    logger.debug('exit signal handler... %s, %s, shutdown was %s', args, kwargs, shutdown)
    if args and _t_stop_requested is None:  # a signal, not atexit
        _t_stop_requested = time.monotonic()
        logger.info('stop signal %s received, shutting down', args[0])
    shutdown += 1
    bmslib.ble.bt.BtBms.shutdown = True
    if shutdown == 5:
        sys.exit(1)


atexit.register(on_exit)
signal.signal(signal.SIGTERM, on_exit)
signal.signal(signal.SIGINT, on_exit)

asyncio.run(main())

sys.exit(1)
