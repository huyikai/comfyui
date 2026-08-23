"""把 GPU 渲染从对话里摘出去，死了自己续。

对话里直接跑 `run_video_scripts.py` 再 Await：用户一打字，Cursor 会把那个
进程杀掉，日志停在 `[WAIT]`，整条链就断了。这个看门狗：

1. `--detach` 起一份独立进程（新进程组，不跟对话走）
2. 子进程挂了 / 日志 3 分钟没心跳 → 按同一条命令续跑（断点复用已渲的）
3. 状态写 `logs/watch.json`，`--status` / `--wait` 只读这份，杀得掉轮询杀不掉 GPU

    .\\.venv\\Scripts\\python.exe tools\\watch_render.py --detach -- `
      --filter "人间隙/03-执念" --megapixels 0.4 --no-concat ...

    .\\.venv\\Scripts\\python.exe tools\\watch_render.py --wait
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
RENDER = ROOT / "run_video_scripts.py"
LOG_DIR = ROOT / "logs"
WATCH_PATH = LOG_DIR / "watch.json"
WATCH_LOG = LOG_DIR / "watch_render.log"
WATCH_LOCK = LOG_DIR / "watch.lock"
RUN_LOG = LOG_DIR / "video_script_run.log"
LOCK_PATH = LOG_DIR / "run.lock"
STALL_SEC_DEFAULT = 180
MAX_RESTARTS_DEFAULT = 8
POLL_SEC = 15

sys.path.insert(0, str(ROOT / "tools"))
from heartbeat import Heartbeat  # noqa: E402
from studio.jobs import hidden_kwargs, install_hidden_popen  # noqa: E402

CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with WATCH_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    sys.path.insert(0, str(ROOT / "tools"))
    from proc import pid_alive as _alive

    return _alive(pid)


def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def write_watch(data: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    current = read_json(WATCH_PATH)
    current.update(data)
    current["heartbeat"] = now()
    current["supervisor_pid"] = os.getpid()
    WATCH_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")


def snapshot() -> dict:
    """给 --status / --wait 用：有看门狗看看门狗，否则退回 run.lock。"""
    watch = read_json(WATCH_PATH)
    if watch and pid_alive(watch.get("supervisor_pid")):
        return watch
    lock = read_json(LOCK_PATH)
    if lock and pid_alive(lock.get("pid")):
        return {
            "status": "running",
            "source": "run.lock",
            "child_pid": lock.get("pid"),
            "heartbeat": lock.get("heartbeat") or lock.get("at"),
            "argv": lock.get("argv") or [],
            "prompt_id": lock.get("prompt_id"),
            "clip": lock.get("clip"),
        }
    if watch.get("status") in ("done", "failed"):
        return watch
    return {"status": "idle"}


def mail(title: str, body: str) -> None:
    try:
        sys.path.insert(0, str(ROOT))
        from notify import Notifier

        n = Notifier(label="看门狗", enabled=True)
        n.post(title, body)
        n.close()
    except Exception as e:
        log(f"[WATCH] mail failed: {e}")


def last_run_log_touch() -> float:
    stamps = []
    for path in (RUN_LOG, LOCK_PATH):
        if path.is_file():
            stamps.append(path.stat().st_mtime)
    lock = read_json(LOCK_PATH)
    hb = lock.get("heartbeat")
    if hb:
        try:
            stamps.append(datetime.fromisoformat(hb).timestamp())
        except ValueError:
            pass
    return max(stamps) if stamps else 0.0


def kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_kwargs(),
        )
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def spawn_render(argv: list[str]) -> subprocess.Popen:
    cmd = [str(PYTHON), "-u", str(RENDER), *argv]
    log(f"[WATCH] spawn {' '.join(argv)}")
    return subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        **hidden_kwargs(),
    )


def wait_child(child: subprocess.Popen, stall_sec: int) -> tuple[int | None, str]:
    last_touch = last_run_log_touch()
    stalled_since = time.time()
    while True:
        code = child.poll()
        write_watch(
            {
                "status": "running",
                "child_pid": child.pid,
                "source": "watch",
            }
        )
        if code is not None:
            return code, "exit"
        touch = last_run_log_touch()
        if touch > last_touch:
            last_touch = touch
            stalled_since = time.time()
        elif time.time() - stalled_since >= stall_sec:
            log(f"[WATCH] stall {stall_sec}s，杀掉 pid={child.pid} 再续")
            kill_tree(child.pid)
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                pass
            return None, "stall"
        time.sleep(POLL_SEC)


def acquire_watch_lock() -> bool:
    """venv 的 python.exe 在 Windows 上会再拉起一份解释器，两份都跑脚本。只留一份。"""
    data = read_json(WATCH_LOCK)
    old = data.get("pid")
    if pid_alive(old) and old != os.getpid():
        log(f"[WATCH] 另一份看门狗已在 pid={old}，本进程退出")
        return False
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    WATCH_LOCK.write_text(
        json.dumps({"pid": os.getpid(), "at": now()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return True


def release_watch_lock() -> None:
    data = read_json(WATCH_LOCK)
    if data.get("pid") == os.getpid():
        WATCH_LOCK.unlink(missing_ok=True)


def attach_if_running() -> bool:
    """已有一份 run_video_scripts 在跑（多半是对话里拉的）：先跟着，死了再由本进程续。"""
    lock = read_json(LOCK_PATH)
    pid = lock.get("pid")
    if not pid_alive(pid) or pid == os.getpid():
        return False
    log(f"[WATCH] attach existing pid={pid}")
    while pid_alive(pid):
        lock = read_json(LOCK_PATH)
        write_watch(
            {
                "status": "running",
                "child_pid": pid,
                "attached": True,
                "clip": lock.get("clip"),
                "prompt_id": lock.get("prompt_id"),
            }
        )
        time.sleep(POLL_SEC)
        if lock.get("pid"):
            pid = lock["pid"]
    log(f"[WATCH] attached pid gone，按同一条命令续")
    return True


def work_from_argv(argv: list[str]) -> str:
    for flag in ("--filter", "--works", "--notify-label"):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv):
                return argv[i + 1]
    return "渲染"


def supervise(
    argv: list[str],
    stall_sec: int,
    max_restarts: int,
    on_done: str = "",
    heartbeat_min: int = 15,
    heartbeat_nested: bool = False,
) -> int:
    install_hidden_popen()
    if not acquire_watch_lock():
        return 0
    hb = Heartbeat(work_from_argv(argv), every_min=heartbeat_min, nested=heartbeat_nested)
    if heartbeat_nested:
        hb.stage("渲染")
    else:
        hb.start("渲染")
    try:
        return _supervise(argv, stall_sec, max_restarts, on_done)
    finally:
        if not heartbeat_nested and not on_done:
            hb.stop()
        release_watch_lock()


def _supervise(argv: list[str], stall_sec: int, max_restarts: int, on_done: str = "") -> int:
    write_watch(
        {
            "status": "running",
            "argv": argv,
            "started_at": now(),
            "restarts": 0,
            "source": "watch",
            "reason": "",
            "exit_code": None,
        }
    )
    attach_if_running()
    restarts = 0
    while True:
        child = spawn_render(argv)
        write_watch({"child_pid": child.pid, "restarts": restarts, "status": "running"})
        code, reason = wait_child(child, stall_sec)
        if code == 0:
            write_watch({"status": "done", "exit_code": 0, "reason": "ok", "child_pid": None})
            log("[WATCH] 子进程正常结束")
            if on_done:
                log(f"[WATCH] on-done {on_done}")
                subprocess.run(on_done, shell=True, cwd=str(ROOT), **hidden_kwargs())
            return 0
        restarts += 1
        detail = f"exit={code} reason={reason} restarts={restarts}/{max_restarts}"
        log(f"[WATCH] 子进程停了 {detail}")
        if restarts > max_restarts:
            write_watch({"status": "failed", "exit_code": code, "reason": detail})
            mail(
                "看门狗放弃续跑",
                "\n".join(
                    [
                        "渲染进程反复退出，不再自动重开。",
                        detail,
                        f"argv: {' '.join(argv)}",
                        f"时间：{now()}",
                    ]
                ),
            )
            return 1
        write_watch({"status": "restarting", "reason": detail, "restarts": restarts})
        mail(
            f"看门狗续跑第 {restarts} 次",
            "\n".join(
                [
                    "渲染进程没了（对话打断 / 卡住 / 崩溃）。按同一条命令续跑，已渲的会跳过。",
                    detail,
                    f"argv: {' '.join(argv)}",
                    f"时间：{now()}",
                ]
            ),
        )
        time.sleep(8)


def detach(argv: list[str], extra: list[str]) -> int:
    existing = snapshot()
    if existing.get("source") == "watch" and pid_alive(existing.get("supervisor_pid")):
        print(
            f"[WATCH] 看门狗已在跑 pid={existing.get('supervisor_pid')}，不重复拉起",
            flush=True,
        )
        return 0
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [str(PYTHON), "-u", str(Path(__file__)), *extra, "--", *argv]
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW
    with WATCH_LOG.open("a", encoding="utf-8") as out:
        out.write(f"\n{now()} [WATCH] detach {' '.join(argv)}\n")
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags if sys.platform == "win32" else 0,
            close_fds=True,
            start_new_session=(sys.platform != "win32"),
            startupinfo=hidden_kwargs().get("startupinfo"),
        )
    # 先落一份，--wait 立刻能看见；supervisor 起来会覆盖 pid
    WATCH_PATH.write_text(
        json.dumps(
            {
                "status": "running",
                "source": "watch",
                "supervisor_pid": proc.pid,
                "argv": argv,
                "started_at": now(),
                "heartbeat": now(),
                "restarts": 0,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[WATCH] detached supervisor pid={proc.pid}  log={WATCH_LOG}", flush=True)
    return 0


def wait_until_idle(timeout: int | None) -> int:
    deadline = time.time() + timeout if timeout else None
    while True:
        snap = snapshot()
        status = snap.get("status") or "idle"
        print(json.dumps(snap, ensure_ascii=False), flush=True)
        if status in ("done", "idle"):
            return 0
        if status == "failed":
            return 1
        if deadline is not None and time.time() >= deadline:
            return 2
        time.sleep(POLL_SEC)


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    p = argparse.ArgumentParser(description="独立看门狗：GPU 渲染脱离对话，死了续跑")
    p.add_argument("--detach", action="store_true", help="拉起后立刻返回，渲染不跟对话走")
    p.add_argument("--status", action="store_true", help="打印 logs/watch.json（或 run.lock）")
    p.add_argument("--wait", action="store_true", help="等到渲染结束；打断这条不影响 GPU")
    p.add_argument("--timeout", type=int, default=0, help="--wait 最多等几秒，0=一直等")
    p.add_argument("--on-done", default="", help="渲染成功后跑的命令。须阻塞到收尾结束，不要在里面再 --detach continue_to_09")
    p.add_argument("--heartbeat-min", type=int, default=15, help="状态邮件间隔分钟，0=关")
    p.add_argument("--heartbeat-nested", action="store_true", help="由 run_pipeline 拉起时不抢心跳、不 stop")
    p.add_argument("--stall-sec", type=int, default=STALL_SEC_DEFAULT)
    p.add_argument("--max-restarts", type=int, default=MAX_RESTARTS_DEFAULT)
    args, rest = p.parse_known_args(argv)
    if rest[:1] == ["--"]:
        rest = rest[1:]
    return args, rest


def main(argv: list[str] | None = None) -> int:
    install_hidden_popen()
    args, rest = parse_args(argv)
    if args.status:
        print(json.dumps(snapshot(), ensure_ascii=False, indent=2))
        return 0
    if args.wait:
        return wait_until_idle(args.timeout or None)
    if not rest:
        print("缺少 run_video_scripts 参数。例：watch_render.py --detach -- --filter 人间隙/03-执念 --megapixels 0.4 --no-concat ...", file=sys.stderr)
        return 2
    if args.detach:
        extra = ["--stall-sec", str(args.stall_sec), "--max-restarts", str(args.max_restarts),
                 "--heartbeat-min", str(args.heartbeat_min)]
        if args.heartbeat_nested:
            extra.append("--heartbeat-nested")
        if args.on_done:
            extra += ["--on-done", args.on_done]
        return detach(rest, extra)
    return supervise(
        rest, args.stall_sec, args.max_restarts, args.on_done,
        args.heartbeat_min, args.heartbeat_nested,
    )


if __name__ == "__main__":
    raise SystemExit(main())
