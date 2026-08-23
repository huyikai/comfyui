#!/usr/bin/env python3
"""脱离对话的写稿：Pass A 拆段总表，Pass B 一段一个 agent 并强制开本段横条。

    python tools/write_scripts_agent.py --work 人间隙/05-讨厌
    python tools/write_scripts_agent.py --work 人间隙/05-讨厌 --pass plan
    python tools/write_scripts_agent.py --work 人间隙/05-讨厌 --pass seg --seg 01-婚姻
    python tools/write_scripts_agent.py --work 人间隙/05-讨厌 --fix-precheck precheck.log
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from cursor_sdk_util import hide_child_windows, model_selection  # noqa: E402
from event_chain import parse_span, strips_covering  # noqa: E402
from scratch import scratch_dir  # noqa: E402

SCRIPT_ROOT = Path(r"D:\develop\video-script")
SEG_DIR = re.compile(r"^\d{2}-")


def segment_dirs(work: str) -> list[Path]:
    base = SCRIPT_ROOT / work.replace("\\", "/")
    if not base.is_dir():
        return []
    return sorted(
        p for p in base.iterdir()
        if p.is_dir() and SEG_DIR.match(p.name) and (p / "00-overview.md").is_file()
    )


def skill_paths() -> tuple[Path, Path, Path, Path]:
    writing = SCRIPT_ROOT / ".cursor" / "skills" / "writing-h3-replica-scripts" / "SKILL.md"
    h3 = SCRIPT_ROOT / ".cursor" / "skills" / "h3-prompt-writing" / "SKILL.md"
    base = SCRIPT_ROOT / ".cursor" / "skills" / "h3-prompt-writing" / "references" / "base-en.txt"
    sample = SCRIPT_ROOT / "人间隙" / "03-执念"
    return writing, h3, base, sample


def prompt_plan(work: str) -> str:
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    beats = scratch_dir(work, "source") / "beats.md"
    writing, h3, base, sample = skill_paths()
    return f"""你是脱离 Cursor 对话的写稿 agent（Pass A：只拆段）。没有用户，不要问。

作品：{work}
落盘目录：{scripts}
拍表：{beats}（没有就读同目录 timeline.md / timeline.json）
必须先读：{writing}、{h3}、{base}（T2VA）
参考骨架：{sample / "00-overview.md"}
发布草稿：{scripts / "发布.md"}（已有原案归档就补正文，不要删原案）

## 要做

只根据拍表按事件拆段（不是按刀），写出：
- {scripts / "00-overview.md"}（合剪顺序、各段源片起止、片尾字卡）
- 每段目录 `NN-段名/00-overview.md`：必须写 ``全局时间（源片）：`a.aa – b.bb` ``、戏剧核、人物表、屏幕字。
- 补全 发布.md

**这一步不要写 clip-XX.md。**

段总表标 `` `clip-XX.md`：过去/现在 `` 可以先列拟切的条数，Pass B 再落 clip。

## 不许

- 不许写 clip、不许跑渲染、不许开其它作品、不许再 spawn SDK
- 不许编对白；对白原文以拍表为准

写完就停。
"""


def covering_strips(work: str, seg: Path) -> tuple[list[Path], list[Path]]:
    ov = seg / "00-overview.md"
    if not ov.is_file():
        return [], []
    span = parse_span(ov.read_text(encoding="utf-8", errors="replace"))
    if not span:
        return [], []
    listed = strips_covering(work, *span, limit=80)
    attached = strips_covering(work, *span, limit=10)
    return listed, attached


def prompt_seg(work: str, seg: Path, listed: list[Path]) -> str:
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    beats = scratch_dir(work, "source") / "beats.md"
    tjson = scratch_dir(work, "source") / "timeline.json"
    writing, h3, base, sample = skill_paths()
    ov = seg / "00-overview.md"
    strip_lines = "\n".join(f"- {p}" for p in listed) or "（没有横条，按拍表写）"
    sample_clip = next(iter((sample / "01-婚姻").glob("clip-01.md")), sample / "01-婚姻" / "clip-01.md")
    return f"""你是脱离 Cursor 对话的写稿 agent（Pass B：只写这一段）。没有用户，不要问。

作品：{work}
只写这一段：{seg}
段总表：{ov}
拍表：{beats}
timeline.json：{tjson}
必须先读：{writing}、{h3}、{base}（T2VA）
参考骨架：{sample_clip}
作品总表：{scripts / "00-overview.md"}（只改这一段相关行，不要重写别的段）

## 必须开图

下面是本段源片区间覆盖到的横条，**每一张都要用 Read 打开**，再写对照。禁止只根据拍表摘要写、不开图。
外观锁另外再开 2–3 张人最清楚的单帧（`.scratch` 下 `frames/`）。

