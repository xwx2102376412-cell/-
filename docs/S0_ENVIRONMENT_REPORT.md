# S0 软硬件与系统环境实测报告

- **生成时间**：$(System.Collections.Specialized.OrderedDictionary.generated_at)
- **检测阶段**：S0
- **执行脚本**：powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check_environment.ps1
- **隐私脱敏说明**：本报告已自动将本机用户名、用户主目录及主机名分别脱敏为 <USER>、C:\Users\<USER> 与 <HOST>；未检出项统一标记为 unknown。

---

## 1. 操作系统与硬件实测结果

| 检测项 | 实测结果 | 检测命令 / 来源 | 状态 |
| :--- | :--- | :--- | :--- |
| **操作系统** | Microsoft Windows 11 家庭版 中文版 (Build 26300, 64-bit) | Get-CimInstance Win32_OperatingSystem | 正常 |
| **CPU** | AMD Ryzen 7 5800H with Radeon Graphics（物理核心：8，逻辑线程：16） | Get-CimInstance Win32_Processor | 正常 |
| **内存（RAM）** | 系统可见总量 $(System.Collections.Specialized.OrderedDictionary.hardware.memory.usable_total_gb) GB（物理 16 GB，核显共享约 2 GB），检测时空闲 $(System.Collections.Specialized.OrderedDictionary.hardware.memory.free_gb) GB | Win32_OperatingSystem | 正常（可用内存偏紧，需串行处理） |
| **独立显卡（GPU）** | NVIDIA GeForce RTX 3050 Ti Laptop GPU，显存 $(System.Collections.Specialized.OrderedDictionary.vram_total_mib) MiB（检测时空闲 $(System.Collections.Specialized.OrderedDictionary.vram_free_mib) MiB） | 
vidia-smi / Win32_VideoController | 正常（4GB 显存上限） |
| **集成显卡** | AMD Radeon(TM) Graphics（约 2048 MB 共享显存） | Get-CimInstance Win32_VideoController | 正常 |
| **NVIDIA 驱动与 nvidia-smi** | 可用，Driver $(System.Collections.Specialized.OrderedDictionary.driver_version)，驱动层支持最高 CUDA 12.6 | 
vidia-smi | 正常 |
| **CUDA Toolkit / GPU 运行库** | 系统级 
vcc 状态：$(System.Collections.Specialized.OrderedDictionary.status)（未全局安装 CUDA Toolkit / cuDNN） | 
vcc --version | 非阻塞（S1 可通过虚拟环境 Wheel 或 CPU INT8 运行） |

### 本地固定磁盘空间实测

| 盘符 | 文件系统 | 总容量 | 剩余可用空间 | 目标部署盘 |
| :--- | :--- | :--- | :--- | :--- |
| `C:` | NTFS | 266.73 GB | 67 GB | 否 |
| `D:` | NTFS | 208.96 GB | 53.91 GB | 否 |
| `E:` | NTFS | 605.47 GB | 401.78 GB | 是（当前部署盘） |
| `F:` | NTFS | 348.4 GB | 149.8 GB | 否 |

> **选盘结论**：任务书原建议值 D: 盘仅剩约 53.91 GB，经汇报并获用户拍板确认，项目工作目录与正式知识库部署于空间最充裕的本地固定磁盘 E: 盘（剩余 $targetDiskFreeGb GB）。

---

## 2. 开发工具与运行环境检测结果

