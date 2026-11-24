#!/usr/bin/env python3
"""Serialize production tooling from all worktrees against the shared configuration."""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys


@contextmanager
def production_lock(env_file):
    """Hold the common lock while resolving a production configuration snapshot."""
    production_file = Path(env_file).resolve()
    if os.environ.get('PRODUCTION_LOCK_HELD') == '1' and os.environ.get('PROD_ENV_FILE') == str(production_file):
        yield dict(os.environ)
        return
    # Keep the lock outside directories removed by build cleanup.
    lock_path = production_file.parent / '.production-deploy.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        print('Waiting for shared production tooling lock…', flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield {**os.environ, 'PROD_ENV_FILE': str(production_file), 'PRODUCTION_LOCK_HELD': '1'}


def run_locked(env_file, command, *, load_config=True):
    production_file = Path(env_file).resolve()
    if os.environ.get('PRODUCTION_LOCK_HELD') == '1' and os.environ.get('PROD_ENV_FILE') == str(production_file):
        return subprocess.run(command).returncode
    with production_lock(production_file) as environment:
        # The recursive Make reads configuration only after this lock is held.
        process = subprocess.Popen(command, env=environment, start_new_session=True)
        previous = {}
        def forward(signum, _frame):
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass
        try:
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.signal(signum, forward)
            result = process.wait()
            return result if result >= 0 else 128 - result
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('env_file', type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('a command is required')
    try:
        return run_locked(args.env_file, command)
    except (OSError, ValueError, KeyError):
        print('Production tooling could not start; check bootstrap configuration, AWS login and store permissions.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
