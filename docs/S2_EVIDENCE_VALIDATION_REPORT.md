# S2 证据完整性加固与真实课程证据交叉校验报告（S2 Evidence Validation Report）

本文档记录 Stage S2 对 S1 遗留安全与完整性问题（`A1–A4`）的工程加固方案、证据包校验标准，以及对本地已有真实课程证据包 `job_20261210_013001_25018505` 执行重新校验与视觉/语音交叉核验的脱敏技术报告。

---

## 1. S1 遗留四项前置问题加固总结（任务 A1–A4）

### 1.1 在线视频安全限制与诚实 SSRF 边界声明（`A1` — `src/video_input.py`）

1. **默认禁用策略（`online_video_policy = "disabled"`）**：
   - 鉴于外部命令行下载器（`yt-dlp`）在解析多媒体流时可能发生内部 HTTP 30x 重定向及低 TTL 域名重绑定（DNS Rebinding），**单次应用层域名解析检查绝不能被描述为完整的 SSRF 防御（遵循 A1.7 规范）**；
   - 因此系统默认关闭在线视频下载（调用即返回 `SourceBlockedError("online_video_disabled_by_policy")`），全力保障本地视频与知识生成主流程安全。
2. **显式开启白名单平台时的多重纵深约束（`online_video_policy = "verified_platforms_only"`）**：
   - **禁外部配置与插件**：强制注入 `--ignore-config` 与环境变量 `YTDLP_NO_CONFIG=1`（剥离 `YTDLP_CONFIG_DIRS`），阻断全局/用户目录 `yt-dlp.conf` 注入；
   - **严格参数白名单（`ALLOWED_EXTRA_YTDLP_FLAGS`）**：仅放行经过范围校验的 `--socket-timeout`（`1..120`）、`--retries`（`0..5`）、`--sub-langs`；任何未列出的参数以及 `--cookies`、`--cookies-from-browser`、`--proxy`、`--exec`、`--external-downloader`、`--postprocessor-args`、`--plugin-dirs` 一律抛出 `SecurityPolicyViolationError`；
   - **域名白名单 + 预解析 IP + 提取后 URL 二次校验**：仅允许已验证公开视频平台域名（YouTube / Bilibili / Vimeo），预解析拦截环回、私网、链路本地、多播、保留及 IPv4 映射 IPv6 地址，并在 `--dump-json` 后对 `webpage_url` 及流地址做二次校验；
   - **资源上限**：下载前强制检查目标磁盘剩余空间 `>= 2 GiB`，限制单视频时长 `<= 7200 秒`、下载大小 `<= 1 GiB`、Socket 超时 `20 秒`、子进程总超时 `<= 300 秒`。

### 1.2 10 要素证据缓存指纹（`A2` — `src/timeline.py`）

`build_dedup_signature_payload()` 与 `compute_dedup_key()` 已扩展为覆盖全部 10 项输入维度的规范化 JSON SHA-256 签名：
1. 视频文件 `SHA-256`
2. 外挂字幕 `SHA-256`（含显式 `--subtitle` 与同名 sidecar `.srt/.vtt`，外挂字幕更新后自动触发新任务）
3. 目标语言（`language`）
4. Whisper 模型名称（`model_name`）
5. Whisper 模型实际缓存 `revision`（动态读取 HuggingFace Snapshot Commit SHA）
6. 转写解码参数（`beam_size`、`vad_filter`、`min_silence_duration_ms`、`condition_on_previous_text`、`preferred_device`、引导提示词配置版本）
7. OCR 启用与本机 Tesseract 可用状态（`ocr_state`）
8. 关键帧提取配置（帧上限、最小场景阈值、最大盲区补帧间隔、`dHash` 汉明距离阈值）
9. 处理引擎版本（`PIPELINE_ENGINE_VERSION = "s2.1.0"`）
10. 证据包 Schema 版本（`EVIDENCE_BUNDLE_SCHEMA_VERSION = 2`）

配置或外挂字幕变更时仅生成新 `job_id` 目录，**绝不删除或覆盖历史证据包**。

### 1.3 `manifest.json` 完整性校验与旧版 S1 诚实迁移（`A3` — `src/evidence_integrity.py`）

- **新生成证据包**：自动写入 `manifest.json`（`schema_version = 2`，`manifest_origin = "generated_at_capture"`，每个文件标记 `digest_origin = "original_capture"`），锁定 6 个核心证据文件及 `frames/*.jpg` 的精确字节大小与 `SHA-256`。
- **9 项深度校验（`verify_evidence_bundle_integrity`）**：逐项核验 `metadata`、`transcript`、`timeline`、`quality_report`、`processing_report` 结构一致性、字幕毫秒时间戳单调性与时长上限、`timeline` 对 `speech_segment_indices` 的引用合法性、`frames/` 相对路径防穿越与防重解析点、逐文件大小与 `SHA-256` 比对，并拦截 `frames/` 下未登记的注入文件。
- **旧版 S1 证据包诚实迁移（`migrate_legacy_s1_evidence_bundle`）**：
  - 在不修改任何原有 S1 文件字节的前提下补充生成 `manifest.json`；
  - 显式标注 `"manifest_origin": "migrated_from_s1_legacy"`、`"historical_original_digests_available": false` 与 `"digest_origin": "computed_at_s2_migration"`，**绝不将迁移时补算的文件哈希伪装成 S1 历史生成时的原始指纹**。

