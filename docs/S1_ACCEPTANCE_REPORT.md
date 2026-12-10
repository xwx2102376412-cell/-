# S1 阶段验收报告（S1 Acceptance Report — 视频处理引擎）

- **项目名称**：`Video-to-Obsidian`
- **当前阶段**：`S1`（本地视频处理引擎与标准化视频证据包流水线）
- **S0 审核基线**：`766ef888a38ff98b23b942272d867ae3c058a086`（S0 外部复审评分 94/100，`CONDITIONAL PASS`）
- **阶段最终结论**：**`PASS`**
- **指定远程 GitHub 仓库**：`https://github.com/xwx2102376412-cell/-.git`（默认分支：`main`）
- **本地工作目录 / 正式知识库**：`E:\Video-to-Obsidian` / `E:\Obsidian-Knowledge-Vault`（S1 严格保持正式 Vault 零写入、零修改）

---

## 1. S1 验收门禁全量核对表（对应任务书第 16 节）

| 序号 | 门禁要求 | 核验状态 | 实测证据与对应产物 |
| :---: | :--- | :---: | :--- |
| 1 | S0 遗留两项安全问题已修复（`S0-R01`、`S0-R02`） | **PASS** | `scripts/check_repo_security.py` 升级为 `git ls-files --stage -z` + `git cat-file --batch` 直接审计 Git Index 暂存区 Blob；`scripts/bootstrap.ps1` 在创建任何目录/`.venv` 前校验项目根及祖先链重解析点；`tests/test_s0_remediation_gates.py` 6 项回归测试全过 |
| 2 | Whisper 真实安装成功 | **PASS** | `.venv` 安装 `faster-whisper==1.2.1`、`ctranslate2==4.9.2`、`onnxruntime==1.32.0`、`av==15.1.0`、`yt-dlp==2026.12.6` 及 `.venv` 内受控 CUDA 12 Wheel（`pip check` 零冲突） |
| 3 | 至少一种本地推理方案实际完成中文语音转写 | **PASS** | `Systran/faster-whisper-small`（`CUDA int8_float16`）在 29.38s 人工参考基准样本（`RTF=0.0821`、`CER=0.88%`）与 25m56.6s 真实课程视频（`RTF=0.0757`，`621` 段字幕）均实测通过 |
| 4 | `CPU INT8` 兜底经过实际验证 | **PASS** | 基准样本实测 `CPU int8`（`RTF=0.3620`、`CER=0.88%`）、`test_18` 真实 `CPU int8` 端到端神经转写集成测试与 `test_13` GPU 异常自动回退测试均实测通过 |
| 5 | 带时间戳字幕正确生成 | **PASS** | 自动输出毫秒级 `transcript.json` 与标准 SubRip `transcript.srt`（UTF-8），通过单调性与覆盖率校验 |
| 6 | 关键帧真实提取成功 | **PASS** | `src/keyframes.py` 实现动态类型判断、首帧保留、FFmpeg 场景检测、aHash 去重、长间隙补帧与指定时间戳/区间抽帧；真实课程成功提取 `23` 张 1080p 幻灯片/表格关键帧 |
| 7 | 时间轴对齐正确 | **PASS** | `src/timeline.py` 按相邻关键帧时间窗口对齐全部转写字幕与可选 OCR 字段，无虚构时间戳，包内截图全部采用安全相对路径 `frames/frame_XXXX_...jpg` |
| 8 | 标准证据包能够生成 | **PASS** | `workspace/jobs/<job_id>/` 完整生成 `metadata.json`、`transcript.json`、`transcript.srt`、`timeline.json`、`quality_report.json`、`processing_report.json` 与 `frames/` |
| 9 | Antigravity Skill 或统一 CLI 可完成视频处理 | **PASS** | 统一 CLI `python -m src.cli process-video --input / --url` 实测通过，并建立项目级 `.agents/skills/video-to-obsidian/SKILL.md`（真实识别边界已如实记录于 `docs/S1_SKILL_INTEGRATION_REPORT.md`） |
| 10 | 质量失败能够被识别并阻止正式入库 | **PASS** | 空转写、无音轨无字幕、循环复读幻觉、时间戳异常均标记 `quality_status = "fail"`，且 S1 所有证据包强制 `eligible_for_vault = false` |
| 11 | 原始视频不被修改或删除 | **PASS** | 实测处理前后对比原视频字节数、修改时间戳（`mtime_ns`）与 `SHA-256` 100% 一致 |
| 12 | 不存在未经授权的媒体上传或 Cookie 读取 | **PASS** | 全程纯本地处理（`allow_cloud_media_upload = false`），硬编码拦截 `--cookies` / `--cookies-from-browser`，登录墙与验证码直接归类 `blocked` |
| 13 | 全部关键自动化测试通过 | **PASS** | `44` 项自动化测试 `44 passed, 0 failed, 0 skipped`（退出码 `0`），详见 [docs/S1_TEST_EVIDENCE.md](S1_TEST_EVIDENCE.md) |
| 14 | GitHub Actions 运行通过 | **PASS** | `.github/workflows/s0-ci.yml` 在 `windows-latest` 执行安全扫描与合成媒体全链路测试（详见最终报告 CI 状态） |
| 15 | 真实课程视频验收完成（任务 K） | **PASS** | 对用户放入 `inbox/` 的真实课程《5.1688产品内功.mp4》（`1556.622s`）完成端到端证据包输出与重复提交秒级复用验证，所有产物仅保留在本地 |

---

## 2. 真实课程视频验收脱敏摘要（任务 K）

