"""GUI / 总控共用的默认参数。"""

from __future__ import annotations

from studio.paths import DEFAULTS_PATH
from studio.state import read_json, write_json

BUILTIN = {
    "account": "人间隙",
    "model": "composer-2.5",
    "param": [],
    "megapixels_04": 0.4,
    "megapixels_09": 0.9,
    "steps": 4,
    "heartbeat_min": 15,
}

MODELS = (
    "composer-2.5",
    "composer-2.5-fast",
    "gemini-3.7-flash",
    "grok-4.6-high",
)


def load() -> dict:
    data = dict(BUILTIN)
    data.update({k: v for k, v in read_json(DEFAULTS_PATH).items() if k in BUILTIN})
    if not isinstance(data.get("param"), list):
        data["param"] = []
    return data


def save(data: dict) -> dict:
    out = dict(BUILTIN)
    out.update({k: data[k] for k in BUILTIN if k in data})
    write_json(DEFAULTS_PATH, out)
    return out