| 工具 / 组件 | 状态 | 实测版本 | 脱敏路径 | 检测命令 |
| :--- | :--- | :--- | :--- | :--- |
| **系统 Python** | $(System.Collections.Specialized.OrderedDictionary.python_system.status) | $(System.Collections.Specialized.OrderedDictionary.python_system.version) | $(System.Collections.Specialized.OrderedDictionary.python_system.path) | python --version |
| **项目 .venv Python** | $(System.Collections.Specialized.OrderedDictionary.status) | $(System.Collections.Specialized.OrderedDictionary.python_version) | $(System.Collections.Specialized.OrderedDictionary.path) | .venv\Scripts\python.exe --version |
| **项目 .venv pip** | $(System.Collections.Specialized.OrderedDictionary.status) | $(System.Collections.Specialized.OrderedDictionary.pip_version) | .venv\Scripts\pip.exe | .venv\Scripts\python.exe -m pip --version |
| **项目 .venv pytest** | $(System.Collections.Specialized.OrderedDictionary.status) | $(System.Collections.Specialized.OrderedDictionary.pytest_version) | .venv\Scripts\pytest.exe | .venv\Scripts\pytest.exe --version |
| **Git** | $(System.Collections.Specialized.OrderedDictionary.git.status) | $(System.Collections.Specialized.OrderedDictionary.git.version) | $(System.Collections.Specialized.OrderedDictionary.git.path) | git --version |
| **Node.js** | $(System.Collections.Specialized.OrderedDictionary.node.status) | $(System.Collections.Specialized.OrderedDictionary.node.version) | $(System.Collections.Specialized.OrderedDictionary.node.path) | 
ode --version |
| **npm** | $(System.Collections.Specialized.OrderedDictionary.npm.status) | $(System.Collections.Specialized.OrderedDictionary.npm.version) | $(System.Collections.Specialized.OrderedDictionary.npm.path) | 
pm.cmd --version |
| **FFmpeg** | $(System.Collections.Specialized.OrderedDictionary.ffmpeg.status) | $(System.Collections.Specialized.OrderedDictionary.ffmpeg.version) | $(System.Collections.Specialized.OrderedDictionary.ffmpeg.path) | fmpeg -version |
| **FFprobe** | $(System.Collections.Specialized.OrderedDictionary.ffprobe.status) | $(System.Collections.Specialized.OrderedDictionary.ffprobe.version) | $(System.Collections.Specialized.OrderedDictionary.ffprobe.path) | fprobe -version |
| **yt-dlp** | $(System.Collections.Specialized.OrderedDictionary.yt_dlp.status) | $(System.Collections.Specialized.OrderedDictionary.yt_dlp.version) | $(System.Collections.Specialized.OrderedDictionary.yt_dlp.path) | yt-dlp --version |
| **Tesseract OCR** | $(System.Collections.Specialized.OrderedDictionary.tesseract.status) | $(System.Collections.Specialized.OrderedDictionary.tesseract.version) | $(System.Collections.Specialized.OrderedDictionary.tesseract.path) | 	esseract --version |
| **Obsidian 桌面端** | $(if(System.Collections.Specialized.OrderedDictionary.installed){'installed'}else{'not_installed'}) | Obsidian 1.15.1 | Windows 注册表检测 | HKCU/HKLM Uninstall |

---

## 3. 工作区与 Vault 文件操作权限验证

- **项目根目录**：$(System.Collections.Specialized.OrderedDictionary.project_root) — 写入与清理探针验证：**通过（可读写）**
- **正式知识库目录**：$(System.Collections.Specialized.OrderedDictionary.vault_path) — 目录存在：**True**，写入与清理探针验证：**通过（可读写）**
- **Obsidian 图形界面挂载确认**：pending_user_confirmation（为遵守不擅改 Obsidian 全局配置原则，需用户首次在 Obsidian 中执行「打开本地仓库」）

---

## 4. 软件源与模型下载源可达性实测

| 目标源 | 检测 URL | 可达状态 | HTTP 状态码 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
| `pypi` | https://pypi.org/simple/ | `reachable` | 200 | OK |
| `github` | https://github.com | `reachable` | 200 | OK |
| `huggingface` | https://huggingface.co | `reachable` | 200 | OK |
| `hf_mirror` | https://hf-mirror.com | `reachable` | 200 | OK |

---

## 5. 识别出的关键问题与后续 S1 建议

### 关键发现与约束
1. **独显显存上限为 4 GB**：RTX 3050 Ti Laptop GPU 仅有 4096 MiB 显存，运行原版 FP16 大模型会触发显存溢出，必须采用 aster-whisper 量化精度（int8_float16）或中型/加速模型。
2. **驱动支持 CUDA 12.6 但未装系统级 CUDA Toolkit**：
vidia-smi 可用，但全局无 
vcc 及 cuBLAS/cuDNN 动态库；S1 不应要求用户装数 GB 的系统级 CUDA Toolkit，而应在 .venv 按需安装 
vidia-cublas-cu12 / 
vidia-cudnn-cu12 Wheel 并保留 CPU int8 自动回退。
3. **日常可用内存偏紧**：检测时系统空闲内存约 $(System.Collections.Specialized.OrderedDictionary.hardware.memory.free_gb) GB，S1 视频流水线必须坚持单任务串行并在转写结束后及时释放模型对象。
4. **S1 可选工具待装**：yt-dlp 与 Tesseract 当前未安装（符合 S0 门禁预期），已在 HANDOVER.md 制定 S1 .venv 与 winget 安装方案。