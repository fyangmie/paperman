import hashlib
from unittest.mock import Mock, patch
from pathlib import Path
import json

import requests
from pypdf.errors import DependencyError, LimitReachedError

from paperman import bulk
from paperman.downloaders.pmc import PMCDownloader, CLOUD
from paperman.downloaders.publisher import PublisherDownloader
from paperman.models.paper import Paper
from paperman.utils.network import HTTPClient


def listing(*versions):
    return Mock(content=("<ListBucketResult>" + "".join(
        "<CommonPrefixes><Prefix>" + v + "/</Prefix></CommonPrefixes>" for v in versions
    ) + "</ListBucketResult>").encode())


def metadata(doi="10.1234/a", oa=True, version="PMC123.1", manuscript=False, url=None):
    return Mock(json=lambda: {"doi": doi, "pmcid": "PMC123", "is_pmc_openaccess": oa,
        "is_manuscript": manuscript, "pdf_url": url or f"s3://pmc-oa-opendata/{version}/{version}.pdf"})


def test_pmc_cloud_matching_oa_and_published_version_first():
    paper = Paper(doi="10.1234/a", pmcid="PMC123")
    with patch("paperman.downloaders.pmc.http.get", side_effect=[
        listing("PMC123.1", "PMC123.2"), metadata(manuscript=True),
        metadata(version="PMC123.2")]):
        urls = list(PMCDownloader().iter_pdf_urls(paper))
    assert urls == [CLOUD + "/PMC123.2/PMC123.2.pdf", CLOUD + "/PMC123.1/PMC123.1.pdf"]


def test_pmc_rejects_mismatched_doi_non_oa_and_external_pdf():
    for data in [metadata(doi="10.1234/wrong"), metadata(oa=False),
                 metadata(url="https://other.example/PMC123.1/main.pdf")]:
        with patch("paperman.downloaders.pmc.http.get", side_effect=[listing("PMC123.1"), data]):
            assert list(PMCDownloader().iter_pdf_urls(Paper(doi="10.1234/a", pmcid="PMC123"))) == []


def test_pmc_checksum_before_save(tmp_path):
    data = b"%PDF-1.7\n" + b"x" * 11000
    paper = Paper(doi="10.1234/a", pdf_url=CLOUD + "/PMC123.1/PMC123.1.pdf?md5=" + "0"*32)
    from test_streaming import response
    with patch("paperman.downloaders.pmc.http.sess.get", side_effect=lambda *a, **k: response(chunks=[data], headers={"Content-Length": str(len(data))})):
        assert PMCDownloader().download(paper, tmp_path) is None
        assert not list(tmp_path.glob("*.pdf"))
        paper.pdf_url = paper.pdf_url.split("?")[0] + "?md5=" + hashlib.md5(data).hexdigest()
        assert PMCDownloader().download(paper, tmp_path).read_bytes() == data


def test_mdpi_unspecified_mime_registered_pdf_is_used():
    url = "https://www.mdpi.com/2079-6412/13/2/360/pdf"
    paper = Paper(doi="10.3390/coatings13020360",
                  fulltext_links=[{"URL": url, "content-type": "unspecified"}])
    with patch("paperman.downloaders.publisher.http.get") as get:
        assert PublisherDownloader().get_pdf_url(paper) == url
        get.assert_not_called()


def test_text_extraction_error_does_not_discard_readable_pdf(tmp_path):
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "pdfs" / "main.pdf").write_bytes(b"%PDF")
    first = Mock()
    first.extract_text.side_effect = LimitReachedError("bounded")
    second = Mock()
    second.extract_text.return_value = "This paper DOI: 10.1234/a"
    with patch("paperman.bulk.PdfReader", return_value=Mock(pages=[first, second])):
        row = bulk.audit(tmp_path, "10.1234/a")[0]
    assert row["status"] == "needs_review"
    assert row["text_errors"] == ["LimitReachedError"]


def test_missing_pdf_dependency_is_review_not_corrupt(tmp_path):
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "pdfs" / "main.pdf").write_bytes(b"%PDF")
    with patch("paperman.bulk.PdfReader", side_effect=DependencyError("missing crypto")):
        row = bulk.audit(tmp_path, "10.1234/a")[0]
    assert row["status"] == "needs_review" and row["error"] == "DependencyError"


def test_http_200_interstitial_is_diagnosed(tmp_path, monkeypatch):
    target = tmp_path / "requests.jsonl"
    monkeypatch.setenv("PAPERMAN_DIAGNOSTICS", str(target))
    response = requests.Response()
    response.status_code = 200
    response.url = "https://example.org/article"
    response._content = b'<html><iframe src="/akamai/interstitial.html"></iframe></html>'
    HTTPClient()._diagnose(response.url, resp=response)
    assert json.loads(target.read_text())["challenge"] is True
