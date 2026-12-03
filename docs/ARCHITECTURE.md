# Video-to-Obsidian 系统架构与 Whisper 部署评估（S0）

## 1. 架构总体视图

`Video-to-Obsidian` 采用**单机本地、文件状态流转、证据门禁优先**的轻量级模块化架构。系统不依赖外部数据库服务、微服务组件、Web 后台或向量检索（RAG），所有状态与产物均可直接通过本地文件系统与后续轻量状态库审计与恢复。

```mermaid
flowchart LR
    A["输入源: Agent直接指令 / 本地视频 / 在线链接 / inbox目录"] --> B["采集与预处理层 (workspace/)"]
    B --> C["语音转写与质量门禁 (faster-whisper / 字幕阶梯)"]
    B --> D["场景关键帧与OCR索引 (FFmpeg / 可选Tesseract)"]
    C --> E["时间轴证据对齐 (timeline + transcript)"]
    D --> E
    E --> F["知识提炼与安全脱敏 (review/)"]
    F --> G{"自动审核门禁 (安全/证据/去重)"}
    G -- "通过 (approved)" --> H["受控写入器 (src/paths.py)"]
    H --> I["Obsidian-Knowledge-Vault (正式入库 + 归档记录 archive/)"]
    G -- "存疑 (needs_verification)" --> J["07_待验证知识/ 或人工复核"]
    G -- "失败/阻断 (rejected)" --> K["failed/ 隔离与诊断日志"]
```

---

## 2. 核心目录状态机、统一配置与路径安全边界

### 2.1 状态目录职责

| 阶段目录 | 职责 | 安全与持久化策略 |
| :--- | :--- | :--- |
| `inbox/` | 接收待处理本地视频文件 | **只读消费，严禁自动删除原始视频** |
| `workspace/` | 存放单任务临时音频（16kHz WAV）、候选关键帧、`transcript.json`、`timeline.json` | 严格位于 `project_root` 内，严禁与正式 Vault 重叠 |
| `review/` | 存放待审核 Markdown 草稿、引用核查表与安全扫描结果 | 未通过门禁前，任何内容不得跨越此目录进入 Vault |
| `archive/` | 存放已成功入库任务的处理摘要、文件指纹与映射清单 | 用于幂等防重与审计回溯 |
| `failed/` | 存放转写质量不达标、资源不足、网络受阻或疑似注入的失败包 | 记录具体错误码、原因与重试建议 |
| `data/` | 本地运行状态数据与模型权重缓存（`data/models/`） | 严格限制在项目目录内，严禁与 Vault 或其他阶段目录重叠 |
| `Vault` | 外部正式知识库（`vault_path`） | 必须完全独立于 `project_root` 之外，仅允许经 `src/paths.py` 受控写入 |

### 2.2 统一配置解析与安全校验（`src/config.py`）

- Python 标准库 `tomllib`（`python -m src.config --json`）作为 Python 模块与所有 PowerShell 脚本（`bootstrap.ps1`、`check_environment.ps1`）的**唯一权威配置解析源**，消除正则解析分歧。
- 强制校验：
  - 所有运行目录（`inbox`、`workspace`、`review`、`archive`、`failed`、`data`、`logs`、`model_cache_dir`）必须严格位于授权 `project_root` 内部，严禁越出项目范围；
  - `vault_path` 严禁与 `project_root` 或任何运行目录重叠（相等或互为父子目录均拒绝），各阶段运行目录之间严禁互相重叠；
  - `review_mode` 与 `source_video_retention` 必须属于明确枚举白名单；
  - 拒绝 Windows 盘符相对路径（如 `C:foo`）与无盘符根路径（如 `\foo`）；当本地 `config/settings.toml` 非法时明确报错退出，**绝不静默回退至其他目录或模板配置**。

### 2.3 Vault 路径安全守卫与并发竞态说明（`src/paths.py`）

