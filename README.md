# comfyui

本地 ComfyUI 工作区：用一套 ComfyUI 跑多家模型（MiniMax H3、Z-Image、SCAIL、ACE-Step 等）的视频 / 图像 / 音乐工作流。仓库收自研工作流、启动脚本、模型下载器，外加一套外部教程工作流合集。

> 2026-09 由 `comfyui-minimax-h3` 更名而来。最初只为 MiniMax H3 而建，后来陆续加入别的模型，名字就泛化了；GitHub 会把旧地址重定向到新地址。

## 仓库里有什么

| 路径 | 说明 |
| --- | --- |
| `workflows/` | 自研工作流（见下表） |
| `workflows/工作流大全/` | 外部教程工作流合集：664 个 JSON + 各课包 `介绍.md` + 总目录索引 |
| `download_models.py` | 断点续传下载官方剪枝 INT8 权重；国内自动走 Hugging Face 镜像 |
| `import_workflows.py` | 把本地「工作流大全」合集增量同步进 `workflows/工作流大全/` |
| `start.ps1` | Windows 启动脚本：检查权重后用 SageAttention 拉起 ComfyUI |
| `patches/` | ComfyUI Windows logger 补丁（`start.ps1` 启动时自动重放） |

本仓库**不包含** ComfyUI 源码、Python 虚拟环境和模型权重。这些体积大、会过期，需要在本机另行准备。

## 快速开始

在仓库根目录执行（下面假设目录名就是克隆下来的 `comfyui`）：

```powershell
git clone https://github.com/huyikai/comfyui.git
cd comfyui

git clone https://github.com/comfyanonymous/ComfyUI.git

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu130
.\.venv\Scripts\python.exe -m pip install -r ComfyUI\requirements.txt
.\.venv\Scripts\python.exe -m pip install sageattention

.\.venv\Scripts\python.exe download_models.py
.\start.ps1
```

浏览器打开 ComfyUI 后，导入 `workflows/` 里的 JSON。

若还要参考生视频（Ref2VA），再下一份扩散模型（大约再加 20GB）：

```powershell
.\.venv\Scripts\python.exe download_models.py --ref2va
```

文生 / 图生 Turbo 还需要加速 LoRA（约 0.7GB）和自定义节点（`start.ps1` 会在缺节点时自动克隆）：

```powershell
.\.venv\Scripts\python.exe download_models.py --turbo
```

`download_models.py` 会先请求 Hugging Face 官方，失败则改走 `hf-mirror.com`。已存在且大于 1MB 的文件会跳过，支持断点续传。

## 实测环境

在以下环境跑通过文生视频与文生图：

