#!/usr/bin/env python3
r"""按段并行复核故事逻辑：说话人挂错、因果缺一拍、道具外观不连续这些。

precheck 认格式，也认 timeline 点名物件和开场结果态，但认不出「三十岁的人喊妈妈」。
说话人挂错更阴：画面会忠实地把台词演到错的那张嘴上，分片自检的「说话的人嘴在动」
照样通过——检查项和错误正交，抓不到。所以必须在渲之前用读脚本的方式抓。

一段一个 plan 模式（只读）的 run，**只报疑点不改文件**。对照该段横条报画面覆盖。改由 write_scripts_agent 做。

    .\.venv\Scripts\python.exe tools\logic_review_agent.py --work "人间隙/05-讨厌"

exit 0 = 各段都过；3 = 有疑点（报告已落盘）；1/2 = 没跑成。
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

from cursor_sdk_util import hide_child_windows, model_selection, prompt_with_retry  # noqa: E402
from event_chain import parse_span, strips_covering  # noqa: E402
from scratch import scratch_dir  # noqa: E402

SCRIPT_ROOT = Path(r"D:\develop\video-script")
ISSUE = re.compile(r"^\s*[-*]\s*(?P<clip>clip-\d+|全段)\s*\|\s*(?P<item>[^|]+?)\s*\|\s*(?P<what>[^|]+?)\s*(?:\|\s*(?P<fix>.*))?$")

ITEMS = """\
1 **说话人**：每句 `<d>` 的内容限定了谁能说，跟 `Speaking assignment` 对不对得上。
  称谓（喊「妈妈」的是晚辈）、通报的信息（「孩子找到了」是搜救方说的）、祈使的方向
  （「别去了」是劝阻方说的）、评价的方向。画外音要写成 off-screen，不能塞给画面里的人。
2 **因果链**：上一条的结果是不是下一条的前提，中间缺不缺一拍。
3 **能力与年龄**：这个身份、这个年纪的人做得到这件事吗。
4 **道具与外观连续**：这条出现的东西上一条哪来的；同一个人衣服有没有无故变。
5 **场景与时间**：过去/现在的切换有没有交代；同一场景的光线天气对不对得上。
6 **台词不与动作矛盾**：说「我不敢」的人不能同时主动往下跳。
7 **对得上戏剧核**：这一段演的是不是段总表写的那句。
8 **原片事件链铺满**：拍表 / ticks 点过名的物件、空间、动作顺序按看见→靠近→接触→结果
  写全了没有；开场节拍是不是已经写成结果态（已经抱着、已经拿着），把过程吃掉了。
9 **画面覆盖**：对照附上的横条，原片有而脚本没有的人、道具、动作、镜头必须报。
  双人中景 / 餐桌 establishing 被收成单人特写也算。只报「原片有、脚本无」，不要改文件。"""

PROMPT = """\
你在渲染之前复核一段短剧脚本的**故事逻辑**和**画面覆盖**。
没有用户在等你，不要问任何人。

## 读这些

- 段总表：{overview}
- 这一段的全部 clip：{clips}
- 拍表：{beats}
- 读片时间线：{timeline}
  **只看这一段各 clip「全局时间（源片）」覆盖到的 ticks**，别通读全片。
- 本段横条（已附在消息里，对照「原片有、脚本无」）：
{strips}

作品：{work}　段：{seg}

## 逐条问这九项

{items}

## 怎么回

**只报疑点和建议，不许改任何文件。** 你没有写权限，也不要试。

这一段都过，就只回一个字：

过

有问题的话，一行一条，严格按这个格式，不要写别的段落：

- clip-02 | 1 说话人 | 三十岁的男人对同龄人喊「妈妈」 | 这句应挂给 S3 女孩，或把称谓改成「大姐」
- 全段 | 7 戏剧核 | 段总表写的是「他终于开口」，四条 clip 都在沉默 | clip-04 补一句台词
- clip-01 | 9 画面覆盖 | 横条是长餐桌两侧对坐两人，脚本 Identity lock 只有女儿 | 补父亲入画和餐桌 establishing

