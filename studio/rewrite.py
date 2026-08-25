#!/usr/bin/env python3
"""勾选作品串行重读片 + 重写稿。停在确认中，填满 rerun.txt，不渲 0.4。

    python studio/rewrite.py --detach --works 人间隙/03-执念 人间隙/04-懦弱 --model grok-4.6
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.defaults import load as load_defaults
from studio.env import envcheck_cmd
from studio.jobs import detach, hidden_kwargs, log
from studio.ops import fill_rerun_all, precheck_until_pass, source_file, wipe_script_segments
from studio.paths import KIND_REWRITE, PYTHON, ROOT, STUDIO_LOG
from studio.state import job_busy, mark_batch, pid_alive, read_batch, read_pipe, write_pipe

sys.path.insert(0, str(ROOT / "tools"))
from heartbeat import Heartbeat  # noqa: E402
from scratch import scratch_dir  # noqa: E402

LOG = ROOT / "logs" / "studio-rewrite.log"
DONE = "脚本已重写"


def rlog(msg: str) -> None:
    log(msg, LOG)
    log(msg, STUDIO_LOG)


def run(cmd: list[str]) -> int:
    rlog("[RW] " + " ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, **hidden_kwargs())
    rlog(f"[RW] exit={r.returncode}")
    return r.returncode


def already_done(work: str) -> bool:
    reason = str((read_batch().get(work) or {}).get("原因") or "")
    return reason.startswith(DONE)


def one_work(work: str, hb: Heartbeat, model: str) -> None:
    if already_done(work):
        rlog(f"[RW] {work} 已经重写过，跳过")
        return
    src = source_file(work)
    if src is None:
        mark_batch(work, "", "确认中", "没有原片，跳过重写")
        rlog(f"[RW] {work} 没有原片，跳过")
        return

    mark_batch(work, "", "确认中", "重读片")
    hb.stage(f"读片 {work}")
    write_pipe(work=work, stage="读片")
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "source_agent.py"),
            str(src), "--work", work, "--fresh", "--refine-model", model,
        ]
    )
    if code != 0:
        mark_batch(work, "", "确认中", f"重读片失败 exit={code}")
        rlog(f"[RW] {work} 读片失败")
        return

    wipe_script_segments(work)
    mark_batch(work, "", "确认中", "重写稿")
    hb.stage(f"写稿 {work}")
    write_pipe(stage="写稿")
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
            "--work", work, "--model", model,
        ]
    )
    if code != 0:
        mark_batch(work, "", "确认中", "写稿 SDK 失败")
        rlog(f"[RW] {work} 写稿失败")
        return

    mark_batch(work, "", "确认中", "precheck")
    hb.stage(f"precheck {work}")
    write_pipe(stage="precheck")
    if not precheck_until_pass(work, hb):
        mark_batch(work, "", "确认中", "precheck 三次仍 FAIL")
        rlog(f"[RW] {work} precheck 失败")
        return

    hb.stage(f"覆盖复核 {work}")
    write_pipe(stage="故事逻辑复核")
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "logic_review_agent.py"),
            "--work", work, "--model", model,
        ]
    )
    report = scratch_dir(work) / "logic-review.md"
    if code == 3 and report.is_file():
        hb.stage(f"按复核改稿 {work}")
        run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
                "--work", work, "--fix-logic", str(report), "--model", model,
            ]
        )
        if not precheck_until_pass(work, hb):
            mark_batch(work, "", "确认中", "复核改稿后 precheck 仍 FAIL")
            rlog(f"[RW] {work} 复核后 precheck 失败")
            return
    elif code not in (0, 3):
        rlog(f"[RW] {work} 逻辑复核没跑成 exit={code}，按现稿继续")

    lines = fill_rerun_all(work)
    mark_batch(work, "", "确认中", f"{DONE}，待重渲 0.4（{len(lines)} 条）")
    rlog(f"[RW] {work} 完成，rerun {len(lines)} 条")


def main(argv: list[str] | None = None) -> int:
    defaults = load_defaults()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--works", nargs="*", default=[])
    p.add_argument("--model", default=defaults["model"])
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
        rlog(f"[RW] 拒绝：{busy}")
        return 2
    if args.resume and busy:
        owner = prev.get("owner_pid")
        if pid_alive(owner) and owner != os.getpid():
            rlog(f"[RW] 已有进程 {owner}")
            return 0

    url = str((read_batch().get(works[0]) or {}).get("链接") or "") or "https://www.douyin.com/"
    env = run(envcheck_cmd(url, works[0].split("/")[0], args.model, skip_cookie=True))
    if env != 0:
        rlog("[RW] 环境检查失败")
        for work in works:
            mark_batch(work, "", "确认中", "环境检查失败（模型或网络）")
        return env

    resume_argv = ["--works", *works, "--model", args.model, "--heartbeat-min", str(args.heartbeat_min)]
    write_pipe(
        kind=KIND_REWRITE,
        work=works[0],
        works=works,
        argv=resume_argv,
        owner_pid=os.getpid(),
        stage="重写脚本",
        terminal=False,
        env_failed=False,
        started_at=datetime.now().isoformat(timespec="seconds"),
        resume_count=int(prev.get("resume_count") or 0) if args.resume else 0,
    )
    hb = Heartbeat(works[0], every_min=args.heartbeat_min)
    hb.model = args.model  # type: ignore[attr-defined]
    hb.start("重写脚本")
    try:
        for work in works:
            write_pipe(work=work, stage="重写脚本")
            one_work(work, hb, args.model)
        return 0
    finally:
        hb.stop()
        write_pipe(terminal=True, stage="确认中")


if __name__ == "__main__":
    raise SystemExit(main())
