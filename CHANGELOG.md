## [unreleased]

* Fix (`ant_ble`): temperature inputs without a sensor showed -40 °C; they get no value, as with `ant`.
* armv7 image: the InfluxDB sink was missing because `msgpack` has no wheel there; it installs without its C extension.

## [2.40] - 2026-12-29

* Fix: aiobmsble (`_ble`) types published the remaining energy in Wh as charge throughput (`soc/cycle_capacity`); only `cw20` reports that value now. `ant_ble` and `lithionics` publish their lifetime counter as `total_charge_net`.
* Fix: aiobmsble (`_ble`) types failed with `adapter '…' not found` when `adapter:` held the controller's MAC address instead of `hciN`.
* Bundled aiobmsble updated 0.33.0 → 1.0.0 (new API, needed for `aiobmsble_auto_update`): new types `aces`, `pwrboozt_bt`; `problem` also turns on for implausible readings such as a cell voltage out of range.
* Fix (`pace`): a master pack showed only the highest and lowest cell temperature since 2.39; its cell, MOSFET and ambient probes are back.
* Fix (`litime`): the MOSFET temperature showed values like 65531 °C when it was below zero.
* JK settings: `heating_start_temp` and `heating_stop_temp` accept -40…100 °C; a capture showed the BMS stores negative values as signed bytes (#444).

## [2.39] - 2026-12-22

* Bundled aiobmsble updated 0.27.0 → 0.33.0: new types `allpowers`, `c4s`, `daren`, `dometic`, `ejpro`, `epoch_pro`, `pwrxtreme`, `rollsvb`, `saftkiste`, `sk`, `x123smart` and upstream fixes to existing drivers.
* New `aiobmsble_auto_update`: fetch the newest aiobmsble release at every start; the bundled version stays in use offline or if the new one does not load.
* JK settings: `heating_start_temp` and `heating_stop_temp` are writable (0…100 °C, start below stop); their frame offsets were confirmed on a JK-PB2A16S30P (#444).

## [2.38] - 2026-12-15

* Fix: after a Home Assistant or broker restart, batmon entities stayed unavailable for up to 5 min; discovery is re-sent on Home Assistant's birth message and on every MQTT reconnect (#442).
* `fugu_adv_key`: broadcast one BMS's samples as authenticated BLE advertisements for Fugu MPPT chargers, a fallback for when MQTT is down.

## [2.37] - 2026-12-01

* Fix: Daly RS485: a unit that drops a request is asked again once, and a missing reply holds the bus 2 s instead of 12 s, which stalled every other unit on the bus (#398).
* New wired type `jk_pb_uart_passive` for JK-PB parallel groups: reads the master (address 0) and every slave by listening to the master's polling on RS485-1, without sending anything (#439, #440).

## [2.36] - 2026-11-30

* Fix: JK: when status frames arrived while the re-sent status query was still being written (a slow ESPHome proxy), the sample failed with `KeyError: 'future 2 not found'` (#391).
* Fix: Daly RS485 with several units on one bus: switch and SoC writes could collide with another unit's request; a switch write before the first status read failed with `KeyError` (#398).
* Daly RS485: a timeout after the board has answered no longer points at baud rate and board number, and a board answering other boards' requests is logged (#398).
* ANT: the balancer settings (start voltage, start/stop spread, limit voltage, balance currents) appear as diagnostic sensors, read once per connection.
* Fix: sensors from a BMS's device info went out once, before Home Assistant had created them, and stayed unavailable.
* Fix: InfluxDB got the names, units and icons of a BMS's extra sensors (JBD, JBD HV, ANT) as fields on every sample.
* Fix: Daly (`daly2`) packs with more than 32 cells showed temperature registers as cells 33 and up; those cells come from their own register block.
* Fix: Renogy RBT12100LFP-BT, RBT12200LFP-BT and other models that count current in 0.1 A showed it 10× too small; undervoltage and temperature warnings (register 5107) now set `problem`.
* Fix: JBD boards that count in 100 mA (FET bit 7, or humidity byte 0x88) showed current and capacities 10× too small; MOSFET states read off when heating or factory-mode bits were set.
* Fix: JK 32S-layout temperatures: probes 3 and 4 were the app's T4/T5; T3..T5 now appear only when the BMS flags them, as in the JK app.
* Fix: Seplos V3 (BLE) multi-pack setups showed only the first pack's cells, and power-board temperature, short-circuit latch and cell failure alarms did not set `problem`.
* ANT: cell voltages drop the active balancer's error bits (which read as 8 V or more); protections set `problem`; new sensors: balancer temperature, total charged/discharged, protection and status flags, BMS uptime.
* `cell_capacity_estimator`: Home Assistant sensors (and GUI rows) for each cell's capacity, the imbalance at full, and whether the weakest cell or the imbalance limits the pack. A charge or discharge in progress survives a restart.
* The discharge limit (0 %) also fires under load: the lowest cell at 2.75 V or less for 30 s at up to 0.2C.
* ANT (BLE): `tools/ant_settings.py` reads and writes settings registers (capacity, undervoltage protection, shutdown voltage).
* `soh_estimator`: a charge also ends full with only the highest cell at 3.45 V or more, so Qmax and SoH include a pack's imbalance.
* `SoC (batmon)` counts against the usable capacity measured between a charge limit and a discharge limit until there is a Qmax estimate.
* Usable capacity: a span runs between the furthest points past each limit, so a pack that goes deeper after its 0 % still counts in full.
* `soh_estimator`: a rest near empty (every cell below the plateau) anchors after 60 minutes instead of 90.
* ANT (BLE): `tools/ant_settings.py --command save` stores written settings in flash; `--command reset` reboots the BMS.
* SoC gauge error and `SoC (batmon)`: also 0 % at a rest of 10 min or more with the lowest cell at 2.95 V or less, below the end of the OCV curve.
* With `soh_estimator`: a `SoC (batmon)` sensor, set at each SoC gauge check point and counted between them against the Qmax estimate, or `capacity:` until there is one.
* SoC gauge error: also checked, as 100 %, when a charge ends with the highest cell held at 3.45 V or more for 3 min, so packs not balanced at the top get it too.
* `pack_temp_estimator` keeps its estimate across a restart, so `impedance_estimator` on packs with only a MOSFET probe no longer waits another 10 h after each restart.

## [2.35] - 2026-11-19

* Fix: the web GUI showed nothing for a `cell_capacity_estimator` that was already disabled when the add-on started, instead of the reason it is off.
* JK: when a BMS stops sending status on a live link (a JK-B2A20S20P sw 19.31 does this about 5 h into every connection, #391), batmon re-sends the status query once before its no-data watchdog reconnects.

## [2.34] - 2026-11-18

* Fix: the experimental `cell_capacity_estimator` disconnected any BMS it was enabled for: it crashed on the first sample after a restart, and its own failure path raised instead of disabling the estimator.
* `cell_capacity_estimator`: each cell's capacity is now also shown as SoH, a percentage of the device's `capacity:` option.
* The web GUI shows the estimated SoH/Qmax, SoC gauge error, cell resistance and pack temperature when their estimators are on; hover a row for what it rests on.

## [2.33] - 2026-11-18

* Fix: a serial port could stay open for the rest of the process when a cancelled connect finished during shutdown; the reference is now released without the event loop's executor.
* Fix: a backwards clock correction could postpone the no-data-flowing reconnect watchdog and the settings re-send after a discovery; both now measure elapsed time.
* Fix: a backwards clock correction could hold off InfluxDB retries for the length of the step; the retry backoff now measures elapsed time, like the cache and MQTT expiry.
* Fix: group cell and temperature indices follow configured pack order, rather than changing with process hash order or which pack responds first.
* Fix: cancelling a slow serial connection releases the port if its background open succeeds later, preventing leaked references from keeping the shared connection open indefinitely.
* Fix: overlapping shutdown and periodic InfluxDB flushes cannot wait indefinitely for a point already removed by the other flusher.
* Fix: `verbose_log: true` was undone as soon as a later module imported its logger, and was ignored by `_ble` (aiobmsble) devices.
* Fix: system clock corrections cannot prolong cached BMS readings or suppress unchanged MQTT refreshes until the clock catches up; both expiry timers use elapsed time.
* New experimental `cell_capacity_estimator` (off by default): each cell's capacity in Ah with its uncertainty, from the voltage knees at full charge and deep discharge, shown in the web GUI (doc/Cell Capacity.md).
* Qmax/SoH: a current offset the BMS hides at rest (0.2–0.5 A on JK packs) read charge segments high and discharge segments low; it is measured between full charges (from 5 cycles) and removed.

## [2.32] - 2026-11-17

* Fix: stopping during a sampling interval or retry backoff waits at most half a second for that sleep, leaving time for connection cleanup and state saving (#391).
* Fix (`jk`): 32-cell BMSes such as the JK-BD6A32S failed at connect with `num_cells unexpected 32`; the cell count check stopped at 24 (#432).
* Quieter logs: no habluetooth `bleak-retry-connector` warning or per-attempt connection-path line, `normal connect failed` and `Power jump/noise` only with `verbose_log`, and `device not found` names no adapter with `ble_stack: esphome`.

## [2.31] - 2026-11-15

* Fix (`lipower`): ECTIVE AccuBox 120S and other BM X boxes connected but never answered, because the bundled aiobmsble lacks their device IDs `0xBA` and `0x38` (#407).
* A stopping add-on had 3 s before it was killed, possibly before it closed its ESPHome proxy connections, so the next start could be refused (#391); it now gets 20 s.
* Fix: entities Home Assistant had just created could show `unknown` for up to 10 s, because the states resent after discovery were held back as unchanged.
* New diagnostic entities for `keep_alive` links: `Link connects`, `Link age`, and the live `Link RSSI` and `Link TX power` with `ble_stack: bluek` or a nimble-ble-proxy 0.2.5+ (other stacks can't read them).
* Fix: switching off ANT charging over BLE (`ant`) turned back on by itself after a few seconds; batmon now authenticates with the default password before each switch write, on `ant_uart` too.
* Fix: with the web GUI on (default standalone, `gui: true` under HA), cell voltages were read from the BMS every sample, adding Bluetooth/serial traffic; the GUI now shows the voltages read for MQTT.
* Fix: `algorithm: soc` with more than two values silently ignored them, broke every sample or crashed at startup; extra values now log a warning.
* Fix: `algorithm: soc 90% 100%` crashed at startup instead of meaning `soc 90%` as documented.
* Fix (`supervolt`): a failed reconnect crashed with `AttributeError: 'int' object has no attribute 'upper'`; each reading overwrote the BLE address with the frame's address byte.
* Fix (`jbd_uart`): reading the BMS settings failed with a TypeError.
* Fix (`pace_uart`, `basen_uart`): on an RS485 port shared with other packs, their requests could overlap with another pack's; they now take the bus lock like the other wired types.
* A BMS that is out of range no longer holds up the other devices for up to 10 s, and `type: auto` connects once instead of up to three times.
* `soh_estimator`, `impedance_estimator`: saved state no longer carries a code fingerprint, so saved Qmax/SoH segments and Cell Resistance windows are discarded once more and relearned; later updates keep them unless the saved data changes meaning.

## [2.30] - 2026-11-14

* Fix: a `:<n>` suffix on a type without an address (`jk_uart`, `jbd_uart`, `pace_uart`, `basen_uart`) crashed with a TypeError; it is now refused with a clear message.
* New `mqtt_json_topics` option (off by default): each sample, the cell voltages, temperatures and meters also as one JSON object per device under `<alias>/json/` (#204, thanks @coconup).
* New `jk04` type for old JK active balancers (JK04 protocol, e.g. JK-B2A16S, JK-B5A24S), untested on hardware. `jk` now rejects their frames with a hint instead of decoding them as JK02.
* Fix: a standalone or Docker `options.json` without `mqtt_user` crashed at the MQTT connect; an unset user or password now means anonymous (#202, thanks @coconup).
* New wired types `ant_uart` (2021+ ANT boards) and `ant_old_uart` (older boards), 19200 baud, untested on hardware.
* `soh_estimator`: new `SoC gauge error` diagnostic, the BMS's SoC minus what each full charge or rest near empty says. A gauge that never resyncs shows up there (doc/SoC.md).
* `impedance_estimator`, `soh_estimator`: the estimator code moved to `bmslib/estimators/`, which changes the code fingerprint of saved state, so saved Cell Resistance windows and Qmax/SoH segments are discarded once and relearned.

## [2.29] - 2026-11-13

* Fix (`ant`): a BLE fragment ending in byte `0x55` was taken as the frame end, so the whole reply was dropped and the read timed out; frames are now complete by length (#431).
* Fix (`ant`): sub-zero temperatures read as ~65535 °C; probe and MOS temperatures are signed (#431, thanks @yosle for the protocol spec).
* Fix: after a failed connect, the diagnostic scan ran on the default controller, not the configured `adapter:`; the scanner connect no longer starts a second scan, and drops `adapter:` on the ESPHome proxy stack.
* `type: auto`: every connect, subscribe and write now has its own time limit; the overall limit is their sum. The old fixed 133 s could cut probing short. A stalled call ends detection.
* Fix: a cancelled scanner connect left its Bluetooth scan running; the scanner is now stopped in every case.
* `type: auto`: the receive buffer keeps only the newest 4 KiB, so a device flooding notifications during detection can't grow it without bound or slow every reply check.
* `type: auto` now detects the `bm2` and `bm6` car battery monitors, so an Ancel BM200 finds its protocol by itself (#41).
* Doc: the Ancel BM200 reads with `type: bm6`, not `bm2`; `bm2` now suggests `bm6` when no BM2 frame arrives. Thanks @BigDurl (#41).
* Fix (`ble_stack: esphome`): one unreachable proxy held start-up forever, so nothing was polled. Start-up now waits at most 10 s; an offline proxy keeps reconnecting in the background (#430).
* Fix: the 2.28 fix that saves state before an MQTT-watchdog exit almost never ran, because the event-loop check fired first; the final store now runs on that path too (#391).

## [2.28] - 2026-11-01

* Fix: when the MQTT watchdog exited the add-on, energy counters, Qmax/SoH and cell-resistance state could go unsaved, because the main loop rarely reached its final store before the forced exit (#391).

* Doc: to share one Bluetooth proxy between Home Assistant and the add-on, flash nimble-ble-proxy ≥ 0.2.0, which serves several API clients and frees a restarted client's BMS links (#391).

* Fix (`litime`): publish the BMS's own SoC; deriving it from the charge counter, which can run past `capacity`, gave 109 % where the app shows 99 %. An implausible field falls back to the derivation (#428).
* Fix (`daly`): the `0x94` DI/DO flags byte was unpacked signed, so a bit at `0x80` or above (the `0xAA` wired-request fill is reflected into it) raised and left the BMS unavailable (#429, thanks @Vittaly76).
* Fix (`daly`): temperatures above 87 °C decoded negative because probe values were unpacked signed; they are unsigned bytes offset by 40 (#429).
* Fix (`daly`): the cycle counter, cell/temp counts and cell voltages are decoded unsigned, so a pack past 32767 cycles no longer reports a negative count (#429).
* Fix (`daly`): the `0x90` current word is unsigned again, so a discharge above 276.7 A no longer reads as roughly −6000 A; ≤3-cell packs no longer crash on the voltage frame (#429).
* Fix (`daly2`): a module that drops the first request after connecting lost that sampling cycle to an 8 s timeout; the request is now re-sent once (#427).
* Fix (`daly2`): a Modbus exception reply (func|0x80) timed out instead of reporting the exception code.
* Fix (`daly2`): a switch write the BMS rejected no longer echoes the requested state to Home Assistant; the next sample publishes the register state.
* Fix (`soh_estimator`): a set SOC or JK capacity write from batmon moved the charge counter unseen, so a restart soon after could keep a Qmax segment with charge missing. Saved Qmax history restarts once.

## [2.27] - 2026-10-28

* Fix (JK settings): on firmware without Cell RCV/RFV (HW 11A, FW 11.54), read as 0 V, every SOC 100% write was rejected. Writes to RCV/RFV themselves are now refused instead of locking all writes (#426).
* `impedance_estimator`: Cell Resistance is now normalised to 25 °C (−2.5 %/°C) by a BMS probe or the warmed-up `pack_temp_estimator`; MOSFET-only packs get none. Saved windows are discarded once.
* Fix: the web GUI still started under Home Assistant in 2.26 (unreachable, as its ingress panel was removed), because the add-on's default options set `gui: true` (#425).
* Fix (`jk`): disconnecting an already dropped link crashed the add-on's shutdown and skipped the base disconnect and saving the final state (#391).
* Doc: an ESPHome proxy serves BLE to one API client only; one shared with Home Assistant silently stops all BMS on it after an HA reconnect (#391).

## [2.26] - 2026-10-23

* New wired type `jbd_hv_uart` for JBD / LWS high-voltage BMSes (up to 200 cells) on RS485. Decoded from the reporter's captures and checked against the vendor tool's export (#424).
* Wired BMSes can use a network serial server: `adapter: tcp://host:port` (or `rfc2217://`). Before, the URL was cut at its last colon and `8880` opened as a file (#422).
* Fix (wired): a port that failed to open at start (adapter unplugged, gateway down) was never reopened after a later dropout; only a restart helped (#422).
* The unfinished web GUI is off under Home Assistant again: its ingress panel only answered 403 `direct access disabled`. Opt in with `gui: true` (#425).
* Fix (`jbd`): a switch command queued with `keep_alive: false` waited a full sample period after one lost status reply. The read is now retried once (#423, thanks @tednv).
* JK BLE (fw ≥ 11): `jk_settings: true` shows the BMS settings (protection voltages, currents, temperatures, switches) in Home Assistant as diagnostic entities (doc/JK-Settings.md, #420, thanks @sayezz).
* JK BLE: per-device `settings_write` makes JK settings changeable from Home Assistant, with range and cross-field checks, backup, read-back verification and an audit log (doc/JK-Settings.md, #421, thanks @sayezz).
* Fix: switches and set SOC stopped reacting after an MQTT broker restart, because their command subscriptions were lost. They are now re-subscribed (#420).
* Fix (`jk`): a switch or set-SOC command sent right after a settings read could be acknowledged by the BMS and then ignored. It waits 1 s after the read (#421).

## [2.25] - 2026-10-17

* Fix (`_ble` types): only the mean of the BMS's temperature probes was published. Now every probe has its own `temperatures/<n>`, and the MOSFET probe is `mosfet_status/temperature` (#417).
* New wired type `felicity_uart` for Felicity 48 V packs: the BLE `felicity` needs bonding and loses the link to scan contention. Voltronic protocol, decoded against captures only (#415).
* `jbd` switches now write inside factory mode, keep the other MOSFET's state and read the result back. This re-enabled charging after an undervoltage cut-off (#418, thanks @tednv).
* Fix: a refused algorithm switch write (e.g. held by a BMS protection) no longer drops the sample.
* `jbd` publishes its identity and settings registers under `jbd/` (read once per start, factory mode left without saving) (#418).
* New device options `display_name` and `temperature_names` rename the HA device and temperature probes; topics and unique IDs stay (#418).
* Fix (`soh_estimator`): a withdrawn Qmax/SoH was cleared by one MQTT publish; a failed one or a Home Assistant restart brought the old value back. Now retried and repeated hourly.
* Experimental `soh_estimator` can now publish: a charge end (CV tail or BMS cut, every cell at 3.40 V, a probe at 15 °C or more) anchors SoC 100 % (doc/SoH.md).
* `soh_estimator` with `capacity:` set now fetches cell voltages every 10 s while charging. Qmax reads up to a few % low when the charger's absorption voltage is low.
* Fix (`soh_estimator`): a BMS counter stopped just before a shutdown passed the restart check (49 Ah published for 98). Segments across a restart now wait until the counter moves again.

## [2.24] - 2026-10-06

* Fix: 2.23's `daly` connect could fail every time on a module that drops the first request after connecting, because the learned address was asked once; now it is retried (#416).
* Fix (`soh_estimator`): a restart with the BMS's counter held at its full end could still pass with a whole-number SoC. The stop rule now also checks the reported SoC.
* Fix (`soh_estimator`): saved segments survived a change of `capacity:`, so a replaced 100 Ah pack showed SoH 34.8 % of the new 280 Ah one. Such state is now discarded.
* Fix (`soh_estimator`): garbled frames around a caught current glitch were counted (101–109 Ah for 97.5). Now the 5 readings either side must agree with their level (doc/SoH.md).
* Fix (`soh_estimator`): a second current glitch before the first one's 5 neighbours were in was never judged (107 Ah published for 97.5). It now ends the segment.
* `soh_estimator`: `capacity:` is one pack's nameplate; a bank's capacity there passed (SoH 48.8 %). Nothing is published now when it differs over 1.25× from the BMS's capacity (24-hour median).
* Experimental estimators: saved state was kept after changes to code the fingerprint missed (closures, function attributes, module/class lists or dicts, BmsSample's SoC derivation). The fingerprint now covers them.
* `impedance_estimator`: the first start after updating from 2.23 discards its saved state once (the code fingerprint changed), so the warm-up starts again.
* Fix (`soh_estimator`): a published Qmax/SoH stayed in Home Assistant for up to a year after it stopped being valid (corrected `capacity:`, mismatch, estimator disabled). It is now cleared to unknown.
* Fix (`soh_estimator`): a BMS counter stopped before a restart went unnoticed when ±22 A netted to zero (49 Ah published for 98). It now counts the charge moved either way.

## [2.23] - 2026-10-05

* Fix: 2.22's `daly` host-address fallback could stick on `0x40` for a module answering only `0x80`. `daly` now settles layout and address on connect; `daly_uart` no longer logs address switches (#416).

## [2.22] - 2026-10-05

* Experimental `impedance_estimator` (off by default): publishes per-cell resistance of LiFePO4 packs as a `Cell Resistance` sensor in mΩ; small packs may never draw the current steps it needs (doc/Cell Resistance.md).
* The cell resistance estimator saves its state per BMS (`impedance_<name>.json`), so a restart keeps the collected windows instead of starting the warm-up again.
* Experimental `soh_estimator` (off by default): `Qmax (est.)` and `SoH (est.)` from long rests and the charge counted between them. Needs the per-device nameplate `capacity:`; publishes nothing yet (doc/SoH.md).
* Experimental `pack_temp_estimator` (off by default): a `Pack Temp (RC est.)` sensor estimating cell temperature from the MOSFET temperature and optional room/outdoor MQTT topics, for BMSes reporting only MOSFET temperature.
* New wired type `braunpwr_uart` for BraunPWR packs with the KS48100 rack BMS, whose FC41D module keeps dropping BLE: a USB-TTL adapter on the module's header (9600 baud) instead (#403).
* New `type: auto` for Bluetooth devices: batmon asks which protocol it speaks (`daly`, `daly2`, `jbd`, `jk`, `ant`) with read-only requests and logs the `type:` to set (#416).
* Fix: `daly` never connected to modules that refuse an empty write on `fff2` (GATT error 258). It keeps that layout and, until the first reply, alternates host address `0x80`/`0x40` (#416).
* Fix: `snoop` probing wrote into SIG characteristics, so via an ESPHome proxy a Daly module took the probe frame as its new name. It now probes vendor characteristics only (#416).
* `daly2` timeouts now say to try `type: daly`: Daly modules that speak the classic `A5` protocol have the same `fff0` GATT layout and silently ignore Modbus requests (#416).
* Fix: telemetry uploaded either a device's pack samples or its cell voltages, rarely both, because the two shared one 15 s slot. Each now has its own.

## [2.21] - 2026-09-23

* New `ble_request_timeout`: how long an aiobmsble (`_ble`) device gets to answer one request, default 5 s. Raise it for a pack that times out in `_await_msg` (#415).
* `pin:` now works for the aiobmsble types (`felicity`, `daly_ble`, ...): it was dropped, so packs serving GATT only to bonded centrals never connected; batmon now bonds via BlueZ (#415).
* A syntax error in `options.json` now stops batmon, quoting file, line and column, instead of a warning and a misleading `No such file or directory: 'options.json'` (#414).
* A top-level `adapter:` is no longer silently ignored: it is now the default for every device that doesn't set its own, and the log names devices that inherited it (#414).
* Add `offgridtec` (legacy Offgridtec OGT-12200 / Topband): voltage, current, SOC, cycles, temperature, cell voltages and alarm bits. Decoder and fixtures contributed by @travel-and-cache (#413).
* Fix (`bm6`): the Battery Guard variant answers an empty `d155 07 ff …` sentinel unless the realtime request precedes the FFE4 subscribe; batmon now switches ordering. Thanks @travel-and-cache (#412).
* Android app for JK: `/jk.html` talks to a JK BMS directly from Chrome on Android over Web Bluetooth, no add-on or MQTT. See doc/GUI.md for the secure context Chrome needs.
* New built-in read-only web GUI showing every pack, its BMS data and group topology: an ingress panel in Home Assistant, `http://<host>:8099/` standalone. See doc/GUI.md and doc/options.json.gui-demo.
* New `type: group_serial` for battery strings wired in series, alongside `group_parallel`. Voltage sums; charge/capacity/SOC/SOH come from the pack with the least remaining charge. See doc/Groups.md.
* A group no longer publishes a partial sum: it could emit plausible but wrong totals while a member was still connecting. It now waits for every member.
* A group now reports its members' alarms: it hid a failure any of its BMSes was flagging. Group devices gain a `problem` binary sensor; unknown stays unknown, not "no problem".
* Fix: with `watchdog: true` and no MQTT broker configured, batmon killed itself a few minutes after start, because nothing was ever published. The watchdog now only applies with a broker.
* Fix: sampling groups after their members never took effect, so a `group_parallel` could be sampled before its members and waste the cycle raising `GroupNotReady`.

* `bm6`/`bm2`: write the realtime request with `response=True` and clear an orphan subscription first. Thanks @travel-and-cache, who confirmed a BM6 / intAct Battery Guard on BlueZ 5.86 (#408, #160).
* Fix (`ble_stack: bumble`): every aiobmsble BMS was skipped as `Unknown device type`, because the bundled `bleak_retry_connector` shim lacked names aiobmsble >= 0.25 imports. Same bug as #385 (#407).
* `ble_stack: bluek`: a dropped BLE link now logs `link lost (…)` with the kernel's reason, e.g. `Connection timed out`, instead of a later causeless `TX BLE request error` (#403).

## [2.20] - 2026-09-03

* New wired types: `jbd_uart` (RS485), `jk_pb_uart` (JK-PB, RS485), `seplos_uart` (Seplos V2, RS485), `renogy_uart` (Modbus RTU). Bus address via `type: <name>:<addr>`. Tested against reference frames only.
* `set SOC` number entity to correct a drifted SOC gauge from HA. Daly: command 0x21. JK firmware >= 11: register 0x6E. Untested on hardware (#144).
* Add `bm2` (Quicklynks BM2, Ancel BM200): voltage and SOC from the AES-encrypted pushed frames. Untested on hardware (#41).
* Add `bm6` car battery monitor: voltage, temperature, SOC and charging/low-voltage state over its AES-encrypted protocol. Untested on hardware (#160).
* JBD: newer firmware (Liontron etc.) only answers after passkey pairing; `pin:` now works for `type: jbd` (#217).
* MQTT discovery: `state_class` on capacity, remaining charge, throughput and the meters, so HA keeps long-term statistics for them (#232).
* MQTT: a refused login is reported once as `refused the connection: Not authorized` instead of endless `publish failed: 4` and a watchdog exit (#269).

## [2.19] - 2026-09-03

* JBD: report which cells the balancer is bleeding, as a `balancing` binary sensor and a `balancing cells` list (e.g. `1,5,18`) (#283).
* Fix (JBD): a basic-info frame whose NTC count byte overruns the payload is rejected instead of creating hundreds of phantom -273 °C temperature sensors in HA (#321).
* `type: snoop`: add the `ej` probe family (E&J Technology `:`…`~` ASCII framing, incl. the Fogstar Drift app's poll) and fingerprint its replies (#351).
* Telemetry: `doc/Telemetry.md` states it is on by default, what is sent and how to opt out. Uploads prefer HTTPS and fall back to plain HTTP with a warning (#379).
* Fix (JK): a status frame missing a BLE packet (busy ESPHome proxy) could publish values like 1,216,000 V, 107 kA and SOC 0%. Such frames are now rejected (#391).
* `ble_stack: esphome`: a fresh 2.17 build failed every connect through ESPHome proxies (habluetooth held at 6.1.0). Packages now pinned together; the connect fix awaits the reporter's confirmation (#401).
* New optional `reconnect_interval_minutes`: drop each `keep_alive` BLE link every N minutes so the next connect re-picks the ESPHome proxy; otherwise a device stays on the first. Off by default (#406).
* `concurrent_sampling`: a device that keeps failing now backs off up to 10 min (was 60 s), so its retries stop starving healthy neighbours on the same ESPHome proxy (#405).
* Fix: a BMS failing every cycle for ~5 days crashed its fetch loop with `OverflowError` from the `1.1 ** n` error backoff; the exponent is now clamped.

## [2.18] - 2026-09-01

* Fix (`ble_stack: bluek`): endless `[Errno 16] Resource busy`, reported as `device not found`, when bluetoothd held the device's ATT channel. bluek now drops that link before retrying (#403).

## [2.17] - 2026-08-24

* Bundled aiobmsble updated 0.25.0 → 0.27.0: fixes a permanent bogus Seplos v2 `problem_code` (#400, aiobmsble#98/#240), adds the `pwrboozt_bms` type and a TDT firmware-v1.1 current/charge fix.

## [2.16] - 2026-08-19

* Several Daly can share one RS485 bus: same `adapter:`, a board number each (`type: daly_uart:1`, `daly_uart:2`, …). Duplicate board numbers and mixed baud rates are rejected (#398).
* Fix: every wired BMS reply (`daly_uart`, `jk_uart`, `pace_uart`, `basen_uart`) arrived a full command timeout late (12 s for Daly) when the event loop was idle. BLE was unaffected.
* Fix: `daly_uart`'s 20 ms inter-command gap was taken before acquiring the bus, so with several units on one bus there was no gap at all (#398).
* Serial reader threads now stop on shutdown instead of holding the port open.
* Fix: a BMS whose connect was interrupted after the link came up reported `num_cells not set` and no cell voltages every cycle until restart, with `keep_alive` (#391).
* Fix: a lower-case `address:` never connected through an ESPHome proxy, failing with a misleading `No backend with an available connection slot` or `BleakDeviceNotFoundError`. Only `ble_stack: esphome` was affected (#399).
* Fix: a `group_parallel` referencing members by lower-case MAC aborted the add-on at start-up. Members now match a name exactly or an address case-insensitively (#399).
* Anonymous telemetry still hashes the address as written in the config, not the canonicalized form, so a device's telemetry identity does not move at this upgrade (#399).
* With `ble_stack: esphome`, `adapter:` is no longer reported as used (habluetooth picks a proxy per connection), and start-up discovery scans once instead of once per adapter (#391).
* With `ble_stack: esphome`, start-up no longer prints `BluetoothManager: does not implement _discover_service_info …`, which read like a fault but is harmless (#399).
* New `bt_power_cycle_on_error` (off by default): power-cycles the Bluetooth controller when reconnecting a BMS keeps failing (e.g. `Operation already in progress`). At most every 10 minutes; drops all BLE connections (#392).
* `tdt_nocrc`: a TDT/XiaoXiang variant accepting frames with a wrong firmware CRC, shipping since 2.14. Its invalid-CRC warning is now logged once per device, not per connection (#394).
* Docs: Daly RS485 wiring that works (XH 5-pin: 1 = B−, 2 = A+, 3 = GND — GND is required), and UART/Bluetooth port sharing differs per Daly (#398).

## [2.15] - 2026-08-11

* Fix: `daly_uart` addressed RS485 board 1 unconditionally, so a Daly whose board number was changed from the factory default answered nothing at all. Set it with `type: daly_uart:2` (#398).
* Fix: wired Daly requests went unanswered because their unused payload was padded with `0x00`; they now use `0xAA` like dbus-serialbattery, plus a 20 ms gap between commands (#398).
* A wired timeout now reports raw bytes received, separating a dead link from a mis-framed one. New `tools/daly_serial_probe.py` finds which settings a BMS answers (#398).
* Fix: a wired BMS stayed dark until add-on restart if its serial reader thread died (e.g. a USB adapter re-enumerating). It now logs, and restarts on the next reconnect.
* Fix: a bad option for one device (e.g. `daly_uart:0`) aborted the whole add-on before any battery started. Such a device is now skipped with an error.
* Fix: Daly MOSFET switch writes always used the BLE address byte, so charge/discharge toggles were ignored over UART/RS485.

## [2.14] - 2026-08-08

* Fix: the add-on appeared to hang for minutes after a failed BLE subscribe, reading every characteristic at 30 s each over an ESPHome proxy. Reads are now capped (#391).
* Install failing with `Could not find a version that satisfies the requirement bleak==2.0.0` means python < 3.10 or unreachable PyPI; the build now checks both (#397).
* Fix: `daly_uart` got no response over RS485 (`got 0/1 responses`): the serial transport ignored per-model framing. Same bug affected `basen_uart` and `pace_uart` (#398, #396).

## [2.13] - 2026-07-29

* MQTT discovery now sets `state_class: measurement` on temperature (`temperatures_1..N`) and cell-voltage sensors, so HA keeps long-term statistics for them (#395).
* `bt_diagnostics` with `ble_stack: esphome` now names the registered proxy scanners instead of the host's hci adapters, and no longer passes `adapter:` to the proxy scanner (#391).

## [2.12] - 2026-07-29

* Fix: the watchdog's error counter never reset during serial sampling (the default), so errors eventually stalled both BMS a minute each and sampling aborted at 200 (#391).

## [2.11] - 2026-07-28

* Fix: the retry backoff from 2.10 was only cleared by a good sample, so a BMS failing `fetch_voltages` kept its not-found streak. It now clears on connect (#391).


## [2.10] - 2026-07-28

* Fix: the device-not-found retry backoff escalated on polling cadence, not failures, so an unreachable BMS dropped to one retry per 5 minutes after 3 failed connects (#391).


## [2.09] - 2026-07-26

* `sok` now routes to the aiobmsble `abc_bms` decoder; fixes `timeout waiting for 193` on current SOK/ABC firmware (#390, #222, #178). Old native driver stays as `sok_legacy`.
* Fix: JK `set_switch` never awaited `has_float_charger()`, so `float_charge` was offered on every model and each switch write leaked a RuntimeWarning (#391).
* JK: the junk-byte and CRC-failure log lines now name the BMS, so two JK devices can be told apart (#391).
* `telemetry` is now a documented add-on option (default on). Set `telemetry: false` to opt out of anonymous sample uploads.


## [2.08] - 2026-07-19

* Add `pace_uart` for PACE BMS over RS232/RS485 — SOK, SunGoldPower, Sunsynk and other PACE rebrands (#276).
* Add `basen_uart` for Basen BMS over RS232/RS485.
* Add `basen` for Basen BMS over BLE.
* Fix: serial BMS (`pace_uart`, `daly_uart`, `jk_uart`) stacked a duplicate notify callback on every reconnect, corrupting frame reassembly.
* `pace_uart`: reject responses with a bad return code or mismatched address/CID.
* Fix: algorithms crashed on a JK BMS reporting `balance`/`float_charge` switches (#234).
* Fix: temperature sensors flickered to "unavailable" every ~20–30s (#207).
* Fix: a BMS without temperatures (e.g. SOK) crashed HA discovery publish (`len(None)`).
* bluek → `60d1c77`: fix a JK MTU stray-`0x03` crash-loop in service discovery (#386).


## [2.07] - 2026-07-18

* Removed per-device `ble_stack` (2.05 Approach A): it forced global `bleak`, whose pairing pre-step lacks `bluek`/`bumble` and crash-looped those devices. Use `ble_stack: bluek` globally (#386).


## [2.06] - 2026-07-17

* Fix: aiobmsble BMS wedged on `NotPermitted: Notify acquired` after a dropped keep-alive, failing every reconnect until restart. Now disconnects the stale instance first (#384).


## [2.05] - 2026-07-15

* Per-device `ble_stack`: override the global stack per device for mixed setups — only when global is `bleak`; `esphome`/aiobmsble stay global (#385).
* bluek → `bd9070d`: answer a peripheral that server-initiates the ATT MTU exchange (JK failed with `unexpected ATT opcode 0x02`) (#385)
* bluek `bleak_retry_connector` shim: add missing symbols so aiobmsble BMS (Daly `daly_ble`) load on bluek instead of "Unknown device type" (#385)


## [2.04] - 2026-07-13

* Standalone Docker: prebuilt multi-arch images at `ghcr.io/fl4p/batmon-ha` + a Helm chart in `charts/batmon-ha`. See [doc/Docker.md](doc/Docker.md) (#120)
* `addon_main.sh` no longer needs bashio, so `ble_stack` (`bumble`/`bluek`/`esphome`) works outside Home Assistant
* Fix: `MQTT_HOST`/`MQTT_PORT`/`MQTT_USER`/`MQTT_PASSWORD` from the environment no longer overwritten with empty strings when no Supervisor MQTT service is present
* Fix: an `options.json` without `ble_stack` now defaults to `bleak` instead of skipping the pairing pre-step
* `docker stop` now terminates batmon promptly (entrypoint `exec`s python)
* Add `.dockerignore` so a local `docker build` no longer bakes `options.json` credentials into the image
* JK BLE: resync framing on the header instead of clearing the buffer, fixing `timeout waiting 2/3` / `crc check failed` after reconnect (#377, #370).
* All BMS: estimated time remaining (`bms/runtime`) from remaining capacity / smoothed discharge current (#381)
* Fix: skip BLE discovery and `bt_diagnostics` for serial devices (`address: serial`) (#380)
* Fix: keep `bleak` at 2.x — `aiobmsble` (dep `bleak>=3.0.2`) silently upgraded it, overriding the `bleak==2.0.0` pin for #275. Install `aiobmsble==0.25.0` with `--no-deps` (#383)


## [2.03] - 2026-06-25

* Daly v2: fix MOSFET switch control — write regs `0x00A5` (charge) / `0x00A6` (discharge), confirmed by official-app HCI snoop; no password write needed (#356)


## [2.02] - 2026-06-23

* `type: snoop`: fingerprint incoming notifications against known protocol framing and suggest a `type:` (#375)


## [2.01] - 2026-06-23

* Daly v2: switch write that gets no echo logs a warning instead of blocking the mqtt queue 8s (#356)


## [2.00] - 2026-06-23

* Daly v2: cell voltages, MOSFET switch control, and correct charge/discharge MOSFET state (#356)


## [1.99] - 2026-06-23

* Daly v2 (`daly2`, Modbus-over-BLE): the I/O path was a stub that never sent the request. Adds CRC-16 framing, notification reassembly, and a `fff1/fff2`→`ff01/ff02` UUID fallback (#356).
* SOC sensor: add `state_class: measurement` so HA records long-term statistics and it shows in the energy dashboard's battery-level selector (#374).


## [1.98] - 2026-06-08

* JK: throttle the per-packet `crc check failed` log when the UART carries junk (e.g. JK-PB firmware flooding `AT\r\n`, #370) — one line per 30s instead of an ERROR per packet.
* Add `uart: true` to the manifest so wired BMSes (`address: serial`, e.g. `jk_uart`/`daly_uart`) work — host serial devices are now mapped in; `privileged:` alone never exposed them (#22, #225).
* Keep `publish_period`/`expire_values_after` as visible required fields again — under the collapsed "unused optional" section the HA frontend silently dropped edits on save (#225)


## [1.97] - 2026-05-26

* Add `translations/{en,de,es}.yaml` in English, German and Spanish
* Add `snoop` BMS to explore unknown types — passive read-out or active probe writes via a `:families` suffix on `type:` (e.g. `type: snoop:jbd,jk,daly`); see [doc/SNOOP.md](doc/SNOOP.md).
* Add `noname_modbus` for generic Chinese BMSes that speak Modbus RTU over the Nordic UART Service (#131) — needs verification with a real device
* Restore multi-arch Docker builds (aarch64/amd64/armhf/armv7/i386) — re-add `ARG BUILD_FROM` consumed by `build.yaml`, which 1.96 had dropped (#365)
* JK: restore sub-1% SOC precision lost in 1.95 by recomputing from `charge / aged_capacity`, keeping 1.95's `capacity` fix for aged 11.x packs (#369)


## [1.96] - 2026-05-26

* Add `esphome` BLE backend for [ESPHome Bluetooth Proxy](https://esphome.io/components/bluetooth_proxy.html) devices — see README *BLE Stack*. Incompatible with ANT BMS.
* Fix HA discovery topics when device alias contains `/` (#366)
* Throttle telemetry writes to 15s and suffix InfluxDB measurement with address hash
* InfluxDB: flush in a background task to avoid stalling the sample loop


## [1.95] - 2026-05-25

* Fix crash when   active balancers/meters report no `battery_level`/`current` (EK-24S4EB #357, CW20 #338)
* Fix `UnicodeDecodeError` crash on JK BMS device info with non-UTF8 bytes (#349)
* Harden ANT BMS device-info decode against non-UTF8 bytes
* DALY: support newer firmware GATT layout (service 0000ff00, ff01/ff02) (#356)
* JK: read pack capacity from settings frame, not BMS-aged value (#365)
* CW20: fix against `aiobmsble` 0.23
* Expose `soh` and `aged_capacity` (JK, ANT, Supervolt)
* Fix `*_ble` current/power sign (charge/discharge meters were swapped)
* Rename `cycle_capacity` → `total_charge_throughput`
* Document the three BLE stacks (`bleak` / `bumble` / `bluek`) in the README
* Add pack-temperature RC pipeline (estimate pack temp from cell + ambient)
* Add `bt_diagnostics` BLE health snapshot
* Collapse multi-page asyncio tracebacks on BLE errors into a one-line cause chain (#367)
* Pin `bluek` to a known-good commit


## [1.93] - 2026-05-22

* Fixd Dockerfile BUILD_ARGS
* Add new bluetooth backend `bumble` for exclusive adapter access (use a dedicated ble adapter)
* Add new bluetooth backend `bluek` for direct BlueZ access (Linux only, bypass DBus)
* Reverted connection logic back to v1.90 (most stable)

## [1.92] - 2025-11-28

* Connecting logic using shared scanner
* Rename meters sensor names
* Changed order of options schema so BMS alias is now visible in visual editor
* Show RSSI during ble scanﬂ

## [1.91] - 2025-11-20

* `aioblebms` v0.12
* fix numeric precision
* implement shared scanners and connect lock
* bleak v1.1.1
* Add Atorch CW20
* strip whitespaces from device addresses
* reduce logging verbosity
* lazy imports of bms specific code

## [1.90] - 2025-10-14

* fix `mqtt_util` import

## [1.89] - 2025-10-01

* fix `NoneType doesn't define round method`

## [1.88] - 2025-09-30

* Add litime BMS (thanks @KOSSOII)
* Fix temperature reading on first sample
* Fix: add `adapter` to options schema

## [1.87] - 2025-09-23

* Fix PSK (pin) pairing (victron)

## [1.86] - 2025-09-16

* Fix display precision in HA (you might need to remove the device from MQTT integration and restart batmon)

## [1.85] - 2025-09-08

* Fix `'BleakClient' object has no attribute 'get_services'`
* Fix `MQTT_HOST: unbound variable` (https://github.com/fl4p/batmon-ha/issues/314)

## [1.84] - 2025-09-04

* Upgrade Bleak version 1.1.0
* Fix MQTT port not being queried from Supervisor API
* Fix cell voltages for BMS connected through BMS_BLE
* Fix add-on startup with older versions of `bashio` (https://github.com/fl4p/batmon-ha/issues/296)
* JK: increase timeout to 12 seconds
* JK: fix char specifier for newer version (https://github.com/fl4p/batmon-ha/issues/310)
* Add exponential wait on sampling error

## [1.83] - 2025-08-30

* Fix supervolt characteristic specifiers
* JK-PB2A16S20: add float_charge switch
* Add wrapper for ([BMS_BLE-HA](https://github.com/patman15/BMS_BLE-HA) wrapper) to enable support for Seplos, CBT BMS
  and many more
* Ignore influxdb setup error
* Ignore pip return code when installing special pairing version of bleak
* Fix add-on start-up bashio script if supervisor API is not reachable
* Improved logging output on BLE connection issues
* Pin python to version 3.12 in Dockerfile

## [1.82] - 2025-02-03

* Rollback bleak version to 0.20.2 (https://github.com/fl4p/batmon-ha/issues/275)
* Fix JK frame version detection
* Supervolt: add char UUIDs for newer version

## [1.81] - 2025-02-02

* Create separate venv with a modified bleak version for pairing.
  Speeds up start-up and doesn't break with lost internet connection
* Pin bleak version to  `0.22.3`
* Remove `install_newer_bleak` version
* Capture fetch_voltage errors and re-connect
* Add `jk_24s` and `jk_32s` BMS types to explicitly set the JK version (disable auto-detect)
* Add `daly2` type

## [1.80] - 2024-12-28

* Fix JK firmware detection (merge #267)

## [1.79] - 2024-12-09

* Fix #259 OverflowError
* pin paho version 2.1
* fix daly2 @patman15
* changed jk frame version detection

## [1.78] - 2024-02-18

* Fix `NameError: name 'logger' is not defined`

## [1.77] - 2024-02-16

* Fix meter rounding (https://github.com/fl4p/batmon-ha/issues/169)
* Fix paho 2.0 compatibility (https://github.com/fl4p/batmon-ha/issues/195)
* JK add temperature sensor 3 and 4

## [1.76] - 2024-01-17

* Add JK Balance switch
* allow forward slash `/` in mqtt topic prefix

## [1.75] - 2023-12-16

* fix HA install error (https://github.com/fl4p/batmon-ha/issues/175)
* fix meter expiry
* optimized sampling schedule
* add temperature noise filter

## [1.74] - 2023-11-26

* Add Daly checksum verification (https://github.com/fl4p/batmon-ha/issues/158)
* Fix daly bms num_responses (https://github.com/fl4p/batmon-ha/issues/163)
* Ignore voltage fetch errors and continue (https://github.com/fl4p/batmon-ha/issues/163)
* Fix JK 11.x FW mos temp zero (https://github.com/fl4p/batmon-ha/issues/157)
* Copy meter states file before write
* JK fix bouncing switches
* Reduce log verbosity
* Reduce temp fetch and meter publish interval
* Cleanup error handling
* Continue on errors with pip in install_bleak
* InfluxDB add GZIP compression

## [1.73] - 2023-11-10

this is a rather big update. I've set version num to 1.0, so it looks more tidy.

* add manufacturer to device info
* start scanner if device not discovered
* influxdb publish meters
* add additional watchdog thread (to detect event loop issues)
* incr meter integral recovery time to 10 minutes
* add unit tests
* futures pool add  `acquire_timeout`
* BmsSample rename `num` to `num_samples` (breaking change)
* JK capture timestamps
* daly assert soc range (https://github.com/fl4p/batmon-ha/issues/158)
* import mqtt credentials from hassio service
* fix soc group bms (https://github.com/fl4p/batmon-ha/issues/155)
* sample expiry fix
* fix uptime (https://github.com/fl4p/batmon-ha/issues/157)
* fix temperature sensor discovery
* fix JK switches
* fix ANT switches
* victron fixes
* soc algo fix and assert thresholds

## [0.0.72] - 2023-10-19

* Fix JK BLE characteristic handles
* Remove `influxdb` requirement and install if needed
* Fix SoC for groups
* Implement down-sampler (mean)
* Initial device fetch in random order
* Fix victron sampling, add timestamp

## [0.0.71] - 2023-10-04

* Add SOK Bms (initial work by @mdshw5)
* Fix battery groups with missing temperature values
* Daly enumerate services
* Add `influxdb` dependency
* Implement calibration for Soc Algorithm
* fix `MQTT entity name starts with the device name` (#142)

## [0.0.70] - 2023-09-20

* Fix Supvervolt voltages
* Add suppport for Supervolt BMS sending chunked strings
* Try to fetch BMS device info first (for debugging)

## [0.0.69] - 2023-09-02

* Add restart loop to prevent batmon from stopping (#127)
* Fix ANT BMS cell voltages
* Add watchdog timer
* Add InfluxDB sink (undocumented)
* Fix `add_parallel` with empty temperatures

## [0.0.68] - 2023-08-22

* Add ANT BMS switches (untested)
* Fix `current_calibration_factor` and energy dashboard meters
* Fix mqtt names (#126)

## [0.0.67] - 2023-08-22

* Add ANT BMS
* Add Supervolt BMS
* offset cell min_index max_index by +1
* MQTT: Hide empty / nan fields
* Allow nan SoC
* Minor fixes

## [0.0.64] - 2023-07-24

* fix `JSON result was not a dictionary` (remove `json_attributes_topic`)
* Add `current_calibration`
* Daly BMS: Fix bug on timeout

## [0.0.63] - 2023-05-09

* Add option `bt_power_cycle` to power cycle the Bluetooth hardware on start-up
* Add info about bleak version and BMS device info on failures
* Fix `InvalidStateError`
* Fix `adapter` setting being ignored
* Strip spaces from BMS name for MQTT topics
* Parse port number from MQTT host

## [0.0.62] - 2023-04-22

Due to a mistake with git branching, I pushed this update multiple times (v0.0.60, v0.0.61).

* Add `num_cycles`
* Add cell voltage statistics `min`, `max`, `delta`, `average`, `median`, `min_i`, `max_i`
* Add Algorithms feature (experimental) [doc](https://github.com/fl4p/batmon-ha/blob/master/doc/Algorithms.md)
* Add BMS Groups (experimental) [doc](https://github.com/fl4p/batmon-ha/blob/master/doc/Groups.md)

* Increase JBD timeout
* Fix mqtt topic names (remove whitespaces)
* Fix initializing meter states
* Fix JK charge/discharge switches
* Fix JK `Multiple Characteristics with this UUID` error [#83](https://github.com/fl4p/batmon-ha/issues/83)
* Fix `bleak.exc.BleakError: Not connected` [#85](https://github.com/fl4p/batmon-ha/issues/85)

## [0.0.57] - 2023-04-07

* Fix JBD charge/discharge switch
* Change warning if meter states file not found

## [0.0.56] - 2023-04-01

- Add apparmor.txt @MariusHerget
- Fix pin pairing (Victron SmartShunt)
- Fix circular import

## [0.0.54] - 2023-03-06

- Fix main loop exception handling and possible watchdog issue
- Change Daly connecting code to use BT scanner
- Add HA Energy Dashboard support
- Add `adapter` option to choose the BT hardware adapter

## [0.0.53] - 2023-03-06

### Added

- Victron SmartShunt GATT notify
- Add dummy JBD device for testing
- Timestamps in logs
- Total cycle meter

### Changed

- Fix Daly bug
- Fix Victron SmartShunt pairing
- Fix meters
- Fix JK connection bug
- Device name now includes alias

## [0.0.52] - 2023-03-01

### Added

- Add support for JK 11.x firmware
- Add dummy JBD device for testing

### Changed

- Fix JBD unsigned values (negative capacity)

## [0.0.51] - 2023-02-25

### Added

- Add dummy JK device for testing
- Add Daly num_cycles

### Changed

- Fix debug log on error
- Fix BLE discovery with empty device names
- Fix JK soc issue (now using SoC the BMS provides instead of computing it)

## [0.0.50] - 2023-02-03

### Added

- Option `expire_values_after`
- Option `publish_period`
- Log BMS debug data on failure
- Energy meters using trapezoidal power integrators

### Changed

- Serially install apk packages for error tracking
- Switch states have now class `power`
- fix `float division by zero`
- Dummy BMS now reports AC current
- Fix spinning loop in `background_loop` causing high CPU usage

## [0.0.46] - 2022-11-04

### Added

* Add charge/discharge switches for JK, JBD and Daly
* Add watchdog option (disable to prevent program exit on too many errors)
* Add dummy BMS for testing
* Add JK BMS uptime readout

## [0.0.45] - 2022-09-20

### Changed

- Sensor value now use availability status so status expires when BMS is not available
- Fix zero negative current
- Set Keep alive and invert_current default value to true
- Fix Daly zero SoC issue
- Fix JK current direction
- Add `fetch_device_info`
- Add Icons for some sensors
- Fix MQTT connection timeout

## [0.0.44] - 2022-09-06

### Changed

- JK protocol fix
- Daly fix `Characteristic with UUID 17 could not be found`

## [0.0.39] - 2022-08-21

### Changed

- Fix number rounding
- JK try simple connect before scanning
- Periodically send MQTT sensor discovery messages

### Added

- Add capacity sensor

## [0.0.37] - 2022-08-18

### Added

- Added user option `invert_current` to change the direction of battery current

### Changed

- Fixed `already waiting` error
- Increase max_errors before exit to 40

## [0.0.36] - 2022-08-08

### Added

- Support for multiple BMS
- Added cycle_capacity

### Changed

- Changed options schema for MAC addresses. You need to re-enter all addresses after the update. The new schema allows
  adding multiple BMS of the same type.
- JK use nominal capacity instead of user-set capacity

## [0.0.28] - 2022-08-06

### Added

- Support for JK-BMS (Jikong) using JK02 protocol
