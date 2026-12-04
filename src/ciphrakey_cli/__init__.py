"""Command-line management for CiphraKey devices."""

import sys


def main(argv=None):
    try:
        from .cli import main as run
    except ImportError as exc:
        print(f"ciphrakey: ciphrakey 1.3.2 or newer is required. {exc}", file=sys.stderr)
        return 1
    return run(argv)
