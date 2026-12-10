# Video-to-Obsidian

本地部署的视频知识库自动化系统（Windows + Google Antigravity + Python + Obsidian）。

通过 Antigravity 直接发送本地视频路径、受支持的公开视频链接，或将视频放入本地授权 `inbox/` 目录，系统在本地自动完成元数据检测、字幕优先级提取、本地 `faster-whisper` 语音转写（支持 GPU 加速与 `CPU int8` 自动回退）、FFmpeg 场景变化关键帧提取、时间轴证据对齐，生成标准化本地视频证据包，并在后续阶段（S2–S5）完成知识提炼、自动审核、去重关联与 Obsidian Vault 安全入库。

> **当前项目阶段：S1（本地视频处理引擎与标准化证据包已完成，等待外部代码审核）**
> - 指定远程代码仓库：[https://github.com/xwx2102376412-cell/-.git](https://github.com/xwx2102376412-cell/-.git)（默认分支：`main`）
> - **S1 阶段边界**：S1 仅输出本地标准化视频证据包（`workspace/jobs/<job_id>/`），**绝不向正式 Obsidian Vault 写入任何文件**，文件夹自动后台监听保持关闭（`watch_enabled = false`）。
> - **严格隐私保护**：任何原始音视频、真实课程字幕与转写产物、关键帧截图、Whisper 模型权重、私人配置与正式 Obsidian Vault 均由 `.gitignore` 与基于 Git Index Blob 的 `scripts/check_repo_security.py` 双重拦截在本地，绝不上传 GitHub。

---

## 1. 核心特性与安全边界

- **模块化最小可用**：纯本地 Python + FFmpeg + `faster-whisper`（CTranslate2）工具链，不引入微服务、向量数据库、Web 管理后台或复杂 RAG。
- **三级字幕与本地语音转写（`src/transcription.py`）**：
  - 严格按 `1. 人工外挂字幕 -> 2. 原语言内嵌/平台非机翻字幕 -> 3. 本地 faster-whisper 转写` 优先级执行，拒绝将机器翻译字幕冒充原语言转写；
  - 默认选用经本机实测的 `Systran/faster-whisper-small`（`CUDA int8_float16` 实测 `RTF = 0.0821`，显存峰值仅 `428 MiB`），当无兼容 GPU 或 CUDA 异常时**自动无缝降级至 `CPU int8`**；
  - 内置无空格中文滚动字幕去重、循环复读幻觉检测、时间戳单调性校验与有效语音覆盖率质量门禁（`pass` / `warning` / `fail`）。
- **自适应场景关键帧与时间轴对齐（`src/keyframes.py` + `src/timeline.py`）**：
  - 自动评估视频动态类型（PPT/软件实操录屏 vs 口播/高动态画面），融合首帧保底、FFmpeg 场景阈值检测、8x8 均值哈希（aHash）相似画面去重与长间隔补帧；
  - 可选集成 Tesseract OCR（`chi_sim+eng`）辅助检索，未安装时自动优雅降级；
  - 输出与时间戳严格对齐的标准化证据包（`metadata.json`、`transcript.json`、`transcript.srt`、`timeline.json`、`quality_report.json`、`processing_report.json`、`frames/`），基于 `SHA-256 + 配置指纹` 自动识别重复任务并复用有效结果。
- **多层文件系统与仓库安全**：
  - `src/config.py` 统一 `tomllib` 解析，禁止运行目录越界或与正式 Vault 重叠；
  - `src/paths.py` 与 `scripts/bootstrap.ps1` 全链路拦截符号链接、NTFS Junction 重解析点、设备保留名、尾随空格/句点、ADS 与硬链接篡改，默认 `O_CREAT | O_EXCL` 独占创建；
  - `src/video_input.py` 与 `src/cli.py` 只读访问授权视频（零修改原片），硬编码拦截 `--cookies-from-browser`，遇平台登录墙或验证码立即报告 `BLOCKED`；
  - `scripts/check_repo_security.py` 直接读取 Git Index 暂存区 Blob（NUL 分隔），阻断敏感凭据、媒体文件或隐私路径入库。

---

## 2. 目录结构

### 项目工作区（`Video-to-Obsidian/`）

```text
Video-to-Obsidian/
├── .agents/
│   └── skills/
│       └── video-to-obsidian/
│           └── SKILL.md       # 项目级 Antigravity 视频证据处理编排 Skill（S1 版）
├── .github/
│   └── workflows/s0-ci.yml    # Windows GitHub Actions 自动化测试与安全门禁工作流
├── config/
│   ├── settings.example.toml  # 可移植配置模板（本地 settings.toml 不入库）
│   └── obsidian_seed/         # 不含私人知识的 5 份通用 Obsidian 基础种子模板
├── src/
│   ├── config.py              # 统一 TOML 配置解析、边界重叠校验与 JSON CLI
│   ├── paths.py               # Vault 重解析点/Junction/硬链接/非法名称安全守卫
│   ├── bootstrap_support.py   # 可重复初始化、PEP 440 依赖校验与 Vault 模板播撒
│   ├── video_input.py         # 本地视频授权校验、FFprobe 元数据探测与受控 yt-dlp 采集
│   ├── transcription.py       # 三级字幕提取、faster-whisper 推理、GPU->CPU 回退与中文质量门禁
│   ├── keyframes.py           # 视频动态分类、FFmpeg 场景关键帧、aHash 去重与可选 OCR
│   ├── timeline.py            # 字幕-画面时间轴对齐、证据包生成与 SHA-256 任务状态去重
│   └── cli.py                 # 统一命令行入口（python -m src.cli process-video / probe）
├── scripts/
│   ├── bootstrap.ps1          # 幂等项目、前置重解析点校验、虚拟环境与 Vault 初始化脚本
│   ├── check_environment.ps1  # 全动态实时软硬件与运行库检测脚本（零硬编码结论）
│   └── check_repo_security.py # 基于 Git Index Blob 的暂存区与工作区主动安全扫描器
├── inbox/                     # 待处理视频投递目录（原始媒体只读消费、不入库）
├── workspace/                 # 本地视频证据包输出目录（workspace/jobs/<job_id>/，不入库）
├── review/                    # 待审核草稿隔离目录（S2+ 启用）
├── archive/                   # 已完成归档记录目录（S3+ 启用）
├── failed/                    # 失败或受阻任务诊断快照目录（不入库）
├── data/                      # 本地任务状态索引与 Whisper 模型权重缓存（data/models/，不入库）
├── tests/                     # pytest 自动化测试套件（含 S0、S0-R01/R02 与 S1 全链路测试）
├── logs/                      # 本地运行与原始测试日志（不入库）
├── docs/                      # 架构、环境、基准测试、Skill 集成、测试证据与阶段验收报告
├── AGENTS.md                  # AI Agent 安全红线与 GitHub 阶段审核永久执行规范
├── README.md                  # 项目说明文档
├── HANDOVER.md                # 阶段交接与 S2 准备指南
├── requirements.txt           # S1 核心可复现依赖清单（跨平台 / CPU INT8 独立可用）
├── requirements-cuda.txt      # Windows 可选 .venv 级 CUDA 12 运行库 Wheel 清单
└── .gitignore                 # 禁传媒体、模型、字幕、截图、配置与私有 Vault 保护规则
```

---

## 3. 快速使用指南

### 3.1 一键可重复初始化（全新克隆恢复）

```powershell
# 前置校验项目路径安全性、创建/校验 .venv、安装 requirements.txt、执行 pip check 并安全初始化 Vault 模板
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1 -VaultPath "E:\Obsidian-Knowledge-Vault"

# （可选）若本机具备 NVIDIA 独显，可在 .venv 内安装受控 CUDA 12 运行库 Wheel（无需安装系统级 CUDA Toolkit）：
.\.venv\Scripts\python.exe -m pip install -r .\requirements-cuda.txt
```

### 3.2 统一视频证据处理入口（S1 核心命令）

```powershell
# 1. 处理本地授权视频（输出标准化证据包至 workspace/jobs/<job_id>/）
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample_course.mp4"

# 2. 处理本地视频并显式指定人工外挂字幕
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample_course.mp4" --subtitle "inbox\sample_course.srt"

# 3. 处理受支持且具合法公开访问权限的在线视频 URL（绝不读取浏览器 Cookie）
.\.venv\Scripts\python.exe -m src.cli process-video --url "https://example.com/public-video"

# 4. 强制指定 CPU INT8 兜底推理或仅探测视频元数据
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample_course.mp4" --device cpu --compute-type int8
.\.venv\Scripts\python.exe -m src.cli probe --input "inbox\sample_course.mp4"
```

### 3.3 运行完整自动化测试与提交前安全审计

```powershell
.\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s1-test-results.xml
.\.venv\Scripts\python.exe .\scripts\check_repo_security.py
```

---

## 4. 在 Obsidian 中首次打开正式知识库（待用户手动确认）

初始化流程与 S1 视频引擎均不会修改 Obsidian 全局配置或向正式 Vault 写入文件。首次使用请打开 **Obsidian** → 左下角 **「管理仓库（Manage vaults）」** → **「打开本地仓库（Open folder as vault）」** → 选择本地 `Obsidian-Knowledge-Vault` 目录完成挂载。

---

## 5. 核心文档索引

- 安全边界与永久 GitHub 规范：[AGENTS.md](AGENTS.md)
- 系统架构与 Whisper 部署架构：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- S1 Whisper 真实基准测试报告：[docs/S1_WHISPER_BENCHMARK.md](docs/S1_WHISPER_BENCHMARK.md)
- S1 `video-to-skill` 集成与 Skill 识别报告：[docs/S1_SKILL_INTEGRATION_REPORT.md](docs/S1_SKILL_INTEGRATION_REPORT.md)
- S1 自动化测试证据摘要：[docs/S1_TEST_EVIDENCE.md](docs/S1_TEST_EVIDENCE.md)
- S1 阶段验收报告：[docs/S1_ACCEPTANCE_REPORT.md](docs/S1_ACCEPTANCE_REPORT.md)
- S0 历史报告归档：[docs/S0_ENVIRONMENT_REPORT.md](docs/S0_ENVIRONMENT_REPORT.md) | [docs/S0_SKILL_COMPATIBILITY_REPORT.md](docs/S0_SKILL_COMPATIBILITY_REPORT.md) | [docs/S0_REMEDIATION_REPORT.md](docs/S0_REMEDIATION_REPORT.md) | [docs/S0_ACCEPTANCE_REPORT.md](docs/S0_ACCEPTANCE_REPORT.md)
- 阶段交接与 S2 实施指南：[HANDOVER.md](HANDOVER.md)
