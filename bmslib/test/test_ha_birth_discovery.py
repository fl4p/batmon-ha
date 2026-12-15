"""Discovery is re-announced when HA comes online (birth message) or the broker reconnects."""
import types

import bmslib.mqtt_util as mu
from bmslib.sampling import PeriodicBoolSignal


def _msg(topic, payload):
    return types.SimpleNamespace(topic=topic, payload=payload.encode(), retain=False)


def test_birth_message_requests_a_delayed_round(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(mu.time, 'monotonic', lambda: t[0])
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    mu.mqtt_message_handler(None, None, _msg(mu.HA_STATUS_TOPIC, 'online'))
    assert mu.discovery_due(0.) == 0.  # not yet: HA is still subscribing
    t[0] += mu.HA_BIRTH_DELAY
    due = mu.discovery_due(0.)
    assert due == 1000.0 + mu.HA_BIRTH_DELAY
    assert mu.discovery_due(due) == 0.  # handled once per sampler


def test_offline_is_ignored(monkeypatch):
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    mu.mqtt_message_handler(None, None, _msg(mu.HA_STATUS_TOPIC, 'offline'))
    assert mu._discovery_requested_at == 0.


def test_reconnect_request_is_due_now(monkeypatch):
    monkeypatch.setattr(mu.time, 'monotonic', lambda: 50.0)
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    mu.request_discovery()
    assert mu.discovery_due(0.) == 50.0


def test_trigger_fires_once_then_restarts_the_period():
    s = PeriodicBoolSignal(300)
    s.set_time(10)
    s.set_time(20)
    assert not s
    s.trigger()
    assert s
    s.set_time(25)  # the sampler's end-of-loop update after the round
    assert not s
    s.set_time(25 + 299)
    assert not s
    s.set_time(25 + 300)
    assert s
