---
name: h3-replica-run
description: 人间隙复刻出片。开工作室窗口即可：链接、审 0.4、改稿、批量 0.9 都在 GUI 里。用户说「做成片」「复刻这条」「开工作室」或丢抖音链接时用。
disable-model-invocation: true
---

# 人间隙：只开 GUI

日常出片**不要**在对话里逐步读片、写稿、渲、自检。窗口就是控制台。

```powershell
.\.venv\Scripts\python.exe studio\app.py --detach
```

- 贴链接、点「开始 0.4」：自动批到待确认
- 看 0.4、写建议、「按建议改 0.4」、标已确认
- 「重写所选脚本」：重读片 + 重写稿，停确认中，再自己点重渲 0.4
- 「0.9 所选 / 全部已确认」才出 0.9

对话里如果直接丢了链接，开窗口之后可以顺手把同一批交给总控（和窗口里点开始是同一件事），然后断：

```powershell
.\.venv\Scripts\python.exe studio\app.py --detach
.\.venv\Scripts\python.exe studio\pipeline.py --detach --urls "<链接...>"
```

不要 Await GPU，不要再跑 `continue_to_09`，不要按旧的 11 步清单在聊天里走一遍。

铁律见 `never-stop.mdc`。机器挂了对照 [troubleshooting.md](troubleshooting.md)。
