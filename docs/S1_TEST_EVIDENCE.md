# S1 真实自动化测试证据摘要（S1 Test Evidence）

> 本文件记录 S1 视频处理引擎及 S0 遗留前置安全修复（`S0-R01`、`S0-R02`）后的真实本地自动化测试执行证据（已脱敏去除本机用户名与主机名）。原始 JUnit XML（`logs/s1-test-results.xml`）与原始控制台输出（`logs/s1-pytest-raw.log`）保留于本地 `logs/` 目录，按安全规范不上传至公共仓库。

---

## 1. 最终验证执行摘要

- **执行工作目录**：`E:\Video-to-Obsidian`
- **实际执行命令**：
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s1-test-results.xml
  ```
- **Python 与测试框架版本**：`Python 3.12.6`，`pytest-9.2.0`，`pluggy-1.7.0`
- **测试总数**：`44`（完整保留 S0 原有 `23` 项 + 新增 S0 前置门禁 `6` 项 + 新增 S1 视频处理引擎 `15` 个测试函数覆盖任务 J 全部 `18` 项测试场景）
- **PASSED 数量**：`44`
- **FAILED 数量**：`0`
- **SKIPPED 数量**：`0`（本机含真实 `faster-whisper-small` 权重，`test_18` 真实神经网络转写集成测试实跑通过，零跳过）
- **执行总耗时**：`247.41s`（`0:04:07`，含全新克隆虚拟环境完整构建与真实 Whisper 神经网络中文转写）
- **执行退出码**：`0`

### 提交前主动安全检查执行记录

- **执行命令**：
  ```powershell
  .\.venv\Scripts\python.exe .\scripts\check_repo_security.py --fail-on-worktree
  ```
- **扫描机制**：通过 `git ls-files --stage -z`（NUL 分隔）与 `git cat-file --batch` 逐字节读取 Git Index 暂存区真实待提交 Blob，并对未暂存工作区跟踪/未忽略文件执行独立扫描。
- **执行结果**：`PASS`（零禁传媒体、零私人字幕/截图/模型、零密钥凭据、零本机用户名泄露，退出码 `0`）。

---

## 2. 新增测试用例与需求门禁映射

### 2.1 S0 遗留前置安全修复门禁（`tests/test_s0_remediation_gates.py` — 6 项）

| 测试用例名称 | 对应门禁 | 真实验证内容 | 结果 |
| :--- | :--- | :--- | :---: |
| `test_s0_r01_staged_secret_blocked_even_after_working_tree_cleaned` | **S0-R01 (1)** | 在临时 Git 仓库将含模拟密钥的文件 `git add` 入暂存区后立即清空工作区文件，验证扫描器读取 Git Index Blob 成功拦截 | `PASSED` |
| `test_s0_r01_clean_index_vs_dirty_unstaged_worktree_distinguished` | **S0-R01 (2)** | 验证暂存区干净、工作区未暂存文件含模拟敏感内容时，明确分离 `staged_violations=[]` 与 `worktree_warnings`（默认退出码 `0`，加 `--fail-on-worktree` 退出码 `1`） | `PASSED` |
| `test_s0_r01_staged_forbidden_file_type_blocked_even_if_deleted_in_worktree` | **S0-R01 (3)** | 将禁传媒体文件（`.mp4`）暂存后从工作区物理删除，验证仍从 Git Index 拦截禁传类型 | `PASSED` |
| `test_s0_r01_nul_delimited_unusual_filenames_parsed_without_bypass` | **S0-R01 (4)** | 构造含中文、空格及特殊字符文件名并暂存，验证 `-z` NUL 分隔解析零转义漏检 | `PASSED` |
| `test_s0_r02_bootstrap_blocks_project_root_junction_before_creating_any_files` | **S0-R02 (1)** | 将 `-ProjectRoot` 设为指向空目标目录的 NTFS Junction，验证 `bootstrap.ps1` 在创建任何目录/`.venv`/配置前以非零码中止，目标目录保持 100% 为空 | `PASSED` |
| `test_s0_r02_bootstrap_blocks_project_ancestor_junction_before_creating_any_files` | **S0-R02 (2)** | 将 `-ProjectRoot` 的上级祖先目录设为 NTFS Junction，验证前置祖先链检查立即阻断且零文件落地 | `PASSED` |

### 2.2 S1 视频处理引擎全链路测试（`tests/test_s1_pipeline.py` — 15 项函数覆盖任务 J 第 1–18 项）

> **Mock 与真实模型区分声明（符合任务 J 规范）**：
> - `test_01` 至 `test_17` 使用 FFmpeg `lavfi` 实时合成真实容器音视频（MP4/MKV/WebM），仅在测试状态机流转、异常阻断或模拟 GPU 故障切换机制时注入确定性 Stub Runner（确保云端无模型权重的 GitHub Actions CI 不下载数百 MB 模型也能完整验证流水线与安全边界）。
> - **`test_18_real_local_faster_whisper_chinese_asr_integration` 绝不使用任何 Mock**，直接加载本地 `Systran/faster-whisper-small` 真实神经网络模型对中文普通话合成语音执行端到端音频提取与神经转写验证（仅在无本地模型缓存的无状态云端 CI 上自动标记 skip，在本机强制实跑通过）。

| 测试用例名称 | 对应任务 J 编号 | 真实验证内容 | 结果 |
| :--- | :--- | :--- | :---: |
| `test_01_video_file_detection_and_metadata_probe` | 任务 J (1) | 真实合成并探测 `.mp4`、`.mkv`、`.webm` 容器，校验 SHA-256、时长、分辨率、音视频流元数据 | `PASSED` |
| `test_02_chinese_and_space_video_path_pipeline` | 任务 J (2) | 在含中文与空格子目录（`中文 课程 目录 2026/第 01 讲 1688 产品内功.mp4`）跑通全套证据包生成与校验 | `PASSED` |
| `test_03_corrupted_and_empty_media_handling` | 任务 J (3) | 验证 0 字节空文件与伪造随机字节损坏 `.mp4` 均抛出 `CorruptedMediaError` 拒绝处理 | `PASSED` |
| `test_04_silent_no_audio_track_video_handling` | 任务 J (4) | 验证无音轨纯画面视频正常提取关键帧，转写质量标记为 `fail`（`no_audio_and_no_subtitles`）并阻止进入 S2/入库 | `PASSED` |
| `test_05_existing_subtitle_priority_and_machine_translation_rejection` | 任务 J (5) | 验证外挂人工 `.srt` 最高优先级直接命中（零调用 ASR），且显式拒绝将 `auto_translated` 机翻轨冒充原语言转写 | `PASSED` |
| `test_06_subtitle_timestamp_validation` | 任务 J (6) | 验证字幕解析过滤非法区间，且对时间戳倒挂（非单调递增）转写强制判定 `quality_status == "fail"` | `PASSED` |
| `test_07_chinese_space_free_rolling_caption_deduplication` | 任务 J (7) | 验证无空格中文滚动叠字字幕（前缀渐进与首尾重叠）去重合并准确率与首尾时间戳保持 | `PASSED` |
| `test_08_empty_and_looping_repetitive_transcript_rejected` | 任务 J (8) | 验证空转写与 Whisper 典型循环复读幻觉均被质量门禁判定 `fail`，且证据包标记不可入库 | `PASSED` |
| `test_09_real_scene_keyframe_extraction_and_timestamp_capture` | 任务 J (9) | 对三段色彩跳变真实视频执行 FFmpeg 场景变化抽帧、指定毫秒截图与时间区间补充采样，验证首帧保底与多场景捕获 | `PASSED` |
| `test_10_and_11_timeline_alignment_and_relative_path_safety` | 任务 J (10, 11) | 验证字幕与关键帧时间窗口精确对齐，且拦截 `..` 穿越与盘符绝对路径，确保 `timeline.json` 内全为包内安全相对路径 | `PASSED` |
| `test_12_duplicate_task_dedup_and_failed_partial_recovery` | 任务 J (12) | 验证同 SHA-256 视频二次提交直接复用有效证据包（零重复调用 ASR）；当残留半成品损坏时自动清理并重跑恢复 | `PASSED` |
| `test_13_gpu_failure_automatic_cpu_int8_fallback` | 任务 J (13) | 模拟 CUDA 运行期 `cublas64_12.dll` 异常，验证自动降级至 `CPU int8` 成功完成任务并如实记录 `fallback_reason` | `PASSED` |
| `test_14_and_15_authorization_restrictions_and_cookie_ban` | 任务 J (14, 15) | 验证非授权外部路径拒绝、Vault 内部路径拒绝、`file://`/`ftp://`/`localhost`/私网与链路本地 SSRF IP 阻断、登录墙/CAPTCHA 归类 `SourceBlockedError`（`blocked`），以及 Python API 与 CLI 双重拦截 `--cookies-from-browser` | `PASSED` |
| `test_16_and_17_original_video_unmodified_and_zero_vault_writes` | 任务 J (16, 17) | 对比处理前后原视频字节大小、`mtime_ns`、SHA-256 与正式 Vault 目录树快照，确认原视频零修改且正式 Vault 零写入（`ready_for_vault_write == False`） | `PASSED` |
| `test_18_real_local_faster_whisper_chinese_asr_integration` | **真实模型验证** | 调用真实 `Systran/faster-whisper-small`（`CPU int8`）转写中文语音视频，验证模型加载、中文语义识别、SRT 生成与资源释放全链路无 Mock 通过 | `PASSED` |

