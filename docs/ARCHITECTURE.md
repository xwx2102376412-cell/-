# Video-to-Obsidian 系统架构与 Whisper 部署架构（S1 已落地版）

## 1. 架构总体视图

`Video-to-Obsidian` 采用**单机本地、文件状态流转、证据门禁优先**的模块化架构。系统不依赖微服务、向量数据库（RAG）或 Web 管理后台，所有状态与证据产物均通过受控本地文件系统与 JSON 证据清单可追溯、可恢复、可审计。

> **当前阶段实现边界（S1）**：图中 **实线模块（输入校验 → 字幕/Whisper 转写 → 场景关键帧/可选 OCR → 时间轴对齐 → 本地标准化证据包 `workspace/jobs/<job_id>/`）** 已在 S1 全部实现并通过实测；虚线后续模块（S2 知识提炼、S3 Vault 受控入库、S4 审核更新、S5 自动监听工作流）保持隔离未启用，**S1 对正式 Obsidian Vault 严格零写入**。

```mermaid
flowchart LR
    A["授权输入源: 本地视频路径 / 公开合法URL / inbox/"] --> B["输入与授权校验 (src/video_input.py)"]
    B --> C["三级字幕与本地ASR引擎 (src/transcription.py)"]
    B --> D["场景关键帧与可选OCR (src/keyframes.py)"]
    C --> E["时间轴对齐与状态去重编排 (src/timeline.py)"]
    D --> E
    E --> F["标准化本地证据包 (workspace/jobs/job_id/)"]
    F -. "S2+ (当前未启用)" .-> G["知识提炼与安全审核 (review/)"]
    G -. "S3+ 审核通过" .-> H["Vault边界守卫写入 (src/paths.py -> Vault)"]
```

---

## 2. 模块职责与数据流设计

### 2.1 基础底座模块（S0 + S0-R01/R02 加固）

| 模块 / 脚本 | 核心职责与安全机制 |
| :--- | :--- |
| `src/config.py` | 唯一权威 `tomllib` 配置加载器（`python -m src.config --json`）。强制运行目录位于 `project_root` 内、`vault_path` 与项目/运行目录零重叠、枚举白名单校验，配置损坏绝不静默回退。 |
| `src/paths.py` | 正式 Vault 文件系统守卫。从盘符根逐级拦截祖先/根目录/子路径符号链接与 NTFS Junction 重解析点（兼容短路径展开），拦截 Windows 设备保留名、尾随空格/句点、非法字符与 ADS（`:`），强制 `O_CREAT \| O_EXCL` 独占创建与 `st_nlink > 1` 硬链接保护。 |
| `src/bootstrap_support.py` & `scripts/bootstrap.ps1` | 可重复初始化引擎。在创建任何项目目录或 `.venv` 前预先阻断 `ProjectRoot` 及祖先重解析点（`S0-R02`），按 PEP 440 规范校验 `requirements.txt` 与 `pip check`，并向目标 Vault 非破坏性播撒 5 份通用模板。 |
| `scripts/check_repo_security.py` | 提交前与 CI 安全审计器。基于 NUL 分隔的 `git ls-files --stage -z` 与 `git cat-file --batch` 逐字节扫描 **Git Index 实际暂存区 Blob**（`S0-R01`），并与未暂存工作区告警清晰分离。 |

### 2.2 S1 视频处理引擎模块

| 模块 / 入口 | 核心职责与关键算法 |
| :--- | :--- |
| `src/video_input.py` | **输入校验与元数据探测**：仅允许显式指定路径或 `inbox/`、`workspace/` 内无重解析点的媒体文件（绝不全盘扫描）；流式计算 `SHA-256`；调用 `ffprobe` 校验真实容器音视频流、分辨率、帧率、时长及独立字幕流；提供受控 `yt-dlp` 下载封装（硬编码禁用 `--cookies` / `--cookies-from-browser`，遇登录墙/限流/验证码立即抛出 `SourceBlockedError` 标记 `blocked`）。 |
| `src/transcription.py` | **三级字幕与本地 Whisper 引擎**：按 `1. 人工外挂字幕 -> 2. 原语言内嵌/平台非机翻字幕轨 -> 3. 本地 faster-whisper 转写` 优先级执行，显式过滤机器翻译轨（`auto_translated`）；通过 `threading.Lock` 保证全局单任务串行，转写完毕在 `finally` 中 `del model` + `gc.collect()` 释放显存与主机内存；支持 Windows `.venv` 内 CUDA 12 DLL 动态挂载与 **GPU 异常自动降级 `CPU int8`**；内置无空格中文滚动字幕去重与覆盖率/复读率/时间戳质量门禁（`pass` / `warning` / `fail`）。 |
| `src/keyframes.py` | **自适应关键帧提取与可选 OCR**：预采样评估视频画面动态类型（`static_slide_or_talking_head` vs `slide_or_screen_tutorial` vs `high_motion_video`）；首帧保底 + FFmpeg `select='gt(scene,T)'` + `showinfo` 解析精确 `pts_time` + 最小时间间隔过滤 + 8x8 灰度均值哈希（aHash）汉明距离去重 + 最大无画面间隙自动补帧；支持按指定时间戳与时间片段补充截图；Tesseract OCR（`chi_sim+eng`）缺失时优雅降级并记录 `tesseract_not_installed`。 |
| `src/timeline.py` | **时间轴对齐、证据包封装与去重状态机**：将每张关键帧按归属窗口 `[frame_i.ts, min(frame_{i+1}.ts, frame_i.ts + max_window)]` 与转写片段对齐生成 `timeline.json`，所有图片路径强制校验为包内安全相对路径（`frames/...`）；维护 `data/s1_jobs_index.json`（状态涵盖 `pending`、`processing`、`completed`、`failed`、`blocked`），相同 `SHA-256 + 配置指纹` 自动复用已验证有效证据包，损坏或半成品残留自动隔离清理并重跑。 |
| `src/cli.py` & `.agents/skills/video-to-obsidian/SKILL.md` | **统一 CLI 与项目级 Antigravity Skill**：提供 `python -m src.cli process-video --input/--url` 与 `probe` 子命令，以及标准化 Skill 编排规约。 |

