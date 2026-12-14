"""Move T.I.M. data out of the checkout, and copy an older checkout data/ folder once.

The installer runs this after it creates the virtualenv:

    .venv\\Scripts\\python.exe scripts\\prepare_data.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402


def main() -> int:
    copied = settings.migrate_checkout_data()
    print(f"Data folder: {settings.data_dir}")
    if copied is not None:
        print(f"Copied the old checkout data folder to {copied}. The old folder was left as it was.")
    elif not settings.data_dir_is_outside_checkout():
        print("Data folder is inside the checkout. A moved checkout takes the data with it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
