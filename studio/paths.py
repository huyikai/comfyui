"""路径与进程标志。GPU 锁、日志仍走仓库 `logs/`（全机一把卡）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from scratch import slug  # noqa: E402

PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
RENDER = ROOT / "run_video_scripts.py"
SCRIPT_ROOT = Path(r"D:\develop\video-script")
LOG_DIR = ROOT / "logs"
COOKIES = LOG_DIR / "cookies.txt"
BATCH = LOG_DIR / "batch-status.json"
PIPE_STATE = LOG_DIR / "pipeline-state.json"
DEFAULTS_PATH = LOG_DIR / "gui-defaults.json"
RUN_LOCK = LOG_DIR / "run.lock"
WATCH_PATH = LOG_DIR / "watch.json"
STUDIO_LOG = LOG_DIR / "studio.log"
GUI_LOCK = LOG_DIR / "status_gui.lock"
GUI_LOG = LOG_DIR / "status_gui.log"

CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000

# 自动 0.4 链在这些阶段算终态，哨兵不再往 0.9 推。
REVIEW_STAGES = ("待确认", "确认中", "已确认")
DONE_09 = "邮件"
SKIP_STAGES = ("跳过", "失败")
# 已经过了 0.4 门、或已经出过 0.9：同链接不要再占号重渲 0.4。
PAST_04 = frozenset((*REVIEW_STAGES, "渲0.9", DONE_09))
# 领下一条 0.4 的条件。
CLAIM_DONE = frozenset((*REVIEW_STAGES, DONE_09, *SKIP_STAGES, "环境检查"))
LEGACY_09_HINTS = ("0.9", "自检", "封面", "等 GPU", "合剪级", "重渲")

KIND_TO04 = "to04"
KIND_REVISE = "revise"
KIND_TO09 = "to09"
KIND_REWRITE = "rewrite"


def work_dir(work: str) -> Path:
    return SCRIPT_ROOT / work.replace("\\", "/")


def paths_of(work: str) -> dict[str, Path]:
    home = Path.home()
    tag = slug(work)
    dest = work_dir(work)
    return {
        "dir04": home / "Downloads" / f"{tag}-0.4",
        "concat04": home / "Downloads" / f"{tag}-成片-0.4.mp4",
        "dir09": home / "Downloads" / tag,
        "concat09": home / "Downloads" / f"{tag}-成片.mp4",
        "source": dest / "原片.mp4",
        "scripts": dest,
    }
