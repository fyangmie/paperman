import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from paperman.bulk import key, save
from paperman.task_index import ResultIndex, ChangeReader, append_change
from paperman.workflow import report
from paperman.flat_export import configure, export_rows


def row(doi, status="downloaded", source="pmc"):
    return {"doi": doi, "status": status, "download_source": source,
            "audit": [{"status": "verified", "path": "pdfs/paper.pdf"}] if status == "downloaded" else []}


def test_retry_replaces_counts_and_duplicate_events_are_idempotent():
    doi = "10.1000/a"
    index = ResultIndex([doi, "10.1000/b"], [row(doi, "no_pdf")])
    for _ in range(2):
        index.update(row(doi))
    assert index.statuses(True) == {"downloaded": 1, "pending": 1}
    assert index.verified == 1
    index.update(row(doi, "needs_review"))
    assert index.statuses() == {"needs_review": 1}
    assert index.verified == 0
    assert sum(index.sources.values()) == 0


def test_change_reader_waits_for_partial_line_and_reads_only_new_events(tmp_path):
    p = tmp_path / "events.jsonl"
    doi = "10.1000/a"
    p.write_bytes(b'{"doi":"10.1000/a",')
    index = ResultIndex([doi])
    reader = ChangeReader(p)
    reader.poll(index)
    assert reader.offset == 0
    with p.open("ab") as stream:
        stream.write(b'"status":"no_pdf"}\n')
    reader.poll(index)
    append_change(p, row(doi))
    reader.poll(index)
    reader.poll(index)
    assert index.statuses() == {"downloaded": 1}


def test_light_report_does_not_scan_or_rewrite_full_artifacts_and_final_recovers_events(tmp_path, monkeypatch):
    dois = ["10.1000/a", "10.1000/b"]
    index = ResultIndex(dois)
    report(tmp_path, dois, "running", index=index)
    html = tmp_path / "report.html"
    csv = tmp_path / "results.csv"
    original = (html.read_bytes(), html.stat().st_mtime_ns, csv.stat().st_mtime_ns)
    def forbidden(*args, **kwargs):
        raise AssertionError("live progress must not reread result.json")
    import paperman.workflow as workflow
    with monkeypatch.context() as patch:
        patch.setattr(workflow, "result_rows", forbidden)
        index.update(row(dois[0], "no_pdf"))
        data = report(tmp_path, dois, "running", index=index, full=False)
        assert data["status_counts"] == {"no_pdf": 1, "pending": 1}
    assert (html.read_bytes(), html.stat().st_mtime_ns, csv.stat().st_mtime_ns) == original
    # Simulate a process dying after canonical result commit but before event append.
    folder = tmp_path / key(dois[1]); folder.mkdir()
    save(folder / "result.json", row(dois[1], "needs_review"))
    final = report(tmp_path, dois, "worker_error", index=index, scan=True)
    assert final["status_counts"] == {"pending": 1, "needs_review": 1}


def make_pdf(root, doi):
    p = root / key(doi) / "pdfs" / "paper.pdf"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"%PDF-test")
    return row(doi)


def test_incremental_export_parallel_does_not_scan_directory_or_duplicate_list(tmp_path, monkeypatch):
    root = tmp_path / "task"; root.mkdir()
    dest = configure(root, tmp_path / "pdfs")
    export_rows(root, dest, [])
    rows = [make_pdf(root, f"10.1000/{i}") for i in range(12)]
    original = Path.glob
    def no_scan(path, pattern):
        if path == dest:
            raise AssertionError("incremental export must not scan PDF directory")
        return original(path, pattern)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", no_scan)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda r: export_rows(root, dest, [r], reconcile=False), rows * 2))
    listed = (dest / "downloaded_dois.txt").read_text().splitlines()
    assert len(listed) == len(set(listed)) == 12
    assert export_rows(root, dest, [])['total_pdfs'] == 12


def test_export_recovers_interrupted_commit_and_reconciles_external_deletion(tmp_path, monkeypatch):
    import paperman.flat_export as module
    root = tmp_path / "task"; root.mkdir()
    dest = configure(root, tmp_path / "pdfs")
    export_rows(root, dest, [])
    record = make_pdf(root, "10.1000/a")
    original = module._write_json
    def crash(path, value):
        if not value.get("dirty"):
            raise OSError("simulated crash before clean marker")
        original(path, value)
    with monkeypatch.context() as patch:
        patch.setattr(module, "_write_json", crash)
        with pytest.raises(OSError):
            export_rows(root, dest, [record], reconcile=False)
    assert export_rows(root, dest, [record], reconcile=False)["total_pdfs"] == 1
    assert (dest / "downloaded_dois.txt").read_text().splitlines() == [record["doi"]]
    next(dest.glob("*.pdf")).unlink()
    assert export_rows(root, dest, [], reconcile=True)["total_pdfs"] == 0
    assert (dest / "downloaded_dois.txt").read_text() == ""
