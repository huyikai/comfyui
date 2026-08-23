#!/usr/bin/env python3
"""工作室总控：链接做到 0.4 合剪后停在「待确认」。不跑机器自检、不开 0.9。

    python studio/pipeline.py --detach --urls <链接...>
    python tools/run_pipeline.py --detach --work 人间隙/05-讨厌 --url ...   # 兼容入口
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.defaults import load as load_defaults
from studio.jobs import detach, hidden_kwargs, log
from studio.ops import concat_04, concat_exists, grab_preview, precheck_until_pass, wipe_script_segments
from studio.paths import (
    COOKIES,
    KIND_TO04,
    PAST_04,
    PYTHON,
    ROOT,
    SCRIPT_ROOT,
    SKIP_STAGES,
    STUDIO_LOG,
    paths_of,
    work_dir,
)
from studio.state import job_busy, mark_batch, next_queued, read_batch, read_pipe, url_to_work, write_pipe

sys.path.insert(0, str(ROOT / "tools"))
from heartbeat import Heartbeat  # noqa: E402
from scratch import scratch_dir  # noqa: E402

PIPE_LOG = ROOT / "logs" / "run_pipeline.log"


def plog(msg: str) -> None:
    log(msg, PIPE_LOG)
    log(msg, STUDIO_LOG)


def run(cmd: list[str], cwd: Path | None = None) -> int:
    plog("[PIPE] " + " ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=str(cwd or ROOT), stdin=subprocess.DEVNULL, **hidden_kwargs())
    plog(f"[PIPE] exit={r.returncode}")
    return r.returncode


def set_stage(hb: Heartbeat, stage: str) -> None:
    write_pipe(stage=stage)
    hb.stage(stage)


def used_slots(account: str) -> set[int]:
    root = SCRIPT_ROOT / account
    used: set[int] = set()
    if not root.is_dir():
        return used
    for p in root.iterdir():
        m = re.match(r"^(\d+)-", p.name)
        if m:
            used.add(int(m.group(1)))
    return used


def next_slot(account: str, extra: set[int] | None = None) -> int:
    used = used_slots(account)
    if extra:
        used |= extra
    return (max(used) + 1) if used else 1


def next_work(account: str, title: str) -> str:
    safe = re.sub(r"[^\w\u4e00-\u9fff]+", "", title) or "未命名"
    return f"{account}/{next_slot(account):02d}-{safe[:8]}"


def claim_next(done: str, heartbeat_min: int) -> None:
    nxt = next_queued(done)
    if not nxt:
        plog("[PIPE] 排队里没有带链接的下一条")
        return
    work, url = nxt
    plog(f"[PIPE] 领下一条 {work}")
    detach(
        Path(__file__),
        ["--work", work, "--url", url, "--heartbeat-min", str(heartbeat_min), "--claim-next"],
        PIPE_LOG,
    )


def which_ytdlp() -> str:
    found = shutil.which("yt-dlp")
    if not found:
        raise SystemExit("找不到 yt-dlp")
    return found


def has_clips(dest: Path) -> bool:
    return any(dest.rglob("clip-*.md"))


def dump_info(url: str) -> dict:
    ytdlp = which_ytdlp()
    cmd = [ytdlp, "--cookies", str(COOKIES), "--dump-json", "--skip-download", url]
    r = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(ROOT), **hidden_kwargs(),
    )
    if r.returncode != 0 or not r.stdout.strip():
        plog(f"[PIPE] dump-json 失败：{(r.stderr or '')[-400:]}")
        return {}
    try:
        return json.loads(r.stdout.splitlines()[-1])
    except json.JSONDecodeError:
        return {}


def download(work: str, url: str) -> bool:
    dest = work_dir(work)
    dest.mkdir(parents=True, exist_ok=True)
    mp4 = dest / "原片.mp4"
    if mp4.is_file() and mp4.stat().st_size > 100_000:
        plog(f"[PIPE] 已有原片 {mp4}")
        return True
    ytdlp = which_ytdlp()
    code = run([ytdlp, "--cookies", str(COOKIES), "-o", str(dest / "原片.%(ext)s"), url])
    if code != 0 or not any(dest.glob("原片.*")):
        return False
    found = next(dest.glob("原片.*"))
    if found.suffix.lower() != ".mp4":
        found.rename(mp4)
    run(
        [
            ytdlp, "--cookies", str(COOKIES),
            "--write-all-thumbnails", "--skip-download",
            "-o", str(dest / "thumb.%(id)s.%(key)s.%(ext)s"),
            url,
        ]
    )
    covers = [
        p for p in dest.glob("thumb.*")
        if "cover" in p.name.lower() and "origin" not in p.name.lower() and "dynamic" not in p.name.lower()
    ]
    if not covers:
        covers = list(dest.glob("thumb.*cover*"))
    if covers:
        cover = dest / "原封面.jpg"
        shutil.copyfile(covers[0], cover)
        plog(f"[PIPE] 原封面 {cover}")
    for p in dest.glob("thumb.*"):
        if p.name.startswith("thumb.") and p.suffix.lower() in {".jpg", ".jpeg", ".webp", ".png"}:
            if "原封面" not in p.name:
                try:
                    p.unlink()
                except OSError:
                    pass
    return (dest / "原片.mp4").is_file() or any(dest.glob("原片.*"))


def stub_publish(work: str, url: str, info: dict, failed: str = "") -> None:
    dest = work_dir(work)
    dest.mkdir(parents=True, exist_ok=True)
    pub = dest / "发布.md"
    title = (info.get("title") or work.split("/")[-1]).strip()
    desc = (info.get("description") or "").strip()
    body = [
        f"# {work.split('/')[-1]} · 发布",
        "",
        f"标题和封面字用 **{title}**。",
        "",
        "## 标题",
        "",
        title,
        "",
        "## 正文（贴抖音）",
        "",
        desc[:400] if desc else "",
        "",
        "## 原案归档",
        "",
        f"- 源链接：{url}",
        f"- 原标题：{title}",
        f"- 原文案：{desc[:800] if desc else '（dump-json 未取到）'}",
        f"- 账号：{info.get('uploader') or info.get('channel') or ''}",
        "- 原封面：[`原封面.jpg`](原封面.jpg)" if (dest / "原封面.jpg").is_file() else "- 原封面：未下到",
        "- 高赞评论：待补",
    ]
    if failed:
        body += ["", "## 取材", "", failed]
    if not pub.is_file():
        pub.write_text("\n".join(body) + "\n", encoding="utf-8")


def spawn_gui() -> None:
    try:
        from studio.app import spawn as spawn_gui_win

        spawn_gui_win()
    except Exception as e:  # noqa: BLE001
        plog(f"[PIPE] studio gui skipped: {e}")


def maybe_claim_next(work: str, heartbeat_min: int) -> None:
    if read_pipe().get("env_failed"):
        plog("[PIPE] 环境失败，整批停，不领下一条")
        return
    stage = (read_batch().get(work) or {}).get("阶段") or ""
    if stage not in PAST_04 and stage not in SKIP_STAGES:
        plog(f"[PIPE] {work} 停在「{stage}」，不领下一条")
        return
    claim_next(work, heartbeat_min)


def enqueue_batch(args: argparse.Namespace) -> int:
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "envcheck.py"),
            "--url", args.urls[0], "--mail", "--label", args.account, "--require-key",
        ]
    )
    if code != 0:
        plog("[PIPE] 环境检查失败，整批不开跑（邮件已发）")
        return code

    known = url_to_work()
    claimed: list[tuple[str, str]] = []
    allocated: set[int] = set()
    for i, url in enumerate(args.urls):
        seen = known.get(url.strip())
        if seen:
            work, stage = seen
            if stage in PAST_04:
                plog(f"[PIPE] {url} 已过 0.4 门或已出成片（{work} · {stage}），跳过")
                continue
            plog(f"[PIPE] {url} 已占号 {work}，复用不新开")
            if not args.dry_run:
                mark_batch(work, url, "排队", "同批授权，等前一条 0.4 待确认")
            claimed.append((work, url))
            continue
        info = dump_info(url)
        raw = (info.get("title") or "").strip()
        safe = re.sub(r"[^\w\u4e00-\u9fff]+", "", raw)[:8] or f"待定{i + 1}"
        n = next_slot(args.account, allocated)
        allocated.add(n)
        work = f"{args.account}/{n:02d}-{safe}"
        if args.dry_run:
            plog(f"[PIPE] 试算 {work}  <- {url}  标题「{raw[:40]}」")
            claimed.append((work, url))
            continue
        work_dir(work).mkdir(parents=True, exist_ok=True)
        stub_publish(work, url, info)
        mark_batch(work, url, "排队", "同批授权，等前一条 0.4 待确认")
        plog(f"[PIPE] 占号 {work}  <- {url}")
        claimed.append((work, url))

    if args.dry_run:
        plog(f"[PIPE] 试算完成，{len(claimed)} 条。没有占号、没有开跑")
        return 0
    if not claimed:
        plog("[PIPE] 这批链接都已过 0.4 门或已出成片，没有要跑的")
        return 0

    first, first_url = claimed[0]
    plog(f"[PIPE] 整批 {len(claimed)} 条，先跑 {first} 到 0.4 待确认")
    return detach(
        Path(__file__),
        [
            "--work", first, "--url", first_url,
            "--heartbeat-min", str(args.heartbeat_min), "--claim-next",
            "--account", args.account, "--model", args.model,
        ],
        PIPE_LOG,
    )


def logic_stale(work: str) -> bool:
    report = scratch_dir(work) / "logic-review.md"
    if not report.is_file():
        return True
    clips = list(work_dir(work).rglob("clip-*.md"))
    if not clips:
        return False
    return report.stat().st_mtime < max(c.stat().st_mtime for c in clips)


def pipeline(args: argparse.Namespace) -> int:
    prev = read_pipe()
    url = args.url or ""
    defaults = load_defaults()
    model = args.model or defaults["model"]
    if args.work:
        work = args.work.replace("\\", "/").strip("/")
    elif args.resume and prev.get("work"):
        work = prev["work"]
        url = url or prev.get("url") or ""
        plog(f"[PIPE] 续跑 {work}，上次死在「{prev.get('stage') or '?'}」 kind={prev.get('kind')}")
    else:
        if not args.title:
            raise SystemExit("没有 --work 时必须给 --title")
        work = next_work(args.account, args.title)
        plog(f"[PIPE] 占号 {work}")

    if not args.resume:
        busy = job_busy()
        if busy:
            plog(f"[PIPE] 拒绝：{busy}")
            return 2

    resume_argv = ["--work", work, "--heartbeat-min", str(args.heartbeat_min), "--model", model]
    if url:
        resume_argv += ["--url", url]
    if args.claim_next:
        resume_argv.append("--claim-next")
    if args.account:
        resume_argv += ["--account", args.account]
    same_work = args.resume and prev.get("work") == work
    write_pipe(
        kind=KIND_TO04,
        work=work,
        url=url,
        argv=resume_argv,
        owner_pid=os.getpid(),
        stage="环境检查",
        terminal=False,
        resume_count=int(prev.get("resume_count") or 0) if same_work else 0,
        env_failed=False,
        started_at=(prev.get("started_at") if same_work else None)
        or datetime.now().isoformat(timespec="seconds"),
    )

    hb = Heartbeat(work, every_min=args.heartbeat_min)
    hb.model = model  # type: ignore[attr-defined]
    hb.start("环境检查")
    mark_batch(work, url, "环境检查", "")
    try:
        code = _pipeline(args, work, url, hb, model)
    finally:
        hb.stop()
    write_pipe(terminal=True, exit_code=code, stage=(read_pipe().get("stage") or "待确认"))
    if args.claim_next:
        maybe_claim_next(work, args.heartbeat_min)
    return code


def _pipeline(args: argparse.Namespace, work: str, url: str, hb: Heartbeat, model: str) -> int:
    defaults = load_defaults()
    mp04 = float(defaults.get("megapixels_04") or 0.4)
    if url:
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "envcheck.py"),
                "--url", url, "--mail", "--label", work.split("/")[0], "--require-key",
            ]
        )
        if code != 0:
            mark_batch(work, url, "环境检查", "cookie 或 API key 失败，已停")
            write_pipe(env_failed=True)
            plog("[PIPE] 环境检查失败，停")
            return code

    dest = work_dir(work)
    dest.mkdir(parents=True, exist_ok=True)
    info = dump_info(url) if url else {}
    stub_publish(work, url, info)

    if url:
        set_stage(hb, "取材")
        mark_batch(work, url, "取材", "")
        if not download(work, url):
            stub_publish(work, url, info, "取材失败，未生成")
            mark_batch(work, url, "跳过", "下片失败，占号未生成")
            plog("[PIPE] 下片失败，占号跳过")
            return 0

    mp4 = dest / "原片.mp4"
    if not mp4.is_file():
        found = next(iter(dest.glob("原片.*")), None)
        if found:
            mp4 = found
    if not mp4 or not mp4.is_file():
        mark_batch(work, url, "跳过", "没有原片")
        return 0

    timeline = scratch_dir(work, "source") / "timeline.md"
    if not timeline.is_file() or args.fresh_source:
        set_stage(hb, "读片")
        mark_batch(work, url, "读片", "")
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "source_agent.py"),
                str(mp4), "--work", work, "--refine-model", model,
            ]
        )
        if code != 0:
            mark_batch(work, url, "跳过", "读片失败")
            plog("[PIPE] 读片失败")
            return code

    if args.fresh_write:
        wipe_script_segments(work)
    if not has_clips(dest) or args.fresh_write:
        set_stage(hb, "写稿")
        mark_batch(work, url, "写稿", "")
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
                "--work", work, "--model", model,
            ]
        )
        if code != 0:
            mark_batch(work, url, "跳过", "写稿 SDK 失败")
            return code

    set_stage(hb, "precheck")
    mark_batch(work, url, "写稿", "precheck")
    if not precheck_until_pass(work, hb):
        mark_batch(work, url, "跳过", "precheck 三次仍 FAIL")
        plog("[PIPE] precheck 三次失败，不渲")
        return 1

    if logic_stale(work) or args.fresh_logic:
        set_stage(hb, "故事逻辑复核")
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "logic_review_agent.py"),
                "--work", work, "--model", model,
            ]
        )
        report = scratch_dir(work) / "logic-review.md"
        if code == 3 and report.is_file():
            set_stage(hb, "按复核改稿")
            run(
                [
                    str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
                    "--work", work, "--fix-logic", str(report), "--model", model,
                ]
            )
            if not precheck_until_pass(work, hb):
                mark_batch(work, url, "跳过", "复核改稿后 precheck 仍 FAIL")
                return 1
        elif code not in (0, 3):
            plog(f"[PIPE] 逻辑复核没跑成 exit={code}，按现稿继续")

    concat04 = paths_of(work)["concat04"]
    if concat_exists(concat04):
        plog(f"[PIPE] 已有 0.4 成片，跳过渲/合 {concat04}")
    else:
        mark_batch(work, url, "渲0.4", "")
        set_stage(hb, "渲 0.4")
        dir04 = paths_of(work)["dir04"]
        dir04.mkdir(parents=True, exist_ok=True)
        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "watch_render.py"),
                "--heartbeat-nested", "--heartbeat-min", str(args.heartbeat_min),
                "--",
                "--filter", work, "--megapixels", str(mp04), "--no-concat",
                "--output-dir", str(dir04), "--steps", str(int(defaults.get("steps") or 4)),
            ]
        )
        if code != 0:
            mark_batch(work, url, "跳过", "0.4 渲染失败")
            return code

        set_stage(hb, "合0.4")
        mark_batch(work, url, "合0.4", "")
        code = concat_04(work, mp04)
        if code != 0:
            mark_batch(work, url, "跳过", "0.4 合剪失败")
            return code
    grab_preview(work)
    mark_batch(work, url, "待确认", str(concat04))
    set_stage(hb, "待确认")
    plog(f"[PIPE] {work} 0.4 成片待确认")
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    defaults = load_defaults()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", default="", help="人间隙/05-讨厌；不给则 --account + --title 占号")
    p.add_argument("--account", default=defaults["account"])
    p.add_argument("--title", default="")
    p.add_argument("--url", default="")
    p.add_argument("--urls", nargs="*", default=[], help="一次丢多条：占号、排队、每条停在 0.4 待确认")
    p.add_argument("--detach", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--heartbeat-min", type=int, default=int(defaults["heartbeat_min"]))
    p.add_argument("--model", default=defaults["model"])
    p.add_argument("--fresh-source", action="store_true")
    p.add_argument("--fresh-write", action="store_true")
    p.add_argument("--fresh-logic", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--claim-next",
        action="store_true",
        help="0.4 待确认（或跳过）之后领排队里下一条。GUI 批量开跑会带上。不要再等 0.9 邮件",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.detach:
        extra = [a for a in (argv or sys.argv[1:]) if a != "--detach"]
        spawn_gui()
        return detach(Path(__file__), extra, PIPE_LOG)
    if args.urls:
        spawn_gui()
        return enqueue_batch(args)
    if args.resume and not args.work:
        if not read_pipe().get("work"):
            raise SystemExit("--resume 但 logs/pipeline-state.json 里没有作品")
    elif not args.work and not (args.title and args.url):
        raise SystemExit("要 --work，或 --account --title --url，或 --resume")
    return pipeline(args)


if __name__ == "__main__":
    raise SystemExit(main())
