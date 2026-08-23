"""batch-status 与 pipeline-state。阶段字符串给 GUI 直接显示。"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from studio.paths import BATCH, KIND_TO04, PIPE_STATE, RUN_LOCK, REVIEW_STAGES

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from proc import pid_alive  # noqa: E402


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_batch() -> dict:
    return read_json(BATCH)


def read_pipe() -> dict:
    return read_json(PIPE_STATE)


def write_pipe(**kw) -> dict:
    data = read_pipe()
    data.update(kw)
    data["updated_at"] = now_iso()
    write_json(PIPE_STATE, data)
    return data


def mark_batch(work: str, url: str, stage: str, reason: str = "") -> None:
    data = read_batch()
    row = data.get(work) or {}
    if url:
        row["链接"] = url
    elif not row.get("链接"):
        row["链接"] = ""
    row["阶段"] = stage
    row["原因"] = reason
    data[work] = row
    write_json(BATCH, data)


def set_review(work: str, stage: str, reason: str = "") -> str | None:
    """手改待确认/确认中/已确认。不自动开渲。"""
    if stage not in REVIEW_STAGES:
        return f"只能改成 {' / '.join(REVIEW_STAGES)}"
    data = read_batch()
    row = data.get(work)
    if not row:
        return f"没有 {work}"
    cur = row.get("阶段") or ""
    allowed = {*REVIEW_STAGES, "合0.4", "邮件"}
    if cur not in allowed:
        return f"{work} 现在是「{cur}」，还不能改审状态"
    row["阶段"] = stage
    if reason:
        row["原因"] = reason
    data[work] = row
    write_json(BATCH, data)
    return None


def gpu_label() -> str:
    lock = read_json(RUN_LOCK)
    if not pid_alive(lock.get("pid")):
        return ""
    clip = lock.get("clip") or ""
    hb = lock.get("heartbeat") or lock.get("at") or ""
    return f"{clip}  ·  {hb}".strip(" ·") if hb else clip


def url_to_work() -> dict[str, tuple[str, str]]:
    out = {}
    for name, row in read_batch().items():
        link = (row or {}).get("链接")
        if link:
            out[str(link).strip()] = (name, (row or {}).get("阶段") or "")
    return out


def next_queued(exclude: str) -> tuple[str, str] | None:
    data = read_batch()
    for name in sorted(data):
        row = data[name] or {}
        if name != exclude and row.get("阶段") == "排队" and row.get("链接"):
            return name, row["链接"]
    return None


def gpu_busy() -> bool:
    lock = read_json(RUN_LOCK)
    return pid_alive(lock.get("pid"))


def job_busy() -> str:
    """有总控或 GPU 就不要再开一份。"""
    ps = read_pipe()
    owner = ps.get("owner_pid")
    if not ps.get("terminal") and pid_alive(owner):
        return f"总控在跑 {ps.get('work') or ''} · {ps.get('stage') or ''}"
    lock = read_json(RUN_LOCK)
    if pid_alive(lock.get("pid")):
        clip = lock.get("clip") or ""
        return f"GPU 忙 {clip}".strip()
    return ""


def start_job(kind: str, work: str, argv: list[str], stage: str) -> None:
    prev = read_pipe()
    write_pipe(
        kind=kind or KIND_TO04,
        work=work,
        argv=argv,
        owner_pid=os.getpid(),
        stage=stage,
        terminal=False,
        resume_count=0,
        env_failed=False,
        started_at=now_iso(),
        url=prev.get("url") if prev.get("work") == work else "",
    )
