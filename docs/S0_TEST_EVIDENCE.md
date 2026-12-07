# S0 真实自动化测试证据摘要（S0 Test Evidence）

> 本文件记录 S0 外部代码审核修复后的真实本地自动化测试执行证据（已去除本机用户名与主机名等隐私信息）。原始 JUnit XML（`logs/s0-test-results.xml`）与原始控制台日志（`logs/s0-pytest-raw.log`）保留于本地 `logs/` 目录，按安全规范不上传至公共仓库。

---

## 1. 最终验证执行摘要

- **执行工作目录**：`E:\Video-to-Obsidian`
- **实际执行命令**：
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s0-test-results.xml
  ```
- **Python 与测试框架版本**：`Python 3.12.6`，`pytest-9.2.0`，`pluggy-1.7.0`
- **测试总数**：`23`
- **PASSED 数量**：`23`
- **FAILED 数量**：`0`
- **SKIPPED 数量**：`0`
- **执行退出码**：`0`

### 提交前主动安全检查执行记录

- **执行命令**：
  ```powershell
  .\.venv\Scripts\python.exe .\scripts\check_repo_security.py
  ```
- **执行结果**：`[repo-security-check] PASS: zero forbidden files, credentials, or PII leaks.`（退出码：`0`）

---

## 2. 全量测试用例清单与外部审核缺陷映射

### 2.1 `tests/test_paths.py`（8 项 — 对应 P0-01 及基础路径门禁）

| 测试用例名称 | 对应缺陷 / 门禁 | 真实验证内容 | 结果 |
| :--- | :--- | :--- | :---: |
| `test_chinese_and_space_paths_compatibility` | S0 基础门禁 / P1-02(8) | 临时构造含中文与空格的项目及 Vault 路径，验证 TOML 解析、目录创建与 UTF-8 读写一致 | `PASSED` |
| `test_configured_vault_structure_and_safe_write_cleanup` | S0 基础门禁 | 校验真实 Vault 10 个分类目录，写入临时探针后精确清理并校验前后目录树快照一致 | `PASSED` |
| `test_vault_root_junction_rejected` | **P0-01 (1, 3)** | 使用 `mklink /J` 将临时 Vault 根目录设为指向外部目录的 NTFS Junction，验证被 `PathBoundaryError` 拒绝且外部零写入 | `PASSED` |
| `test_vault_ancestor_junction_rejected` | **P0-01 (2, 3)** | 将临时 Vault 的上级父目录设为 NTFS Junction，验证祖先链重解析点检查立即阻断访问 | `PASSED` |
| `test_vault_subdir_junction_rejected_both_external_and_internal` | **P0-01 (3)** | 在临时 Vault 子目录分别建立指向外部与内部的 NTFS Junction，验证一律阻断重解析跳板 | `PASSED` |
| `test_windows_illegal_paths_and_names_rejected` | **P0-01 (4)** | 逐一验证 `CON/PRN/AUX/NUL/COM1/LPT9/CONIN$`、尾随空格、尾随句点、控制字符、非法符号、ADS（`:$DATA`）、盘符相对路径与 `..` 穿越全部被拒绝 | `PASSED` |
| `test_existing_file_protection_and_unapproved_overwrite_blocked` | **P0-01 (5, 7)** | 验证默认独占模式抛 `FileExistsError`；仅传 `allow_overwrite=True` 未传 `overwrite_authorized=True` 抛 `PermissionError`，原文件内容与修改时间分毫不变 | `PASSED` |
| `test_existing_hardlink_protection` | **P0-01 (6)** | 使用 `os.link` 建立指向临时外部敏感文件的硬链接，验证默认模式及显式授权覆盖模式（检测 `st_nlink > 1`）均拒绝覆写，外部文件完好无损 | `PASSED` |
| `test_directory_redirection_and_target_is_directory_blocked` | **P0-01 (3, 7)** | 验证目标是已存在目录时抛 `IsADirectoryError`，子目录被重定向为外部 Junction 时抛 `PathBoundaryError` | `PASSED` |

*(注：上表共 9 项函数——`test_paths.py` 实跑收集 9 项全部通过。)*

### 2.2 `tests/test_config_and_bootstrap.py`（7 项 — 对应 P1-02 与 P1-03）

| 测试用例名称 | 对应缺陷 / 门禁 | 真实验证内容 | 结果 |
| :--- | :--- | :--- | :---: |
| `test_config_rejects_runtime_dir_escaping_project_root` | **P1-02 (2, 3)** | 验证 `workspace_dir` / `model_cache_dir` 指向 `project_root` 外部时抛 `ConfigValidationError` | `PASSED` |
| `test_config_rejects_vault_or_stage_directory_overlap` | **P1-02 (4)** | 验证 `vault_path` 与项目根/`workspace` 重叠、以及 `workspace`/`review`/`model_cache` 互相重叠时全部拒绝 | `PASSED` |
| `test_config_rejects_invalid_enums_and_drive_relative_paths` | **P1-02 (5, 6, 7)** | 验证非法 `review_mode`、非法 `source_video_retention`、Windows 盘符相对路径 `E:foo` 与无盘符根路径 `\foo` 报错 | `PASSED` |
| `test_config_never_silently_falls_back_on_broken_local_settings` | **P1-02 (9)** | 当本地 `settings.toml` 损坏时明确抛 `ConfigValidationError`，绝不静默回退至 `settings.example.toml` | `PASSED` |
| `test_python_cli_config_json_matches_dataclass` | **P1-02 (1)** | 验证 PowerShell 调用的 `python -m src.config --json` 与 Python `load_settings()` 输出严格一致 | `PASSED` |
| `test_fresh_clone_full_bootstrap_and_second_run_idempotency` | **P1-03** | 在临时目录模拟全新克隆工作区与全新中文空格 Vault：首轮实跑创建 `.venv`、安装校验 `requirements.txt`、执行 `pip check`、生成 10 个目录与 5 份通用模板；二轮实跑验证跳过重复 `pip install` 且不覆盖用户已改模板与手写笔记 | `PASSED` |
| `test_bootstrap_fails_when_vault_uncreatable_or_unsafe_junction` | **P1-03** | 验证目标 Vault 路径被普通文件阻断无法创建、或目标 Vault 为 NTFS Junction 时，`bootstrap.ps1` 明确返回非零退出码且零越界写入 | `PASSED` |

### 2.3 `tests/test_environment.py`（7 项 — 对应 P1-01、S0 环境门禁与第 8 节提交安全检查）

| 测试用例名称 | 对应缺陷 / 门禁 | 真实验证内容 | 结果 |
| :--- | :--- | :--- | :---: |
| `test_venv_python_and_pip_executable` | S0 基础门禁 / P1-03 | 验证 `.venv` Python >= 3.11、`pip` 及 `pip check` 退出码为 0 | `PASSED` |
| `test_settings_example_and_local_load` | S0 基础门禁 | 验证配置模板与本地配置读取正常，监听与云上传默认关闭 | `PASSED` |
| `test_project_directory_structure_complete` | S0 基础门禁 / P1-03 / P1-04 | 验证标准目录、`config/obsidian_seed/` 5 份种子模板、`check_repo_security.py` 与 `.github/workflows/s0-ci.yml` 齐全 | `PASSED` |
| `test_ffmpeg_and_ffprobe_executable` | S0 基础门禁 | 验证 `ffmpeg` 与 `ffprobe` 可执行且退出码为 0 | `PASSED` |
| `test_ffmpeg_short_audio_and_video_processing` | S0 基础门禁 | 使用 `lavfi` 动态合成 1.2s 测试 MP4，`ffprobe` 校验音视频流，提取 16kHz 单声道 WAV 与 JPEG 关键帧 | `PASSED` |
| `test_dynamic_environment_report_no_hardcoding_and_decoupled_cuda` | **P1-01** | 扫描 `check_environment.ps1` 源码确认零硬编码机器结论；实跑脚本验证 `toolkit_nvcc_status` 与 `cublas_runtime_dll` / `cudnn_runtime_dll` 独立字段及报告脱敏 | `PASSED` |
| `test_gitignore_and_precommit_security_scanner` | **第 8 节提交安全** | 同时验证 `.gitignore` 与主动扫描器 `scripts/check_repo_security.py` 对全部禁传路径、模拟 API Key 与未脱敏用户名的拦截能力，并对当前仓库执行实盘扫描 | `PASSED` |

---

## 3. 修复过程中的测试失败原因与闭环修复记录

在本次回归测试开发与首轮实跑中，共捕获 2 处真实边界问题并已完成修复与复测验证：

1. **首轮失败 1：`test_fresh_clone_full_bootstrap_and_second_run_idempotency`**
   - **失败原因**：在模拟全新克隆目录首次创建空 `.venv` 后，`bootstrap.ps1` 在 `$ErrorActionPreference = "Stop"` 下调用 `python -m src.bootstrap_support check-reqs` 探测是否需要安装依赖；由于探测未通过时向 `stderr` 输出了提示且脚本使用了 `2>$null` 重定向，Windows PowerShell 5.1 将原生命令的 `stderr` 包装为终止性异常（`NativeCommandError`），导致脚本提前退出而未进入下一行的 `pip install -r requirements.txt`。
   - **修复措施**：将 `check-reqs` 探测结果改为输出至 `stdout` 并通过退出码 `2` 表达待安装状态，同时在 `bootstrap.ps1` 调用原生探测命令处局部使用 `$ErrorActionPreference = "Continue"` 精确捕获 `$LASTEXITCODE`。修复后全新 `.venv` 构建、依赖安装、`pip check` 及二轮跳过重装全部通过。
2. **首轮失败 2：`test_gitignore_and_precommit_security_scanner`**
   - **失败原因**：`scripts/check_repo_security.py` 中使用 `rel_posix.lstrip("./")` 归一化相对路径，Python `str.lstrip("./")` 按字符集剥离前导 `.`，将 `".env"` 误剥离为 `"env"`，导致单测样例 `".env"` 未命中精确禁传表。
   - **修复措施**：改为显式循环剥离前缀 `"./"` 并按文件名精确拦截 `.env`、`.env.*` 及含 `secret` 的敏感配置文件名。修复后全部 16 类禁传路径样例与实仓扫描 100% 通过。
3. **云端 GitHub Actions Windows CI 排障与修复记录**：
   - **CI 现象 1**：`windows-latest` 首轮在检查 FFmpeg 时因 `Select-Object -First 1` 提前关闭管道及预装差异报错；已改为从 GitHub 官方构建包拉取（若缺失）并直接检查完整命令退出码。
   - **CI 现象 2**：`windows-latest` 运行账户 `runneradmin` 超过 8 字符，Windows 将 `%TEMP%`（即 `pytest` 的 `tmp_path`）设为 DOS 8.3 短路径 `C:\Users\RUNNER~1\AppData\Local\Temp\...`，导致 `validate_no_reparse_in_ancestors()` 在比对词法字符串 `RUNNER~1` 与 `resolve()` 展开的长路径 `runneradmin` 时误判为跨边界重定向；同时英文版 Windows Server 默认控制台编码为 `cp1252`/`cp437`，在中文路径下调用 `pip` / Python 子进程未开启 UTF-8 I/O 时会触发 `charmap` 编码异常。
   - **修复措施**：在 `src/paths.py` 中对已验证非重解析点的真实目录逐级规范化展开 Windows 8.3 短名称（仍严格阻断任何 Junction/符号链接/`subst` 虚拟盘），并在 `bootstrap.ps1` 与 `check_environment.ps1` 入口显式设置 `[Console]::OutputEncoding = UTF8`、`PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8`，彻底打通英文系统区域下的中文路径兼容性。