第一栏只能是 `clip-XX` 或 `全段`；第二栏是上面九项里的序号加名字；
第三栏是说不通在哪；第四栏是建议怎么改。拿不准的也报，注明「拿不准」。
"""


def segments(work: str) -> list[Path]:
    base = SCRIPT_ROOT / work.replace("\\", "/")
    return sorted(p for p in base.iterdir() if p.is_dir() and any(p.glob("clip-*.md"))) if base.is_dir() else []


def parse_issues(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = ISSUE.match(line)
        if m:
            out.append(
                {
                    "clip": m.group("clip"),
                    "item": m.group("item").strip(),
                    "what": m.group("what").strip(),
                    "fix": (m.group("fix") or "").strip(),
                }
            )
    return out


def covering_strips(work: str, seg: Path) -> list[Path]:
    ov = seg / "00-overview.md"
    if not ov.is_file():
        return []
    span = parse_span(ov.read_text(encoding="utf-8", errors="replace"))
    if not span:
        return []
    return strips_covering(work, *span, limit=10)


async def review(client, model, work: str, seg: Path, timeline: Path, sem, fallback) -> dict:
    from cursor_sdk import SDKImage, UserMessage

    clips = sorted(seg.glob("clip-*.md"))
    strips = covering_strips(work, seg)
    strip_lines = "\n".join(f"  - {p}" for p in strips) or "  （没有横条，只读脚本）"
    text = PROMPT.format(
        overview=seg / "00-overview.md",
        clips="、".join(str(c) for c in clips),
        beats=scratch_dir(work, "source") / "beats.md",
        timeline=timeline,
        strips=strip_lines,
        work=work,
        seg=seg.name,
        items=ITEMS,
    )
    files = [p for p in strips if p.is_file()]
    msg = UserMessage(text=text, images=[SDKImage.from_file(str(p)) for p in files]) if files else text
    async with sem:
        result, _used, err = await prompt_with_retry(
            client, msg, model, fallback, str(ROOT), timeout=180,
        )
    if err:
        return {"seg": seg.name, "error": err}
    body = (getattr(result, "result", None) or "").strip()
    return {"seg": seg.name, "raw": body, "issues": parse_issues(body)}


async def run(args) -> int:
    from cursor_sdk import AsyncClient

    hide_child_windows()

    work = args.work.replace("\\", "/").strip("/")
    segs = segments(work)
    if args.segs:
        segs = [s for s in segs if any(k in s.name for k in args.segs)]
    if not segs:
        print(f"[LOGIC] {SCRIPT_ROOT / work} 下没有带 clip 的段，先写稿")
        return 1
    timeline = scratch_dir(work, "source") / "timeline.md"
    if not timeline.is_file():
        print(f"[LOGIC] 没有 {timeline}，第 8 项（事件链）判不了，仍按其余七项复核")

    model = model_selection(args.model, args.param)
    sem = asyncio.Semaphore(args.concurrency)
    print(f"[LOGIC] {len(segs)} 段 · 并发 {args.concurrency} · {args.model} · plan 模式（逻辑+覆盖，只读）")
    async with await AsyncClient.launch_bridge(workspace=str(ROOT)) as client:
        tasks = [review(client, model, work, s, timeline, sem, args.fallback or None) for s in segs]
        rows = []
        for coro in asyncio.as_completed(tasks):
            row = await coro
            rows.append(row)
            if row.get("error"):
                print(f"  [ERR ] {row['seg']}: {row['error']}")
            else:
                n = len(row["issues"])
                print(f"  [{'疑 ' + str(n) if n else ' 过 '}] {row['seg']}")

    rows.sort(key=lambda r: (not r.get("issues"), r["seg"]))
    issues = sum(len(r.get("issues") or []) for r in rows)
    errs = [r for r in rows if r.get("error")]
    out = scratch_dir(work) / "logic-review.md"
    lines = [
        f"# {work} 故事逻辑复核",
        "",
        f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} · {len(segs)} 段 · "
        f"疑点 {issues} 条 · 跑失败 {len(errs)} 段",
        "",
        "**只报疑点。执行错误自己改；要动故事才能圆的记履历、按现稿继续。**",
        "",
    ]
    for r in rows:
        lines.append(f"## {r['seg']}")
        if r.get("error"):
            lines += ["", f"跑失败：{r['error']}", ""]
            continue
        if not r["issues"]:
            lines += ["", "过", ""]
            continue
        lines.append("")
        for it in r["issues"]:
            lines.append(f"- **{it['clip']}** · {it['item']} — {it['what']}"
                         + (f"　建议：{it['fix']}" if it["fix"] else ""))
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")

    print(f"[LOGIC] 报告 -> {out}")
    print(f"[LOGIC] 疑点 {issues} 条，跑失败 {len(errs)} 段")
    if errs and len(errs) == len(rows):
        return 2
    return 3 if issues else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, help='例如 "人间隙/05-讨厌"')
    p.add_argument("--segs", nargs="*", help="只复核这几段，按目录名子串匹配")
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--model", default="composer-2.5")
    p.add_argument("--param", nargs="*", default=[])
    p.add_argument("--fallback", default="", help="主模型失败时换它再试一次")
    args = p.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
