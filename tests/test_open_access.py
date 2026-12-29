from unittest.mock import Mock
from paperman.downloaders.open_access import OpenAccessDownloader
from paperman.downloaders.pipeline import DownloadPipeline
from paperman.models.paper import Paper


def paper(url="https://repo.test/a", kind="landing"):
    return Paper(doi="10.1000/a", title="Article", fulltext_links=[{"URL": url, "input_oa": True, "kind": kind}])


def test_repository_landing_finds_primary_pdf_not_supplement(monkeypatch):
    response = Mock(url="https://repo.test/item/a", content=b"<html>", text='''
      <meta name="citation_doi" content="10.9999/repository-record">
      <meta name="citation_pdf_url" content="/bitstreams/123/content">
      <a href="/supplement.pdf">Supplementary material</a>''')
    monkeypatch.setattr("paperman.downloaders.open_access.http.get", lambda *a, **kw: response)
    assert list(OpenAccessDownloader().iter_pdf_urls(paper())) == ["https://repo.test/bitstreams/123/content"]


def test_direct_pdf_uses_one_get_and_still_passes_identity_gate(tmp_path, monkeypatch):
    response = Mock(url="https://repo.test/a.pdf", content=b"%PDF" + b"x" * 12000)
    get = Mock(return_value=response)
    monkeypatch.setattr("paperman.downloaders.open_access.http.get", get)
    gate = Mock(return_value=False)
    monkeypatch.setattr("paperman.downloaders.pipeline.verify_candidate", gate)
    candidate = paper(response.url, "pdf")
    pipeline = DownloadPipeline(["open_access"])
    assert pipeline.download(candidate, tmp_path, retries=0) is None
    assert get.call_count == gate.call_count == 1
    assert candidate.pdf_source is None or candidate.pdf_source == ""


def test_oa_failure_continues_full_selected_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr("paperman.downloaders.open_access.http.get", lambda *a, **kw: None)
    pipeline = DownloadPipeline(["open_access", "publisher"])
    second = Mock(name="publisher"); second.name = "publisher"
    second.iter_pdf_urls.return_value = iter(["https://publisher.test/a.pdf"])
    second.download.return_value = tmp_path / "a.pdf"
    pipeline.downloaders[1] = second
    monkeypatch.setattr("paperman.downloaders.pipeline.verify_candidate", lambda *a: True)
    candidate = paper()
    assert pipeline.download(candidate, tmp_path, retries=0) == tmp_path / "a.pdf"
    assert candidate.pdf_source == "publisher"
