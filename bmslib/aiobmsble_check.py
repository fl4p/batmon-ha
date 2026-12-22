"""Does the importable aiobmsble work with this batmon?

`python -m bmslib.aiobmsble_check` prints the aiobmsble version and exits 0
when it does; anything else (an exception included) exits non-zero with the
reason on stderr. addon_main.sh runs it against a freshly downloaded release
(`aiobmsble_auto_update`) and keeps the bundled one unless it passes.

It covers what batmon touches without a BMS on the air: every driver module
imports under the installed bleak, every driver and every batmon plugin
constructs the way BLE_BMS_wrap constructs it (0.26 changed the constructor,
0.30 the INFO keys BaseBMS asserts on), and the BaseBMS/utils names
BLE_BMS_wrap and auto_detect reach into are there and take the arguments they are called with. Decoding is not covered.
"""

import contextlib
import importlib
import inspect
import logging
import pkgutil
import sys
from types import SimpleNamespace
from typing import List

#: BaseBMS attributes BLE_BMS_wrap reads or calls
BASEBMS_NAMES = ('TIMEOUT', 'MAX_RETRY', '_RETRY_TIMEOUT', '_MAX_TIMEOUT_FACTOR',
                 '_connect', 'disconnect', 'async_update', 'device_info')
#: aiobmsble.utils names auto_detect imports
UTILS_NAMES = ('bms_supported', 'load_bms_plugins')


def problems() -> List[str]:
    """Everything that keeps the importable aiobmsble from working here; empty = usable."""
    found = []

    try:
        import aiobmsble.bms
        import aiobmsble.utils
        from aiobmsble.basebms import BaseBMS
        from bmslib.models.BLE_BMS_wrap import _bms_config_kwargs
        import bmslib.ble.bms_ble.plugins as batmon_plugins
    except Exception as e:
        return ['import: %r' % e]

    for name in BASEBMS_NAMES:
        if not hasattr(BaseBMS, name):
            found.append('BaseBMS.%s is gone' % name)
    for name in UTILS_NAMES:
        if not hasattr(aiobmsble.utils, name):
            found.append('aiobmsble.utils.%s is gone' % name)
    # the calls BLE_BMS_wrap makes
    for name, kwargs in (('_connect', {}), ('async_update', {}), ('device_info', {}),
                         ('disconnect', {}), ('disconnect', {'reset': True})):
        try:
            inspect.signature(getattr(BaseBMS, name)).bind(None, **kwargs)
        except (AttributeError, TypeError) as e:
            found.append('BaseBMS.%s(%s): %s' % (name, ', '.join(kwargs), e))

    dev = SimpleNamespace(address='00:11:22:33:44:55', name='check', details={})
    modules = [m.name for pkg in (aiobmsble.bms, batmon_plugins)
               for m in pkgutil.iter_modules(pkg.__path__, pkg.__name__ + '.')]
    if not any(m.startswith('aiobmsble.bms.') for m in modules):
        found.append('aiobmsble.bms has no driver modules')
    for mod_name in modules:
        try:
            cls = importlib.import_module(mod_name).BMS
            bms = cls(ble_device=dev, **_bms_config_kwargs(keep_alive=False))
            bms._client.is_connected  # BLE_BMS_wrap.is_connected, read on every poll
        except Exception as e:
            found.append('%s: %r' % (mod_name, e))
    return found


def main() -> int:
    # drivers log while constructing (ogt on the fake name); stdout is the version only
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(sys.stderr):  # whatever the package prints
            found = problems()
        from importlib.metadata import version
        ver = version('aiobmsble')
    except BaseException as e:  # a broken package may raise anything, SystemExit included
        found, ver = ['check failed: %r' % e], '?'
    if found:
        for p in found:
            print('aiobmsble %s: %s' % (ver, p), file=sys.stderr)
        return 1
    print(ver)
    return 0


if __name__ == '__main__':
    sys.exit(main())
