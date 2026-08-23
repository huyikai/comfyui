#!/usr/bin/env python3
"""兼容入口：转到 studio.pipeline（自动批停在 0.4 待确认）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.pipeline import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
