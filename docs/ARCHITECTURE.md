# Video-to-Obsidian 系统架构与 Whisper 部署评估（S0）

## 1. 架构总体视图

`Video-to-Obsidian` 采用**单机本地、文件状态流转、证据门禁优先**的轻量级模块化架构。系统不依赖外部数据库服务、微服务组件、Web 后台或向量检索（RAG），所有状态与产物均可直接通过本地文件系统与 SQLite（S1+ 引入）审计与恢复。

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

## 2. 核心目录状态机与安全边界

| 阶段目录 | 职责 | 安全与持久化策略 |
| :--- | :--- | :--- |
| `inbox/` | 接收待处理本地视频文件 | **只读消费，严禁自动删除原始视频** |
| `workspace/` | 存放单任务临时音频（16kHz WAV）、候选关键帧、`transcript.json`、`timeline.json` | 按任务 ID 隔离，任务完成后可清理大体积临时 WAV，保留溯源元数据 |
| `review/` | 存放待审核 Markdown 草稿、引用核查表与安全扫描结果 | 未通过门禁前，任何内容不得跨越此目录进入 Vault |
| `archive/` | 存放已成功入库任务的处理摘要、文件指纹（SHA-256）与映射清单 | 用于幂等防重与审计回溯 |
| `failed/` | 存放转写质量不达标（如静音死循环）、网络受阻或疑似注入的失败包 | 记录具体错误码、原因与重试建议 |
| `data/` | 本地运行状态与本地模型权重缓存（`data/models/`） | 避免占用 `C:` 盘用户目录缓存 |
| `Vault` | 外部正式知识库（`vault_path`） | 仅允许经 `src/paths.py` 校验通过的非覆盖独占写入 |

### 路径安全守卫（S0 已实现）

- **配置驱动**：所有目录均由 `src/config.py` 从 `config/settings.toml`（回退 `config/settings.example.toml`）加载，源码零硬编码路径。
- **边界强校验（`src/paths.py`）**：
  - 拒绝绝对路径、盘符相对路径、UNC 网络路径及 `..` 父目录穿越；
  - 逐级检测路径上的符号链接（Symlink）与 Windows NTFS 目录联接（Junction），阻止任何指向 `vault_path` 外部的软链跳板；
  - 默认采用独占模式（`"x"`）写入，遇到同名已有文件立即抛出 `FileExistsError`，百分百保护用户手写笔记。

---

## 3. Whisper 本地部署策略评估（任务 H）

本节完全基于本机 S0 真实硬件与软件检测数据制定，**所有转写速度指标在 S1 实测前均标记为 `未验证（Unverified in S0）`**。

### 3.1 实测硬件约束摘要

- **CPU**：`AMD Ryzen 7 5800H with Radeon Graphics`（8 物理核心 / 16 逻辑线程）
- **内存**：物理总计 16 GB（操作系统可见 `13.86 GB`，核显划拨 2 GB；日常桌面负载下空闲约 `2.87 GB`）
- **独立显卡**：`NVIDIA GeForce RTX 3050 Ti Laptop GPU`，专用显存 **`4096 MiB (4 GB)`**（检测时空闲约 `3962 MiB`）
- **显卡驱动与 CUDA 状态**：NVIDIA 驱动 `561.09`（`nvidia-smi` 正常，驱动层最高支持 `CUDA 12.6`）；**系统未安装 CUDA Toolkit（`nvcc` 未安装，系统目录无 `cublas64_12.dll` / `cudnn_ops64_9.dll`）**
- **存储空间**：项目所在 `E:` 盘总容量 `605.47 GB`，剩余可用空间 **`401.81 GB`**（`C:` 盘仅剩 `65.77 GB`、`D:` 盘仅剩 `53.91 GB`）

### 3.2 推荐推理后端、模型与量化方案

| 维度 | 首选方案（推荐默认） | 备选方案 A（稳健通用） | 备选方案 B（纯 CPU 强兜底） |
| :--- | :--- | :--- | :--- |
| **推理后端** | `faster-whisper`（基于 CTranslate2） | `faster-whisper` | `faster-whisper` |
| **模型规格** | `large-v3-turbo`（CTranslate2 版，约 809M 参数） | `medium`（约 769M 参数） | `small`（约 244M 参数） |
| **推理设备 (`device`)** | `cuda`（RTX 3050 Ti 4GB） | `cuda` | `cpu`（Ryzen 7 5800H，8 物理核） |
| **计算精度 (`compute_type`)** | `int8_float16` | `int8_float16` | `int8`（`cpu_threads=8`） |
| **预计显存/内存占用** | 显存约 `1.6 – 2.3 GB`（安全低于 4GB 红线） | 显存约 `1.5 – 2.0 GB` | 零显存占用；系统内存约 `0.8 – 1.4 GB` |
| **实时率 / 转写速度** | **未验证（待 S1 实测）** | **未验证（待 S1 实测）** | **未验证（待 S1 实测）** |

