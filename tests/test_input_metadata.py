import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from paperman import input_metadata as im
from paperman.models.paper import Paper, SourceType


def record(doi="10.1000/a", **kw):
    return dict(doi=doi, title="A real article", publication_year=2024,
                authorships=[{"author": {"display_name": "Ann Smith"}}], **kw)


def test_index_deduplicates_merges_and_reuses_without_reading_input(tmp_path, monkeypatch):
    monkeypatch.setattr(im, "cache_dir", lambda: tmp_path / "cache")
    path = tmp_path / "works.jsonl"
    rows = [record("https://doi.org/10.1000/A"), {"doi": None},
            record(primary_location={"pdf_url": "https://repo.test/a.pdf"}), record("10.1000/b")]
    path.write_text("\n".join(map(json.dumps, rows)))
    dois, index, info = im.prepare(path)
    assert dois == ["10.1000/a", "10.1000/b"]
    assert info["missing_doi"] == info["duplicates"] == 1
    monkeypatch.setenv("PAPERMAN_INPUT_INDEX", str(index))
    assert im.lookup(dois[0]).fulltext_links[0]["URL"] == "https://repo.test/a.pdf"
    original = Path.open
    def guarded(p, *a, **kw):
        assert p != path, "Unchanged JSONL must reuse SQLite"
        return original(p, *a, **kw)
    monkeypatch.setattr(Path, "open", guarded)
    assert im.prepare(path)[0] == dois


@pytest.mark.parametrize("tail", ['[]', '{"doi":', '{"doi":"bad"}'])
def test_malformed_input_never_publishes_partial_index(tmp_path, monkeypatch, tail):
    monkeypatch.setattr(im, "cache_dir", lambda: tmp_path / "cache")
    path = tmp_path / "works.jsonl"
    path.write_text(json.dumps(record()) + "\n" + tail)
    with pytest.raises(ValueError, match="line 2"):
        im.prepare(path)
    assert not list((tmp_path / "cache/inputs").glob("*.sqlite"))
    assert not list((tmp_path / "cache/inputs").glob("*.tmp"))


def test_identifiers_and_links_only_eligible_web_urls():
    p = im.parse_record(record(locations=[
        {"pdf_url": "https://arxiv.org/pdf/2401.12345.pdf"},
        {"is_oa": True, "landing_page_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234/"},
        {"pdf_url": "file:///etc/passwd"},
        {"pdf_url": "https://secret:password@repo.test/a.pdf"},
        {"is_oa": False, "landing_page_url": "https://paywall.test/a"}]), "10.1000/a")
    assert p.arxiv_id == "2401.12345" and p.pmcid == "PMC1234"
    assert len(p.fulltext_links) == 2


def test_complete_input_skips_online_and_preserves_cached_identity(monkeypatch):
    import paperman.cli as cli
    seed = im.parse_record(record(primary_location={"pdf_url": "https://repo.test/a.pdf"}), "10.1000/a")
    monkeypatch.setattr(im, "lookup", lambda _: seed)
    fetched = Mock(side_effect=AssertionError("No redundant API request"))
    monkeypatch.setattr(cli, "_fetch_metadata", fetched)
    cached = Paper(doi=seed.doi, title="Authoritative title", metadata_source="crossref",
                   fulltext_links=[{"URL": "https://repo.test/a.pdf"}])
    result = cli._cached_or_fetch(seed.doi, SourceType.doi, Mock(get=Mock(return_value=cached)))
    assert result.title == "Authoritative title"
    assert result.year == 2024 and result.authors == ["Ann Smith"]
    assert result.fulltext_links == seed.fulltext_links
    assert not cached.authors


def test_incomplete_input_fetches_missing_fields_without_losing_links(monkeypatch):
    import paperman.cli as cli
    seed = im.parse_record({"primary_location": {"pdf_url": "https://repo.test/a.pdf"}}, "10.1000/a")
    monkeypatch.setattr(im, "lookup", lambda _: seed)
    fetched = Paper(doi=seed.doi, title="Fetched", authors=["Smith"], year=2020)
    monkeypatch.setattr(cli, "_fetch_metadata", lambda *a: fetched)
    result = cli._cached_or_fetch(seed.doi, SourceType.doi, Mock(get=Mock(return_value=None)))
    assert result.title == "Fetched" and result.fulltext_links == seed.fulltext_links
