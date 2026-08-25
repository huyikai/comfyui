#!/usr/bin/env python3
"""对已确认作品串行渲 0.9、合剪烧字、封面、完成邮件。

    python studio/render09.py --detach --works 人间隙/07-... 人间隙/08-...
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.defaults import load as load_defaults, steps_of
from studio.jobs import detach, hidden_kwargs, log
from studio.ops import concat_exists
from studio.paths import KIND_TO09, PYTHON, ROOT, STUDIO_LOG, paths_of
from studio.state import job_busy, mark_batch, pid_alive, read_batch, read_pipe, write_pipe

sys.path.insert(0, str(ROOT / "tools"))
from continue_to_09 import (  # noqa: E402
    append_leftover,
    finish_cover,
    last_qc_warns,
    leftover_path,
    send_leftover,
    wait_gpu_idle,
)
from heartbeat import Heartbeat  # noqa: E402

LOG = ROOT / "logs" / "studio-09.log"


def rlog(msg: str) -> None:
    log(msg, LOG)
    log(msg, STUDIO_LOG)


def run(cmd: list[str], timeout: int | None = None) -> int:
    rlog("[09] " + " ".join(str(c) for c in cmd) + (f" timeout={timeout}" if timeout else ""))
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), timeout=timeout, stdin=subprocess.DEVNULL, **hidden_kwargs())
    except subprocess.TimeoutExpired:
        rlog(f"[09] 超时 {timeout}s")
        return 124
    rlog(f"[09] exit={r.returncode}")
    return r.returncode


def stale_09_reason(concat09: Path, concat04: Path) -> str:
    """盘上那份「成片.mp4」能不能当这一轮 0.9。0.4 更新过就必须重渲。"""
    if not concat_exists(concat09):
        return "还没有 0.9 成片"
    if concat_exists(concat04) and concat09.stat().st_mtime + 1 < concat04.stat().st_mtime:
        return f"0.4 成片更新，旧 0.9 作废 {concat09}"
    return ""


def one_work(work: str, hb: Heartbeat, defaults: dict) -> int:
    pth = paths_of(work)
    dir09 = pth["dir09"]
    concat09 = pth["concat09"]
    concat04 = pth["concat04"]
    stale = stale_09_reason(concat09, concat04)
    if (read_batch().get(work) or {}).get("阶段") == "邮件" and not stale:
        rlog(f"[09] {work} 已经出过成片邮件，跳过")
        return 0
    dir09.mkdir(parents=True, exist_ok=True)
    mp = float(defaults.get("megapixels_09") or 0.9)
    steps = str(steps_of(defaults, nine=True))
    mark_batch(work, "", "渲0.9", "")
    hb.stage(f"渲 0.9 {work}")
    wait_gpu_idle()
    stale = stale_09_reason(concat09, concat04)
    if not stale:
        rlog(f"[09] 已有 0.9 成片，跳过渲染 {concat09}")
        code = 0
    else:
        rlog(f"[09] {stale}")
        label = work.replace("\\", "/").strip("/").split("/")[-1]
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "watch_render.py"),
                "--heartbeat-nested", "--heartbeat-min", str(hb.every_min),
                "--",
                "--filter", work, "--megapixels", str(mp),
                "--output-dir", str(dir09),
                "--concat-out", str(concat09),
                "--steps", steps,
                "--fresh",
                "--notify-label", label,
            ]
        )
    if code != 0:
        mark_batch(work, "", "已确认", "0.9 失败，仍保持已确认可重试")
        rlog(f"[09] {work} 渲染失败")
        return code

    hb.stage("合剪级读图")
    run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "qc_frames.py"),
            str(concat09), "--work", work, "--every", "12", "--tail",
        ]
    )
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "concat_qc_agent.py"),
            "--work", work, "--leftover", str(leftover_path(work)),
        ],
        timeout=480,
    )
    if code not in (0, 3):
        rlog(f"[09] 合剪级读图没跑成 exit={code}")
        append_leftover(work, "合剪级读图没跑成，成片的字幕位置和跨段串脸没有过机器眼")

    hb.stage("封面与遗留")
    cover_src = concat09 if concat09.is_file() else pth["concat04"]
    finish_cover(work, cover_src, False)
    send_leftover(work, last_qc_warns())
    mark_batch(work, "", "邮件", "0.9成片+完成邮件已发；程序拼封面；遗留已另发或无遗留")
    rlog(f"[09] {work} 完成 {concat09}")
    return 0


def main(argv: list[str] | None = None) -> int:
    defaults = load_defaults()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--works", nargs="*", default=[])
    p.add_argument("--heartbeat-min", type=int, default=int(defaults["heartbeat_min"]))
    p.add_argument("--detach", action="store_true")
    p.add_argument("--resume", action="store_true")
    args = p.parse_args(argv)

    if args.detach:
        extra = [a for a in (argv or sys.argv[1:]) if a != "--detach"]
        return detach(Path(__file__), extra, LOG)

    prev = read_pipe()
    works = [w.replace("\\", "/").strip("/") for w in (args.works or [])]
    if args.resume and not works:
        raw = prev.get("works") or prev.get("work")
        if isinstance(raw, list):
            works = raw
        elif raw:
            works = [str(raw)]
    if not works:
        raise SystemExit("要 --works")

    busy = job_busy()
    if busy and not args.resume:
        rlog(f"[09] 拒绝：{busy}")
        return 2
    if args.resume and busy:
        owner = prev.get("owner_pid")
        if pid_alive(owner) and owner != os.getpid():
            rlog(f"[09] 已有进程 {owner}")
            return 0

    resume_argv = ["--works", *works, "--heartbeat-min", str(args.heartbeat_min)]
    write_pipe(
        kind=KIND_TO09,
        work=works[0],
        works=works,
        argv=resume_argv,
        owner_pid=os.getpid(),
        stage="渲0.9",
        terminal=False,
        env_failed=False,
        started_at=datetime.now().isoformat(timespec="seconds"),
        resume_count=int(prev.get("resume_count") or 0) if args.resume else 0,
    )
    hb = Heartbeat(works[0], every_min=args.heartbeat_min)
    hb.start("渲 0.9")
    code = 0
    try:
        for work in works:
            write_pipe(work=work, stage="渲0.9", progress={"label": work})
            code = one_work(work, hb, defaults)
            if code != 0:
                return code
        return 0
    finally:
        hb.stop()
        write_pipe(terminal=True)


if __name__ == "__main__":
    raise SystemExit(main())
