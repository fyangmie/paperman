"""Exercise the mount launcher without passwords, network, or real mounts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("failure", ["sftp", "sshfs", ""])
def test_remote_storage_reuses_auth_and_stops_before_workflow_on_failure(tmp_path, failure):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = "#!" + sys.executable + "\n" + '''
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps([name, sys.argv[1:]]) + '\\n')
mounted = Path(os.environ['MOUNTED'])
if name == 'mountpoint':
    sys.exit(0 if mounted.exists() else 1)
if name == 'findmnt':
    if mounted.exists():
        print('fuse.sshfs' if 'FSTYPE' in sys.argv else 'example:papers/batch')
    sys.exit(0 if mounted.exists() else 1)
if name == 'sftp':
    sys.stdin.read()
if name == os.environ['FAILURE']:
    print('simulated connection failure', file=sys.stderr)
    sys.exit(23)
if name == 'sshfs':
    mounted.touch()
'''
    for name in ("ssh", "sftp", "sshfs", "mountpoint", "findmnt", "paperman-run"):
        path = bindir / name
        path.write_text(stub)
        path.chmod(0o755)
    inp = tmp_path / "input.txt"
    inp.write_text("10.1000/example\n")
    mount = tmp_path / "mount"
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
           "CALLS": str(tmp_path / "calls"), "MOUNTED": str(tmp_path / "mounted"),
           "FAILURE": failure, "PAPERMAN_RUN": str(bindir / "paperman-run"), "PAPERMAN_SSH_PORT": "22"}
    script = Path(__file__).parents[1] / "scripts" / "remote_storage.sh"
    result = subprocess.run(["bash", str(script), str(inp), "example", "papers/batch", str(mount)],
                            env=env, capture_output=True, text=True, timeout=10)
    try:
        calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
        sessions = [args for name, args in calls if name == "ssh" and "check" not in args]
        assert len(sessions) == 1  # One interactive SSH authentication only.
        control = next(a for a in sessions[0] if a.startswith("ControlPath="))
        for name, args in calls:
            if name in ("sftp", "sshfs"):
                assert control in args
                assert any("BatchMode=yes" in a for a in args)
        runs = [args for name, args in calls if name == "paperman-run"]
        if failure:
            assert result.returncode != 0
            assert runs == []
            assert not (mount / "task").exists()
            if failure == "sftp":
                assert not any(name == "sshfs" for name, _ in calls)
        else:
            assert result.returncode == 0, result.stderr
            assert len(runs) == 1
            assert runs[0][runs[0].index("--output") + 1] == str(mount / "task")
            assert runs[0][runs[0].index("--export-dir") + 1] == str(mount / "pdfs")
    finally:
        for line in result.stdout.splitlines():
            if line.startswith("SSH connection diagnostics: /tmp/paperman-ssh."):
                shutil.rmtree(line.split(": ", 1)[1], ignore_errors=True)
