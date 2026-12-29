"""In-memory derived counts and per-run change streams; result.json is authoritative."""
import collections
import json


def compact(row):
    fields = ("doi", "status", "article_publisher", "download_source", "failure_stage", "deferred_pending", "retry_after")
    result = {k: row.get(k) for k in fields}
    result["verified"] = row.get("verified", any(a.get("status") == "verified" for a in row.get("audit", [])))
    return result


class ResultIndex:
    def __init__(self, dois, rows=()):
        self.dois = set(dois)
        self.rows = {}
        self.counts = collections.Counter()
        self.sources = collections.Counter()
        self.verified = 0
        for row in rows:
            if row is not None:
                self.update(row)

    def _count(self, row, delta):
        self.counts[row["status"]] += delta
        if row["status"] == "downloaded":
            self.sources[row.get("download_source") or "unknown"] += delta
            self.verified += delta * bool(row.get("verified"))

    def update(self, row):
        row = compact(row)
        doi = row["doi"]
        if doi not in self.dois:
            raise ValueError(f"Result outside task input: {doi}")
        previous = self.rows.get(doi)
        if previous is not None:
            self._count(previous, -1)
        self.rows[doi] = row
        self._count(row, 1)

    def statuses(self, pending=False):
        counts = +self.counts
        if pending and len(self.dois) > len(self.rows):
            counts["pending"] += len(self.dois) - len(self.rows)
        return dict(counts)


def append_change(path, row):
    # One writer per file. Save canonical result.json before calling this.
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(compact(row), ensure_ascii=False) + "\n")


class ChangeReader:
    def __init__(self, path):
        self.path = path
        self.offset = 0

    def poll(self, index):
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            while True:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break  # An interrupted/partial append is not a committed event.
                index.update(json.loads(line))
                self.offset = stream.tell()
