"""控制台顶栏用的环境灯。不发邮件；开跑仍走 envcheck --mail。"""

from __future__ import annotations

import os
import sys
import urllib.request

from studio.paths import COOKIES, PYTHON, ROOT

sys.path.insert(0, str(ROOT / "tools"))
from envcheck import has_api_key, network_ok  # noqa: E402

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


def net_ok() -> bool:
    return network_ok(timeout=0.8)


def lights() -> dict[str, bool]:
    return {
        "cookie": cookie_ok(),
        "key": api_key_ok(),
        "comfy": comfy_ok(),
        "net": net_ok(),
    }


def probe_url() -> str:
    return os.environ.get("STUDIO_PROBE_URL") or "https://www.douyin.com/"


def envcheck_cmd(url: str, account: str, model: str = "", *, skip_cookie: bool = False) -> list[str]:
    from studio.defaults import load

    m = (model or "").strip() or str(load().get("model") or "composer-2.5")
    cmd = [
        str(PYTHON), "-u", str(ROOT / "tools" / "envcheck.py"),
        "--url", url or probe_url(),
        "--mail", "--label", account, "--require-key", "--model", m,
    ]
    if skip_cookie:
        cmd.append("--skip-cookie")
    return cmd
