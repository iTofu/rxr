"""Run every test with a summary line: `make test`.

Each test builds its own sandbox (temporary HOME / XDG dirs, a private tmux socket) and
removes it; nothing here touches the real HOME.
"""
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    suite = unittest.defaultTestLoader.discover(HERE, pattern='test_*.py', top_level_dir=HERE)
    result = unittest.TextTestRunner(verbosity=int(os.environ.get('VERBOSE', '1'))).run(suite)
    bad = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    skipped = len(result.skipped)
    print('summary: %d passed, %d failed, %d skipped (Python %s, %s)' % (
        result.testsRun - bad - skipped, bad, skipped, sys.version.split()[0], sys.executable))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
