# HANDOVER.md — Video-to-Obsidian S0 交接与 S1 实施指南

## 1. 当前阶段状态（S0 外部审核缺陷修复完成，等待复审）

- **当前阶段**：`S0`（环境检测、路径安全加固与可重复初始化）
- **外部初审基线**：`9adc122eb7ffff16607663b806a18123b0ebc8f6`（初审评分 82/100，已完成 `P0-01`、`P1-01`、`P1-02`、`P1-03`、`P1-04` 及安全/策略文档全量闭环修复）
- **当前本地项目路径**：`E:\Video-to-Obsidian`
- **当前本地正式知识库路径**：`E:\Obsidian-Knowledge-Vault`（不纳入 Git 仓库，所有已有文件完好保留）
- **指定远程 GitHub 仓库**：`https://github.com/xwx2102376412-cell/-.git`（默认分支：`main`）

### 历史选盘决策记录（仅作历史背景存档，不作为动态检测脚本输出）

S0 启动预检时，原建议盘符 `D:` 实测剩余空间较小（当时约 `53.91 GB`），经向用户汇报并获拍板确认，将本地工作目录与正式知识库统一部署在固定本地磁盘 `E:`（当时剩余约 `401.81 GB`）。动态环境检测脚本 `scripts/check_environment.ps1` 已完全移除此类历史静态叙述，改为纯粹按实时配置与实时磁盘数据输出。

---

## 2. S0 已交付与已加固能力基线

1. **P0-01 Vault 路径安全边界加固（`src/paths.py`）**：
   - 从盘符根逐级校验 Vault 祖先目录、Vault 根目录及内部相对路径的 `FILE_ATTRIBUTE_REPARSE_POINT` / `is_symlink()` / `is_junction()`，全面拦截根目录 Junction、上级目录 Junction 与子目录 Junction；
   - 强化拦截 Windows 设备保留名、尾随空格、尾随句点、控制字符、非法字符与 NTFS 备用数据流（ADS `:`）；
   - 保持 `O_CREAT | O_EXCL` 原子独占创建；未经 `overwrite_authorized=True` 明确授权一律拒绝覆盖；即使授权覆盖也强制拒绝覆写 `st_nlink > 1` 的硬链接文件，并诚实记录了用户态 TOCTOU 竞态窗口客观边界。
2. **P1-01 全动态环境检测（`scripts/check_environment.ps1`）**：
   - 移除全部硬编码硬件型号、容量与历史选盘结论；所有外部命令均检查退出码，失败或缺失统一输出 `unknown`；
   - 将 `CUDA Toolkit (nvcc)` 与 `cuBLAS / cuDNN` 推理运行库 DLL 及 Python 推理包检测完全解耦独立呈现。
3. **P1-02 统一配置解析与强边界校验（`src/config.py`）**：
   - Python `tomllib`（`python -m src.config --json`）作为 Python 与 PowerShell 的唯一权威配置源；
   - 强制校验运行目录不得越出 `project_root`、`vault_path` 与项目/运行目录零重叠、阶段目录互不重叠、枚举白名单合法、拒绝 Windows 盘符相对路径，且配置损坏时绝不静默回退。
4. **P1-03 全新克隆可重复初始化（`scripts/bootstrap.ps1` + `src/bootstrap_support.py` + `config/obsidian_seed/`）**：
   - 仓库内置 5 份不含私人知识的通用 Obsidian 种子模板；全新克隆目录可通过 `bootstrap.ps1` 一键恢复目录、构建验证 `.venv`、校验 `requirements.txt`、执行 `pip check`，并向新 Vault 安全生成 10 个目录与 5 份基础模板，二次运行零覆盖且不重装已满足依赖；Vault 不可创建或不安全时明确返回非零失败退出码。
5. **P1-04 真实测试证据、主动提交检查与最小 Windows CI**：
   - 本地保留 JUnit XML 与原始输出日志（`logs/`），脱敏测试证据写入 `docs/S0_TEST_EVIDENCE.md`；
   - 新增 `scripts/check_repo_security.py` 主动扫描 Git 跟踪与暂存区文件，不单靠 `.gitignore`；
   - 新增 `.github/workflows/s0-ci.yml` 最小 Windows CI 工作流（使用临时 Vault 与 FFmpeg 合成测试媒体）。

---

## 3. 待用户手动确认事项（图形界面操作）

- **[待确认] 在 Obsidian 中首次打开正式知识库**：
  - 为遵守不修改 Obsidian 全局配置原则，请在 Obsidian 桌面端通过「管理仓库 → 打开本地仓库」手动选中 `E:\Obsidian-Knowledge-Vault` 完成首次挂载确认。

---

## 4. S1 准入后的实施计划（严禁在通过外部复审前提前执行）

### 4.1 S1 Whisper 候选模型递进基准测试顺序（当前均未验证）

按 `docs/ARCHITECTURE.md` 第 3.2–3.4 节执行真实中文短样本基准测试，严格按以下顺序测试并根据实测结果决定最终模型（严禁预设模型已可运行）：

1. `small`：`CUDA int8_float16`
2. `medium`：`CUDA int8_float16`
3. `large-v3-turbo`：仅在前两项显存余量、内存水位与兼容性允许时再测试
4. `small`：`CPU int8` 兼容性兜底

强制遵守**单任务串行、转写后显式释放模型内存/显存、内存不足降级中止保护、以及 GPU/CUDA 异常自动回退 CPU 兜底**四项原则。

### 4.2 S1 待安装依赖清单

- **必选（`.venv` 内安装）**：`faster-whisper`、`yt-dlp[default]`（复用本机 `Node.js` 作为 JS 运行时，严禁启用 `--cookies-from-browser`）
- **GPU 运行库（按需在 `.venv` 内安装，非系统强制依赖）**：`nvidia-cublas-cu12`、`nvidia-cudnn-cu12`
- **可选增强**：`Tesseract OCR`（含 `chi_sim+eng` 语言包；缺失时优雅降级）

### 4.3 永久 GitHub 阶段审核纪律

任何阶段或修复任务完成后，必须依次执行：全量 `pytest` → 更新文档与验收报告 → 运行 `scripts/check_repo_security.py` 检查跟踪与暂存区 → 按规范命名 Commit 并 Push 至 `origin/main`（严禁 `force push`） → 验证远端与本地 Commit SHA 一致 → 立即停机等待 ChatGPT 外部审核。
