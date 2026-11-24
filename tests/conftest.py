"""Fail isolated service tests on external calls, including swallowed failures."""
import os
from pathlib import Path


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get('TEST_EXTERNAL_CALL_LOG')
    if path and Path(path).is_file() and Path(path).stat().st_size:
        session.exitstatus = 1
        reporter = session.config.pluginmanager.get_plugin('terminalreporter')
        if reporter:
            reporter.write_sep('!', 'Unmocked external-service attempts recorded; check test isolation')
