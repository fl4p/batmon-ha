"""bmslib.aiobmsble_check: the gate for `aiobmsble_auto_update` (addon_main.sh)."""

import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from aiobmsble.basebms import BaseBMS
from bmslib import aiobmsble_check
from bmslib.ble.bms_ble.plugins import cw20_bms

ROOT = Path(__file__).resolve().parents[2]


def _run(**env):
    import os
    return subprocess.run([sys.executable, '-m', 'bmslib.aiobmsble_check'], cwd=ROOT,
                          capture_output=True, text=True, env={**os.environ, **env})


def test_installed_aiobmsble_passes():
    assert aiobmsble_check.problems() == []


def test_cli_prints_only_the_version():
    r = _run()
    assert (r.returncode, r.stdout) == (0, version('aiobmsble') + '\n')


def test_plugin_with_pre_0_30_info_keys_fails(monkeypatch):
    """What 0.30 did to cw20: BaseBMS.__init__ checks renamed INFO keys."""
    monkeypatch.setattr(cw20_bms.BMS, 'INFO', {'default_manufacturer': 'ATORCH',
                                               'default_model': 'CW20 DC Meter'})
    found = aiobmsble_check.problems()
    assert len(found) == 1 and 'cw20_bms' in found[0]


@pytest.mark.parametrize('name', aiobmsble_check.BASEBMS_NAMES)
def test_missing_basebms_name_fails(monkeypatch, name):
    monkeypatch.delattr(BaseBMS, name)
    assert any(name in p for p in aiobmsble_check.problems())


def test_disconnect_without_reset_fails(monkeypatch):
    async def disconnect(self):
        pass

    monkeypatch.setattr(BaseBMS, 'disconnect', disconnect)
    assert any('reset' in p for p in aiobmsble_check.problems())


def test_renamed_client_attribute_fails(monkeypatch):
    real_init = BaseBMS.__init__

    def init(self, *a, **kw):
        real_init(self, *a, **kw)
        del self._client

    monkeypatch.setattr(BaseBMS, '__init__', init)
    assert any('_client' in p for p in aiobmsble_check.problems())


def test_connect_with_a_required_argument_fails(monkeypatch):
    async def _connect(self, timeout):
        pass

    monkeypatch.setattr(BaseBMS, '_connect', _connect)
    assert any('_connect' in p for p in aiobmsble_check.problems())


def test_package_printing_on_import_keeps_stdout_clean(tmp_path):
    (tmp_path / 'sitecustomize.py').write_text('import aiobmsble.basebms as b\n'
                                               'i = b.BaseBMS.__init__\n'
                                               'def init(self, *a, **k):\n'
                                               '    print("noise"); i(self, *a, **k)\n'
                                               'b.BaseBMS.__init__ = init\n')
    r = _run(PYTHONPATH=str(tmp_path))
    assert (r.returncode, r.stdout) == (0, version('aiobmsble') + '\n') and 'noise' in r.stderr


def test_renamed_sample_key_fails(monkeypatch):
    """What 1.0 did: temp_values -> temperatures; the wrapper would read "no temperatures"."""
    from aiobmsble import BMSSample
    ann = dict(BMSSample.__annotations__)
    ann['temp_values'] = ann.pop('temperatures')
    monkeypatch.setattr(BMSSample, '__annotations__', ann)
    assert any('temperatures' in p for p in aiobmsble_check.problems())


@pytest.mark.parametrize('basebms', ['raise SystemExit(0)', 'raise RuntimeError("x")', 'import nope', ''])
def test_broken_package_in_front_fails(tmp_path, basebms):
    """An overlay on PYTHONPATH, the way addon_main.sh presents the download."""
    pkg = tmp_path / 'aiobmsble'
    (pkg / 'bms').mkdir(parents=True)
    (pkg / '__init__.py').write_text('')
    (pkg / 'bms' / '__init__.py').write_text('')
    (pkg / 'basebms.py').write_text(basebms)
    r = _run(PYTHONPATH=str(tmp_path))
    assert r.returncode != 0 and r.stdout == '' and r.stderr
