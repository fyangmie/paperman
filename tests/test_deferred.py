from paperman.deferred import DeferredQueue, cooling_events
from paperman.task_index import ResultIndex
from paperman.workflow import report


def test_waiting_retry_does_not_block_other_dois_and_is_bounded():
    now = [0]
    def sleep(seconds):
        assert seconds <= 5
        now[0] += seconds
    queue = DeferredQueue(["a", "b"], retries=2, clock=lambda: now[0], sleep=sleep)
    stream = iter(queue)
    assert next(stream) == "a"
    assert queue.defer("a", 120)
    assert next(stream) == "b"
    assert next(stream) == "a" and now[0] == 120
    assert queue.defer("a", 240)
    assert next(stream) == "a" and now[0] == 240
    assert not queue.defer("a", 360)
    assert list(stream) == []


def test_deferral_list_and_status_clear_on_success(tmp_path):
    doi = "10.1000/a"
    index = ResultIndex([doi], [{"doi": doi, "status": "deferred", "deferred_pending": True}])
    report(tmp_path, [doi], "running", index=index)
    assert (tmp_path / "deferred_dois.txt").read_text() == doi + "\n"
    index.update({"doi": doi, "status": "downloaded", "audit": [{"status": "verified"}]})
    data = report(tmp_path, [doi], "completed", index=index)
    assert data["status_counts"] == {"downloaded": 1}
    assert not (tmp_path / "deferred_dois.txt").read_text()


def test_latest_deferral_per_host():
    events = [{"stage": "source_deferred", "source": "publisher", "host": "a", "retry_at": t} for t in [100, 200]]
    assert cooling_events(events)[0]["retry_at"] == 200


def test_bulk_automatically_retries_deferred_and_keeps_canonical_results(tmp_path, monkeypatch):
    import json
    import sys
    import time
    from pathlib import Path
    from paperman import bulk, flat_export
    dois = ["10.1000/a", "10.1000/b"]
    inp = tmp_path / "input.txt"; inp.write_text("\n".join(dois))
    root = tmp_path / "task"
    calls = []
    completed = set()
    now = [time.time()]
    monkeypatch.setattr(bulk, "DeferredQueue", lambda selected, retries: DeferredQueue(
        selected, retries, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)))
    def run(command, timeout, log, env, folder, *args):
        doi = env["PAPERMAN_CURRENT_DOI"]
        calls.append(doi)
        tsv = Path(command[command.index("--log") + 1])
        if calls.count(doi) == 1 and doi == dois[0]:
            Path(env["PAPERMAN_STAGES"]).write_text(json.dumps({"stage": "source_deferred", "source": "publisher", "host": "example", "retry_at": now[0] + 10}) + "\n")
            tsv.write_text("pdf\tstatus\nno\tsuccess\n")
        else:
            completed.add(doi)
            tsv.write_text("pdf\tstatus\nyes\tsuccess\n")
        return 0, False
    monkeypatch.setattr(bulk, "run_progress_rounds", run)
    monkeypatch.setattr(bulk, "audit", lambda folder, doi: [{"status": "verified", "path": "pdfs/a.pdf"}] if doi in completed else [])
    monkeypatch.setattr(flat_export, "export_rows", lambda *a, **kw: None)
    argv = ["paperman-bulk", str(inp), "--output", str(root), "--export-dir", str(tmp_path / "pdfs")]
    monkeypatch.setattr(sys, "argv", argv)
    bulk.main()
    assert calls == [dois[0], dois[1], dois[0]]
    result = json.loads((root / bulk.key(dois[0]) / "result.json").read_text())
    assert result["status"] == "downloaded" and not result.get("deferred_pending")
    # A normal resume audits and skips successful files; deferred-only has no work.
    bulk.main()
    monkeypatch.setattr(sys, "argv", argv + ["--retry-deferred"])
    bulk.main()
    assert len(calls) == 3


def test_bulk_persists_exhausted_cooldown_for_later_command(tmp_path, monkeypatch):
    import json
    import sys
    from pathlib import Path
    from paperman import bulk, flat_export
    doi = "10.1000/a"
    inp = tmp_path / "input.txt"; inp.write_text(doi)
    root = tmp_path / "task"
    def run(command, timeout, log, env, folder, *args):
        Path(env["PAPERMAN_STAGES"]).write_text(json.dumps({"stage": "source_deferred", "retry_at": 9999999999}) + "\n")
        return 0, False
    monkeypatch.setattr(bulk, "run_progress_rounds", run)
    monkeypatch.setattr(bulk, "audit", lambda *a: [])
    monkeypatch.setattr(flat_export, "export_rows", lambda *a, **kw: None)
    monkeypatch.setattr(sys, "argv", ["bulk", str(inp), "--output", str(root), "--export-dir", str(tmp_path / "pdfs"), "--deferred-retries", "0"])
    bulk.main()
    result = json.loads((root / bulk.key(doi) / "result.json").read_text())
    assert result["status"] == "deferred" and result["deferred_pending"]
    assert result["deferred_retry_queued"] is False