1. **重解析点全链路阻断**：从盘符根目录（如 `E:\`）起，逐级对 Vault 上级祖先目录、Vault 根目录本身及 Vault 内目标子路径执行 `os.lstat`（检查 `FILE_ATTRIBUTE_REPARSE_POINT`、`is_symlink()`、`is_junction()`），并比对词法绝对路径与 `resolve()` 最终路径。任何符号链接、NTFS 目录联接（Junction）、挂载点或 `subst` 虚拟盘重定向一律抛出 `PathBoundaryError`，禁止通过重解析点改变配置声明的安全边界。
2. **Windows 非法路径全量拦截**：拦截 `..` 穿越、设备保留名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`/`CONIN$` 等，含带扩展名形式）、尾随空格、尾随句点、控制字符、非法字符（`<>:"/\|?*`）及 NTFS 备用数据流（ADS `:`）。
3. **默认独占创建与硬链接保护**：
   - 默认模式（`allow_overwrite=False`）使用内核级独占标志 `os.O_CREAT | os.O_EXCL` 创建新文件，遇已有笔记立即抛出 `FileExistsError`；
   - S0 及默认配置下，未经显式双标志授权（`allow_overwrite=True` 且 `overwrite_authorized=True`）调用覆盖模式一律抛出 `PermissionError`；
   - 即使在显式授权覆盖场景下，写入前仍强制检查 `os.lstat(target).st_nlink`：一旦检测到 `st_nlink > 1`（硬链接）立即抛出 `PathBoundaryError` 拒绝修改，并通过同目录独占临时文件 + `os.replace` 替换，防止借硬链接篡改 Vault 外部文件。
4. **TOCTOU 竞态窗口限制诚实声明**：
   - 本模块通过“逐级无重解析创建子目录 → `os.open` 前二次校验整条祖先链 → `O_CREAT | O_EXCL` 原子创建 → `os.fstat` 校验链接数 → 写入后复核根目录”尽可能缩小了检查与使用之间的时间窗口（TOCTOU）。
   - **客观限制**：由于 Windows 标准 Python 运行在用户态，底层通过路径字符串调用 Win32 API，不具备类 POSIX 目录文件描述符相对打开（`openat` + `O_NOFOLLOW`）或原生 NT 内核 `OBJ_DONT_REPARSE` 逐跳句柄锁能力。**因此本实现不宣称能够百分百绝对抵御拥有本地目录写权限的恶意并发进程在微秒级时间窗内实施的目录替换攻击**，系统安全基线假定受控本地磁盘目录在写入瞬间不被恶意本地高权限进程并发篡改。

---

## 3. Whisper 本地后续部署策略评估（仅架构规划，S0 未安装/未验证）

> **重要声明**：S0 阶段未安装 `faster-whisper`、未下载任何语音模型权重。以下所有模型均为**待测候选方案（Unverified Candidates）**，**不得视为已在本机验证可运行**，亦不预设任何转写速度数据；最终生产模型必须完全由 S1 阶段真实中文视频基准测试结果决定。

### 3.1 本机实测资源边界（动态检测基线）

- **CPU**：`AMD Ryzen 7 5800H`（8 物理核心 / 16 逻辑线程）
- **物理内存**：安装总量 `16 GB`（系统可见 `13.86 GB`，核显硬件保留约 `2 GB`；日常桌面活跃状态下空闲内存常处于 `2.5 – 3.2 GB` 紧俏区间）
- **独立显卡**：`NVIDIA GeForce RTX 3050 Ti Laptop GPU`，专用显存 **`4096 MiB`**（驱动 `561.09` 支持最高 `CUDA 12.6`；当前未安装 `nvcc` 及 `cuBLAS`/`cuDNN` 动态运行库）
- **模型缓存目录**：由配置项 `model_cache_dir` 指定（当前配置为项目内 `data/models`），禁止默认写入系统盘用户主目录缓存。

### 3.2 S1 候选模型测试优先级顺序

综合 `4096 MiB` 显存上限与 `< 3.5 GB` 日常可用系统内存约束，S1 阶段采用保守递进策略，严格按以下优先级顺序开展基准测试（后端候选：`faster-whisper` / CTranslate2）：

