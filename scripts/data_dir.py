"""Print the data folder T.I.M. uses, so scripts can back it up.

    .venv\\Scripts\\python.exe scripts\\data_dir.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402


def main() -> int:
    print(settings.data_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
