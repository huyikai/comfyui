#!/usr/bin/env python3
"""脱离对话的主质检：SDK agent 模式看横条、改脚本、写 leftover / rerun。

plan 模式的 qc_agent 只筛不改。这一步才改对照。不要在 Cursor 对话里等它。
禁止再拉 continue_to_09（防递归）。重渲清单交给调用方去跑。

    python tools/qc_loop_agent.py --work 人间隙/03-执念 --round 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from cursor_sdk_util import hide_child_windows, model_selection  # noqa: E402
from scratch import scratch_dir  # noqa: E402

SCRIPT_ROOT = Path(r"D:\develop\video-script")


def latest_report(work: str) -> Path | None:
    qc = scratch_dir(work, "qc")
    reports = [
        p for p in qc.glob("agent-report-*.md")
        if "部分" not in p.name
    ]
    if not reports:
        return None
    return max(reports, key=lambda p: p.stat().st_mtime)


def prompt_for(work: str, round_i: int, report: Path | None, dir04: Path) -> str:
    scratch = scratch_dir(work)
    leftover = scratch / "leftover.txt"
    rerun = scratch / "rerun.txt"
    history = ROOT / "logs" / "qc-history" / f"{work.replace('/', '-')}.md"
    clips = scratch / "qc" / "clips"
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    report_s = str(report) if report else "（没有初筛报告，自己按横条目录看）"
    return f"""你是脱离 Cursor 对话的主质检 agent。没有用户在看，不要问任何人，不要等确认。

作品：{work}
本轮：第 {round_i} 轮（单条累计最多 5 轮，看履历）
0.4 分片目录：{dir04}
横条目录：{clips}
初筛报告：{report_s}
脚本库：{scripts}
履历：{history}
leftover 必须写到：{leftover}
重渲清单写到：{rerun}（每行一条 --filter，例如 {work}/01-段名/clip-01；没有要重渲的就写空文件）

## 你要做的

1. 读初筛报告。只处理「疑-点名」；拿不准的自己开横条看一眼，说不清就过。
2. 点名的那些用 Read 打开对应 jpg。失败就跑：
   {ROOT / "tools" / "see_image.py"} --strip <横条.jpg>
3. 先改中文对照，再回写英文。规则见仓库 finish-video / never-stop（project rules 已加载）。
4. 闭嘴写成正向动作（唇抿成线、下颌绷紧），别只写 don't speak。
5. 履历里已经 5 轮仍不过的：写入 leftover，不要进 rerun.txt。
6. 改完的 clip 才写进 rerun.txt。没改的不要重渲。
7. 把本轮结论追加到履历。
8. leftover.txt 第一行就是坏镜；没有遗留就写空文件。
9. **收尾必须写出 {rerun}，一条都不用重渲就写空文件。** 文件不存在＝调用方判定本轮
   自检无效、会整轮重来（连续两轮无效就记进遗留），不会当成「都过了」。

## 不许

- 不许跑 continue_to_09.py / make_cover.py / notify.py leftover
- 不许跑 run_video_scripts.py 或 watch_render.py（重渲由调用你的进程去做）
- 不许开其它作品（尤其不要动排队里的下一条）
- 不许删对白、缩时长、跳段、换镜头
- 不许再 spawn 一个 SDK agent 调自己

做完就停。不要写「接下来会…」。
"""


async def run(args) -> int:
    from cursor_sdk import AgentOptions, AsyncAgent, AsyncClient, LocalAgentOptions

    hide_child_windows()

    work = args.work
    report = latest_report(work)
    text = prompt_for(work, args.round, report, args.dir04)
    scratch = scratch_dir(work)
    (scratch / "rerun.txt").write_text("", encoding="utf-8")
    logp = scratch / "qc" / "loop-agent.log"
    logp.parent.mkdir(parents=True, exist_ok=True)
    logp.write_text(f"{datetime.now().isoformat(timespec='seconds')} start round={args.round}\n", encoding="utf-8")

    api_key = os.environ.get("CURSOR_API_KEY") or os.environ.get("CURSOR_AGENT_API_KEY")
    if not api_key:
        leftover = scratch / "leftover.txt"
        note = "SDK 自检未能启动：环境里没有 CURSOR_API_KEY。按现稿合剪出 0.9。"
        prev = leftover.read_text(encoding="utf-8") if leftover.is_file() else ""
        leftover.write_text((prev + "\n" if prev.strip() else "") + note + "\n", encoding="utf-8")
        print("[LOOP] 没有 CURSOR_API_KEY，写入 leftover，交给调用方合剪")
        return 0

    model = model_selection(args.model, args.param)
    opts = AgentOptions(
        model=model,
        api_key=api_key,
        name=f"qc-loop-{work.replace('/', '-')}-r{args.round}",
        mode="agent",
        local=LocalAgentOptions(
            cwd=str(ROOT),
            dirs=[str(ROOT), str(SCRIPT_ROOT)],
            setting_sources=["project"],
        ),
    )
    async with await AsyncClient.launch_bridge(workspace=str(ROOT)) as client:
        result = await AsyncAgent.prompt(text, opts, client=client)

    status = getattr(result, "status", None) or "unknown"
    body = (getattr(result, "result", None) or "")[:4000]
    with logp.open("a", encoding="utf-8") as f:
        f.write(f"status={status}\n{body}\n")
    print(f"[LOOP] status={status}")
    if body:
        print(body[:1500])
    if status not in ("finished", "success"):
        leftover = scratch_dir(work) / "leftover.txt"
        note = f"SDK 自检第 {args.round} 轮 status={status}，未再改脚本。按现稿继续。"
        prev = leftover.read_text(encoding="utf-8") if leftover.is_file() else ""
        leftover.write_text((prev + "\n" if prev.strip() else "") + note + "\n", encoding="utf-8")
        return 0
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True)
    p.add_argument("--dir04", type=Path, required=True)
    p.add_argument("--round", type=int, default=1)
    p.add_argument("--model", default="composer-2.5")
    p.add_argument("--param", nargs="*", default=[])
    args = p.parse_args(argv)
    args.dir04 = args.dir04.expanduser().resolve()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
