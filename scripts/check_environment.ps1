[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [string]$ConfigPath = "",
    [string]$JsonOut = "",
    [string]$MarkdownOut = "",
    [switch]$SkipNetwork
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Enforce UTF-8 console & Python I/O so Chinese/space paths work on English (cp1252/cp437) Windows too
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = $RepoRoot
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

function Invoke-ExternalCapture {
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [string[]]$Arguments = @()
    )
    $prevEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $rawOutput = & $Executable @Arguments 2>&1
        $exitCode = if ($null -ne $LASTEXITCODE) { [int]$LASTEXITCODE } else { 0 }
        $text = ($rawOutput | Out-String).Trim()
        return [ordered]@{
            ok        = ($exitCode -eq 0)
            exit_code = $exitCode
            output    = $text
        }
    } catch {
        return [ordered]@{
            ok        = $false
            exit_code = -1
            output    = $_.Exception.Message
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

function Invoke-ToolProbe {
    param(
        [string]$BinaryName,
        [string[]]$Arguments = @("--version")
    )
    $cmdStr = "$BinaryName $($Arguments -join ' ')".Trim()
    $cmd = Get-Command $BinaryName -ErrorAction SilentlyContinue
    if (-not $cmd) {
        return [ordered]@{
            status    = "not_installed"
            path      = "unknown"
            version   = "unknown"
            exit_code = "unknown"
            command   = $cmdStr
        }
    }
    $exePath = $cmd.Source
    $run = Invoke-ExternalCapture -Executable $exePath -Arguments $Arguments
    if (-not $run.ok) {
        return [ordered]@{
            status    = "error"
            path      = Protect-SensitiveText $exePath
            version   = "unknown"
            exit_code = $run.exit_code
            command   = $cmdStr
        }
    }
    $firstLine = ($run.output -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 1)
    if ([string]::IsNullOrWhiteSpace($firstLine)) { $firstLine = "unknown" }
    return [ordered]@{
        status    = "available"
        path      = Protect-SensitiveText $exePath
        version   = Protect-SensitiveText $firstLine.Trim()
        exit_code = $run.exit_code
        command   = $cmdStr
    }
}

# 1. Unified Python configuration loading (no regex drift)
$venvPyPath = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$sysPythonCmd = Get-Command python -ErrorAction SilentlyContinue
$configRunnerPy = if (Test-Path -LiteralPath $venvPyPath) {
    $venvPyPath
} elseif ($sysPythonCmd) {
    $sysPythonCmd.Source
} else {
    $null
}

$resolvedProjectRoot = $ProjectRoot
$resolvedVaultPath = "unknown"
$resolvedModelCache = "unknown"
$configLoadStatus = "unknown"
$configLoadDetail = ""

if ($configRunnerPy) {
    $cfgArgs = @("-m", "src.config", "--project-root", $ProjectRoot, "--json")
    if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) {
        $cfgArgs += @("--config", $ConfigPath)
    }
    $prevPyPath = $env:PYTHONPATH
    try {
        $pyModRoot = if (Test-Path -LiteralPath (Join-Path $ProjectRoot "src\config.py")) { $ProjectRoot } else { $RepoRoot }
        $env:PYTHONPATH = $pyModRoot
        $cfgRes = Invoke-ExternalCapture -Executable $configRunnerPy -Arguments $cfgArgs
    } finally {
        $env:PYTHONPATH = $prevPyPath
    }
    if ($cfgRes.ok -and (-not [string]::IsNullOrWhiteSpace($cfgRes.output))) {
        try {
            $parsedCfg = $cfgRes.output | ConvertFrom-Json
            $resolvedProjectRoot = [string]$parsedCfg.project_root
            $resolvedVaultPath = [string]$parsedCfg.vault_path
            $resolvedModelCache = [string]$parsedCfg.model_cache_dir
            $configLoadStatus = "valid"
        } catch {
            $configLoadStatus = "error"
            $configLoadDetail = Protect-SensitiveText $_.Exception.Message
        }
    } else {
        $configLoadStatus = "error"
        $configLoadDetail = Protect-SensitiveText $cfgRes.output
    }
}

# 2. OS & Hardware live detection
$osInfo = [ordered]@{
    caption      = "unknown"
    build_number = "unknown"
    architecture = "unknown"
    command      = "Get-CimInstance Win32_OperatingSystem"
}
$memInfo = [ordered]@{
    physical_installed_gb = "unknown"
    os_visible_total_gb   = "unknown"
    free_gb               = "unknown"
    hardware_reserved_gb  = "unknown"
    command               = "Get-CimInstance Win32_ComputerSystem / Win32_OperatingSystem"
}

try {
    $osCim = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
    if ($osCim.Caption) { $osInfo.caption = [string]$osCim.Caption.Trim() }
    if ($osCim.BuildNumber) { $osInfo.build_number = [string]$osCim.BuildNumber }
    if ($osCim.OSArchitecture) { $osInfo.architecture = [string]$osCim.OSArchitecture }
    if ($osCim.TotalVisibleMemorySize) {
        $memInfo.os_visible_total_gb = [math]::Round($osCim.TotalVisibleMemorySize / 1MB, 2)
    }
    if ($osCim.FreePhysicalMemory) {
        $memInfo.free_gb = [math]::Round($osCim.FreePhysicalMemory / 1MB, 2)
    }
} catch {}

try {
    $csCim = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
    if ($csCim.TotalPhysicalMemory -and $csCim.TotalPhysicalMemory -gt 0) {
        $memInfo.physical_installed_gb = [math]::Round($csCim.TotalPhysicalMemory / 1GB, 2)
        if ($memInfo.os_visible_total_gb -is [double]) {
            $memInfo.hardware_reserved_gb = [math]::Round([math]::Max(0, $memInfo.physical_installed_gb - $memInfo.os_visible_total_gb), 2)
        }
    }
} catch {}

$cpuInfo = [ordered]@{
    model          = "unknown"
    physical_cores = "unknown"
    logical_cores  = "unknown"
    command        = "Get-CimInstance Win32_Processor"
}
try {
    $cpuCim = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1
    if ($cpuCim) {
        if ($cpuCim.Name) { $cpuInfo.model = [string]$cpuCim.Name.Trim() }
        if ($null -ne $cpuCim.NumberOfCores) { $cpuInfo.physical_cores = [int]$cpuCim.NumberOfCores }
        if ($null -ne $cpuCim.NumberOfLogicalProcessors) { $cpuInfo.logical_cores = [int]$cpuCim.NumberOfLogicalProcessors }
    }
} catch {}

$gpuList = @()
try {
    $gpuCims = @(Get-CimInstance Win32_VideoController -ErrorAction Stop)
    foreach ($g in $gpuCims) {
        $vramMb = if ($null -ne $g.AdapterRAM -and $g.AdapterRAM -gt 0) { [math]::Round($g.AdapterRAM / 1MB, 0) } else { "unknown" }
        $gpuList += [ordered]@{
            name           = if ($g.Name) { [string]$g.Name.Trim() } else { "unknown" }
            driver_version = if ($g.DriverVersion) { [string]$g.DriverVersion } else { "unknown" }
            vram_mb_wmi    = $vramMb
        }
    }
} catch {}

# 3. NVIDIA SMI, CUDA Toolkit (nvcc), and decoupled GPU Inference Runtime DLLs
$nvidiaSmiInfo = [ordered]@{
    available           = $false
    exit_code           = "unknown"
    driver_version      = "unknown"
    cuda_driver_support = "unknown"
    gpu_name            = "unknown"
    vram_total_mib      = "unknown"
    vram_free_mib       = "unknown"
    command             = "nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv,noheader,nounits"
}
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $smiQuery = Invoke-ExternalCapture -Executable "nvidia-smi" -Arguments @(
        "--query-gpu=name,driver_version,memory.total,memory.free",
        "--format=csv,noheader,nounits"
    )
    $nvidiaSmiInfo.exit_code = $smiQuery.exit_code
    if ($smiQuery.ok -and (-not [string]::IsNullOrWhiteSpace($smiQuery.output))) {
        $firstGpuLine = ($smiQuery.output -split "`r?`n" | Select-Object -First 1)
        $parts = $firstGpuLine -split ","
        if ($parts.Count -ge 4) {
            $nvidiaSmiInfo.available = $true
            $nvidiaSmiInfo.gpu_name = $parts[0].Trim()
            $nvidiaSmiInfo.driver_version = $parts[1].Trim()
            $totalParsed = 0
            $freeParsed = 0
            if ([int]::TryParse($parts[2].Trim(), [ref]$totalParsed)) { $nvidiaSmiInfo.vram_total_mib = $totalParsed }
            if ([int]::TryParse($parts[3].Trim(), [ref]$freeParsed)) { $nvidiaSmiInfo.vram_free_mib = $freeParsed }
        }
        $smiBanner = Invoke-ExternalCapture -Executable "nvidia-smi" -Arguments @()
        if ($smiBanner.ok -and ($smiBanner.output -match "CUDA Version:\s*([0-9.]+)")) {
            $nvidiaSmiInfo.cuda_driver_support = $Matches[1]
        }
    }
}

