"""Launch Telemetry and Interface Module (T.I.M.)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn

from app.db import init_db
from scripts.seed_demo import seed_demo


def main() -> None:
    parser = argparse.ArgumentParser(description="Telemetry and Interface Module (T.I.M.)")
    parser.add_argument("--demo", action="store_true", help="Seed the CR-V showcase and print the HUD URL")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8844)
    args = parser.parse_args()
    init_db()
    if args.demo:
        info = seed_demo()
        print(f"T.I.M. demo HUD: http://127.0.0.1:{args.port}{info['hud_path']}", flush=True)
    uvicorn.run("app.main:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
