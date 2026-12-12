# S2 知识数据模型与双维度证据分级规范（S2 Knowledge Schema）

本文档定义 `Video-to-Obsidian` 在 **S2（证据驱动知识生成引擎）** 阶段落地的强类型知识数据模型（基于 `pydantic==2.14.4` 实现于 `src/knowledge/schema.py`）、双维度证据分级体系、通用领域配置扩展机制与 Obsidian Markdown 草稿映射规范。

---

## 1. 核心架构原则

1. **原始证据只读零篡改**：S1 生成的 `transcript.json`、`timeline.json` 与 `frames/*.jpg` 均为只读输入，由 `manifest.json`（SHA-256）在提炼前后双重校验；简繁统一与术语纠偏统一写入 `review/<job_id>/normalized_transcript.json` 与 `correction_log.json`。
2. **稳定知识 ID 与人类可读文件名解耦**：
   - 所有结构化实体均通过 `make_stable_id(prefix, seed)` 生成确定性稳定标识符（如 `atm_7f3a91c2e4`），保存在 JSON 与 Markdown YAML Frontmatter 的 `knowledge_id` 属性中；
   - `03_原子知识/`、`04_实操SOP/`、`05_案例分析/` 下的 Markdown 文件名统一采用清洗后的**人类可读中文知识名称**（如 `1688标题与属性相关性匹配.md`），避免编号堆砌。
3. **S2 阶段门禁隔离**：所有生成的 Markdown 草稿强制锁定 `review_status: "pending"`，仅输出至本地 `review/<job_id>/`，**绝不修改或写入正式 Obsidian Vault**。

---

## 2. 双维度知识证据分级（`ContentType` × `EvidenceStatus`）

为防止将讲师个人经验或未经核实的口头平台规则包装成客观真理，`src/knowledge/schema.py` 强制对关键知识实施正交双维度校验：

### 2.1 维度一：内容类型（`ContentType`）

| 枚举值 | 中文释义 | 适用范围 |
| :--- | :--- | :--- |
| `instructor_opinion` | 讲师观点 | 讲师个人经验判断、行业看法、策略偏好 |
| `platform_rule` | 视频所述平台规则 | 视频中提及的平台流量权重、考核阈值、处罚或算法机制 |
| `practical_method` | 实操方法 | 具体配置方法、填表规范、选词技巧与操作流程 |
| `case_observation` | 案例观察 | 课程演示的具体商品、搜索结果页或同行对比案例 |
| `model_analysis` | 模型独立分析 | 模型在《06_独立判断.md》或推导环节给出的批判性审视与归纳 |
| `action_recommendation` | 执行建议 | 结合用户具体业务场景制定的落地行动建议 |

### 2.2 维度二：证据状态（`EvidenceStatus`）

| 枚举值 | 中文释义 | 校验红线（Pydantic `@model_validator` 硬性约束） |
| :--- | :--- | :--- |
| `source_supported` | 原始资料支持 | 必须绑定至少 1 条真实 `EvidenceRef`（精确毫秒时间戳/字幕片段 ID 或关键帧截图）。**禁止 `model_analysis` 伪装为 `source_supported`**。 |
| `model_inferred` | 模型合理推断 | 基于原片现有证据推导的结论或用户场景建议，必须在正文中显式标注推断属性。 |
| `unverified` | 尚无充分证据 | 口述与画面冲突、疑似同音词无画面佐证、或单方宣称但未经外部核实的平台规则。**禁止将 `unverified` 条目渲染为已证实事实**。 |
| `externally_verified` | 已通过外部可信来源验证 | **强制提供 `ExternalVerificationRecord`（包含 `source_url`、`source_name`、`verified_date` [YYYY-MM-DD] 与 `applicability_conditions`）**；缺失任一字段直接触发 Schema 校验失败。 |

### 2.3 平台规则与测评防误导约束

