# S0 外部代码审核缺陷修复报告（S0 Remediation Report）

- **项目名称**：`Video-to-Obsidian`
- **外部初审基线 Commit**：`9adc122eb7ffff16607663b806a18123b0ebc8f6`（初审评分：`82/100`，结论：暂不允许进入 S1）
- **修复范围声明**：仅执行 S0 缺陷闭环修复与安全加固，未扩充 S1 功能范围，未下载任何 Whisper 模型，完整保留用户现有项目路径 `E:\Video-to-Obsidian` 与知识库路径 `E:\Obsidian-Knowledge-Vault`（零覆盖、零删除既有知识库文件）。

---

## 1. 审核问题逐项修复对照表

| 审核编号 | 问题描述 | 涉及修改 / 新增文件 | 修复方法摘要 | 对应回归测试证据 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :---: |
| **P0-01** | Vault 路径安全边界（根目录/上级目录重解析点、Windows 非法名称、硬链接、覆盖授权及 TOCTOU 边界） | `src/paths.py`<br>`src/__init__.py`<br>`tests/test_paths.py`<br>`docs/ARCHITECTURE.md` | 1. 新增 `validate_no_reparse_in_ancestors()` 与 `is_reparse_point()`（结合 `os.lstat` `FILE_ATTRIBUTE_REPARSE_POINT`、`is_symlink`、`is_junction` 及词法路径与 `resolve()` 等价核对），从盘符根起逐级拦截 Vault 上级祖先目录、Vault 根目录及内部全部子路径的重解析点；<br>2. 新增 `validate_single_segment_name()`，拦截设备保留名（含扩展名及上标变体）、尾随空格、尾随句点、控制字符、非法字符与 ADS（`:`）；<br>3. 默认采用 `os.open(..., O_CREAT \| O_EXCL)` 内核原子独占创建；S0 下未经 `overwrite_authorized=True` 双重确认调用 `allow_overwrite=True` 直接抛 `PermissionError`；<br>4. 即使显式授权覆盖，检测到 `st_nlink > 1`（硬链接）立即抛 `PathBoundaryError` 拒绝覆写；<br>5. 在模块文档与架构文档中如实披露 Windows 用户态字符串打开的微秒级 TOCTOU 客观限制。 | `test_vault_root_junction_rejected`<br>`test_vault_ancestor_junction_rejected`<br>`test_vault_subdir_junction_rejected_both_external_and_internal`<br>`test_windows_illegal_paths_and_names_rejected`<br>`test_existing_file_protection_and_unapproved_overwrite_blocked`<br>`test_existing_hardlink_protection`<br>`test_directory_redirection_and_target_is_directory_blocked` | **已修复** |
| **P1-01** | 环境检测脚本包含硬编码机器结论且未将 `nvcc` 与 GPU 运行库分开检测 | `scripts/check_environment.ps1`<br>`docs/S0_ENVIRONMENT_REPORT.json`<br>`docs/S0_ENVIRONMENT_REPORT.md`<br>`HANDOVER.md`<br>`tests/test_environment.py` | 1. 移除脚本内全部硬编码硬件型号、内存描述、缓存路径与历史 D 盘选盘文案（历史选盘背景仅保留于 `HANDOVER.md`）；<br>2. 封装 `Invoke-ExternalCapture` 统一检查外部命令 `$LASTEXITCODE`，失败或缺失一律输出 `unknown`；<br>3. 实时读取 `Win32_ComputerSystem.TotalPhysicalMemory` 与 `Win32_OperatingSystem` 动态计算物理总内存与硬件保留内存；<br>4. 将 `CUDA Toolkit (nvcc)` 检测与 `cuBLAS`（`cublas64_*.dll`）、`cuDNN`（`cudnn*.dll`）动态库搜索及 `.venv` 推理包探测彻底拆分独立呈现；<br>5. 问题与建议完全由实时阈值分支生成，重新生成真实报告。 | `test_dynamic_environment_report_no_hardcoding_and_decoupled_cuda` | **已修复** |
| **P1-02** | Python 与 PowerShell 配置解析双轨分歧及目录合法性/重叠校验不足 | `src/config.py`<br>`scripts/bootstrap.ps1`<br>`scripts/check_environment.ps1`<br>`tests/test_config_and_bootstrap.py` | 1. 为 `src/config.py` 增加 CLI（`python -m src.config --json`），作为 Python 与所有 PowerShell 脚本的唯一配置解析源，移除 PowerShell 正则读 TOML；<br>2. 强制校验全部 8 个运行数据目录严格位于 `project_root` 内部，严禁越出项目范围；<br>3. 强制禁止 `vault_path` 与 `project_root` 或任何运行目录重叠，禁止各阶段目录与 `model_cache_dir` 互相重叠；<br>4. 强制校验 `review_mode` 与 `source_video_retention` 枚举值，拒绝 Windows 盘符相对路径（`C:foo`）与无盘符根路径（`\foo`）；<br>5. 当本地 `config/settings.toml` 非法时直接抛 `ConfigValidationError`，绝不静默回退至模板或其他目录。 | `test_config_rejects_runtime_dir_escaping_project_root`<br>`test_config_rejects_vault_or_stage_directory_overlap`<br>`test_config_rejects_invalid_enums_and_drive_relative_paths`<br>`test_config_never_silently_falls_back_on_broken_local_settings`<br>`test_python_cli_config_json_matches_dataclass` | **已修复** |
| **P1-03** | 全新 Git 克隆目录无法完整恢复 5 份 Vault 基础模板，且缺少依赖完整性检查与异常失败码 | `src/bootstrap_support.py`<br>`scripts/bootstrap.ps1`<br>`config/obsidian_seed/*`<br>`tests/test_config_and_bootstrap.py` | 1. 在仓库 `config/obsidian_seed/` 内置 5 份不含任何真实私人知识的通用 UTF-8 种子模板；<br>2. `bootstrap.ps1` 增加 `.venv` 解释器与 `pip` 完整性校验、`importlib.metadata` 精确核对 `requirements.txt`（已满足时跳过重复安装）及强制 `python -m pip check`；<br>3. 通过 `src.bootstrap_support` 在创建 Vault 前后执行重解析点安全检查，Vault 不可创建或存在 Junction 时明确返回非零退出码中止；<br>4. 仅对缺失的种子模板调用 `safe_write_vault_note(..., allow_overwrite=False)` 生成，已有模板与用户笔记零覆盖。 | `test_fresh_clone_full_bootstrap_and_second_run_idempotency`<br>`test_bootstrap_fails_when_vault_uncreatable_or_unsafe_junction` | **已修复** |
| **P1-04** | 缺少结构化真实测试证据记录与最小化可独立运行的 Windows CI 工作流 | `docs/S0_TEST_EVIDENCE.md`<br>`.github/workflows/s0-ci.yml` | 1. 使用 `.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s0-test-results.xml` 实跑全量测试，本地保留原始日志与 XML，在 `docs/S0_TEST_EVIDENCE.md` 固化脱敏证据、回归映射及开发排障修复记录；<br>2. 新增 `.github/workflows/s0-ci.yml`，在 `windows-latest` 上使用 `$RUNNER_TEMP` 临时隔离 Vault 与 FFmpeg 动态合成媒体运行全套初始化、环境检测、pytest 与安全扫描，完全不依赖真实知识库。 | 本地全量实跑 `23 passed` + GitHub Actions 工作流推送触发 | **已修复** |
| **Whisper 策略调整** | 4GB 显存与低可用内存下候选模型优先级偏激进 | `docs/ARCHITECTURE.md`<br>`HANDOVER.md` | 将 S1 测试顺序调整为：1) `small` (`CUDA int8_float16`) → 2) `medium` (`CUDA int8_float16`) → 3) `large-v3-turbo`（显存与兼容性允许时再测）→ 4) `small` (`CPU int8` 兜底）；明确所有候选均为“待 S1 实测验证”，并固化单任务串行、转写后显式释放资源、低内存降级中止与 GPU 异常自动回退原则。 | 架构文档审查核验 | **已修复** |
| **GitHub 提交安全检查** | 不能仅依赖 `.gitignore` 防护敏感内容上传 | `scripts/check_repo_security.py`<br>`AGENTS.md`<br>`tests/test_environment.py` | 新增 `scripts/check_repo_security.py` 主动审计 `git ls-files` 与 `git diff --cached`，独立拦截媒体、字幕、截图、私有 Vault、模型权重、私人配置、API Key/Token 正则、大文件及未脱敏主机/用户名，并纳入自动化测试与 CI 必过步骤。 | `test_gitignore_and_precommit_security_scanner` | **已修复** |

---

## 2. 遗留风险与客观边界说明

1. **Windows 用户态 TOCTOU 客观边界（已披露）**：
   - `src/paths.py` 已通过盘符根逐级 `lstat` 重解析点检查、逐级创建子目录、`O_CREAT | O_EXCL` 原子创建、`fstat` 硬链接计数核验及写后复检，将竞态窗口压缩至最小；但受限于标准 Python 在 Windows 上通过路径字符串而非内核 `OBJ_DONT_REPARSE` 句柄逐跳打开，若本机同时存在拥有目标盘目录写权限的恶意并发进程在微秒窗口内替换目录，理论上仍存在竞态可能。后续 S1+ 保持单任务串行写入并在专属本地磁盘运行，风险可控。
2. **Obsidian 图形界面首次打开待人工确认**：
   - `E:\Obsidian-Knowledge-Vault` 文件结构与权限均已实测正常，但为严守“不擅自修改 Obsidian 全局配置”原则，首次挂载仍待用户在 Obsidian GUI 中手动点击确认。
3. **本机可用物理内存偏低（约 2.5–3.2 GB 空闲）**：
   - 不影响 S0 验收，但构成 S1 视频转写阶段的主要运行期资源约束；已在架构层强制锁定单任务串行与 `small` 优先递进基准策略。
