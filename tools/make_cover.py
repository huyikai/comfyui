#!/usr/bin/env python3
"""用成片静帧 + 品牌底图拼 3:4 封面。不走对话、不调用 GenerateImage。

    python tools/make_cover.py --work 人间隙/03-执念 --video 成片.mp4
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from studio.jobs import install_hidden_popen

    install_hidden_popen()
except Exception:
    pass
from scratch import scratch_dir  # noqa: E402

SCRIPT_ROOT = Path(r"D:\develop\video-script")
SIZE = (1080, 1440)
FONTS = [
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
]


def title_of(work: str) -> str:
    name = work.replace("\\", "/").strip("/").split("/")[-1]
    head, _, tail = name.partition("-")
    if head.isdigit() and tail:
        return tail
    return name


def account_of(work: str) -> str:
    return work.replace("\\", "/").strip("/").split("/")[0]


def duration_of(src: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
        capture_output=True,
        text=True,
    )
    return float(out.stdout.strip())


def grab(src: Path, t: float, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src),
         "-frames:v", "1", "-q:v", "3", str(dest)],
        capture_output=True,
    )
    return dest.exists() and dest.stat().st_size > 1000


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONTS:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size, index=0)
            except OSError:
                continue
    raise SystemExit("找不到中文字体（msyhbd / msyh / simhei）")


def cover_fit(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    tw, th = size
    scale = max(tw / im.width, th / im.height)
    im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.Resampling.LANCZOS)
    left = max(0, (im.width - tw) // 2)
    top = max(0, (im.height - th) // 2)
    return im.crop((left, top, left + tw, top + th))


def portrait_crop(im: Image.Image) -> Image.Image:
    """16:9 帧取偏右的 3:4，缝边人物多半在画面中部偏右。"""
    w, h = im.size
    target = h * 3 / 4
    cw = min(w, int(target))
    left = min(max(int(w * 0.38), 0), w - cw)
    return im.crop((left, 0, left + cw, h))


def extract_stills(video: Path, work: str, n: int = 3) -> list[Path]:
    total = duration_of(video)
    usable = max(1.0, total - 6.0)
    fracs = [0.12, 0.38, 0.68][:n]
    out = scratch_dir(work, "qc/cover")
    paths = []
    for i, frac in enumerate(fracs):
        dest = out / f"auto-{i}.jpg"
        t = round(usable * frac, 2)
        if grab(video, t, dest):
            paths.append(dest)
    if len(paths) < 2:
        raise SystemExit(f"成片抽不出静帧：{video}")
    return paths


def compose(bg: Image.Image, stills: list[Image.Image], title: str) -> Image.Image:
    canvas = cover_fit(bg.convert("RGB"), SIZE)
    canvas = ImageEnhance.Brightness(canvas).enhance(0.55)
    canvas = canvas.filter(ImageFilter.GaussianBlur(radius=1.2))
    w, h = SIZE
    gap_x0 = int(w * 0.62)
    gap_x1 = int(w * 0.94)
    gap_w = gap_x1 - gap_x0
    pad = 8
    slot_h = (h - pad * (len(stills) + 1)) // max(1, len(stills))
    y = pad
    for shot in stills:
        crop = cover_fit(portrait_crop(shot.convert("RGB")), (gap_w, slot_h))
        canvas.paste(crop, (gap_x0, y))
        y += slot_h + pad

    draw = ImageDraw.Draw(canvas)
    chars = list(title)
    font_size = 210 if len(chars) <= 2 else max(96, int(280 / len(chars)))
    font = load_font(font_size)
    x = int(w * 0.08)
    y = int(h * 0.18)
    for ch in chars:
        bbox = font.getbbox(ch)
        ch_h = bbox[3] - bbox[1]
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (0, 0)):
            fill = (0, 0, 0) if dx or dy else (255, 255, 255)
            draw.text((x + dx, y + dy), ch, font=font, fill=fill)
        y += ch_h + int(font_size * 0.12)
    return canvas


def brand_bg(work: str) -> Image.Image:
    brand = SCRIPT_ROOT / account_of(work) / "品牌"
    for name in ("头像.png", "主页背景.png"):
        path = brand / name
        if path.is_file():
            return Image.open(path)
    return Image.new("RGB", SIZE, (12, 12, 16))


def default_out(work: str) -> Path:
    return SCRIPT_ROOT / work.replace("\\", "/") / "封面.png"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True)
    p.add_argument("--video", type=Path, required=True)
    p.add_argument("--title", default="")
    p.add_argument("--out", type=Path)
    p.add_argument("--force", action="store_true")
    args = p.parse_args(argv)

    dest = (args.out or default_out(args.work)).expanduser().resolve()
    if dest.exists() and not args.force:
        print(f"[COVER] 已有 {dest}，跳过（--force 才覆盖）")
        return 0
    video = args.video.expanduser().resolve()
    if not video.is_file():
        raise SystemExit(f"找不到成片：{video}")

    still_paths = extract_stills(video, args.work)
    stills = [Image.open(p) for p in still_paths]
    cover = compose(brand_bg(args.work), stills, args.title or title_of(args.work))
    dest.parent.mkdir(parents=True, exist_ok=True)
    cover.save(dest, "PNG")
    for im in stills:
        im.close()
    print(f"[COVER] wrote {dest} ({dest.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
