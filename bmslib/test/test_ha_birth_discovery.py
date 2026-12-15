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


def test_reconnect_keeps_the_delayed_birth_round(monkeypatch):
    """A reconnect right after HA's birth must not pull the round ahead of HA's subscriptions."""
    t = [1000.0]
    monkeypatch.setattr(mu.time, 'monotonic', lambda: t[0])
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    mu.request_discovery(mu.HA_BIRTH_DELAY)
    t[0] += 1
    mu.request_discovery()  # _on_connect
    assert mu.discovery_due(0.) == 0.
    t[0] = 1000.0 + mu.HA_BIRTH_DELAY
    assert mu.discovery_due(0.) == 1000.0 + mu.HA_BIRTH_DELAY


def test_births_in_a_row_do_not_postpone_the_round(monkeypatch):
    """A birth every 3 s (HA flapping) used to push the round 5 s out each time, forever."""
    t = [1000.0]
    monkeypatch.setattr(mu.time, 'monotonic', lambda: t[0])
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    seen, rounds = 0., []
    for step in range(30):  # 30 s, one sampler sample per second
        if step % 3 == 0:
            mu.request_discovery(mu.HA_BIRTH_DELAY)
        due = mu.discovery_due(seen)
        if due:
            seen = due
            rounds.append(t[0])
        t[0] += 1
    assert rounds and rounds[0] == 1000.0 + mu.HA_BIRTH_DELAY
    assert len(rounds) >= 4


def test_sampler_runs_one_round_per_request(monkeypatch):
    """Drives a real sampler: the hook in BmsSampler picks the request up exactly once."""
    import asyncio

    import bmslib.sampling as sampling
    from bmslib.test._sampler_helpers import make_sampler

    rounds = []
    monkeypatch.setattr(sampling, 'publish_hass_discovery', lambda *a, **k: rounds.append(1))

    async def no_sleep(*a, **k):
        pass

    monkeypatch.setattr(sampling.asyncio, 'sleep', no_sleep)
    monkeypatch.setattr(mu, '_discovery_requested_at', 0.)
    t = [1000.0]
    monkeypatch.setattr(mu.time, 'monotonic', lambda: t[0])
    s = make_sampler()

    async def run(n):
        for _ in range(n):
            await s()

    asyncio.run(run(3))
    assert len(rounds) == 1  # the start-up round
    mu.request_discovery(mu.HA_BIRTH_DELAY)
    asyncio.run(run(2))
    assert len(rounds) == 1  # not due yet
    t[0] += mu.HA_BIRTH_DELAY
    asyncio.run(run(3))
    assert len(rounds) == 2  # once, not on every sample