{strip_lines}

## 要做

先中文对照写满，再回写英文三字段。写出本段全部 `clip-XX.md`，并补全本段 00-overview 的时长表、分段文件、`` `clip-XX.md`：过去/现在 ``。
每条对照必须有 **事件链** 栏（看见→靠近→接触→结果）。拍表 / OCR 对白必须进某个 clip 的 `<d>` 和表演节拍。

铁律：
- Identity lock 只写本条入画的人；空位写实物
- 对白以 OCR 白字为准；黄字不进 <d>
- 汉字只出现在 <d> 里
- 表演节拍对白必须是合剪能抽的三种写法之一
- 闭嘴写成正向动作；开场不要 already holding
- 单条 4.00–15.00 秒；不足 4 秒写 4.00
- 落盘前过故事逻辑八项；执行错误当场改

## 不许

- 不许写其它段的 clip、不许跑渲染、不许再 spawn SDK
- 不许编对白、删对白、跳段、缩时长

写完就停。
"""


def prompt_fix(work: str, log_text: str) -> str:
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    return f"""你是脱离对话的写稿修复 agent。precheck 未通过。不要问用户。

作品：{work}
脚本目录：{scripts}
precheck 输出：

```
{log_text[-8000:]}
```

只改 [FAIL] 对应的对照和英文。不要删对白、不要缩时长、不要开其它作品、不要跑渲染。
改完就停。
"""


def prompt_logic(work: str, report: str) -> str:
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    history = ROOT / "logs" / "qc-history" / f"{work.replace('/', '-')}.md"
    return f"""你是脱离对话的写稿修复 agent。故事逻辑复核报回了疑点。不要问用户。

作品：{work}
脚本目录：{scripts}
履历：{history}

复核报告（只报疑点，没有改过任何文件）：

```
{report[-12000:]}
```

## 按「改还是记」分流，两类都不许停下来问

- **执行错误**（改完这一段讲的还是同一件事）：直接改。说话人挂错、画外音被塞给画面里的
  人、锁句不一致、节拍没铺满、总表与 clip 对白不一致、跳过原片过程只写结果态。
  先改中文对照，再回写英文三字段。
- **故事漏洞**（要加一拍、改人物关系、改动机才能圆）：**不改**，追加进履历，按现稿继续。

报告里判断本身站不住的（它读错了脚本），在履历里写明「已排除」，不要跟着改。

## 不许

- 不许删对白、缩时长、跳段、换镜头
- 不许开其它作品、不许跑渲染 / precheck 之外的东西
- 不许再 spawn SDK agent 调自己

改完把这一轮结论追加到履历，然后停。
"""


def prompt_note(work: str, note: str, dir04: Path) -> str:
    scripts = SCRIPT_ROOT / work.replace("\\", "/")
    history = ROOT / "logs" / "qc-history" / f"{work.replace('/', '-')}.md"
    leftover = scratch_dir(work) / "leftover.txt"
    rerun = scratch_dir(work) / "rerun.txt"
    clips = scratch_dir(work, "qc") / "clips"
    return f"""你是脱离对话的改稿 agent。人看过 0.4 成片，写下了修改建议。不要问用户。

作品：{work}
脚本目录：{scripts}
0.4 分片目录：{dir04}
横条目录（有就看）：{clips}
履历：{history}
leftover 写到：{leftover}
重渲清单必须写到：{rerun}
（每行一条 --filter，例如 {work}/01-段名/clip-01；没改画面的 clip 不要写；一条都不用重渲就写空文件）

## 人的建议

```
{note[-12000:]}
```

## 要做

1. 先读建议点名的那些 clip 的中文对照和英文。横条在的话用 Read 打开对应 jpg。
2. 先改中文对照，再回写英文三字段。表演节拍对白必须是合剪能抽出来的写法。
3. 改过画面的 clip 才进 rerun.txt。只改了总表字幕时间、没动英文表演的，也要进 rerun 吗？不要——那条 `--concat-only` 会重烧字幕。只把需要重生成画面的写入 rerun。
4. 把这一轮结论追加到履历。
5. **必须写出 {rerun}**。文件不存在＝调用方当失败。

## 不许

- 不许跑 run_video_scripts / watch_render / continue_to_09 / run_pipeline / studio 渲染入口
- 不许开其它作品、不许删对白、缩时长、跳段、换镜头
- 不许再 spawn SDK agent 调自己