$nvccProbe = Invoke-ToolProbe -BinaryName "nvcc" -Arguments @("--version")

# Decoupled runtime DLL search (PATH + CUDA_PATH + .venv nvidia wheel bins)
$dllSearchDirs = New-Object System.Collections.Generic.List[string]
if (-not [string]::IsNullOrWhiteSpace($env:PATH)) {
    foreach ($p in ($env:PATH -split ";")) {
        if (-not [string]::IsNullOrWhiteSpace($p) -and (Test-Path -LiteralPath $p)) {
            $dllSearchDirs.Add($p)
        }
    }
}
if (-not [string]::IsNullOrWhiteSpace($env:CUDA_PATH)) {
    $cudaBin = Join-Path $env:CUDA_PATH "bin"
    if (Test-Path -LiteralPath $cudaBin) { $dllSearchDirs.Add($cudaBin) }
}
$venvNvidiaRoot = Join-Path $ProjectRoot ".venv\Lib\site-packages\nvidia"
if (Test-Path -LiteralPath $venvNvidiaRoot) {
    Get-ChildItem -LiteralPath $venvNvidiaRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $b = Join-Path $_.FullName "bin"
        if (Test-Path -LiteralPath $b) { $dllSearchDirs.Add($b) }
    }
}

function Find-DllPattern {
    param([string]$FilterPattern)
    foreach ($dir in $dllSearchDirs) {
        $hit = Get-ChildItem -LiteralPath $dir -Filter $FilterPattern -File -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) {
            return [ordered]@{
                found = $true
                name  = $hit.Name
                path  = Protect-SensitiveText $hit.FullName
            }
        }
    }
    return [ordered]@{
        found = $false
        name  = "unknown"
        path  = "not_found"
    }
}

