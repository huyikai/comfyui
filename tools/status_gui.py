#!/usr/bin/env python3
"""兼容入口：转到 studio.app 工作室控制台。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.app import main, spawn  # noqa: E402, F401

if __name__ == "__main__":
    raise SystemExit(main())
