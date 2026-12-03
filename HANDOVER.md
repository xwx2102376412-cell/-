# HANDOVER.md — Video-to-Obsidian S0 交接与 S1 实施指南

## 1. 当前阶段状态（S0 已完成）

- **当前完成阶段**：`S0`（环境检测与项目初始化）
- **项目部署路径**：`E:\Video-to-Obsidian`（独立本地 Git 仓库 + Python 3.12.6 `.venv`）
- **正式知识库路径**：`E:\Obsidian-Knowledge-Vault`（10 个标准分类目录 + 5 份 UTF-8 说明与基础模板）
- **目录选址原因记录**：任务书原建议 `D:` 盘实测仅剩 `53.91 GB`，经用户拍板确认迁移至空间最充裕的固定本地磁盘 `E:` 盘（剩余 `401.81 GB`），初始化前两个目录均不存在，零文件覆盖。

---

## 2. S0 已完成与已验证事项清单

1. **真实软硬件与网络探测**：通过 `scripts/check_environment.ps1` 实测并生成脱敏报告 `docs/S0_ENVIRONMENT_REPORT.md` 与 `docs/S0_ENVIRONMENT_REPORT.json`。
2. **独立 Python 环境与基础工具验证**：
   - `.venv` 基于本机已有兼容版本 `Python 3.12.6` 建立，已安装并锁定 `pytest==9.2.0`（完整依赖快照见 `requirements.txt`）。
   - 本机已有 `FFmpeg 9.0.2` 与 `FFprobe 9.0.2`，已通过真实短音视频合成、探测、16kHz 单声道 WAV 提取与 JPEG 关键帧抽取测试。
3. **配置与安全底座**：
   - 建立 `config/settings.example.toml`（入库模板）与 `config/settings.toml`（本地私有配置，已由 `.gitignore` 忽略），默认关闭文件监听（`watch_enabled = false`）、禁止未授权云端上传、禁止读取浏览器 Cookie、禁止自动删除原视频、禁止覆盖已有笔记。
   - 实现 `src/config.py` 与 `src/paths.py`（拦截 `..` 路径穿越、绝对路径注入、跨盘符路径及指向 Vault 外的符号链接/NTFS 目录联接）。
   - 在 `AGENTS.md` 固化不可信媒体隔离、凭据脱敏与证据分级红线。
4. **上游第三方 Skill 审查**：对 `Paldom/video-to-skill`（Commit `576f5ea880f965091be26320065dd732ea483e50`，MIT 协议）完成静态审计，输出 `docs/S0_SKILL_COMPATIBILITY_REPORT.md`。
5. **Whisper 部署策略**：结合 `RTX 3050 Ti (4GB VRAM)` + `Ryzen 7 5800H` + `16GB RAM` 实测家底制定 GPU `int8_float16` 首选 + CPU `int8` 强制兜底方案（详见 `docs/ARCHITECTURE.md` 第 3 节）。

---

## 3. 待用户手动确认事项（图形界面操作）

- **[待确认] 在 Obsidian 中首次打开正式知识库**：
  - 为遵守“不未经授权修改 Obsidian 全局配置”原则，S0 未直接改动 `%APPDATA%\Obsidian\obsidian.json`。
  - 请打开 Obsidian 桌面端 → 左下角「管理仓库」→「打开本地仓库」→ 选择 `E:\Obsidian-Knowledge-Vault` 完成首次图形界面挂载确认。

---

## 4. S0 未安装的非关键组件及 S1 实施计划

根据 S0 任务规范，以下组件在 S0 仅记录状态与可复现安装方案，留待进入 S1 获批后执行：

| 组件 | S0 当前状态 | S1 推荐安装与集成方案 |
| :--- | :--- | :--- |
| **`faster-whisper`** | 未安装（S0 禁下大模型） | 在项目 `.venv` 执行：`.\.venv\Scripts\python.exe -m pip install faster-whisper`；模型缓存固定指向 `data/models/`。 |
| **CUDA 12 运行库（可选加速）** | 驱动已支持 CUDA 12.6，系统未装 Toolkit | 无需装系统级 CUDA Toolkit；S1 在 `.venv` 内安装 `nvidia-cublas-cu12 nvidia-cudnn-cu12` 并用 `os.add_dll_directory()` 注入，同时保留 CPU `int8` 自动降级，确保 CUDA 非强制依赖。 |
| **`yt-dlp`** | 未安装 | S1 在项目 `.venv` 执行：`.\.venv\Scripts\python.exe -m pip install "yt-dlp[default]"`，并复用本机已安装的 `Node.js v24.12.0` 作为 JS 运行时；**严禁启用 `--cookies-from-browser`**。 |
| **`Tesseract OCR`（含中文包）** | 未安装 | S1 可选增强项：通过官方源 `winget install UB-Mannheim.TesseractOCR` 安装并补充 `chi_sim.traineddata`，调用时显式传入 `-l chi_sim+eng`；未安装时保持优雅降级。 |

---

## 5. 进入 S1 后的建议推进顺序

1. **S1.1 依赖安装与中文 ASR 基准实测**：按 `docs/ARCHITECTURE.md` 第 3.5 节跑完 3 段中文样本基准测试，实测验证 `large-v3-turbo` (`cuda/int8_float16` vs `cpu/int8`) 的真实 RTF、显存峰值与中文 CER，固化默认模型配置。
2. **S1.2 Windows 媒体预处理适配层**：基于 `docs/S0_SKILL_COMPATIBILITY_REPORT.md` 修复 UTF-8 编码、POSIX 相对帧路径、中文滚动字幕去重与安全参数过滤，封装本地转写与场景关键帧 CLI，并挂载至 `.agents/skills/`。
3. **S1.3 审核门禁、去重与受控入库闭环**：打通 `inbox/URL -> workspace -> review -> Vault` 全链路，落实凭据自动 `<REDACTED>` 扫描、提示词注入拦截与 SHA-256 去重归档。
