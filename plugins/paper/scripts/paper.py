#!/usr/bin/env python3
"""CLI entry point for the paper plugin. stdlib-only at import time."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from paperlib.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
