#!/usr/bin/env python3
"""GPU 一停就把后面跑完：SDK 自检、合 0.4、渲合 0.9、拼封面、发遗留。

对话断了也要走。定时心跳邮件告诉你还在哪一步。

    python tools/continue_to_09.py --detach --work 人间隙/03-执念
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
try:
    from studio.jobs import hidden_kwargs, install_hidden_popen

    install_hidden_popen()
except Exception:
    hidden_kwargs = lambda: {}  # noqa: E731
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
RENDER = ROOT / "run_video_scripts.py"
LOCK_PATH = ROOT / "logs" / "run.lock"
RUN_LOG = ROOT / "logs" / "video_script_run.log"
BATCH = ROOT / "logs" / "batch-status.json"
LOG = ROOT / "logs" / "continue_to_09.log"
IDLE_SEC = 20

from scratch import scratch_dir, slug  # noqa: E402
from heartbeat import Heartbeat  # noqa: E402


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def gpu_busy() -> bool:
    if not LOCK_PATH.is_file():
        return False
    try:
        data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return pid_alive(data.get("pid"))


def wait_gpu_idle() -> None:
    log(f"[CONT] 等 GPU 空闲 {IDLE_SEC}s（当前 busy={gpu_busy()}）")
    idle = 0.0
    while True:
        if gpu_busy():
            idle = 0.0
        else:
            idle += 2
            if idle >= IDLE_SEC:
                log("[CONT] GPU 已空闲")
                return
        time.sleep(2)


def run(cmd: list[str], timeout: int | None = None) -> int:
    log("[CONT] " + " ".join(cmd) + (f"  timeout={timeout}s" if timeout else ""))
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"[CONT] 超时 {timeout}s，杀掉继续")
        return 124
    log(f"[CONT] exit={r.returncode}")
    return r.returncode


def label_of(work: str) -> str:
    return work.replace("\\", "/").strip("/").split("/")[-1]


def leftover_path(work: str) -> Path:
    return scratch_dir(work) / "leftover.txt"


def rerun_path(work: str) -> Path:
    return scratch_dir(work) / "rerun.txt"


def read_rerun(work: str) -> list[str] | None:
    """None = 文件根本没写出来（本轮自检无效）；[] = 主检说都过了。

    这两件事以前都返回空列表，于是 agent 崩掉会被当成「无需重渲」，
    坏片直接进 0.9。必须分开。
    """
    path = rerun_path(work)
    if not path.is_file():
        return None
    out = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln)
    return out


def append_leftover(work: str, text: str) -> None:
    path = leftover_path(work)
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = path.read_text(encoding="utf-8") if path.is_file() else ""
    path.write_text((prev + "\n" if prev.strip() else "") + text.rstrip() + "\n", encoding="utf-8")


def strip_count(work: str) -> int:
    return len(list((scratch_dir(work, "qc") / "clips").glob("*.jpg")))


def last_qc_warns() -> list[str]:
    """取最近一次合剪之后的 QC-WARN。WARN 写在 [CONCAT] wrote 后面，不能在看见 CONCAT 时把前面的 chunk 当成本轮。"""
    if not RUN_LOG.is_file():
        return []
    lines = RUN_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    last: list[str] = []
    chunk: list[str] = []
    after = False
    for line in lines:
        if "[CONCAT] wrote" in line:
            chunk = []
            after = True
            continue
        if not after:
            continue
        if "[QC-WARN]" in line:
            chunk.append(line.split("[QC-WARN]", 1)[-1].strip())
        if "[CLEAN]" in line or "[START]" in line or "[PIPE]" in line:
            last = chunk
            after = False
            chunk = []
    if after:
        last = chunk
    return last


def send_leftover(work: str, extra: list[str]) -> None:
    from notify import send_leftover as post

    path = leftover_path(work)
    parts: list[str] = []
    if path.is_file():
        body = path.read_text(encoding="utf-8").strip()
        if body:
            parts.append(body)
    if extra:
        parts.append("合剪 QC-WARN：\n" + "\n".join(f"- {w}" for w in extra))
    if not parts:
        log("[CONT] 无遗留，不发遗留邮件")
        return
    marker = scratch_dir(work) / "leftover.sent"
    text = "\n\n".join(parts)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == digest:
        log("[CONT] 遗留邮件已发过相同正文，跳过")
        return
    post(label_of(work), text)
    marker.write_text(digest, encoding="utf-8")
    log("[CONT] 遗留邮件已发")


def mark_batch(work: str, reason: str) -> None:
    if not BATCH.is_file():
        return
    try:
        data = json.loads(BATCH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    row = data.get(work) or {}
    row["阶段"] = "邮件"
    row["原因"] = reason
    data[work] = row
    BATCH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"[CONT] batch-status {work} -> 邮件")


def default_paths(work: str) -> dict[str, Path]:
    home = Path.home()
    tag = slug(work)
    return {
        "dir04": home / "Downloads" / f"{tag}-0.4",
        "concat04": home / "Downloads" / f"{tag}-成片-0.4.mp4",
        "dir09": home / "Downloads" / tag,
        "concat09": home / "Downloads" / f"{tag}-成片.mp4",
    }


MAX_INVALID_ROUNDS = 2


def qc_loop(work: str, dir04: Path, hb: Heartbeat, max_rounds: int) -> None:
    """抽帧 → 初筛 → SDK 主检改稿 → 重渲。对话不在也走。

    自检环节自己失败（抽帧崩、主检 agent 崩、没写出 rerun.txt）**不算通过**。
    重试一次，连续两轮无效就记进遗留再往下走，不假装这条已经检过。
    """
    invalid = 0
    for i in range(1, max_rounds + 1):
        hb.stage(f"0.4 自检第{i}轮")
        # 上一轮的 rerun.txt 不能当本轮结论
        rerun_path(work).unlink(missing_ok=True)

        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "qc_frames.py"),
                "--work", work, "--dir", str(dir04),
            ]
        )
        strips = strip_count(work)
        if code != 0 or strips == 0:
            invalid += 1
            log(f"[CONT] 第 {i} 轮抽帧无效（exit={code} 横条={strips}），不当通过")
            if invalid >= MAX_INVALID_ROUNDS:
                append_leftover(work, f"自检未做完：抽帧连续 {invalid} 轮失败，这一条没有经过分片级自检")
                return
            continue

        # 初筛崩了不致命：主检 agent 自己会看横条，只是少了排序线索
        if run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "qc_agent.py"),
                "--work", work, "--model", "gemini-3.7-flash",
                "--param", "effort=low", "--concurrency", "4",
            ]
        ) != 0:
            log("[CONT] 初筛失败，主检 agent 自己看横条")

        code = run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "qc_loop_agent.py"),
                "--work", work, "--dir04", str(dir04), "--round", str(i),
            ]
        )
        clips = read_rerun(work)
        if code != 0 or clips is None:
            invalid += 1
            why = f"exit={code}" if code != 0 else "没写出 rerun.txt"
            log(f"[CONT] 第 {i} 轮主检无效（{why}），不当通过")
            if invalid >= MAX_INVALID_ROUNDS:
                append_leftover(
                    work,
                    f"自检未做完：主检 agent 连续 {invalid} 轮失败（{why}），这一条没有经过分片级自检",
                )
                return
            continue

        invalid = 0
        if not clips:
            log(f"[CONT] 第 {i} 轮主检说都过了，自检收手")
            return

        hb.stage(f"0.4 重渲 {len(clips)} 条")
        log(f"[CONT] 第 {i} 轮重渲 {clips}")
        for filt in clips:
            code = run(
                [
                    str(PYTHON), "-u", str(RENDER),
                    "--filter", filt, "--megapixels", "0.4",
                    "--output-dir", str(dir04),
                    "--fresh", "--no-notify", "--no-concat",
                ]
            )
            if code != 0:
                log(f"[CONT] 重渲失败 {filt}，记遗留继续")
                append_leftover(work, f"{filt} 第 {i} 轮重渲失败")
    log("[CONT] 已到自检轮次上限，按现稿合剪")
    append_leftover(work, f"自检跑满 {max_rounds} 轮仍有待改条目，按现稿出片")


def finish_cover(work: str, video: Path, force: bool) -> int:
    cmd = [
        str(PYTHON), "-u", str(ROOT / "tools" / "make_cover.py"),
        "--work", work, "--video", str(video),
    ]
    if force:
        cmd.append("--force")
    return run(cmd)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, help="例如 人间隙/03-执念")
    p.add_argument("--dir04", type=Path)
    p.add_argument("--concat04", type=Path)
    p.add_argument("--dir09", type=Path)
    p.add_argument("--concat09", type=Path)
    p.add_argument("--skip-09", action="store_true", help="只合 0.4 并出封面/遗留，不渲 0.9")
    p.add_argument("--skip-qc", action="store_true", help="跳过 SDK 自检（对话里已经检完时）")
    p.add_argument("--max-qc-rounds", type=int, default=5)
    p.add_argument("--heartbeat-min", type=int, default=15, help="状态邮件间隔分钟，0=关")
    p.add_argument("--heartbeat-nested", action="store_true", help="由 run_pipeline 拉起时不抢心跳、不 stop")
    p.add_argument("--force-cover", action="store_true")
    p.add_argument("--detach", action="store_true", help="拉起后立刻返回，收尾不跟对话走")
    args = p.parse_args(argv)

    if args.detach:
        extra = [a for a in (argv or sys.argv[1:]) if a != "--detach"]
        flags = 0x00000200 | 0x00000008 | 0x08000000  # NEW_GROUP | DETACHED | NO_WINDOW
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as out:
            out.write(f"\n{datetime.now().isoformat(timespec='seconds')} [CONT] detach --work {args.work}\n")
            proc = subprocess.Popen(
                [str(PYTHON), "-u", str(Path(__file__)), *extra],
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags if sys.platform == "win32" else 0,
                close_fds=True,
                start_new_session=(sys.platform != "win32"),
                **({k: v for k, v in hidden_kwargs().items() if k == "startupinfo"}),
            )
        print(f"[CONT] detached pid={proc.pid}  log={LOG}", flush=True)
        return 0

    work = args.work
    hb = Heartbeat(work, every_min=args.heartbeat_min, nested=args.heartbeat_nested)
    if args.heartbeat_nested:
        hb.stage("等 GPU")
        return _run_chain(args, hb)
    hb.start("等 GPU")
    try:
        return _run_chain(args, hb)
    finally:
        hb.stop()


def _run_chain(args: argparse.Namespace, hb: Heartbeat) -> int:
    paths = default_paths(args.work)
    dir04 = (args.dir04 or paths["dir04"]).expanduser()
    concat04 = (args.concat04 or paths["concat04"]).expanduser()
    dir09 = (args.dir09 or paths["dir09"]).expanduser()
    concat09 = (args.concat09 or paths["concat09"]).expanduser()
    work = args.work

    wait_gpu_idle()

    if not args.skip_qc:
        qc_loop(work, dir04, hb, max(1, args.max_qc_rounds))
    else:
        hb.stage("抽帧（跳过 SDK 自检）")
        run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "qc_frames.py"),
                "--work", work, "--dir", str(dir04),
            ]
        )

    hb.stage("合剪 0.4")
    code = run(
        [
            str(PYTHON), "-u", str(RENDER),
            "--filter", work, "--megapixels", "0.4",
            "--output-dir", str(dir04),
            "--concat-out", str(concat04),
            "--concat-only",
        ]
    )
    if code != 0:
        log("[CONT] 0.4 合剪失败，停下")
        return code

    if args.skip_09:
        hb.stage("封面（仅 0.4）")
        finish_cover(work, concat04, args.force_cover)
        send_leftover(work, last_qc_warns())
        mark_batch(work, "0.4 合剪完成（未开 0.9）")
        return 0

    hb.stage("渲 0.9")
    log("[CONT] 开 0.9 渲染并合剪")
    code = run(
        [
            str(PYTHON), "-u", str(RENDER),
            "--filter", work, "--megapixels", "0.9",
            "--output-dir", str(dir09),
            "--concat-out", str(concat09),
        ]
    )
    if code != 0:
        log("[CONT] 0.9 失败，停下")
        return code

    hb.stage("合剪级读图")
    run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "qc_frames.py"),
            str(concat09), "--work", work, "--every", "12", "--tail",
        ]
    )
    # 白字压脸、黄字跑位、片尾行尾逗号、跨段串脸——程序日志算不出来，只有眼睛能判。
    # 只报不改：点名的进遗留，不回头重渲分片。
    code = run(
        [
            str(PYTHON), "-u", str(ROOT / "tools" / "concat_qc_agent.py"),
            "--work", work, "--leftover", str(leftover_path(work)),
        ],
        timeout=480,
    )
    if code not in (0, 3):
        log(f"[CONT] 合剪级读图没跑成 exit={code}")
        append_leftover(work, "合剪级读图没跑成，成片的字幕位置和跨段串脸没有过机器眼")

    hb.stage("封面与遗留")
    cover_src = concat09 if concat09.is_file() else concat04
    finish_cover(work, cover_src, args.force_cover)
    send_leftover(work, last_qc_warns())
    mark_batch(work, "0.9成片+完成邮件已发；程序拼封面；遗留已另发或无遗留")
    log("[CONT] 收尾完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