> **隐私安全声明**：真实课程原片、转写字幕（`transcript.json` / `.srt`）、时间轴与 `23` 张高清截图仅保存在本机 `E:\Video-to-Obsidian\workspace\jobs\job_20261210_013001_25018505\`，已被 `.gitignore` 与 `scripts/check_repo_security.py` 双重排除，绝不上传 GitHub。此处仅记录脱敏技术指标与客观质量评估。

- **输入样本**：`inbox/5.1688产品内功.mp4`
  - 文件大小：`173,580,628 bytes`（`165.54 MiB`）
  - `SHA-256`：`ffcd53e6f97b26a2d216bc637c7fe7dc6d1f03e22b5b7fd6b13f3dc20adfd160`
  - 媒体规格：`1920x1080`（1080p），`30.0 fps`，`H.264` 视频流 + `AAC` 双声道 `44.1 kHz` 音频流，无内嵌字幕流，总时长 **`1556.622 秒`（25 分 56.6 秒）**。
- **执行性能与任务去重表现**：
  - 首轮完整处理总耗时：**`244.549 秒`**（约 4 分 05 秒完成近 26 分钟 1080p 视频全流程）：
    - `probe_metadata`：`0.582s`
    - `transcription`（16kHz 音频提取 + `faster-whisper-small` `CUDA int8_float16` 推理 + 模型释放）：**`117.895s`**（端到端实测 `RTF = 0.0757`，相当于 **13.20 倍实时速度**，零 GPU 报错或回退）
    - `keyframes`（1080p 动态分类 + 场景阈值校准 `0.02113` + 关键帧提取与去重）：`125.992s`
    - `timeline_and_bundle`：`0.064s`
  - 二次重复提交同一视频（去重验证）：直接命中 `dedup_key = 919e33542f4c2c9ec5ceb8e9be48235a`，毫秒级校验已有证据包完整性并直接复用，未重复执行转写与抽帧。
- **证据包质量指标与真实转写局限说明（如实记录，不虚构 CER）**：
  - 因该真实课程无人工逐字校对参考文本，严格遵循任务书规定**不虚构、不报告该样本的 CER 数值**。
  - **定量质量指标**：共生成 **`621` 条**带毫秒时间戳的字幕片段（`2,483` 行 SRT），有效字符 **`6,487` 字**（中文字符 `6,380` 字，语速 `250.04` 字/分钟），语音时间轴覆盖率 **`99.55%`**，片段重复率仅 **`4.71%`**（最大连续重复段 `2`），质量门禁判定 `overall_status = "pass"`。
  - **关键帧与时间轴**：识别为 `slide_or_tutorial`（课件/实操教程类），提取并保留 **`23` 张** 1080p 关键帧（覆盖课程标题页、核心概念页、产品内功与店铺内功指标表格页及长间隔补帧），与 `621` 条口播片段在 `timeline.json` 中完成 100% 归属窗口对齐；本机未安装系统级 Tesseract，已按设计记录 `ocr_available = false`（`tesseract_not_installed`）优雅降级。
  - **客观观察到的真实语音转写特征（供 S2 知识提炼针对性处理）**：
    1. *局部简繁字符切换*：由于开启 `condition_on_previous_text=False` 防止长音频复读幻觉，每 30 秒解码窗口独立重置上下文时，个别片段会出现繁体字输出（如“實操乾貨”“內功養成”），语义与时间戳完全准确，建议在 S2 文本规范化阶段做确定性繁简统一或提示词约束。
    2. *垂直领域同音词替换*：`small`（244M）纯声学转写在无领域词表纠偏时存在少量电商术语同音字（如将口播“1688诚信通”识别为“1688陈心通”、将“交易勋章”识别为“教育薪账”）。这一真实观察直接验证了本架构“字幕 + 关键帧原图双证据交叉核验”的必要性——课件画面原图保留了准确的表格文字，S2 提炼知识时必须结合关键帧视觉证据核对专业术语，对存疑术语标记 `unverified`。
- **零副作用验证**：处理前后对比原视频 `5.1688产品内功.mp4` 字节与 `SHA-256` 分毫未变；正式知识库 `E:\Obsidian-Knowledge-Vault` 目录树快照 100% 一致（`vault_write_performed = false`）。

---

## 3. S1 交付与更新文件清单

- **S0 遗留修复与初始化加固**：`scripts/check_repo_security.py`、`scripts/bootstrap.ps1`、`src/bootstrap_support.py`、`tests/test_s0_remediation_gates.py`
- **S1 视频处理核心模块**：`src/video_input.py`、`src/transcription.py`、`src/keyframes.py`、`src/timeline.py`、`src/cli.py`、`src/__init__.py`
- **项目级 Skill 与依赖清单**：`.agents/skills/video-to-obsidian/SKILL.md`、`requirements.txt`、`requirements-cuda.txt`
- **自动化测试与 CI**：`tests/test_s1_pipeline.py`、`tests/test_environment.py`、`.github/workflows/s0-ci.yml`
- **工程文档与报告**：`docs/S1_WHISPER_BENCHMARK.md`、`docs/S1_SKILL_INTEGRATION_REPORT.md`、`docs/S1_TEST_EVIDENCE.md`、`docs/S1_ACCEPTANCE_REPORT.md`、`README.md`、`AGENTS.md`、`HANDOVER.md`、`docs/ARCHITECTURE.md`

---

## 4. S2 准入建议

S0 遗留两项安全门禁与 S1 全部核心功能、CPU 兜底验证、44 项自动化测试及 26 分钟真实 1688 课程视频本地证据包验收均已圆满通过。**建议在通过本次 ChatGPT 外部代码审核后准入 S2（知识提炼与结构化草稿生成）阶段**。当前严格停机等待外部审核，绝不自行进入 S2。
