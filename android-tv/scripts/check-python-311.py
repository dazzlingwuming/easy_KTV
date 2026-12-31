from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: check-python-311.py KTV_LAB_DIRECTORY")
    root = Path(sys.argv[1]).resolve()
    if not root.is_dir():
        raise SystemExit(f"Python source directory does not exist: {root}")

    files = sorted(root.rglob("*.py"))
    if not files:
        raise SystemExit(f"No Python source files found under: {root}")
    for path in files:
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
    print(f"Python 3.11 syntax check passed: {len(files)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
