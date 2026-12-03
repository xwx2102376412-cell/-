# Video-to-Obsidian

本地部署的视频知识库自动化系统（Windows + Google Antigravity + Python + Obsidian）。

通过 Antigravity 直接发送本地视频路径、受支持的在线视频链接，或（在后续阶段按需启用）放入本地 `inbox/` 目录，系统在本地完成语音转写、关键帧提取、证据对齐、知识提炼、安全与质量审核、去重关联，并将审核通过的结构化知识安全写入 Obsidian Vault。

> **当前项目阶段：S0（外部代码审核缺陷修复已完成，等待外部复审）**
> - 指定远程代码仓库：[https://github.com/xwx2102376412-cell/-.git](https://github.com/xwx2102376412-cell/-.git)（默认分支：`main`）
> - 本仓库仅跟踪工程源码、配置模板、通用 Vault 种子模板、自动化测试、CI 工作流与脱敏工程文档；任何原始音视频、字幕、截图、Whisper 模型权重、私人配置与正式 Obsidian Vault 均由 `.gitignore` 与 `scripts/check_repo_security.py` 双重拦截在本地。

---

## 1. 设计原则

- **模块化最小可用**：纯 Python 标准库底座 + 本地命令行工具链，不引入微服务、向量数据库、Web 管理后台或复杂 RAG。
- **证据优先**：每一条入库知识绑定精确毫秒/秒级时间戳与关键帧证据，严格区分「来源支持」「模型推断」与「外部验证」。
- **多层边界安全**：
  - 统一由 Python 标准库 `tomllib`（`src/config.py`）解析并校验全部路径，防止脚本与代码解析分歧；
  - 从盘符根逐级拦截符号链接、NTFS 目录联接（Junction）与重解析点，拦截设备保留名、尾随空格/句点、ADS 与硬链接篡改；
  - 默认独占创建模式（`O_CREAT | O_EXCL`），严禁未授权覆盖用户已有笔记，严禁自动删除原视频。
- **可重复初始化**：从任意全新 Git 克隆目录运行 `scripts/bootstrap.ps1`，即可自动构建验证 `.venv`（含 `pip check`）、创建目录结构并向目标新 Vault 非破坏性播撒 5 份通用基础模板。

---

## 2. 目录结构

### 项目工作区（`Video-to-Obsidian/`）

```text
Video-to-Obsidian/
├── .agents/
│   └── skills/                # 项目级 Antigravity Skills 挂载目录（S1 接入适配层）
├── .github/
│   └── workflows/s0-ci.yml    # 最小化 Windows GitHub Actions 自动验证工作流
├── config/
│   ├── settings.example.toml  # 可移植配置模板（本地 settings.toml 不入库）
│   └── obsidian_seed/         # 不含私人知识的 5 份通用 Obsidian 基础种子模板
├── src/
│   ├── config.py              # 统一 TOML 配置解析、边界重叠校验与 JSON CLI
│   ├── paths.py               # Vault 重解析点/Junction/硬链接/非法名称安全守卫
│   └── bootstrap_support.py   # 可重复初始化、依赖校验与 Vault 模板播撒支撑模块
├── scripts/
│   ├── bootstrap.ps1          # 幂等项目、虚拟环境与 Vault 初始化脚本
│   ├── check_environment.ps1  # 全动态实时软硬件与运行库检测脚本（零硬编码结论）
│   └── check_repo_security.py # 提交前与 CI 敏感数据/媒体/隐私主动安全扫描器
├── inbox/                     # 待处理视频投递目录（原始媒体不入库）
├── workspace/                 # 临时转写与抽帧工作目录
├── review/                    # 待审核草稿与证据包隔离目录
├── archive/                   # 已完成归档记录目录
├── failed/                    # 失败任务与隔离诊断目录
├── data/                      # 本地运行状态数据与模型缓存目录（data/models/）
├── tests/                     # pytest 自动化验证与外部审核回归测试套件
├── logs/                      # 本地运行与原始测试日志（不入库）
├── docs/                      # 架构、环境、Skill 兼容性、测试证据、修复报告与验收报告
├── AGENTS.md                  # AI Agent 安全红线与 GitHub 阶段审核永久执行规范
├── README.md                  # 项目说明文档
├── HANDOVER.md                # 阶段交接与 S1 实施手册
├── requirements.txt           # S0 可复现基础依赖清单
└── .gitignore                 # 11 类禁传文件保护规则
```

### 正式知识库（`Obsidian-Knowledge-Vault/`，独立于项目目录之外）

```text
Obsidian-Knowledge-Vault/
├── 00_知识导航/               # 知识库使用说明.md、知识导航.md
├── 01_来源笔记/               # 单视频完整溯源笔记
├── 02_原子知识/               # 独立可复用概念卡片
├── 03_实操SOP/                # 分步标准操作流程
├── 04_案例研究/               # 业务与技术实操案例
├── 05_学习测评/               # 关键问题与自测清单
├── 06_行动方案/               # 待执行动作与落地复盘
├── 07_待验证知识/             # 证据不足或待核实内容隔离区
├── 90_模板/                   # 基础课程笔记模板.md、基础原子知识模板.md、基础SOP模板.md
└── 99_附件/                   # 关联关键帧截图与静态附件
```

---

## 3. 快速使用（全新克隆恢复与 S0 验证）

### 3.1 一键可重复初始化（支持全新克隆与重复运行）

```powershell
# 创建/校验 .venv、校验 requirements.txt、执行 pip check，并安全初始化 Vault 目录与 5 份通用模板
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1 -VaultPath "E:\Obsidian-Knowledge-Vault"
```

如需固定本地路径配置，复制 `config/settings.example.toml` 为 `config/settings.toml`（已被 `.gitignore` 排除）并填写本机 `vault_path`：

```powershell
Copy-Item .\config\settings.example.toml .\config\settings.toml
.\.venv\Scripts\python.exe -m src.config --json
```

### 3.2 运行实时动态软硬件环境检测

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_environment.ps1
```

### 3.3 运行完整测试套件与提交前安全检查

```powershell
.\.venv\Scripts\python.exe -m pytest -v --junitxml=logs/s0-test-results.xml
.\.venv\Scripts\python.exe .\scripts\check_repo_security.py
```

---

## 4. 在 Obsidian 中首次打开正式知识库（待用户手动确认）

初始化流程不会修改 Obsidian 全局配置。首次使用请打开 **Obsidian** → 左下角 **「管理仓库（Manage vaults）」** → **「打开本地仓库（Open folder as vault）」** → 选择本地 Vault 目录完成挂载。

---

## 5. 核心文档索引

- 安全边界与永久 GitHub 规范：[AGENTS.md](AGENTS.md)
- 架构设计与 Whisper 候选测试策略：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- S0 实时动态环境报告（已脱敏）：[docs/S0_ENVIRONMENT_REPORT.md](docs/S0_ENVIRONMENT_REPORT.md)
- 上游 Skill 兼容性审计报告：[docs/S0_SKILL_COMPATIBILITY_REPORT.md](docs/S0_SKILL_COMPATIBILITY_REPORT.md)
- S0 真实测试证据摘要：[docs/S0_TEST_EVIDENCE.md](docs/S0_TEST_EVIDENCE.md)
- S0 外部审核缺陷修复报告：[docs/S0_REMEDIATION_REPORT.md](docs/S0_REMEDIATION_REPORT.md)
- S0 阶段验收报告：[docs/S0_ACCEPTANCE_REPORT.md](docs/S0_ACCEPTANCE_REPORT.md)
- 交接与 S1 推进指南：[HANDOVER.md](HANDOVER.md)
