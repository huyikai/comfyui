#!/usr/bin/env python3
r"""合剪级读图主检：字幕位置、片尾字卡、跨段串脸。脱离对话跑。

分片自检看的是单条画面对不对得上脚本；这一层看的是**拼起来才暴露的东西**——白字压脸、
黄字跑到画面中间、片尾字卡行尾多个逗号、同一张脸在两个不同角色身上。程序日志只能算
时长和响度，这几项只有眼睛能判。

只报不改：点名的追加进 leftover，由遗留邮件带出去，不回头重渲分片。

    .\.venv\Scripts\python.exe tools\concat_qc_agent.py --work "人间隙/03-执念" `
      --leftover .scratch\人间隙-03-执念\leftover.txt

exit 0 = 都过；3 = 有点名项；1 = 没有帧可看。
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from cursor_sdk_util import model_selection, prompt_with_retry  # noqa: E402
from scratch import scratch_dir  # noqa: E402

VERDICT = re.compile(r"^\s*(白字|黄字|片尾|画面|串脸)\s*[:：]\s*(疑-点名|疑-拿不准|疑|过|无)\s*[—\-–]*\s*(.*)$")

FRAME_PROMPT = """\
你在给一条已经合剪完的短剧成片做画面抽检。这是成片第 **{ts}** 秒的一帧。

先只描述你看见了什么（有几个人、脸在哪、画面上有哪些文字、文字在什么位置），
**不要**先下判断。然后按下面四项判。

**1 白字**（底部对白字幕）：在画面底部、没有压住人脸、没有出画、没有和左上的黄字重叠。
  这一帧没有白字就判 `无`。
**2 黄字**（左上角的解释性标题，只该在每个「曾经／后来」块开头约 2.5 秒出现）：
  贴在左上角、没有压脸、没有跑到画面中间或底部。这一帧没有黄字就判 `无`。
**3 片尾**（只有片尾字卡那一帧要判）：各行左右对齐、**行尾没有多余的逗号**、
  没有错别字或乱码字符。不是片尾帧就判 `无`。
**4 画面**：能**点名**的崩坏——多指少指多肢、穿模、画面里生成了真汉字或乱码
  （招牌、徽章、肩章、贴纸）、道具明显异常、融化。
  **运动模糊、压缩发糊、暗部噪点不算。**

严格按格式回，不要写别的段落：

看图: 你看见什么
白字: 过|疑-点名|疑-拿不准|无 — 现象
黄字: 过|疑-点名|疑-拿不准|无 — 现象
片尾: 过|疑-点名|疑-拿不准|无 — 现象
画面: 过|疑-点名|疑-拿不准|无 — 现象
"""

CROSS_PROMPT = """\
这是同一条短剧成片按时间顺序抽的 {n} 帧（时间：{times}）。整片讲的是不同段落、
不同人物的几个小故事，**段与段之间的人物应该是不同的人**。

只判一件事：**有没有把同一张脸用在两个不同角色身上**。

同一段内同一个人反复出现是正常的，不要报。要报的是：两个明显属于不同段落
（场景、服装、时间都变了）的画面里，出现了同一张脸却在演不同的人。

先逐帧一句话描述你看见几个人、长什么样、穿什么，再给结论。

严格按格式收尾，不要写别的段落：

