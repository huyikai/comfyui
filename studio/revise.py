#!/usr/bin/env python3
"""按 GUI 建议改脚本，或确认后重渲勾选的 0.4 分片。两条路都停在确认中。

    python studio/revise.py --detach --work 人间隙/08-... --note-file <txt> --scripts-only
    python studio/revise.py --detach --work 人间隙/08-... --render --filter 人间隙/08-.../01-段/clip-01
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
from studio.env import envcheck_cmd
from studio.jobs import detach, hidden_kwargs, log
from studio.ops import (
    concat_04,
    concat_timeline,
    drop_rerun,
    grab_preview,
    merge_rerun,
    precheck_until_pass,
    read_rerun,
    write_rerun,
)
from studio.paths import KIND_REVISE, PYTHON, ROOT, STUDIO_LOG, paths_of
from studio.state import job_busy, mark_batch, pid_alive, read_batch, read_pipe, write_pipe

sys.path.insert(0, str(ROOT / "tools"))
from heartbeat import Heartbeat  # noqa: E402
from scratch import scratch_dir  # noqa: E402

LOG = ROOT / "logs" / "studio-revise.log"


def rlog(msg: str) -> None:
    log(msg, LOG)
    log(msg, STUDIO_LOG)


def run(cmd: list[str]) -> int:
    rlog("[REV] " + " ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, **hidden_kwargs())
    rlog(f"[REV] exit={r.returncode}")
    return r.returncode


def owner_busy() -> str:
    ps = read_pipe()
    owner = ps.get("owner_pid")
    if not ps.get("terminal") and pid_alive(owner):
        return f"总控在跑 {ps.get('work') or ''} · {ps.get('stage') or ''}"
    return ""


def all_clip_filters(work: str) -> list[str]:
    out = []
    for c in concat_timeline(work).get("clips") or []:
        out.append(f"{work}/{c['id']}")
    return out


def render_clips(work: str, filters: list[str], hb, heartbeat_min: int) -> int:
    pth = paths_of(work)
    dir04 = pth["dir04"]
    dir04.mkdir(parents=True, exist_ok=True)
    mp = float(load_defaults().get("megapixels_04") or 0.4)
    steps = str(steps_of())
    for i, filt in enumerate(filters, 1):
        rlog(f"[REV] 重渲 {filt}")
        mark_batch(work, "", "确认中", f"重渲 {filt}")
        hb.stage(f"重渲 {filt}")
        write_pipe(stage=f"重渲 {filt}", progress={"clip_i": i, "clip_n": len(filters), "label": filt})
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "watch_render.py"),
                "--heartbeat-nested", "--heartbeat-min", str(heartbeat_min),
                "--",
                "--filter", filt, "--megapixels", str(mp),
                "--output-dir", str(dir04),
                "--fresh", "--no-notify", "--no-concat",
                "--steps", steps,
            ]
        )
        if code != 0:
            mark_batch(work, "", "确认中", f"重渲失败 {filt}")
            return code
        drop_rerun(work, [filt])
    code = concat_04(work, mp)
    if code != 0:
        mark_batch(work, "", "确认中", "重合剪失败")
        return code
    grab_preview(work)
    mark_batch(work, "", "确认中", f"已重渲 {len(filters)} 条")
    rlog("[REV] 重渲完成，确认中")
    return 0


def scripts_only(work: str, note_file: Path, model: str, hb) -> int:
    pth = paths_of(work)
    prev = read_rerun(work)
    url = str((read_batch().get(work) or {}).get("链接") or "") or "https://www.douyin.com/"
    mark_batch(work, "", "确认中", "环境检查")
    hb.stage("环境检查")
    write_pipe(stage="环境检查")
    env = run(envcheck_cmd(url, work.split("/")[0], model, skip_cookie=True))
    if env != 0:
        mark_batch(work, "", "确认中", "环境检查失败（模型或网络）")
        rlog("[REV] 环境检查失败")
        write_pipe(env_failed=True)
        return env
    mark_batch(work, "", "确认中", "改稿中（SDK）")
    hb.stage("改稿中（SDK）")
    write_pipe(stage="改稿中（SDK）")
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
            "--work", work, "--note-file", str(note_file),
            "--dir04", str(pth["dir04"]), "--model", model,
        ]
    )
    if code != 0:
        mark_batch(work, "", "确认中", "改稿 SDK 失败")
        rlog("[REV] 改稿失败")
        return code
    round_lines = read_rerun(work)
    path = scratch_dir(work) / "rerun.txt"
    if not path.is_file():
        mark_batch(work, "", "确认中", "改稿没写出 rerun.txt")
        rlog("[REV] rerun.txt 不存在")
        return 1
    write_rerun(work, prev)
    merged = merge_rerun(work, round_lines)
    if not precheck_until_pass(work, hb):
        mark_batch(work, "", "确认中", "改稿后 precheck 仍 FAIL")
        return 1
    mark_batch(work, "", "确认中", f"脚本已改，待重渲（{len(merged)} 条）")
    rlog(f"[REV] 脚本已改，待重渲 {len(merged)} 条")
    return 0


def main(argv: list[str] | None = None) -> int:
    defaults = load_defaults()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", default="")
    p.add_argument("--note-file", type=Path)
    p.add_argument("--note", default="")
    p.add_argument("--model", default=defaults["model"])
    p.add_argument("--heartbeat-min", type=int, default=int(defaults["heartbeat_min"]))
    p.add_argument("--detach", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--scripts-only", action="store_true")
    p.add_argument("--render", action="store_true")
    p.add_argument("--filter", action="append", dest="filters", default=[])
    p.add_argument("--all-clips", action="store_true")
    args = p.parse_args(argv)

    if args.detach:
        extra = [a for a in (argv or sys.argv[1:]) if a != "--detach"]
        return detach(Path(__file__), extra, LOG)

    prev = read_pipe()
    work = args.work or (prev.get("work") if args.resume else "")
    if not work:
        raise SystemExit("要 --work")
    work = work.replace("\\", "/").strip("/")
    if not args.render:
        args.scripts_only = True

    note_file = args.note_file
    if args.scripts_only:
        if args.resume and not note_file:
            n = prev.get("note_file")
            note_file = Path(n) if n else scratch_dir(work) / "revise-note.txt"
        if args.note and not note_file:
            note_file = scratch_dir(work) / "revise-note.txt"
            note_file.write_text(args.note, encoding="utf-8")
        if not note_file or not Path(note_file).is_file():
            raise SystemExit("没有 --note-file")

    busy = owner_busy() if args.scripts_only else job_busy()
    if busy and not args.resume:
        rlog(f"[REV] 拒绝：{busy}")
        return 2
    if args.resume and owner_busy():
        owner = prev.get("owner_pid")
        if pid_alive(owner) and owner != os.getpid():
            rlog(f"[REV] 已有进程 {owner}，本份退出")
            return 0

    resume_argv = ["--work", work, "--model", args.model, "--heartbeat-min", str(args.heartbeat_min)]
    if args.scripts_only:
        resume_argv += ["--scripts-only", "--note-file", str(Path(note_file).resolve())]
    if args.render:
        resume_argv.append("--render")
        if args.all_clips:
            resume_argv.append("--all-clips")
        for filt in args.filters:
            resume_argv += ["--filter", filt]

    write_pipe(
        kind=KIND_REVISE,
        work=work,
        argv=resume_argv,
        note_file=str(Path(note_file).resolve()) if note_file else "",
        owner_pid=os.getpid(),
        stage="确认中",
        terminal=False,
        env_failed=False,
        started_at=datetime.now().isoformat(timespec="seconds"),
        resume_count=int(prev.get("resume_count") or 0) if args.resume and prev.get("work") == work else 0,
    )
    hb = Heartbeat(work, every_min=args.heartbeat_min)
    hb.model = args.model  # type: ignore[attr-defined]
    try:
        if args.scripts_only:
            hb.start("确认中 · 改稿")
            return scripts_only(work, Path(note_file), args.model, hb)
        filters = list(args.filters or [])
        if args.all_clips:
            filters = all_clip_filters(work)
        if not filters:
            mark_batch(work, "", "确认中", "重渲没有勾选分片")
            rlog("[REV] 没有 --filter")
            return 1
        mark_batch(work, "", "确认中", f"重渲 0.4（{len(filters)} 条）")
        hb.start("确认中 · 重渲")
        return render_clips(work, filters, hb, args.heartbeat_min)
    finally:
        hb.stop()
        write_pipe(terminal=True, stage="确认中")


if __name__ == "__main__":
    raise SystemExit(main())
