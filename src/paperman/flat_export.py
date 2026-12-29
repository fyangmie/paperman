"""Flat DOI-named PDF exports; task state remains available for resume."""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import quote, unquote


def filename(doi):
    # Reversible and safe on Windows too; literal @ and % are escaped.
    name = quote(doi, safe="-._()").replace("%2F", "@") + ".pdf"
    if len(name.encode()) > 240:
        raise ValueError(f"DOI filename exceeds portable length: {doi}")
    return name


def configure(root, destination=None):
    config = root / "export.json"
    with (root / ".export-config.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination is None and config.exists():
            return (root / json.loads(config.read_text())["directory"]).resolve()
        dest = Path(destination).resolve() if destination else root.parent / date.today().isoformat()
        dest.mkdir(parents=True, exist_ok=True)
        temporary = config.with_suffix(".tmp")
        options = json.loads(config.read_text()) if config.exists() else {}
        options["directory"] = os.path.relpath(dest, root)
        temporary.write_text(json.dumps(options, indent=2))
        temporary.replace(config)
        return dest


def _write_json(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    tmp.replace(path)


def export_rows(root, destination, rows, *, reconcile=True):
    rows = [row for row in rows if row.get("status") == "downloaded"]
    if not rows and not reconcile:
        return {"exported_this_call": 0, "directory": str(destination)}
    destination.mkdir(parents=True, exist_ok=True)
    # Lock sits outside the user-facing PDF directory and is shared by workers.
    with (destination.parent / ("." + destination.name + ".export.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = root / "export.json"
        options = json.loads(config.read_text()) if config.exists() else {}
        lists_dir = root if options.get("pdf_only") else destination
        review_path = lists_dir / "needs_review_dois.txt"
        review = set(review_path.read_text().splitlines()) if review_path.exists() else set()
        downloaded_path = lists_dir / "downloaded_dois.txt"
        index_path = destination.parent / ("." + destination.name + ".export-index.json")
        try:
            index = json.loads(index_path.read_text())
        except (FileNotFoundError, ValueError):
            index = {}
        if (reconcile or index.get("dirty", True) or index.get("lists_dir") != str(lists_dir.resolve())
                or not downloaded_path.exists()):
            dois = sorted(unquote(p.stem.replace("@", "/")) for p in destination.glob("*.pdf"))
            review.difference_update(dois)
            for name, values in (("downloaded_dois.txt", dois), ("needs_review_dois.txt", sorted(review))):
                tmp = lists_dir / (name + ".tmp")
                tmp.write_text("".join(d + "\n" for d in values), encoding="utf-8")
                tmp.replace(lists_dir / name)
            index = {"count": len(dois), "lists_dir": str(lists_dir.resolve()), "dirty": False}
            _write_json(index_path, index)
        # A crash after publishing a PDF but before appending its DOI forces a
        # reconciliation on the next export. The shared export lock covers both.
        if rows:
            _write_json(index_path, {**index, "dirty": True})
        added = []
        old_review = set(review)
        count = 0
        for row in rows:
            if row.get("status") != "downloaded":
                continue
            doi = row["doi"]
            folder = root / hashlib.sha256(doi.encode()).hexdigest()
            candidates = sorted(
                (a for a in row.get("audit", []) if a.get("status") == "verified"),
                key=lambda a: a["status"] != "verified",
            )
            if not candidates:
                continue
            item = candidates[0]
            source = (folder / item["path"]).resolve()
            if not source.is_relative_to(folder.resolve()) or not source.is_file():
                raise ValueError(f"Missing or unsafe PDF for {doi}")
            dest = destination / filename(doi)
            if dest.exists() and not os.path.samefile(source, dest):
                if hashlib.sha256(dest.read_bytes()).digest() != hashlib.sha256(source.read_bytes()).digest():
                    raise ValueError(f"Export collision: {dest}")
            elif not dest.exists():
                tmp = destination / ("." + uuid.uuid4().hex + ".tmp")
                try:
                    try:
                        os.link(source, tmp)
                    except OSError:
                        shutil.copy2(source, tmp)
                    tmp.replace(dest)
                    added.append(doi)
                finally:
                    tmp.unlink(missing_ok=True)
            if item["status"] == "verified":
                review.discard(doi)
            else:
                review.add(doi)
            count += 1
        if added:
            with downloaded_path.open("a", encoding="utf-8") as stream:
                stream.write("".join(doi + "\n" for doi in added))
        if review != old_review:
            tmp = review_path.with_suffix(".txt.tmp")
            tmp.write_text("".join(doi + "\n" for doi in sorted(review)), encoding="utf-8")
            tmp.replace(review_path)
        index.update(count=index["count"] + len(added), dirty=False)
        if rows:
            _write_json(index_path, index)
        return {"exported_this_call": count, "total_pdfs": index["count"], "needs_review": len(review), "directory": str(destination)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Existing bulk task root")
    parser.add_argument("--export-dir", type=Path)
    args = parser.parse_args()
    root = args.output.resolve()
    destination = configure(root, args.export_dir)
    rows = (json.loads(p.read_text()) for p in sorted(root.glob("*/result.json")))
    print(json.dumps(export_rows(root, destination, rows), ensure_ascii=False))


if __name__ == "__main__":
    main()
