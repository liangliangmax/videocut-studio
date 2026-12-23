"""让 `python -m vcs` 可用（之前只能走 .venv/bin/vcs 或 vcs.cli）。"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
