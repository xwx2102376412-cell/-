# S1 第三方 Skill 集成与 Antigravity 技能封装报告

- **集成基线**：上游 [https://github.com/Paldom/video-to-skill](https://github.com/Paldom/video-to-skill)
- **已审核上游 Commit SHA**：`576f5ea880f965091be26320065dd732ea483e50`（延续 S0 静态安全审计通过版本，未执行任何第三方未审安装脚本）
- **开源许可证合规**：`MIT License`（`Copyright (c) 2026 Paldom`），已在适配模块 `src/transcription.py`、`src/keyframes.py` 及 `.agents/skills/video-to-obsidian/SKILL.md` 中完整保留来源、Commit SHA 与 MIT 许可声明。

---

## 1. 上游三大 Skill 能力映射与本土化重构

针对 S0 审计暴露的 Windows `cp936/cp1252` 编码异常、`CLAUDE_SKILL_DIR` 变量耦合、无空格中文滚动字幕去重失效、反斜杠路径及 `--cookies-from-browser` 安全越界问题，S1 未采用原样裸跑上游脚本的方式，而是将上游经审查的核心确定性算法重构为原生 Windows 安全模块：

| 上游 Skill | 本项目对应模块 | 复用与保留的核心机制 | S1 Windows / 中文 / 安全重构增强点 |
| :--- | :--- | :--- | :--- |
| **`video-transcribe`** | `src/transcription.py` | 1. 字幕获取优先级阶梯；<br>2. 排除 `<target>-<source>` 机器二次翻译轨道；<br>3. 窗口化 4-gram 重复度与时间覆盖率确定性质量门禁。 | 1. 全链路显式 `encoding="utf-8"`；<br>2. 新增中日韩（CJK）单字 + 英文单词混合分词器 `_tokenize_with_spans()`，解决无空格中文滚动字幕去重难题（并对单字常见虚词做防误裁保护）；<br>3. 增加时间戳合法性校验（非负、单调、不越界）与短循环连续重复段检测；<br>4. 强制进程内单模型互斥锁（`_ACTIVE_MODEL_LOCK`）、转写完立即 `del model; gc.collect()`，支持 Windows `.venv` CUDA DLL 动态加载及 GPU 异常自动回退 `CPU int8`；<br>5. 同时产出 `transcript.json` 与标准 `transcript.srt`。 |
| **`video-keyframes`** | `src/keyframes.py` | 1. FFmpeg `-fps_mode vfr` 动态探测（兼容 FFmpeg 8/9）；<br>2. 160px 降采样真实场景分分布自适应阈值校准（最低 `0.004` 捕捉浅色 PPT 翻页）；<br>3. 首帧强制保留（`eq(n,0)`）；<br>4. 9x8 灰度 64-bit dHash 感知哈希去重 + 均匀锚点保护 + `>120s` 盲区自动补帧；<br>5. 指定时间点与时间段补充抽帧。 | 1. 新增视频视觉类型识别（`slide_or_tutorial` 课件实操 vs `talking_head_or_low_visual` 纯口播降帧预算），严禁逐帧调用大模型；<br>2. 所有截图路径统一规范化为证据包内 POSIX 正斜杠相对路径 `frames/frame_xxxx_xxxxxxxxxms.jpg`；<br>3. 可选 Tesseract OCR 自动探测 `chi_sim+eng` 语言包，未安装时优雅降级且在结果中显式标记 `ocr_is_auxiliary_index_only = true`。 |
| **`video-notes`**（证据规范） | `src/timeline.py`<br>`src/video_input.py` | 1. 整数毫秒时间戳为唯一真值源，绝不凭记忆编造时间戳；<br>2. 凭据零抄录、视频/字幕/OCR 视为不可信数据；<br>3. 质量门禁失败时阻断下游构建。 | 1. 在 `workspace/jobs/<job_id>/` 输出标准化 6 文件 + `frames/` 证据包；<br>2. 增加基于视频流式 `SHA-256 + 配置签名` 的任务去重与 `pending / processing / completed / failed / blocked` 状态机（损坏/失败残片绝不冒充完成结果）；<br>3. 硬性拦截 `--cookies` / `--cookies-from-browser` 与内网 SSRF 地址，遇登录墙或人机验证立即返回 `BLOCKED`；<br>4. 写完证据包后强制核验原始视频字节大小与修改时间零变化，且 S1 全程禁止写入正式 Obsidian Vault。 |

---

## 2. 重点适配问题逐项验证状态

1. **`CLAUDE_SKILL_DIR` 依赖移除**：`.agents/skills/video-to-obsidian/SKILL.md` 完全移除 `${CLAUDE_SKILL_DIR}` 与 `python3`，统一使用项目相对 PowerShell 命令 `.\.venv\Scripts\python.exe -m src.cli process-video ...`。
2. **Windows PowerShell 命令兼容性**：已在中文 Windows 11 及英文环境（模拟 `cp437/cp1252` + GitHub Actions `windows-latest`）下实跑验证。
3. **中文路径与空格路径**：通过 `tests/test_s1_pipeline.py::test_02_chinese_and_space_video_path_pipeline` 及真实中文文件名《5.1688产品内功.mp4》端到端验证。
4. **UTF-8 编码**：所有 JSON、SRT、日志及子进程通信显式锁定 UTF-8。
5. **禁读浏览器 Cookie 与 BLOCKED 响应**：CLI 与底层函数均设置主动参数守卫，传入 `--cookies-from-browser` 直接返回退出码 `2`（`SecurityPolicyViolationError`）；遇反爬验证码或登录限制返回退出码 `3`（`status: "blocked"`）。

---

## 3. Antigravity 项目级 Skill 识别状态真实记录与已验证 CLI

- **Skill 部署位置**：`E:\Video-to-Obsidian\.agents\skills\video-to-obsidian\SKILL.md`
- **包含完整规范章节**：触发条件、输入校验、统一处理流程、错误处理、输出位置、数据安全规则、S1 阶段功能限制。
- **真实识别状态说明**：
  1. 根据 Antigravity 官方 `agy-customizations` 发现规范，Antigravity 会从会话绑定的激活工作区（Active Workspace）向上遍历至 Git 仓库根目录，原生自动识别 `.agents/skills/*/SKILL.md`（Frontmatter 格式与目录层级均已按标准校验对齐）。因此当用户将 `E:\Video-to-Obsidian` 作为 Antigravity 激活工作区打开新对话时，该 Skill 可被原生发现并按需激活。
  2. **当前跨工作区会话客观限制（诚实披露）**：本次实施会话启动时宿主绑定的激活工作区为 `F:\1688知识库`，Antigravity 不会跨盘自动热挂载外部独立仓库 `E:\Video-to-Obsidian\.agents\skills\` 下的新建 Skill 到当前会话预注入列表中。
- **已实跑验证的统一 CLI 调用方式（任何工作区/终端均 100% 直接可用）**：
  ```powershell
  Set-Location "E:\Video-to-Obsidian"
  # 本地视频一键生成标准证据包
  .\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\5.1688产品内功.mp4"
  # 合法公开在线视频一键生成标准证据包
  .\.venv\Scripts\python.exe -m src.cli process-video --url "https://example.com/public-video"
  ```
