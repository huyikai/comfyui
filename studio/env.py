"""控制台顶栏用的环境灯。不发邮件；开跑仍走 envcheck --mail。"""

from __future__ import annotations

import os
import sys
import urllib.request

from studio.paths import COOKIES, ROOT

sys.path.insert(0, str(ROOT / "tools"))
from envcheck import has_api_key  # noqa: E402

COMFY = "http://127.0.0.1:8188/system_stats"


def cookie_ok() -> bool:
    return COOKIES.is_file() and COOKIES.stat().st_size > 40


def api_key_ok() -> bool:
    return has_api_key()


def comfy_ok() -> bool:
    try:
        urllib.request.urlopen(COMFY, timeout=1.5)
        return True
    except Exception:
        return False


def lights() -> dict[str, bool]:
    return {"cookie": cookie_ok(), "key": api_key_ok(), "comfy": comfy_ok()}


def probe_url() -> str:
    return os.environ.get("STUDIO_PROBE_URL") or "https://www.douyin.com/"


def envcheck_cmd(url: str, account: str) -> list[str]:
    from studio.paths import PYTHON

    return [
        str(PYTHON), "-u", str(ROOT / "tools" / "envcheck.py"),
        "--url", url, "--mail", "--label", account, "--require-key",
    ]
