"""Run native tests and fail even when code catches a forbidden network call."""
import sys
import unittest

from network_guard import VIOLATIONS

if __name__ == '__main__':
    suite = unittest.defaultTestLoader.discover('tests')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if VIOLATIONS:
        print('Tests attempted unmocked external-service calls.', file=sys.stderr)
    sys.exit(0 if result.wasSuccessful() and not VIOLATIONS else 1)
