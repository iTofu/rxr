#!/usr/bin/env python3
"""Compatibility entry point for source installs made before the Rust migration."""
import os
from pathlib import Path
import subprocess
import sys


def main():
    repo = Path(__file__).resolve().parent
    try:
        subprocess.run(['cargo', 'build', '--quiet', '--release', '--locked',
                        '--target-dir', repo / 'target'], cwd=repo, check=True)
        core = repo / 'target/release/rxr-core'
        os.execv(core, [str(core), 'install', *sys.argv[1:]])
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    except OSError as exc:
        print(f'rxr requires Cargo and Rust 1.80+ to build from source. {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
