"""Article identity checks; full-text/reference DOI hits never establish identity."""
import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

VERSION = "identity-2026-11-10-v1"
BAD_HASHES = {
    "83f60420d1afda366d6da0a9a5a8053ba5d05fb86c519c718206451f1558d1f7": "Blank body with hidden placeholder text (10.1016/j.addma.2020.101748)",
    "0469183ada4442f6015fc66668f9b9eae761900b8a6e6d2bbaf3e4ef0222a66a": "Blank body with hidden placeholder text (10.1016/j.ijbiomac.2020.12.011)",
    "f8e4759f1d814e8861289987775679806ada08fadc262592b4fce91d53cfdc88": "Blank body with hidden placeholder text (10.1016/j.jeurceramsoc.2020.12.004)",
    "baf22465d3f7d6346646fa15736585a628f057750c1b1e323207480c7efbb7c1": "Bentham Media-Pack-2024 marketing brochure",
    "234c164d9fe5b0bf743a1e4807a58ab46038a0130152976e014ab0553ac667e8":
        "Known wrong article: NOMES DE LUGAR: CONFIM, JSTOR 10.2307/26459823",
}
DOI = re.compile(r"10\.\d{4,9}/[^\s<>\"]+", re.I)


def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value or "").casefold() if c.isalnum())


def title_score(title, text):
    a, b = norm(title), norm(text)
    if len(a) < 20 or not b:
        return 0.0
    if a in b:
        return 1.0
    # Best contiguous local window; don't match words scattered across the page.
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    scores = []
    for block in sorted(blocks, key=lambda x: -x.size)[:10]:
        start = max(0, block.b-block.a)
        scores.append(SequenceMatcher(None, a, b[start:start+len(a)], autojunk=False).ratio())
    return round(max(scores, default=0.0), 4)


def front_text(text):
    # DOI in references or citations is not the article's identity.
    return re.split(r"(?im)^\s*(?:references|bibliography|literature cited)\s*$", text, maxsplit=1)[0]


def judge_text(metadata, texts, sha="", pages=0):
    doi = metadata.get("doi", "").lower()
    title = metadata.get("title", "")
    first = front_text(texts[0] if texts else "")
    second = front_text(texts[1] if len(texts)>1 else "")
    # A cover sheet may precede the article, but never search the entire PDF.
    front = first[:12000] + "\n" + second[:9000]
    observed = [s.rstrip(".,;)") for s in DOI.findall(front)]
    match = any(x.casefold()==doi.casefold() for x in observed)
    score = max(title_score(title, first[:9000]), title_score(title, second[:7000]))
    authors = [norm(a.split()[-1]) for a in metadata.get("authors", []) if isinstance(a,str) and a.split()]
    words = {norm(w) for w in re.findall(r"[^\W\d_]+", front[:12000], re.UNICODE)}
    author_match = any(len(a)>=3 and a in words for a in authors)
    result = {"version": VERSION, "status":"needs_review", "method":"unresolved",
              "sha256":sha, "pages":pages, "doi_match":match, "title_score":score,
              "author_match":author_match, "observed_dois":observed[:30]}
    if sha in BAD_HASHES:
        result.update(status="mismatch", method="known_wrong_hash", reason=BAD_HASHES[sha])
    elif ("bentham" in front.lower() and "advertise with" in " ".join(front.lower().split())
          and score<0.5):
        result.update(status="mismatch", method="publisher_marketing_material")
    elif score>=0.94 and (match or author_match):
        result.update(status="verified", method="front_title_doi" if match else "front_title_author")
    elif len(norm(front))<100:
        result.update(method="insufficient_text", reason="Needs OCR/visual or manual review")
    return result


def verify(path, metadata, reader_factory=None):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    reader_factory = reader_factory or PdfReader
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if sha in BAD_HASHES:
        return judge_text(metadata, [], sha), []
    texts = []
    errors = []
    try:
        reader = reader_factory(path)
        pages = len(reader.pages)
        if not pages:
            return {"status":"invalid", "sha256":sha, "version":VERSION}, []
        for i in range(min(2,pages)):
            try:
                texts.append(reader.pages[i].extract_text() or "")
            except Exception as exc:
                texts.append("")
                errors.append(type(exc).__name__)
        result=judge_text(metadata,texts,sha,pages)
        result["text_errors"]=errors
        return result,texts
    except PdfReadError as exc:
        return {"status":"invalid", "method":"pdf_parse_error", "error":type(exc).__name__,
                "sha256":sha, "version":VERSION},texts
    except Exception as exc:
        return {"status":"needs_review", "method":"parse_or_dependency_error", "error":type(exc).__name__,
                "sha256":sha, "version":VERSION},texts


