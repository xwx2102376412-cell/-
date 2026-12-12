# S2 自动化测试执行与质量证据报告（S2 Test Evidence）

本文档记录 Stage S2 全量自动化测试（完整保留 S0 与 S1 有效测试 + S2 前置门禁 `A1–A4` 测试 + S2 知识生成引擎 20 类必测项）的真实执行结果、缺陷修复审计与 Mock/真实模型边界声明。所有本地机器名与用户目录均已严格脱敏。

---

## 1. 实际全量测试执行摘要

- **执行命令**：
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s2-test-results.xml
  ```
- **运行平台**：Windows 11（`win32`），Python `3.12.6`（项目独立 `.venv`），`pytest 9.2.0`
- **测试总数（Total）**：**`56`**
- **通过数量（PASSED）**：**`56`**
- **失败数量（FAILED）**：**`0`**
- **跳过数量（SKIPPED）**：**`0`**
- **执行退出码（Exit Code）**：**`0`**（总耗时 `275.17s`）
- **本地原始日志与 JUnit XML 路径**（已通过 `.gitignore` 排除，仅保留本地备查）：
  - `logs/s2-test-results.xml`
  - `logs/s2-pytest-raw.log`

---

## 2. S2 任务书 20 项必测场景与前置门禁覆盖矩阵（任务 A5 & 任务 P）

| 任务编号 | 必测场景要求 | 对应测试文件与测试函数 | 测试类型 | 结果 |
| :---: | :--- | :--- | :---: | :---: |
| **A1** | 在线视频安全限制（默认禁用、`--ignore-config`、参数白名单、Cookie/代理/执行参数拦截、资源上限） | `tests/test_s2_pregate_a.py::test_a1_online_video_default_disabled_allowlist_and_limits` | 真实边界测试 | **PASSED** |
| **A2 (P5, P6)** | 10 要素证据缓存指纹变更 & 外挂字幕更新后不误复用旧结果且保留历史包 | `tests/test_s2_pregate_a.py::test_a2_ten_factor_cache_fingerprint_and_sidecar_subtitle_update` | 真实 FFmpeg 媒体测试 | **PASSED** |
| **A3 (P1–P4)** | `manifest.json` 完整性校验、S1 旧包诚实迁移（不伪装原始指纹）、字幕篡改/时间戳越界/关键帧越界拒绝 | `tests/test_s2_pregate_a.py::test_a3_manifest_integrity_tampering_bounds_and_honest_s1_migration` + `tests/test_s2_knowledge_engine.py::test_p01_to_p04_corrupted_tampered_timestamp_and_path_bounds_rejected_by_s2` | 真实文件哈希与异常注入 | **PASSED** |
| **A4 (P7)** | 进程级任务互斥（真实 OS 双进程并发锁竞争）与 SQLite 崩溃死 PID 自动恢复 | `tests/test_s2_pregate_a.py::test_a4_real_multiprocess_mutex_and_sqlite_crash_recovery` | 真实 `multiprocessing` (`spawn`) 双进程测试 | **PASSED** |
| **P8** | 术语纠偏保留只读 `transcript.json`，有画面证据修正、无充分证据保留原文并标 `unverified_retained_original` | `tests/test_s2_knowledge_engine.py::test_p08_term_correction_retains_raw_transcript_and_keeps_uncertain_homophones` | 真实领域 TOML + SHA-256 校验 | **PASSED** |
| **P9** | 10 类知识实体 Pydantic v2 结构与必填字段校验 | `tests/test_s2_knowledge_engine.py::test_p09_p10_p11_pydantic_schema_references_and_unverified_platform_rule_guards` | 结构化 Schema 测试 | **PASSED** |
| **P10** | 知识引用合法性（不存在的 `evidence_ref_ids` / 章节 ID 拦截） | `tests/test_s2_knowledge_engine.py::test_p09_p10_p11_pydantic_schema_references_and_unverified_platform_rule_guards` | 交叉引用负向测试 | **PASSED** |
| **P11** | 未验证结论标注（无核验 URL/日期禁止 `externally_verified`；未核实平台规则禁止作为测评绝对正确答案） | `tests/test_s2_knowledge_engine.py::test_p09_p10_p11_pydantic_schema_references_and_unverified_platform_rule_guards` | 证据分级不变量测试 | **PASSED** |
| **P12** | 提示词注入隔离（字幕中内嵌忽略系统规则与 `curl ... | bash` 指令被惰性隔离，绝不执行） | `tests/test_s2_knowledge_engine.py::test_p12_and_p13_prompt_injection_isolation_and_credential_redaction` | 安全注入端到端测试 | **PASSED** |
| **P13** | 敏感凭据脱敏（API Key、GitHub PAT、中文登录密码赋值自动替换为 `<REDACTED_CREDENTIAL>`） | `tests/test_s2_knowledge_engine.py::test_p12_and_p13_prompt_injection_isolation_and_credential_redaction` | 凭据泄漏阻断测试 | **PASSED** |
| **P14** | 云端模型授权门禁（`allow_cloud_media_upload=false` 且无用户显式授权时拦截并返回 `pending_authorization`） | `tests/test_s2_knowledge_engine.py::test_p14_cloud_model_authorization_gate_blocks_unapproved_real_media` | 授权门禁测试 | **PASSED** |
| **P15** | 中文 UTF-8 Markdown 标准草稿输出与可读中文原子知识文件名 | `tests/test_s2_knowledge_engine.py::test_p15_p16_p17_p18_p19_obsidian_markdown_yaml_relative_assets_overwrite_and_zero_vault` | 端到端渲染测试 | **PASSED** |
| **P16** | YAML Frontmatter 属性完整性与 `review_status: "pending"` 强制校验 | `tests/test_s2_knowledge_engine.py::test_p15_p16_p17_p18_p19_obsidian_markdown_yaml_relative_assets_overwrite_and_zero_vault` | Frontmatter 审计测试 | **PASSED** |
| **P17** | `assets/` 相对图片路径可迁移性与零本机绝对路径校验 | `tests/test_s2_knowledge_engine.py::test_p15_p16_p17_p18_p19_obsidian_markdown_yaml_relative_assets_overwrite_and_zero_vault` | 链接可迁移性测试 | **PASSED** |
| **P18** | 知识草稿重复生成保护（默认拒绝静默覆盖已有 `review/<job_id>/`，需显式 `--overwrite-draft`） | `tests/test_s2_knowledge_engine.py::test_p15_p16_p17_p18_p19_obsidian_markdown_yaml_relative_assets_overwrite_and_zero_vault` | 幂等防覆盖测试 | **PASSED** |
| **P19** | 正式 Obsidian Vault 零修改（目录树快照前后逐项校验） | `tests/test_s2_knowledge_engine.py::test_p15_p16_p17_p18_p19_obsidian_markdown_yaml_relative_assets_overwrite_and_zero_vault` | 安全边界测试 | **PASSED** |
| **P20** | Git 暂存区（Index Blob）隐私扫描拦截 `review/` 知识草稿与 `knowledge_bundle.json` 等产物 | `tests/test_s2_knowledge_engine.py::test_p20_git_staged_index_blocks_review_drafts_and_knowledge_json` | 临时 Git 仓库暂存区测试 | **PASSED** |
| **Task O** | 本地真实课程（《5.1688产品内功.mp4》）S2 知识草稿包 12 项质量门禁复验（CI 环境无私有样本时自动直通，本地实测执行） | `tests/test_s2_knowledge_engine.py::test_real_local_course_s2_knowledge_bundle_when_present` | 真实多模态课程集成验收 | **PASSED** |
| **S0 + S1** | 全部历史配置、重解析点/Junction 防护、Git Index 扫描、视频元数据、字幕去重、关键帧提取及真实本地 `faster-whisper` 集成测试（共 44 项） | `test_config_and_bootstrap.py` (7) + `test_environment.py` (7) + `test_paths.py` (9) + `test_s0_remediation_gates.py` (6) + `test_s1_pipeline.py` (15) | 全量回归测试 | **44 / 44 PASSED** |

---

## 3. Mock/合成测试与真实多模态模型测试的严格区分说明

1. **GitHub Actions CI 与合成样本回归测试**：
   - 使用 FFmpeg 动态合成的测试音视频、确定性测试字幕及结构化测试规格校验 Schema、安全边界、脱敏隔离与渲染引擎；
   - **绝不上传任何真实课程媒体，也绝不在 CI 中调用未经批准的外部付费大模型 API**。
2. **本地真实课程多模态验收（任务 O）**：
   - 针对本地《5.1688产品内功.mp4》已有 S1 证据包（`621` 段字幕 + `23` 张 1080p 关键帧），在用户显式授权后，由当前 Google Antigravity 多模态会话逐帧精读真实课件表格与 1688 后台截图，生成可复现精炼规格并经 `src.cli generate-knowledge` 走完 `12/12` 项确定性质量审核，绝不以合成测试代替真实课程质量核验。

---

## 4. 测试执行过程中的真实失败与修复记录

在 S2 开发与全量联调过程中，共捕获并修复了以下真实问题（遵循“不隐瞒中间失败”原则如实记录）：

1. **领域 TOML 表作用域解析偏差**：初版 `config/domains/*.toml` 将 `canonical_terms` 置于 `[extraction_preferences]` 表头下方，导致标准 `tomllib` 将其归入子表而非顶层键；已调整全部 5 个领域 TOML 的顶层键顺序并在 `load_domain_config()` 增加兼容读取。
2. **简繁归一化字符覆盖补充**：测试样本中的繁体姓氏与常用字（`陳`、`員`、`礎` 等）最初未列入 `_TRAD_TO_SIMP_PAIRS`，导致繁体同音词未能与简体纠偏规则对齐；已扩充高频简繁单字映射表。
3. **提示词注入多修饰词匹配与幂等包裹**：中文注入短语“忽略前述所有规则”含连续修饰词（`前述` + `所有`），已将正则量词扩展为 `{1,3}`，并增加前置标记检测以防止下游重复包裹。
4. **中文密码赋值脱敏后的二次审计误判与 URL 盘符误匹配**：
   - `登录密码：<REDACTED_CREDENTIAL>` 在质量门禁二次扫描时曾因 `<REDACTED_CREDENTIAL>` 长度 `>= 6` 被原正则重复命中；已为密码赋值正则增加 `(?!<REDACTED_CREDENTIAL>)` 负向前瞻；
   - 本机绝对路径检测正则 `[A-Za-z]:[\\/]` 曾误匹配已隔离注入文本中的 `http://`（命中末尾 `p:/`）；已增加 `(?<![A-Za-z0-9_])` 边界约束，精准拦截 Windows 盘符路径且不误伤标准 URL。
