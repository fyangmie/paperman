import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest
from paperman.remote_scan import scan
from paperman.remote_resume import load_snapshot, pending_order
from paperman.identity import VERSION
from paperman.flat_export import filename
from paperman.bulk import key


def setup_task(tmp_path, doi='10.1000/a', content=b'%PDF-sample'):
    root = tmp_path / 'task'; root.mkdir(exist_ok=True)
    dest = tmp_path / 'pdfs'; dest.mkdir(exist_ok=True)
    folder = root / key(doi) / 'pdfs'; folder.mkdir(parents=True)
    pdf = folder / 'a.pdf'; pdf.write_bytes(content)
    exported = dest / filename(doi); exported.write_bytes(content)
    target = {'doi': doi, 'title': 'Target article title', 'authors': ['Ann Smith'], 'year': 2020}
    audit = {'status': 'verified', 'version': VERSION, 'sha256': hashlib.sha256(content).hexdigest(), 'target': target}
    pdf.with_suffix('.identity.json').write_text(json.dumps(audit))
    (folder.parent / 'result.json').write_text(json.dumps({'doi': doi, 'status': 'downloaded', 'audit': [dict(audit, path='pdfs/a.pdf')]}))
    (root / 'export.json').write_text(json.dumps({'directory': '../pdfs', 'pdf_only': True}))
    config = {'root': str(root), 'destination': str(dest), 'dois': [doi], 'targets': {doi: target},
              'identity_version': VERSION, 'bad_hashes': [], 'local_root': '/mount/task', 'local_destination': '/mount/pdfs'}
    return config, pdf, exported


def test_server_checks_both_copies_and_reconciles_lists(tmp_path):
    config, pdf, exported = setup_task(tmp_path)
    result = scan(config)
    assert result['eligible'] == ['10.1000/a'] and not result['errors']
    assert result['checked_pdfs'] == 1 and result['rows'][0]['verified']
    assert (tmp_path / 'task/downloaded_dois.txt').read_text() == '10.1000/a\n'
    assert json.loads((tmp_path / '.pdfs.export-index.json').read_text())['lists_dir'] == '/mount/task'


@pytest.mark.parametrize('which', ['source', 'export'])
def test_corruption_is_never_fast_skipped(tmp_path, which):
    config, pdf, exported = setup_task(tmp_path)
    (pdf if which == 'source' else exported).write_bytes(b'%PDF-wrong')
    result = scan(config)
    assert result['errors'] and not result['eligible']
    assert not (tmp_path / 'task/downloaded_dois.txt').exists()


@pytest.mark.parametrize('change', ['metadata', 'version', 'sidecar', 'missing_export', 'missing_source'])
def test_changed_identity_or_missing_files_use_ordinary_recovery(tmp_path, change):
    config, pdf, exported = setup_task(tmp_path)
    if change == 'metadata': config['targets']['10.1000/a']['title'] = 'Changed title'
    elif change == 'version': config['identity_version'] = 'new-version'
    elif change == 'sidecar': pdf.with_suffix('.identity.json').unlink()
    elif change == 'missing_export': exported.unlink()
    else: pdf.unlink()
    result = scan(config)
    assert not result['eligible']


def test_cross_doi_duplicate_and_path_escape_rejected(tmp_path):
    config, pdf, exported = setup_task(tmp_path)
    other, _, _ = setup_task(tmp_path, '10.1000/b')
    config['dois'] += other['dois']; config['targets'].update(other['targets'])
    result = scan(config)
    assert list(result['duplicate_groups'].values()) == [['10.1000/a', '10.1000/b']]
    p = pdf.parent.parent / 'result.json'; row = json.loads(p.read_text())
    row['audit'][0]['path'] = '../../../outside.pdf'; p.write_text(json.dumps(row))
    with pytest.raises(ValueError, match='Unsafe'):
        scan(config)


def test_snapshot_is_bound_to_run_and_task(tmp_path, monkeypatch):
    root = tmp_path / 'task'; dest = tmp_path / 'pdfs'; p = tmp_path / 'snapshot.json'
    p.write_text(json.dumps({'run_id': 'fresh', 'local_root': str(root), 'local_destination': str(dest)}))
    monkeypatch.setenv('PAPERMAN_RESUME_SNAPSHOT', str(p))
    monkeypatch.setenv('PAPERMAN_RESUME_RUN_ID', 'stale')
    with pytest.raises(ValueError): load_snapshot(root, dest)
    monkeypatch.setenv('PAPERMAN_RESUME_RUN_ID', 'fresh')
    assert load_snapshot(root, dest)['run_id'] == 'fresh'
    with pytest.raises(ValueError): load_snapshot(root / 'other', dest)


def test_new_and_failed_dois_both_make_progress():
    assert list(pending_order(['old1', 'old2', 'a', 'b', 'c', 'd', 'e'], {'old1': {}, 'old2': {}})) == ['a', 'b', 'c', 'd', 'old1', 'e', 'old2']


def test_bulk_server_verified_success_skips_pdf_reads_and_export(tmp_path, monkeypatch):
    from paperman import bulk, remote_resume, flat_export
    doi = '10.1000/a'; inp = tmp_path / 'input.txt'; inp.write_text(doi)
    snapshot = {'rows': [{'doi': doi, 'status': 'downloaded', 'verified': True}], 'eligible': [doi]}
    monkeypatch.setattr(remote_resume, 'load_snapshot', lambda *args: snapshot)
    monkeypatch.setattr(bulk, 'result_rows', Mock(side_effect=AssertionError('No remote per-result reads')))
    monkeypatch.setattr(bulk, 'audit', Mock(side_effect=AssertionError('No duplicate PDF hashing')))
    monkeypatch.setattr(flat_export, 'export_rows', Mock(side_effect=AssertionError('No redundant export lock')))
    monkeypatch.setattr(sys, 'argv', ['bulk', str(inp), '--output', str(tmp_path / 'task'), '--export-dir', str(tmp_path / 'pdfs')])
    bulk.main()
    result = json.loads((tmp_path / 'task/summary.json').read_text())
    assert result['saved_pdf_papers'] == 1 and result['verified_pdf_papers'] == 1


def test_final_report_uses_server_hashes_without_pdf_reads(tmp_path, monkeypatch):
    from paperman import workflow
    doi = '10.1000/a'
    snapshot = {'rows': [{'doi': doi, 'status': 'downloaded', 'verified': True}], 'duplicate_groups': {}}
    monkeypatch.setattr(workflow, 'result_rows', Mock(side_effect=AssertionError('No SSHFS scan')))
    result = workflow.report(tmp_path, [doi], 'completed', scan=True, snapshot=snapshot)
    assert result['saved_pdf_papers'] == 1 and result['duplicate_groups'] == {}