### 2.3 标准化本地证据包结构（`workspace/jobs/<job_id>/`）

```text
workspace/jobs/<job_id>/
├── metadata.json           # 视频元数据、SHA-256、音视频/字幕流信息（路径已脱敏）
├── transcript.json         # 结构化时间戳字幕、来源标识与质量评估详情
├── transcript.srt          # 标准 SubRip 时间轴字幕文件（UTF-8）
├── timeline.json           # 关键帧与口播字幕、可选 OCR 对齐时间轴（含包内安全相对路径）
├── quality_report.json     # 质量门禁报告（eligible_for_s2_knowledge_generation，ready_for_vault_write=false）
├── processing_report.json  # 步骤耗时、Whisper 设备/量化/降级记录、OCR 状态与汇总指标
└── frames/                 # 场景关键帧 JPEG 图像（frame_0001_000000ms.jpg ...）
```

---

## 3. Whisper 本地部署实测架构（S1 基准测试已验证）

详见完整实测报告：[docs/S1_WHISPER_BENCHMARK.md](S1_WHISPER_BENCHMARK.md)。

### 3.1 硬件与运行库实测状态

- **主机硬件**：`AMD Ryzen 7 5800H`（8C/16T），物理内存 `16 GB`（OS 可见 `13.86 GB`，日常空闲内存 `1.20 – 2.50 GB`），独显 `NVIDIA GeForce RTX 3050 Ti Laptop GPU`（`4096 MiB` VRAM，驱动 `561.09`）。
- **免系统级 Toolkit 的 GPU 运行库方案**：在项目独立 `.venv` 中按需安装官方 Wheel（`nvidia-cublas-cu12==12.9.2.10`、`nvidia-cudnn-cu12==9.29.0.40`、`nvidia-cuda-nvrtc-cu12==12.9.86`，记录于可选清单 `requirements-cuda.txt`），由 `src/transcription.py::configure_windows_cuda_dll_paths()` 在进程内局部注册 DLL 目录。**不依赖系统级 CUDA Toolkit（`nvcc`），且在纯 CPU 机器或 GitHub Actions CI 上仅需 `requirements.txt` 即可独立运行 `CPU int8`。**

### 3.2 实测模型选型结论

基于 `29.378s` 含 1688/AI/工程术语的人工核对中文测试音频（113 字参考真值）实测：

| 方案角色 | 模型与 Revision | 推理设备与量化 | 实测 RTF | 峰值显存 | 进程工作集峰值 | 实测中文 CER | 结论 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **S1 默认主力方案** | `Systran/faster-whisper-small` (`536b066...`) | `CUDA` + `int8_float16` | **`0.0821`** (12.18x 实时) | **`428 MiB`** (余量 >3.6 GiB) | `811.23 MB` | **`0.88%`** (1/113) | **正式选用** |
| **强制无 GPU 兜底方案** | `Systran/faster-whisper-small` (`536b066...`) | `CPU` + `int8` (8 线程) | **`0.3620`** (2.76x 实时) | `0 MiB` 增量 | `1286.50 MB` | **`0.88%`** (1/113) | **已验证可用** |
| 候选升级方案（未下载） | `medium` / `large-v3-turbo` | `CUDA` + `int8_float16` | 未测试 | 未测试 | 未测试 | 未测试 | 因 `small` 已达 0.88% CER 且主机空闲内存仅 ~1.2–1.7 GB，按任务书最小充分原则无需升级 |

### 3.3 已落地的资源保护与自动降级机制

1. **简体中文引导词锚定**：通过简体中文标点引导提示词 + `condition_on_previous_text=False` + `vad_filter=True`，有效消除长音频繁简漂移与静音段循环复读幻觉。
2. **单实例互斥锁与即时回收**：模块级 `_WHISPER_LOCK` 阻止并发加载，转写结束后立即释放 CTranslate2 模型对象并触发 `gc.collect()`（实测显存从 `428 MiB` 回落至 `140 MiB`）。
3. **GPU -> CPU INT8 自动无缝回退**：当 CUDA 设备不可用、缺少 `cublas64_12.dll` 或发生显存不足异常时，自动捕获异常、释放上下文并回退至 `CPU int8` 完成转写，同时将精确异常原因写入 `transcript.json` 与 `processing_report.json` 的 `fallback_reason` 字段。
