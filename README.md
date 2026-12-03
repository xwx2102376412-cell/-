# Video-to-Obsidian

本地部署的视频知识库自动化系统（Windows + Google Antigravity + Python + Obsidian）。

通过 Antigravity 直接发送本地视频路径、受支持的在线视频链接，或（在后续阶段按需启用）放入本地 `inbox/` 目录，系统在本地完成语音转写、关键帧提取、证据对齐、知识提炼、安全与质量审核、去重关联，并将审核通过的结构化知识安全写入 Obsidian Vault。

> **当前项目阶段：S0（环境检测与项目初始化已完成，等待外部阶段审核）**
> - 指定远程代码仓库：[https://github.com/xwx2102376412-cell/-.git](https://github.com/xwx2102376412-cell/-.git)（默认分支：`main`）
> - 本仓库仅跟踪工程源码、配置模板、自动化测试与脱敏架构/验收文档；任何原始音视频、字幕、截图、Whisper 模型权重、私人配置与正式 Obsidian Vault 均严格隔离在本地不入库。

---

## 1. 设计原则

- **模块化最小可用**：纯 Python 标准底座 + 本地命令行工具链，不引入微服务、向量数据库、Web 管理后台或复杂 RAG。
- **证据优先**：每一条入库知识绑定精确毫秒/秒级时间戳与关键帧证据，严格区分「来源支持」「模型推断」与「外部验证」。
- **安全与防破坏**：视频与字幕一律视为不可信输入；不读浏览器 Cookie；不删原视频；不覆盖已有手写笔记；防 `..` 穿越与符号链接/目录联接越界。
- **中文与空格路径友好**：全链路显式 UTF-8 编码与 `pathlib` 规范化路径处理，原生兼容 Windows 中文及空格目录。
- **严格阶段审核门禁**：S0—S5 每阶段完成后必须通过自动化测试、脱敏检查、推送至指定 GitHub 仓库并经外部审核通过后，方可进入下一阶段。

---

## 2. 目录结构

### 项目工作区（`Video-to-Obsidian/`）

```text
Video-to-Obsidian/
├── .agents/
│   └── skills/          # 项目级 Antigravity Skills 挂载目录（S1 接入适配层）
├── src/                 # 核心 Python 模块（配置加载、Vault 路径边界守卫）
├── scripts/             # PowerShell 环境检测与幂等初始化脚本
├── config/              # 配置模板 settings.example.toml（本地 settings.toml 不入库）
├── inbox/               # 待处理视频投递目录（原始媒体 gitignore）
├── workspace/           # 临时转写与抽帧工作目录
├── review/              # 待审核草稿与证据包隔离目录
├── archive/             # 已完成归档记录目录
├── failed/              # 失败任务与隔离诊断目录
├── data/                # 本地状态数据与模型缓存目录（data/models/）
├── tests/               # pytest 自动化验证套件
├── logs/                # 本地运行与审计日志
├── docs/                # 架构设计、脱敏环境报告、Skill 兼容性报告与阶段验收报告
├── AGENTS.md            # AI Agent 安全红线与 GitHub 阶段审核永久执行规范
├── README.md            # 项目说明文档
├── HANDOVER.md          # 阶段交接与 S1 实施手册
├── requirements.txt     # S0 可复现基础依赖清单
└── .gitignore           # 隐私、媒体、字幕、截图、模型、数据库与私有 Vault 忽略规则
```

### 正式知识库（`Obsidian-Knowledge-Vault/`，独立于代码仓库之外）

```text
Obsidian-Knowledge-Vault/
├── 00_知识导航/         # 知识库使用说明.md、知识导航.md
├── 01_来源笔记/         # 单视频完整溯源笔记
├── 02_原子知识/         # 独立可复用概念卡片
├── 03_实操SOP/          # 分步标准操作流程
├── 04_案例研究/         # 1688 / 外贸 / AI / 编程等实操案例
├── 05_学习测评/         # 关键问题与自测清单
├── 06_行动方案/         # 待执行动作与落地复盘
├── 07_待验证知识/       # 证据不足或待核实内容隔离区
├── 90_模板/             # 基础课程笔记模板.md、基础原子知识模板.md、基础SOP模板.md
└── 99_附件/             # 关联关键帧截图与静态附件
```

---

## 3. 快速使用（S0 环境自检与测试）

### 3.1 幂等初始化项目与目录

在 PowerShell 中进入项目根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

复制并按本机实际目录调整本地配置（`config/settings.toml` 已被 `.gitignore` 排除，不会上传）：

```powershell
Copy-Item .\config\settings.example.toml .\config\settings.toml
```

### 3.2 运行软硬件与网络环境检测

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_environment.ps1
```

生成的脱敏报告位于：
- `docs/S0_ENVIRONMENT_REPORT.md`
- `docs/S0_ENVIRONMENT_REPORT.json`

### 3.3 运行自动化测试套件

```powershell
.\.venv\Scripts\pytest.exe -v
```

---

## 4. 在 Obsidian 中首次打开正式知识库（需用户手动操作确认）

为遵守安全原则，初始化流程**不会修改 Obsidian 全局配置文件**。请按以下步骤将新建目录注册为 Obsidian 仓库（当前状态：**待用户图形界面确认**）：

1. 启动 **Obsidian** 桌面客户端。
2. 点击左下角的 **「管理仓库（Manage vaults）」** 图标。
3. 在弹出窗口中点击 **「打开本地仓库（Open folder as vault）」** 旁的 **「打开（Open）」** 按钮。
4. 选择本机建立的知识库目录（如 `E:\Obsidian-Knowledge-Vault`），点击确认。
5. 打开 `00_知识导航/知识库使用说明.md` 与 `00_知识导航/知识导航.md` 核查显示正常即可。

---

## 5. 核心文档索引

- 安全边界与永久 GitHub 规范：[AGENTS.md](AGENTS.md)
- 架构与 Whisper 部署评估：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- S0 软硬件环境实测报告（已脱敏）：[docs/S0_ENVIRONMENT_REPORT.md](docs/S0_ENVIRONMENT_REPORT.md)
- 上游 Skill 兼容性审计报告：[docs/S0_SKILL_COMPATIBILITY_REPORT.md](docs/S0_SKILL_COMPATIBILITY_REPORT.md)
- S0 阶段验收报告：[docs/S0_ACCEPTANCE_REPORT.md](docs/S0_ACCEPTANCE_REPORT.md)
- 交接与 S1 推进指南：[HANDOVER.md](HANDOVER.md)