### 2.3 完整保留的 S0 基础与安全回归测试（23 项）

- `tests/test_paths.py`（9 项）：全部 `PASSED`
- `tests/test_config_and_bootstrap.py`（7 项）：全部 `PASSED`
- `tests/test_environment.py`（7 项，已扩展校验 S1 新增源码模块与 `.agents/skills/video-to-obsidian/SKILL.md`）：全部 `PASSED`

---

## 3. S1 测试开发过程中的问题发现与闭环修复记录

在 S1 测试实跑过程中，共捕获并闭环修复了 3 处真实工程缺陷：

1. **缺陷 1：`yt-dlp` PEP 440 日期版本号前导零比对不一致（`test_fresh_clone_full_bootstrap_and_second_run_idempotency`）**
   - **原因**：`requirements.txt` 固定 `yt-dlp==2026.12.6`（PyPI 标准归一化版本），但在全新 `.venv` 安装后 `importlib.metadata.version("yt-dlp")` 返回包内原始元数据字符串 `"2026.12.06"`（日期带前导零），原 `src/bootstrap_support.py` 采用纯字符串相等比较导致误报版本不匹配。
   - **修复**：在 `src/bootstrap_support.py` 中新增零第三方依赖的 `_normalize_pep440_version()`，按 PEP 440 规范对纯数字版本段去除前导零后再执行比对。修复后全新克隆构建与幂等复跑一次通过。
