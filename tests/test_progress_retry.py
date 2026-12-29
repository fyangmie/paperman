from unittest.mock import Mock, patch
from pathlib import Path
from paperman import bulk
from paperman.cache import PaperCache
from paperman.models.paper import Paper, SourceType
from paperman.cli import _cached_or_fetch


def test_progress_continues_until_pdf_complete(tmp_path):
    folder=tmp_path/"doi";(folder/"pdfs").mkdir(parents=True)
    calls=[]
    def run(*args):
        calls.append(1)
        if len(calls)<3:
            (folder/"pdfs"/".pmc-test.part").write_bytes(b"x"*(len(calls)*100))
        else:
            (folder/"pdfs"/"final.pdf").write_bytes(b"%PDF-test")
        return 0,False
    with patch.object(bulk,"run_bounded",side_effect=run), patch.object(bulk.time,"sleep"):
        assert bulk.run_progress_rounds([],10,tmp_path/"console.log",{},folder,8,2)==(0,False)
    assert len(calls)==3


def test_stalled_retry_stops_and_progress_is_bounded(tmp_path):
    folder=tmp_path/"doi";(folder/"pdfs").mkdir(parents=True)
    with patch.object(bulk,"run_bounded",return_value=(0,False)) as run, patch.object(bulk.time,"sleep"):
        bulk.run_progress_rounds([],10,tmp_path/"console.log",{},folder,8,2)
        assert run.call_count==3
    def growing(*args):
        p=folder/"pdfs"/".pmc-test.part"
        p.write_bytes((p.read_bytes() if p.exists() else b"")+b"x")
        return 0,False
    with patch.object(bulk,"run_bounded",side_effect=growing) as run, patch.object(bulk.time,"sleep"):
        bulk.run_progress_rounds([],10,tmp_path/"console.log",{},folder,4,2)
        assert run.call_count==4


def test_metadata_preserves_ids_and_avoids_network(tmp_path,monkeypatch):
    monkeypatch.setattr("paperman.cache.CACHE_DIR",tmp_path)
    with PaperCache() as cache:
        cache.set(Paper(doi="10.1234/test",title="Original",pmcid="PMC123",arxiv_id="1234.5678"))
        cache.set(Paper(doi="10.1234/test",title="Fresh title"))
        p=cache.get("10.1234/test")
        assert p.title=="Fresh title" and p.pmcid=="PMC123" and p.arxiv_id=="1234.5678"
        with patch("paperman.cli._fetch_metadata",side_effect=AssertionError("Unexpected network")):
            assert _cached_or_fetch(p.doi,SourceType.doi,cache).pmcid=="PMC123"