### 1.4 Windows 跨进程互斥与 SQLite 状态恢复（`A4` — `src/process_lock.py`）

- **`WhisperProcessLock`**：基于 Windows 内核文件字节锁（`msvcrt.locking(..., LK_NBLCK, 1)` 于 `data/whisper_task.lock`）实现跨独立 Python 进程的严格单实例互斥；当持有锁的进程异常崩溃时，操作系统内核自动关闭句柄释放锁，杜绝死锁残留。
- **`SqliteJobRegistry`**：迁移至 WAL 模式 SQLite 状态库（`data/jobs_state.sqlite3`），非破坏性导入并同步镜像 `data/s1_jobs_index.json`；在持有跨进程锁期间自动扫描失活 PID 残留的 `pending/processing` 任务并恢复标记为 `failed`（`InterruptedProcessRecovery`），经真实 `multiprocessing`（`spawn` 模式）双子进程并发回归测试验证通过。

---

## 2. 真实课程证据包重新校验与交叉核验记录（任务 O）

> **隐私声明**：真实课程《5.1688产品内功.mp4》全部原始证据与 `review/` 草稿仅保存在本地磁盘，不纳入版本库。以下仅汇报脱敏结构化校验指标与证据核对方法论结论。

### 2.1 本地证据包迁移与完整性复核

- **校验命令**：`.\.venv\Scripts\python.exe -m src.cli verify-evidence --job-id "job_20261210_013001_25018505" --migrate-legacy-s1`
- **复核结果**：`valid = true`
  - 迁移清单状态：`manifest_origin = "migrated_from_s1_legacy"`，`historical_original_digests_available = false`，共锁定 **`29` 个证据文件**（6 份核心文本/JSON + 23 张 1080p 关键帧 JPEG）；
  - 原始 `transcript.json` 指纹：`ca8a995697a8333385005f61239e71f130f62c1cc366dbd204a522570de456a6`（S2 全流程处理前后字节与哈希 **100% 未变**）。

### 2.2 字幕标准化与证据驱动术语纠偏审计（`correction_log.json`）

- **总计记录规范化/纠偏事件**：**`123` 条**（涉及 `621` 段原始字幕中的 `118` 段）：
  1. **确定性简繁统一与标点规范**：自动消除长音频分段解码产生的繁体字漂移；
  2. **有课件画面或强上下文支撑的同音术语修正（已应用，共 `121` 次生效事件）**：
     - 结合 23 张高清课件与 1688 后台截图原字确认并修正了：`陈心通 -> 诚信通`、`教育薪账 -> 交易勋章`、`建众池/建筑指示/见重齿 -> 件重尺`、`实测图验证/时射图验证 -> 实测图验真`、`产品内幕/二级内幕/选内幕 -> 产品类目/二级类目/选类目`、`访真原意/访真化 -> 仿真园艺/仿真花`、`店头是旺参谋/电头失望散播/电雷达/静观望 -> 店透视、旺参谋/店雷达/进官网`、`SKEU -> SKU`、`混屁/1000个旗币 -> 混批/1000个起批`、`产品内供/内宫 -> 产品内功/内功`、`防遍避坑 -> 防骗避坑`、`一件带发 -> 一件代发`；
  3. **缺乏本课画面佐证、严格保留原文的存疑候选（共 `2` 条，`applied = false`）**：
     - 口述提及上节课概念及滚过首行的广告词（记录 `confidence_status = "unverified_retained_original"`），在 `normalized_transcript.json` 中原样保留原文，并同步移交《09_待验证问题.md》供人工复核。

### 2.3 关键帧画面与口播交叉冲突捕获（`evidence_map.json`）

通过逐帧比对 23 张课件/后台截图与对应时间窗口字幕，成功捕获并结构化记录了 **4 处口述与画面差异**：
1. **课程模块数与实际覆盖范围差异**：讲师口述将本课分为 3 个部分，目录 PPT 画面实际列出 4 个模块，且该 25 分 56 秒视频文件实际仅讲授完第 1 模块（产品内功）；
2. **类目集中度单双指标差异**：口述仅提“70% 商品在同一二级类目”，搜索页课件红字同时要求“70% 商品 + 70% 交易均在同一二级类目”；
3. **搜索页排除付费位口径差异**：口述按具体付费坑位数量拆解排除，课件文字简化概括为“查看第 3 行以后非广告产品”；
4. **标题参考样本销量口径与片尾画面差异**：口述建议挑选“零销量或几个销量”的同行微调标题，但演示截图红框高亮的同行样本实际显示“近 30 天销量 1000+ 件”；片尾口述“切回产品内功总表”时录屏画面实际停留在件重尺界面。

### 2.4 S2 12 项确定性质量门禁审计结果（`review_report.json`）

- **`quality_gate_status`**：**`pass`**（`12 / 12` 项检查全部通过，`violations = []`）
- **生成规模**：`18` 份 UTF-8 Markdown 草稿（含 `7` 张单一概念原子知识卡、`2` 份后台实操 SOP、`2` 份案例分析、`3` 项批判性独立判断、三分法业务场景行动方案、`3` 道单选题测评与 `6` 类待验证问题清单）+ `13` 张 `assets/` 相对路径关键帧副本 + `5` 份结构化审计 JSON；
- **证据引用覆盖率**：**`1.0`（100%）**；
- **正式 Vault 零写入验证**：`E:\Obsidian-Knowledge-Vault` 快照前后对比 `15/15` 项分毫无改（`vault_write_performed = false`）。
