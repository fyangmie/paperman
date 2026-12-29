"""Resumable streamed PDF transfers. Partial files survive process deadlines."""
import hashlib
import json
import re
import time

import requests

from paperman.progress import stage


def stream_pdf(client, url, path, expected_md5="", attempts=3):
    identity = hashlib.sha256(url.encode()).hexdigest()
    part = path.parent / (".pmc-" + identity + ".part")
    metadata = part.with_suffix(".json")
    path.parent.mkdir(parents=True, exist_ok=True)

    def checkpoint(data):
        tmp = metadata.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(metadata)

    def valid():
        if not part.exists() or part.stat().st_size <= 10000:
            return False
        digest = hashlib.md5()
        with part.open("rb") as handle:
            first = handle.read(1024)
            if b"%PDF" not in first:
                return False
            digest.update(first)
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return not expected_md5 or digest.hexdigest().lower() == expected_md5.lower()

    def finish():
        if not valid():
            stage("transfer", source="pmc", outcome="invalid_checksum_or_pdf")
            part.unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
            return None
        part.replace(path)
        metadata.unlink(missing_ok=True)
        stage("transfer", source="pmc", outcome="complete", bytes=path.stat().st_size)
        return path

    for attempt in range(attempts):
        if not getattr(client, "_health_allowed", lambda *a: True)(url):
            return None
        saved = {}
        if metadata.exists():
            try:
                saved = json.loads(metadata.read_text())
            except ValueError:
                pass
        offset = part.stat().st_size if part.exists() else 0
        etag = saved.get("etag", "")
        # Resume only with a strong server validator or official checksum.
        if offset and not expected_md5 and (not etag or etag.startswith("W/")):
            offset = 0
        if offset and saved.get("total") == offset and expected_md5:
            if valid():
                return finish()
            part.unlink(missing_ok=True)
            offset = 0
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            if etag and not etag.startswith("W/"):
                headers["If-Range"] = etag
        try:
            # Do not call HTTPClient.get: its diagnostic body inspection buffers
            # the complete response, defeating streaming and partial persistence.
            with client.sess.get(url, stream=True, timeout=(10, 25), headers=headers) as response:
                client._diagnose(url, resp=response, method="GET", request_options={"headers": headers})
                stage("transfer", source="pmc", outcome="headers", status=response.status_code,
                      resume_from=offset, attempt=attempt+1)
                if response.status_code == 416:
                    total = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("Content-Range", ""))
                    if total and int(total[1]) == offset and offset:
                        return finish()
                    part.unlink(missing_ok=True)
                    metadata.unlink(missing_ok=True)
                    continue
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity") not in ("identity", ""):
                    return None
                total = None
                if response.status_code == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match or int(match[1]) != offset or int(match[2]) < offset or int(match[3]) <= int(match[2]):
                        stage("transfer", source="pmc", outcome="invalid_range")
                        return None
                    if etag and response.headers.get("ETag") and etag != response.headers["ETag"]:
                        part.unlink(missing_ok=True)
                        metadata.unlink(missing_ok=True)
                        continue
                    total = int(match[3])
                elif response.status_code == 200:
                    offset = 0  # Server ignored Range or the representation changed.
                    length = response.headers.get("Content-Length")
                    total = int(length) if length and length.isdigit() else None
                else:
                    return None
                checkpoint({"etag": response.headers.get("ETag", ""), "total": total})
                count = offset
                last = time.monotonic()
                with part.open("ab" if offset else "wb") as output:
                    for chunk in response.iter_content(chunk_size=32768):
                        if not chunk:
                            continue
                        output.write(chunk)
                        output.flush()
                        count += len(chunk)
                        now = time.monotonic()
                        if now-last >= 5:
                            stage("transfer", source="pmc", outcome="progress", bytes=count, total=total)
                            last = now
                if total is not None and count != total:
                    stage("transfer", source="pmc", outcome="incomplete", bytes=count, total=total)
                    if count > total:
                        part.unlink(missing_ok=True)
                        metadata.unlink(missing_ok=True)
                    continue
                return finish()
        except requests.RequestException as exc:
            stage("transfer", source="pmc", outcome="network_error", error=type(exc).__name__,
                  bytes=part.stat().st_size if part.exists() else 0)
            if exc.response is None:
                client._diagnose(url, error=type(exc).__name__)
            if attempt+1 < attempts:
                time.sleep(2)
    return None
