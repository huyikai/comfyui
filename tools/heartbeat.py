#!/usr/bin/env python3
"""脱离对话时的定时状态邮件。对话关了，这是唯一能知道程序还活着的途径。

主进程调用 Heartbeat.start / stage / stop。守护进程按间隔发「仍在 …」。
阶段切换当时也会发一封，不必等下一轮间隔。

    python tools/heartbeat.py --once --work 人间隙/03-执念
    python tools/heartbeat.py --daemon
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from proc import pid_alive  # noqa: E402
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    from studio.jobs import hidden_kwargs, install_hidden_popen
    install_hidden_popen()
except Exception:
    hidden_kwargs = lambda: {}  # noqa: E731
LOG_DIR = ROOT / "logs"
STATE_PATH = LOG_DIR / "heartbeat.json"
LOCK_PATH = LOG_DIR / "heartbeat.lock"
RUN_LOCK = LOG_DIR / "run.lock"
WATCH_PATH = LOG_DIR / "watch.json"
BATCH_PATH = LOG_DIR / "batch-status.json"
RUN_LOG = LOG_DIR / "video_script_run.log"
CONT_LOG = LOG_DIR / "continue_to_09.log"
PIPE_STATE = LOG_DIR / "pipeline-state.json"
DEFAULT_EVERY = 15
MAX_RESUME = 3

CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return {}


def write_json(path: Path, data: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def tail(path: Path, n: int = 6) -> list[str]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines[-n:] if ln.strip()]


def collect_status(work: str = "") -> str:
    bits = [f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"]
    state = read_json(STATE_PATH)
    if state:
        bits.append(f"阶段：{state.get('stage') or '—'}")
        if state.get("started_at"):
            bits.append(f"心跳开始：{state['started_at']}")
    if work:
        bits.append(f"作品：{work}")
        batch = read_json(BATCH_PATH).get(work) or {}
        if batch:
            bits.append(f"batch：{batch.get('阶段') or '—'} · {batch.get('原因') or ''}")
    ps = read_json(PIPE_STATE)
    if ps:
        bits.append(
            f"总控：{ps.get('work') or '—'} · {ps.get('stage') or '—'} · "
            f"pid={ps.get('owner_pid')} · 续跑{int(ps.get('resume_count') or 0)}次"
            + ("（终态）" if ps.get("terminal") else "")
        )
    lock = read_json(RUN_LOCK)
    if lock:
        bits.append(
            f"GPU：clip={lock.get('clip') or '—'}  "
            f"pid={lock.get('pid')}  hb={lock.get('heartbeat') or lock.get('at') or '—'}"
        )
    watch = read_json(WATCH_PATH)
    if watch:
        bits.append(
            f"看门狗：{watch.get('status') or '—'}  "
            f"pid={watch.get('supervisor_pid') or watch.get('child_pid') or '—'}"
        )
    run_tail = tail(RUN_LOG, 4)
    if run_tail:
        bits += ["", "video_script_run.log："] + [f"  {ln}" for ln in run_tail]
    studio_tail = tail(LOG_DIR / "studio.log", 4)
    if studio_tail:
        bits += ["", "studio.log："] + [f"  {ln}" for ln in studio_tail]
    cont_tail = tail(CONT_LOG, 4)
    if cont_tail:
        bits += ["", "continue_to_09.log："] + [f"  {ln}" for ln in cont_tail]
    return "\n".join(bits)


def label_of(work: str) -> str:
    return (work or "").replace("\\", "/").strip("/").split("/")[-1] or "任务"


def mail(title: str, body: str, work: str = "") -> None:
    try:
        from notify import Notifier

        n = Notifier(label=label_of(work) or "心跳", enabled=True)
        n.post(title, body)
        n.close()
    except Exception as e:  # noqa: BLE001
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "heartbeat.log").open("a", encoding="utf-8") as f:
            f.write(f"{now_iso()} mail failed: {e}\n")


def ensure_daemon(every_min: int) -> None:
    data = read_json(LOCK_PATH)
    if pid_alive(data.get("pid")):
        return
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    cmd = [str(python), "-u", str(Path(__file__)), "--daemon", "--every", str(every_min)]
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW
    logp = LOG_DIR / "heartbeat.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with logp.open("a", encoding="utf-8") as out:
        out.write(f"\n{now_iso()} spawn daemon every={every_min}m\n")
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags if sys.platform == "win32" else 0,
            close_fds=True,
            start_new_session=(sys.platform != "win32"),
            **({k: v for k, v in hidden_kwargs().items() if k == "startupinfo"}),
        )
    write_json(LOCK_PATH, {"pid": proc.pid, "at": now_iso()})


def try_resume(state: dict) -> bool:
    """总控进程凭空消失时，按 kind 把对应入口拉起来。

    to04 / revise / to09 / rewrite 各写各的 argv。待确认是 0.4 链终态，不要续到 0.9。
    确认中不要把 rewrite 当成 to04 去合 0.4。
    """
    ps = read_json(PIPE_STATE)
    work = ps.get("work") or ""
    if not work or not ps.get("argv") or ps.get("terminal"):
        return False
    if state.get("work") and state["work"] != work:
        return False
    kind = str(ps.get("kind") or "to04")
    stage = str(ps.get("stage") or "?")
    idle = {"待确认", "已确认", "手停", "邮件"}
    if kind == "to04" and stage in idle | {"确认中"}:
        return False
    if kind == "revise" and stage in {"待确认", "已确认", "手停", "邮件"}:
        return False
    if kind == "rewrite" and stage in {"手停", "邮件"}:
        return False
    count = int(ps.get("resume_count") or 0)
    if count >= MAX_RESUME:
        mail(
            f"{label_of(work)} 续跑放弃",
            f"已经自动续跑 {count} 次，仍然死在「{stage}」。不再续，等人看。\n\n" + collect_status(work),
            work,
        )
        return False

    ps["resume_count"] = count + 1
    ps["resumed_at"] = now_iso()
    write_json(PIPE_STATE, ps)

    scripts = {
        "to04": ROOT / "studio" / "pipeline.py",
        "revise": ROOT / "studio" / "revise.py",
        "to09": ROOT / "studio" / "render09.py",
        "rewrite": ROOT / "studio" / "rewrite.py",
    }
    script = scripts.get(kind, ROOT / "studio" / "pipeline.py")
    extra = [str(a) for a in ps["argv"] if str(a) != "--detach"]
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    cmd = [str(python), "-u", str(script), "--detach", "--resume", *extra]
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / "heartbeat.log").open("a", encoding="utf-8") as out:
        out.write(f"{now_iso()} resume#{count + 1} stage={stage} :: {' '.join(cmd)}\n")
        try:
            subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags if sys.platform == "win32" else 0,
                close_fds=True,
                start_new_session=(sys.platform != "win32"),
                **({k: v for k, v in hidden_kwargs().items() if k == "startupinfo"}),
            )
        except OSError as e:
            out.write(f"{now_iso()} resume spawn failed: {e}\n")
            return False

    old = state.get("owner_pid")
    for _ in range(60):
        time.sleep(2)
        cur = read_json(STATE_PATH)
        pid = cur.get("owner_pid")
        if pid and pid != old and pid_alive(pid):
            mail(
                f"{label_of(work)} 已自动续跑（第 {count + 1} 次）",
                f"总控进程没了，上次死在「{stage}」。已原样拉起，做完的步骤会跳过。\n\n"
                + collect_status(work),
                work,
            )
            return True
    with (LOG_DIR / "heartbeat.log").open("a", encoding="utf-8") as out:
        out.write(f"{now_iso()} resume#{count + 1} 起来了但没接上心跳\n")
    return False


class Heartbeat:
    def __init__(self, work: str, every_min: int = DEFAULT_EVERY, nested: bool = False) -> None:
        self.work = work
        self.every_min = max(0, int(every_min))
        self.nested = nested
        self.label = label_of(work)

    def _write(self, stage: str, stop: bool = False) -> None:
        prev = read_json(STATE_PATH)
        if self.nested:
            owner = prev.get("owner_pid") or os.getpid()
            every = int(prev.get("every_min") or self.every_min)
            started = prev.get("started_at") or now_iso()
            last_mail = prev.get("last_mail_at") or 0
            work = prev.get("work") or self.work
        else:
            owner = os.getpid()
            every = self.every_min
            started = prev.get("started_at") or now_iso()
            last_mail = prev.get("last_mail_at") or 0
            work = self.work
        write_json(
            STATE_PATH,
            {
                "work": work,
                "stage": stage,
                "owner_pid": owner,
                "every_min": every,
                "started_at": started,
                "last_mail_at": last_mail,
                "stop": stop,
                "updated_at": now_iso(),
            },
        )

    def _enabled(self) -> bool:
        if self.nested:
            return int(read_json(STATE_PATH).get("every_min") or self.every_min) > 0
        return self.every_min > 0

    def start(self, stage: str) -> None:
        if not self._enabled() and not self.nested:
            return
        if not self.nested:
            ensure_daemon(self.every_min)
        self._write(stage, stop=False)
        mail(f"{self.label} 心跳 · {stage}", collect_status(self.work), self.work)
        state = read_json(STATE_PATH)
        state["last_mail_at"] = time.time()
        write_json(STATE_PATH, state)

    def stage(self, stage: str) -> None:
        if not self._enabled() and not self.nested:
            return
        self._write(stage, stop=False)
        mail(f"{self.label} 心跳 · {stage}", collect_status(self.work), self.work)
        state = read_json(STATE_PATH)
        state["last_mail_at"] = time.time()
        write_json(STATE_PATH, state)

    def stop(self) -> None:
        if self.every_min <= 0:
            return
        self._write(read_json(STATE_PATH).get("stage") or "结束", stop=True)


def daemon_loop(every_min: int) -> int:
    write_json(LOCK_PATH, {"pid": os.getpid(), "at": now_iso()})
    print(f"[HB] daemon pid={os.getpid()} every={every_min}m", flush=True)
    while True:
        state = read_json(STATE_PATH)
        if not state:
            time.sleep(10)
            continue
        if state.get("stop"):
            print("[HB] stop", flush=True)
            LOCK_PATH.unlink(missing_ok=True)
            return 0
        owner = state.get("owner_pid")
        if owner and not pid_alive(owner):
            work = state.get("work") or ""
            if try_resume(state):
                continue
            mail(
                f"{label_of(work)} 心跳中断",
                "主进程没了，也没能自动续跑。对话不在，收尾链已经断。\n\n" + collect_status(work),
                work,
            )
            STATE_PATH.write_text(
                json.dumps({**state, "stop": True, "stage": "主进程退出"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            LOCK_PATH.unlink(missing_ok=True)
            return 1
        interval = max(1, int(state.get("every_min") or every_min)) * 60
        last = float(state.get("last_mail_at") or 0)
        if time.time() - last >= interval:
            work = state.get("work") or ""
            stage = state.get("stage") or "运行中"
            mail(f"{label_of(work)} 心跳 · 仍在{stage}", collect_status(work), work)
            state["last_mail_at"] = time.time()
            write_json(STATE_PATH, state)
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--daemon", action="store_true")
    p.add_argument("--once", action="store_true", help="打印当前快照，不发邮件")
    p.add_argument("--ping", action="store_true", help="立刻发一封状态邮件（测通道）")
    p.add_argument("--work", default="")
    p.add_argument("--every", type=int, default=DEFAULT_EVERY, help="间隔分钟，0=关掉")
    args = p.parse_args(argv)
    if args.once:
        work = args.work or read_json(STATE_PATH).get("work") or ""
        print(collect_status(work))
        return 0
    if args.ping:
        work = args.work or read_json(STATE_PATH).get("work") or ""
        mail(f"{label_of(work)} 心跳测试", collect_status(work), work)
        print("ping queued", flush=True)
        return 0
    if args.daemon:
        return daemon_loop(args.every)
    p.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