$cublasDll = Find-DllPattern -FilterPattern "cublas64_*.dll"
$cudnnDll = Find-DllPattern -FilterPattern "cudnn*.dll"

$ct2Status = "unknown"
$fwStatus = "unknown"
if (Test-Path -LiteralPath $venvPyPath) {
    $pkgProbe = Invoke-ExternalCapture -Executable $venvPyPath -Arguments @(
        "-c",
        "import importlib.util, json; print(json.dumps({'ct2': importlib.util.find_spec('ctranslate2') is not None, 'fw': importlib.util.find_spec('faster_whisper') is not None}))"
    )
    if ($pkgProbe.ok) {
        try {
            $pkgJson = $pkgProbe.output | ConvertFrom-Json
            $ct2Status = if ($pkgJson.ct2) { "installed" } else { "not_installed" }
            $fwStatus = if ($pkgJson.fw) { "installed" } else { "not_installed" }
        } catch {}
    }
}

$cudaState = [ordered]@{
    driver_cuda_version         = $nvidiaSmiInfo.cuda_driver_support
    toolkit_nvcc_status         = $nvccProbe.status
    toolkit_nvcc_version        = $nvccProbe.version
    cublas_runtime_dll          = $cublasDll
    cudnn_runtime_dll           = $cudnnDll
    venv_ctranslate2_package    = $ct2Status
    venv_faster_whisper_package = $fwStatus
}

