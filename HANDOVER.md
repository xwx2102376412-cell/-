# HANDOVER.md — Video-to-Obsidian S1 交接与 S2 准备指南

## 1. 当前阶段状态（S1 视频处理引擎已完成，等待外部代码审核）

- **当前已完成阶段**：`S1`（本地视频处理引擎与标准化视频证据包流水线）
- **S0 外部复审基线**：`766ef888a38ff98b23b942272d867ae3c058a086`（评分 94/100，`CONDITIONAL PASS`；其两项前置遗留问题 `S0-R01`、`S0-R02` 已在本次 S1 启动第一时间闭环修复并通过 6 项专项回归测试）
- **当前本地项目路径**：`E:\Video-to-Obsidian`
- **当前本地正式知识库路径**：`E:\Obsidian-Knowledge-Vault`（S1 全程严格零写入、零修改，原有目录与模板 100% 完好）
- **指定远程 GitHub 仓库**：`https://github.com/xwx2102376412-cell/-.git`（默认分支：`main`）

### 历史选盘背景存档

S0 初始化时因 `D:` 盘剩余空间较小，经用户确认将工作区与正式知识库部署于 `E:` 盘。所有运行路径均由 `src/config.py` 动态读取，无任何硬编码盘符。

---

## 2. S1 已交付能力基线

1. **前置安全门禁闭环（`S0-R01` & `S0-R02`）**：
   - `scripts/check_repo_security.py` 现通过 `git ls-files --stage -z`（NUL 分隔）与 `git cat-file --batch` 直接扫描 Git Index 暂存区真实待提交 Blob，即使工作区已被修改或删除仍可准确拦截暂存敏感内容，并与未暂存工作区告警清晰分离；
   - `scripts/bootstrap.ps1` 在创建任何目录、`.venv` 或配置文件前率先执行 PowerShell 原生 `ProjectRoot` 及祖先链重解析点/Junction/`subst` 虚拟盘预检。
2. **本地语音识别与 `CPU INT8` 兜底（`src/transcription.py`）**：
   - 确立并实测验证 `Systran/faster-whisper-small`（Revision `536b0662742c02347bc0e980a01041f333bce120`）为默认模型，权重缓存于 `data/models/`；
   - 通过 `.venv` 内可选 CUDA 12 运行库 Wheel（`requirements-cuda.txt`）实现免系统级 CUDA Toolkit 的 GPU 加速（基准样本 `RTF = 0.0821`，显存峰值 `428 MiB`，`CER = 0.88%`）；
   - `CPU int8` 独立可用（`requirements.txt` 零 CUDA 强制依赖，基准样本 `RTF = 0.3620`），且 GPU 异常时自动回退至 `CPU int8` 并记录精确 `fallback_reason`；
   - 实现三级字幕优先级（人工外挂字幕 > 原语言非机翻字幕轨 > 本地 Whisper）、无空格中文滚动字幕去重与转写质量门禁（`pass` / `warning` / `fail`）。
3. **场景关键帧、时间轴对齐与任务去重（`src/keyframes.py` + `src/timeline.py` + `src/video_input.py`）**：
   - 支持 MP4/MKV/MOV/WebM 等格式只读探测、SHA-256 指纹、受控 `yt-dlp` 在线采集（硬编码禁用浏览器 Cookie，登录墙/验证码标记 `blocked`）；
   - 自适应场景阈值校准、首帧保底、aHash 相似帧去重、长间隔补帧、可选 Tesseract OCR 优雅降级；
   - 生成 `workspace/jobs/<job_id>/` 标准 6 文件 + `frames/` 证据包，支持基于 `SHA-256 + 配置指纹` 的幂等复用与损坏半成品自动清理重跑。
4. **统一 CLI、项目级 Skill 与真实课程验收**：
   - 提供 `python -m src.cli process-video --input / --url` 与 `.agents/skills/video-to-obsidian/SKILL.md`；
   - 已完成真实课程《5.1688产品内功.mp4》（`1556.622s`，1080p）本地证据包生成（耗时 `244.549s`，`621` 段字幕、`23` 张关键帧，二次提交秒级去重复用），所有私人课程产物严格保留在本地。

---

## 3. 已知限制与待用户确认事项

1. **[待用户确认] Obsidian 桌面端首次打开正式知识库**：
   - 系统未修改 Obsidian 全局配置，请在 Obsidian 中通过「管理仓库 → 打开本地仓库」手动挂载 `E:\Obsidian-Knowledge-Vault`（S1 尚未向其中写入任何课程笔记）。
2. **Antigravity 跨工作区 Skill 自动发现边界**：
   - `.agents/skills/video-to-obsidian/SKILL.md` 在以 `E:\Video-to-Obsidian` 作为当前活动工作区时可被自动发现；若在其他盘符工作区会话中跨目录调用，请直接使用已验证的统一 CLI：`E:\Video-to-Obsidian\.venv\Scripts\python.exe -m src.cli process-video ...`。
3. **可选 Tesseract OCR 未安装**：
   - 按 S1 最小化系统改动决策，本机未安装系统级 Tesseract，流水线自动优雅降级（`ocr_available = false`）。S2 可直接利用多模态视觉能力读取证据包内 `frames/*.jpg` 高清关键帧核验画面文字与表格。
4. **真实长视频转写的简繁混排与领域同音词现象**：
   - 26 分钟真实课程实测显示，`faster-whisper-small` 在部分 30 秒独立窗口内会出现繁体中文字符及少量电商术语同音词（如“诚信通 -> 陈心通”“交易勋章 -> 教育薪账”）。**S2 实施建议**：在知识提炼前加入简繁标准化处理，并强制结合对齐后的关键帧画面原图（`timeline.json` 关联的 `frames/*.jpg`）交叉校验专业术语，严禁盲目采信纯语音同音错字。

---

## 4. S2 准入后的实施准备（严禁在通过外部代码审核前提前执行）

1. **S2 核心目标（知识提炼与草稿生成）**：
   - 读取 S1 生成的标准有效证据包（校验 `quality_report.json` 满足准入条件），结合字幕时间轴与关键帧画面证据，生成带时间戳溯源与证据分级标签（`source_supported` / `model_inferred` / `unverified`）的结构化课程笔记、原子知识卡与 SOP 草稿至 `review/` 目录（S2 仍须遵守先审后写红线）。
2. **永久 GitHub 阶段审核纪律**：
   - 每个阶段或修复完成后必须执行：全量 `pytest` → 更新文档与验收报告 → 运行 `scripts/check_repo_security.py --fail-on-worktree` 审计 Git Index 暂存区与工作区 → 按规范命名 Commit 并 Push 至 `origin/main`（严禁 `force push`） → 验证远端 SHA 与 GitHub Actions CI 状态 → 立即停机等待 ChatGPT 外部代码审核。
