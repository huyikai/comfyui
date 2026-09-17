"""把本地「工作流大全」合集里的工作流导入本仓库。

源目录（默认 ``E:\\工作流大全``）是各教程课包的原始存放地，混有模型、素材、
插件等大文件，本脚本只挑轻量内容进版本库，原目录原地不动——ComfyUI 的符号链接
和 ``extra_model_paths.yaml`` 还指着它。

导入规则：

- ``*.json``：解析并校验为 ComfyUI 工作流（UI 格式带 nodes/links，或 API 格式
  全是 class_type 节点）才复制；tokenizer/package.json 之类自动排除。
- 文件名为 ``介绍.md``：随所在课包一起复制（工作流的说明书）。
- ``00-目录/``：整套目录索引（_index.yaml、总表、按功能、按模型）。
- 其余（模型、素材、插件、zip、飞书文档）一律不进。

幂等：目标文件内容一致时跳过，重复执行只做增量。用法：

    python import_workflows.py [源目录]
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
DEST_ROOT = REPO_ROOT / "workflows" / "工作流大全"
DEFAULT_SOURCE = Path(r"E:\工作流大全")
MAX_FILE_BYTES = 50 * 1024 * 1024  # 单文件保险丝：工作流 JSON 不该超过这个数


def is_comfyui_workflow(data) -> bool:
    if not isinstance(data, dict):
        return False
    if isinstance(data.get("nodes"), list) and ("links" in data or "version" in data):
        return True
    values = [v for v in data.values() if isinstance(v, dict)]
    if values and len(values) == len(data) and all(
        isinstance(v.get("class_type"), str) for v in values
    ):
        return True
    return False


def iter_candidates(source: Path):
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        if path.suffix.lower() == ".json":
            yield path, rel, "json"
        elif path.name == "介绍.md":
            yield path, rel, "intro"
        elif rel.parts[0] == "00-目录":
            yield path, rel, "index"


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SOURCE
    if not source.is_dir():
        print(f"源目录不存在：{source}")
        return 1

    copied = updated = unchanged = 0
    not_workflow = 0
    for src, rel, kind in iter_candidates(source):
        if src.stat().st_size > MAX_FILE_BYTES:
            print(f"跳过超限文件：{rel}")
            continue
        raw = src.read_bytes()
        if kind == "json":
            try:
                data = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                not_workflow += 1
                continue
            if not is_comfyui_workflow(data):
                not_workflow += 1
                continue

        dest = DEST_ROOT / rel
        existed = dest.is_file()
        if existed and dest.read_bytes() == raw:
            unchanged += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        if existed:
            updated += 1
        else:
            copied += 1

    print(f"新增 {copied}，更新 {updated}，未变化 {unchanged}，非工作流 JSON 排除 {not_workflow}")
    print(f"目标目录：{DEST_ROOT}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