# 4. Fixed disk volumes
$diskList = @()
$projDriveLetter = ([System.IO.Path]::GetPathRoot($resolvedProjectRoot)).TrimEnd(':\').ToUpperInvariant()
$vaultDriveLetter = if ($resolvedVaultPath -ne "unknown") {
    ([System.IO.Path]::GetPathRoot($resolvedVaultPath)).TrimEnd(':\').ToUpperInvariant()
} else {
    ""
}
try {
    $volumes = @(Get-Volume -ErrorAction Stop | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' } | Sort-Object DriveLetter)
    foreach ($v in $volumes) {
        $dl = ([string]$v.DriveLetter).ToUpperInvariant()
        $diskList += [ordered]@{
            drive            = "${dl}:"
            filesystem       = if ($v.FileSystemType) { [string]$v.FileSystemType } else { "unknown" }
            total_gb         = [math]::Round($v.Size / 1GB, 2)
            free_gb          = [math]::Round($v.SizeRemaining / 1GB, 2)
            is_project_drive = ($dl -eq $projDriveLetter)
            is_vault_drive   = ($dl -eq $vaultDriveLetter)
        }
    }
} catch {}

# 5. CLI Tools & .venv
$venvPyInfo = [ordered]@{
    status         = "not_installed"
    path           = Protect-SensitiveText $venvPyPath
    python_version = "unknown"
    pip_version    = "unknown"
    pytest_version = "unknown"
}
if (Test-Path -LiteralPath $venvPyPath) {
    $pyRun = Invoke-ExternalCapture -Executable $venvPyPath -Arguments @("--version")
    $pipRun = Invoke-ExternalCapture -Executable $venvPyPath -Arguments @("-m", "pip", "--version")
    if ($pyRun.ok) {
        $venvPyInfo.status = "available"
        $venvPyInfo.python_version = Protect-SensitiveText $pyRun.output
    } else {
        $venvPyInfo.status = "error"
    }
    if ($pipRun.ok) {
        $venvPyInfo.pip_version = Protect-SensitiveText $pipRun.output
    }
    $pytestExe = Join-Path $ProjectRoot ".venv\Scripts\pytest.exe"
    if (Test-Path -LiteralPath $pytestExe) {
        $ptRun = Invoke-ExternalCapture -Executable $pytestExe -Arguments @("--version")
        if ($ptRun.ok) {
            $venvPyInfo.pytest_version = Protect-SensitiveText (($ptRun.output -split "`r?`n" | Select-Object -First 1).Trim())
        }
    }
}

$tesseractProbe = Invoke-ToolProbe -BinaryName "tesseract" -Arguments @("--version")
$tesseractLangs = "unknown"
if ($tesseractProbe.status -eq "available") {
    $langRun = Invoke-ExternalCapture -Executable "tesseract" -Arguments @("--list-langs")
    if ($langRun.ok) {
        $langsParsed = @($langRun.output -split "`r?`n" | Where-Object { $_ -and ($_ -notmatch "^List of available") } | ForEach-Object { $_.Trim() })
        $tesseractLangs = ($langsParsed -join ", ")
    }
}
$tesseractProbe["languages"] = $tesseractLangs

$toolsMap = [ordered]@{
    python_system = Invoke-ToolProbe -BinaryName "python" -Arguments @("--version")
    python_venv   = $venvPyInfo
    git           = Invoke-ToolProbe -BinaryName "git" -Arguments @("--version")
    node          = Invoke-ToolProbe -BinaryName "node" -Arguments @("--version")
    npm           = Invoke-ToolProbe -BinaryName "npm.cmd" -Arguments @("--version")
    ffmpeg        = Invoke-ToolProbe -BinaryName "ffmpeg" -Arguments @("-version")
    ffprobe       = Invoke-ToolProbe -BinaryName "ffprobe" -Arguments @("-version")
    yt_dlp        = Invoke-ToolProbe -BinaryName "yt-dlp" -Arguments @("--version")
    tesseract     = $tesseractProbe
    nvcc          = $nvccProbe
}

# 6. Obsidian installation status
$obsReg = Get-ItemProperty "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*", "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*" -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like "*Obsidian*" } | Select-Object -First 1
$obsVer = if ($obsReg -and $obsReg.PSObject.Properties['DisplayVersion'] -and $obsReg.DisplayVersion) { [string]$obsReg.DisplayVersion } else { "unknown" }
$obsidianInfo = [ordered]@{
    installed         = ($null -ne $obsReg)
    version           = $obsVer
    vault_gui_mounted = "unknown"
}

# 7. Workspace & Vault permissions
function Test-DirectoryWriteProbe {
    param([string]$TargetDir)
    if ([string]::IsNullOrWhiteSpace($TargetDir) -or ($TargetDir -eq "unknown") -or (-not (Test-Path -LiteralPath $TargetDir))) {
        return $false
    }
    $item = Get-Item -LiteralPath $TargetDir -Force -ErrorAction SilentlyContinue
    if (-not $item -or (-not $item.PSIsContainer) -or (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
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
    config_status         = $configLoadStatus
    project_root          = Protect-SensitiveText $resolvedProjectRoot
    project_root_writable = (Test-DirectoryWriteProbe -TargetDir (Join-Path $resolvedProjectRoot "workspace"))
    vault_path            = Protect-SensitiveText $resolvedVaultPath
    vault_exists          = if ($resolvedVaultPath -ne "unknown") { (Test-Path -LiteralPath $resolvedVaultPath) } else { $false }
    vault_writable        = (Test-DirectoryWriteProbe -TargetDir $resolvedVaultPath)
    model_cache_dir       = Protect-SensitiveText $resolvedModelCache
}

# 8. Network reachability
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

# 9. Strictly dynamic issues & recommendations derived solely from live measurements
$issues = New-Object System.Collections.Generic.List[string]
$recommendations = New-Object System.Collections.Generic.List[string]

if ($configLoadStatus -ne "valid") {
    $issues.Add("Configuration validation status is '$configLoadStatus' ($configLoadDetail).")
    $recommendations.Add("Fix config/settings.toml or config/settings.example.toml and verify via 'python -m src.config --json'.")
}

if ($nvidiaSmiInfo.available -and ($nvidiaSmiInfo.vram_total_mib -is [int])) {
    if ($nvidiaSmiInfo.vram_total_mib -le 4096) {
        $issues.Add("Detected NVIDIA GPU ($($nvidiaSmiInfo.gpu_name)) has $($nvidiaSmiInfo.vram_total_mib) MiB VRAM; large unquantized ASR models risk out-of-memory errors.")
        $recommendations.Add("Benchmark quantized small and medium models (CUDA int8_float16) first in S1, keeping CPU int8 (small) as fallback.")
    } else {
        $recommendations.Add("Detected NVIDIA GPU ($($nvidiaSmiInfo.gpu_name)) with $($nvidiaSmiInfo.vram_total_mib) MiB VRAM; validate CUDA int8_float16/float16 inference in S1.")
    }
    if ((-not $cublasDll.found) -or (-not $cudnnDll.found)) {
        $issues.Add("CUDA inference runtime libraries are incomplete on current search paths (cuBLAS found=$($cublasDll.found), cuDNN found=$($cudnnDll.found); nvcc status=$($nvccProbe.status)).")
        $recommendations.Add("In S1, install wheel-scoped CUDA runtime packages (nvidia-cublas-cu12, nvidia-cudnn-cu12) inside .venv or fall back automatically to CPU int8.")
    }
} else {
    $issues.Add("No active NVIDIA CUDA GPU detected via nvidia-smi; GPU acceleration is unavailable.")
    $recommendations.Add("Use CPU int8 inference for Whisper in S1 without requiring CUDA.")
}

if (($memInfo.free_gb -is [double]) -and ($memInfo.free_gb -lt 4.0)) {
    $issues.Add("Measured free system memory is $($memInfo.free_gb) GB (< 4.0 GB threshold).")
    $recommendations.Add("Enforce single-task serial execution and explicit model memory release after transcription in S1.")
}

$projDiskObj = $null
foreach ($d in $diskList) {
    if ($d.is_project_drive) { $projDiskObj = $d; break }
}
if ($null -ne $projDiskObj -and ($projDiskObj.free_gb -lt 20.0)) {
    $issues.Add("Project drive $($projDiskObj.drive) has low free space ($($projDiskObj.free_gb) GB).")
}

if ($toolsMap.ffmpeg.status -ne "available" -or $toolsMap.ffprobe.status -ne "available") {
    $issues.Add("FFmpeg/FFprobe unavailable (ffmpeg=$($toolsMap.ffmpeg.status), ffprobe=$($toolsMap.ffprobe.status)).")
    $recommendations.Add("Install FFmpeg and FFprobe from an official build before media processing.")
}

if ($toolsMap.yt_dlp.status -ne "available") {
    $issues.Add("Optional S1 dependency yt-dlp is currently $($toolsMap.yt_dlp.status).")
    $recommendations.Add("Install yt-dlp inside project .venv during S1 for online video URL support.")
}

if ($toolsMap.tesseract.status -ne "available") {
    $issues.Add("Optional S1 dependency Tesseract OCR is currently $($toolsMap.tesseract.status).")
    $recommendations.Add("Optionally install Tesseract OCR (with chi_sim+eng language data) in S1, or rely on graceful OCR degradation.")
}

if ($resolvedModelCache -ne "unknown") {
    $recommendations.Add("Configure S1 model downloads to use configured model_cache_dir ($(Protect-SensitiveText $resolvedModelCache)) rather than user profile cache.")
}

$reportObj = [ordered]@{
    generated_at    = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
    stage           = "S0"
    os              = $osInfo
    hardware        = [ordered]@{
        cpu        = $cpuInfo
        memory     = $memInfo
        gpus       = $gpuList
        nvidia_smi = $nvidiaSmiInfo
        cuda_state = $cudaState
        disks      = $diskList
    }
    tools           = $toolsMap
    obsidian        = $obsidianInfo
    workspace       = $workspaceInfo
    network         = $networkInfo
    issues          = @($issues)
    recommendations = @($recommendations)
}

$jsonParent = Split-Path -Parent $JsonOut
if (-not (Test-Path -LiteralPath $jsonParent)) { New-Item -ItemType Directory -Path $jsonParent -Force | Out-Null }
$jsonText = $reportObj | ConvertTo-Json -Depth 7
[System.IO.File]::WriteAllText($JsonOut, $jsonText, [System.Text.UTF8Encoding]::new($false))

# Render strictly dynamic Markdown report
$gpuSummaryRows = @()
if ($gpuList.Count -eq 0) {
    $gpuSummaryRows += "| `unknown` | `unknown` | `unknown` |"
} else {
    foreach ($g in $gpuList) {
        $gpuSummaryRows += ('| {0} | `{1}` | `{2}` |' -f $g.name, $g.driver_version, $g.vram_mb_wmi)
    }
}
$gpuTable = $gpuSummaryRows -join "`n"

$diskRowList = @()
if ($diskList.Count -eq 0) {
    $diskRowList += "| `unknown` | `unknown` | `unknown` | `unknown` | `unknown` |"
} else {
    foreach ($d in $diskList) {
        $roleLabels = @()
        if ($d.is_project_drive) { $roleLabels += "项目盘" }
        if ($d.is_vault_drive) { $roleLabels += "Vault盘" }
        $roleText = if ($roleLabels.Count -gt 0) { $roleLabels -join " / " } else { "-" }
        $diskRowList += ('| `{0}` | {1} | {2} GB | {3} GB | {4} |' -f $d.drive, $d.filesystem, $d.total_gb, $d.free_gb, $roleText)
    }
}
$diskRows = $diskRowList -join "`n"

$netRowList = @()
foreach ($k in $networkInfo.Keys) {
    $n = $networkInfo[$k]
    $netRowList += ('| `{0}` | {1} | `{2}` | {3} | {4} |' -f $k, $n.url, $n.status, $n.http_code, $n.note)
}
$netRows = $netRowList -join "`n"

$issueBullets = if ($issues.Count -gt 0) {
    ($issues | ForEach-Object { "- $_" }) -join "`n"
} else {
    "- None detected."
}

$recBullets = if ($recommendations.Count -gt 0) {
    ($recommendations | ForEach-Object { "- $_" }) -join "`n"
} else {
    "- None."
}

$mdText = @"
# S0 软硬件与系统环境实测报告（实时动态生成）

- **生成时间**：`$($reportObj.generated_at)`
- **检测阶段**：`S0`
- **执行命令**：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check_environment.ps1`
- **数据来源与脱敏说明**：本报告全部字段均由脚本在运行期实时采集并校验命令退出码生成，不包含任何硬编码机器结论；用户名、用户主目录及主机名已自动脱敏为 `<USER>`、`C:\Users\<USER>` 与 `<HOST>`，未检出项统一标记为 `unknown`。

---

## 1. 操作系统与核心硬件实测

| 检测项 | 实时检测值 | 检测命令 / 接口 |
| :--- | :--- | :--- |
| **操作系统** | $($osInfo.caption) (Build `$($osInfo.build_number)`, `$($osInfo.architecture)`) | `$($osInfo.command)` |
| **CPU** | $($cpuInfo.model)（物理核心：`$($cpuInfo.physical_cores)`，逻辑线程：`$($cpuInfo.logical_cores)`） | `$($cpuInfo.command)` |
| **物理安装内存** | `$($memInfo.physical_installed_gb) GB`（系统可见：`$($memInfo.os_visible_total_gb) GB`，硬件保留：`$($memInfo.hardware_reserved_gb) GB`） | `$($memInfo.command)` |
| **当前可用内存** | `$($memInfo.free_gb) GB` | `Win32_OperatingSystem.FreePhysicalMemory` |
| **nvidia-smi 状态** | 可用性：`$($nvidiaSmiInfo.available)`（退出码：`$($nvidiaSmiInfo.exit_code)`），GPU：`$($nvidiaSmiInfo.gpu_name)`，驱动：`$($nvidiaSmiInfo.driver_version)`，显存总量：`$($nvidiaSmiInfo.vram_total_mib) MiB`，当前空闲显存：`$($nvidiaSmiInfo.vram_free_mib) MiB` | `nvidia-smi` |
| **CUDA 驱动支持版本** | `$($cudaState.driver_cuda_version)` | `nvidia-smi` |
| **CUDA Toolkit (nvcc)** | 状态：`$($cudaState.toolkit_nvcc_status)`，版本：`$($cudaState.toolkit_nvcc_version)` | `nvcc --version` |
| **cuBLAS / cuDNN 运行库** | cuBLAS DLL：`$($cublasDll.found)` (`$($cublasDll.path)`)；cuDNN DLL：`$($cudnnDll.found)` (`$($cudnnDll.path)`) | 搜索 `PATH` / `CUDA_PATH` / `.venv` |
| **Python GPU 推理包状态** | `ctranslate2`: `$($cudaState.venv_ctranslate2_package)`；`faster_whisper`: `$($cudaState.venv_faster_whisper_package)` | `.venv` `importlib.util.find_spec` |

### 显示适配器列表（WMI）

| 适配器名称 | 驱动版本 | WMI 报告显存 (MB) |
| :--- | :--- | :--- |
$gpuTable

### 本地固定磁盘容量与剩余空间

| 盘符 | 文件系统 | 总容量 | 剩余可用空间 | 当前配置角色 |
| :--- | :--- | :--- | :--- | :--- |
$diskRows

---

## 2. 开发工具与虚拟环境状态

| 工具 / 组件 | 状态 | 退出码 | 实测版本 | 脱敏路径 |
| :--- | :--- | :--- | :--- | :--- |
| **系统 Python** | `$($toolsMap.python_system.status)` | `$($toolsMap.python_system.exit_code)` | `$($toolsMap.python_system.version)` | `$($toolsMap.python_system.path)` |
| **项目 `.venv` Python** | `$($venvPyInfo.status)` | `0` | `$($venvPyInfo.python_version)` | `$($venvPyInfo.path)` |
| **项目 `.venv` pip** | `$($venvPyInfo.status)` | `0` | `$($venvPyInfo.pip_version)` | `.venv\Scripts\pip.exe` |
| **项目 `.venv` pytest** | `$($venvPyInfo.status)` | `0` | `$($venvPyInfo.pytest_version)` | `.venv\Scripts\pytest.exe` |
| **Git** | `$($toolsMap.git.status)` | `$($toolsMap.git.exit_code)` | `$($toolsMap.git.version)` | `$($toolsMap.git.path)` |
| **Node.js** | `$($toolsMap.node.status)` | `$($toolsMap.node.exit_code)` | `$($toolsMap.node.version)` | `$($toolsMap.node.path)` |
| **npm** | `$($toolsMap.npm.status)` | `$($toolsMap.npm.exit_code)` | `$($toolsMap.npm.version)` | `$($toolsMap.npm.path)` |
| **FFmpeg** | `$($toolsMap.ffmpeg.status)` | `$($toolsMap.ffmpeg.exit_code)` | `$($toolsMap.ffmpeg.version)` | `$($toolsMap.ffmpeg.path)` |
| **FFprobe** | `$($toolsMap.ffprobe.status)` | `$($toolsMap.ffprobe.exit_code)` | `$($toolsMap.ffprobe.version)` | `$($toolsMap.ffprobe.path)` |
| **yt-dlp** | `$($toolsMap.yt_dlp.status)` | `$($toolsMap.yt_dlp.exit_code)` | `$($toolsMap.yt_dlp.version)` | `$($toolsMap.yt_dlp.path)` |
| **Tesseract OCR** | `$($toolsMap.tesseract.status)` | `$($toolsMap.tesseract.exit_code)` | `$($toolsMap.tesseract.version)` (langs: `$($toolsMap.tesseract.languages)`) | `$($toolsMap.tesseract.path)` |
| **Obsidian 桌面端** | `$(if($obsidianInfo.installed){'installed'}else{'not_installed'})` | `-` | `$($obsidianInfo.version)` | Windows Uninstall Registry (GUI Mount: `$($obsidianInfo.vault_gui_mounted)`) |

---

## 3. 当前配置路径与目录权限验证

- **配置解析状态**：`$($workspaceInfo.config_status)`（由 `python -m src.config --json` 统一解析）
- **当前项目根目录**：`$($workspaceInfo.project_root)` — 写入与清理探针：**$($workspaceInfo.project_root_writable)**
- **当前正式 Vault 路径**：`$($workspaceInfo.vault_path)` — 目录存在：**$($workspaceInfo.vault_exists)**，写入与清理探针：**$($workspaceInfo.vault_writable)**
- **本地模型缓存路径**：`$($workspaceInfo.model_cache_dir)`

---

## 4. 软件源与模型下载源可达性

| 目标源 | 检测 URL | 状态 | HTTP 状态码 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
$netRows

---

## 5. 基于实时检测数据的动态问题与建议

### 实时检出项
$issueBullets

### 实时建议项
$recBullets
"@

$mdParent = Split-Path -Parent $MarkdownOut
if (-not (Test-Path -LiteralPath $mdParent)) { New-Item -ItemType Directory -Path $mdParent -Force | Out-Null }
[System.IO.File]::WriteAllText($MarkdownOut, $mdText, [System.Text.UTF8Encoding]::new($false))

Write-Host "[check_environment] Wrote dynamic JSON report: $JsonOut"
Write-Host "[check_environment] Wrote dynamic Markdown report: $MarkdownOut"
exit 0
