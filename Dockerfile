ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base:latest
FROM $BUILD_FROM

# s6-overlay sends SIGKILL 3 s after SIGTERM by default, too short for batmon's
# graceful stop (see `timeout:` in config.yaml, which must stay above this).
ENV S6_KILL_GRACETIME=20000

WORKDIR /app

# Install requirements for add-on
# (alpine image)
# RUN apk add --no-cache python3 bluez py-pip git

RUN apk add python3~3.13 || apk add python3~3.12 || apk add python3
RUN apk add bluez
#RUN apk add bluez < 5.66-r4"
# https://pkgs.alpinelinux.org/packages?name=bluez&branch=v3.16&repo=&arch=aarch64&maintainer=
RUN apk add py-pip
RUN apk add git
# py3-pip

# Only what the dependency layers read. The sources are copied after them (see
# the end of this file), so a source change reuses every pip layer -- in CI, where
# the emulated arm builds spent 5 min on them per commit, and in the Supervisor's
# on-device build. The price: unpinned packages stay at the cached version until
# this file or requirements.txt changes.
COPY requirements.txt .

# Fail early and legibly instead of letting pip report a confusing
# "Could not find a version that satisfies the requirement bleak==2.0.0
# (from versions: none)" further down (#397). bleak 2.0.0 is a universal
# py3-none-any wheel and needs Python >=3.10, so `versions: none` can only mean
# a too-old interpreter or an unreachable index -- distinguish the two here.
RUN python3 -V \
 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || { echo "FATAL: need python >= 3.10 for bleak==2.0.0, got $(python3 -V 2>&1)"; exit 1; }
# Reachability of the package index (pip needs BOTH hosts). Plain TCP connect --
# no TLS, no certs -- so this checks exactly what pip's "(from versions: none)"
# hides: DNS resolution and routing to :443. Skipped when a proxy is configured,
# where a direct connect legitimately fails while pip still works.
RUN if [ -z "$HTTPS_PROXY$https_proxy$HTTP_PROXY$http_proxy" ]; then \
      python3 -c 'import socket; [socket.create_connection((h, 443), 15).close() for h in ("pypi.org", "files.pythonhosted.org")]' \
        || { echo "FATAL: cannot reach the python package index from the build container -- check Supervisor DNS / proxy / IPv6 (#397)"; exit 1; }; \
    fi

# create a separate venv for a specific bleak version that has a pairing agent that can pair devices with a PSK
RUN python3 -m venv venv_bleak_pairing
RUN venv_bleak_pairing/bin/pip3 install -r requirements.txt
RUN venv_bleak_pairing/bin/pip3 install 'git+https://github.com/jpeters-ml/bleak@feature/windowsPairing' || true


RUN python3 -m venv venv
RUN venv/bin/pip3 install -r requirements.txt
# influxdb needs msgpack, which has no musl wheel for armv7: build it there
# without its C extension (pure Python, no toolchain) rather than lose the sink.
RUN venv/bin/pip3 install influxdb || MSGPACK_PUREPYTHON=1 venv/bin/pip3 install influxdb || true
# aiobmsble declares bleak>=3.0.2, but requirements.txt pins bleak==2.0.0 for
# #275. A plain install silently upgraded bleak to 3.0.2 (#383), so install it
# pinned and with --no-deps to keep the pin. aiobmsble imports no bleak-3-only
# API, and bleak-retry-connector 4.6.1 (requirements.txt, the newest for bleak
# 2) has the four names it imports. Of its other dependencies crcmod-plus is
# installed below; aiooui is only used by its command line.
# `python -m bmslib.aiobmsble_check` is the test for a new pin; batmon's own
# plugins (bmslib/ble/bms_ble/plugins) and BLE_BMS_wrap follow the 1.0 API.
# `aiobmsble_auto_update` (addon_main.sh) can put a newer release in front at start.
#
# crcmod-plus has musl wheels for x86_64 and aarch64 only, so the other
# architectures compile its C extension (seconds) with a toolchain that is
# removed again in the same layer. If that fails, a wheel without the extension
# is built: crcmod falls back to its pure-Python CRC (slower, irrelevant at BMS
# frame rates), so aiobmsble still works. Its setup.py always builds the
# extension, hence the ext_modules edit.
# The wheel goes to /app/wheels so venv_esphome below gets it without a toolchain.
RUN venv/bin/pip3 wheel --no-deps --only-binary :all: -w wheels 'crcmod-plus==2.3.7' \
 || { apk add --no-cache --virtual .crcmod-build build-base python3-dev \
      && venv/bin/pip3 wheel --no-deps -w wheels 'crcmod-plus==2.3.7'; \
      rc=$?; apk del .crcmod-build; [ $rc -eq 0 ]; } \
 || { echo "WARNING: crcmod-plus C extension did not build, using its pure-Python CRC" \
      && rm -rf /tmp/crcmod && mkdir /tmp/crcmod \
      && venv/bin/pip3 download --no-deps --no-binary :all: -d /tmp/crcmod 'crcmod-plus==2.3.7' \
      && tar -xzf /tmp/crcmod/crcmod_plus-2.3.7.tar.gz -C /tmp/crcmod \
      && sed -i 's/^setup(\*\*setup_args)/setup_args.pop("ext_modules"); setup(**setup_args)/' \
         /tmp/crcmod/crcmod_plus-2.3.7/setup.py \
      && grep -q 'pop("ext_modules")' /tmp/crcmod/crcmod_plus-2.3.7/setup.py \
      && venv/bin/pip3 wheel --no-deps -w wheels /tmp/crcmod/crcmod_plus-2.3.7; \
      rc=$?; rm -rf /tmp/crcmod; [ $rc -eq 0 ]; } \
 || true
