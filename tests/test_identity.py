import hashlib,json
from pathlib import Path
from unittest.mock import Mock,patch
from paperman.identity import judge_text,verify,gate
from paperman.models.paper import Paper
from paperman.downloaders.pipeline import DownloadPipeline

META={"doi":"10.1234/target","title":"Mechanical properties of printed polymer lattices","authors":["Alice Smith"],"year":2024}
def test_reference_doi_does_not_verify():
    result=judge_text(META,["Completely different article\nOther Person\nReferences\nMechanical properties of printed polymer lattices\nAlice Smith\n10.1234/target"])
    assert result["status"]=="needs_review"

def test_title_and_header_doi_verify():
    r=judge_text(META,["Mechanical properties of printed polymer lattices\nAlice Smith\nhttps://doi.org/10.1234/target"])
    assert r["status"]=="verified"

def test_doi_prefix_collision_does_not_match():
    r=judge_text({**META,"authors":[]},[META["title"]+"\n10.1234/targetextra"])
    assert r["status"]=="needs_review" and not r["doi_match"]

def test_known_wrong_hash_rejects():
    r=judge_text(META,[],sha="234c164d9fe5b0bf743a1e4807a58ab46038a0130152976e014ab0553ac667e8")
    assert r["status"]=="mismatch"

def test_gate_keeps_rejected_candidate_and_pipeline_continues(tmp_path,monkeypatch):
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:tmp_path/"home"))
    dest=tmp_path/"task"/"pdfs";dest.mkdir(parents=True)
    bad=dest/"bad.pdf";bad.write_bytes(b"bad")
    good=dest/"good.pdf";good.write_bytes(b"good")
    source=Mock();source.name="publisher"
    source.iter_pdf_urls.return_value=iter(["https://example/bad.pdf","https://example/good.pdf"])
    source.download.side_effect=[bad,good]
    pipe=DownloadPipeline(["publisher"]);pipe.downloaders=[source]
    def identity(path,*args):
        return ({"status":"mismatch" if path.name=="bad.pdf" else "verified",
                 "sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"method":"test"},[])
    with patch("paperman.identity.verify",side_effect=identity):
        result=pipe.download(Paper(**META),dest,retries=0)
    assert result==good and good.exists() and not bad.exists()
    assert len(list((dest.parent/"identity_candidates"/"rejected").rglob("bad.pdf")))==1

def test_api_fabricated_evidence_not_accepted(tmp_path,monkeypatch):
    from paperman.identity_api import review
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:tmp_path))
    cfg=tmp_path/".config/paperman/deepseek_verification.json";cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"model":"test","base_url":"https://example.org","api_key":"fake"}))
    answer={"verdict":"match","observed_title":META["title"],"observed_authors":["Alice Smith"],
            "observed_doi":META["doi"],"evidence_quotes":["Made up evidence absent from document"]}
    response=Mock(status_code=200)
    response.json.return_value={"choices":[{"message":{"content":json.dumps(answer)}}],"usage":{}}
    record={"doi":META["doi"],"target":META,"texts":["irrelevant text "*100],"decision":{"sha256":"abc"}}
    with patch("paperman.identity_api.requests.post",return_value=response):
        result=review(record,tmp_path/"cache")
    assert result["status"]=="needs_review"
