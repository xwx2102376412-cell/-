# S2 统一 CLI 与 Antigravity Skill 升级报告（S2 Skill Integration Report）

本文档说明 Stage S2 对统一命令行入口 `src/cli.py` 与项目级技能 `.agents/skills/video-to-obsidian/SKILL.md` 的升级设计、确定性脚本与云端多模态模型的职责边界，以及云端数据传输授权门禁的实际运行机制。

---

## 1. 职责透明划分（不伪造独立 CLI 内置大模型推理）

响应 S2 任务书第 16 节要求，本系统**不隐式接入任何额外付费第三方大模型 API（如 OpenAI API / Gemini Paid API）**，也不将独立 Python 脚本伪装成具备多模态语义推理能力，而是建立清晰的二元协同边界：

| 执行层 | 对应组件 | 实际承担职责 | 网络与费用特征 |
| :--- | :--- | :--- | :--- |
| **本地确定性引擎（Python CLI）** | `python -m src.cli`<br>(`src/evidence_integrity.py`, `src/process_lock.py`, `src/knowledge/*`) | 1. 跨进程文件锁 `WhisperProcessLock` 与 SQLite 任务恢复；<br>2. `manifest.json` 逐文件 SHA-256 完整性校验与 S1 旧包诚实迁移；<br>3. 只读字幕简繁标准化、有证据支撑的术语纠偏及 `correction_log.json` 记录；<br>4. 不可信输入提示词注入隔离与敏感凭据脱敏；<br>5. 云端授权门禁拦截（未获授权返回退出码 `4`）；<br>6. Pydantic 强类型校验、Obsidian Markdown 草稿渲染（`review/<job_id>/`）与 12 项确定性质量门禁审计（`review_report.json`）。 | **100% 纯本地执行，0 网络上传，0 API 费用**。在无云端规格输入时（`--mode local_extractive`）诚实输出纯抽取式时间轴草稿。 |
| **Antigravity 多模态会话层** | 当前会话主控 Agent + 局部识图子代理 + `.agents/skills/video-to-obsidian/SKILL.md` | 1. 向用户履行第 8 节数据授权告知义务并获取明确授权；<br>2. 多模态逐帧核验 `frames/*.jpg` 中的 PPT 文字、数据表格与软件后台界面；<br>3. 对比语音字幕与课件画面差异，提炼章节、核心陈述、单一概念原子知识、SOP、案例、批判性独立判断、业务场景行动方案与单选题测评，组装结构化 `curated_spec.json` 交由 Python CLI 执行确定性核验与渲染。 | **复用当前 Antigravity 会话原生能力，0 额外 API 成本**；仅在用户显式授权后读取本地字幕与关键帧截图（绝不上传原视频，产物绝不上传 GitHub）。 |

---

## 2. 云端模型数据处理授权门禁实测验证

在默认配置 `allow_cloud_media_upload = false` 下，`src/knowledge/evidence.py::check_cloud_model_authorization()` 严格区分三类处理层级：

1. **`local_whisper`**：本地 CTranslate2 语音转写，纯本地运行，直接放行；
2. **`local_deterministic`**：`generate-knowledge --mode local_extractive`，纯本地脚本校验与抽取，直接放行；
3. **`antigravity_cloud_multimodal`**：
   - 若针对真实课程数据调用且未附带用户明确授权标志（`UserCloudAuthorization(granted=True)` / `--user-cloud-authorized`），立即阻断处理，不创建任何知识草稿，输出 `status = "pending_authorization"`（CLI 退出码 `4`），并列出需向用户告知的数据类型、处理目的与目标服务；
   - 在本次 S2 真实课程《5.1688产品内功.mp4》验收中，系统先通过交互卡片明确向用户披露了数据类型（621 条本地字幕与 23 张课件关键帧，不含原视频）、处理目的（视觉核验与本地 `review/` 知识草稿生成）及目标服务（当前 Google Antigravity 云端多模态会话），在获得用户明确勾选授权后才执行多模态分析与草稿生成。

---

## 3. 升级后的统一 CLI 命令清单

```powershell
Set-Location "E:\Video-to-Obsidian"

# 1. 生成或复用带 manifest.json (schema v2) 的本地视频证据包
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\5.1688产品内功.mp4"

# 2. 独立校验视频证据包完整性（对历史 S1 证据包可加 --migrate-legacy-s1 安全生成迁移清单）
.\.venv\Scripts\python.exe -m src.cli verify-evidence --job-id "job_20261210_013001_25018505" --migrate-legacy-s1

# 3. 基于 Antigravity 多模态提炼规格生成完整 S2 Obsidian 知识草稿包（停留在 review/<job_id>/）
.\.venv\Scripts\python.exe -m src.cli generate-knowledge `
  --job-id "job_20261210_013001_25018505" `
  --domain "1688" `
  --curated-spec "<curated_spec.json>" `
  --user-cloud-authorized `
  --business-context "1688拖把配件店铺"

# 4. 纯本地离线确定性抽取草稿模式（无需云端授权，供离线环境或快速冒烟使用）
.\.venv\Scripts\python.exe -m src.cli generate-knowledge `
  --job-id "<job_id>" `
  --domain "general" `
  --mode local_extractive
```

---

## 4. Antigravity 项目级 Skill 升级与识别说明

- **文件路径**：`.agents/skills/video-to-obsidian/SKILL.md`
- **S2 升级内容**：已完整纳入本地视频输入 → 证据包生成 → `verify-evidence` 完整性校验 → 云端授权门禁检查 → 多模态视觉/字幕核验与 `generate-knowledge` 草稿生成 → 12 项质量门禁核查 → **严格停止于 `review/<job_id>/`（禁止正式 Vault 写入）** 的全链路规约。
- **跨工作区识别边界如实记录**：当用户在 Antigravity 中直接打开 `E:\Video-to-Obsidian` 作为活动工作区时，`.agents/skills/video-to-obsidian/SKILL.md` 可被宿主自动发现；在跨盘工作区会话中，直接通过上述统一 CLI 即可完成同等可重复调用。