串脸: 过|疑-点名|疑-拿不准 — 哪两帧、为什么觉得是同一张脸
"""


def parse(text: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        m = VERDICT.match(line)
        if m and m.group(1) not in out:
            out[m.group(1)] = (m.group(2), m.group(3).strip())
    return out


def seconds_of(frame: Path) -> float:
    m = re.search(r"(\d{6})", frame.stem)
    return int(m.group(1)) / 100 if m else 0.0


def pick_cross_frames(frames: list[Path], limit: int = 6) -> list[Path]:
    """串脸一次最多送 6 张。12 张全塞进一个 prompt，SDK 会挂到没有超时。"""
    if len(frames) <= limit:
        return frames
    last = frames[-1]
    body = frames[:-1]
    step = max(1, len(body) / (limit - 1))
    picked = [body[int(i * step)] for i in range(limit - 1)]
    if last not in picked:
        picked.append(last)
    return picked


def named(v: dict[str, tuple[str, str]]) -> list[str]:
    return [k for k, (s, _) in v.items() if s == "疑-点名"]


async def judge_frame(client, model, frame: Path, sem, fallback) -> dict:
    from cursor_sdk import SDKImage, UserMessage

    ts = f"{seconds_of(frame):.2f}"
    msg = UserMessage(
        text=FRAME_PROMPT.format(ts=ts),
        images=[SDKImage.from_file(str(frame))],
    )
    async with sem:
        result, _used, err = await prompt_with_retry(
            client, msg, model, fallback, str(ROOT), retries=2, timeout=90
        )
    if err:
        return {"frame": frame.name, "ts": ts, "error": err}
    body = (getattr(result, "result", None) or "").strip()
    return {"frame": frame.name, "ts": ts, "raw": body, "verdicts": parse(body)}


async def judge_cross(client, model, frames: list[Path], fallback) -> dict:
    from cursor_sdk import SDKImage, UserMessage

    times = "、".join(f"{seconds_of(f):.1f}s" for f in frames)
    msg = UserMessage(
        text=CROSS_PROMPT.format(n=len(frames), times=times),
        images=[SDKImage.from_file(str(f)) for f in frames],
    )
    result, _used, err = await prompt_with_retry(
        client, msg, model, fallback, str(ROOT), retries=1, timeout=90
    )
    if err:
        return {"frame": "跨段", "ts": "-", "error": err}
    body = (getattr(result, "result", None) or "").strip()
    return {"frame": "跨段", "ts": "-", "raw": body, "verdicts": parse(body)}


async def run(args) -> int:
    from cursor_sdk import AsyncClient

    work = args.work.replace("\\", "/").strip("/")
    qc = args.dir or scratch_dir(work, "qc")
    frames = sorted(Path(qc).glob(f"{args.tag}*.jpg"), key=seconds_of)
    if args.limit:
        frames = frames[: args.limit]
    if not frames:
        print(f"[CQC] {qc} 里没有 {args.tag}*.jpg，先跑 qc_frames.py <成片> --every 12 --tail")
        return 1

    model = model_selection(args.model, args.param)
    fallback = args.fallback or None
    sem = asyncio.Semaphore(args.concurrency)
    print(f"[CQC] {len(frames)} 帧 · 并发 {args.concurrency} · {args.model} · plan 模式（只读）")
    async with await AsyncClient.launch_bridge(workspace=str(ROOT)) as client:
        tasks = [judge_frame(client, model, f, sem, fallback) for f in frames]
        rows = []
        for coro in asyncio.as_completed(tasks):
            row = await coro
            rows.append(row)
            if row.get("error"):
                print(f"  [ERR ] {row['ts']}s: {row['error']}")
            else:
                hard = named(row["verdicts"])
                print(f"  [{'点名' if hard else ' ok '}] {row['ts']}s"
                      + (f" -> {'/'.join(hard)}" if hard else ""))
        if not args.no_cross and len(frames) > 1:
            cross_frames = pick_cross_frames(frames)
            print(f"[CQC] 跨段串脸 {len(cross_frames)} 帧（最多 6）", flush=True)
            cross = await judge_cross(client, model, cross_frames, fallback)
            rows.append(cross)
            if cross.get("error"):
                print(f"  [ERR ] 跨段串脸: {cross['error']}")
            else:
                hard = named(cross["verdicts"])
                print(f"  [{'点名' if hard else ' ok '}] 跨段串脸")

    rows.sort(key=lambda r: (not named(r.get("verdicts") or {}), r.get("ts", "")))
    hits: list[str] = []
    for r in rows:
        for k, (s, why) in (r.get("verdicts") or {}).items():
            if s == "疑-点名":
                where = "跨段" if r["frame"] == "跨段" else f"{r['ts']}s"
                hits.append(f"成片 {where} · {k}：{why}")

    out = scratch_dir(work, "qc") / "concat-review.md"
    lines = [
        f"# {work} 合剪级读图主检",
        "",
        f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} · {len(frames)} 帧 · 点名 {len(hits)} 条",
        "",
        "字幕位置和片尾字卡的问题改 `run_video_scripts.py` 的 ASS 样式或段总表，",
        "`--concat-only` 重合剪即可，**不要重生成分片**。只有串脸和确实是画面的问题才退回分片级。",
        "",
    ]
    for r in rows:
        lines.append(f"## {r['frame']}" + (f"（{r['ts']}s）" if r.get("ts") not in ("-", None) else ""))
        if r.get("error"):
            lines += ["", f"跑失败：{r['error']}", ""]
            continue
        for k, (s, why) in (r.get("verdicts") or {}).items():
            lines.append(f"- **{k}** `{s}` {why}")
        if not r.get("verdicts"):
            lines += ["", "```", (r.get("raw") or "")[:1200], "```"]
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"[CQC] 报告 -> {out}")

    if hits and args.leftover:
        path = Path(args.leftover)
        path.parent.mkdir(parents=True, exist_ok=True)
        prev = path.read_text(encoding="utf-8") if path.is_file() else ""
        body = "合剪级读图点名：\n" + "\n".join(f"- {h}" for h in hits)
        path.write_text((prev + "\n" if prev.strip() else "") + body + "\n", encoding="utf-8")
        print(f"[CQC] {len(hits)} 条已进 {path}")

    print(f"[CQC] 点名 {len(hits)} 条")
    return 3 if hits else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, help='例如 "人间隙/03-执念"')
    p.add_argument("--dir", type=Path, help="成片抽帧目录，默认 .scratch/<作品>/qc")
    p.add_argument("--tag", default="q", help="抽帧文件名前缀，qc_frames 默认 q")
    p.add_argument("--leftover", type=Path, help="点名项追加到这个 leftover.txt")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--no-cross", action="store_true", help="不做跨段串脸那一次汇总")
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--model", default="gemini-3.7-flash")
    p.add_argument("--param", nargs="*", default=["effort=low"])
    p.add_argument("--fallback", default="composer-2.5")
    args = p.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