1. **优先级 1（首选基线测试）**：`small` — `CUDA int8_float16`
   - 理由：参数量小（约 244M），显存与主机内存加载峰值最低，最适合在 4GB 显存 + 低空闲内存机器上率先验证 CUDA 运行库链路与基础中文可用性（当前状态：**候选待验证**）。
2. **优先级 2（主力精度升级测试）**：`medium` — `CUDA int8_float16`
   - 理由：在 `small` 稳定跑通后测试中英专业术语识别提升幅度，观察 4GB 显存及系统内存余量是否处于安全水位（当前状态：**候选待验证**）。
3. **优先级 3（条件性探索测试）**：`large-v3-turbo` — **仅在前两项显存余量充裕、内存无抖动且 CTranslate2 版本兼容性允许时再纳入测试**
   - 理由：参数量约 809M，虽然解码层较少，但在主机空闲内存低于 3GB 时模型初始化阶段存在触发系统内存换页或显存紧平衡的风险，不作为盲目默认项（当前状态：**候选待验证**）。
4. **优先级 4（强制无 GPU 兼容性兜底）**：`small` — `CPU int8`
   - 理由：完全不依赖 NVIDIA 驱动、`cuBLAS` 或 `cuDNN`；当机器无兼容 GPU、CUDA 运行库未就绪或 GPU 显存异常时作为保底可运行路径（当前状态：**候选待验证**）。

*注：原版 `large-v3` 因显存与内存开销明显超出 4GB 独显安全红线，不纳入本机常规候选。*

### 3.3 资源调度、释放与异常降级原则（S1 强制架构约束）

1. **严格单任务串行执行**：全局同一时刻仅允许处理 1 个视频任务，且同一任务内严格按「音频提取 → 语音转写 → 释放转写模型 → FFmpeg 场景关键帧提取 → 文本提炼」顺序串行执行，严禁并发加载多个模型或并行解码多路视频。
2. **模型与显存资源显式释放**：单次转写生成 `transcript.json` 后，必须立即关闭并删除模型引用（`del model`）、调用 `gc.collect()` 回收主机内存与底层 CTranslate2 显存池，再进入后续阶段。
3. **系统内存不足（Low RAM / OOM）处理原则**：
   - 转写启动前实时检查操作系统空闲物理内存；
   - 若空闲内存过低或运行期捕获 `MemoryError`，禁止原地死循环重试：若当前尝试的是 `large-v3-turbo` 或 `medium`，只允许向更轻量的 `small` 降级一次；若 `small` 仍因内存不足失败，立即中止该任务、保留原视频文件不动，并将内存快照与失败原因写入 `failed/`。
4. **GPU 与 CUDA 异常处理原则**：
   - CUDA 绝不作为系统强制依赖；若 S1 选择启用 GPU，仅在项目 `.venv` 内按需安装受控 Wheel（`nvidia-cublas-cu12`、`nvidia-cudnn-cu12`）并局部注入 DLL 搜索路径，不改动系统全局环境；
   - 运行期一旦捕获 CUDA 初始化失败、DLL 缺失、驱动报错或 `CUDA out of memory` 异常，立即销毁异常上下文，自动降级切换至 **优先级 4（`small` + `CPU int8`）** 或按任务策略记录明确诊断日志退回 `failed/`。

### 3.4 S1 真实中文视频基准测试（Benchmark）决策方案

- **测试样本**：准备 3 段本地短中文视频（普通话口播、含中英术语录屏、含长静音停顿实操片段，不入 Git 仓库）。
- **实测采集项**：模型冷启动内存/显存增量、转写过程显存峰值（MiB）与系统内存峰值（MB）、实时率 `RTF`、中文字符错误率（CER）、静音段复读率（`repetition_ratio`）及异常恢复表现。
- **准出准则**：仅当某一候选组合在实测中满足“零 OOM、显存峰值留有 >= 800 MiB 余量、中文识别达标且模型释放后内存正常回落”时，方可写入配置文件作为 S1 正式默认模型。
