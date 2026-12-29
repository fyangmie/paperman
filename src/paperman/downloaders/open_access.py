"""Try bounded PDF candidates supplied by the user's OpenAlex JSONL metadata."""
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from paperman.downloaders.base import BaseDownloader
from paperman.downloaders.publisher import PublisherDownloader
from paperman.input_metadata import web_url
from paperman.utils.network import http


class OpenAccessDownloader(BaseDownloader):
    name = "open_access"
    priority = -1

    def get_pdf_url(self, paper):
        return next(self.iter_pdf_urls(paper), None)

    def iter_pdf_urls(self, paper):
        self.prepared = None
        seen = set()
        candidates = [x for x in paper.fulltext_links if x.get("input_oa")]
        candidates.sort(key=lambda x: x.get("kind") != "pdf")
        for link in candidates[:4]:
            url = web_url(link.get("URL"))
            if not url or url in seen:
                continue
            seen.add(url)
            response = http.get(url, timeout=20)
            if response is None:
                continue
            if b"%PDF" in response.content[:1024]:
                self.prepared = (response.url, response.content)
                yield response.url
                continue
            soup = BeautifulSoup(response.text, "html.parser")
            urls = [m.get("content", "") for m in soup.find_all("meta")
                    if str(m.get("name", "")).lower() == "citation_pdf_url"]
            urls += [m.get("href", "") for m in soup.find_all("link")
                     if m.get("type") == "application/pdf"]
            for a in soup.find_all("a", href=True):
                context = a.get_text(" ", strip=True) + " " + a["href"]
                if PublisherDownloader.excluded_link.search(context):
                    continue
                if PublisherDownloader.pdf_path.search(a["href"]) or re.search(r"/bitstreams?/[^?#]+/(?:download|content)(?:[?#]|$)", a["href"]):
                    urls.append(a["href"])
            for value in urls:
                candidate = web_url(urljoin(response.url, value))
                if candidate and candidate not in seen:
                    seen.add(candidate)
                    yield candidate
                    if len(seen) >= 8:
                        return

    def download(self, paper, dest):
        prepared = getattr(self, "prepared", None)
        if prepared and prepared[0] == paper.pdf_url:
            self.prepared = None
            if len(prepared[1]) > 10000:
                path = dest / (paper.safe_filename() + ".pdf")
                path.write_bytes(prepared[1])
                return path
            return None
        return super().download(paper, dest)
