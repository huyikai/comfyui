#!/usr/bin/env python3
"""人间隙工作室控制台。只发 --detach 指令，不 Await GPU。

    python studio/app.py
    python studio/app.py --detach
    python tools/status_gui.py   # 兼容入口
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.defaults import MODELS, load as load_defaults, sane_geometry, save as save_defaults
from studio.env import envcheck_cmd, lights, probe_url
from studio.jobs import detach, gui_python, hidden_kwargs, log
from studio.progress import compute as compute_progress
from studio.ops import (
    concat_timeline,
    dirty_script_rels,
    fmt_clock,
    grab_frame,
    map_concat_time,
    probe_duration,
    read_rerun,
    rerun_path,
    script_diff,
    script_diff_stat,
    source_file,
)
from studio.paths import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    DETACHED_PROCESS,
    GUI_LOCK,
    GUI_LOG,
    ROOT,
    STUDIO_LOG,
    paths_of,
    work_dir,
)
from studio.state import (
    gpu_label,
    job_busy,
    next_queued,
    pid_alive,
    read_batch,
    read_json,
    read_pipe,
    set_review,
    write_json,
)

sys.path.insert(0, str(ROOT / "tools"))
from heartbeat import CONT_LOG, RUN_LOG, STATE_PATH, WATCH_PATH, tail  # noqa: E402
from scratch import scratch_dir  # noqa: E402

URL_RE = re.compile(r"https?://[^\s]+", re.I)

STAGE_TAG = {
    "待确认": "wait",
    "确认中": "review",
    "已确认": "ok",
    "排队": "queue",
    "渲0.4": "gpu",
    "渲0.9": "gpu",
    "合0.4": "gpu",
    "取材": "run",
    "读片": "run",
    "写稿": "run",
    "环境检查": "run",
    "邮件": "mail",
    "跳过": "skip",
    "失败": "skip",
}


def parse_urls(text: str) -> list[str]:
    seen: list[str] = []
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;）)】]")
        if u not in seen:
            seen.append(u)
    return seen


def restore_gui_window(pid: int) -> bool:
    """已有窗口被最小化或停在 +-32000 时，拉回屏幕并置前。"""
    if sys.platform != "win32" or not pid:
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    GetWindowThreadProcessId = user32.GetWindowThreadProcessId
    GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    GetWindowThreadProcessId.restype = wintypes.DWORD
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[int] = []

    @WNDENUMPROC
    def cb(hwnd, _lparam):
        got = wintypes.DWORD()
        GetWindowThreadProcessId(hwnd, ctypes.byref(got))
        if got.value != int(pid) or not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if "工作室" in buf.value or "人间隙" in buf.value:
            found.append(int(hwnd))
        return True

    user32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    SW_RESTORE = 9
    user32.ShowWindow(hwnd, SW_RESTORE)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    if abs(rect.left) > 20000 or abs(rect.top) > 20000:
        user32.SetWindowPos(hwnd, 0, 80, 80, 1600, 920, 0x0040)
    user32.SetForegroundWindow(hwnd)
    return True


def spawn() -> int:
    data = read_json(GUI_LOCK)
    pid = data.get("pid")
    if pid_alive(pid):
        if restore_gui_window(int(pid)):
            print(f"[GUI] 已有窗口 pid={pid}，已拉回前台", flush=True)
        else:
            print(f"[GUI] 已有窗口 pid={pid}", flush=True)
        return 0
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW
    GUI_LOG.parent.mkdir(parents=True, exist_ok=True)
    kw = hidden_kwargs()
    with GUI_LOG.open("a", encoding="utf-8") as out:
        out.write(f"\n{datetime.now().isoformat(timespec='seconds')} spawn studio.app\n")
        proc = subprocess.Popen(
            [str(gui_python()), "-u", str(Path(__file__))],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags if sys.platform == "win32" else 0,
            close_fds=True,
            start_new_session=(sys.platform != "win32"),
            startupinfo=kw.get("startupinfo"),
        )
    write_json(GUI_LOCK, {"pid": proc.pid, "at": datetime.now().isoformat(timespec="seconds")})
    print(f"[GUI] pid={proc.pid}", flush=True)
    return 0


def open_path(path: Path) -> str | None:
    if not path.exists():
        return f"没有 {path}"
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError as e:
        return str(e)
    return None


def snapshot() -> dict:
    hb = read_json(STATE_PATH)
    ps = read_pipe()
    batch = read_batch()
    watch = read_json(WATCH_PATH)
    work = hb.get("work") or ps.get("work") or ""
    owner = hb.get("owner_pid") or ps.get("owner_pid")
    alive = pid_alive(owner) and not ps.get("terminal")
    terminal = bool(ps.get("terminal"))
    if not work and not batch:
        mood, headline = "空闲", "没有在跑的任务"
    elif job_busy():
        mood, headline = "运行中", hb.get("stage") or ps.get("stage") or "运行中"
    elif terminal or (hb.get("stop") and not alive):
        mood, headline = "待审", "自动批停在 0.4，看下面作品表"
    else:
        mood, headline = "空闲", hb.get("stage") or "没有在跑的任务"
    rows = []
    for name in sorted(batch):
        row = batch[name] or {}
        rows.append(
            {
                "work": name,
                "stage": row.get("阶段") or "—",
                "reason": (row.get("原因") or "").strip(),
                "current": name == work,
            }
        )
    gpu = gpu_label() or "—"
    logs = tail(STUDIO_LOG, 5) or tail(RUN_LOG, 5) or tail(CONT_LOG, 4)
    return {
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mood": mood,
        "headline": headline,
        "work": work,
        "stage": hb.get("stage") or ps.get("stage") or "—",
        "alive": alive,
        "owner": owner,
        "resume": int(ps.get("resume_count") or 0),
        "kind": ps.get("kind") or "",
        "terminal": terminal,
        "gpu": gpu,
        "watch": watch.get("status") or "—",
        "busy": job_busy(),
        "rows": rows,
        "log": logs,
        "lights": lights(),
        "progress": compute_progress(ps, busy=job_busy()),
    }


def ui() -> int:
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import ttk

    try:
        from PIL import Image, ImageTk
    except ImportError:
        Image = None  # type: ignore[assignment]
        ImageTk = None  # type: ignore[assignment]

    write_json(GUI_LOCK, {"pid": os.getpid(), "at": datetime.now().isoformat(timespec="seconds")})
    defaults = load_defaults()
    if not (ROOT / "logs" / "gui-defaults.json").is_file():
        save_defaults(defaults)

    root = tk.Tk()
    root.title("人间隙 · 工作室")
    root.geometry(sane_geometry(str(defaults.get("geometry") or "1600x920")))
    root.minsize(900, 560)
    if defaults.get("zoomed"):
        try:
            root.state("zoomed")
        except tk.TclError:
            pass

    family = "Microsoft YaHei UI" if sys.platform == "win32" else "sans-serif"
    title_f = tkfont.Font(family=family, size=16, weight="bold")
    body_f = tkfont.Font(family=family, size=10)
    mono_f = tkfont.Font(family="Consolas" if sys.platform == "win32" else "monospace", size=9)

    status = tk.StringVar(value="")
    model_var = tk.StringVar(value=defaults.get("model") or MODELS[0])
    preview_photo = {"src": None, "out": None}

    def say(msg: str) -> None:
        status.set(msg)
        log(f"[GUI] {msg}", GUI_LOG)

    def persist_model(*_a) -> None:
        data = load_defaults()
        data["model"] = model_var.get().strip() or data["model"]
        save_defaults(data)

    model_var.trace_add("write", persist_model)

    top = ttk.Frame(root, padding=10)
    top.pack(fill="x")
    mood_l = ttk.Label(top, text="", font=title_f)
    mood_l.pack(anchor="w")
    lights_l = ttk.Label(top, text="", font=body_f)
    lights_l.pack(anchor="w", pady=(2, 6))

    prog_wrap = ttk.Frame(top)
    prog_wrap.pack(fill="x", pady=(0, 6))
    prog_bar = ttk.Progressbar(prog_wrap, mode="determinate", maximum=100)
    prog_bar.pack(fill="x")
    prog_txt = ttk.Label(prog_wrap, text="进度  空闲", font=body_f, wraplength=1400)
    prog_txt.pack(anchor="w")
    prog_ui = {"mode": "determinate"}

    row1 = ttk.Frame(top)
    row1.pack(fill="x")
    ttk.Label(row1, text="链接").pack(side="left")
    url_box = tk.Text(row1, height=3, font=mono_f, wrap="word")
    url_box.pack(side="left", fill="x", expand=True, padx=8)
    ttk.Label(row1, text="模型").pack(side="left")
    model_cb = ttk.Combobox(row1, textvariable=model_var, values=MODELS, width=28, state="readonly")
    model_cb.pack(side="left", padx=(4, 8))

    lock_btns: list = []
    local_lock = {"on": False}

    def set_job_locked(on: bool | None = None, *, snapshot_busy: str = "") -> None:
        if on is not None:
            local_lock["on"] = bool(on)
        disabled = bool(local_lock["on"] or snapshot_busy)
        state = ["disabled"] if disabled else ["!disabled"]
        for b in lock_btns:
            try:
                b.state(state)
            except tk.TclError:
                pass
        try:
            model_cb.configure(state="disabled" if disabled else "readonly")
        except tk.TclError:
            pass

    def gate_env(url: str, *, skip_cookie: bool = False) -> bool:
        data = load_defaults()
        account = data.get("account") or "人间隙"
        say("正在环境检查…")
        root.update_idletasks()
        r = subprocess.run(
            envcheck_cmd(url or probe_url(), account, model_var.get(), skip_cookie=skip_cookie),
            cwd=str(ROOT), stdin=subprocess.DEVNULL, **hidden_kwargs(),
        )
        if r.returncode != 0:
            say("环境检查失败，邮件已发，不开")
            return False
        return True

    def start_batch() -> None:
        busy = job_busy()
        if busy:
            say(f"不能开跑：{busy}")
            return
        urls = parse_urls(url_box.get("1.0", "end"))
        data = load_defaults()
        account = data.get("account") or "人间隙"
        if not urls:
            nxt = next_queued("")
            if not nxt:
                say("没有链接，排队里也没有带链接的作品")
                return
            work, url = nxt
            probe = url
        else:
            work, url = "", ""
            probe = urls[0]
        set_job_locked(True)
        if not gate_env(probe):
            set_job_locked(False)
            return
        extra = [
            "--heartbeat-min", str(int(data.get("heartbeat_min") or 15)),
            "--model", model_var.get(),
            "--account", account,
            "--claim-next",
        ]
        if urls:
            extra = ["--urls", *urls, *extra]
        else:
            extra = ["--work", work, "--url", url, *extra]
        detach(ROOT / "studio" / "pipeline.py", extra, ROOT / "logs" / "run_pipeline.log")
        say("已脱离窗口开 0.4 批，停在待确认。看心跳邮件")

    btn_start04 = ttk.Button(row1, text="开始 0.4", command=start_batch)
    btn_start04.pack(side="left")

    meta_l = ttk.Label(top, text="", font=body_f)
    meta_l.pack(anchor="w", pady=(6, 0))

    body = ttk.Panedwindow(root, orient="vertical")
    body.pack(fill="both", expand=True, padx=10, pady=(4, 0))
    mid = ttk.Panedwindow(body, orient="horizontal")
    left = ttk.Frame(mid, padding=(0, 0, 6, 0))
    right = ttk.Frame(mid)
    mid.add(left, weight=0)
    mid.add(right, weight=1)
    body.add(mid, weight=1)
    cols = ("work", "stage")
    tree = ttk.Treeview(left, columns=cols, show="headings", height=12, selectmode="extended")
    tree.heading("work", text="作品")
    tree.heading("stage", text="阶段")
    tree.column("work", width=200, stretch=True)
    tree.column("stage", width=80, stretch=False)
    tree.tag_configure("wait", background="#fef3c7")
    tree.tag_configure("review", background="#fde68a")
    tree.tag_configure("ok", background="#bbf7d0")
    tree.tag_configure("queue", background="#e5e7eb")
    tree.tag_configure("gpu", background="#bfdbfe")
    tree.tag_configure("run", background="#dbeafe")
    tree.tag_configure("mail", background="#e0e7ff")
    tree.tag_configure("skip", background="#fecaca")
    tree.pack(fill="both", expand=True)
    reason_l = ttk.Label(left, text="", font=body_f, wraplength=280)
    reason_l.pack(fill="x", pady=(4, 0))
    reason_l.bind("<Configure>", lambda e: reason_l.configure(wraplength=max(80, e.width - 8)))
    btns = ttk.Frame(left)
    btns.pack(fill="x", pady=6)

    def selected_works() -> list[str]:
        out = []
        for iid in tree.selection():
            vals = tree.item(iid, "values")
            if vals:
                out.append(str(vals[0]))
        return out

    def one_work() -> str:
        works = selected_works()
        return works[0] if works else ""

    def review(stage: str) -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        err = set_review(work, stage)
        say(err or f"{work} → {stage}")

    def concat_to_open(work: str) -> Path:
        p = paths_of(work)
        stage = (read_batch().get(work) or {}).get("阶段") or ""
        if stage in ("已确认", "邮件") and p["concat09"].is_file():
            return p["concat09"]
        return p["concat04"]

    def open_source() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        src = source_file(work)
        say(open_path(src) if src else "没有原片")

    def open_video() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        target = concat_to_open(work)
        say(open_path(target) or f"打开 {target.name}")

    def open_compare() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        src = source_file(work)
        out = paths_of(work)["concat04"]
        if not src:
            say("没有原片")
            return
        if not out.is_file():
            say("还没有 0.4 成片")
            return
        err_a = open_path(src)
        err_b = open_path(out)
        say(err_a or err_b or "已打开原片和 0.4 成片（两窗口，对齐请拖静帧）")

    def open_dir() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        d = paths_of(work)["dir04"]
        d.mkdir(parents=True, exist_ok=True)
        say(open_path(d) or f"打开 {d}")

    def current_script_path() -> Path | None:
        work = one_work() or scrub.get("work") or ""
        if not work:
            return None
        rel = script_state.get("rel") or ""
        dest = work_dir(work)
        if rel:
            path = dest / rel.replace("\\", "/")
            if path.is_file():
                return path
        overview = dest / "00-overview.md"
        return overview if overview.is_file() else None

    def open_scripts_dir() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        dest = work_dir(work)
        say(open_path(dest) if dest.is_dir() else f"没有脚本目录 {dest}")

    def open_current_script() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        path = current_script_path()
        if path is None:
            say("没有脚本")
            return
        say(open_path(path) or f"打开 {path.name}")

    ttk.Button(btns, text="打开原片", command=open_source).pack(side="left", padx=2)
    ttk.Button(btns, text="打开成片", command=open_video).pack(side="left", padx=2)
    ttk.Button(btns, text="对比播放", command=open_compare).pack(side="left", padx=2)
    btns2 = ttk.Frame(left)
    btns2.pack(fill="x", pady=(0, 2))
    ttk.Button(btns2, text="打开分片目录", command=open_dir).pack(side="left", padx=2)
    ttk.Button(btns2, text="打开脚本目录", command=open_scripts_dir).pack(side="left", padx=2)
    ttk.Button(btns2, text="打开当前脚本", command=open_current_script).pack(side="left", padx=2)
    btns_r = ttk.Frame(left)
    btns_r.pack(fill="x", pady=(0, 6))
    btn_review_mid = ttk.Button(btns_r, text="开始审", command=lambda: review("确认中"))
    btn_review_ok = ttk.Button(btns_r, text="已确认", command=lambda: review("已确认"))
    btn_review_back = ttk.Button(btns_r, text="退回待确认", command=lambda: review("待确认"))
    btn_review_mid.pack(side="left", padx=2)
    btn_review_ok.pack(side="left", padx=2)
    btn_review_back.pack(side="left", padx=2)

    nb = ttk.Notebook(right)
    nb.pack(fill="both", expand=True)
    compare = ttk.Frame(nb, padding=4)
    scripts = ttk.Frame(nb, padding=4)
    nb.add(compare, text="对照")
    nb.add(scripts, text="脚本")

    progress_l = ttk.Label(compare, text="改稿进度 —", font=body_f, wraplength=900)
    progress_l.pack(anchor="w", fill="x", pady=(0, 6))
    progress_l.bind("<Configure>", lambda e: progress_l.configure(wraplength=max(200, e.width - 8)))
    actions = ttk.Frame(compare)
    actions.pack(side="bottom", fill="x")
    cmp_pane = tk.PanedWindow(
        compare,
        orient=tk.VERTICAL,
        sashwidth=10,
        sashrelief="raised",
        sashpad=3,
        bd=0,
        bg="#64748b",
        opaqueresize=True,
    )
    cmp_pane.pack(fill="both", expand=True)
    cmp_top = ttk.Frame(cmp_pane)
    cmp_bot = ttk.Frame(cmp_pane)
    cmp_pane.add(cmp_top, minsize=80, stretch="always")
    cmp_pane.add(cmp_bot, minsize=48, stretch="always")
    time_row = ttk.Frame(cmp_top)
    time_row.pack(side="bottom", fill="x", pady=(2, 4))
    t_var = tk.DoubleVar(value=1.2)
    scale = tk.Scale(
        time_row,
        from_=0,
        to=1,
        orient="horizontal",
        variable=t_var,
        showvalue=0,
        resolution=0.05,
        tickinterval=0,
        length=800,
        sliderlength=28,
        width=14,
        highlightthickness=0,
        troughcolor="#cbd5e1",
        bd=0,
    )
    scale.pack(side="left", fill="x", expand=True)
    clock_l = ttk.Label(time_row, text="", font=body_f)
    clock_l.pack(side="right", padx=(8, 0))
    preview_host = tk.Frame(cmp_top)
    preview_host.pack(fill="both", expand=True, pady=(0, 2))
    preview_host.pack_propagate(False)
    stills = ttk.Frame(preview_host)
    stills.pack(fill="both", expand=True)
    ttk.Label(stills, text="原片", anchor="center").grid(row=0, column=0, sticky="ew")
    ttk.Label(stills, text="0.4 成片", anchor="center").grid(row=0, column=1, sticky="ew")
    src_l = ttk.Label(stills, text="（无预览）", anchor="center")
    src_l.grid(row=1, column=0, padx=(0, 8), pady=(4, 0), sticky="nsew")
    out_l = ttk.Label(stills, text="（无预览）", anchor="center")
    out_l.grid(row=1, column=1, pady=(4, 0), sticky="nsew")
    stills.columnconfigure(0, weight=1)
    stills.columnconfigure(1, weight=1)
    stills.rowconfigure(1, weight=1)
    ttk.Label(cmp_bot, text="改 0.4 的建议　（拖上面那条灰杠改高度）", font=body_f).pack(anchor="w", pady=(8, 2))
    note = tk.Text(cmp_bot, height=1, font=body_f, wrap="word")
    note.pack(fill="both", expand=True)
    PREVIEW_W = 1280
    still_path: dict = {"src": None, "out": None, "empty": {"src": "（无预览）", "out": "（无预览）"}}
    scrub: dict = {
        "work": "",
        "dur04": 0.0,
        "dur_src": 0.0,
        "tl": {"clips": [], "clips_total": 0.0, "end_card": 0.0, "aligned": False},
        "grab_key": None,
        "busy": False,
        "pending": False,
        "token": 0,
        "concat_stamp": None,
    }
    script_state: dict = {
        "work": "", "rel": "", "mtime": None, "sync": False,
        "stat": "", "view": "diff", "dirty": set(), "pinned": False, "rows": [],
    }

    script_bar = ttk.Frame(scripts)
    script_bar.pack(fill="x")
    ttk.Button(script_bar, text="刷新脚本", command=lambda: refresh_scripts(force=True)).pack(side="left")
    view_btn = ttk.Button(script_bar, text="看全文")
    view_btn.pack(side="left", padx=6)
    script_meta = ttk.Label(script_bar, text="", font=body_f)
    script_meta.pack(side="left", padx=8)
    script_split = tk.PanedWindow(
        scripts,
        orient=tk.HORIZONTAL,
        sashwidth=8,
        sashrelief="raised",
        sashpad=2,
        bd=0,
        bg="#64748b",
        opaqueresize=True,
    )
    script_split.pack(fill="both", expand=True, pady=(6, 0))
    clip_host = ttk.Frame(script_split, width=260)
    clip_host.pack_propagate(False)
    ttk.Label(clip_host, text="点下面一条切换 clip", font=body_f).pack(anchor="w", pady=(0, 4))
    clip_scroll = ttk.Scrollbar(clip_host)
    clip_list = tk.Listbox(
        clip_host,
        exportselection=False,
        font=body_f,
        activestyle="dotbox",
        selectmode="browse",
        yscrollcommand=clip_scroll.set,
        highlightthickness=0,
        selectbackground="#1d4ed8",
        selectforeground="#ffffff",
    )
    clip_scroll.configure(command=clip_list.yview)
    clip_list.pack(side="left", fill="both", expand=True)
    clip_scroll.pack(side="right", fill="y")
    script_body = ttk.Frame(script_split)
    script_split.add(clip_host, minsize=180, stretch="never")
    script_split.add(script_body, minsize=240, stretch="always")
    script_view = tk.Text(script_body, height=16, font=mono_f, wrap="word", state="disabled")
    script_scroll = ttk.Scrollbar(script_body, orient="vertical", command=script_view.yview)
    script_view.configure(yscrollcommand=script_scroll.set)
    script_view.pack(side="left", fill="both", expand=True)
    script_scroll.pack(side="right", fill="y")
    script_view.tag_configure("add", foreground="#15803d")
    script_view.tag_configure("del", foreground="#b91c1c")
    script_view.tag_configure("hunk", foreground="#1d4ed8")
    script_view.tag_configure("meta", foreground="#6b7280")
    script_view.tag_configure("head", foreground="#111827")

    def script_entries(work: str) -> list[tuple[str, str]]:
        dest = work_dir(work)
        rows: list[tuple[str, str]] = []
        seen: set[str] = set()
        if not dest.is_dir():
            return rows
        for name in ("00-overview.md", "发布.md"):
            if (dest / name).is_file():
                rows.append((name, name))
                seen.add(name)
        for c in scrub["tl"].get("clips") or []:
            rel = f"{c['id']}.md"
            path = dest / rel.replace("\\", "/")
            if path.is_file() and rel not in seen:
                rows.append((rel, c["id"]))
                seen.add(rel)
        for path in sorted(dest.rglob("clip-*.md")):
            rel = str(path.relative_to(dest)).replace("\\", "/")
            if rel not in seen:
                rows.append((rel, rel.replace(".md", "")))
                seen.add(rel)
        return rows

    def clip_rel_from_map(mapped: dict) -> str:
        kind = mapped.get("kind") or ""
        clips = scrub["tl"].get("clips") or []
        if kind == "end":
            return f"{clips[-1]['id']}.md" if clips else "00-overview.md"
        cid = str(mapped.get("clip") or "")
        if not cid or cid == "片尾":
            return "00-overview.md"
        return cid if cid.endswith(".md") else f"{cid}.md"

    def paint_text(body: str, *, diff: bool) -> None:
        script_view.configure(state="normal")
        script_view.delete("1.0", "end")
        if not diff:
            script_view.insert("1.0", body)
            script_view.configure(state="disabled")
            return
        for ln in body.splitlines(keepends=True):
            tag = ""
            if ln.startswith("+++") or ln.startswith("---") or ln.startswith("diff ") or ln.startswith("index "):
                tag = "meta"
            elif ln.startswith("@@"):
                tag = "hunk"
            elif ln.startswith("+"):
                tag = "add"
            elif ln.startswith("-"):
                tag = "del"
            script_view.insert("end", ln, (tag,) if tag else ())
        script_view.configure(state="disabled")

    def show_script(rel: str, *, force: bool = False) -> None:
        work = scrub["work"]
        dest = work_dir(work) if work else None
        path = (dest / rel.replace("\\", "/")) if dest and rel else None
        mtime = path.stat().st_mtime if path and path.is_file() else None
        if (
            not force
            and script_state["work"] == work
            and script_state["rel"] == rel
            and script_state["mtime"] == mtime
        ):
            return
        script_state["work"] = work
        script_state["rel"] = rel
        script_state["mtime"] = mtime
        script_state["stat"] = script_diff_stat(work) if work else ""
        if not work:
            paint_text("（先选一条作品）", diff=False)
            script_meta.configure(text="")
        elif not path or not path.is_file():
            paint_text("（没有这份脚本）", diff=False)
            script_meta.configure(text="")
        else:
            full = path.read_text(encoding="utf-8", errors="replace")
            diff_text, err = script_diff(work, rel)
            if err:
                script_meta.configure(text=err)
                paint_text(full, diff=False)
            elif script_state["view"] == "full":
                script_meta.configure(text="全文")
                paint_text(full, diff=False)
            elif diff_text and diff_text.strip():
                script_meta.configure(text="相对 HEAD 的 diff")
                paint_text(diff_text, diff=True)
            else:
                script_meta.configure(text="与 HEAD 一致")
                paint_text(full, diff=False)
        script_state["sync"] = True
        try:
            rels = script_state.get("rows") or []
            clip_list.selection_clear(0, "end")
            if rel in rels:
                idx = rels.index(rel)
                clip_list.selection_set(idx)
                clip_list.activate(idx)
                clip_list.see(idx)
        finally:
            script_state["sync"] = False

    def rebuild_script_list(work: str) -> None:
        dirty = dirty_script_rels(work) if work else set()
        script_state["dirty"] = dirty
        script_state["sync"] = True
        try:
            clip_list.delete(0, "end")
            rows: list[str] = []
            for rel, label in script_entries(work):
                star = "* " if rel in dirty else ""
                clip_list.insert("end", f"{star}{label}")
                rows.append(rel)
            script_state["rows"] = rows
        finally:
            script_state["sync"] = False

    def refresh_scripts(*, force: bool = False) -> None:
        work = scrub["work"]
        rebuild_script_list(work)
        rel = script_state.get("rel") or ""
        if rel:
            show_script(rel, force=True)
        elif work:
            follow_script_from_scrub(force=True)

    def toggle_script_view() -> None:
        script_state["view"] = "full" if script_state["view"] == "diff" else "diff"
        view_btn.configure(text="看 diff" if script_state["view"] == "full" else "看全文")
        if script_state.get("rel"):
            show_script(str(script_state["rel"]), force=True)

    view_btn.configure(command=toggle_script_view)

    def follow_script_from_scrub(*, force: bool = False) -> None:
        if not scrub["work"]:
            return
        if not force:
            try:
                if nb.index("current") == nb.index(scripts):
                    return
            except tk.TclError:
                pass
        mapped = map_concat_time(scrub["tl"], float(t_var.get()))
        show_script(clip_rel_from_map(mapped))

    def on_clip_pick(_e=None) -> None:
        if script_state["sync"]:
            return
        sel = clip_list.curselection()
        if not sel:
            return
        rels = script_state.get("rows") or []
        idx = int(sel[0])
        if 0 <= idx < len(rels):
            script_state["pinned"] = True
            show_script(str(rels[idx]))

    clip_list.bind("<<ListboxSelect>>", on_clip_pick)
    clip_list.bind("<ButtonRelease-1>", on_clip_pick)
    clip_list.bind("<KeyRelease-Up>", on_clip_pick)
    clip_list.bind("<KeyRelease-Down>", on_clip_pick)

    def revise() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        ps = read_pipe()
        owner = ps.get("owner_pid")
        if not ps.get("terminal") and pid_alive(owner):
            say(f"不能改稿：总控在跑 {ps.get('work') or ''} · {ps.get('stage') or ''}")
            return
        text = note.get("1.0", "end").strip()
        if not text:
            say("先写下建议")
            return
        link = str((read_batch().get(work) or {}).get("链接") or "") or probe_url()
        path = scratch_dir(work) / "revise-note.txt"
        path.write_text(text, encoding="utf-8")
        if not gate_env(link, skip_cookie=True):
            return
        err = set_review(work, "确认中", "改稿中（SDK）")
        if err:
            say(err)
            return
        data = load_defaults()
        detach(
            ROOT / "studio" / "revise.py",
            [
                "--work", work,
                "--note-file", str(path),
                "--scripts-only",
                "--model", model_var.get(),
                "--heartbeat-min", str(int(data.get("heartbeat_min") or 15)),
            ],
            ROOT / "logs" / "studio-revise.log",
        )
        set_job_locked(True)
        note.delete("1.0", "end")
        progress_l.configure(text="改稿进度  改稿中（SDK）")
        say("只改脚本，不重渲。进度看上方；改完自己打开脚本页看 diff，再点重渲 0.4")

    def start_render04(work: str, filters: list[str], all_clips: bool) -> None:
        busy = job_busy()
        if busy:
            say(f"不能重渲：{busy}")
            return
        data = load_defaults()
        extra = [
            "--work", work, "--render",
            "--model", model_var.get(),
            "--heartbeat-min", str(int(data.get("heartbeat_min") or 15)),
        ]
        if all_clips:
            extra.append("--all-clips")
        else:
            for filt in filters:
                extra += ["--filter", filt]
        detach(ROOT / "studio" / "revise.py", extra, ROOT / "logs" / "studio-revise.log")
        set_job_locked(True)
        progress_l.configure(text=f"改稿进度  重渲 0.4（{len(filters)} 条）")
        say(f"已确认重渲 {len(filters)} 条，合剪后仍是确认中")

    def confirm_render() -> None:
        work = one_work()
        if not work:
            say("先选一条作品")
            return
        clips = []
        for c in (scrub["tl"].get("clips") if scrub["work"] == work else concat_timeline(work).get("clips")) or []:
            filt = f"{work}/{c['id']}"
            clips.append((filt, c["id"]))
        if not clips:
            say("没有 clip")
            return
        pending = set(read_rerun(work))
        win = tk.Toplevel(root)
        win.title("确认重渲 0.4")
        win.geometry("560x480")
        ttk.Label(
            win,
            text="将重渲勾选的 0.4 分片，然后合剪。不会改脚本。\n待重渲的默认已勾；渲完会从清单里拿掉。",
            wraplength=520,
        ).pack(anchor="w", padx=10, pady=8)
        box = ttk.Frame(win)
        box.pack(fill="both", expand=True, padx=10)
        canvas = tk.Canvas(box, highlightthickness=0)
        scroll = ttk.Scrollbar(box, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        checks: list[tuple[tk.BooleanVar, str]] = []
        for filt, label in clips:
            var = tk.BooleanVar(value=filt in pending)
            ttk.Checkbutton(inner, text=f"{label}    {filt}", variable=var).pack(anchor="w")
            checks.append((var, filt))

        def pick_all() -> None:
            for var, _f in checks:
                var.set(True)

        def pick_pending() -> None:
            for var, filt in checks:
                var.set(filt in pending)

        def pick_none() -> None:
            for var, _f in checks:
                var.set(False)

        def ok() -> None:
            chosen = [f for var, f in checks if var.get()]
            if not chosen:
                say("没有勾选分片")
                return
            all_clips = len(chosen) == len(checks)
            win.destroy()
            start_render04(work, chosen, all_clips)

        bt = ttk.Frame(win)
        bt.pack(fill="x", padx=10, pady=8)
        ttk.Button(bt, text="全选", command=pick_all).pack(side="left", padx=2)
        ttk.Button(bt, text="只保留待渲", command=pick_pending).pack(side="left", padx=2)
        ttk.Button(bt, text="取消勾选", command=pick_none).pack(side="left", padx=2)
        ttk.Button(bt, text="确定渲染", command=ok).pack(side="right", padx=2)
        ttk.Button(bt, text="取消", command=win.destroy).pack(side="right", padx=2)

    def confirm_rewrite() -> None:
        works = selected_works()
        if not works:
            say("先勾选作品")
            return
        busy = job_busy()
        if busy:
            say(f"不能重写：{busy}")
            return
        win = tk.Toplevel(root)
        win.title("重写所选脚本")
        win.geometry("560x420")
        ttk.Label(
            win,
            text="将重读片并重写脚本，停在确认中。不自动渲 0.4。\n已确认的会改回确认中；成片文件先留着。没有原片的跳过。",
            wraplength=520,
        ).pack(anchor="w", padx=10, pady=8)
        box = ttk.Frame(win)
        box.pack(fill="both", expand=True, padx=10)
        eligible: list[str] = []
        for work in works:
            src = source_file(work)
            if src:
                eligible.append(work)
                ttk.Label(box, text=f"· {work}").pack(anchor="w")
            else:
                ttk.Label(box, text=f"· {work}  （无原片，跳过）").pack(anchor="w")
        if not eligible:
            ttk.Label(box, text="所选都没有原片").pack(anchor="w", pady=8)

        def ok() -> None:
            if not eligible:
                say("所选都没有原片")
                return
            win.destroy()
            link = str((read_batch().get(eligible[0]) or {}).get("链接") or "") or probe_url()
            if not gate_env(link, skip_cookie=True):
                return
            data = load_defaults()
            detach(
                ROOT / "studio" / "rewrite.py",
                [
                    "--works", *eligible,
                    "--model", model_var.get(),
                    "--heartbeat-min", str(int(data.get("heartbeat_min") or 15)),
                ],
                ROOT / "logs" / "studio-rewrite.log",
            )
            set_job_locked(True)
            progress_l.configure(text=f"改稿进度  重写脚本（{len(eligible)} 条）")
            say("已开重写：" + "、".join(eligible) + "。完成后点重渲 0.4")

        bt = ttk.Frame(win)
        bt.pack(fill="x", padx=10, pady=8)
        ttk.Button(bt, text="确定重写", command=ok).pack(side="right", padx=2)
        ttk.Button(bt, text="取消", command=win.destroy).pack(side="right", padx=2)

    def start_09(works: list[str]) -> None:
        if not works:
            say("没有已确认的作品")
            return
        busy = job_busy()
        if busy:
            say(f"不能开 0.9：{busy}")
            return
        data = load_defaults()
        detach(
            ROOT / "studio" / "render09.py",
            ["--works", *works, "--heartbeat-min", str(int(data.get("heartbeat_min") or 15))],
            ROOT / "logs" / "studio-09.log",
        )
        set_job_locked(True)
        say("已开 0.9：" + "、".join(works))

    def nine_selected() -> None:
        batch = read_batch()
        works = [w for w in selected_works() if (batch.get(w) or {}).get("阶段") == "已确认"]
        if not works:
            say("所选里没有「已确认」")
            return
        start_09(works)

    def nine_all() -> None:
        batch = read_batch()
        works = [w for w, row in sorted(batch.items()) if (row or {}).get("阶段") == "已确认"]
        start_09(works)

    btn_revise = ttk.Button(actions, text="按建议改脚本", command=revise)
    btn_rewrite = ttk.Button(actions, text="重写所选脚本", command=confirm_rewrite)
    btn_render04 = ttk.Button(actions, text="重渲 0.4", command=confirm_render)
    btn_09s = ttk.Button(actions, text="0.9 所选已确认", command=nine_selected)
    btn_09a = ttk.Button(actions, text="0.9 全部已确认", command=nine_all)
    for b in (btn_revise, btn_rewrite, btn_render04, btn_09s, btn_09a):
        b.pack(side="left", fill="x", expand=True, padx=2, pady=(6, 2))
    lock_btns.extend(
        [
            btn_start04, btn_review_mid, btn_review_ok, btn_review_back,
            btn_revise, btn_rewrite, btn_render04, btn_09s, btn_09a,
        ]
    )

    log_wrap = ttk.Frame(body)
    log_l = tk.Text(log_wrap, height=5, font=mono_f, wrap="word", state="disabled",
                    bg="#111827", fg="#e5e7eb")
    log_l.pack(fill="both", expand=True, pady=(6, 0))
    body.add(log_wrap, weight=0)

    bar = ttk.Frame(root, padding=(10, 0, 10, 10))
    bar.pack(fill="x")
    pin = tk.BooleanVar(value=bool(defaults.get("pin")))
    ttk.Checkbutton(bar, text="始终置顶", variable=pin,
                    command=lambda: (root.attributes("-topmost", pin.get()), persist_layout())).pack(side="left")
    status_l = ttk.Label(bar, textvariable=status, font=body_f)
    status_l.pack(side="left", padx=12)
    clock = ttk.Label(bar, text="", font=body_f)
    clock.pack(side="right")
    root.attributes("-topmost", bool(pin.get()))

    def sash_of(pw, i: int = 0) -> int:
        try:
            if hasattr(pw, "sashpos"):
                return int(pw.sashpos(i))
            x, y = pw.sash_coord(i)
            orient = str(pw.cget("orient"))
            return int(y if orient in ("vertical", "vert") else x)
        except (tk.TclError, TypeError, ValueError):
            return 0

    def set_sash(pw, pos, i: int = 0) -> None:
        try:
            n = int(pos or 0)
        except (TypeError, ValueError):
            return
        if n <= 0:
            return
        try:
            if hasattr(pw, "sashpos"):
                pw.sashpos(i, n)
                return
            orient = str(pw.cget("orient"))
            if orient in ("vertical", "vert"):
                pw.sash_place(i, 0, n)
            else:
                pw.sash_place(i, n, 0)
        except tk.TclError:
            pass

    def persist_layout(_e=None) -> None:
        data = load_defaults()
        try:
            st = str(root.state())
        except tk.TclError:
            st = "normal"
        data["zoomed"] = st == "zoomed"
        if st == "normal":
            data["geometry"] = sane_geometry(root.geometry())
        data["sash_left"] = sash_of(mid)
        data["sash_log"] = sash_of(body)
        data["sash_compare"] = sash_of(cmp_pane)
        data["sash_script"] = sash_of(script_split)
        try:
            data["tab"] = nb.tab(nb.select(), "text")
        except tk.TclError:
            pass
        data["pin"] = bool(pin.get())
        data["preview_scale"] = 1.0
        save_defaults(data)

    save_job = {"id": None}

    def persist_layout_soon(_e=None) -> None:
        jid = save_job.get("id")
        if jid:
            try:
                root.after_cancel(jid)
            except tk.TclError:
                pass
        save_job["id"] = root.after(400, persist_layout)

    def apply_script_sash() -> None:
        try:
            if nb.index("current") != nb.index(scripts):
                return
        except tk.TclError:
            return
        w = max(script_split.winfo_width(), 1)
        if w < 80:
            root.after(80, apply_script_sash)
            return
        pos = int(defaults.get("sash_script") or 240)
        pos = min(max(pos, 180), max(180, w - 240))
        set_sash(script_split, pos)

    def apply_layout() -> None:
        set_sash(mid, defaults.get("sash_left") or 300)
        set_sash(body, defaults.get("sash_log"))
        h = max(cmp_pane.winfo_height(), 1)
        note_min = 48
        top_min = 80
        pos = int(defaults.get("sash_compare") or 0)
        if h > top_min + note_min + 20:
            if pos <= 0:
                pos = max(top_min, h - 140)
            pos = max(pos, h - 160)
            pos = min(max(pos, top_min), h - note_min)
            set_sash(cmp_pane, pos)
        want = str(defaults.get("tab") or "")
        if want:
            for tab_id in nb.tabs():
                if nb.tab(tab_id, "text") == want:
                    nb.select(tab_id)
                    break
        apply_script_sash()

    for pw in (body, mid, cmp_pane, script_split):
        pw.bind("<ButtonRelease-1>", persist_layout_soon)
    root.bind("<Configure>", persist_layout_soon)

    def still_max() -> tuple[int, int]:
        w = max(int(preview_host.winfo_width()), int(stills.winfo_width()), 2)
        h = max(int(preview_host.winfo_height()), int(stills.winfo_height()), 2)
        col_w = max(80, (w - 16) // 2)
        col_h = max(45, h - 26)
        return (col_w, col_h)

    def fit_still(im, box: tuple[int, int]):
        max_w, max_h = max(1, box[0]), max(1, box[1])
        w, h = im.size
        if w < 1 or h < 1:
            return im
        scale = min(max_w / w, max_h / h)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        if (nw, nh) == (w, h):
            return im
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        return im.resize((nw, nh), resample)

    def set_still(lbl: ttk.Label, key: str, path: Path | None, empty: str) -> None:
        still_path["empty"][key] = empty
        still_path[key] = path if path and path.is_file() else None
        if Image is None or still_path[key] is None:
            lbl.configure(image="", text=empty)
            preview_photo[key] = None
            return
        im = Image.open(still_path[key])
        im = fit_still(im, still_max())
        photo = ImageTk.PhotoImage(im)
        preview_photo[key] = photo
        lbl.configure(image=photo, text="")

    fit_job = {"id": None, "box": (0, 0)}

    def refresh_preview_size() -> None:
        box = still_max()
        if box == fit_job["box"]:
            return
        fit_job["box"] = box
        set_still(src_l, "src", still_path.get("src"), still_path["empty"]["src"])
        set_still(out_l, "out", still_path.get("out"), still_path["empty"]["out"])

    def preview_host_resized(_e=None) -> None:
        jid = fit_job.get("id")
        if jid:
            try:
                root.after_cancel(jid)
            except tk.TclError:
                pass
        fit_job["id"] = root.after(40, refresh_preview_size)

    preview_host.bind("<Configure>", preview_host_resized)
    refresh_preview_size()

    def update_clock() -> None:
        t = float(t_var.get())
        mapped = map_concat_time(scrub["tl"], t)
        src = mapped.get("src_t")
        clip = mapped.get("clip") or "—"
        bits = [f"成片 {fmt_clock(t)}"]
        if mapped.get("kind") == "end":
            bits.append("片尾无原片")
        elif src is None:
            bits.append("原片 —")
        else:
            bits.append(f"原片 {fmt_clock(src)}")
        bits.append(clip)
        if not mapped.get("aligned"):
            bits.append("未对齐源片时间")
        clock_l.configure(text="  ·  ".join(bits))

    def tick(t: float) -> int:
        return int(round(float(t) * 20))

    def request_grab(_value: str | None = None) -> None:
        update_clock()
        follow_script_from_scrub()
        if not scrub["work"]:
            return
        if scrub["busy"]:
            scrub["pending"] = True
            return
        start_grab()

    def start_grab() -> None:
        work = scrub["work"]
        if not work:
            scrub["busy"] = False
            return
        t = float(t_var.get())
        key = (work, tick(t))
        if scrub["grab_key"] == key:
            scrub["busy"] = False
            if scrub["pending"]:
                scrub["pending"] = False
                t2 = float(t_var.get())
                if (work, tick(t2)) != key:
                    start_grab()
            return
        token = scrub["token"]
        scrub["busy"] = True
        scrub["pending"] = False
        p = paths_of(work)
        mapped = map_concat_time(scrub["tl"], t)
        cache = scratch_dir(work, "qc/compare")
        concat04 = p["concat04"]
        src_path = source_file(work)
        kind = mapped.get("kind")
        src_t = mapped.get("src_t")
        if src_t is None:
            src_t = t
        src_t = max(0.0, float(src_t))
        if scrub["dur_src"] > 0:
            src_t = min(src_t, max(0.0, scrub["dur_src"] - 0.05))
        out_jpg = cache / f"out-{key[1]:05d}-w{PREVIEW_W}.jpg"
        src_jpg = cache / f"src-{tick(src_t):05d}-w{PREVIEW_W}.jpg"
        has_out = concat04.is_file()

        def worker() -> None:
            out_got = None
            src_got = None
            src_mode = "none"
            try:
                out_got = grab_frame(concat04, t, out_jpg, width=PREVIEW_W) if has_out else None
                if kind == "end":
                    src_mode = "end"
                elif src_path:
                    src_mode = "file"
                    src_got = grab_frame(src_path, src_t, src_jpg, width=PREVIEW_W)
            except OSError:
                pass

            def apply() -> None:
                if scrub["token"] != token:
                    if scrub["busy"]:
                        scrub["busy"] = False
                    if scrub["pending"]:
                        request_grab()
                    return
                if has_out:
                    set_still(out_l, "out", out_got, "抽帧失败")
                else:
                    set_still(out_l, "out", None, "还没有 0.4 成片")
                if src_mode == "end":
                    set_still(src_l, "src", None, "片尾无原片")
                elif src_mode == "none":
                    set_still(src_l, "src", None, "没有原片")
                else:
                    set_still(src_l, "src", src_got, "原片抽帧失败")
                scrub["grab_key"] = key
                scrub["busy"] = False
                update_clock()
                if scrub["pending"]:
                    request_grab()

            root.after(0, apply)

        threading.Thread(target=worker, daemon=True).start()

    def file_stamp(path: Path) -> tuple[float, int] | None:
        try:
            st = path.stat()
            return (st.st_mtime, st.st_size)
        except OSError:
            return None

    def reload_concat_stills() -> None:
        work = scrub["work"]
        if not work:
            return
        concat04 = paths_of(work)["concat04"]
        cache = scratch_dir(work, "qc/compare")
        for old in cache.glob("out-*.jpg"):
            try:
                old.unlink()
            except OSError:
                pass
        scrub["dur04"] = probe_duration(concat04) if concat04.is_file() else 0.0
        dur = scrub["dur04"] or float(scrub["tl"].get("clips_total") or 0) + float(scrub["tl"].get("end_card") or 0)
        dur = max(0.1, dur)
        t = min(max(0.0, float(t_var.get())), dur)
        scale.configure(to=dur)
        scale.configure(command=lambda *_a: None)
        t_var.set(t)
        scale.configure(command=request_grab)
        scrub["token"] += 1
        scrub["grab_key"] = None
        if scrub["busy"]:
            scrub["pending"] = True
        else:
            start_grab()
        update_clock()

    def maybe_refresh_stills(work: str) -> None:
        if not work or work != scrub["work"]:
            return
        stamp = file_stamp(paths_of(work)["concat04"])
        if stamp == scrub.get("concat_stamp"):
            return
        scrub["concat_stamp"] = stamp
        reload_concat_stills()

    def load_compare(work: str) -> None:
        if work == scrub["work"]:
            return
        scrub["token"] += 1
        scrub["work"] = work
        scrub["grab_key"] = None
        scrub["busy"] = False
        scrub["pending"] = False
        if not work:
            set_still(src_l, "src", None, "（无预览）")
            set_still(out_l, "out", None, "（无预览）")
            clock_l.configure(text="")
            scale.configure(to=1)
            t_var.set(0)
            rebuild_script_list("")
            show_script("")
            scrub["concat_stamp"] = None
            return
        p = paths_of(work)
        src = source_file(work)
        concat04 = p["concat04"]
        scrub["dur04"] = probe_duration(concat04) if concat04.is_file() else 0.0
        scrub["dur_src"] = probe_duration(src) if src else 0.0
        scrub["concat_stamp"] = file_stamp(concat04)
        scrub["tl"] = concat_timeline(work)
        dur = scrub["dur04"] or float(scrub["tl"].get("clips_total") or 0) + float(scrub["tl"].get("end_card") or 0)
        scale.configure(to=max(0.1, dur))
        scale.configure(command=lambda *_a: None)
        t_var.set(min(1.2, max(0.0, dur * 0.5 if dur < 1.2 else 1.2)))
        scale.configure(command=request_grab)
        update_clock()
        rebuild_script_list(work)
        follow_script_from_scrub(force=True)
        start_grab()

    scale.configure(command=request_grab)
    rebuilding = {"on": False}

    def on_select(_e=None) -> None:
        if rebuilding["on"]:
            return
        load_compare(one_work())

    tree.bind("<<TreeviewSelect>>", on_select)

    def update_progress(work: str, s: dict) -> None:
        if not work:
            progress_l.configure(text="改稿进度 —")
            return
        row = next((r for r in s["rows"] if r["work"] == work), None)
        reason = (row or {}).get("reason") or ""
        bits = [reason] if reason else []
        if s.get("kind") in ("revise", "rewrite") and s.get("work") == work and s.get("alive"):
            st = str(s.get("stage") or "")
            if st and st not in bits:
                bits.append(st)
        tails: list[str] = []
        for log_name in ("studio-revise.log", "studio-rewrite.log"):
            for ln in tail(ROOT / "logs" / log_name, 2):
                tails.append(ln.strip())
        agent = scratch_dir(work) / "write-agent.log"
        if agent.is_file():
            try:
                tails.extend(
                    ln.strip() for ln in agent.read_text(encoding="utf-8", errors="replace").splitlines()[-2:] if ln.strip()
                )
            except OSError:
                pass
        extra = "  |  ".join(tails)[:280]
        head = "  ·  ".join(b for b in bits if b) or "—"
        progress_l.configure(text=f"改稿进度  {head}" + (f"\n{extra}" if extra else ""))

    def maybe_refresh_script(work: str) -> None:
        if not work:
            return
        rel = str(script_state.get("rel") or "")
        dest = work_dir(work)
        path = dest / rel.replace("\\", "/") if rel else None
        mtime = path.stat().st_mtime if path and path.is_file() else None
        rp = rerun_path(work)
        rm = rp.stat().st_mtime if rp.is_file() else None
        stat = script_diff_stat(work)
        changed = (
            mtime != script_state.get("mtime")
            or stat != script_state.get("stat")
            or rm != script_state.get("rerun_mtime")
        )
        script_state["rerun_mtime"] = rm
        on_scripts = False
        try:
            on_scripts = nb.index("current") == nb.index(scripts)
        except tk.TclError:
            pass
        if changed and on_scripts:
            refresh_scripts(force=True)

    def on_script_tab(_e=None) -> None:
        persist_layout_soon()
        try:
            if nb.index("current") == nb.index(scripts):
                apply_script_sash()
                refresh_scripts(force=True)
            else:
                script_state["pinned"] = False
                follow_script_from_scrub(force=True)
        except tk.TclError:
            pass

    nb.bind("<<NotebookTabChanged>>", on_script_tab)

    def refresh() -> None:
        s = snapshot()
        mood_l.configure(text=f"{s['mood']}  ·  {s['headline']}")
        lg = s["lights"]
        lights_l.configure(
            text=(
                f"cookie {'亮' if lg['cookie'] else '灭'}   "
                f"网络 {'亮' if lg.get('net') else '灭'}   "
                f"API key {'亮' if lg['key'] else '灭'}   "
                f"Comfy {'亮' if lg['comfy'] else '灭'}"
            )
        )
        p = s.get("progress") or {}
        busy_job = bool(p.get("busy") or s.get("busy"))
        mode = p.get("mode") or "determinate"
        pct = int(p.get("pct") or 0)
        label = str(p.get("label") or ("运行中" if busy_job else "空闲"))
        if not busy_job:
            local_lock["on"] = False
            mode = "determinate"
            pct = 0
            label = "空闲"
        if mode == "indeterminate":
            if prog_ui["mode"] != "indeterminate":
                prog_bar.configure(mode="indeterminate")
                prog_bar.start(12)
                prog_ui["mode"] = "indeterminate"
            prog_txt.configure(text=f"进度  {label}")
        else:
            if prog_ui["mode"] == "indeterminate":
                prog_bar.stop()
            prog_bar.configure(mode="determinate")
            prog_bar["value"] = pct
            prog_ui["mode"] = "determinate"
            prog_txt.configure(text=f"进度  {pct}%  {label}" if busy_job else "进度  空闲")
        set_job_locked(snapshot_busy=s.get("busy") or "")
        bits = [
            f"阶段 {s['stage']}",
            f"kind {s['kind'] or '—'}",
            f"总控 pid {s['owner'] or '—'}{' 活着' if s['alive'] else ' 已停'}",
            f"续跑 {s['resume']} 次",
            f"GPU {s['gpu']}",
            f"看门狗 {s['watch']}",
        ]
        meta_l.configure(text="   ·   ".join(bits))
        selected_names = [tree.item(i, "values")[0] for i in tree.selection() if tree.item(i, "values")]
        rebuilding["on"] = True
        try:
            tree.delete(*tree.get_children())
            focus = ""
            restore = []
            for row in s["rows"]:
                tag = STAGE_TAG.get(row["stage"], "")
                iid = tree.insert("", "end", values=(row["work"], row["stage"]),
                                  tags=(tag,) if tag else ())
                if row["work"] in selected_names:
                    restore.append(iid)
                if row["current"]:
                    focus = iid
            if restore:
                tree.selection_set(restore)
                tree.see(restore[0])
            elif focus:
                tree.selection_set(focus)
                tree.see(focus)
        finally:
            rebuilding["on"] = False
        log_l.configure(state="normal")
        log_l.delete("1.0", "end")
        log_l.insert("end", "\n".join(s["log"]) or "（还没有日志）")
        log_l.configure(state="disabled")
        clock.configure(text=f"刷新 {s['now']}")
        work = one_work() or s["work"]
        row = next((r for r in s["rows"] if r["work"] == work), None)
        reason = (row or {}).get("reason") or ""
        reason_l.configure(text=reason or "—")
        update_progress(work, s)
        if work != scrub["work"]:
            load_compare(work)
        else:
            maybe_refresh_stills(work)
            maybe_refresh_script(work)
        root.after(2000, refresh)

    def on_close() -> None:
        persist_layout()
        try:
            GUI_LOCK.unlink(missing_ok=True)
        except OSError:
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after_idle(apply_layout)
    root.after(250, apply_layout)
    refresh()
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--detach", action="store_true", help="拉起窗口后立刻返回")
    args = p.parse_args(argv)
    if args.detach:
        return spawn()
    return ui()


if __name__ == "__main__":
    raise SystemExit(main())