改完就停。
"""


def _message(text: str, images: list[Path] | None):
    from cursor_sdk import SDKImage, UserMessage

    files = [p for p in (images or []) if p.is_file()][:10]
    if not files:
        return text
    try:
        return UserMessage(text=text, images=[SDKImage.from_file(str(p)) for p in files])
    except Exception:
        return text


async def _one(client, text: str, name: str, model, api_key: str, logp: Path,
               images: list[Path] | None = None) -> int:
    from cursor_sdk import AgentOptions, AsyncAgent, LocalAgentOptions

    opts = AgentOptions(
        model=model,
        api_key=api_key,
        name=name,
        mode="agent",
        local=LocalAgentOptions(
            cwd=str(ROOT),
            dirs=[str(ROOT), str(SCRIPT_ROOT)],
            setting_sources=["project"],
        ),
    )
    result = await AsyncAgent.prompt(_message(text, images), opts, client=client)
    status = getattr(result, "status", None) or "unknown"
    body = (getattr(result, "result", None) or "")[:4000]
    with logp.open("a", encoding="utf-8") as f:
        f.write(f"{name} status={status}\n{body}\n")
    print(f"[WRITE] {name} status={status}")
    if body:
        print(body[:1500])
    return 0 if status in ("finished", "success") else 1


async def run(args) -> int:
    from cursor_sdk import AsyncClient

    hide_child_windows()
    work = args.work.replace("\\", "/").strip("/")
    logp = scratch_dir(work) / "write-agent.log"
    logp.parent.mkdir(parents=True, exist_ok=True)
    logp.write_text(f"{datetime.now().isoformat(timespec='seconds')} write {work}\n", encoding="utf-8")

    api_key = os.environ.get("CURSOR_API_KEY") or os.environ.get("CURSOR_AGENT_API_KEY")
    if not api_key:
        print("[WRITE] 没有 CURSOR_API_KEY", file=sys.stderr)
        return 2

    model = model_selection(args.model, args.param)
    tag = work.replace("/", "-")

    async with await AsyncClient.launch_bridge(workspace=str(ROOT)) as client:
        if args.fix_precheck:
            raw = Path(args.fix_precheck).read_text(encoding="utf-8", errors="replace")
            return await _one(client, prompt_fix(work, raw), f"write-fix-{tag}", model, api_key, logp)
        if args.fix_logic or args.fix_coverage:
            path = args.fix_logic or args.fix_coverage
            raw = Path(path).read_text(encoding="utf-8", errors="replace")
            return await _one(client, prompt_logic(work, raw), f"write-logic-{tag}", model, api_key, logp)
        if args.note or args.note_file:
            note = args.note
            if args.note_file:
                note = Path(args.note_file).read_text(encoding="utf-8", errors="replace")
            return await _one(
                client,
                prompt_note(work, note, args.dir04 or Path.home() / "Downloads"),
                f"write-note-{tag}",
                model,
                api_key,
                logp,
            )

        if args.pass_name in ("all", "plan"):
            code = await _one(client, prompt_plan(work), f"write-plan-{tag}", model, api_key, logp)
            if code != 0:
                return code

        if args.pass_name in ("all", "seg"):
            segs = segment_dirs(work)
            if args.seg:
                segs = [s for s in segs if args.seg in s.name]
            if not segs:
                print("[WRITE] 没有段目录可写（Pass A 要先落各段 00-overview.md）", file=sys.stderr)
                return 1
            for seg in segs:
                listed, attached = covering_strips(work, seg)
                code = await _one(
                    client,
                    prompt_seg(work, seg, listed),
                    f"write-seg-{tag}-{seg.name}",
                    model,
                    api_key,
                    logp,
                    attached,
                )
                if code != 0:
                    return code
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True)
    p.add_argument(
        "--pass", dest="pass_name", choices=("all", "plan", "seg"), default="all",
        help="all=总表再逐段；plan=只拆段；seg=只写 --seg 指定段",
    )
    p.add_argument("--seg", default="", help="Pass B 只写这一段目录名子串")
    p.add_argument("--fix-precheck", type=Path, help="precheck 日志，进入只修 FAIL 模式")
    p.add_argument("--fix-logic", type=Path, help="logic-review.md，按疑点改执行错误、记故事漏洞")
    p.add_argument("--fix-coverage", type=Path, help="覆盖复核报告，同 --fix-logic")
    p.add_argument("--note", default="", help="人看 0.4 成片后的改稿建议")
    p.add_argument("--note-file", type=Path, help="建议文本文件（GUI 走这个，避免命令行过长）")
    p.add_argument("--dir04", type=Path, help="0.4 分片目录（配合 --note）")
    p.add_argument("--model", default="composer-2.5")
    p.add_argument("--param", nargs="*", default=[])
    args = p.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
