"""GUI / 总控共用的默认参数。布局尺寸也写在同一份 json 里。"""

from __future__ import annotations

import re

from studio.paths import DEFAULTS_PATH
from studio.state import read_json, write_json

_GEO = re.compile(r"^(\d{3,5})x(\d{3,5})(?:([+-]\d+)([+-]\d+))?$")

BUILTIN = {
    "account": "人间隙",
    "model": "composer-2.5",
    "param": [],
    "megapixels_04": 0.4,
    "megapixels_09": 0.9,
    "steps_04": 6,
    "steps_09": 8,
    "heartbeat_min": 15,
}

LAYOUT = {
    "geometry": "1600x920",
    "zoomed": False,
    "sash_left": 300,
    "sash_log": 0,
    "sash_compare": 0,
    "sash_script": 0,
    "tab": "对照",
    "pin": False,
    "preview_scale": 1.0,
}

MODELS = (
    "composer-2.5",
    "gemini-3.7-flash",
    "grok-4.6",
)

MODEL_ALIASES = {
    "grok-4.6-high": "grok-4.6",
    "composer-2.5-fast": "composer-2.5",
}

KEEP = (*BUILTIN, *LAYOUT)


def sane_geometry(geo: str, fallback: str = "1600x920") -> str:
    """Windows 最小化会把坐标写成 +-32000，不能再拿去 root.geometry。"""
    m = _GEO.match(str(geo or "").strip())
    if not m:
        return fallback
    w, h = int(m.group(1)), int(m.group(2))
    w = min(max(w, 900), 9999)
    h = min(max(h, 560), 9999)
    if m.group(3) is None:
        return f"{w}x{h}"
    x, y = int(m.group(3)), int(m.group(4))
    if abs(x) > 20000 or abs(y) > 20000:
        return f"{w}x{h}"
    return f"{w}x{h}{m.group(3)}{m.group(4)}"


def load() -> dict:
    data = dict(BUILTIN)
    data.update(LAYOUT)
    raw = read_json(DEFAULTS_PATH)
    data.update({k: v for k, v in raw.items() if k in KEEP})
    if "steps_04" not in raw and "steps" in raw:
        try:
            data["steps_04"] = int(raw["steps"])
        except (TypeError, ValueError):
            pass
    if not isinstance(data.get("param"), list):
        data["param"] = []
    m = str(data.get("model") or BUILTIN["model"])
    data["model"] = MODEL_ALIASES.get(m, m)
    if data["model"] not in MODELS:
        data["model"] = BUILTIN["model"]
    data["geometry"] = sane_geometry(data.get("geometry") or LAYOUT["geometry"])
    return data


def steps_of(data: dict | None = None, *, nine: bool = False) -> int:
    d = data if data is not None else load()
    if nine:
        return int(d.get("steps_09") or BUILTIN["steps_09"])
    return int(d.get("steps_04") or BUILTIN["steps_04"])


def save(data: dict) -> dict:
    out = read_json(DEFAULTS_PATH)
    for key in KEEP:
        if key in data:
            out[key] = sane_geometry(data[key]) if key == "geometry" else data[key]
    out.pop("steps", None)
    for key, val in BUILTIN.items():
        out.setdefault(key, val)
    write_json(DEFAULTS_PATH, out)
    return load()
