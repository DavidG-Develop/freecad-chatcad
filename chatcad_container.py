# Created 2026-11-30: invocation-scoped container supervision. Original Chat CAD by Vittuu; LGPL-2.1.
"""Stdlib helper executed with python3 -c inside an existing Linux container.

No helper installation, shell interpolation, Docker socket, credentials or TTY required.
The host also runs these functions in isolated subprocess tests without Docker.
"""
import json
import ctypes
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


def identity(pid):
    """Linux start time prevents signalling a recycled PID from an old control file."""
    try:
        return Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def directory(token):
    if not re.fullmatch(r'[a-f0-9]{32}', token):
        raise ValueError('Invalid invocation identity')
    return Path('/tmp') / ('chatcad-' + token)


def descendants(parent):
    """Include new sessions/process groups; parentage is scoped to this supervisor."""
    rows = {}
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = path.read_text().rsplit(')', 1)[1].split()
            rows[int(path.parent.name)] = (int(fields[1]), fields[19])
        except (OSError, ValueError, IndexError):
            continue
    found, parents = {}, {parent}
    while parents:
        children = {pid for pid, (ppid, start) in rows.items() if ppid in parents and pid not in found}
        found.update({pid: rows[pid][1] for pid in children})
        parents = children
    return found


def signal_group(record, force=False):
    pid = record.get('pid', 0)
    if isinstance(pid, int) and pid > 1 and identity(pid) == record.get('start'):
        try:
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass
    for child, start in record.get('children', {}).items():
        child = int(child)
        if child > 1 and identity(child) == start:
            try:
                os.kill(child, signal.SIGKILL if force else signal.SIGTERM)
            except ProcessLookupError:
                pass


def cancel(token, force=False):
    folder = directory(token)
    # A tombstone covers cancellation while docker exec is still starting.
    folder.mkdir(mode=0o700, exist_ok=True)
    (folder / ('kill' if force else 'cancel')).touch(mode=0o600)
    try:
        record = json.loads((folder / 'control.json').read_text())
        # Let a live supervisor collect even newly orphaned/detached descendants.
        if identity(record.get('supervisor', 0)) != record.get('supervisor_start'):
            signal_group(record, force)
    except (OSError, ValueError):
        pass


def remove_control(token):
    folder = directory(token)
    try:
        assets = folder / 'assets'
        if assets.is_dir() and not assets.is_symlink():
            try:
                names = json.loads((folder / 'assets.json').read_text())
            except (OSError, ValueError):
                names = []
            for name in names:
                if not isinstance(name, str) or not re.fullmatch(r'[a-f0-9]{32}(?:\.[a-zA-Z0-9]+)?', name):
                    continue
                path = assets / name
                if path.is_symlink():
                    path.unlink()
            assets.rmdir()
        for name in ('control.json', 'control.tmp', 'assets.json', 'cancel', 'kill'):
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()
    except OSError:
        pass  # Never recursively delete unexpected files.


def supervise(token, lease, assets, argv, lease_seconds=12):
    # Adopt orphaned descendants even when MCP/sandbox helpers call setsid(). This
    # unprivileged Linux facility avoids killing unrelated container processes.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        raise RuntimeError('The container denied PR_SET_CHILD_SUBREAPER; review its seccomp policy or use Native execution')
    folder = directory(token)
    folder.mkdir(mode=0o700, exist_ok=True)
    deadline = time.monotonic() + float(lease.split(':', 1)[1]) if lease.startswith('deadline:') else None
    lease = Path(lease) if deadline is None else None

    def live():
        try:
            return not (folder / 'cancel').exists() and not (folder / 'kill').exists() and (
                time.monotonic() < deadline if deadline is not None else time.time() - lease.stat().st_mtime < lease_seconds)
        except OSError:
            return False

    proc = None
    record = None
    try:
        if not live():
            raise RuntimeError('Invocation cancelled or shared workspace heartbeat unavailable')
        if assets:
            target = folder / 'assets'
            target.mkdir(mode=0o700)
            with (folder / 'assets.json').open('x', encoding='utf-8') as stream:
                json.dump([name for name, source in assets], stream)
            for name, source in assets:
                if not re.fullmatch(r'[a-f0-9]{32}(?:\.[a-zA-Z0-9]+)?', name):
                    raise ValueError('Invalid staged attachment name')
                if not Path(source).is_file():
                    raise RuntimeError('A staged attachment is not readable inside the container')
                (target / name).symlink_to(source)
        if not live():
            raise RuntimeError('Invocation cancelled before startup')
        proc = subprocess.Popen(argv, start_new_session=True)  # Inherit streaming pipes and prompt stdin.
        record = {'pid': proc.pid, 'start': identity(proc.pid), 'supervisor': os.getpid(),
                  'supervisor_start': identity(os.getpid()), 'children': {}}
        def snapshot():
            record['children'].update(descendants(os.getpid()))
            with (folder / 'control.tmp').open('w', encoding='utf-8') as stream:
                json.dump(record, stream)
            (folder / 'control.tmp').replace(folder / 'control.json')
        snapshot()
        def running():
            return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None
        while running():
            snapshot()
            if not live():
                signal_group(record)
                limit = time.monotonic() + 0.5
                while running() and time.monotonic() < limit:
                    snapshot()
                    time.sleep(0.02)
                snapshot()
                signal_group(record, True)
                break
            time.sleep(0.1)
        # The group leader remains unreaped until descendant cleanup, preventing PID reuse.
        snapshot()
        signal_group(record)
        time.sleep(0.05)
        snapshot()
        signal_group(record, True)
        result = proc.wait(timeout=3)
        # Reap adopted children after Popen has collected its own child's status.
        for _ in range(5):
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                break
            signal_group({'children': descendants(os.getpid())}, True)
            time.sleep(0.02)
        return result
    finally:
        if proc is not None and proc.returncode is None:
            signal_group(dict(record or {}, children=descendants(os.getpid())), True)
            proc.wait(timeout=3)
        remove_control(token)


def main():
    mode, token = sys.argv[1:3]
    if mode == 'cancel':
        cancel(token, sys.argv[3] == 'kill')
    elif mode == 'clean':
        remove_control(token)
    elif mode == 'run':
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, lambda *_: cancel(token))
        try:
            code = supervise(token, sys.argv[3], json.loads(sys.argv[4]), sys.argv[5:])
        except Exception as exc:
            print('Chat CAD container invocation failed: ' + str(exc), file=sys.stderr)
            code = 125
        sys.exit(code if code >= 0 else 128 - code)
    else:
        raise ValueError('Unknown supervision operation')


if __name__ == '__main__':
    main()
