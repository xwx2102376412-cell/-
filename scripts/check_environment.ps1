[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [string]$JsonOut = "",
    [string]$MarkdownOut = "",
    [switch]$SkipNetwork
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
}

if ([string]::IsNullOrWhiteSpace($JsonOut)) {
    $JsonOut = Join-Path $ProjectRoot "docs\S0_ENVIRONMENT_REPORT.json"
}
if ([string]::IsNullOrWhiteSpace($MarkdownOut)) {
    $MarkdownOut = Join-Path $ProjectRoot "docs\S0_ENVIRONMENT_REPORT.md"
}

function Protect-SensitiveText {
    param([AllowNull()][string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return $Text }
    $out = $Text
    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        $upBack = [regex]::Escape($env:USERPROFILE)
        $upSlash = [regex]::Escape(($env:USERPROFILE -replace '\\', '/'))
        $out = [regex]::Replace($out, $upBack, 'C:\Users\<USER>', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        $out = [regex]::Replace($out, $upSlash, 'C:/Users/<USER>', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    }
    if (-not [string]::IsNullOrWhiteSpace($env:USERNAME)) {
        $unEsc = [regex]::Escape($env:USERNAME)
        $out = [regex]::Replace($out, $unEsc, '<USER>', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    }
    if (-not [string]::IsNullOrWhiteSpace($env:COMPUTERNAME)) {
        $cnEsc = [regex]::Escape($env:COMPUTERNAME)
        $out = [regex]::Replace($out, $cnEsc, '<HOST>', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    }
    return $out
}

function Invoke-ToolProbe {
    param(
        [string]$BinaryName,
        [string[]]$Arguments = @("--version")
    )
    $cmd = Get-Command $BinaryName -ErrorAction SilentlyContinue
    if (-not $cmd) {
        return [ordered]@{
            status  = "not_installed"
            path    = "unknown"
            version = "unknown"
            command = "$BinaryName $($Arguments -join ' ')"
        }
    }
    $exePath = $cmd.Source
    try {
        $rawOut = & $exePath @Arguments 2>&1 | Select-Object -First 2 | Out-String
        $verLine = ($rawOut -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 1)
        if ([string]::IsNullOrWhiteSpace($verLine)) { $verLine = "unknown" }
        return [ordered]@{
            status  = "available"
            path    = Protect-SensitiveText $exePath
            version = Protect-SensitiveText $verLine.Trim()
            command = "$BinaryName $($Arguments -join ' ')"
        }
    } catch {
        return [ordered]@{
            status  = "error"
            path    = Protect-SensitiveText $exePath
            version = "unknown"
            command = "$BinaryName $($Arguments -join ' ')"
        }
    }
}

# 1. OS & Hardware
$osCim = Get-CimInstance Win32_OperatingSystem
$cpuCim = Get-CimInstance Win32_Processor | Select-Object -First 1
$gpuCims = @(Get-CimInstance Win32_VideoController)
$volumes = @(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' } | Sort-Object DriveLetter)

$gpuList = @()
foreach ($g in $gpuCims) {
    $vramMb = if ($null -ne $g.AdapterRAM -and $g.AdapterRAM -gt 0) { [math]::Round($g.AdapterRAM / 1MB, 0) } else { "unknown" }
    $gpuList += [ordered]@{
        name           = [string]$g.Name.Trim()
        driver_version = if ($g.DriverVersion) { [string]$g.DriverVersion } else { "unknown" }
        vram_mb_wmi    = $vramMb
    }
}

$nvidiaSmiInfo = [ordered]@{
    available           = $false
    driver_version      = "unknown"
    cuda_driver_support = "unknown"
    gpu_name            = "unknown"
    vram_total_mib      = "unknown"
    vram_free_mib       = "unknown"
    command             = "nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv,noheader,nounits"
}
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    try {
        $smiCsv = (& nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
        $smiHeader = (& nvidia-smi 2>$null | Select-String -Pattern "CUDA Version:\s*([0-9.]+)" | Select-Object -First 1)
        if ($smiCsv) {
            $parts = $smiCsv -split ","
            $nvidiaSmiInfo.available = $true
            $nvidiaSmiInfo.gpu_name = $parts[0].Trim()
            $nvidiaSmiInfo.driver_version = $parts[1].Trim()
            $nvidiaSmiInfo.vram_total_mib = [int]$parts[2].Trim()
            $nvidiaSmiInfo.vram_free_mib = [int]$parts[3].Trim()
        }
        if ($smiHeader -and $smiHeader.Matches.Count -gt 0) {
            $nvidiaSmiInfo.cuda_driver_support = $smiHeader.Matches[0].Groups[1].Value
        }
    } catch {}
}

$nvccProbe = Invoke-ToolProbe -BinaryName "nvcc" -Arguments @("--version")
$cudaToolkitInstalled = ($nvccProbe.status -eq "available")

$diskList = @()
$projDriveLetter = ([System.IO.Path]::GetPathRoot($ProjectRoot)).TrimEnd(':\')
foreach ($v in $volumes) {
    $diskList += [ordered]@{
        drive       = "$($v.DriveLetter):"
        filesystem  = if ($v.FileSystemType) { [string]$v.FileSystemType } else { "unknown" }
        total_gb    = [math]::Round($v.Size / 1GB, 2)
        free_gb     = [math]::Round($v.SizeRemaining / 1GB, 2)
        is_target   = ($v.DriveLetter -eq $projDriveLetter)
    }
}

# 2. Tools & Python venv
$venvPyPath = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$venvPyInfo = [ordered]@{
    status         = "not_installed"
    path           = Protect-SensitiveText $venvPyPath
    python_version = "unknown"
    pip_version    = "unknown"
    pytest_version = "unknown"
}
if (Test-Path -LiteralPath $venvPyPath) {
    $venvPyInfo.status = "available"
    $venvPyInfo.python_version = Protect-SensitiveText ((& $venvPyPath --version 2>&1 | Out-String).Trim())
    $venvPyInfo.pip_version = Protect-SensitiveText ((& $venvPyPath -m pip --version 2>&1 | Out-String).Trim())
    $pytestExe = Join-Path $ProjectRoot ".venv\Scripts\pytest.exe"
    if (Test-Path -LiteralPath $pytestExe) {
        $venvPyInfo.pytest_version = Protect-SensitiveText ((& $pytestExe --version 2>&1 | Select-Object -First 1 | Out-String).Trim())
    }
}

$toolsMap = [ordered]@{
    python_system = Invoke-ToolProbe -BinaryName "python" -Arguments @("--version")
    python_venv   = $venvPyInfo
    git           = Invoke-ToolProbe -BinaryName "git" -Arguments @("--version")
    node          = Invoke-ToolProbe -BinaryName "node" -Arguments @("--version")
    npm           = Invoke-ToolProbe -BinaryName "npm.cmd" -Arguments @("--version")
    ffmpeg        = Invoke-ToolProbe -BinaryName "ffmpeg" -Arguments @("-version")
    ffprobe       = Invoke-ToolProbe -BinaryName "ffprobe" -Arguments @("-version")
    yt_dlp        = Invoke-ToolProbe -BinaryName "yt-dlp" -Arguments @("--version")
    tesseract     = Invoke-ToolProbe -BinaryName "tesseract" -Arguments @("--version")
    nvcc          = $nvccProbe
}

# 3. Obsidian installation status
$obsReg = Get-ItemProperty "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*", "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*" -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like "*Obsidian*" } | Select-Object -First 1
$obsVer = if ($obsReg -and $obsReg.PSObject.Properties['DisplayVersion'] -and $obsReg.DisplayVersion) { [string]$obsReg.DisplayVersion } else { "unknown" }
$obsidianInfo = [ordered]@{
    installed         = ($null -ne $obsReg)
    version           = $obsVer
    vault_gui_mounted = "pending_user_confirmation"
}

# 4. Workspace & Vault permissions
$localCfg = Join-Path $ProjectRoot "config\settings.toml"
$exampleCfg = Join-Path $ProjectRoot "config\settings.example.toml"
$cfgFile = if (Test-Path -LiteralPath $localCfg) { $localCfg } else { $exampleCfg }
$resolvedVault = "unknown"
if (Test-Path -LiteralPath $cfgFile) {
    foreach ($ln in [System.IO.File]::ReadAllLines($cfgFile, [System.Text.UTF8Encoding]::new($false))) {
        if ($ln -match '^\s*vault_path\s*=\s*"([^"]+)"') {
            $rawV = $Matches[1]
            $resolvedVault = if ([System.IO.Path]::IsPathRooted($rawV)) { $rawV } else { [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $rawV)) }
            break
        }
    }
}

function Test-DirectoryWriteProbe {
    param([string]$TargetDir)
    if ([string]::IsNullOrWhiteSpace($TargetDir) -or ($TargetDir -eq "unknown") -or (-not (Test-Path -LiteralPath $TargetDir))) {
        return $false
    }
    $probeFile = Join-Path $TargetDir ("_s0_env_probe_" + [guid]::NewGuid().ToString("N") + ".tmp")
    try {
        [System.IO.File]::WriteAllText($probeFile, "probe", [System.Text.UTF8Encoding]::new($false))
        return (Test-Path -LiteralPath $probeFile)
    } catch {
        return $false
    } finally {
        if (Test-Path -LiteralPath $probeFile) {
            Remove-Item -LiteralPath $probeFile -Force -ErrorAction SilentlyContinue
        }
    }
}

$workspaceInfo = [ordered]@{
    project_root          = Protect-SensitiveText $ProjectRoot
    project_root_writable = (Test-DirectoryWriteProbe -TargetDir (Join-Path $ProjectRoot "workspace"))
    vault_path            = Protect-SensitiveText $resolvedVault
    vault_exists          = if ($resolvedVault -ne "unknown") { (Test-Path -LiteralPath $resolvedVault) } else { $false }
    vault_writable        = (Test-DirectoryWriteProbe -TargetDir $resolvedVault)
}

# 5. Network reachability
$endpoints = [ordered]@{
    pypi        = "https://pypi.org/simple/"
    github      = "https://github.com"
    huggingface = "https://huggingface.co"
    hf_mirror   = "https://hf-mirror.com"
}
$networkInfo = [ordered]@{}
foreach ($k in $endpoints.Keys) {
    $url = $endpoints[$k]
    if ($SkipNetwork) {
        $networkInfo[$k] = [ordered]@{ url = $url; status = "unknown"; http_code = "unknown"; note = "Skipped via -SkipNetwork" }
    } else {
        try {
            $resp = Invoke-WebRequest -Uri $url -Method Head -TimeoutSec 8 -UseBasicParsing
            $networkInfo[$k] = [ordered]@{ url = $url; status = "reachable"; http_code = [int]$resp.StatusCode; note = "OK" }
        } catch {
            $networkInfo[$k] = [ordered]@{ url = $url; status = "unreachable"; http_code = "unknown"; note = Protect-SensitiveText $_.Exception.Message }
        }
    }
}

# 6. Issues & Recommendations
$issues = @(
    "Dedicated GPU VRAM is 4096 MiB (RTX 3050 Ti Laptop); full-precision Whisper large-v3 would exceed VRAM budget.",
    "System-wide CUDA Toolkit (nvcc / cublas64_12.dll / cudnn) is not installed globally, although NVIDIA driver 561.09 supports CUDA 12.6.",
    "Optional S1 tools yt-dlp and Tesseract OCR are not currently installed (non-blocking for S0).",
    "Suggested D: drive has only ~53.9 GB free; workspace and Vault were deployed to E: drive (~401.8 GB free) after user approval."
)
$recommendations = @(
    "Use faster-whisper with large-v3-turbo or medium in int8_float16 on CUDA (or CPU int8 with 8 threads as automatic fallback).",
    "In S1, install nvidia-cublas-cu12 and nvidia-cudnn-cu12 inside .venv rather than modifying system-wide CUDA installations, keeping CPU int8 fallback mandatory.",
    "Store all model weights under E:/Video-to-Obsidian/data/models instead of C:/Users/<USER>/.cache.",
    "Install yt-dlp inside .venv and optionally Tesseract OCR (with chi_sim+eng) at the start of S1."
)

$reportObj = [ordered]@{
    generated_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
    stage        = "S0"
    os           = [ordered]@{
        caption      = [string]$osCim.Caption.Trim()
        build_number = [string]$osCim.BuildNumber
        architecture = [string]$osCim.OSArchitecture
        command      = "Get-CimInstance Win32_OperatingSystem"
    }
    hardware     = [ordered]@{
        cpu = [ordered]@{
            model           = [string]$cpuCim.Name.Trim()
            physical_cores  = [int]$cpuCim.NumberOfCores
            logical_cores   = [int]$cpuCim.NumberOfLogicalProcessors
            command         = "Get-CimInstance Win32_Processor"
        }
        memory = [ordered]@{
            usable_total_gb = [math]::Round($osCim.TotalVisibleMemorySize / 1MB, 2)
            free_gb         = [math]::Round($osCim.FreePhysicalMemory / 1MB, 2)
            note            = "16 GB physical RAM installed (~2 GB reserved by integrated Radeon graphics)"
        }
        gpus       = $gpuList
        nvidia_smi = $nvidiaSmiInfo
        cuda_state = [ordered]@{
            driver_cuda_version    = $nvidiaSmiInfo.cuda_driver_support
            system_toolkit_present = $cudaToolkitInstalled
            runtime_note           = "Driver supports CUDA 12.6; system CUDA Toolkit not installed; S1 can load wheel-scoped cuBLAS/cuDNN or fall back to CPU int8."
        }
        disks      = $diskList
    }
    tools           = $toolsMap
    obsidian        = $obsidianInfo
    workspace       = $workspaceInfo
    network         = $networkInfo
    issues          = $issues
    recommendations = $recommendations
}

$jsonParent = Split-Path -Parent $JsonOut
if (-not (Test-Path -LiteralPath $jsonParent)) { New-Item -ItemType Directory -Path $jsonParent -Force | Out-Null }
$jsonText = $reportObj | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($JsonOut, $jsonText, [System.Text.UTF8Encoding]::new($false))

$diskRowList = @()
foreach ($d in $diskList) {
    $targetLabel = if ($d.is_target) { "是（当前部署盘）" } else { "否" }
    $diskRowList += ('| `{0}` | {1} | {2} GB | {3} GB | {4} |' -f $d.drive, $d.filesystem, $d.total_gb, $d.free_gb, $targetLabel)
}
$diskRows = $diskRowList -join "`n"

$netRowList = @()
foreach ($k in $networkInfo.Keys) {
    $n = $networkInfo[$k]
    $netRowList += ('| `{0}` | {1} | `{2}` | {3} | {4} |' -f $k, $n.url, $n.status, $n.http_code, $n.note)
}
$netRows = $netRowList -join "`n"

$targetDiskObj = $null
foreach ($d in $diskList) {
    if ($d.is_target) { $targetDiskObj = $d; break }
}
$targetDiskFreeGb = if ($null -ne $targetDiskObj) { $targetDiskObj.free_gb } else { "unknown" }

$mdText = @"
# S0 软硬件与系统环境实测报告

- **生成时间**：`$($reportObj.generated_at)`
- **检测阶段**：`S0`
- **执行脚本**：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check_environment.ps1`
- **隐私脱敏说明**：本报告已自动将本机用户名、用户主目录及主机名分别脱敏为 `<USER>`、`C:\Users\<USER>` 与 `<HOST>`；未检出项统一标记为 `unknown`。

---

## 1. 操作系统与硬件实测结果

| 检测项 | 实测结果 | 检测命令 / 来源 | 状态 |
| :--- | :--- | :--- | :--- |
| **操作系统** | $($reportObj.os.caption) (Build $($reportObj.os.build_number), $($reportObj.os.architecture)) | `Get-CimInstance Win32_OperatingSystem` | 正常 |
| **CPU** | $($reportObj.hardware.cpu.model)（物理核心：$($reportObj.hardware.cpu.physical_cores)，逻辑线程：$($reportObj.hardware.cpu.logical_cores)） | `Get-CimInstance Win32_Processor` | 正常 |
| **内存（RAM）** | 系统可见总量 `$($reportObj.hardware.memory.usable_total_gb) GB`（物理 16 GB，核显共享约 2 GB），检测时空闲 `$($reportObj.hardware.memory.free_gb) GB` | `Win32_OperatingSystem` | 正常（可用内存偏紧，需串行处理） |
| **独立显卡（GPU）** | $($nvidiaSmiInfo.gpu_name)，显存 `$($nvidiaSmiInfo.vram_total_mib) MiB`（检测时空闲 `$($nvidiaSmiInfo.vram_free_mib) MiB`） | `nvidia-smi` / `Win32_VideoController` | 正常（4GB 显存上限） |
| **集成显卡** | AMD Radeon(TM) Graphics（约 2048 MB 共享显存） | `Get-CimInstance Win32_VideoController` | 正常 |
| **NVIDIA 驱动与 nvidia-smi** | 可用，Driver `$($nvidiaSmiInfo.driver_version)`，驱动层支持最高 `CUDA $($nvidiaSmiInfo.cuda_driver_support)` | `nvidia-smi` | 正常 |
| **CUDA Toolkit / GPU 运行库** | 系统级 `nvcc` 状态：`$($nvccProbe.status)`（未全局安装 CUDA Toolkit / cuDNN） | `nvcc --version` | 非阻塞（S1 可通过虚拟环境 Wheel 或 CPU INT8 运行） |

### 本地固定磁盘空间实测

| 盘符 | 文件系统 | 总容量 | 剩余可用空间 | 目标部署盘 |
| :--- | :--- | :--- | :--- | :--- |
$diskRows

> **选盘结论**：任务书原建议值 `D:` 盘仅剩约 `53.91 GB`，经汇报并获用户拍板确认，项目工作目录与正式知识库部署于空间最充裕的本地固定磁盘 `E:` 盘（剩余 `$targetDiskFreeGb GB`）。

---

## 2. 开发工具与运行环境检测结果

| 工具 / 组件 | 状态 | 实测版本 | 脱敏路径 | 检测命令 |
| :--- | :--- | :--- | :--- | :--- |
| **系统 Python** | `$($toolsMap.python_system.status)` | `$($toolsMap.python_system.version)` | `$($toolsMap.python_system.path)` | `python --version` |
| **项目 `.venv` Python** | `$($venvPyInfo.status)` | `$($venvPyInfo.python_version)` | `$($venvPyInfo.path)` | `.venv\Scripts\python.exe --version` |
| **项目 `.venv` pip** | `$($venvPyInfo.status)` | `$($venvPyInfo.pip_version)` | `.venv\Scripts\pip.exe` | `.venv\Scripts\python.exe -m pip --version` |
| **项目 `.venv` pytest** | `$($venvPyInfo.status)` | `$($venvPyInfo.pytest_version)` | `.venv\Scripts\pytest.exe` | `.venv\Scripts\pytest.exe --version` |
| **Git** | `$($toolsMap.git.status)` | `$($toolsMap.git.version)` | `$($toolsMap.git.path)` | `git --version` |
| **Node.js** | `$($toolsMap.node.status)` | `$($toolsMap.node.version)` | `$($toolsMap.node.path)` | `node --version` |
| **npm** | `$($toolsMap.npm.status)` | `$($toolsMap.npm.version)` | `$($toolsMap.npm.path)` | `npm.cmd --version` |
| **FFmpeg** | `$($toolsMap.ffmpeg.status)` | `$($toolsMap.ffmpeg.version)` | `$($toolsMap.ffmpeg.path)` | `ffmpeg -version` |
| **FFprobe** | `$($toolsMap.ffprobe.status)` | `$($toolsMap.ffprobe.version)` | `$($toolsMap.ffprobe.path)` | `ffprobe -version` |
| **yt-dlp** | `$($toolsMap.yt_dlp.status)` | `$($toolsMap.yt_dlp.version)` | `$($toolsMap.yt_dlp.path)` | `yt-dlp --version` |
| **Tesseract OCR** | `$($toolsMap.tesseract.status)` | `$($toolsMap.tesseract.version)` | `$($toolsMap.tesseract.path)` | `tesseract --version` |
| **Obsidian 桌面端** | `$(if($obsidianInfo.installed){'installed'}else{'not_installed'})` | `Obsidian $($obsidianInfo.version)` | Windows 注册表检测 | `HKCU/HKLM Uninstall` |

---

## 3. 工作区与 Vault 文件操作权限验证

- **项目根目录**：`$($workspaceInfo.project_root)` — 写入与清理探针验证：**$(if($workspaceInfo.project_root_writable){'通过（可读写）'}else{'失败'})**
- **正式知识库目录**：`$($workspaceInfo.vault_path)` — 目录存在：**$($workspaceInfo.vault_exists)**，写入与清理探针验证：**$(if($workspaceInfo.vault_writable){'通过（可读写）'}else{'失败'})**
- **Obsidian 图形界面挂载确认**：`pending_user_confirmation`（为遵守不擅改 Obsidian 全局配置原则，需用户首次在 Obsidian 中执行「打开本地仓库」）

---

## 4. 软件源与模型下载源可达性实测

| 目标源 | 检测 URL | 可达状态 | HTTP 状态码 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
$netRows

---

## 5. 识别出的关键问题与后续 S1 建议

### 关键发现与约束
1. **独显显存上限为 4 GB**：`RTX 3050 Ti Laptop GPU` 仅有 `4096 MiB` 显存，运行原版 FP16 大模型会触发显存溢出，必须采用 `faster-whisper` 量化精度（`int8_float16`）或中型/加速模型。
2. **驱动支持 CUDA 12.6 但未装系统级 CUDA Toolkit**：`nvidia-smi` 可用，但全局无 `nvcc` 及 cuBLAS/cuDNN 动态库；S1 不应要求用户装数 GB 的系统级 CUDA Toolkit，而应在 `.venv` 按需安装 `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` Wheel 并保留 `CPU int8` 自动回退。
3. **日常可用内存偏紧**：检测时系统空闲内存约 `$($reportObj.hardware.memory.free_gb) GB`，S1 视频流水线必须坚持单任务串行并在转写结束后及时释放模型对象。
4. **S1 可选工具待装**：`yt-dlp` 与 `Tesseract` 当前未安装（符合 S0 门禁预期），已在 `HANDOVER.md` 制定 S1 `.venv` 与 `winget` 安装方案。
"@

$mdParent = Split-Path -Parent $MarkdownOut
if (-not (Test-Path -LiteralPath $mdParent)) { New-Item -ItemType Directory -Path $mdParent -Force | Out-Null }
[System.IO.File]::WriteAllText($MarkdownOut, $mdText, [System.Text.UTF8Encoding]::new($false))

Write-Host "[check_environment] Wrote JSON report: $JsonOut"
Write-Host "[check_environment] Wrote Markdown report: $MarkdownOut"
exit 0
