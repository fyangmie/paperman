#!/usr/bin/env bash
# Run the existing PDF workflow with all task/PDF files on an SSHFS mount.
set -euo pipefail

if [[ $# -lt 4 || $# -gt 5 ]]; then
    echo "Usage: PAPERMAN_RUN=/path/to/paperman-run $0 INPUT SSH_HOST REMOTE_DIR MOUNTPOINT [WORKERS]" >&2
    echo "REMOTE_DIR is absolute or relative to the SSH user's home. Default SSH port: 22." >&2
    exit 2
fi
input=$(realpath -e -- "$1")
host=$2
remote=$3
mountdir=$(realpath -m -- "$4")
workers=${5:-2}
port=${PAPERMAN_SSH_PORT:-22}
runner=${PAPERMAN_RUN:-paperman-run}
[[ "$host" =~ ^[a-zA-Z0-9_@.:-]+$ && "$host" != -* ]] || { echo 'Invalid SSH host' >&2; exit 2; }
[[ "$remote" =~ ^[a-zA-Z0-9_./-]+$ && "$remote" != -* ]] || { echo 'Remote directory must use letters, digits, /, _, ., -' >&2; exit 2; }
[[ "$workers" =~ ^[0-9]+$ && "$workers" -ge 1 && "$workers" -le 16 ]] || exit 2
[[ "$port" =~ ^[0-9]+$ && "$port" -ge 1 && "$port" -le 65535 ]] || exit 2
for program in ssh sftp sshfs findmnt mountpoint flock timeout; do command -v "$program" >/dev/null; done
command -v "$runner" >/dev/null || { echo "Cannot find Paperman: $runner" >&2; exit 1; }

source_path="$host:$remote"
if mountpoint -q -- "$mountdir"; then
    actual=$(findmnt -nr -o SOURCE --mountpoint "$mountdir")
    [[ "$actual" == "$source_path" ]] || { echo "Mount source mismatch: $actual" >&2; exit 1; }
else
    mkdir -p -- "$mountdir"
    if [[ -n $(find "$mountdir" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
        echo 'Mountpoint is not empty; refusing to hide local files.' >&2
        exit 1
    fi
    # Authenticate once in the user's terminal; SFTP and SSHFS reuse this session.
    # These local files contain connection diagnostics, never downloaded PDFs.
    diagnostics=$(mktemp -d /tmp/paperman-ssh.XXXXXX)
    control="$diagnostics/control"
    printf 'SSH connection diagnostics: %s\n' "$diagnostics"
    ssh -p "$port" -o ConnectTimeout=10 -o StrictHostKeyChecking=ask \
        -o ControlMaster=auto -o ControlPersist=600 -o "ControlPath=$control" \
        -o ServerAliveInterval=15 -o ServerAliveCountMax=3 "$host" \
        "mkdir -p -- '$remote' && df -h -- '$remote'"
    ssh -p "$port" -S "$control" -O check "$host"
    echo 'Checking SFTP using the authenticated SSH connection...'
    if ! printf 'pwd\nquit\n' | timeout -k 5 30 sftp -v -P "$port" \
        -o BatchMode=yes -o "ControlPath=$control" -o StrictHostKeyChecking=yes \
        -b - "$host" >"$diagnostics/sftp.log" 2>&1; then
        echo 'SFTP check failed; Paperman was not started.' >&2
        tail -n 30 "$diagnostics/sftp.log" >&2
        exit 1
    fi
    echo 'SFTP check passed. Mounting server storage...'
    if ! sshfs -v -p "$port" "$source_path" "$mountdir" \
        -o "ControlPath=$control" -o ControlMaster=no,BatchMode=yes \
        -o reconnect,ServerAliveInterval=15,ServerAliveCountMax=3,ConnectTimeout=10,StrictHostKeyChecking=yes \
        2>"$diagnostics/sshfs.log"; then
        echo "SSHFS mount failed; details: $diagnostics/sshfs.log" >&2
        tail -n 30 "$diagnostics/sshfs.log" >&2
        exit 1
    fi
fi

# Never start on an ordinary local directory if the mount failed.
[[ $(findmnt -nr -o FSTYPE --mountpoint "$mountdir") == fuse.sshfs ]] || { echo 'SSHFS is not mounted; refusing to download.' >&2; exit 1; }
mountpoint -q -- "$mountdir" || exit 1

# Verify write, atomic rename, and the locking used by the existing workflow.
probe=$(mktemp -d "$mountdir/.paperman-write-test.XXXXXX")
trap 'rm -f -- "$probe/check" "$probe/renamed" "$probe/lock"; rmdir -- "$probe" 2>/dev/null || true' EXIT
printf 'remote-storage-check\n' > "$probe/check"
mv -- "$probe/check" "$probe/renamed"
[[ $(cat "$probe/renamed") == remote-storage-check ]]
flock -n "$probe/lock" true
rm -f -- "$probe/renamed" "$probe/lock"
rmdir -- "$probe"
trap - EXIT

mkdir -p -- "$mountdir/task" "$mountdir/pdfs" "$mountdir/tmp"
export TMPDIR="$mountdir/tmp"
printf 'Input: %s\nServer storage: %s\nTask: %s/task\nPDFs: %s/pdfs\n' "$input" "$source_path" "$mountdir" "$mountdir"
echo 'Leave the SSHFS mount connected while downloading. Ctrl+C stops Paperman; rerun this command to resume.'
exec "$runner" "$input" --output "$mountdir/task" --export-dir "$mountdir/pdfs" \
    --pdf-only --workers "$workers" --network-mode direct
