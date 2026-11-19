"""Set decoder limits after a safe spawn, then replace this child process."""
from __future__ import annotations

import os
import resource
import sys


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    os.execvp(sys.argv[1], sys.argv[1:])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
