import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from paperman.flat_export import configure, export_rows, filename


def make_row(root, doi, status="verified"):
    folder = root / hashlib.sha256(doi.encode()).hexdigest() / "pdfs"
    folder.mkdir(parents=True)
    (folder / "original.pdf").write_bytes(b"%PDF-test")
    return {"doi": doi, "status": "downloaded" if status == "verified" else "needs_review",
            "audit": [{"path": "pdfs/original.pdf", "status": status}]}


def test_flat_export_resume_and_encoding(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    dest = configure(root, tmp_path / "2026-11-03")
    rows = [make_row(root, "10.1234/a@b:c"), make_row(root, "10.1234/other", "needs_review")]
    export_rows(root, dest, rows)
    export_rows(root, dest, rows)
    assert filename(rows[0]["doi"]) == "10.1234@a%40b%3Ac.pdf"
    assert len(list(dest.glob("*.pdf"))) == 1
    assert (dest / "downloaded_dois.txt").read_text().splitlines() == [rows[0]["doi"]]
    assert (dest / "needs_review_dois.txt").read_text().strip() == ""
    assert configure(root) == dest


def test_workers_keep_complete_list(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    dest = configure(root)
    rows = [make_row(root, f"10.1234/{i}") for i in range(8)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda r: export_rows(root, dest, [r]), rows))
    assert len((dest / "downloaded_dois.txt").read_text().splitlines()) == 8


def test_invalid_excluded_and_movable_config(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    dest = configure(root)
    row = make_row(root, "10.1234/bad")
    row["status"] = "invalid_pdf"
    export_rows(root, dest, [row])
    assert not list(dest.glob("*.pdf"))
    assert not Path(json.loads((root / "export.json").read_text())["directory"]).is_absolute()
