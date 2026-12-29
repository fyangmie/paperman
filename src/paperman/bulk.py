"""Portable, bounded native PDF batches. Supported on POSIX (Linux/WSL)."""

import argparse, collections, csv, hashlib, json, os, signal, subprocess, sys, time
from pathlib import Path
import yaml
from pypdf import PdfReader
from pypdf.errors import DependencyError, LimitReachedError
from paperman.task_index import ResultIndex, append_change
from paperman.deferred import DeferredQueue, cooling_events


def save(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def key(doi):
    return hashlib.sha256(doi.encode()).hexdigest()


def result_rows(root, dois):
    """Avoid a remote stat for every unstarted DOI on large SSHFS tasks."""
    with os.scandir(root) as entries:
        names = {entry.name for entry in entries}
    for doi in dois:
        name = key(doi)
        row = None
        if name in names:
            try:
                row = json.loads((root / name / "result.json").read_text())
                row.setdefault("doi", doi)
            except FileNotFoundError:
                pass  # Worker has created its directory but not a result yet.
        yield doi, row


def audit(folder, doi):
    from paperman.identity import verify, cached_decision, target_for
    metadata=target_for(doi)
    records=[]
    for path in sorted((folder / "pdfs").glob("*.pdf")):
        record=cached_decision(path,metadata)
        if record is None:
            record,_=verify(path,metadata,reader_factory=PdfReader)
        records.append({**record,"path":str(path.relative_to(folder))})
    return records

def summary(root, dois, report_dir=None, index=None):
    if index is None:
        index = ResultIndex(dois, (row for _, row in result_rows(root, dois)))
    counts = index.counts
    data = {
        "selected": len(dois),
        "processed": sum(counts.values()),
        "status_counts": index.statuses(),
        "saved_pdf_papers": counts["downloaded"],
        "review_pdf_papers": counts["needs_review"],
        "verified_pdf_papers": index.verified,
        "download_sources": dict(+index.sources),
    }
    save((report_dir or root) / "summary.json", data)
    return data


def run_bounded(command, timeout, log, env):
    with log.open("w") as stream:
        child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            return child.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            stop(child)
            return child.returncode, True
        except BaseException:
            stop(child)
            raise


def run_progress_rounds(command, timeout, log, env, folder, rounds=1, stalled_retries=0):
    """Retry retained PMC bytes while progress continues, with finite limits."""
    stalls = 0
    for number in range(1, rounds + 1):
        before = {p.name: p.stat().st_size for p in (folder / "pdfs").glob(".pmc-*.part")}
        current_log = log if number == 1 else log.with_name(f"console-round-{number}.log")
        rc, expired = run_bounded(command, timeout, current_log, env)
        if not expired and rc == 0 and any((folder / "pdfs").glob("*.pdf")):
            return rc, expired
        after = {p.name: p.stat().st_size for p in (folder / "pdfs").glob(".pmc-*.part")}
        progressed = any(size > before.get(name, 0) for name, size in after.items())
        stalls = 0 if progressed else stalls + 1
        again = number < rounds and (progressed or stalls <= stalled_retries)
        with (log.parent / "continuation.jsonl").open("a") as stream:
            stream.write(json.dumps({"round": number, "bytes_before": sum(before.values()),
                         "bytes_after": sum(after.values()), "progressed": progressed,
                         "requeued": again, "returncode": rc, "expired": expired}) + "\n")
        if not again:
            return rc, expired
        time.sleep(2 if progressed else min(60, 15 * stalls))
    return rc, expired


def stop(child):
    if child.poll() is not None:
        return
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, help="Separate worker logs and summaries from the shared document output")
    parser.add_argument("--export-dir", type=Path, help="Flat DOI-named PDFs; defaults to a persistent dated sibling folder")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--progress-rounds", type=int, default=int(os.environ.get("PAPERMAN_PROGRESS_ROUNDS", "1")),
                        help="Maximum bounded rounds per DOI, continuing retained PMC partials")
    parser.add_argument("--stalled-retries", type=int, default=int(os.environ.get("PAPERMAN_STALLED_RETRIES", "0")),
                        help="Extra rounds allowed without partial-byte progress")
    parser.add_argument("--identity-api", action="store_true", help="Use configured DeepSeek only for uncertain candidates; incurs API charges")
    parser.add_argument("--report-only", action="store_true", help="Rebuild summary from latest per-DOI results")
    parser.add_argument("--deferred-retries", type=int, default=2)
    parser.add_argument("--retry-deferred", action="store_true", help="Only retry saved cooldown-deferred papers")
    parser.add_argument("--sources", default="open_access,arxiv,pmc,scihub,publisher,arxiv_title",
                        help="Comma-separated ordered sources; arxiv_title, if included, must be last")
    parser.add_argument("--source-budgets", default=os.environ.get("PAPERMAN_SOURCE_BUDGETS", "{}"),
                        help='JSON of per-source wall-clock seconds per round (Linux/WSL)')
    parser.add_argument("--retries", type=int, default=1, help="Extra rounds before final title lookup")
    args = parser.parse_args()
    from paperman.utils.deadline import source_budgets
    try:
        source_budgets(args.source_budgets)
    except (ValueError, TypeError) as exc:
        parser.error(str(exc))
    os.environ["PAPERMAN_SOURCE_BUDGETS"] = args.source_budgets
    from paperman.downloaders.pipeline import DownloadPipeline
    try:
        DownloadPipeline(args.sources.split(","))
    except ValueError as exc:
        parser.error(str(exc))
    if args.retries < 0 or args.deferred_retries < 0:
        parser.error("retries must be nonnegative")
    if args.progress_rounds < 1 or args.stalled_retries < 0:
        parser.error("progress-rounds must be positive and stalled-retries nonnegative")
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    root = args.output.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    from paperman.flat_export import configure, export_rows
    export_dir = configure(root, args.export_dir)
    state = args.state_dir.expanduser().resolve() if args.state_dir else root
    state.mkdir(parents=True, exist_ok=True)
    dois = list(dict.fromkeys(x.strip() for x in args.input.read_text().splitlines() if x.strip()))
    with (state / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Another task is using this output directory")
        if args.report_only:
            print(json.dumps(summary(root, dois, state)))
            return
        save(
            state / "run.json", {"input_dois": dois, "timeout": args.timeout, "sources": args.sources.split(","), "retries": args.retries, "source_budgets": json.loads(args.source_budgets), "python": sys.version, "state": "running"}
        )
        from paperman.remote_resume import load_snapshot, pending_order
        snapshot = load_snapshot(root, export_dir)
        if snapshot is not None:
            allowed = set(dois)
            index = ResultIndex(dois, (r for r in snapshot['rows'] if r['doi'] in allowed))
        else:
            index = ResultIndex(dois, (row for _, row in result_rows(root, dois)))
        change_log = os.environ.get("PAPERMAN_CHANGE_LOG")
        def record(row):
            save(root / key(row["doi"]) / "result.json", row)
            index.update(row)
            if change_log:
                append_change(Path(change_log), row)
        summary(root, dois, state, index=index)
        selected = [doi for doi in dois if index.rows.get(doi, {}).get("deferred_pending")] if args.retry_deferred else dois
        if snapshot is not None:
            verified = set(snapshot['eligible'])
            selected = list(pending_order([d for d in selected if d not in verified], index.rows))
            print(json.dumps({'resume': 'server_verified', 'skipped_existing': len(set(dois) & verified),
                              'scheduled': len(selected)}), flush=True)
        queue = DeferredQueue(selected, retries=args.deferred_retries)
        for doi in queue:
            folder = root / key(doi)
            folder.mkdir(exist_ok=True)
            with (folder / ".download.lock").open("a") as doi_lock:
                try:
                    fcntl.flock(doi_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    parser.error(f"Another worker is processing {doi}; use disjoint DOI lists")
                result = folder / "result.json"
                previous = json.loads(result.read_text()) if result.exists() else {}
                files = audit(folder, doi)
                if (
                    previous.get("status") == "downloaded"
                    and files
                    and any(x["status"] == "verified" for x in files)
                ):
                    previous.update(
                        pdf_files=[x["path"] for x in files],
                        audit=files,
                        status="downloaded" if any(x["status"] == "verified" for x in files) else "needs_review",
                    )
                    record(previous)
                    export_rows(root, export_dir, [previous], reconcile=False)
                    summary(root, dois, state, index=index)
                    print(
                        json.dumps({"doi": doi, "status": "skipped_existing", "validation": previous["status"]}), flush=True
                    )
                    continue
                attempt_dir = folder / "attempts" / str(time.time_ns())
                attempt_dir.mkdir(parents=True)
                inp = attempt_dir / "doi.txt"
                inp.write_text(doi + "\n")
                tsv = attempt_dir / "native_results.tsv"
                env = os.environ.copy()
                env["PAPERMAN_DIAGNOSTICS"] = str(attempt_dir / "requests.jsonl")
                env["PAPERMAN_CURRENT_DOI"] = doi
                env["PAPERMAN_STAGES"] = str(attempt_dir / "stages.jsonl")
                env["PAPERMAN_SOURCES"] = args.sources
                env["PAPERMAN_RETRIES"] = str(args.retries)
                if args.identity_api:
                    env["PAPERMAN_IDENTITY_API"] = "1"
                started = time.monotonic()
                try:
                    rc, expired = run_progress_rounds(
                        [
                            sys.executable,
                            "-u",
                            "-m",
                            "paperman",
                            "batch",
                            str(inp),
                            "--output",
                            str(folder / "pdfs"),
                            "--log",
                            str(tsv),
                        ],
                        args.timeout,
                        attempt_dir / "console.log",
                        env, folder, args.progress_rounds, args.stalled_retries,
                    )
                except KeyboardInterrupt:
                    record({"doi": doi, "status": "interrupted", "attempt": str(attempt_dir.relative_to(root))})
                    save(state / "run.json", {"input_dois": dois, "state": "interrupted", "current_doi": doi})
                    summary(root, dois, state, index=index)
                    raise
                status = "timeout" if expired else "process_error" if rc else "no_pdf"
                source = None
                files = audit(folder, doi)
                if not expired and not rc and tsv.exists():
                    with tsv.open() as stream:
                        rows = list(csv.DictReader(stream, delimiter="\t"))
                    if rows and rows[0].get("pdf") == "yes":
                        status = (
                            "downloaded"
                            if any(x["status"] == "verified" for x in files)
                            else "needs_review"
                            if any(x["status"] == "needs_review" for x in files)
                            else "invalid_pdf"
                        )
                    elif rows and rows[0].get("status") == "failure":
                        status = "metadata_failed"
                for pdf in (folder / "pdfs").glob("*.pdf"):
                    meta = pdf.with_suffix(".yaml")
                    if meta.exists():
                        source = (yaml.safe_load(meta.read_text()) or {}).get("sources", {}).get("pdf")
                stage_path = attempt_dir / "stages.jsonl"
                events = []
                if stage_path.exists():
                    for line in stage_path.read_text().splitlines():
                        try:
                            events.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass  # A killed process may leave a partial final event.
                metadata = next((e for e in events if e.get("stage") == "metadata" and e.get("outcome") == "found"), {})
                last = events[-1] if events else {}
                row = {
                    "article_publisher": metadata.get("publisher", ""),
                    "article_journal": metadata.get("journal", ""),
                    "metadata_source": metadata.get("source", ""),
                    "failure_stage": None if status in ("downloaded", "needs_review") else last.get("stage", "startup"),
                    "last_source": last.get("source"),
                    "sources": args.sources.split(","),
                    "retries": args.retries,
                    "doi": doi,
                    "status": status,
                    "seconds": round(time.monotonic() - started, 2),
                    "returncode": rc,
                    "download_source": source,
                    "pdf_files": [x["path"] for x in files],
                    "audit": files,
                    "attempt": str(attempt_dir.relative_to(root)),
                }
                pending_candidates=list((folder / "identity_candidates" / "needs_review").rglob("*.pdf"))
                rejected_candidates=list((folder / "identity_candidates" / "rejected").rglob("*.pdf"))
                row["identity_candidate_files"]=[str(p.relative_to(folder)) for p in pending_candidates+rejected_candidates]
                if status not in ("downloaded","needs_review") and pending_candidates:
                    row.update(status="needs_review",failure_stage="identity")
                elif status not in ("downloaded","needs_review") and rejected_candidates:
                    row.update(status="wrong_pdf",failure_stage="identity")
                postponed = cooling_events(events)
                if row["status"] != "downloaded" and postponed:
                    ready = min(e.get("retry_at") or time.time() + 120 for e in postponed)
                    queued = queue.defer(doi, ready)
                    row.update(deferred_sources=postponed, deferred_pending=True,
                               retry_after=ready, deferred_retry_queued=queued,
                               deferred_retry_round=queue.rounds.get(doi, 0))
                    if row["status"] not in ("needs_review", "wrong_pdf", "invalid_pdf"):
                        row.update(status="deferred", failure_stage="source_cooldown")
                record(row)
                export_rows(root, export_dir, [row], reconcile=False)
                with (state / "attempts.jsonl").open("a") as stream:
                    stream.write(json.dumps(row) + "\n")
                summary(root, dois, state, index=index)
                print(json.dumps(row), flush=True)
        save(state / "run.json", {"input_dois": dois, "timeout": args.timeout, "sources": args.sources.split(","), "retries": args.retries, "state": "completed"})
        summary(root, dois, state, index=index if snapshot is not None else None)
        if snapshot is None:
            export_rows(root, export_dir, [], reconcile=True)


if __name__ == "__main__":
    main()