**为什么排除原版 `large-v3` FP16 作为默认模型？**
原版 `large-v3`（1550M 参数）在 FP16 下需占用约 `4.2 – 5.5 GB` 显存，即使 INT8 量化在长音频批处理与 Windows 桌面合成器共同占用显存时也极易触顶 `4096 MiB` 导致 `CUDA out of memory`。而 `large-v3-turbo` 将解码层从 32 层精简至 4 层，编码器保留完整多语种（含中文）表征能力，配合 `int8_float16` 可稳健运行在 4GB 显存内。

**为什么还必须关注系统内存（RAM）？**
本机当前空闲物理内存仅约 `2.87 GB`。若同时打开浏览器多标签、IDE 与 Obsidian，CPU 加载大型权重或并行抽帧可能触发内存交换（Swap）抖动。因此在 S1 实现中应坚持**串行流水线**（先完成转写并释放模型显存/内存，再执行 FFmpeg 抽帧与后续步骤）。

### 3.3 CUDA 及 CTranslate2 兼容性问题与零系统污染解法

1. **核心问题**：`faster-whisper` 底层 `CTranslate2 >= 4.x` 在 Windows 开启 `device="cuda"` 时，依赖 CUDA 12 运行时动态库（`cublas64_12.dll`、`cublasLt64_12.dll`、`cudnn_ops64_9.dll` 等）。本机虽然驱动版本（`561.09` / CUDA `12.6`）完全达标，但未安装庞大的系统级 CUDA Toolkit。
2. **S1 推荐解法（项目虚拟环境内闭环，不改系统环境）**：
   - 在项目 `.venv` 中按需安装官方 PyPI Wheel：`pip install faster-whisper nvidia-cublas-cu12 nvidia-cudnn-cu12`；
   - 在转写模块初始化时，自动探测 `.venv\Lib\site-packages\nvidia\cublas\bin` 与 `cudnn\bin`，存在则调用 `os.add_dll_directory()` 动态注入当前进程；
   - **绝不将 CUDA 作为系统强制依赖**：封装自动降级逻辑——当配置设为 `auto` 时，若未安装 NVIDIA Wheel、DLL 加载失败或显存不足，自动无缝回退至 `device="cpu", compute_type="int8", cpu_threads=8` 并记录日志告警，确保任何环境下均能稳定运行。

### 3.4 模型缓存与磁盘空间规划

- **强制本地缓存路径**：必须将 `download_root` 指向项目配置中的 `data/models`（即 `E:\Video-to-Obsidian\data\models`），禁止默认写入 `C:\Users\<USER>\.cache\huggingface`，避免挤占仅剩 `65.77 GB` 的系统 C 盘。
- **预计磁盘占用**：
  - `faster-whisper-small`：约 `0.5 GB`
  - `faster-whisper-medium`：约 `1.5 GB`
  - `faster-whisper-large-v3-turbo`：约 `1.6 GB`
  - 可选 CUDA 12 Python 运行库 Wheel（`cublas` + `cudnn`）：约 `1.1 GB`
  - 合计模型与运行库占用约 `3.0 – 4.7 GB`，对于剩余 **`401.81 GB`** 的 `E:` 盘占比约 `1%`，空间极其充裕。

### 3.5 S1 中文语音转写基准测试（Benchmark）方案

在 S1 正式定型默认参数前，执行标准化本地基准测试脚本并输出实测报告：

1. **测试样本矩阵（共 3 段短样本，总时长约 7 分钟，本地留存不上传）**：
   - 样本 S1-A（1 分钟）：标准普通话单人口播（验证基础中文准确率与冷启动耗时）；
   - 样本 S1-B（3 分钟）：1688 运营 / AI 编程中英混杂录屏解说（含 `SKU`、`ROI`、`Python`、`API` 等术语，验证中英混排识别与 `initial_prompt` 引导效果）；
   - 样本 S1-C（3 分钟）：含超过 15 秒静音停顿与界面操作环境音的实操片段（验证 `vad_filter=True` 防静音死循环复读能力）。
2. **参测配置组**：
   - 组 1：`large-v3-turbo` + `cuda` + `int8_float16`
   - 组 2：`medium` + `cuda` + `int8_float16`
   - 组 3：`large-v3-turbo` + `cpu` + `int8` (`cpu_threads=8`)
   - 组 4：`small` + `cpu` + `int8` (`cpu_threads=8`)
3. **量化验收指标**：
   - **速度指标**：模型加载时间（秒）、转写耗时（秒）、实时率 `RTF = 转写耗时 / 音频时长`（要求 GPU 组 `RTF < 0.5`，CPU 兜底组 `RTF < 1.5`）；
   - **资源指标**：GPU 显存峰值（要求 `< 3200 MiB`）、进程物理内存增量峰值（要求 `< 2048 MB`）；
   - **质量指标**：中文字符错误率（CER）、关键中英术语召回率、4-gram 窗口重复率（`repetition_ratio < 0.80`，无静音复读幻觉）。