- Windows 10 / 11
- Python 3.12
- NVIDIA GPU（实测 RTX 5070 Ti 16GB + 约 32GB 内存；此前也在 8GB 显存上跑通过）
- PyTorch `2.13.0+cu130`
- 较新的 [ComfyUI](https://github.com/comfyanonymous/ComfyUI)（H3 工作流需带 MiniMax H3 节点的版本）
- SageAttention（`start.ps1` 会加上 `--use-sage-attention`）

显存紧张时：H3 视频先用 `video_minimax_h3_t2v_8gb.json` 或 Turbo 工作流（6 步，`low_vram` 已打开）；图像用 `z_image_turbo_8step.json`。

## 自研工作流

| 文件 | 用途 | 需要的扩散模型 |
| --- | --- | --- |
| `video_minimax_h3_t2v.json` | H3 文生视频 | FL2VA |
| `video_minimax_h3_t2v_8gb.json` | H3 文生视频（8GB 显存） | FL2VA |
| `video_minimax_h3_t2v_turbo.json` | H3 文生视频 + Turbo LoRA（默认 6 步） | FL2VA + Turbo LoRA |
| `video_minimax_h3_i2v.json` | H3 图生视频（首帧） | FL2VA |
| `video_minimax_h3_i2v_easycache.json` | H3 图生视频 + EasyCache | FL2VA |
| `video_minimax_h3_i2v_turbo.json` | H3 图生视频 + Turbo LoRA（默认 6 步） | FL2VA + Turbo LoRA |
| `video_minimax_h3_flf.json` | H3 首尾帧生视频 | FL2VA |
| `video_minimax_h3_r2v.json` | H3 参考生视频（图 / 视频 / 音频） | Ref2VA |
| `video_minimax_h3_r2v_video.json` | H3 参考生视频（偏视频参考） | Ref2VA |
| `MinimaxH3长视频动作迁移人物替换+长视频数字人工作流 .json` | H3 长视频：动作迁移、人物替换、数字人 | FL2VA + 长视频节点包 |
| `scail_gguf_test.json` / `scail_gguf_test_api.json` | SCAIL 动作迁移 GGUF 量化测试（`_api` 版可直接提交 `/prompt`） | SCAIL GGUF 权重 |
| `z_image_turbo_8step.json` / `_api.json` | Z-Image Turbo 文生图（8 步，`_api` 版可直接提交 `/prompt`） | `z_image_turbo_bf16.safetensors` |

FL2VA 和 Ref2VA 不能混用。默认下载的是 FL2VA，覆盖文生、图生、首尾帧。

带 `_api` 后缀的是 API 格式（节点图已在 UI 格式版本里调好），适合脚本直接 POST 到 `/prompt`，比如重命名目录后做冒烟测试。

## 模型文件

H3 权重来自 [Comfy-Org/MiniMax-H3](https://huggingface.co/Comfy-Org/MiniMax-H3)，下载后放到 `ComfyUI/models/`：

```
ComfyUI/models/
├── vae/
│   ├── minimax_h3_video_vae_fp16.safetensors
│   └── minimax_h3_audio_vae_fp32.safetensors
├── text_encoders/
│   └── qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors
├── loras/
│   └── minimax_h3_turbo_v4_step600_ema.safetensors   # 可选，--turbo
└── diffusion_models/
    ├── minimax_h3_fl2va_pruned_int8_convrot.safetensors
    └── minimax_h3_ref2va_pruned_int8_convrot.safetensors   # 可选，--ref2va
```

本地开源的是 H3-Base（默认短边约 768p）。官方 2K 后处理没有开源，所以本地成片不等于官网 2K。

本机另有一部分模型（Z-Image、SCAIL 相关的编码器 / 检测器等）没有复制进 `ComfyUI/models/`，而是通过符号链接和 `ComfyUI/extra_model_paths.yaml` 指向 `E:\工作流大全` 的原位文件。这是本机的盘位安排，换机器时按工作流的模型名自备。

## 工作流大全

`workflows/工作流大全/` 收录自本地 `E:\工作流大全` 教程合集（约 180 个课包，FLUX、Wan2.x、Qwen-Image、LTX、SCAIL、MiniMax H3 等）：

- **收什么**：内容校验过的 ComfyUI 工作流 JSON（UI / API 两种格式共 664 个）、每个课包的 `介绍.md`（用文件名说明各 JSON 能做什么、要哪些节点和模型）、`00-目录/` 总索引（总表、按功能、按模型）。
- **不收什么**：模型权重、素材、插件包、zip、飞书文档——仍留在 E 盘原位；ComfyUI 要用的模型靠符号链接和 `extra_model_paths.yaml` 指过去。
- 目录名保留原课包名（即教程标题），按教程名搜目录即可找到对应工作流。
- **同步**：E 盘合集更新后跑 `python import_workflows.py`，做增量同步（内容一致不重写）。

## 相关链接

- [MiniMax H3 介绍](https://www.minimax.io/blog/minimax-h3)
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI)
- [ComfyUI MiniMax H3 节点](https://github.com/Comfy-Org/ComfyUI/pull/15224)
- [Hugging Face 权重](https://huggingface.co/Comfy-Org/MiniMax-H3)

## 2026-12-01 整理后的运行方式

- **模型库独立**：所有权重在 `D:\develop\models`，通过 `ComfyUI/extra_model_paths.yaml`（参考副本在 `config/`）读取；本仓库的 `ComfyUI/models` 保持为空
- **服务化**：`start.ps1` 带 `--listen 0.0.0.0`，由计划任务 `ComfyUI` 开机后 1 分钟启动（无需登录）；防火墙只放行 EasyTier（10.144.0.0/16）和 WSL（172.16.0.0/12）网段
- **缓存不上 C 盘**：`HF_HOME` / `TORCH_HOME` / `PIP_CACHE_DIR` 指向 `D:\develop\cache`
- **可复现**：`locks/` 记录 ComfyUI commit、11 个自定义节点（2 个 git 的 commit + 9 个压缩包安装的版本号）、`requirements.lock`、Python/torch 版本；`bootstrap.ps1` 可从零重建（尚未端到端实测）
- 配套：dramaclaw 的接入补丁与适配层在独立仓库 `dramaclaw-local`

## 2026-12-02 升级到 ComfyUI v0.46.0

- **生产版本**：ComfyUI 升至 `v0.46.0`（`a277b5b`），原生支持 `MiniMax-H3-Image`（2K/4K 与多参考图编辑）
- **编码修复**：`start.ps1` 增加 `PYTHONUTF8=1`，避免中文 Windows 下自定义节点读取 UTF-8 JSON 报 `gbk` 解码错误
- **自定义节点约定**：`ComfyUI/custom_nodes/` 下统一为真实目录（不再使用指向外部盘的软链接），11 个节点包已更新锁表并零报错验收
