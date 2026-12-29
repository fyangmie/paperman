from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlsplit

from paperman.downloaders.base import BaseDownloader
from paperman.models.paper import Paper
from paperman.utils.network import http

CLOUD = "https://pmc-oa-opendata.s3.amazonaws.com"


class PMCDownloader(BaseDownloader):
    """Retrieve OA article PDFs from the official PMC Cloud Service."""
    name = "pmc"
    priority = 1

    def get_pdf_url(self, paper: Paper):
        return next(self.iter_pdf_urls(paper), None)

    def iter_pdf_urls(self, paper: Paper):
        if not paper.pmcid and paper.doi and any(x.get("input_oa") for x in paper.fulltext_links):
            from paperman.fetchers.pubmed import PubMedFetcher
            from paperman.cache import PaperCache
            paper.pmcid = PubMedFetcher.resolve_pmcid(paper.doi)
            if paper.pmcid:
                with PaperCache() as cache:
                    cache.set(paper)
        pmcid = (paper.pmcid or "").upper()
        if not re.fullmatch(r"PMC[0-9]+", pmcid):
            return
        response = http.get(CLOUD + "/", timeout=15, params={
            "list-type": "2", "prefix": pmcid + ".", "delimiter": "/", "max-keys": 100})
        if response is None:
            return
        try:
            tree = ET.fromstring(response.content)
        except ET.ParseError:
            return
        prefixes = sorted({node.text for node in tree.iter()
            if node.tag.rsplit("}", 1)[-1] == "Prefix" and node.text
            and re.fullmatch(re.escape(pmcid) + r"\.[0-9]+/", node.text)})
        candidates = []
        for prefix in prefixes[:4]:
            version = prefix.rstrip("/")
            response = http.get(CLOUD + "/" + prefix + version + ".json", timeout=15)
            if response is None:
                continue
            try:
                metadata = response.json()
                if not isinstance(metadata, dict):
                    continue
                normalize = lambda s: re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(s).strip(), flags=re.I).lower()
                if paper.doi and normalize(metadata.get("doi", "")) != normalize(paper.doi):
                    continue
                if metadata.get("pmcid") and metadata["pmcid"].upper() != pmcid:
                    continue
                if str(metadata.get("is_pmc_openaccess", "")).lower() not in {"true", "yes", "1"}:
                    continue
                value = metadata.get("pdf_url") or ""
                if value.startswith("s3://pmc-oa-opendata/"):
                    value = CLOUD + "/" + value[len("s3://pmc-oa-opendata/"):]
                parts = urlsplit(value)
                if (parts.scheme != "https" or parts.netloc != "pmc-oa-opendata.s3.amazonaws.com"
                        or not parts.path.startswith("/" + prefix) or not parts.path.endswith(".pdf")):
                    continue
                candidates.append((str(metadata.get("is_manuscript", "")).lower() in {"true", "yes", "1"}, value))
            except (ValueError, TypeError, AttributeError):
                continue
        # Prefer a published version when both manuscript and final version exist.
        seen = set()
        for manuscript, url in sorted(candidates, key=lambda item: item[0]):
            if url not in seen:
                seen.add(url)
                yield url

    def download(self, paper: Paper, dest):
        if not paper.pdf_url:
            return None
        from paperman.utils.streaming import stream_pdf
        expected = parse_qs(urlsplit(paper.pdf_url).query).get("md5", [""])[0]
        path = dest / (paper.safe_filename() + ".pdf")
        return stream_pdf(http, paper.pdf_url, path, expected_md5=expected)
