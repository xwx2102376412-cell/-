# Video-to-Obsidian

本地部署的通用型视频知识库自动化系统（Windows + Google Antigravity + Python + Obsidian）。

通过 Antigravity 发送本地视频（或显式开启策略后的受验证公开视频链接），系统在本地完成语音转写、关键帧提取、`manifest.json` 证据密封、简繁与行业术语证据纠偏、画面与口播交叉核验、双维度证据分级（`ContentType × EvidenceStatus`），自动生成成套 Obsidian 兼容知识草稿包（课程概览、核心笔记、原子知识卡、实操 SOP、案例分析、独立判断、行动方案、单选题测评与待验证清单），并在后续阶段（S3–S5）完成受控入库与跨课审核关联。

> **当前项目阶段：S2（证据驱动知识生成引擎已完成，等待外部代码审核）**
> - 指定远程代码仓库：[https://github.com/xwx2102376412-cell/-.git](https://github.com/xwx2102376412-cell/-.git)（默认分支：`main`）
> - **S2 阶段边界**：S2 仅向本地 `review/<job_id>/` 输出待审核知识草稿（全部标记 `review_status: "pending"`），**正式 Obsidian Vault 严格保持零写入、零修改**；文件夹自动监听保持关闭（`watch_enabled = false`）；在线视频下载默认关闭（`online_video_policy = "disabled"`）。
> - **严格隐私与授权门禁**：未经用户显式授权绝不向云端模型传输真实课程字幕或截图；任何原始音视频、字幕、截图、`review/` 知识草稿、Whisper 模型权重、SQLite 状态库与正式 Vault 均由 `.gitignore` 与 Git Index Blob 安全扫描器双重拦截在本地。

---

## 1. 核心能力概览

- **S0 安全底座与可重复初始化**：`tomllib` 统一配置解析、全链路重解析点/NTFS Junction/设备保留名/硬链接防御、`bootstrap.ps1` 幂等初始化。
- **S1 + S2 前置加固视频证据引擎**：
  - `Systran/faster-whisper-small` 本地 GPU（`CUDA int8_float16`）加速与 `CPU int8` 自动无缝回退；
  - Windows 内核文件锁 `WhisperProcessLock`（跨进程单任务互斥，进程崩溃自动释放）+ WAL SQLite 状态恢复（`data/jobs_state.sqlite3`）；
  - 10 要素缓存去重签名（含视频与外挂字幕 SHA-256、模型 revision、转写与抽帧参数、OCR 状态、Schema 版本）+ `manifest.json` 逐文件 SHA-256 密封校验（支持旧版 S1 证据包诚实迁移）。
- **S2 通用知识生成与确定性质量审核引擎（`src/knowledge/`）**：
  - **可扩展领域配置（`config/domains/*.toml`）**：预置 `general`、`1688`、`ai`、`programming`、`foreign_trade` 5 套配置并支持用户自定义扩展，通用代码零硬编码行业逻辑；
  - **只读字幕纠偏与可追溯审计**：原 `transcript.json` 字节零修改，另产 `normalized_transcript.json` 与 `correction_log.json`（有画面/强上下文证据才修正同音词，证据不足保留原文并标存疑）；
  - **正交双维度证据分级**：Pydantic v2 强制校验 10 类知识实体，区分 6 类内容类型 × 4 类证据状态，未经外部权威核验严禁使用 `externally_verified`，讲师口述规则严禁冒充现行官方规则；
  - **12 项确定性质量门禁（`review_report.json`）**：自动校验 JSON Schema、时间戳越界、证据与截图存在性、原始证据零篡改、提示词注入隔离、敏感凭据脱敏、唯一 ID、Obsidian 双链与可迁移 `assets/` 相对路径及正式 Vault 零写入。

---

## 2. 目录结构

```text
Video-to-Obsidian/
├── .agents/skills/video-to-obsidian/
│   └── SKILL.md               # Antigravity 项目级视频证据与 S2 知识草稿编排 Skill
├── .github/workflows/s0-ci.yml# Windows GitHub Actions 自动化测试与安全门禁工作流
├── config/
│   ├── settings.example.toml  # 可移植主配置模板（含 online_video_policy="disabled"）
│   ├── domains/               # 通用与垂直领域配置（general/1688/ai/programming/foreign_trade）
│   └── obsidian_seed/         # 不含私人知识的 5 份通用 Obsidian 基础种子模板
├── src/
│   ├── config.py              # 统一 TOML 配置解析与边界重叠校验
│   ├── paths.py               # Vault 重解析点/Junction/硬链接/非法名称安全守卫
│   ├── bootstrap_support.py   # 可重复初始化、PEP 440 依赖校验与 Vault 模板播撒
│   ├── process_lock.py        # Windows 跨进程文件锁与 WAL SQLite 任务状态恢复（S2 A4）
│   ├── evidence_integrity.py  # manifest.json SHA-256 校验与 S1 旧包诚实迁移（S2 A3）
│   ├── video_input.py         # 本地视频探测与加固版受控在线采集（S2 A1）
│   ├── transcription.py       # 三级字幕提取、faster-whisper 推理与中文质量门禁
│   ├── keyframes.py           # 自适应场景关键帧提取、dHash 去重与可选 OCR
│   ├── timeline.py            # 时间轴对齐、10 要素缓存去重与证据包输出（S2 A2）
│   ├── cli.py                 # 统一 CLI（process-video / probe / verify-evidence / generate-knowledge）
│   └── knowledge/             # S2 通用知识生成引擎包
│       ├── schema.py          # 10 类核心知识实体 Pydantic 模型与双维证据规则
│       ├── evidence.py        # 云端模型授权门禁、注入隔离/凭据脱敏与 evidence_map 构建
│       ├── normalize.py       # 领域配置加载、简繁统一与证据驱动同音纠偏
│       ├── chaptering.py      # 真实时间戳锚定章节切分
│       ├── distill.py         # 多模态提炼规格核验与本地抽取双模式编排器
│       ├── rendering.py       # Obsidian 兼容 Markdown 草稿渲染器（review/<job_id>/）
│       └── validation.py      # 12 项确定性质量、链接与零入库审计器
├── scripts/
│   ├── bootstrap.ps1          # 幂等初始化与前置重解析点校验脚本
│   ├── check_environment.ps1  # 全动态实时软硬件检测脚本
│   └── check_repo_security.py # 基于 Git Index Blob 的暂存区与工作区安全审计器
├── inbox/                     # 本地待处理视频目录（只读消费、不入库）
├── workspace/                 # 视频证据包目录（workspace/jobs/<job_id>/，不入库）
├── review/                    # S2 待审核知识草稿包目录（review/<job_id>/，不入库）
├── archive/                   # 归档目录（S3+ 启用）
├── failed/                    # 失败任务诊断目录（不入库）
├── data/                      # SQLite 状态库、跨进程锁与 Whisper 模型缓存（不入库）
├── tests/                     # S0 + S1 + S2 全量 pytest 自动化测试套件
├── logs/                      # 本地运行与测试原始日志（不入库）
└── docs/                      # 架构、数据模型、证据核验、测试证据与阶段验收文档
```

---

## 3. 快速使用指南

### 3.1 初始化与环境恢复

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1 -VaultPath "E:\Obsidian-Knowledge-Vault"
# 可选：NVIDIA 独显机器安装 .venv 级 CUDA 12 运行库
.\.venv\Scripts\python.exe -m pip install -r .\requirements-cuda.txt
```

### 3.2 视频证据包生成、完整性校验与 S2 知识草稿生成

```powershell
# 1. 生成带 manifest.json 的本地视频证据包
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample_course.mp4"

# 2. 校验视频证据包完整性（旧版 S1 证据包可加 --migrate-legacy-s1 安全生成迁移清单）
.\.venv\Scripts\python.exe -m src.cli verify-evidence --job-id "<job_id>"

# 3A. 获用户授权后，结合 Antigravity 多模态提炼规格生成完整 S2 Obsidian 知识草稿包（停留在 review/<job_id>/）
.\.venv\Scripts\python.exe -m src.cli generate-knowledge `
  --job-id "<job_id>" `
  --domain "1688" `
  --curated-spec "<curated_spec.json>" `
  --user-cloud-authorized `
  --business-context "1688拖把配件店铺"

# 3B. 纯本地离线确定性抽取草稿（零云端数据传输）
.\.venv\Scripts\python.exe -m src.cli generate-knowledge --job-id "<job_id>" --domain "general" --mode local_extractive
```

### 3.3 运行全量自动化测试与 Git 暂存区安全审计

```powershell
.\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s2-test-results.xml
.\.venv\Scripts\python.exe .\scripts\check_repo_security.py --fail-on-worktree
```

---

## 4. 核心文档索引

- 安全边界与永久 GitHub 规范：[AGENTS.md](AGENTS.md)
- 系统总体架构设计：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- S2 知识数据模型与双维证据规范：[docs/S2_KNOWLEDGE_SCHEMA.md](docs/S2_KNOWLEDGE_SCHEMA.md)
- S2 证据完整性与真实课程核验报告：[docs/S2_EVIDENCE_VALIDATION_REPORT.md](docs/S2_EVIDENCE_VALIDATION_REPORT.md)
- S2 CLI 与 Antigravity Skill 集成报告：[docs/S2_SKILL_INTEGRATION_REPORT.md](docs/S2_SKILL_INTEGRATION_REPORT.md)
- S2 自动化测试证据摘要：[docs/S2_TEST_EVIDENCE.md](docs/S2_TEST_EVIDENCE.md)
- S2 阶段验收报告：[docs/S2_ACCEPTANCE_REPORT.md](docs/S2_ACCEPTANCE_REPORT.md)
- S1 历史报告：[docs/S1_WHISPER_BENCHMARK.md](docs/S1_WHISPER_BENCHMARK.md) | [docs/S1_SKILL_INTEGRATION_REPORT.md](docs/S1_SKILL_INTEGRATION_REPORT.md) | [docs/S1_TEST_EVIDENCE.md](docs/S1_TEST_EVIDENCE.md) | [docs/S1_ACCEPTANCE_REPORT.md](docs/S1_ACCEPTANCE_REPORT.md)
- S0 历史报告：[docs/S0_ENVIRONMENT_REPORT.md](docs/S0_ENVIRONMENT_REPORT.md) | [docs/S0_REMEDIATION_REPORT.md](docs/S0_REMEDIATION_REPORT.md) | [docs/S0_ACCEPTANCE_REPORT.md](docs/S0_ACCEPTANCE_REPORT.md)
- 阶段交接与 S3 准备指南：[HANDOVER.md](HANDOVER.md)
