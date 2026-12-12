# HANDOVER.md — Video-to-Obsidian S2 交接与 S3 准备指南

## 1. 当前阶段状态（S2 证据驱动知识生成引擎已完成，等待外部代码审核）

- **当前已完成阶段**：`S2`（S1 遗留安全加固 + 通用型证据驱动知识生成引擎 + `review/` 草稿包输出）
- **S1 外部审核基线**：`85217016843ab8ce97274ec1fb98f9d06eac9f8d`（评分 91/100，`CONDITIONAL PASS`；其 4 项前置安全与完整性要求 `A1–A4` 已在本次 S2 首阶段全部闭环修复并通过真实多进程回归测试）
- **当前本地项目路径**：`E:\Video-to-Obsidian`
- **当前本地正式知识库路径**：`E:\Obsidian-Knowledge-Vault`（S2 全程严格零写入、零修改，原有 10 个分类目录与 5 份基础模板 `15/15` 项 100% 完好）
- **真实课程 S2 审核草稿本地位置**：`E:\Video-to-Obsidian\review\job_20261210_013001_25018505\`（仅保留在本地，不入 Git）
- **指定远程 GitHub 仓库**：`https://github.com/xwx2102376412-cell/-.git`（默认分支：`main`）

---

## 2. S2 已交付能力基线

1. **前置门禁 `A1–A4` 全量闭环**：
   - `A1`（在线视频安全限制）：`online_video_policy` 默认设为 `"disabled"`，强制 `--ignore-config`、`YTDLP_NO_CONFIG=1` 与 `ALLOWED_EXTRA_YTDLP_FLAGS` 参数白名单，施加磁盘余量（`>=2 GiB`）、下载体积（`<=1 GiB`）、时长（`<=2h`）与超时限制，并诚实声明应用层单次 DNS 检查不构成完整 SSRF 防御；
   - `A2`（10 要素缓存指纹）：去重签名完整纳入视频与外挂字幕 `SHA-256`、语言、模型名与实际 `revision`、转写参数、OCR 状态、抽帧参数、引擎版本与 Schema 版本，变更配置不误复用旧结果且不删历史证据包；
   - `A3`（`manifest.json` 完整性与 S1 诚实迁移）：实现 9 项结构/时间戳/引用/路径/文件哈希校验；对旧版 S1 证据包支持无损迁移并显式标记 `manifest_origin = "migrated_from_s1_legacy"`、`historical_original_digests_available = false`；
   - `A4`（跨进程互斥与 SQLite 状态库）：实现基于 Windows `msvcrt.locking` 的 `WhisperProcessLock` 与 WAL 模式 `SqliteJobRegistry`（`data/jobs_state.sqlite3`），支持异常崩溃死锁释放与失活 PID 任务自动恢复。
2. **通用知识生成与双维证据体系（`src/knowledge/` + `config/domains/`）**：
   - 基于 Pydantic v2 建立 10 类带稳定 ID 的知识实体与 `ContentType × EvidenceStatus` 正交校验规则；
   - 提供 `general`、`1688`、`ai`、`programming`、`foreign_trade` 5 套可插拔领域 TOML；
   - 只读保留 `transcript.json`，生成 `normalized_transcript.json` 与 `correction_log.json`（有画面/强上下文证据才纠偏，无充分证据保留原文并记入待验证）；
   - 实现云端模型授权门禁（`allow_cloud_media_upload = false` 下未获显式授权绝不外传真实媒体/字幕，返回退出码 `4`）、提示词注入隔离、敏感凭据脱敏、可迁移 `assets/` 相对路径渲染与 12 项确定性质量审核（`review_report.json`）。
3. **真实课程《5.1688产品内功.mp4》知识草稿包验收通过**：
   - 经用户明确授权后，结合全部 23 张关键帧与 621 段字幕交叉核验，在 `review/job_20261210_013001_25018505/` 生成 `18` 份 UTF-8 Markdown 草稿（`6` 章课程笔记、`7` 张中文可读文件名原子知识卡、`2` 份 SOP、`2` 份案例、`3` 项独立判断、针对 1688 拖把配件店铺的三分法行动方案、`3` 道单选测评与 `6` 类待验证问题清单），12 项质量门禁 `12/12` 全过。

---

## 3. 已知限制与待用户确认事项

1. **[待用户确认] Obsidian 桌面端首次挂载正式知识库**：
   - 正式库 `E:\Obsidian-Knowledge-Vault` 在 S0–S2 均未写入真实课程笔记，也未改动 Obsidian 全局配置；首次使用请在 Obsidian 中手动「打开本地仓库」。
2. **S2 草稿停留在 `review/` 待 S3 入库**：
   - 所有 S2 草稿默认 `review_status: "pending"`，其内部 `assets/` 图片采用包内相对路径（根目录用 `assets/...`，子目录用 `../assets/...`），S3 迁入正式 Vault `01_来源笔记/`、`02_原子知识/`、`03_实操SOP/`、`99_附件/` 时需同步重写目标目录相对附件路径并保持 `src/paths.py` 独占安全写入。
3. **单课审核 vs 跨课去重冲突边界**：
   - S2 的 `review_report.json` 负责单课 12 项确定性结构与证据门禁；跨多节课程的概念合并、历史笔记版本演进与冲突裁决按规划留待 **S4** 实现。
4. **单集课程覆盖范围提示**：
   - 《5.1688产品内功.mp4》实际仅讲授了系列课目录第 1 模块“产品内功”，后续“店铺内功”与“防骗避坑”分集待用户后续提供视频后再纳入知识体系。

---

## 4. S3 准入后的实施方向（严禁在通过外部代码审核前提前执行）

1. **S3 核心目标（Obsidian Vault 受控入库集成）**：
   - 读取 `review/<job_id>/` 中 `review_report.json` 为 `pass` 且获准入库的草稿包，通过 `src/paths.py` 安全边界守卫将课程笔记、原子知识、SOP、案例、行动方案、测评、待验证知识及 `assets/` 关键帧分别映射写入 `Obsidian-Knowledge-Vault/` 对应标准目录（`01_来源笔记/`..`07_待验证知识/`、`99_附件/`），更新 `00_知识导航/` 索引并归档映射记录至 `archive/`，严禁未授权覆盖用户手写笔记。
2. **永久 GitHub 阶段审核纪律**：
   - 完成后执行全量 `pytest` → 更新文档与验收报告 → 运行 `scripts/check_repo_security.py --fail-on-worktree` → 提交并 Push 至 `origin/main`（禁 `force push`） → 验证远端 SHA 与 CI `success` → 停机等待 ChatGPT 外部审核。
