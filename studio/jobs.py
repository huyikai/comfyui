"""脱离对话拉起工作室任务。CREATE_NO_WINDOW 只藏控制台，不影响 Tk 窗口。"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from studio.paths import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    DETACHED_PROCESS,
    PYTHON,
    ROOT,
    STUDIO_LOG,
)


def log(msg: str, path: Path = STUDIO_LOG) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


_NEW_CONSOLE = 0x00000010
_popen_hidden = False


def gui_python() -> Path:
    """Tk 窗口用 pythonw，避免再挂一个控制台。任务进程仍用 python.exe 方便打日志。"""
    w = PYTHON.with_name("pythonw.exe")
    return w if w.is_file() else PYTHON


def hidden_kwargs() -> dict:
    """Windows 下子进程不要弹出控制台。CREATE_NO_WINDOW 不会传给孙子，每个 Popen 都要带。"""
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {
        "startupinfo": si,
        "creationflags": CREATE_NO_WINDOW,
    }


def _rewrite_bridge_cmd(args):
    if not args or isinstance(args, (str, bytes)):
        return args
    seq = list(args)
    first = str(seq[0]).replace("/", "\\")
    if not first.lower().endswith("cursor-sdk-bridge.cmd"):
        return args
    cmd_path = Path(seq[0])
    node = cmd_path.parent / "node.exe"
    js = cmd_path.parent.parent / "dist" / "bin" / "cursor-sdk-bridge.js"
    if node.is_file() and js.is_file():
        return [str(node), str(js), *seq[1:]]
    return args


def install_hidden_popen() -> None:
    """本进程之后所有 Popen/run 都带 CREATE_NO_WINDOW，并改 SDK bridge 直接起 node。"""
    global _popen_hidden
    if _popen_hidden or sys.platform != "win32":
        return
    _popen_hidden = True
    orig = subprocess.Popen.__init__

    def hidden_init(self, args, *rest, **kwargs):
        args = _rewrite_bridge_cmd(args)
        kwargs["creationflags"] = (int(kwargs.get("creationflags") or 0) | CREATE_NO_WINDOW) & ~_NEW_CONSOLE
        si = kwargs.get("startupinfo") or subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kwargs["startupinfo"] = si
        orig(self, args, *rest, **kwargs)

    subprocess.Popen.__init__ = hidden_init  # type: ignore[method-assign]


def detach(script: Path, argv: list[str], log_path: Path | None = None, *, window: bool = False) -> int:
    extra = [a for a in argv if a != "--detach"]
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    if not window:
        flags |= CREATE_NO_WINDOW
    logp = log_path or STUDIO_LOG
    logp.parent.mkdir(parents=True, exist_ok=True)
    kw = hidden_kwargs() if not window else {}
    exe = gui_python() if window else PYTHON
    with logp.open("a", encoding="utf-8") as out:
        out.write(f"\n{datetime.now().isoformat(timespec='seconds')} detach {script.name} {extra}\n")
        proc = subprocess.Popen(
            [str(exe), "-u", str(script), *extra],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags if sys.platform == "win32" else 0,
            close_fds=True,
            start_new_session=(sys.platform != "win32"),
            startupinfo=kw.get("startupinfo"),
        )
    print(f"[STUDIO] detached pid={proc.pid} {script.name}", flush=True)
    return 0


if sys.platform == "win32":
    install_hidden_popen()
