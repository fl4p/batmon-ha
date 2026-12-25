# BMS Decoder Test Fixtures — Sources

This file documents where each raw BLE frame in `bmslib/test/data/` came
from, so anyone updating the fixtures can re-validate them against the
original capture or reference implementation. All decoded values are pinned
to what batmon-ha's current decoders produce — they're regression baselines,
not protocol-spec assertions.

Three kinds of fixtures appear here:

- **harvested** — copied verbatim from another open-source project (with
  attribution) or from a real device capture posted in an issue tracker
- **inline** — already living inside batmon-ha's own source (dummy clients,
  commented examples in BMS modules)
- **synthesized** — bytes constructed from a documented protocol spec, with
  the math shown in the fixture comment

License attribution: any fixture marked "aiobmsble" is derived from
[`patman15/aiobmsble`](https://github.com/patman15/aiobmsble) (Apache-2.0).
Any fixture marked "syssi/esphome-…" is derived from one of
[syssi's ESPHome BMS components](https://github.com/syssi?tab=repositories)
(MIT/GPL). Both upstream licenses permit fixture reuse with attribution.

---

## JBD / Xiaoxiang — `jbd_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `SYSSI_3CELL` | harvested | [`syssi/esphome-jbd-bms` — `components/jbd_bms/jbd_bms.cpp:104-129`](https://github.com/syssi/esphome-jbd-bms/blob/main/components/jbd_bms/jbd_bms.cpp). Annotated example with the ground-truth voltage/current/SOC/temp/cell-count values laid out beside each byte in the C++ source. |
| `DUMMY_7CELL` | inline | `bmslib/models/dummy.py:179` — `JBDDummy.write_gatt_char` returns this captured 7-cell basic-info response when batmon-ha is run against a `test_jbd` MAC. Captured by the batmon-ha author from a real Smart BMS. |

Other promising JBD captures I logged but didn't bake in yet:
[#83 hddmax 16S 0x04 frame](https://github.com/fl4p/batmon-ha/issues/83),
[syssi #67 16S pack (decoded)](https://github.com/syssi/esphome-jbd-bms/issues/67).

---

## JK / Jikong — `jk_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `LEGACY_8S` | inline | `bmslib/models/dummy.py:128` — `JKDummy.MSGS[1]` (the `not is_new_11x` branch). 300-byte cell-info frame for an 8S LFP pack; settings frame from `MSGS[0]`. |
| `NEW11_16S` | inline | `bmslib/models/dummy.py:131` — `JKDummy.MSGS[1]` (the `is_new_11x` branch). 16S 11.x firmware. Only cell voltages are pinned because the dummy's settings frame is the 8-cell one. |
| `ISSUE_365_B2A8S20P` | harvested | [#365 comment](https://github.com/fl4p/batmon-ha/issues/365#issuecomment-4528134871) — albertdb's JK_B2A8S20P fw 11.50 capture. BLE notifications stitched into 300-byte 0x01 and 0x02 frames (`jk_issue365_settings.bin`, `jk_issue365_status.bin`); both CRC-verified. Pins the fix: cell-info offset 178 reports a BMS-aged 251 Ah while settings offset 130 holds the user-set 320 Ah. SOH=79%, SOC=66%, 427 cycles. |
| `SYSSI_BLE_16S` | harvested | [`syssi/esphome-jk-bms` — `components/jk_bms_ble/jk_bms_ble.cpp:430-432`](https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp#L430). First of six annotated 300-byte example responses syssi shipped in the BLE component header comment (frame counter 0x8C). 16-cell pack, JK02_24S frame variant; every byte is labelled with the field it drives and a worked example value. Cross-checks 13 batmon-ha decoder fields against syssi's annotations (voltage, current, SOC, charge, capacity, cycles, T1/T2, MOS T, balance current, switches, uptime, cell voltages). CRC byte 0xCD matches sum-mod-256 of preceding 299 bytes. Settings frame is synthesised because batmon-ha's `JKDummy` settings is 8-cell and would lie about `num_cells` / `capacity`. |
| `jk_settings_b2a8s30p_fw15.26.bin` | captured | JK-B2A8S30P hw 15A fw 15.26 (4S LFP 280 Ah), 300-byte 0x01 settings frame read over BLE with `tools/jk_dump_settings.py` on 2026-10-15, CRC-verified. Settings as set in the JK app that day (charge current 140 A, UVP/UVPR 2.65/2.70 V, charge UTP/UTPR 2/5 °C, charge OTP/OTPR 50/45 °C). Used by the settings decoder tests. |
| `jk_settings_b2a8s30p_fw17.06.bin` | captured | Same model, hw 17H fw 17.06, same session and tool. Same settings except UVP 2.60 V and MOSFET OTP/OTPR 80/70 °C. Used by the settings decoder tests. |

Higher-quality JK fixtures I noted for future work (assembled 300-byte frames
posted by real users):
[#157 holywen JK_B2A20S20P fw 11.26](https://github.com/fl4p/batmon-ha/issues/157),
[#281 heibertelf JK_B2A8S30P fw 15.26](https://github.com/fl4p/batmon-ha/issues/281),
[#209 EricGrosfeld JK fw 11.X (buggy device)](https://github.com/fl4p/batmon-ha/issues/209),
[#310 multi-pack JK-Rolly + Block1/2](https://github.com/fl4p/batmon-ha/issues/310).
The JK frames in real logs are split into ~128/22-byte BLE notifications;
concatenate them before replaying.

---

## JK04 (old JK active balancers) — `jk04_fixtures.py`

All frames are real device responses, 300 B, CRC-checked by `test_jk04_decode.py`. Expected values in the
tests come from the device owners (app values) or from the upstream decoders' own tests, never from batmon.
Licenses: [`syssi/esphome-jk-bms`](https://github.com/syssi/esphome-jk-bms) is Apache-2.0,
[`jblance/mpp-solar`](https://github.com/jblance/mpp-solar) is MIT.

| Fixture | Type | Source |
|---|---|---|
| `B2A16S_DEVICE_INFO`, `B2A16S_SETTINGS` | harvested | [syssi discussion #48](https://github.com/syssi/esphome-jk-bms/discussions/48), magnetus26's JK-B2A16S hw 3.0 sw 3.3.0, log quoted by syssi on 2022-04-25 (20:54:52 device info, 21:04:30 settings). Identical to the frames in syssi's `esp32-ble-jk04-example-faker.yaml`. Ground truth: syssi's `JkBmsJk04DeviceInfoTest` (model, hw, sw, name `BMS`), and the owner's own settings in the same thread: delta 0.005 V, stop (power off) voltage 3.00 V, max balance current 2.0 A, byte 114 flipping 01 -> 00 with the balancer turned off in the app. |
| `B2A16S_CELL_INFO`, `B2A16S_CELL_INFO_IDLE` | harvested | Same device, attachment [`logs_bms_logs.txt`](https://github.com/syssi/esphome-jk-bms/files/8516132/logs_bms_logs.txt) of discussion #48 (frame counters 0xC0 and 0xCA, 5 s apart; that log still decoded them as JK02). The first is syssi's `frames_jk04.h` `CELL_INFO_JK04`; ground truth from `jk_bms_ble_jk04_test.cpp`: cell 1 3.353 V, cell 2 3.359 V, total 53.691 V, runtime 1873811 s, balancing. |
| `B5A24S_DEVICE_INFO`, `B5A24S_SETTINGS`, `B5A24S_CELL_INFO` | harvested | [syssi issue #213](https://github.com/syssi/esphome-jk-bms/issues/213), JSladen's JK-B5A24S hw 8.X sw 8.0.3M, 2022-11-16 10:31 comment (one pass of all three frames). Settings and cell info equal syssi's `frames_jk04_b5a24s.h`; the faker yaml's device info differs only in the uptime bytes. Ground truth: the owner's app table in the same issue (cells 16, trigger delta 0.008 V, max balance 4.5 A, power off 3.2 V) and syssi's `jk_bms_ble_jk04_b5a24s_test.cpp` (Vref 3.033, start balance 4.25 V, balancer on, runtime 591338 s, balancing current -2.6 A). |
| `B5A24S_CELL_INFO_NOTIFICATIONS` | harvested | Same issue, 10:09 comment: a cell info frame as the four BLE notifications (80+80+80+60 B) it arrived in. Used for the reassembly test only. |
| `B2A24S_DEVICE_INFO`, `B2A24S_CELL_INFO` | harvested | [`jblance/mpp-solar` `tests/integration/test_protocol_jk04.py`](https://github.com/jblance/mpp-solar/blob/master/tests/integration/test_protocol_jk04.py) `test_getInfo` / `test_getCellData` (the latter also `protocols/jk04.py` `test_responses[1]`), added Dec 2020 (commits 693a552a, deb1d538). JK-B2A24S hw 3.0 sw 3.2.3, 24 cells. Ground truth: the expected dicts of those tests (all 24 cell voltages, resistances, average/delta, highest cell 8, lowest 12, uptime 0D3H23M12S). |

---

## JK / Jikong UART (`4E 57 …` TLV, separate from BLE) — `jk_uart_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `MPP_SOLAR_14S` | harvested | [`jblance/mpp-solar` — `mppsolar/protocols/jkserial.py`](https://github.com/jblance/mpp-solar/blob/master/mppsolar/protocols/jkserial.py) `COMMANDS["getBalancerData"]["test_responses"][1]`. Real 285-byte capture from a "JK_B1A20S15P" 14S pack on firmware 11.XW_S11.261, fully charged (SOC 100%, current 4.53 A charging). CRC byte `0x51D6` matches `sum-mod-65536` of the preceding 283 bytes. Apache-2.0. |

Protocol references:
[`syssi/esphome-jk-bms` — `components/jk_bms/jk_bms.cpp`](https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms/jk_bms.cpp) (per-register annotations, 0x79 cell array + 0x80-0xC0 tagged registers),
[`components/jk_modbus/jk_modbus.cpp`](https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_modbus/jk_modbus.cpp) (framing + CRC algorithm),
[`Louisvdw/dbus-serialbattery` — `etc/dbus-serialbattery/bms/jkbms.py`](https://github.com/Louisvdw/dbus-serialbattery/blob/master/etc/dbus-serialbattery/bms/jkbms.py) (tag-search decoder pattern + the `0x84` current sign convention: high-bit set = charging).

This is genuinely different from the JK BLE protocol (`55 AA EB 90 …` fixed
300-byte frames in `jk_fixtures.py`). batmon-ha's `JKUart` class in
`bmslib/models/jikong_uart.py` is independent of `JKBt`.

---

## Daly (legacy `A5 80 …` protocol) — `daly_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `STATUS_DSG_ON` | inline | `bmslib/models/daly.py:400` — bytearray comment in `_fetch_status`. Real cmd 0x93 response captured by batmon-ha author with discharging MOSFET on. |
| `STATUS_DSG_OFF` | inline | `bmslib/models/daly.py:395` — same `_fetch_status` comment block, "dsgOFF" case. Note: the raw MOS bits don't track the real switch state (a known Daly quirk; documented in the source comment). |
| `STATES_8CELL` | inline | `bmslib/models/daly.py:436` — comment in `fetch_states`. cmd 0x94 response for an 8-cell, 1-temp pack. |
| `STATES_4CELL_AA_FLAGS` | captured payload | DALY R24TK via [#429](https://github.com/fl4p/batmon-ha/issues/429), payload of the UART reply below. Its flags byte is the reflected 0xAA *wired-request* fill (the BLE path fills 0x00); the four set bits 1,3,5,7 decode as DI2, DI4, DO2, DO4. Bit order is LSB-first, matching [`maland16/daly-bms-uart`](https://github.com/maland16/daly-bms-uart) `getStatusInfo()` (`dIO[i] = bitRead(payload[4], i)`); batmon's DI1-4 / DO1-4 names for bits 0-3 / 4-7 are its own. The old `bin()`/`int()` loop raised on 0xAA; the shift/mask decode is sign-invariant. |
| `STATES_8CELL_HIGH_CYCLES` | synthesized | cmd 0x94 layout. Pins the cycle counter as unsigned: raw 0x8000 is 32768, which a signed `h` decoded as −32768. |
| `STATES_HIGH_COUNTS` | synthesized | cmd 0x94 layout. Pins the cell/temp counts as unsigned: raw 0x80/0x81 are 128/129, which signed `b` decoded as −128/−127. |
| `TEMPS_ONE_ABOVE_127` | synthesized | cmd 0x96 layout (`>b 7B`: probe index, then temp+40). Pins the value bytes as unsigned: raw 0xAA is 130 °C, which a signed `b` decoded as −126 °C. |
| `VOLTAGES_3CELL_HIGH` | synthesized | cmd 0x95 layout (`>b 3H x`). Pins cell voltages as unsigned mV: raw 0x8000 is 32768 mV, which a signed `h` decoded as −32768. Also covers the single-response wrap for packs of three or fewer cells. |
| `VOLTAGES_4CELL` | synthesized | cmd 0x95 layout, two back-to-back frames as a 4-cell pack gets them; covers the multi-response list path. |
| `SOC_SYNTHETIC_…` | synthesized | Built from the cmd 0x90 layout (`>h h H h`: voltage×10, x_voltage×10, current+30000×10 as unsigned, soc×10) per the [Daly UART/485 Communications Protocol v1.2 PDF](https://github.com/maland16/daly-bms-uart/blob/main/docs/Daly%20UART_485%20Communications%20Protocol%20V1.2.pdf). Cross-checked against [`dreadnought/python-daly-bms`](https://github.com/dreadnought/python-daly-bms). |
| `SOC_HIGH_CURRENT` | synthesized | cmd 0x90 layout. Pins the current word as unsigned: current+30000 = 0x80E8 is +300.0 A, which a signed `h` decoded as roughly −6254 A. |

---

## Daly UART / RS485 (`A5 04 …` requests, `A5 01 …` responses) — `daly_uart_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `SOC_26V4`, `SOC_HIGH_CURRENT`, `STATUS_CHARGING`, `STATES_8S` | wrapped-inline | Same 8-byte payloads as the BLE fixtures (`STATUS_DSG_ON`, `STATES_8CELL`, `SOC_SYNTHETIC_…`, `SOC_HIGH_CURRENT`), wrapped in the full 13-byte ``A5 01 cmd 08 <payload> <crc>`` envelope the BMS sends on the wire. The wire format is identical between BLE and UART. |
| `STATES_4S_AA_FLAGS` | captured frame | The [#429](https://github.com/fl4p/batmon-ha/issues/429) DALY R24TK cmd 0x94 reply in its `A5 01 …` envelope; `STATES_4CELL_AA_FLAGS` is this frame's payload, CRC recomputed independently (`0x33`). |
| `REQUEST_FRAMES` | derived | The four 13-byte read commands (`0x90`, `0x93`, `0x94`, `0x95`) produced by ``daly_uart.build_command(cmd)`` for board 1, i.e. ``daly_command_message(cmd, addr_byte=0x40, fill=0xAA)``. |
| `REQUEST_FRAMES_ZERO_FILL` | derived | The same read commands with the pre-2.15 0x00 payload fill, kept to distinguish the two encodings ([#398](https://github.com/fl4p/batmon-ha/issues/398)). |

Requests differ from BLE in the host-address field at frame position 1 — host
nibble **4** for USB / RS485 (wire byte `0x40`..`0x4F`, boards 1..16) or
**8** for BLE (byte `0x80`) — and in the fill of the 8 don't-care payload
bytes (**0xAA** wired, **0x00** BLE). Responses are byte-identical. Verified
in four independent references:
- [`maland16/daly-bms-uart`](https://github.com/maland16/daly-bms-uart) — Arduino library; init sets ``my_txBuffer[1] = 0x40`` (host=4) and runs the link at ``9600 8N1`` (this is also where the baud rate comes from — `DalyUart.BAUDRATE = 9600`).
- [`dreadnought/python-daly-bms`](https://github.com/dreadnought/python-daly-bms/blob/main/dalybms/daly_bms.py) (``"4 for RS485, 8 for UART/Bluetooth"``; batmon's wired path sends nibble 4 / `0x40` on TTL-UART too, per maland16)
- [`syssi/esphome-daly-bms`](https://github.com/syssi/esphome-daly-bms) (README + component header)
- ``bmslib/models/daly.py`` inline comment (``# 4 = USB, 8 = Bluetooth``)

Payload offsets (voltage at bytes 0-1, current at 4-5, SOC at 6-7,
checksum = sum-mod-256 over the first 12 bytes) match maland16's
``getPackMeasurements()`` byte-for-byte, so the assumption that response
framing is identical between BLE and UART is no longer just an assumption.

Because the response format is byte-identical, ``DalyUart`` re-uses every
``DalyBt`` decoder (``_fetch_status``, ``fetch_states``, ``fetch_voltages``,
``fetch_temperatures``, ``fetch_soc``) via subclassing; only the
request-builder address byte and the BLE connect/notify glue change.

---

## Daly v2 (Modbus over BLE, `D2 03 …`) — `daly2_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `AIOBMSBLE_4S` | harvested | [`patman15/aiobmsble` — `tests/bms/test_daly_bms.py`](https://github.com/patman15/aiobmsble/blob/main/tests/bms/test_daly_bms.py) `MockDalyBleakClient.RESP_INFO`. 133-byte 4S/4-temp CMD_INFO response. Apache-2.0. |

---

## Felicity Solar RS485 (Voltronic "LIB", 16-bit register count) — `felicity_uart_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `STATUS_*`, `CELLS_*`, `LIMITS_*`, `TRUNCATED_*`, `REQ_*` | harvested | [`KrzysztofHajdamowicz/felicity-battery-modbus` — `captures/2026-10-10-rs485-bus.log`](https://github.com/KrzysztofHajdamowicz/felicity-battery-modbus/blob/main/captures/2026-10-10-rs485-bus.log) (MIT). Live RS485 traffic of three FLB48314TG1 packs at bus addresses 1-3 (auto-assigned; the model has no DIP switches), 9600 8N1; each fixture carries the capture timestamp of its frame. `STATUS_1_DOC_EXAMPLE` is the 13:03:34 frame that the project's `docs/protocol.md` §5 works through by hand (53.41 V, −1.9 A, −101 W, SOC 95 %, 350.0 Ah, 28.1 °C), which is the test's independent ground truth. The two `TRUNCATED_*` frames are the reporter's USB-RS485 adapter losing the CRC high byte and the slave address. |
| version block, limits/status blocks with distinct words per register, the echo / noise / foreign-frame / exception cases in `test_felicity_uart_decode.py` | synthesized | None of these are in the capture. The version block (registers 1-6) was never polled on the wire; `docs/protocol.md` reports it answered by firmware 1.1 via `felicityd`, and the fixture follows the documented layout. The all-distinct-register blocks exist because the real frames repeat values (480 in both registers 113 and 114, `0x0001_0001` for both version words, 3012 across the probes), which hides an off-by-one register. The alarm registers 55-60 are not decoded at all, so there is no alarm fixture — see the note in `bmslib/models/felicity_uart.py`. |

All 101 CRC-valid responses in that capture were replayed through
`bmslib/models/felicity_uart.py` while writing it: every one decodes (cells
3338-3344 mV, 53.40-53.49 V, 27.05/28.05 °C, SOC 95-96 %, 350.0 Ah), and the 10
damaged frames are rejected — the same 101/10 split the upstream decoder reports.

Protocol references:
[`docs/protocol.md`](https://github.com/KrzysztofHajdamowicz/felicity-battery-modbus/blob/main/docs/protocol.md),
[`tools/felicity_decoder.py`](https://github.com/KrzysztofHajdamowicz/felicity-battery-modbus/blob/main/tools/felicity_decoder.py),
and the vendor document Voltronic Power, *Inverter and BMS 485 communication
Protocol*, 2020-03-25.

---

## ANT BMS — `ant_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `INLINE_8S` | inline | `bmslib/models/ant.py:151` — commented-out example data at the top of `AntBt.fetch`. 8S, 2-temp pack (`7E A1 11 …` modern V2 protocol frame). |

Protocol cross-references:
[syssi/esphome-ant-bms (BLE)](https://github.com/syssi/esphome-ant-bms/blob/main/components/ant_bms_ble/ant_bms_ble.cpp),
[syssi/esphome-ant-bms (legacy UART)](https://github.com/syssi/esphome-ant-bms/blob/main/components/ant_bms_old/ant_bms_old.cpp),
[juamiso/ANT_BMS](https://github.com/juamiso/ANT_BMS).

---

## ANT BMS wired (`ant_uart`, `ant_old_uart`) — `ant_uart_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `NEW_16S`, `NEW_DEVICE_INFO` | harvested | [`syssi/esphome-ant-bms` — `tests/components/ant_bms/frames_16s_status.h`](https://github.com/syssi/esphome-ant-bms/blob/main/tests/components/ant_bms/frames_16s_status.h) (Apache-2.0), a v2021 recording also in `esp32-ble-example-faker.yaml`. Expected values are the ones in that file's header and in `ant_bms_test.cpp`. |
| `NEW_14S_PC_TOOL` | captured frame | [syssi/esphome-ant-bms #18](https://github.com/syssi/esphome-ant-bms/issues/18), bchiu 2022-10-26: the vendor PC tool's serial exchange with a 24BHUB board (reply at 20:25:25). Expected values are syssi's byte-by-byte annotation of this frame in the same issue (2023-03-07). |
| `OLD_2020_8S_CHARGING` | captured frame | #28, [lucasimons' log](https://github.com/syssi/esphome-ant-bms/files/8304995/logs_ant-bms-2020_logs.1.txt): 2020 board, 8S, 19200 baud, request `5A 5A 00 00 01 01`, frame at 14:55:41 incl. the 10 trailing `FF` noise bytes. Expected values are the ESPHome sensor lines of the same poll (14:55:40). |
| `OLD_2020_8S` | captured frame | #28, [log 8283047](https://github.com/syssi/esphome-ant-bms/files/8283047/logs_ant-bms-2020_logs.txt), 09:38:14; identical to syssi's `tests/components/ant_bms_old/frames_8s.h`, expected values from that file. |
| `OLD_2021_8S` | captured frame | [#37](https://github.com/syssi/esphome-ant-bms/issues/37), [log 8599527](https://github.com/syssi/esphome-ant-bms/files/8599527/logs_ant-bms_logs.txt): a 2021 board answering the old request, 20:51:02. Only the text sensors were logged (MOSFETs "Manually turned off", balancer "Off"); the power placeholder 9999 is what the issue reports. |

The 2020 captures pin the current sign: the remaining charge rises from poll to poll
(94.5548 → 94.5749 Ah in 10 s) while the BMS reads -7.4 A, so negative is charging.

---

## LiTime — `litime_fixtures.py`

| Fixture | Type | Source |
|---|---|---|
| `REDODO_8S` | harvested | [`patman15/aiobmsble` — `tests/bms/test_redodo_bms.py`](https://github.com/patman15/aiobmsble/blob/main/tests/bms/test_redodo_bms.py) `MockRedodoBleakClient._RESP`. 105-byte status frame (length byte 101) for an 8S Redodo pack. The LiTime, Redodo, and several other Chinese 12V/24V LFP shunt brands share this exact protocol. Apache-2.0. |
| `OVERFULL_COUNTER`, `GARBLED_SOC` | synthesized | `REDODO_8S` with bytes 62:66 (counters) and 90:92 (SoC) patched to the values from [#428](https://github.com/fl4p/batmon-ha/issues/428) — remaining charge 263.25 Ah over a 241.5 Ah capacity while the BMS SoC says 99 % — and to a garbled SoC field (65535). The trailing checksum byte is the untouched REDODO value, so it does not match the patched payload; `litime.py` validates no checksum. |
| `BELOW_ZERO` | synthesized | `REDODO_8S` with bytes 52:56 (cell and MOSFET temperature, s16) patched to -3 °C and -5 °C. Checksum byte untouched, as above. |

Protocol cross-references:
[`calledit/LiTime_BMS_bluetooth`](https://github.com/calledit/LiTime_BMS_bluetooth)
(reverse-engineered JavaScript decoder),
[`chadj/litime-bluetooth-battery`](https://github.com/chadj/litime-bluetooth-battery).

---

## ATORCH CW20 — `cw20_bms.json` (existing)

The pre-existing `test_cw20.py` fixture (one frame, `ff5501020d44…`) comes
from [PR #319](https://github.com/fl4p/batmon-ha/pull/319) by
@irokezzz, the author of the CW20 plugin.

Additional sniffed CW20 frames from
[issue #318](https://github.com/fl4p/batmon-ha/issues/318) /
[PR #319 description](https://github.com/fl4p/batmon-ha/pull/319) are
candidates for expansion.

---

## Supervolt — `test_supervolt_decode.py` (built in-test)

Supervolt's BLE ASCII frame format is well-documented and easy to construct;
the synthesized 128-byte realtime frame in the test is built from the byte
offsets that `SuperVoltBt.parseData` reads (`bmslib/models/supervolt.py`).
The reference implementation that batmon-ha started from is
[`BikeAtor/WoMoAtor`](https://github.com/BikeAtor/WoMoAtor). No real captures
have been posted to batmon-ha issues yet — only GATT discovery dumps in
[#226](https://github.com/fl4p/batmon-ha/issues/226).

---

## Victron Smart Shunt — `test_victron_decode.py` (built in-test)

The Victron decoder is per-characteristic (not per-frame), so the test
exercises `parse_value` directly with handcrafted little-endian bytes that
match each characteristic's documented scale and signedness. The reference
implementation that maps GATT UUIDs to fields is
[`Fabian-Schmidt/esphome-victron_ble`](https://github.com/Fabian-Schmidt/esphome-victron_ble);
external advert decoders that document the same fields:
[`keshavdv/victron-ble`](https://github.com/keshavdv/victron-ble) (BLE
advertisement parser),
[Victron's published OSS portal](https://www.victronenergy.com/live/open_source:start).

---

## Not (yet) covered

| BMS | Why no fixture | Notes |
|---|---|---|
| **SOK** (`models/sok.py`) | No raw frames in batmon-ha issues; protocol uses 3 stateful queries (0xC0/0xC1/0xC2) with EE-prefix framing. | aiobmsble's `abc_bms` uses a different CC-prefix variant; not directly reusable. Closest issue: [#178](https://github.com/fl4p/batmon-ha/issues/178) (GATT-only). |
| **Supervolt capacity frame** (the 30-byte one) | Not synthesized yet — easy follow-up. | Same ASCII format, different length. |
| **CW20 PR #319 additional frames** | Existing test covers one frame; the 3 extra hex frames in PR #319 fail with a constructor issue I didn't debug. | TODO: extend `test_cw20.py` once `aiobmsble.basebms.BaseBMS` init is fully wired. |
| **JK 11.x full sample decode** | The dummy's settings frame is for 8 cells but the status frame is for 16 cells, so `_decode_sample` produces inconsistent voltages/SOC across them. Need a fresh real capture (e.g. from [#310](https://github.com/fl4p/batmon-ha/issues/310)) where settings + status come from the same firmware revision. | Cell-voltage offsets alone are pinned in the existing test. |

---

## How to add a new fixture

1. Add an entry to the appropriate `*_fixtures.py` module (raw bytes + expected
   sample values).
2. Run the corresponding test file (`pytest bmslib/test/test_<bms>_decode.py`).
3. If a value mismatches what you'd expect from the protocol spec, the
   discrepancy is usually one of: BmsSample re-derives SOC from
   `charge/capacity`; current is negated by the decoder relative to the
   on-wire sign; the raw MOSFET status bit doesn't track the real switch state
   (Daly quirk).
4. Update this file with provenance (URL + a one-line description of the
   capture).

---

## Cell-resistance estimator — `daly_2023-11-14_impedance.csv.gz`

A real capture, the maintainer's own pack (Daly BMS, 4 LFP cells), from the
batmon InfluxDB, 2023-11-14 08:20–13:30 UTC (84 kB gzip'd, 7354 rows). Source:
`report/cache/daly_bms_rdt_2023-11-14.parquet` of the bat-impedance project.

The Influx sink drops unchanged fields, so the rows are reconstructed sampler
iterations (the pairing the review's `replay2.py` does): a sample row followed
by its cell-voltage row is one iteration, unchanged cells are carried from the
previous voltage row, and a voltage row without a sample row gets the last
current/SoC/temp at the median sample-to-voltage delay. `current` is the
BmsSample sign (discharge > 0), i.e. the negated stored current, which was
recorded after `invert_current`.

It contains the multi-frame BLE decode glitch at 08:33:21 (cell 1 at
3732 mV, then 3329/3512/2798/2926 mV), which disabled the first version of the
estimator for good, and enough load steps for 6 accepted windows.
Columns: `t` (unix s), `current` (A), `soc` (%), `temp` (°C), `u1`..`u4` (mV),
empty = missing.

---

## Qmax/SoH estimator — `daly_2024-05-17_qmax.csv.gz`

A real capture, the maintainer's own van pack (280 Ah LFP, Daly BMS), from the batmon InfluxDB, 2024-05-17 18:00 –
2024-05-20 08:00 UTC (44 kB gzip'd, 3703 rows). Source: `report/cache/daly_bms_min_2023-11-10_2025-11-22.parquet` of
the bat-impedance project, the 1-minute means of the Influx data (only two cells, `u0`/`u1`, are in that cache).

The Influx sink drops unchanged fields, so the cell voltages, SoC and temperature are carried forward from their last
stored value; a missing minute (no stored field changed, or no data) is left out. `t` is the middle of the minute.
`current` is the BmsSample sign (discharge > 0), i.e. the negated stored current; one minute has no current (empty).
`temp` is the BMS probe (`temperatures_0`).

It holds four rests of 2–7 h: three on the OCV plateau and one near empty (cells at 3182/3213 mV, SoC ~6/9 %) that the
estimator can use, and two outages of 6 and 7 minutes. With the shipped gates it gives no segment; with the gap limit at
10 minutes and the slope gate at 0.8 mV/% it gives one, 2024-05-18 → 05-20, with the cells at ~287 and ~233 Ah.
Columns: `t` (unix s), `current` (A), `u1`, `u2` (mV), `soc` (%), `temp` (°C).

## Qmax/SoH top anchor, cold morning — `daly_2025-11-21_cold_top.csv.gz`

The maintainer's van pack again (280 Ah LFP, Daly BMS, two cells), 2025-11-21 05:00–14:00 UTC (537 rows, 6 kB
gzip'd), from the same cache and built the same way as the file above. The pack's probe read 10–12 °C until noon;
from 10:00 both cells stood at 3398–3412 mV under 13.7–15.8 A (C/20) while 33–45 Ah, 12–16 % of 280, still went in
before the highest cell reached 3550 mV at 12:27. Rev9 of the top anchor showed that only its bulk rule kept this
from being a top anchor 12 % short; the tests perturb it (a DC-DC bulk, a weaker sun, cell voltages moved by 0.5 mΩ
per cell for the changed current) as known-bad input. Columns as above.
