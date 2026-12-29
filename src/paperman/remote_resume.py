"""Fresh per-run server-side verification for SSHFS tasks; no PDF copies locally."""
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import uuid
from collections import deque


def discover(root, destination):
    result = subprocess.run(['findmnt', '-J', '-T', str(root), '-o', 'TARGET,SOURCE,FSTYPE'], capture_output=True, text=True, timeout=10)
    if result.returncode:
        return None
    mount = json.loads(result.stdout)['filesystems'][0]
    if mount['fstype'] != 'fuse.sshfs':
        return None
    host, remote = mount['source'].split(':', 1)
    base = Path(mount['target'])
    if not destination.is_relative_to(base):
        raise ValueError('SSHFS task and export must share a mount for remote verification')
    control = None
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc / 'cmdline').read_bytes().decode().split('\0')
        except (OSError, UnicodeError):
            continue
        if Path(args[0]).name != 'sshfs' or str(base) not in args:
            continue
        for option in args:
            for value in option.split(','):
                if value.startswith('ControlPath='):
                    control = value.split('=', 1)[1]
    if not control or not Path(control).exists():
        raise ValueError('SSHFS authenticated session unavailable; reconnect with remote_storage.sh')
    return {'host': host, 'control': control, 'root': str(Path(remote) / root.relative_to(base)),
            'destination': str(Path(remote) / destination.relative_to(base))}


def collect(route, root, destination, dois):
    from paperman.cache import cache_dir
    from paperman.identity import VERSION, BAD_HASHES
    from paperman import remote_scan
    targets = {}
    database = cache_dir() / 'papers.db'
    allowed = set(dois)
    if database.exists():
        conn = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            for doi, data in conn.execute('SELECT doi, data FROM papers'):
                if doi in allowed:
                    paper = json.loads(data)
                    targets[doi] = {'doi': doi, 'title': paper.get('title', ''), 'authors': paper.get('authors', []), 'year': paper.get('year')}
        finally:
            conn.close()
    config = dict(route, dois=dois, targets=targets, identity_version=VERSION, bad_hashes=list(BAD_HASHES),
                  local_root=str(root), local_destination=str(destination))
    print(json.dumps({'phase': 'server_verification', 'state': 'started'}), flush=True)
    command = ['ssh', '-S', route['control'], '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               route['host'], 'python3 -c ' + shlex.quote(Path(remote_scan.__file__).read_text())]
    result = subprocess.run(command, input=json.dumps(config), capture_output=True, text=True, timeout=1800)
    if result.returncode:
        raise RuntimeError('Server verification failed: ' + result.stderr[-1500:])
    snapshot = json.loads(result.stdout)
    if snapshot['errors'] or snapshot['duplicate_groups']:
        raise ValueError('Server verification found integrity conflicts: ' + json.dumps({'errors': snapshot['errors'][:10], 'duplicate_groups': snapshot['duplicate_groups']}))
    snapshot.update(local_root=str(root), local_destination=str(destination), run_id=uuid.uuid4().hex)
    print(json.dumps({'phase': 'server_verification', 'state': 'completed', 'checked_pdfs': snapshot['checked_pdfs'],
                      'fast_skip': len(snapshot['eligible']), 'seconds': snapshot['seconds']}), flush=True)
    return snapshot


def save_snapshot(snapshot):
    from paperman.cache import cache_dir
    directory = cache_dir() / 'resume'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (snapshot['run_id'] + '.json')
    path.write_text(json.dumps(snapshot))
    path.chmod(0o600)
    return path


def load_snapshot(root, destination):
    value = os.environ.get('PAPERMAN_RESUME_SNAPSHOT')
    if not value:
        return None
    snapshot = json.loads(Path(value).read_text())
    if (snapshot['run_id'] != os.environ.get('PAPERMAN_RESUME_RUN_ID')
            or snapshot['local_root'] != str(root) or snapshot['local_destination'] != str(destination)):
        raise ValueError('Resume snapshot does not belong to this run/task')
    return snapshot


def pending_order(dois, rows):
    """Four first attempts per old failure, so neither queue is starved."""
    fresh = deque(d for d in dois if d not in rows)
    retry = deque(d for d in dois if d in rows)
    while fresh or retry:
        for _ in range(4):
            if fresh:
                yield fresh.popleft()
        if retry:
            yield retry.popleft()
