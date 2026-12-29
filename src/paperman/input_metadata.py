"""Reusable local index of JSONL metadata; PDFs never enter this database."""
import fcntl
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
import uuid

from paperman.cache import cache_dir
from paperman.models.paper import Paper, SourceType


def normalize_doi(value):
    if not isinstance(value, str):
        raise ValueError("DOI must be a string")
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I).lower()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        raise ValueError(f"Invalid DOI: {value!r}")
    return doi


def web_url(value):
    if not isinstance(value, str):
        return ""
    p = urlsplit(value)
    return value if p.scheme in ("http", "https") and p.hostname and not p.username and not p.password else ""


def parse_record(data, doi):
    location = data.get("primary_location") or {}
    source = location.get("source") or {}
    authors = [a.get("author", {}).get("display_name", "") for a in data.get("authorships", [])]
    authors = [a for a in authors if isinstance(a, str) and a.strip()]
    links = []
    def add(value, kind):
        url = web_url(value)
        if url and url not in {x["URL"] for x in links}:
            links.append({"URL": url, "input_oa": True, "kind": kind,
                          "content-type": "application/pdf" if kind == "pdf" else "text/html"})
    locations = [location, data.get("best_oa_location") or {}] + (data.get("locations") or [])
    for loc in locations:
        add(loc.get("pdf_url"), "pdf")
        if loc.get("is_oa"):
            add(loc.get("landing_page_url"), "landing")
    oa = data.get("open_access") or {}
    if oa.get("is_oa"):
        add(oa.get("oa_url"), "pdf" if str(oa.get("oa_url", "")).split("?")[0].lower().endswith(".pdf") else "landing")
    ids = data.get("ids") or {}
    pmid = str(ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
    pmcid = str(ids.get("pmcid") or "").rstrip("/").rsplit("/", 1)[-1].upper()
    arxiv_id = None
    for link in links:
        parts = urlsplit(link["URL"])
        if parts.hostname in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}:
            match = re.search(r"/(PMC\d+)(?:/|$)", parts.path, re.I)
            if match:
                pmcid = match[1].upper()
        if parts.hostname in {"arxiv.org", "www.arxiv.org"}:
            match = re.match(r"/(?:abs|pdf)/(.+?)(?:\.pdf)?$", parts.path)
            if match:
                arxiv_id = match[1]
    year = data.get("publication_year")
    return Paper(source_type=SourceType.doi, source_id=doi, doi=doi,
                 title=data.get("title") or data.get("display_name") or "", authors=authors,
                 year=year if isinstance(year, int) and not isinstance(year, bool) else None,
                 journal=source.get("display_name") or "",
                 publisher=source.get("publisher") or source.get("host_organization_name") or "",
                 pmid=pmid if pmid.isdigit() else None,
                 pmcid=pmcid if re.fullmatch(r"PMC\d+", pmcid) else None,
                 arxiv_id=arxiv_id, fulltext_links=links,
                 landing_url=web_url(location.get("landing_page_url")), metadata_source="openalex_jsonl")


def merge_missing(preferred, other):
    if preferred is None:
        return other.model_copy(deep=True) if other else None
    result = preferred.model_copy(deep=True)
    if other:
        for field in ("title", "authors", "year", "journal", "publisher", "pmid", "pmcid", "arxiv_id", "landing_url"):
            if not getattr(result, field):
                setattr(result, field, getattr(other, field))
        seen = {link.get("URL"): link for link in result.fulltext_links}
        for link in other.fulltext_links:
            if link.get("URL") not in seen:
                result.fulltext_links.append(dict(link))
                seen[link.get("URL")] = result.fulltext_links[-1]
            else:
                existing = seen[link.get("URL")]
                for name, value in link.items():
                    if not existing.get(name):
                        existing[name] = value
    return result


def prepare(path):
    path = path.resolve()
    before = path.stat()
    signature = [1, str(path), before.st_size, before.st_mtime_ns]
    fingerprint = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
    directory = cache_dir() / "inputs"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (fingerprint + ".sqlite")
    with (directory / (fingerprint + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            with closing(sqlite3.connect(str(target))) as conn:
                info = json.loads(conn.execute("SELECT value FROM info").fetchone()[0])
                return [r[0] for r in conn.execute("SELECT doi FROM papers ORDER BY rowid")], target, info
        tmp = directory / (fingerprint + "." + uuid.uuid4().hex + ".tmp")
        conn = sqlite3.connect(str(tmp))
        missing = records = duplicates = 0
        try:
            conn.execute("CREATE TABLE papers (doi TEXT PRIMARY KEY, data TEXT NOT NULL)")
            conn.execute("CREATE TABLE info (value TEXT NOT NULL)")
            with path.open(encoding="utf-8-sig") as stream:
                for number, line in enumerate(stream, 1):
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        if not isinstance(data, dict):
                            raise ValueError("record must be an object")
                        records += 1
                        value = data.get("doi") or (data.get("ids") or {}).get("doi")
                        if not value:
                            missing += 1
                            continue
                        doi = normalize_doi(value)
                        paper = parse_record(data, doi)
                        old = conn.execute("SELECT data FROM papers WHERE doi=?", (doi,)).fetchone()
                        if old:
                            duplicates += 1
                            paper = merge_missing(Paper.model_validate_json(old[0]), paper)
                            conn.execute("UPDATE papers SET data=? WHERE doi=?", (paper.model_dump_json(), doi))
                        else:
                            conn.execute("INSERT INTO papers VALUES (?, ?)", (doi, paper.model_dump_json()))
                    except (ValueError, TypeError, AttributeError) as exc:
                        raise ValueError(f"Invalid JSONL metadata at line {number}: {exc}") from exc
            after = path.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("JSONL changed while indexing; wait until copying/generation finishes")
            info = {"signature": signature, "records": records, "missing_doi": missing, "duplicates": duplicates}
            conn.execute("INSERT INTO info VALUES (?)", (json.dumps(info),))
            conn.commit()
            dois = [r[0] for r in conn.execute("SELECT doi FROM papers ORDER BY rowid")]
            conn.close()
            tmp.replace(target)
            return dois, target, info
        finally:
            conn.close()
            tmp.unlink(missing_ok=True)


def lookup(doi):
    value = os.environ.get("PAPERMAN_INPUT_INDEX")
    if not value or not Path(value).is_file():
        return None
    conn = sqlite3.connect(Path(value).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT data FROM papers WHERE doi=?", (doi.lower(),)).fetchone()
        return Paper.model_validate_json(row[0]) if row else None
    finally:
        conn.close()
