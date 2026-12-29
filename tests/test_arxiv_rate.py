from unittest.mock import Mock
from paperman.utils.arxiv_rate import polite_get


def test_retry_after_and_pacing_persist(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERMAN_ARXIV_RATE_DIR", str(tmp_path))
    now = [1000.]
    waits = []
    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds
    monkeypatch.setattr("paperman.utils.arxiv_rate.time.time", lambda: now[0])
    monkeypatch.setattr("paperman.utils.arxiv_rate.time.sleep", sleep)
    limit = Mock(status_code=429, headers={"Retry-After": "120"})
    ok = Mock(status_code=200)
    client = Mock()
    client.sess.get.side_effect = [limit, ok, ok]
    assert polite_get(client, "https://export.arxiv.org/api/query") is ok
    assert waits == [120]
    assert polite_get(client, "https://export.arxiv.org/api/query") is ok
    assert waits == [120, 10]
    assert client.sess.get.call_count == 3
