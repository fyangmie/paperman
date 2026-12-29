"""Study instrumentation must not change downloads or disclose credentials."""
import json
from unittest.mock import Mock

import requests

from paperman.cache import PaperCache
from paperman.identity import target_for
from paperman.models.paper import Paper
from paperman.utils.network import HTTPClient


def test_metadata_cache_isolation_includes_identity_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERMAN_CACHE_DIR", str(tmp_path / "one"))
    with PaperCache() as cache:
        cache.set(Paper(doi="10.1234/a", title="A sufficiently long article title"))
    assert target_for("10.1234/a")["title"]
    monkeypatch.setenv("PAPERMAN_CACHE_DIR", str(tmp_path / "two"))
    with PaperCache() as cache:
        assert cache.get("10.1234/a") is None
    assert target_for("10.1234/a")["title"] == ""


def test_diagnostic_stream_does_not_read_body(tmp_path, monkeypatch):
    dest = tmp_path / "requests.jsonl"
    monkeypatch.setenv("PAPERMAN_DIAGNOSTICS", str(dest))
    r = requests.Response()
    r.url = "https://example.org/a.pdf"
    r.status_code = 200
    r.raw = Mock()
    r.raw.stream.side_effect = AssertionError("diagnostics must not consume stream")
    client = HTTPClient()
    client._diagnose(r.url, resp=r)
    assert r._content is False
    assert json.loads(dest.read_text())["body_buffered"] is False
    r.raw.stream.assert_not_called()


def test_diagnostic_records_200_challenge_and_redacts_credentials(tmp_path, monkeypatch):
    dest = tmp_path / "requests.jsonl"
    monkeypatch.setenv("PAPERMAN_DIAGNOSTICS", str(dest))
    client = HTTPClient()
    client.sess.trust_env = False
    client.sess.proxies = {"https": "http://privateuser:secretvalue@proxy.example:8080"}
    r = requests.Response()
    r.status_code = 200
    r.url = "https://example.org/a?api_key=privatekey"
    r._content = '<title>Sci-Hub: проверка на робота</title>'.encode()
    client._diagnose(r.url, resp=r)
    raw = dest.read_text()
    row = json.loads(raw)
    assert row["challenge"] is True
    assert row["route"] == "proxy"
    assert row["proxy_endpoint"] == "http://proxy.example:8080"
    assert all(secret not in raw for secret in ("privateuser", "secretvalue", "privatekey"))


def test_timeout_is_timed_without_changing_return_contract(tmp_path, monkeypatch):
    dest = tmp_path / "requests.jsonl"
    monkeypatch.setenv("PAPERMAN_DIAGNOSTICS", str(dest))
    client = HTTPClient()
    monkeypatch.setattr(client.sess, "get", Mock(side_effect=requests.ReadTimeout()))
    assert client.get("https://example.org/a") is None
    row = json.loads(dest.read_text())
    assert row["error"] == "ReadTimeout"
    assert row["elapsed_seconds"] >= 0


class CaptureAdapter(requests.adapters.BaseAdapter):
    def __init__(self):
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append((request.url, kwargs.get("proxies")))
        r = requests.Response()
        r.status_code = 200
        r.url = request.url
        r.request = request
        r._content = b"ok"
        return r

    def close(self):
        pass


def test_host_routes_reach_real_adapter_and_stream_calls(tmp_path, monkeypatch):
    config = tmp_path / "network.ini"
    config.write_text("[settings]\nproxy_mode=auto\nproxy=http://configured:8080\n[routes]\napi.crossref.org=direct\n")
    monkeypatch.setattr("paperman.utils.network.CONFIG_PATH", config)
    monkeypatch.setenv("ALL_PROXY", "http://environment:9999")
    client = HTTPClient()
    adapter = CaptureAdapter()
    client.sess.mount("https://", adapter)
    client.get("https://api.crossref.org/works/a")
    client.sess.get("https://api.crossref.org/works/b", stream=True)
    client.get("https://other.example/a")
    assert not adapter.calls[0][1]
    assert not adapter.calls[1][1]
    assert adapter.calls[2][1]["https"] == "http://configured:8080"


def test_direct_default_can_proxy_one_host_and_reload(tmp_path, monkeypatch):
    config = tmp_path / "network.ini"
    config.write_text("[settings]\nproxy_mode=direct\nproxy=http://configured:8080\n[routes]\nexport.arxiv.org=proxy\n")
    monkeypatch.setattr("paperman.utils.network.CONFIG_PATH", config)
    client = HTTPClient()
    adapter = CaptureAdapter()
    client.sess.mount("https://", adapter)
    client.get("https://export.arxiv.org/api/query")
    client.get("https://other.example/a")
    client.get("https://export.arxiv.org/api/query", proxies={"https": "http://explicit:8888"})
    assert adapter.calls[0][1]["https"] == "http://configured:8080"
    assert not adapter.calls[1][1]
    assert adapter.calls[2][1]["https"] == "http://explicit:8888"
    config.write_text("[settings]\nproxy_mode=direct\n")
    client.reload_proxy()
    client.get("https://export.arxiv.org/api/query")
    assert not adapter.calls[-1][1]


def test_route_diagnostics_match_effective_adapter_route(tmp_path, monkeypatch):
    config = tmp_path / "network.ini"
    config.write_text("[settings]\nproxy_mode=auto\nproxy=http://user:secret@configured:8080\n[routes]\napi.crossref.org=direct\n")
    monkeypatch.setattr("paperman.utils.network.CONFIG_PATH", config)
    monkeypatch.setenv("PAPERMAN_DIAGNOSTICS", str(tmp_path / "requests.jsonl"))
    client = HTTPClient()
    client.sess.mount("https://", CaptureAdapter())
    client.get("https://api.crossref.org/works/a")
    client.get("https://other.example/a")
    text = (tmp_path / "requests.jsonl").read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    assert [r["route"] for r in rows] == ["direct", "proxy"]
    assert "secret" not in text


def test_direct_host_redirect_does_not_reintroduce_environment_proxy(tmp_path, monkeypatch):
    config = tmp_path / "network.ini"
    config.write_text("[settings]\nproxy_mode=auto\n[routes]\napi.crossref.org=direct\n")
    monkeypatch.setattr("paperman.utils.network.CONFIG_PATH", config)
    monkeypatch.setenv("HTTPS_PROXY", "http://environment:9999")
    monkeypatch.setenv("ALL_PROXY", "http://environment:9999")
    class RedirectAdapter(CaptureAdapter):
        def send(self, request, **kwargs):
            r = super().send(request, **kwargs)
            if len(self.calls) == 1:
                r.status_code = 302
                r.headers["Location"] = "https://redirect.example/final"
            return r
    client = HTTPClient()
    adapter = RedirectAdapter()
    client.sess.mount("https://", adapter)
    assert client.get("https://api.crossref.org/a").status_code == 200
    assert len(adapter.calls) == 2
    for _, proxies in adapter.calls:
        assert requests.utils.select_proxy("https://redirect.example/final", proxies) is None
