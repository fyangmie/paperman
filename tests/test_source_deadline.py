import json
import signal
import time
from unittest.mock import Mock
import pytest
from paperman.utils.deadline import SourceTimeout, source_deadline, source_budgets
from paperman.downloaders.pipeline import DownloadPipeline
from paperman.models.paper import Paper


@pytest.mark.usefixtures('accept_identity')
def test_source_timeout_continues_next_downloader(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERMAN_SOURCE_BUDGETS", '{"scihub": 0.02}')
    pipeline = DownloadPipeline(["scihub", "publisher"])
    def stalled(paper):
        time.sleep(1)
        yield "unused"
    first = Mock(name="first")
    first.name = "scihub"
    first.iter_pdf_urls.side_effect = stalled
    second = Mock()
    second.name = "publisher"
    second.iter_pdf_urls.return_value = iter(["https://example.org/a.pdf"])
    second.download.return_value = tmp_path / "a.pdf"
    pipeline.downloaders = [first, second]
    paper = Paper(doi="10.1234/test")
    old_handler = signal.getsignal(signal.SIGALRM)
    assert pipeline.download(paper, tmp_path, retries=0) == tmp_path / "a.pdf"
    assert paper.pdf_source == "publisher"
    assert signal.getsignal(signal.SIGALRM) == old_handler
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


@pytest.mark.parametrize("value", ['{"scihub":0}', '{"pmc":-1}', '{"x":2}', '[]', '{"pmc":NaN}', '{"pmc":true}'])
def test_invalid_budget(value):
    with pytest.raises(ValueError):
        source_budgets(value)


def test_cleanup_on_normal_exception():
    with pytest.raises(ValueError):
        with source_deadline(1):
            raise ValueError("test")
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
