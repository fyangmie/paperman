import json
import pytest
from paperman.workflow import read_dois, report
from paperman.bulk import key


def test_direct_task_ignores_all_proxy_settings_without_changing_parent(tmp_path, monkeypatch):
    from paperman.workflow import worker_environment
    import os
    import subprocess
    import sys
    for name in ("HTTP_PROXY", "https_proxy", "ALL_PROXY", "PAPERMAN_SCIHUB_PROXY"):
        monkeypatch.setenv(name, "http://unused.invalid:1234")
    private = tmp_path / "private.ini"
    original = "[settings]\nproxy = http://unused.invalid:1234\n[routes]\nexample.com = proxy\n"
    private.write_text(original)
    monkeypatch.setenv("PAPERMAN_CONFIG", str(private))
    env = worker_environment(tmp_path, "direct")
    # Exercise fresh child imports, just as workflow workers do.
    check = '''
from paperman.utils.network import http
from paperman.downloaders.scihub import SciHubDownloader
assert not http.sess.trust_env
assert not http.sess.proxies
assert not http.sess.host_routes
assert not SciHubDownloader().proxy
'''
    subprocess.run([sys.executable, "-c", check], env=env, check=True)
    assert private.read_text() == original
    assert os.environ["HTTP_PROXY"] == "http://unused.invalid:1234"
    configured = worker_environment(tmp_path, "configured")
    assert configured["PAPERMAN_CONFIG"] == str(private)
    assert configured["PAPERMAN_SCIHUB_PROXY"] == "http://unused.invalid:1234"


def test_doi_input_normalization_and_csv(tmp_path):
    p=tmp_path/"input.csv"
    p.write_text('title,DOI\nExample,https://doi.org/10.1000/ABC\nExample2,10.1000/abc\n')
    assert read_dois(p)==["10.1000/abc"]
    p.write_text('title,DOI\nExample,not-a-doi\n')
    with pytest.raises(ValueError):read_dois(p)


def test_jsonl_streaming_deduplicates_and_reports_missing(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    p = tmp_path / "works.jsonl"
    rows = [{"doi": "https://doi.org/10.1000/ABC"}, {"ids": {"doi": "10.1000/abc"}},
            {"doi": None}, {"doi": "10.1000/second", "abstract": {"word": [0]}}]
    p.write_text("\n".join(json.dumps(row) for row in rows))
    def forbidden(*args, **kwargs):
        raise AssertionError("JSONL must not be loaded as one large string")
    monkeypatch.setattr(Path, "read_text", forbidden)
    assert read_dois(p) == ["10.1000/abc", "10.1000/second"]
    assert "skipped 1" in capsys.readouterr().err


@pytest.mark.parametrize("tail", ['{"doi":', '[]', '{"doi": 123}', '{"doi": "bad"}'])
def test_jsonl_rejects_bad_rows_before_starting_downloads(tmp_path, tail):
    p = tmp_path / "works.jsonl"
    p.write_text('{"doi":"10.1000/ok"}\n' + tail)
    with pytest.raises(ValueError, match="line 2"):
        read_dois(p)


def test_jsonl_detects_input_replaced_during_read(tmp_path, monkeypatch):
    from pathlib import Path
    p = tmp_path / "works.jsonl"
    p.write_text('{"doi":"10.1000/ok"}\n')
    original = Path.stat
    calls = 0
    def changed(path, *args, **kwargs):
        nonlocal calls
        if path == p:
            calls += 1
            if calls == 2:
                with p.open("a") as stream:
                    stream.write('\n')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", changed)
    with pytest.raises(ValueError, match="changed while"):
        read_dois(p)


def test_report_excludes_unverified_and_escapes_html(tmp_path):
    doi="10.1000/example";folder=tmp_path/key(doi);folder.mkdir()
    (folder/"result.json").write_text(json.dumps({"doi":doi,"status":"needs_review","article_publisher":"<script>bad</script>"}))
    data=report(tmp_path,[doi],"completed",scan=True)
    assert data["saved_pdf_papers"]==0
    assert data["duplicate_groups"]=={}
    assert "<script>" not in (tmp_path/"report.html").read_text()


def test_remote_summary_reads_only_started_tasks_and_refreshes(tmp_path, monkeypatch):
    from pathlib import Path
    from paperman.bulk import summary
    dois = [f"10.1000/{i}" for i in range(1000)]
    folder = tmp_path / key(dois[0]); folder.mkdir()
    (folder / "result.json").write_text(json.dumps({"doi": dois[0], "status": "no_pdf"}))
    # All nonexistent DOI paths would incur SFTP calls with the former approach.
    original_read = Path.read_text
    read_count = 0
    def checked_read(path, *args, **kwargs):
        nonlocal read_count
        if path.name == "result.json":
            read_count += 1
            assert path.parent.name in {key(dois[0]), key(dois[1])}
        return original_read(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", checked_read)
    def forbidden_stat(*args, **kwargs):
        raise AssertionError("No per-DOI existence probes")
    monkeypatch.setattr(Path, "exists", forbidden_stat)
    assert summary(tmp_path, dois)["processed"] == 1
    assert read_count == 1
    counts = report(tmp_path, dois, "running")["status_counts"]
    assert counts == {"no_pdf": 1, "pending": 999}
    new = tmp_path / key(dois[1]); new.mkdir()
    # A directory without a completed result is still pending.
    assert summary(tmp_path, dois)["processed"] == 1
    (new / "result.json").write_text(json.dumps({"doi": dois[1], "status": "no_pdf"}))
    assert summary(tmp_path, dois)["processed"] == 2


def test_report_detects_cross_doi_duplicate(tmp_path):
    dois=["10.1000/a","10.1000/b"]
    for doi in dois:
        folder=tmp_path/key(doi);folder.mkdir();(folder/"a.pdf").write_bytes(b"same-pdf")
        (folder/"result.json").write_text(json.dumps({"doi":doi,"status":"downloaded","audit":[{"status":"verified","path":"a.pdf"}]}))
    data=report(tmp_path,dois,"completed",scan=True)
    assert list(data["duplicate_groups"].values())==[dois]


def test_pdf_only_exports_lists_in_task_directory(tmp_path):
    from paperman.flat_export import configure, export_rows
    task=tmp_path/'task';task.mkdir();dest=tmp_path/'pdfs'
    (task/'export.json').write_text(json.dumps({'directory':'../pdfs','pdf_only':True}))
    configure(task,dest)
    export_rows(task,dest,[])
    assert list(dest.iterdir())==[]
    assert (task/'downloaded_dois.txt').exists()
    assert json.loads((task/'export.json').read_text())['pdf_only'] is True
