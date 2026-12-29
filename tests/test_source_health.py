from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import Mock
import requests
import pytest
from paperman import source_health as health


@pytest.fixture
def clock(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERMAN_HEALTH_DIR", str(tmp_path / "health"))
    monkeypatch.setenv("PAPERMAN_COOLDOWN_SECONDS", "120")
    monkeypatch.setenv("PAPERMAN_COOLDOWN_THRESHOLD", "3")
    now = [1000.0]
    monkeypatch.setattr(health.time, "time", lambda: now[0])
    return now


def test_transport_threshold_route_isolation_and_recovery(clock):
    for _ in range(2):
        health.observe("host:direct", "host", error="ConnectTimeout")
        assert health.allow("host:direct", "host")
    health.observe("host:direct", "host", error="ConnectTimeout")
    assert not health.allow("host:direct", "host")
    assert health.allow("host:proxy", "host")
    assert health.allow("other:direct", "other")
    clock[0] += 121
    with ThreadPoolExecutor(max_workers=8) as pool:
        permits = list(pool.map(lambda _: health.allow("host:direct", "host"), range(8)))
    assert permits.count(True) == 1
    health.observe("host:direct", "host", status=200)
    assert health.allow("host:direct", "host")


def test_ordinary_missing_articles_do_not_pause_host(clock):
    for status in [404, 403] * 6:
        health.observe("host", "host", status=status)
        assert health.allow("host", "host")


def test_retry_after_and_failed_probe_backoff(clock):
    health.observe("host", "host", status=429, retry_after="300")
    clock[0] += 121
    assert not health.allow("host", "host")
    clock[0] += 180
    assert health.allow("host", "host")
    health.observe("host", "host", status=429)
    clock[0] += 121
    assert not health.allow("host", "host")
    clock[0] += 120
    assert health.allow("host", "host")


def test_abandoned_probe_lease_expires_and_resolver_is_not_global_circuit(clock):
    health.observe("host", "host", status=429)
    clock[0] += 121
    assert health.allow("host", "host")
    assert not health.allow("host", "host")
    clock[0] += 121
    assert health.allow("host", "host")
    health.observe("doi.org", "doi.org", status=429)
    assert health.allow("doi.org", "doi.org")


def test_challenge_200_pauses_without_diagnostics_and_records_deferral(clock, tmp_path, monkeypatch):
    from paperman.utils.network import HTTPClient
    monkeypatch.delenv("PAPERMAN_DIAGNOSTICS", raising=False)
    stages = tmp_path / "stages.jsonl"
    monkeypatch.setenv("PAPERMAN_STAGES", str(stages))
    client = HTTPClient()
    client.sess.trust_env = False
    client.sess.proxies = {}
    response = requests.Response()
    response.status_code = 200
    response.url = "https://host.test/a"
    response._content = b"<title>Just a moment...</title>"
    get = Mock(return_value=response)
    monkeypatch.setattr(client.sess, "get", get)
    for _ in range(3):
        assert client.get(response.url) is response
    assert client.get(response.url) is None
    assert get.call_count == 3
    events = [json.loads(x) for x in stages.read_text().splitlines()]
    assert events[-1]["stage"] == "source_deferred"