2. **缺陷 2：FFmpeg 9 多场景测试视频合成参数顺序错误（`tests/test_s1_pipeline.py::_synth_multi_scene_video`）**
   - **原因**：测试辅助函数将 `-f lavfi -i sine=...` 放在了 `-filter_complex ... -map [vout]` 之后，FFmpeg 9 将前一个 `-map [vout]` 解析为第二个输入源的输入选项而报错退出。
   - **修复**：统一将所有 `-i` 输入源置于 `-filter_complex` 与输出 `-map` 之前。
3. **缺陷 3：URL SSRF 私网 IP 拦截异常被 `except ValueError` 误捕获（`src/video_input.py::validate_online_url`）**
   - **原因**：`UnauthorizedMediaPathError` 继承自 `VideoInputError(ValueError)`；在解析字面量 IP 的 `try: ip_obj = ipaddress.ip_address(host) ... except ValueError:` 块内部直接抛出了 `UnauthorizedMediaPathError`，导致该安全异常被外层用于忽略普通域名的 `except ValueError:` 吞没。
   - **修复**：将 `try ... except ValueError:` 严格收窄为仅包裹 `ipaddress.ip_address(host)` 解析一行，将私网/环回/保留地址判断移至 `try` 块外部。修复后 `test_14_and_15_authorization_restrictions_and_cookie_ban` 全部 SSRF 用例精确拦截通过。
4. **云端 GitHub Actions Windows CI 解释器优先级修复（`scripts/bootstrap.ps1::Find-SystemPython311Plus`）**
   - **原因**：`windows-latest` 镜像预装 `py.exe` 启动器默认注册了旧版 `Python 3.11`（或 `3.14`），而 `actions/setup-python@v5` 配置的 `Python 3.12` 挂载于 `PATH`（`python.exe`）未写入注册表；原 `Find-SystemPython311Plus` 先查 `py -3.11` 导致 `.venv` 被创建为 `cp311`，与 `numpy==2.5.5`（要求 `>=3.12`）或 `ctranslate2==4.9.2`（`<=3.13`）预编译轮子失配。
   - **修复**：调整 `Find-SystemPython311Plus` 优先选用 `PATH` 上的 `Python 3.12/3.13` 解释器，再按 `-3.12 -> -3.13 -> -3.11` 顺序回退探测 `py` 启动器，确保本地与云端 CI 均精准命中 `Python 3.12`。