def cached_decision(path, metadata):
    """Trust sidecars only for unchanged bytes and unchanged target metadata."""
    sidecar=path.with_suffix(".identity.json")
    if not sidecar.exists():
        return None
    try:
        record=json.loads(sidecar.read_text())
        if (record.get("version")==VERSION and record.get("target")==metadata
            and record.get("sha256") not in BAD_HASHES
            and record.get("sha256")==hashlib.sha256(path.read_bytes()).hexdigest()):
            return record
    except (OSError,ValueError):
        pass
    return None


def gate(path, paper):
    """Keep rejected/uncertain candidates outside the active pdfs directory."""
    from paperman.progress import stage
    metadata={"doi":paper.doi or "", "title":paper.title or "", "authors":paper.authors or [], "year":paper.year}
    result=cached_decision(path,metadata)
    if result is None:
        result,texts=verify(path,metadata)
        import os
        if result["status"]=="needs_review" and os.environ.get("PAPERMAN_IDENTITY_OCR")=="1":
            from paperman.ocr import front_pages
            try:
                ocr_texts=front_pages(path)
                ocr_result=judge_text(metadata,ocr_texts,result["sha256"],result.get("pages",0))
                result.update(ocr=ocr_result)
                if ocr_result["status"] in ("verified","mismatch"):
                    result.update(status=ocr_result["status"],method="ocr_"+ocr_result["method"])
                if sum(map(len,ocr_texts))>100:
                    texts=ocr_texts
            except Exception as exc:
                result["ocr_error"]=type(exc).__name__
        if result["status"]=="needs_review" and os.environ.get("PAPERMAN_IDENTITY_API")=="1":
            from paperman.identity_api import review
            api=review({"doi":paper.doi,"target":metadata,"decision":result,"texts":texts},
                       Path.home()/".cache/paperman/identity_api")
            result.update(status=api["status"],method=api["method"],api=api)
    # Record hashes across candidates; a conflicting DOI requires review even
    # when its own metadata looks plausible (e.g. a correction citing the original).
    import sqlite3
    from paperman.cache import cache_dir
    index_path=cache_dir()/"identity_hashes.sqlite"
    index_path.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(index_path,timeout=20) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS seen (sha TEXT, doi TEXT, PRIMARY KEY(sha,doi))")
        other=[r[0] for r in conn.execute("SELECT doi FROM seen WHERE sha=? AND doi<>?",
               (result["sha256"],paper.doi or ""))]
        conn.execute("INSERT OR IGNORE INTO seen VALUES (?,?)",(result["sha256"],paper.doi or ""))
    if other and result["status"]=="verified":
        result.update(status="needs_review",method="cross_doi_duplicate",duplicate_dois=other)
    sidecar=path.with_suffix(".identity.json")
    record={**result,"target":metadata}
    sidecar.write_text(json.dumps(record,ensure_ascii=False,indent=2))
    stage("identity",outcome=result["status"],method=result.get("method"),sha256=result.get("sha256"))
    if result["status"]=="verified":
        return True
    kind="rejected" if result["status"] in ("mismatch","invalid") else "needs_review"
    target=path.parent.parent/"identity_candidates"/kind/result["sha256"]
    target.mkdir(parents=True,exist_ok=True)
    path.replace(target/path.name)
    sidecar.replace(target/sidecar.name)
    return False

def target_for(doi):
    import sqlite3
    target={"doi":doi,"title":"","authors":[],"year":None}
    from paperman.cache import cache_dir
    database=cache_dir()/"papers.db"
    if database.exists():
        with sqlite3.connect("file:"+str(database)+"?mode=ro",uri=True) as conn:
            row=conn.execute("SELECT data FROM papers WHERE doi=?",(doi,)).fetchone()
            if row:
                data=json.loads(row[0])
                target.update({k:data.get(k,target[k]) for k in ("title","authors","year")})
    return target
