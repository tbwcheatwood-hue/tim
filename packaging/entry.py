"""Frozen launcher for T.I.M.: the same window the shortcut opens, with no Python needed."""

from __future__ import annotations

import sys

from app.desktop import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
