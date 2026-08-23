"""从 pipeline-state / GPU 锁推进度条百分比。控制器只要把 stage 写对。"""

from __future__ import annotations

from studio.paths import LOG_DIR, RUN_LOCK
from studio.state import job_busy, pid_alive, read_json, read_pipe

PROGRESS_JSON = LOG_DIR / "video_script_progress.json"

# 每个 kind 的阶段 → 条内百分比。前缀匹配时取最长 key。
STAGE_PCT = {
    "to04": {
        "环境检查": 6,
        "取材": 14,
        "读片": 34,
        "写稿": 52,
        "precheck": 60,
        "修 precheck": 64,
        "故事逻辑复核": 70,
        "按复核改稿": 74,
        "渲 0.4": 82,
        "渲0.4": 82,
        "合0.4": 96,
        "待确认": 100,
    },
    "rewrite": {
        "重写脚本": 4,
        "读片": 28,
        "写稿": 55,
        "precheck": 68,
        "修 precheck": 72,
        "故事逻辑复核": 82,
        "覆盖复核": 82,
        "按复核改稿": 90,
        "确认中": 100,
    },
    "revise": {
        "改稿中（SDK）": 35,
        "确认中 · 改稿": 35,
        "修 precheck": 55,
        "重渲": 70,
        "合0.4": 92,
        "确认中": 100,
        "确认中 · 重渲": 70,
    },
    "to09": {
        "渲0.9": 40,
        "渲 0.9": 40,
        "合剪级读图": 72,
        "封面与遗留": 90,
        "邮件": 100,
    },
}

KIND_LABEL = {
    "to04": "0.4 自动批",
    "rewrite": "重写脚本",
    "revise": "改稿 / 重渲 0.4",
    "to09": "0.9 成片",
}


def _stage_pct(kind: str, stage: str) -> int | None:
    table = STAGE_PCT.get(kind) or STAGE_PCT["to04"]
    if stage in table:
        return table[stage]
    hits = [(k, v) for k, v in table.items() if k and (stage.startswith(k) or k in stage)]
    if not hits:
        return None
    hits.sort(key=lambda kv: len(kv[0]), reverse=True)
    return hits[0][1]


def _gpu(work: str) -> tuple[int, int, str]:
    data = read_json(PROGRESS_JSON)
    prefix = (work or "").replace("\\", "/").strip("/")
    done = 0
    if prefix:
        for key in (data.get("done") or {}):
            kid = str(key).replace("\\", "/")
            if kid.startswith(prefix + "/") or kid == prefix:
                done += 1
    total = 0
    if prefix:
        try:
            from studio.ops import concat_timeline

            total = len(concat_timeline(prefix).get("clips") or [])
        except Exception:
            total = 0
    clip = str((read_json(RUN_LOCK).get("clip") or "")).strip()
    return done, total, clip


def compute(ps: dict | None = None, *, busy: str = "") -> dict:
    """返回 {busy, pct, label, mode}。mode=determinate|indeterminate。"""
    ps = ps if ps is not None else read_pipe()
    busy = busy or job_busy()
    owner = ps.get("owner_pid")
    alive = pid_alive(owner) and not ps.get("terminal")
    gpu_lock = read_json(RUN_LOCK)
    gpu_on = pid_alive(gpu_lock.get("pid"))

    if not busy and not alive and not gpu_on:
        return {"busy": False, "pct": 0, "label": "空闲", "mode": "determinate"}

    kind = str(ps.get("kind") or "to04")
    stage = str(ps.get("stage") or "")
    work = str(ps.get("work") or "")
    works = ps.get("works") or []
    if not isinstance(works, list):
        works = [works] if works else []
    extra = ps.get("progress") if isinstance(ps.get("progress"), dict) else {}

    pct = extra.get("pct")
    if pct is None:
        pct = _stage_pct(kind, stage)
    try:
        pct = int(pct) if pct is not None else None
    except (TypeError, ValueError):
        pct = None

    label_bits = [KIND_LABEL.get(kind, kind), work, stage]
    di, dt, clip = _gpu(work)
    rendering = gpu_on or "渲" in stage
    if rendering and dt:
        span_lo, span_hi = (76, 94) if kind != "to09" else (20, 70)
        if pct is None or "渲" in stage:
            pct = span_lo + int((span_hi - span_lo) * min(di, dt) / dt)
        label_bits.append(f"{di}/{dt}")
        if clip:
            label_bits.append(clip)
    clip_i, clip_n = extra.get("clip_i"), extra.get("clip_n")
    try:
        if clip_i and clip_n:
            label_bits.append(f"{int(clip_i)}/{int(clip_n)}")
            if "渲" in stage and pct is not None:
                pct = 60 + int(32 * int(clip_i) / max(int(clip_n), 1))
    except (TypeError, ValueError):
        pass

    if works and work in works and len(works) > 1:
        i = works.index(work)
        inner = (pct or 50) / 100
        pct = int((i + inner) / len(works) * 100)
        label_bits.insert(1, f"{i + 1}/{len(works)}")

    if extra.get("label"):
        label_bits.append(str(extra["label"]))

    label = "  ·  ".join(str(b) for b in label_bits if b)
    if pct is None:
        return {"busy": True, "pct": 0, "label": label or "运行中", "mode": "indeterminate"}
    return {
        "busy": True,
        "pct": max(0, min(100, int(pct))),
        "label": label or "运行中",
        "mode": "determinate",
    }
