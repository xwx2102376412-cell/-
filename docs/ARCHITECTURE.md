# Video-to-Obsidian 系统架构设计（S2 已落地版）

## 1. 架构总体视图

`Video-to-Obsidian` 采用**单机本地、文件与轻量 SQLite 状态流转、双维证据与安全门禁优先**的模块化架构。系统不引入微服务、向量数据库（RAG）或 Web 管理后台，严格分离“Python 确定性校验/渲染层”与“受授权门禁管控的 Antigravity 多模态提炼层”。

> **当前阶段实现边界（S2）**：图中 **实线模块（输入与跨进程互斥 → S1/S2 密封证据包 → 领域字幕纠偏与多模态核验 → `review/<job_id>/` Obsidian 知识草稿包与 12 项质量门禁）** 已全部落地并通过实测；虚线后续模块（S3 正式 Vault 映射入库、S4 跨课去重与冲突审核、S5 自动文件夹监听）保持严格隔离，**S2 对正式 Obsidian Vault 严格零写入**。

```mermaid
flowchart LR
    A["授权本地视频 / 受控白名单URL"] --> B["跨进程互斥与元数据探测\n(process_lock + video_input)"]
    B --> C["三级字幕与本地Whisper\n(transcription: CUDA/CPU兜底)"]
    B --> D["自适应场景关键帧与可选OCR\n(keyframes)"]
    C --> E["10要素去重 + manifest密封证据包\n(workspace/jobs/job_id/)"]
    D --> E
    E --> F["证据完整性校验 + 领域字幕纠偏\n(evidence_integrity + normalize)"]
    F --> G{"云端模型授权门禁\n(evidence.py)"}
    G -- "已授权: Antigravity多模态核验" --> H["10类知识实体校验与草稿渲染\n(schema + distill + rendering)"]
    G -- "离线/未授权: 本地抽取或待授权" --> H
    H --> I["12项确定性质量审核\n(review/job_id/ + review_report.json)"]
    I -. "S3+ (当前未启用)" .-> J["受控写入器 (src/paths.py -> Vault)"]
```

---

## 2. 分层模块职责

### 2.1 安全底座、并发互斥与证据完整性层（S0 + S1 + S2 A1–A4）

| 模块 | 核心职责 |
| :--- | :--- |
| `src/config.py` | 唯一权威 `tomllib` 配置解析器（支持 `online_video_policy` 与 `default_domain`），强制运行目录不越界、与正式 `vault_path` 零重叠。 |
| `src/paths.py` | 正式 Vault 边界守卫：逐级阻断重解析点/NTFS Junction、非法名称、ADS 与硬链接覆写，强制 `O_CREAT \| O_EXCL` 独占创建。 |
| `src/process_lock.py` | Windows `msvcrt.locking` 内核文件锁（`data/whisper_task.lock`）实现跨进程单任务互斥；WAL 模式 `SqliteJobRegistry`（`data/jobs_state.sqlite3`）实现并发安全状态持久化与崩溃任务自动恢复。 |
| `src/evidence_integrity.py` | 生成与校验 schema v2 `manifest.json`（逐文件大小与 SHA-256、时间戳边界、时间轴引用一致性、防穿越相对路径），并支持旧版 S1 证据包诚实无损迁移（显式标记 `migrated_from_s1_legacy`）。 |
| `src/video_input.py` / `transcription.py` / `keyframes.py` / `timeline.py` | 本地只读媒体探测、加固版受控在线下载（默认禁用、禁外部配置、参数白名单、诚实披露单次 DNS 检查非完整 SSRF 防御）、本地 `faster-whisper-small` GPU/CPU 转写、场景关键帧与 10 要素缓存去重。 |

### 2.2 S2 证据驱动知识生成层（`src/knowledge/` & `config/domains/`）

| 模块 | 核心职责 |
| :--- | :--- |
| `config/domains/*.toml` | 外部化管理 `general`、`1688`、`ai`、`programming`、`foreign_trade` 及自定义领域的候选术语、同音规则与提取偏好，引擎代码零硬编码业务逻辑。 |
| `src/knowledge/schema.py` | Pydantic v2 定义 10 类带稳定 ID 的知识实体（`SourceRecord`、`EvidenceRef`、`Chapter`、`KnowledgeClaim`、`AtomicNote`、`SOP`、`CaseStudy`、`ActionPlan`、`QuizItem`、`ReviewResult`）及 `ContentType × EvidenceStatus` 正交规则。 |
| `src/knowledge/evidence.py` | 实施三层模型调用授权门禁（`allow_cloud_media_upload=false` 下未获授权阻断真实课程云端分析）、不可信文本提示词注入隔离、敏感凭据脱敏（`<REDACTED_CREDENTIAL>`）以及 `assets/` 关键帧拷贝与 `evidence_map.json` 构建。 |
| `src/knowledge/normalize.py` | 只读读取 `transcript.json`（前后校验 SHA-256），完成简繁归一、口语重复清理与**有画面/强上下文证据支撑**的术语纠偏；无充分证据一律保留原文并在 `correction_log.json` 标记 `unverified_retained_original`。 |
| `src/knowledge/chaptering.py` & `distill.py` | 基于真实时间戳切分与校验章节，支持“授权 Antigravity 多模态规格确定性核验”与“纯本地离线抽取”双路径组装 `KnowledgeBundle`。 |
| `src/knowledge/rendering.py` | 在 `review/<job_id>/` 生成 `00_知识包索引.md`..`09_待验证问题.md`（子目录采用人类可读中文标题文件名，全量 `review_status: "pending"`，可迁移相对图片路径，默认防重复覆盖保护）。 |
| `src/knowledge/validation.py` | 执行 12 项确定性质量门禁审计（Schema、必填项、时间戳、引用存在性、截图哈希、原证据未改、未验证标注、凭据/注入安全、目录边界、唯一 ID、双链与相对图片有效性、正式 Vault 零写入），输出 `review_report.json`。 |

---

## 3. S2 标准草稿输出结构（`review/<job_id>/`）

```text
review/<job_id>/
├── 00_知识包索引.md          # 草稿包总览导航与双链入口
├── 01_课程概览.md            # 来源信息、核心主旨与真实时间戳章节总表
├── 02_核心知识笔记.md        # 按章节展开的深度知识体系与双维证据引用
├── 03_原子知识/              # 人类可读中文文件名单一概念卡片（稳定 ID 存 YAML）
├── 04_实操SOP/               # 标注画面核实状态的标准操作流程（零虚构后台路径）
├── 05_案例分析/              # 原片演示案例事实、启示与适用边界
├── 06_独立判断.md            # 显式标记 model_analysis × model_inferred 的批判性审视
├── 07_行动方案.md            # 严格区分：视频直接方法 / 证据推导 / 用户业务场景建议
├── 08_知识测评.md            # <=2 核心考点、<=3 道可追溯单选题（含干扰项解析）
├── 09_待验证问题.md          # 隔离未核实平台规则、口述/画面冲突与保留原文的存疑词汇
├── knowledge_bundle.json     # 10 类知识实体完整结构化数据
├── normalized_transcript.json# 标准化字幕（与只读原字幕一一映射）
├── correction_log.json       # 逐条纠偏与存疑保留审计日志
├── evidence_map.json         # 证据引用、assets 图片哈希与冲突清单
├── review_report.json        # 12 项确定性质量门禁与授权审计报告
└── assets/                   # 仅复制被引用的关键帧副本（供相对路径嵌入与 S3 迁移）
```
