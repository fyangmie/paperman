"""Standalone stdlib-only server scan, sent over an authenticated SSH connection."""
import collections
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import quote, unquote


def digest(path):
    before = path.stat()
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('File changed during verification: ' + str(path))
    return h.hexdigest()


def scan(config):
    started = time.monotonic()
    root = Path(config['root']).expanduser().resolve()
    dest = Path(config['destination']).expanduser().resolve()
    allowed = set(config['dois'])
    rows, eligible, errors = [], [], []
    hashes = collections.defaultdict(set)
    checked = 0
    fields = ('doi', 'status', 'article_publisher', 'download_source', 'failure_stage', 'deferred_pending', 'retry_after')
    for entry in root.iterdir():
        if len(entry.name) != 64 or any(c not in '0123456789abcdef' for c in entry.name):
            continue
        if not entry.resolve().is_relative_to(root):
            raise ValueError('Unsafe task directory')
        try:
            row = json.loads((entry / 'result.json').read_text())
        except FileNotFoundError:
            continue
        doi = row['doi']
        if doi not in allowed:
            continue
        if entry.name != hashlib.sha256(doi.encode()).hexdigest():
            raise ValueError('Result DOI/path mismatch')
        compact = {k: row.get(k) for k in fields}
        compact['verified'] = any(a.get('status') == 'verified' for a in row.get('audit', []))
        rows.append(compact)
        if row['status'] != 'downloaded':
            continue
        valid = []
        for item in row.get('audit', []):
            if item.get('status') != 'verified':
                continue
            source = (entry / item['path']).resolve()
            if not source.is_relative_to(entry.resolve()):
                raise ValueError('Unsafe PDF path')
            if not source.is_file():
                continue
            sha = digest(source)
            checked += 1
            hashes[sha].add(doi)
            if sha != item.get('sha256') or sha in config['bad_hashes']:
                errors.append({'doi': doi, 'reason': 'source_hash_changed_or_known_wrong'})
                continue
            try:
                sidecar = json.loads(source.with_suffix('.identity.json').read_text())
            except (FileNotFoundError, ValueError):
                continue
            target = config['targets'].get(doi)
            if (not target or sidecar.get('version') != config['identity_version']
                    or sidecar.get('status') != 'verified' or sidecar.get('sha256') != sha
                    or sidecar.get('target') != target or item.get('target') != target):
                continue
            exported = dest / (quote(doi, safe='-._()').replace('%2F', '@') + '.pdf')
            if not exported.is_file():
                continue  # Ordinary workflow repairs a missing export.
            if not exported.resolve().is_relative_to(dest):
                raise ValueError('Unsafe exported PDF path')
            if not os.path.samefile(source, exported) and digest(exported) != sha:
                errors.append({'doi': doi, 'reason': 'export_hash_mismatch'})
                continue
            valid.append(sha)
        if valid:
            eligible.append(doi)
    duplicates = {h: sorted(v) for h, v in hashes.items() if len(v) > 1}
    if not errors and not duplicates and config.get('reconcile', True):
        # Called while the workflow has no active workers. No PDF is modified.
        with (dest.parent / ('.' + dest.name + '.export.lock')).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            options = json.loads((root / 'export.json').read_text())
            lists = root if options.get('pdf_only') else dest
            names = sorted(unquote(p.stem.replace('@', '/')) for p in dest.glob('*.pdf'))
            review_path = lists / 'needs_review_dois.txt'
            review = set(review_path.read_text().splitlines()) if review_path.exists() else set()
            review.difference_update(names)
            for name, values in [('downloaded_dois.txt', names), ('needs_review_dois.txt', sorted(review))]:
                path = lists / name
                tmp = path.with_suffix('.tmp')
                tmp.write_text(''.join(d + '\n' for d in values))
                tmp.replace(path)
            path = dest.parent / ('.' + dest.name + '.export-index.json')
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps({'count': len(names), 'lists_dir': config['local_root'] if options.get('pdf_only') else config['local_destination'], 'dirty': False}))
            tmp.replace(path)
    return {'rows': rows, 'eligible': eligible, 'errors': errors, 'duplicate_groups': duplicates,
            'checked_pdfs': checked, 'seconds': round(time.monotonic() - started, 3), 'created_at': time.time()}


if __name__ == '__main__':
    import sys
    print(json.dumps(scan(json.load(sys.stdin))))
