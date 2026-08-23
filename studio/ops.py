"""总控和改稿共用的合 0.4 / precheck / 预览帧。只 CLI 调渲染。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from studio.defaults import load as load_defaults
from studio.paths import CREATE_NO_WINDOW, PYTHON, RENDER, ROOT, SCRIPT_ROOT, STUDIO_LOG, paths_of, work_dir
from studio.state import write_pipe
from studio.jobs import hidden_kwargs, log

from event_chain import SOURCE_SPAN  # noqa: E402
from scratch import scratch_dir  # noqa: E402

CLIP_DUR = re.compile(r"时长：\s*`?\s*([0-9]+(?:\.[0-9]+)?)\s*s")

PIPE_LOG = ROOT / "logs" / "run_pipeline.log"
_FF_FLAGS = {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def plog(msg: str) -> None:
    log(msg, PIPE_LOG)
    log(msg, STUDIO_LOG)


def run(cmd: list[str], cwd: Path | None = None) -> int:
    plog("[PIPE] " + " ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=str(cwd or ROOT), stdin=subprocess.DEVNULL, **hidden_kwargs())
    plog(f"[PIPE] exit={r.returncode}")
    return r.returncode


def hb_model(hb) -> str:
    return getattr(hb, "model", None) or load_defaults()["model"]


def precheck_until_pass(work: str, hb, rounds: int = 3) -> bool:
    pre_log = scratch_dir(work) / "precheck.log"
    for attempt in range(1, rounds + 1):
        with pre_log.open("w", encoding="utf-8") as out:
            r = subprocess.run(
                [str(PYTHON), "-u", str(ROOT / "tools" / "precheck.py"), "--work", work],
                cwd=str(ROOT),
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                **hidden_kwargs(),
            )
        plog(f"[PIPE] precheck attempt={attempt} exit={r.returncode}")
        if r.returncode == 0:
            return True
        write_pipe(stage=f"修 precheck 第{attempt}次")
        hb.stage(f"修 precheck 第{attempt}次")
        run(
            [
                str(PYTHON), "-u", str(ROOT / "tools" / "write_scripts_agent.py"),
                "--work", work, "--fix-precheck", str(pre_log),
                "--model", hb_model(hb),
            ]
        )
    return False


def grab_preview(work: str) -> Path | None:
    video = paths_of(work)["concat04"]
    if not video.is_file():
        return None
    out = scratch_dir(work, "qc") / "preview.jpg"
    return grab_frame(video, 1.2, out)


def source_file(work: str) -> Path | None:
    p = paths_of(work)["source"]
    if p.is_file():
        return p
    dest = work_dir(work)
    found = next(iter(sorted(dest.glob("原片.*"))), None)
    return found if found and found.is_file() else None


def probe_duration(video: Path) -> float:
    if not video.is_file():
        return 0.0
    r = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(video),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_FF_FLAGS,
    )
    try:
        return max(0.0, float((r.stdout or "").strip()))
    except ValueError:
        return 0.0


def grab_frame(video: Path, t: float, out: Path, width: int = 0) -> Path | None:
    if not video.is_file():
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        vm = video.stat()
        if out.is_file() and out.stat().st_size > 1000 and out.stat().st_mtime >= vm.st_mtime:
            return out
    except OSError:
        pass
    ss = max(0.0, float(t))
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-y", "-ss", f"{ss:.3f}", "-i", str(video), "-an",
        "-frames:v", "1", "-q:v", "5",
    ]
    if width > 0:
        cmd += ["-vf", f"scale={int(width)}:-2"]
    cmd.append(str(out))
    r = subprocess.run(cmd, capture_output=True, **_FF_FLAGS)
    return out if r.returncode == 0 and out.is_file() and out.stat().st_size > 500 else None


def fmt_clock(t: float | None) -> str:
    if t is None:
        return "—"
    t = max(0.0, float(t))
    m = int(t // 60)
    s = t - 60 * m
    return f"{m}:{s:05.2f}"


def _end_card_sec(work: str) -> float:
    ov = work_dir(work) / "00-overview.md"
    if not ov.is_file():
        return 0.0
    text = ov.read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r"片尾字卡", text):
        lines = 0
        seen_quote = False
        for raw in text[m.end() :].splitlines():
            s = raw.strip()
            if not s:
                if seen_quote:
                    break
                continue
            if s.startswith(">"):
                if s.lstrip(">").strip():
                    lines += 1
                    seen_quote = True
                continue
            if seen_quote:
                break
            if s.startswith("#") or s.startswith("|") or len(s) > 80:
                break
        if lines:
            return 3.6 if lines >= 2 else 1.2
    return 0.0


def concat_timeline(work: str) -> dict:
    dest = work_dir(work)
    clips: list[dict] = []
    offset = 0.0
    aligned = True
    if dest.is_dir():
        for path in sorted(dest.rglob("clip-*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            dm = CLIP_DUR.search(text)
            if not dm:
                continue
            dur = float(dm.group(1))
            sm = SOURCE_SPAN.search(text)
            src0 = src1 = None
            if sm:
                src0, src1 = float(sm.group(1)), float(sm.group(2))
            else:
                aligned = False
            rel = str(path.relative_to(dest)).replace("\\", "/")
            clips.append(
                {
                    "id": rel.replace(".md", ""),
                    "dur": dur,
                    "concat0": offset,
                    "concat1": offset + dur,
                    "src0": src0,
                    "src1": src1,
                }
            )
            offset += dur
    return {
        "clips": clips,
        "clips_total": offset,
        "end_card": _end_card_sec(work),
        "aligned": aligned and bool(clips),
    }


def map_concat_time(tl: dict, t: float) -> dict:
    t = max(0.0, float(t))
    clips: list[dict] = tl.get("clips") or []
    total = float(tl.get("clips_total") or 0)
    if clips:
        for c in clips:
            if t < c["concat1"] - 1e-4:
                local = min(max(0.0, t - c["concat0"]), max(0.0, c["dur"] - 0.04))
                if c.get("src0") is not None:
                    src_t = float(c["src0"]) + local
                    if c.get("src1") is not None:
                        src_t = min(src_t, max(0.0, float(c["src1"]) - 0.04))
                    return {
                        "kind": "clip",
                        "clip": c["id"],
                        "src_t": src_t,
                        "aligned": True,
                    }
                return {
                    "kind": "clip",
                    "clip": c["id"],
                    "src_t": t,
                    "aligned": False,
                }
        if t >= total - 1e-3:
            return {"kind": "end", "clip": "片尾", "src_t": None, "aligned": True}
    return {"kind": "unknown", "clip": "", "src_t": t, "aligned": False}


def concat_04(work: str, mp: float | None = None) -> int:
    p = paths_of(work)
    p["dir04"].mkdir(parents=True, exist_ok=True)
    megapixels = float(mp if mp is not None else load_defaults().get("megapixels_04") or 0.4)
    return run(
        [
            str(PYTHON), "-u", str(RENDER),
            "--filter", work, "--megapixels", str(megapixels),
            "--output-dir", str(p["dir04"]),
            "--concat-out", str(p["concat04"]),
            "--concat-only", "--no-notify",
        ]
    )


def concat_exists(path: Path, min_bytes: int = 100_000) -> bool:
    return path.is_file() and path.stat().st_size > min_bytes


SEG_DIR = re.compile(r"^\d{2}-")


def wipe_script_segments(work: str) -> None:
    """重写稿前清掉各段 clip，保留发布.md / 原片 / 原封面。"""
    dest = work_dir(work)
    if not dest.is_dir():
        return
    for p in list(dest.iterdir()):
        if p.is_dir() and SEG_DIR.match(p.name):
            shutil.rmtree(p)
        elif p.name == "00-overview.md":
            p.unlink(missing_ok=True)


def fill_rerun_all(work: str) -> list[str]:
    lines = [f"{work}/{c['id']}" for c in concat_timeline(work).get("clips") or []]
    write_rerun(work, lines)
    return lines


def rerun_path(work: str) -> Path:
    return scratch_dir(work) / "rerun.txt"


def read_rerun(work: str) -> list[str]:
    path = rerun_path(work)
    if not path.is_file():
        return []
    out: list[str] = []
    seen: set[str] = set()
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or ln in seen:
            continue
        seen.add(ln)
        out.append(ln)
    return out


def write_rerun(work: str, lines: list[str]) -> None:
    path = rerun_path(work)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    uniq: list[str] = []
    for ln in lines:
        ln = str(ln).strip()
        if not ln or ln.startswith("#") or ln in seen:
            continue
        seen.add(ln)
        uniq.append(ln)
    path.write_text(("\n".join(uniq) + ("\n" if uniq else "")), encoding="utf-8")


def merge_rerun(work: str, extra: list[str]) -> list[str]:
    merged = read_rerun(work)
    seen = set(merged)
    for ln in extra:
        ln = str(ln).strip()
        if not ln or ln.startswith("#") or ln in seen:
            continue
        seen.add(ln)
        merged.append(ln)
    write_rerun(work, merged)
    return merged


def _rerun_key(line: str) -> str:
    return str(line).strip().replace("\\", "/").removesuffix(".md")


def drop_rerun(work: str, done: list[str]) -> list[str]:
    """重渲成功的 clip 从 rerun.txt 拿掉，确认弹窗不再预勾。"""
    gone = {_rerun_key(x) for x in done if str(x).strip()}
    keep = [ln for ln in read_rerun(work) if _rerun_key(ln) not in gone]
    write_rerun(work, keep)
    return keep


def _git(args: list[str]) -> tuple[int, str]:
    env = os.environ.copy()
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    r = subprocess.run(
        [
            "git", "-c", "core.quotepath=false", "-c", "i18n.logoutputencoding=utf-8",
            "-C", str(SCRIPT_ROOT), *args,
        ],
        capture_output=True,
        env=env,
        **_FF_FLAGS,
    )
    out = (r.stdout or b"").decode("utf-8", errors="replace")
    return r.returncode, out


def script_git_path(work: str, rel: str = "") -> str:
    base = work.replace("\\", "/").strip("/")
    if not rel:
        return base
    return f"{base}/{rel.replace('\\', '/').lstrip('/')}"


def script_diff(work: str, rel: str) -> tuple[str | None, str]:
    """相对 HEAD 的 unified diff。成功但无改动 → ('', '')；git 失败 → (None, 原因)。"""
    code, out = _git(["diff", "--", script_git_path(work, rel)])
    if code != 0:
        return None, "没有 git diff"
    return out, ""


def script_diff_stat(work: str) -> str:
    code, out = _git(["diff", "--stat", "--", script_git_path(work)])
    return out if code == 0 else ""


def dirty_script_rels(work: str) -> set[str]:
    code, out = _git(["diff", "--name-only", "--", script_git_path(work)])
    if code != 0:
        return set()
    prefix = script_git_path(work).rstrip("/") + "/"
    rels: set[str] = set()
    for ln in out.splitlines():
        ln = ln.replace("\\", "/").strip()
        if ln.startswith(prefix):
            rels.add(ln[len(prefix) :])
    return rels