RUN venv/bin/pip3 install --no-deps --no-index --find-links wheels 'crcmod-plus==2.3.7' \
 && venv/bin/pip3 install --no-deps 'aiobmsble==1.0.0' \
 || echo "WARNING: aiobmsble is not installed: every aiobmsble (_ble) BMS type is unavailable"
# bumble-bleak: bleak-compatible BLE stack without BlueZ/D-Bus. Installed only in
# the main `venv` (NOT venv_bleak_pairing, which keeps forked bleak for PSK
# pairing). Activation is opt-in at runtime: addon_main.sh prepends the shadow
# dir to PYTHONPATH when `ble_stack: bumble`, which redirects `import bleak`
# (incl. inside aiobmsble) to bumble-bleak. Best-effort install; if it fails the
# addon simply runs on real bleak.
# Pinned like bluek below: an unpinned git URL is not reproducible, and Docker
# layer caching happily reuses a stale clone of it (measured).
RUN venv/bin/pip3 install bumble 'git+https://github.com/fl4p/bumble-bleak@1df849c' || true
# bluek (ble_stack: bluek): bleak-compatible stack over the kernel BlueZ stack
# via L2CAP/mgmt sockets — no D-Bus, no exclusive HCI, coexists with bluetoothd.
# Pure-Python, no deps. Activated at runtime via PYTHONPATH (addon_main.sh), same
# as bumble-bleak. Best-effort: if the install fails, ble_stack=bluek warns and
# falls back to bleak.
RUN venv/bin/pip3 install 'git+https://github.com/fl4p/bluek@04a03a8' || true
# esphome (ble_stack: esphome): route BLE GATT through one or more ESPHome
# Bluetooth Proxy devices. Uses habluetooth's BluetoothManager + bleak-esphome
# and monkey-patches `bleak.BleakClient`/`BleakScanner` to habluetooth's
# wrappers at boot.
#
# This stack requires bleak >= 3.0.2 (habluetooth's pin), which is incompatible
# with the bleak==2.0.0 pin in requirements.txt (kept for issue #275). So this
# stack lives in its own venv. addon_main.sh routes through venv_esphome when
# ble_stack=esphome; all other stacks keep using `venv`.
# Best-effort install; if the venv build fails the addon warns and falls back
# to bleak at runtime.
RUN python3 -m venv venv_esphome \
 && venv_esphome/bin/pip3 install paho-mqtt==2.1.0 backoff pyserial \
 && venv_esphome/bin/pip3 install 'bleak==3.0.2' 'habluetooth==6.26.11' 'bleak-esphome==4.1.0' \
    'aioesphomeapi==46.3.0' 'bleak-retry-connector==4.7.0' \
 && venv_esphome/bin/pip3 install influxdb \
 && venv_esphome/bin/pip3 install --no-deps --no-index --find-links wheels 'crcmod-plus==2.3.7' \
 && venv_esphome/bin/pip3 install --no-deps 'aiobmsble==1.0.0' \
 || echo "WARNING: venv_esphome is incomplete: ble_stack=esphome falls back to bleak or runs without aiobmsble types"
# Pinned as one set (#401). The former `bluetooth-data-tools<1.29` pin (only
# x86_64 wheels at the time) silently held habluetooth at 6.1.0 / bleak-esphome
# 3.8.4 while aioesphomeapi floated; a rebuild that picked up aioesphomeapi 46
# against that April habluetooth broke every proxy connect. bluetooth-data-tools
# >= 1.29.22 ships musl aarch64/armv7 wheels again. Bump the four together.
# armv7 caveat: cryptography/dbus-fast/bleak-esphome have no musl armv7
# wheels — the install would have to compile, which needs `build-base
# python3-dev libffi-dev openssl-dev cargo rust pkgconfig`. We don't pull
# those in (Rust adds ~400MB to every image), so on armv7 venv_esphome
# typically won't build; addon_main.sh falls back to bleak.
# The sources, after every dependency layer (see the top).
COPY . .

# Does batmon work with the aiobmsble that was installed? Says so in the build
# log; the image is still built, the other BMS types do not need it.
RUN venv/bin/python3 -m bmslib.aiobmsble_check \
 || echo "WARNING: no working aiobmsble in this image: every aiobmsble (_ble) BMS type is unavailable"
RUN [ ! -x venv_esphome/bin/python3 ] || venv_esphome/bin/python3 -m bmslib.aiobmsble_check \
 || echo "WARNING: no working aiobmsble in venv_esphome"

RUN chmod a+x addon_main.sh entrypoint.sh

# entrypoint.sh dispatches: HA add-on base -> addon_main.sh via its
# `with-contenv bashio` shebang; plain alpine (standalone, doc/Docker.md) ->
# `/bin/sh addon_main.sh`, which then falls back to reading options.json.
CMD ["/app/entrypoint.sh"]