- **讲师口述平台规则（`platform_rule`）**：凡未附带 `ExternalVerificationRecord` 的 `platform_rule`，Schema 强制要求填写非空 `verification_caveat`（明确提示“属于讲师口述经验，未经平台现行官方文档核实”），并在《02_核心知识笔记.md》与《09_待验证问题.md》双重高亮标注。
- **测评题（`QuizItem`）安全约束**：单轮测评强制 `<= 2` 个核心考点、`<= 3` 道单选题；若题目关联未核实的 `platform_rule`，禁止在题干或正确选项无限定词（如“按讲师在课程中所述”）的情况下将其设为绝对事实正确答案。

---

## 3. 十大核心实体清单（`KnowledgeBundle`）

| 序号 | 实体类名 | ID 前缀示例 | 核心字段与追溯关系 |
| :---: | :--- | :---: | :--- |
| 1 | `SourceRecord` | `src_...` | `job_id`、`file_name`、`source_sha256`、`duration_s/ms`、分辨率、`domain_id`、`manifest_origin`、`processing_mode` |
| 2 | `EvidenceRef` | `ev_...` | `source_id`、`start_ms`、`end_ms`、`timestamp_hms`、`segment_ids`、`shot_index`、`bundle_frame_path`、`asset_rel_path`、`speech_excerpt`、`visual_observation`、`visual_speech_conflict` |
| 3 | `Chapter` | `ch_...` | `index`、`title`、真实 `start_ms/end_ms`、`summary`、`core_points`、`claim_ids`、`evidence_ref_ids`、`limitations` |
| 4 | `KnowledgeClaim` | `clm_...` | `chapter_id`、`statement`、`content_type`、`evidence_status`、`evidence_ref_ids`、`external_verification`、`verification_caveat`、`visual_conflict_note` |
| 5 | `AtomicNote` | `atm_...` | 单一概念 `title`、`definition`、`core_principle`、`applicable_conditions`、`operation_methods`、`limitations_and_risks`、双维标签、`evidence_ref_ids`、`source_claim_ids`、`domain`、`tags`、`related_note_titles`、`review_status="pending"` |
| 6 | `SOP` | `sop_...` | `title`、`usage_scenario`、`prerequisites`、`steps`（含 `timestamp_hms` 与 `ui_path_verified_on_screen` 标记，绝不编造后台路径）、`inputs`、`outputs`、`precautions`、`acceptance_criteria` |
| 7 | `CaseStudy` | `cas_...` | `title`、`scenario_background`、`observed_facts`、`key_lessons`、`applicability_and_limits`、`evidence_ref_ids` |
| 8 | `ActionPlan` | `act_...` | 严格三分法：`direct_from_video`（视频直接提出）、`derived_from_evidence`（证据推导）、`user_scenario_recommendations`（用户业务场景建议）+ `no_fabricated_metrics_disclaimer` |
| 9 | `QuizItem` | `quz_...` | `core_topic_tag`、`question`、`options(A-D)`、`correct_option`、`answer_rationale`、`source_timestamp_hms`、`source_claim_id`、`wrong_option_explanations`、`reinforcement_advice` |
| 10 | `ReviewResult` | `rev_...` | 12 项确定性质量门禁逐项结果 `checks`、`quality_gate_status`、`ready_for_s3_migration`、`vault_write_performed=false`、`entity_counts`、`evidence_coverage_ratio`、`unverified_items_count` |

---

## 4. 通用领域配置扩展规范（`config/domains/*.toml`）

系统预置 5 套领域配置（`general.toml`、`1688.toml`、`ai.toml`、`programming.toml`、`foreign_trade.toml`），用户只需在 `config/domains/` 下新增任意 `<custom>.toml` 即可零代码扩展新领域：

- `domain_id` / `display_name` / `default_tags`：控制输出草稿 YAML 分类与默认标签；
- `canonical_terms`：仅作为术语命中统计候选，**绝不预设所有视频均包含这些概念**；
- `[[homophone_rules]]`：定义 `wrong -> canonical` 同音纠偏候选、`context_keywords` 与 `reason`。引擎仅在**关键帧画面出现该标准词**（`visual_confirmed`）或具备明确多关键词共现证据时才执行替换；证据不足时一律保留原始字幕文本，并在 `correction_log.json` 中记录 `applied = false, confidence_status = "unverified_retained_original"`。
