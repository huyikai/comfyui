# 仓内划界

工作室（本目录）经营人间隙这条链：占号、读片写稿、停在 0.4 待确认、GUI 审改、批量 0.9。

H3 运行时留在仓库根：`workflows/`、`run_video_scripts.py`、Comfy 启停。工作室**只通过 CLI** 调它们，不要 import Comfy 节点，不要改工作流图。

```text
内容     D:\develop\video-script
运行时   本仓根（Comfy + H3 渲染 CLI）
工作室   studio/（本目录）
```

`logs/` 暂时共用（全机一把 GPU 锁）。路径常量在 `studio/paths.py`。

入口：

- `python studio/app.py` 控制台
- `python studio/pipeline.py --detach --urls …` 自动批到 0.4 待确认
- `python studio/revise.py --detach --work … --note-file … --scripts-only` 按建议改脚本（不重渲）
- `python studio/revise.py --detach --work … --render --filter …` 确认后重渲勾选的 0.4
- `python studio/rewrite.py --detach --works …` GUI 勾选后重读片+重写稿，停确认中，不渲 0.4
- `python studio/render09.py --detach --works …` 已确认才渲 0.9

兼容入口：`tools/run_pipeline.py`、`tools/status_gui.py` 转到上面，不要再走 `continue_to_09` 的默认整链。
